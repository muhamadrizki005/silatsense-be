from datetime import datetime, timezone
from typing import Literal

from pydantic import Field, field_serializer

from app.schemas.domain import CoachIdentity, DomainModel


class InvitationCreate(DomainModel):
    expiresInDays: int = Field(default=7, ge=1, le=30)


class InvitationCode(DomainModel):
    code: str = Field(min_length=1, max_length=64)


class InvitationQuery(DomainModel):
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=4096)


class InvitationOut(DomainModel):
    id: str
    code: str | None
    status: Literal["active", "expired", "revoked", "invalidated"]
    createdAt: datetime
    expiresAt: datetime
    revokedAt: datetime | None

    @field_serializer("createdAt", "expiresAt", "revokedAt")
    def utc(self, value):
        return (
            value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
            if value
            else None
        )


class InvitationPage(DomainModel):
    items: list[InvitationOut]
    nextCursor: str | None


class InvitationPreview(DomainModel):
    invitationId: str
    coach: CoachIdentity
    expiresAt: datetime
    canJoin: bool
    reason: Literal["coach_already_assigned"] | None
    transferRequired: bool

    @field_serializer("expiresAt")
    def utc(self, value):
        return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


class InvitationJoined(DomainModel):
    invitationId: str
    assignmentEventId: str
    coach: CoachIdentity
    joinedAt: datetime

    @field_serializer("joinedAt")
    def utc(self, value):
        return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
