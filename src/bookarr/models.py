"""SQLAlchemy models for Bookarr."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PACK_STATUSES = ("pending", "downloading", "completed", "failed")


def _utc_now() -> datetime:
    """Return the current timezone-aware UTC time."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base for Bookarr database models."""


class PackRecord(Base):
    """A pack tracked in the download queue and history."""

    __tablename__ = "packs"
    __table_args__ = (UniqueConstraint("network", "channel", "bot", "pack_number", name="uq_packs_pack"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    network: Mapped[str]
    channel: Mapped[str]
    bot: Mapped[str]
    pack_number: Mapped[int]
    filename: Mapped[str]
    author: Mapped[str | None]
    title: Mapped[str | None]
    destination_path: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, onupdate=_utc_now)
