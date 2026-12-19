import pytest
from sqlalchemy import inspect

from bookarr.db import PackRepository, PackSpec
from bookarr.models import PACK_STATUSES, PackRecord

pytestmark = pytest.mark.unit


def spec(pack=101, bot="bot1"):
    return PackSpec(
        network="undernet",
        channel="#Bookz",
        bot=bot,
        pack_number=pack,
        filename="Author - Title.epub",
        author="Author",
        title="Title",
    )


def test_schema_and_pending_lifecycle(tmp_path):
    repo = PackRepository(tmp_path / "db" / "Bookarr.db")
    repo.initialize()
    assert "packs" in inspect(repo._engine).get_table_names()  # noqa: SLF001
    assert PACK_STATUSES == ("pending", "downloading", "completed", "failed")
    record = repo.get_or_create(spec())
    assert isinstance(record, PackRecord)
    assert record.status == "pending" and record.attempts == 0
    downloading = repo.mark_downloading(record.id)
    assert downloading.status == "downloading" and downloading.attempts == 1
    repo.mark_failed(record.id, "timeout")
    assert repo.list_pending() == []
    reopened = repo.get_or_create(spec())
    assert reopened.status == "pending" and reopened.id == record.id
    repo.mark_downloading(record.id)
    dest = tmp_path / "out.epub"
    repo.mark_completed(record.id, dest)
    assert repo.is_completed(network="undernet", channel="#Bookz", bot="bot1", pack_number=101)
    completed = repo.get_or_create(spec())
    assert completed.status == "completed" and completed.destination_path == str(dest)
    repo.close()


def test_initialize_resets_downloading_and_unique_key(tmp_path):
    path = tmp_path / "db.sqlite"
    repo = PackRepository(path)
    repo.initialize()
    record = repo.get_or_create(spec())
    repo.mark_downloading(record.id)
    assert repo.list_pending() == []
    assert repo.get_or_create(spec()).id == record.id
    other = repo.get_or_create(spec(pack=102))
    assert other.id != record.id
    repo.close()
    reopened = PackRepository(path)
    reopened.initialize()
    # Both rows are pending after initialize: the reset downloading row and the untouched row.
    assert [r.id for r in reopened.list_pending()] == [record.id, other.id]
    reopened.mark_failed(record.id, "boom")
    assert reopened.get_or_create(spec()).last_error is None
    reopened.close()


def test_get_or_create_matches_bot_case_insensitively(tmp_path):
    repo = PackRepository(tmp_path / "db.sqlite")
    repo.initialize()
    first = repo.get_or_create(spec(bot="BotOne"))
    second = repo.get_or_create(spec(bot="botone"))
    assert first.id == second.id
    assert second.bot == "botone"
    assert repo.is_completed(network="undernet", channel="#Bookz", bot="BOTONE", pack_number=101) is False
    repo.close()


def test_initialize_handles_special_characters_in_database_path(tmp_path):
    for name in ("what?name.sqlite", "space%20dir.sqlite"):
        path = tmp_path / name
        repo = PackRepository(path)
        repo.initialize()
        assert path.exists()
        repo.close()
