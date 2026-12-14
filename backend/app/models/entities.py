from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


def new_id() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Record:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime().with_variant(DATETIME(fsp=6), "mysql"), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime().with_variant(DATETIME(fsp=6), "mysql"), default=now, onupdate=now)


class User(Record, Base):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(String(32), unique=True)
    password_hash: Mapped[str] = mapped_column(String(128))


class Conversation(Record, Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversation_owner_updated", "user_id", "updated_at"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))


class AgentRun(Record, Base):
    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_run_conversation_status", "conversation_id", "status"),)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(20))
    error_code: Mapped[str | None] = mapped_column(String(48))
    duration_ms: Mapped[int | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    interrupt_id: Mapped[str | None] = mapped_column(String(64))
    waiting_payload: Mapped[dict | None] = mapped_column(JSON)
    active_slot: Mapped[str | None] = mapped_column(
        String(36), unique=True,
    )


class Message(Record, Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_message_conversation_created", "conversation_id", "created_at", "id"),
        UniqueConstraint("run_id", "role", name="uq_message_run_role"),
    )
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    asset_ids: Mapped[list] = mapped_column(JSON, default=list)
    report: Mapped[dict | None] = mapped_column(JSON, default=None)


class Asset(Record, Base):
    __tablename__ = "assets"
    __table_args__ = (Index("ix_asset_owner_created", "user_id", "created_at"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    parent_asset_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="RESTRICT"), index=True
    )
    original_filename: Mapped[str] = mapped_column(String(240))
    storage_key: Mapped[str] = mapped_column(String(128), unique=True)
    file_size: Mapped[int]
    width: Mapped[int]
    height: Mapped[int]
    format: Mapped[str] = mapped_column(String(12))
    kind: Mapped[str] = mapped_column(String(16))
    details: Mapped[dict | None] = mapped_column(JSON, default=None)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class DocumentRecord(Record, Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (Index("ix_document_owner_created", "user_id", "created_at"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    original_filename: Mapped[str] = mapped_column(String(240))
    storage_key: Mapped[str] = mapped_column(String(128), unique=True)
    file_size: Mapped[int]
    status: Mapped[str] = mapped_column(String(20))
    page_count: Mapped[int | None]
    chunk_count: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(String(48))


class ToolExecution(Record, Base):
    __tablename__ = "tool_execution_logs"
    __table_args__ = (Index("ix_tool_run_created", "run_id", "created_at"),)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    tool_name: Mapped[str] = mapped_column(String(64))
    task_id: Mapped[str | None] = mapped_column(String(24))
    tool_call_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(20))
    duration_ms: Mapped[int]
    error_code: Mapped[str | None] = mapped_column(String(48))

