import os
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint, DateTime, Engine, ForeignKey, ForeignKeyConstraint, Index,
    MetaData, String, Text, UniqueConstraint, create_engine, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

DEFAULT_DATABASE_URL = "postgresql+psycopg://"  # Use libpq's PG* environment or local defaults.


def resolve_database_url(database_url: str | None = None) -> str:
    if database_url is not None:
        return database_url
    return os.environ.get("SCRUBVIEW_DATABASE_URL") or DEFAULT_DATABASE_URL


def create_db_engine(database_url: str | None = None) -> Engine:
    return create_engine(resolve_database_url(database_url), pool_pre_ping=True)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={
        "pk": "pk_%(table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "fk": "fk_%(table_name)s_%(column_0_N_name)s",
    })


class DemoSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("revision >= 0", name="ck_sessions_revision"),
        CheckConstraint("jsonb_typeof(view) = 'object'", name="ck_sessions_view_object"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    case_id: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(server_default=text("0"))
    view: Mapped[dict[str, Any]] = mapped_column(JSONB)


class CaseEvent(Base):
    __tablename__ = "case_events"
    __table_args__ = (
        UniqueConstraint("session_id", "command_id"),
        # PostgreSQL requires a matching unique key for the reference's composite FK.
        UniqueConstraint("session_id", "id"),
        CheckConstraint("resulting_revision >= 0", name="ck_case_events_resulting_revision"),
        CheckConstraint(
            "jsonb_typeof(request) = 'object' AND jsonb_typeof(action) = 'object' "
            "AND jsonb_typeof(outcome) = 'object'",
            name="ck_case_events_json_objects",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    command_id: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    request: Mapped[dict[str, Any]] = mapped_column(JSONB)
    action: Mapped[dict[str, Any]] = mapped_column(JSONB)
    outcome: Mapped[dict[str, Any]] = mapped_column(JSONB)
    resulting_revision: Mapped[int]


class SavedReference(Base):
    __tablename__ = "saved_references"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "event_id"], ["case_events.session_id", "case_events.id"], ondelete="CASCADE",
        ),
        CheckConstraint("captured_revision >= 0", name="ck_saved_references_captured_revision"),
        CheckConstraint("jsonb_typeof(payload) = 'object'", name="ck_saved_references_payload_object"),
        Index("ix_saved_references_report", "session_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    event_id: Mapped[UUID] = mapped_column(unique=True)
    captured_revision: Mapped[int]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
