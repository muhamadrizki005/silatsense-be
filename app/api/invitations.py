from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.orm import Session

from app.core.security import check_origin, coach_user, member_user
from app.db.session import get_db
from app.models.entities import User
from app.schemas.domain import DomainErrorOut
from app.schemas.invitations import (
    InvitationCode,
    InvitationCreate,
    InvitationJoined,
    InvitationOut,
    InvitationPage,
    InvitationPreview,
    InvitationQuery,
)
from app.services import invitations

router = APIRouter(
    prefix="/api/v1",
    tags=["Coach invitations"],
    responses={
        code: {"model": DomainErrorOut} for code in (401, 403, 404, 409, 422, 429, 500)
    },
)
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.post(
    "/coach/invitations",
    status_code=201,
    response_model=InvitationOut,
    dependencies=[Depends(check_origin)],
)
def create(
    data: InvitationCreate,
    idempotency_key: Key,
    user: User = Depends(coach_user),
    db: Session = Depends(get_db),
):
    return invitations.create_invitation(db, user, data, idempotency_key)


@router.get("/coach/invitations", response_model=InvitationPage)
def listing(
    query: Annotated[InvitationQuery, Query()],
    user: User = Depends(coach_user),
    db: Session = Depends(get_db),
):
    return invitations.list_invitations(db, user, query)


@router.post(
    "/coach/invitations/{invitation_id}/revoke",
    response_model=InvitationOut,
    dependencies=[Depends(check_origin)],
)
def revoke(
    invitation_id: str, user: User = Depends(coach_user), db: Session = Depends(get_db)
):
    return invitations.revoke_invitation(db, user, invitation_id)


@router.post(
    "/member/coach-invitations/preview",
    response_model=InvitationPreview,
    dependencies=[Depends(check_origin)],
)
def preview(
    data: InvitationCode,
    request: Request,
    user: User = Depends(member_user),
    db: Session = Depends(get_db),
):
    return invitations.preview_invitation(
        db, user, data, request.client.host if request.client else "unknown"
    )


@router.post(
    "/member/coach-invitations/accept",
    response_model=InvitationJoined,
    dependencies=[Depends(check_origin)],
)
def accept(
    data: InvitationCode,
    request: Request,
    idempotency_key: Key,
    user: User = Depends(member_user),
    db: Session = Depends(get_db),
):
    return invitations.accept_invitation(
        db,
        user,
        data,
        idempotency_key,
        request.client.host if request.client else "unknown",
    )
