"""Pack repository backed by SQLite."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from sqlalchemy import Engine, case, create_engine, func, select, update
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from bookarr.models import Base, PackRecord

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


@dataclass(frozen=True)
class PackSpec:
    """Identifying details for a pack offered by a search bot."""

    network: str
    channel: str
    bot: str
    pack_number: int
    filename: str
    author: str | None
    title: str | None


class PackRepository:
    """Persist pack history and the pending download queue."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path
        self._engine: Engine = create_engine(URL.create("sqlite", database=str(database_path)))
        self._session_factory: sessionmaker[Session] = sessionmaker(bind=self._engine, expire_on_commit=False)

    def initialize(self) -> None:
        """Create the schema and reset interrupted downloads to pending."""
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        Base.metadata.create_all(self._engine)
        with self._session_factory() as session:
            session.execute(
                update(PackRecord)
                .where(PackRecord.status == "downloading")
                .values(status="pending", updated_at=datetime.now(UTC))
            )
            session.commit()

    def get_or_create(self, spec: PackSpec) -> PackRecord:
        """Return the record for a pack, creating or reopening it as needed."""
        bot_key = spec.bot.casefold()
        with self._session_factory() as session:
            record = session.scalar(
                select(PackRecord).where(
                    PackRecord.network == spec.network,
                    PackRecord.channel == spec.channel,
                    PackRecord.bot == bot_key,
                    PackRecord.pack_number == spec.pack_number,
                )
            )
            if record is None:
                record = PackRecord(
                    network=spec.network,
                    channel=spec.channel,
                    bot=bot_key,
                    pack_number=spec.pack_number,
                    filename=spec.filename,
                    author=spec.author,
                    title=spec.title,
                    status="pending",
                    attempts=0,
                )
                session.add(record)
            elif record.status == "failed":
                record.status = "pending"
                record.last_error = None
                if spec.filename is not None:
                    record.filename = spec.filename
                if spec.author is not None:
                    record.author = spec.author
                if spec.title is not None:
                    record.title = spec.title
            session.commit()
            return record

    def mark_downloading(self, record_id: int, *, preserve_completed: bool = False) -> PackRecord:
        """Mark a pack as downloading and increment its attempt count.

        When ``preserve_completed`` is set and the record is already completed, its completed
        status and destination stay intact until a replacement download succeeds.
        """
        with self._session_factory() as session:
            record = self._get_record(session, record_id)
            if not (preserve_completed and record.status == "completed"):
                record.status = "downloading"
            record.attempts += 1
            record.updated_at = datetime.now(UTC)
            session.commit()
            return record

    def mark_completed(
        self,
        record_id: int,
        destination_path: Path,
        *,
        filename: str | None = None,
        author: str | None = None,
        title: str | None = None,
    ) -> None:
        """Mark a pack as completed and record its destination and optional current metadata."""
        with self._session_factory() as session:
            record = self._get_record(session, record_id)
            record.status = "completed"
            if filename is not None:
                record.filename = filename
                record.author = author
                record.title = title
            record.destination_path = str(destination_path)
            record.last_error = None
            session.commit()

    def mark_failed(self, record_id: int, error: str, *, preserve_completed: bool = False) -> None:
        """Mark a pack as failed and record the error, keeping a completed record's status when
        ``preserve_completed`` is set.
        """
        with self._session_factory() as session:
            record = self._get_record(session, record_id)
            if preserve_completed and record.status == "completed":
                record.last_error = error
                session.commit()
                return
            record.status = "failed"
            record.last_error = error
            session.commit()

    def is_completed(self, *, network: str, channel: str, bot: str, pack_number: int) -> bool:
        """Return whether the identified pack has completed."""
        with self._session_factory() as session:
            status = session.scalar(
                select(PackRecord.status).where(
                    PackRecord.network == network,
                    PackRecord.channel == channel,
                    PackRecord.bot == bot.casefold(),
                    PackRecord.pack_number == pack_number,
                )
            )
            return status == "completed"

    def list_pending(self) -> list[PackRecord]:
        """Return pending packs ordered by id.

        Pending rows are retried only when a matching candidate reappears in a later search; the
        runner does not dispatch pending rows independently of a fresh search result.
        """
        with self._session_factory() as session:
            records = session.scalars(select(PackRecord).where(PackRecord.status == "pending").order_by(PackRecord.id))
            return list(records)

    def user_scores(self) -> dict[tuple[str, str], int]:
        """Return completed-minus-failed pack counts keyed by (network, stored bot)."""
        completed = func.sum(case((PackRecord.status == "completed", 1), else_=0))
        failed = func.sum(case((PackRecord.status == "failed", 1), else_=0))
        statement = (
            select(PackRecord.network, PackRecord.bot, (completed - failed).label("score"))
            .where(PackRecord.status.in_(("completed", "failed")))
            .group_by(PackRecord.network, PackRecord.bot)
        )
        with self._session_factory() as session:
            rows: Iterable[tuple[object, object, object]] = session.execute(statement)
            return {(cast("str", network), cast("str", bot)): cast("int", score) for network, bot, score in rows}

    def close(self) -> None:
        """Dispose of the database engine."""
        self._engine.dispose()

    @staticmethod
    def _get_record(session: Session, record_id: int) -> PackRecord:
        record = session.get(PackRecord, record_id)
        if record is None:
            raise LookupError(f"pack record {record_id} not found")
        return record
