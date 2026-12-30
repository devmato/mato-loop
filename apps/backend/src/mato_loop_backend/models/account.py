from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

from mato_loop_backend.db.base import Base


class UserGroup(Base):
    __tablename__ = "user_groups"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    permissions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (Index("uq_user_groups_name_ci", func.lower(name), unique=True),)


class GroupChange(Base):
    __tablename__ = "group_changes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actor_id: Mapped[UUID]
    group_id: Mapped[str] = mapped_column(String(36))
    user_id: Mapped[UUID | None]
    changes: Mapped[dict[str, Any]] = mapped_column(JSONB)


class UserAccount(Base):
    __tablename__ = "user_accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(120), nullable=False)
    __table_args__ = (
        Index("uq_user_accounts_username_ci", func.lower(username), unique=True),
    )
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    group_id: Mapped[str] = mapped_column(
        ForeignKey("user_groups.id"), default="user", server_default="user", index=True
    )

    @hybrid_property
    def is_admin(self) -> bool:
        return self.group_id == "admin"

    @is_admin.inplace.setter
    def _set_admin(self, value: bool) -> None:
        self.group_id = "admin" if value else "user"

    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    debug_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    debug_token_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LoginSession(Base):
    __tablename__ = "login_sessions"
    __table_args__ = (
        CheckConstraint("scope IN ('browser', 'outlook')", name="login_session_scope"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    scope: Mapped[str] = mapped_column(
        String(20), nullable=False, default="browser", server_default=text("'browser'")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Credential(Base):
    __tablename__ = "credentials"
    __table_args__ = (
        CheckConstraint(
            "kind != 'personal_variable' OR user_id IS NOT NULL",
            name="personal_variable_owner_required",
        ),
        Index(
            "uq_credentials_personal_variable_name_ci",
            "user_id",
            text("lower(label)"),
            unique=True,
            postgresql_where=text("kind = 'personal_variable'"),
        ),
        Index(
            "uq_credentials_mcp_oauth_integration",
            "user_id",
            text("(metadata ->> 'integration_id')"),
            unique=True,
            postgresql_where=text(
                "kind = 'mcp.oauth' AND metadata ? 'integration_id'"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(80), nullable=False)
    label: Mapped[str] = mapped_column(String(160), nullable=False)
    encrypted_payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
