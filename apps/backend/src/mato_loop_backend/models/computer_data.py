from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from mato_loop_backend.db.base import Base


class ComputerSessionData(Base):
    __tablename__ = "computer_session_data"

    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(nullable=False)
    # The resource identity survives deletion. A null reference makes cleanup due.
    live_session_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL"), index=True,
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_computer_session_data_pending", agent_id, last_attempt_at,
              postgresql_where=live_session_id.is_(None)),
    )
