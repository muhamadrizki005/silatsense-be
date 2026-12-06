"""Website invitations reuse the member serialization gate and assignment history."""

import base64
from datetime import timedelta
import hashlib
import hmac
import re
from uuid import uuid4

from sqlalchemy import and_, func, or_, select

from app.core.config import settings
from app.core.cursors import decode_cursor, encode_cursor
from app.core.errors import DomainError
from app.models.entities import (
    AssignmentEvent,
    CoachAssignment,
    CoachInvitation,
    CoachInvitationAcceptance,
    CoachProfile,
    User,
    now,
)
from app.repositories.assignments import identity
from app.repositories.profiles import lock_user
from app.schemas.invitations import (
    InvitationJoined,
    InvitationOut,
    InvitationPage,
    InvitationPreview,
)
from app.services.assignments import assign_coach
from app.services.recovery import rate_limit
from app.services.sessions import canonical_hash, identifier


def _code(nonce):
    # Recoverable only by this application, without storing the raw capability.
    digest = hmac.new(
        settings.jwt_secret.encode(),
        ("coach-invitation:v1:" + nonce).encode(),
        hashlib.sha256,
    ).digest()
    return base64.b32encode(digest).decode()[:16]


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _normalize(value):
    value = re.sub(r"[\s-]", "", value).upper()
    if not re.fullmatch(r"[A-Z2-7]{16}", value):
        raise _invalid()
    return value


def _invalid():
    return DomainError(
        422, "invalid_invitation", "Kode undangan tidak valid atau sudah tidak berlaku."
    )


def _key(value):
    if not value.strip() or len(value) > 128:
        raise DomainError(
            422, "validation_error", "Idempotency-Key wajib 1–128 karakter."
        )
    return _digest(value)


def _actor(db, uid, version, role):
    db.rollback()
    user = lock_user(db, uid)
    if not user or user.auth_version != version or user.role != role:
        raise DomainError(401, "unauthenticated", "Silakan masuk kembali.")
    return user


def _attempts(db, user, ip):
    uid, version = user.id, user.auth_version
    rate_limit(
        db,
        "invitation-member",
        str(uid),
        settings.invitation_member_attempts_per_15_minutes,
        900,
    )
    rate_limit(
        db, "invitation-ip", ip, settings.invitation_ip_attempts_per_15_minutes, 900
    )
    return uid, version


def _out(row):
    raw = _code(row.nonce)
    valid_key = hmac.compare_digest(_digest(raw), row.code_hash)
    status = (
        "revoked"
        if row.revoked_at
        else "expired"
        if row.expires_at <= now()
        else "invalidated"
        if not valid_key
        else "active"
    )
    return InvitationOut(
        id=str(row.id),
        code="-".join(raw[i : i + 4] for i in range(0, 16, 4)) if valid_key else None,
        status=status,
        createdAt=row.created_at,
        expiresAt=row.expires_at,
        revokedAt=row.revoked_at,
    )


def create_invitation(db, user, data, key):
    uid, version = user.id, user.auth_version
    digest, fingerprint = _key(key), canonical_hash(data.model_dump())
    rate_limit(
        db, "invitation-create", str(uid), settings.invitation_creates_per_day, 86400
    )
    _actor(db, uid, version, "COACH")
    row = db.scalar(
        select(CoachInvitation).where(
            CoachInvitation.coach_id == uid, CoachInvitation.key_hash == digest
        )
    )
    if row:
        if row.fingerprint != fingerprint:
            raise DomainError(
                409, "idempotency_conflict", "Key sudah dipakai untuk payload berbeda."
            )
        result = _out(row)
        db.commit()
        return result
    active = db.scalar(
        select(func.count())
        .select_from(CoachInvitation)
        .where(
            CoachInvitation.coach_id == uid,
            CoachInvitation.revoked_at.is_(None),
            CoachInvitation.expires_at > now(),
        )
    )
    if active >= settings.invitation_max_active:
        raise DomainError(
            429,
            "invitation_quota_exceeded",
            "Cabut undangan aktif sebelum membuat kode baru.",
        )
    nonce = uuid4().hex
    row = CoachInvitation(
        coach_id=uid,
        nonce=nonce,
        code_hash=_digest(_code(nonce)),
        key_hash=digest,
        fingerprint=fingerprint,
        expires_at=now() + timedelta(days=data.expiresInDays),
    )
    db.add(row)
    db.flush()
    result = _out(row)
    db.commit()
    return result


