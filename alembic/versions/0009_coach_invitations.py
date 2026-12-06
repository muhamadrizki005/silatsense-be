"""Website coach invitations and atomic acceptance receipts."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    timestamp = sa.DateTime().with_variant(DATETIME(fsp=6), "mysql")
    op.create_table(
        "coach_invitations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("coach_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("nonce", sa.String(32), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("revoked_at", timestamp, nullable=True),
        sa.UniqueConstraint("coach_id", "key_hash", name="uq_invitation_coach_key"),
    )
    op.create_index("ix_coach_invitations_coach_id", "coach_invitations", ["coach_id"])
    op.create_table(
        "coach_invitation_acceptances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("member_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column(
            "invitation_id",
            sa.Integer(),
            sa.ForeignKey("coach_invitations.id"),
            nullable=False,
        ),
        sa.Column(
            "event_id",
            sa.Integer(),
            sa.ForeignKey("assignment_events.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("response_json", sa.JSON(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.UniqueConstraint(
            "member_id", "key_hash", name="uq_invitation_accept_member_key"
        ),
    )
    op.create_index(
        "ix_coach_invitation_acceptances_member_id",
        "coach_invitation_acceptances",
        ["member_id"],
    )


def downgrade():
    # Assignment rows/history remain valid when invitation endpoints are removed.
    op.drop_table("coach_invitation_acceptances")
    op.drop_table("coach_invitations")
