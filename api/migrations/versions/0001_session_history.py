"""Create sessions, command history, and saved imaging references."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_session_history"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("view", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_sessions"),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
        sa.CheckConstraint("revision >= 0", name="ck_sessions_revision"),
        sa.CheckConstraint("jsonb_typeof(view) = 'object'", name="ck_sessions_view_object"),
    )
    op.create_table(
        "case_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("command_id", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("request", postgresql.JSONB(), nullable=False),
        sa.Column("action", postgresql.JSONB(), nullable=False),
        sa.Column("outcome", postgresql.JSONB(), nullable=False),
        sa.Column("resulting_revision", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_case_events"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], name="fk_case_events_session_id", ondelete="CASCADE"),
        sa.UniqueConstraint("session_id", "command_id", name="uq_case_events_session_id_command_id"),
        sa.UniqueConstraint("session_id", "id", name="uq_case_events_session_id_id"),
        sa.CheckConstraint("resulting_revision >= 0", name="ck_case_events_resulting_revision"),
        sa.CheckConstraint(
            "jsonb_typeof(request) = 'object' AND jsonb_typeof(action) = 'object' "
            "AND jsonb_typeof(outcome) = 'object'",
            name="ck_case_events_json_objects",
        ),
    )
    op.create_table(
        "saved_references",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("captured_revision", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_saved_references"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["sessions.id"], name="fk_saved_references_session_id", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "event_id"], ["case_events.session_id", "case_events.id"],
            name="fk_saved_references_session_id_event_id", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("event_id", name="uq_saved_references_event_id"),
        sa.CheckConstraint("captured_revision >= 0", name="ck_saved_references_captured_revision"),
        sa.CheckConstraint("jsonb_typeof(payload) = 'object'", name="ck_saved_references_payload_object"),
    )
    op.create_index("ix_saved_references_report", "saved_references", ["session_id", "created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_saved_references_report", table_name="saved_references")
    op.drop_table("saved_references")
    op.drop_table("case_events")
    op.drop_table("sessions")
