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


def test_user_scores_aggregates_completed_minus_failed(tmp_path):
    repo = PackRepository(tmp_path / "db.sqlite")
    repo.initialize()
    done = repo.get_or_create(spec(pack=1, bot="GoodBot"))
    repo.mark_completed(done.id, tmp_path / "a.epub")
    done2 = repo.get_or_create(spec(pack=2, bot="GoodBot"))
    repo.mark_completed(done2.id, tmp_path / "b.epub")
    failed = repo.get_or_create(spec(pack=3, bot="GoodBot"))
    repo.mark_failed(failed.id, "boom")
    other_channel = repo.get_or_create(PackSpec("undernet", "#Other", "GoodBot", 4, "A - T.epub", "A", "T"))
    repo.mark_completed(other_channel.id, tmp_path / "c.epub")
    bad = repo.get_or_create(spec(pack=5, bot="BadBot"))
    repo.mark_failed(bad.id, "no offer")
    pending = repo.get_or_create(spec(pack=6, bot="PendingBot"))
    repo.mark_downloading(pending.id)
    untouched = repo.get_or_create(spec(pack=7, bot="FreshBot"))
    assert untouched.status == "pending"
    assert repo.user_scores() == {("undernet", "goodbot"): 2, ("undernet", "badbot"): -1}
    repo.close()


def test_user_scores_keeps_networks_separate(tmp_path):
    repo = PackRepository(tmp_path / "db.sqlite")
    repo.initialize()
    a = repo.get_or_create(spec(pack=1, bot="BotX"))
    repo.mark_completed(a.id, tmp_path / "a.epub")
    b = repo.get_or_create(PackSpec("irchighway", "#ebooks", "BotX", 1, "A - T.epub", "A", "T"))
    repo.mark_failed(b.id, "boom")
    assert repo.user_scores() == {("undernet", "botx"): 1, ("irchighway", "botx"): -1}
    repo.close()


def test_user_scores_counts_reopened_completed_pack_only_as_success(tmp_path):
    repo = PackRepository(tmp_path / "db.sqlite")
    repo.initialize()
    rec = repo.get_or_create(spec(pack=1, bot="BotY"))
    repo.mark_failed(rec.id, "timeout")
    reopened = repo.get_or_create(spec(pack=1, bot="BotY"))
    repo.mark_completed(reopened.id, tmp_path / "a.epub")
    assert repo.user_scores() == {("undernet", "boty"): 1}
    repo.close()
