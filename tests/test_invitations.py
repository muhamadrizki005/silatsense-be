from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta, timezone
import os
from threading import Barrier, Event

import jwt
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.db.session import get_db
from app.main import app
from app.models.entities import (
    AssignmentEvent,
    CoachAssignment,
    CoachInvitation,
    CoachInvitationAcceptance,
    User,
    now,
)
from app.services.assignments import assign_coach
from app.services import invitations

COACH = "/api/v1/coach/invitations"
MEMBER = "/api/v1/member/coach-invitations"


def headers(uid):
    token = jwt.encode(
        {
            "sub": str(uid),
            "type": "access",
            "authVersion": 0,
            "exp": now().replace(tzinfo=timezone.utc) + timedelta(minutes=10),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def invitation_context(client, member):
    factory = contextmanager(app.dependency_overrides[get_db])
    mid = int(client.get("/api/v1/auth/session", headers=member).json()["id"])
    with factory() as db:
        coach = db.scalar(select(User).where(User.role == "COACH"))
        second = User(
            name="Second Coach",
            email="invite-second@example.com",
            role="COACH",
            password_hash=coach.password_hash,
        )
        other = User(
            name="Other Member",
            email="invite-other@example.com",
            role="MEMBER",
            password_hash=coach.password_hash,
        )
        db.add_all([second, other])
        db.commit()
        return dict(
            factory=factory,
            member=mid,
            coach=coach.id,
            second=second.id,
            other=other.id,
            c=headers(coach.id),
            s=headers(second.id),
            m=member,
            o=headers(other.id),
        )


def create(client, ctx, key="create-one", coach="c", days=7):
    return client.post(
        COACH,
        headers={**ctx[coach], "Idempotency-Key": key},
        json={"expiresInDays": days},
    )


def accept(client, ctx, code, key="join-one", member="m"):
    return client.post(
        MEMBER + "/accept",
        headers={**ctx[member], "Idempotency-Key": key},
        json={"code": code},
    )


def counts(ctx):
    with ctx["factory"]() as db:
        return [
            db.scalar(select(func.count()).select_from(t))
            for t in (CoachAssignment, AssignmentEvent, CoachInvitationAcceptance)
        ]


def test_invite_preview_join_uses_existing_assignment_and_roster(
    client, invitation_context, caplog
):
    c = invitation_context
    created = create(client, c)
    assert created.status_code == 201
    invite = created.json()
    assert invite["status"] == "active" and len(invite["code"]) == 19
    listed = client.get(COACH, headers=c["c"]).json()
    assert listed["items"] == [invite] and listed["nextCursor"] is None
    code = invite["code"].lower().replace("-", " ")
    preview = client.post(MEMBER + "/preview", headers=c["m"], json={"code": code})
    assert preview.status_code == 200
    assert preview.json()["coach"] == {
        "id": str(c["coach"]),
        "fullName": "Coach",
        "title": None,
    }
    assert preview.json()["canJoin"] and not preview.json()["transferRequired"]
    assert "email" not in preview.json()["coach"]
    joined = accept(client, c, code)
    assert joined.status_code == 200
    assert joined.json()["joinedAt"].endswith("Z") and counts(c) == [1, 1, 1]
    assert client.get("/api/v1/member/profile", headers=c["m"]).json()["coach"][
        "id"
    ] == str(c["coach"])
    assert client.get("/api/v1/coach/roster", headers=c["c"]).json()["items"][0][
        "profile"
    ]["id"] == str(c["member"])
    with c["factory"]() as db:
        event = db.scalar(select(AssignmentEvent))
        assert event.from_coach_id is None and event.to_coach_id == c["coach"]
        assert (
            event.actor == f"member:{c['member']}"
            and "website-invitation:" in event.reason
        )
        row = db.scalar(select(CoachInvitation))
        assert invite["code"].replace("-", "") not in (
            row.nonce,
            row.code_hash,
            row.fingerprint,
        )
    assert invite["code"] not in caplog.text and code not in caplog.text


def test_replay_and_already_assigned_requires_separate_transfer(
    client, invitation_context
):
    c = invitation_context
    first = create(client, c).json()
    other = create(client, c, coach="s").json()
    joined = accept(client, c, first["code"])
    assert accept(client, c, first["code"].lower()).json() == joined.json()
    assert accept(client, c, other["code"]).json()["code"] == "idempotency_conflict"
    response = accept(client, c, other["code"], key="new-code")
    assert (
        response.status_code == 409
        and response.json()["code"] == "coach_already_assigned"
    )
    preview = client.post(
        MEMBER + "/preview", headers=c["m"], json={"code": other["code"]}
    ).json()
    assert (
        not preview["canJoin"]
        and preview["transferRequired"]
        and preview["reason"] == "coach_already_assigned"
    )
    assert accept(client, c, first["code"], key="new-same-coach").status_code == 409
    assert counts(c) == [1, 1, 1]


def test_revoke_expire_and_replay_does_not_remove_existing_members(
    client, invitation_context
):
    c = invitation_context
    invite = create(client, c).json()
    joined = accept(client, c, invite["code"])
    revoked = client.post(COACH + f"/{invite['id']}/revoke", headers=c["c"])
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    assert (
        client.post(COACH + f"/{invite['id']}/revoke", headers=c["c"]).json()
        == revoked.json()
    )
    assert accept(client, c, invite["code"]).json() == joined.json()
    assert (
        accept(client, c, invite["code"], member="o").json()["code"]
        == "invalid_invitation"
    )
    assert counts(c) == [1, 1, 1]
    new = create(client, c, key="expiring").json()
    with c["factory"]() as db:
        db.get(CoachInvitation, int(new["id"])).expires_at = now() - timedelta(
            seconds=1
        )
        db.commit()
    assert (
        accept(client, c, new["code"], member="o", key="expired").json()["code"]
        == "invalid_invitation"
    )
    assert client.get(COACH, headers=c["c"]).json()["items"][0]["status"] == "expired"


def test_one_code_accepts_multiple_members(client, invitation_context):
    c = invitation_context
    invite = create(client, c).json()
    assert accept(client, c, invite["code"]).status_code == 200
    assert accept(client, c, invite["code"], member="o").status_code == 200
    assert counts(c) == [2, 2, 2]


def test_creation_idempotency_quota_pagination_and_owner_isolation(
    client, invitation_context, monkeypatch
):
    c = invitation_context
    monkeypatch.setattr(settings, "invitation_max_active", 2)
    first = create(client, c).json()
    assert create(client, c).json() == first
    assert create(client, c, days=1).json()["code"] == "idempotency_conflict"
    second = create(client, c, key="two").json()
    assert create(client, c, key="three").json()["code"] == "invitation_quota_exceeded"
    page = client.get(COACH + "?limit=1", headers=c["c"]).json()
    assert page["items"][0]["id"] == second["id"] and page["nextCursor"]
    assert (
        client.get(
            COACH, params={"limit": 1, "cursor": page["nextCursor"]}, headers=c["c"]
        ).json()["items"][0]["id"]
        == first["id"]
    )
    assert (
        client.get(
            COACH, params={"limit": 1, "cursor": page["nextCursor"]}, headers=c["s"]
        ).status_code
        == 422
    )
    assert client.get(COACH, headers=c["s"]).json()["items"] == []
    assert (
        client.post(COACH + f"/{first['id']}/revoke", headers=c["s"]).status_code == 404
    )
    assert client.post(COACH + "/invalid/revoke", headers=c["c"]).status_code == 404
    client.post(COACH + f"/{first['id']}/revoke", headers=c["c"])
    assert create(client, c, key="three").status_code == 201


@pytest.mark.parametrize("scope", ["member", "ip"])
def test_failed_code_attempts_are_limited_across_preview_and_accept(
    client, invitation_context, monkeypatch, scope
):
    c = invitation_context
    monkeypatch.setattr(
        settings,
        "invitation_member_attempts_per_15_minutes",
        2 if scope == "member" else 100,
    )
    monkeypatch.setattr(
        settings, "invitation_ip_attempts_per_15_minutes", 2 if scope == "ip" else 100
    )
    assert (
        client.post(
            MEMBER + "/preview", headers=c["m"], json={"code": "bad-code"}
        ).status_code
        == 422
    )
    assert (
        accept(
            client, c, "A" * 16, member="m" if scope == "member" else "o"
        ).status_code
        == 422
    )
    limited = accept(client, c, "B" * 16)
    assert limited.status_code == 429 and limited.json()["code"] == "rate_limited"
    assert counts(c) == [0, 0, 0]


def test_roles_origin_validation_and_creation_limit(
    client, invitation_context, monkeypatch
):
    c = invitation_context
    assert client.get(COACH).status_code == 401
    assert create(client, c, coach="m").status_code == 403
    assert (
        client.post(
            MEMBER + "/preview", headers=c["c"], json={"code": "A" * 16}
        ).status_code
        == 403
    )
    assert create(client, c, days=31).status_code == 422
    assert create(client, c, key=" ").status_code == 422
    assert (
        client.post(
            COACH,
            headers={
                **c["c"],
                "Idempotency-Key": "cross",
                "Origin": "https://untrusted.invalid",
            },
            json={},
        ).status_code
        == 403
    )
    monkeypatch.setattr(settings, "invitation_creates_per_day", 1)
    assert create(client, c).status_code == 201
    assert create(client, c, key="two").status_code == 429


def test_receipt_failure_rolls_back_assignment_and_history(
    client, invitation_context, monkeypatch
):
    c = invitation_context
    invite = create(client, c).json()

    def fail(**kwargs):
        raise RuntimeError("unlogged private error")

    with monkeypatch.context() as patch:
        patch.setattr(invitations, "InvitationJoined", fail)
        assert accept(client, c, invite["code"]).status_code == 500
    assert counts(c) == [0, 0, 0]
    assert accept(client, c, invite["code"]).status_code == 200


def test_replay_after_transfer_never_restores_old_assignment(
    client, invitation_context
):
    c = invitation_context
    invite = create(client, c).json()
    assert accept(client, c, invite["code"]).status_code == 200
    with c["factory"]() as db:
        assign_coach(db, c["member"], c["second"], "test-admin", "Separate transfer")
    response = accept(client, c, invite["code"])
    assert (
        response.status_code == 409 and response.json()["code"] == "assignment_changed"
    )
    with c["factory"]() as db:
        assert db.get(CoachAssignment, c["member"]).coach_id == c["second"]


def test_secret_rotation_invalidates_old_codes_without_touching_assignment(
    client, invitation_context, monkeypatch
):
    c = invitation_context
    invite = create(client, c).json()
    # Test the service with reauthenticated actors; old bearer tokens expire on rotation.
    monkeypatch.setattr(
        settings, "jwt_secret", "rotated-private-test-key-not-production"
    )
    c["c"], c["m"] = headers(c["coach"]), headers(c["member"])
    row = client.get(COACH, headers=c["c"]).json()["items"][0]
    assert row["status"] == "invalidated" and row["code"] is None
    assert accept(client, c, invite["code"]).json()["code"] == "invalid_invitation"


def test_revoked_auth_during_attempt_counter_does_not_join(
    client, invitation_context, monkeypatch
):
    c = invitation_context
    invite = create(client, c).json()
    original = invitations._attempts

    def revoke(db, user, ip):
        result = original(db, user, ip)
        with c["factory"]() as other:
            other.get(User, c["member"]).auth_version += 1
            other.commit()
        return result

    monkeypatch.setattr(invitations, "_attempts", revoke)
    assert accept(client, c, invite["code"]).status_code == 401
    assert counts(c) == [0, 0, 0]


mysql = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("mysql"),
    reason="Requires disposable MySQL row locks",
)


@mysql
@pytest.mark.parametrize("same", [True, False])
def test_concurrent_accepts_preserve_one_active_coach(client, invitation_context, same):
    c = invitation_context
    first = create(client, c).json()
    other = create(client, c, coach="s").json()
    barrier = Barrier(2)

    def request(code, key):
        barrier.wait(timeout=10)
        return accept(client, c, code, key=key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(request, first["code"], "join"),
            pool.submit(
                request,
                first["code"] if same else other["code"],
                "join" if same else "other",
            ),
        ]
        responses = [f.result(timeout=30) for f in futures]
    assert sorted(r.status_code for r in responses) == (
        [200, 200] if same else [200, 409]
    )
    if same:
        assert responses[0].json() == responses[1].json()
    assert counts(c) == [1, 1, 1]


@mysql
@pytest.mark.parametrize("winner", ["accept", "revoke"])
def test_revoke_and_accept_are_serialized(
    client, invitation_context, monkeypatch, winner
):
    c = invitation_context
    invite = create(client, c).json()
    entered, release, contender_started = Event(), Event(), Event()
    actor = invitations._actor

    def signal_contender(db, uid, version, role):
        if role == ("COACH" if winner == "accept" else "MEMBER"):
            contender_started.set()
        return actor(db, uid, version, role)

    monkeypatch.setattr(invitations, "_actor", signal_contender)
    if winner == "accept":
        original = invitations._lookup

        def hold(*args, **kwargs):
            result = original(*args, **kwargs)
            entered.set()
            assert release.wait(15)
            return result

        monkeypatch.setattr(invitations, "_lookup", hold)
    else:
        original = invitations._out

        def hold(row):
            result = original(row)
            if row.revoked_at:
                entered.set()
                assert release.wait(15)
            return result

        monkeypatch.setattr(invitations, "_out", hold)

    def revoke():
        return client.post(COACH + f"/{invite['id']}/revoke", headers=c["c"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = (
            pool.submit(accept, client, c, invite["code"])
            if winner == "accept"
            else pool.submit(revoke)
        )
        try:
            assert entered.wait(10)
            second = (
                pool.submit(revoke)
                if winner == "accept"
                else pool.submit(accept, client, c, invite["code"])
            )
            assert contender_started.wait(10)
        finally:
            release.set()
        results = [f.result(timeout=30) for f in (first, second)]
    assert [r.status_code for r in results] == (
        [200, 200] if winner == "accept" else [200, 422]
    )
    assert counts(c) == ([1, 1, 1] if winner == "accept" else [0, 0, 0])