def list_invitations(db, user, query):
    filters = {"limit": query.limit}
    statement = select(CoachInvitation).where(CoachInvitation.coach_id == user.id)
    if query.cursor:
        at, rid = decode_cursor(
            query.cursor, user.id, filters, scope="coach-invitations"
        )
        statement = statement.where(
            or_(
                CoachInvitation.created_at < at,
                and_(CoachInvitation.created_at == at, CoachInvitation.id < rid),
            )
        )
    rows = db.scalars(
        statement.order_by(
            CoachInvitation.created_at.desc(), CoachInvitation.id.desc()
        ).limit(query.limit + 1)
    ).all()
    more, rows = len(rows) > query.limit, rows[: query.limit]
    cursor = (
        encode_cursor(
            user.id,
            filters,
            rows[-1].created_at,
            rows[-1].id,
            scope="coach-invitations",
        )
        if more
        else None
    )
    return InvitationPage(items=[_out(row) for row in rows], nextCursor=cursor)


def revoke_invitation(db, user, invitation_id):
    _actor(db, user.id, user.auth_version, "COACH")
    row = db.scalar(
        select(CoachInvitation)
        .where(
            CoachInvitation.id == identifier(invitation_id),
            CoachInvitation.coach_id == user.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise DomainError(404, "not_found", "Undangan tidak ditemukan.")
    row.revoked_at = row.revoked_at or now()
    result = _out(row)
    db.commit()
    return result


def _lookup(db, raw, *, lock=False):
    statement = select(CoachInvitation).where(CoachInvitation.code_hash == _digest(raw))
    coach = None
    if lock:
        coach_id = db.scalar(
            select(CoachInvitation.coach_id).where(
                CoachInvitation.code_hash == _digest(raw)
            )
        )
        if coach_id is None:
            raise _invalid()
        # Member -> Coach -> invitation. Assignment/receipt FK checks take
        # Coach row locks; invitation-first can deadlock with revoke's gate.
        coach = lock_user(db, coach_id)
        statement = statement.with_for_update()
    row = db.scalar(statement.execution_options(populate_existing=True))
    if (
        not row
        or row.revoked_at
        or row.expires_at <= now()
        or not hmac.compare_digest(_code(row.nonce), raw)
    ):
        raise _invalid()
    if not lock:
        coach = db.get(User, row.coach_id, populate_existing=True)
    if not coach or coach.role != "COACH":
        raise _invalid()
    return row, identity(coach, db.get(CoachProfile, coach.id))


def preview_invitation(db, user, data, ip):
    uid, version = _attempts(db, user, ip)
    _actor(db, uid, version, "MEMBER")
    row, coach = _lookup(db, _normalize(data.code))
    assigned = db.get(CoachAssignment, uid) is not None
    result = InvitationPreview(
        invitationId=str(row.id),
        coach=coach,
        expiresAt=row.expires_at,
        canJoin=not assigned,
        reason="coach_already_assigned" if assigned else None,
        transferRequired=assigned,
    )
    db.commit()
    return result


def accept_invitation(db, user, data, key, ip):
    uid, version = _attempts(db, user, ip)
    raw, digest = _normalize(data.code), _key(key)
    fingerprint = _digest(raw)
    _actor(db, uid, version, "MEMBER")
    receipt = db.scalar(
        select(CoachInvitationAcceptance).where(
            CoachInvitationAcceptance.member_id == uid,
            CoachInvitationAcceptance.key_hash == digest,
        )
    )
    assignment = db.get(CoachAssignment, uid, populate_existing=True)
    if receipt:
        if receipt.fingerprint != fingerprint:
            raise DomainError(
                409, "idempotency_conflict", "Key sudah dipakai untuk kode berbeda."
            )
        if not assignment or assignment.event_id != receipt.event_id:
            raise DomainError(
                409,
                "assignment_changed",
                "Assignment telah berubah. Muat ulang profil Coach.",
            )
        result = InvitationJoined.model_validate(receipt.response_json)
        db.commit()
        return result
    row, coach = _lookup(db, raw, lock=True)
    if assignment:
        raise DomainError(
            409,
            "coach_already_assigned",
            "Member sudah memiliki Coach. Gunakan proses pindah Coach terpisah.",
        )
    event_id = assign_coach(
        db,
        uid,
        row.coach_id,
        f"member:{uid}",
        f"website-invitation:{row.id}",
        commit=False,
    )
    event = db.get(AssignmentEvent, event_id)
    result = InvitationJoined(
        invitationId=str(row.id),
        assignmentEventId=str(event_id),
        coach=coach,
        joinedAt=event.created_at,
    )
    db.add(
        CoachInvitationAcceptance(
            member_id=uid,
            invitation_id=row.id,
            event_id=event_id,
            key_hash=digest,
            fingerprint=fingerprint,
            response_json=result.model_dump(mode="json"),
        )
    )
    db.commit()
    return result
