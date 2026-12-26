"""Unit tests for Bookarr runner destination naming and single-candidate downloads."""

import errno
import socket
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from loguru import logger

from bookarr.config import load_config
from bookarr.db import PackRepository, PackSpec
from bookarr.events import ChannelKick, IrcMessage
from bookarr.irc_client import IrcError
from bookarr.queue import RequestPacer
from bookarr.runner import PackResult, download_candidate, resolve_destination
from bookarr.search import Candidate
from bookarr.xdcc import DccOffer, XdccError, download_offer
from tests.fakes import FakeIrcGateway

pytestmark = pytest.mark.unit


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleeper(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def candidate(**overrides: Any) -> Candidate:
    values: dict[str, Any] = {
        "network": "undernet",
        "channel": "#Bookz",
        "bot": "bot1",
        "pack_number": 101,
        "filename": "Author - Title.epub",
        "title": "Title",
        "author": "Author",
    }
    values.update(overrides)
    return Candidate(**values)


def make_env(tmp_path):
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    ft = FakeTime()
    pacer = RequestPacer(cfg.wait, clock=ft.clock, sleeper=ft.sleeper)
    return cfg, irc, repo, pacer, ft


def test_resolve_destination():
    out = Path("/out")
    pattern = "%a/%a - %t.%e"
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title: 1",
            extension=".epub",
            output_dir=out,
            output_pattern=pattern,
        )
        == out / "Author" / "Author - Title_ 1.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author=None,
            title="Title",
            extension="epub",
            output_dir=out,
            output_pattern=pattern,
        )
        == out / "Unknown Author" / "Unknown Author - Title.epub"
    )
    assert resolve_destination(
        mode="backlog",
        author=None,
        title="Title",
        extension=".epub",
        output_dir=out,
        author_dir=Path("/lib/Author"),
        output_pattern=pattern,
    ) == Path("/lib/Author/Unknown Author - Title.epub")


def test_resolve_destination_backlog_requires_author_dir():
    with pytest.raises(ValueError):
        resolve_destination(
            mode="backlog",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=Path("/out"),
            output_pattern="%a/%a - %t.%e",
        )


def test_resolve_destination_lowercases_extension():
    assert resolve_destination(
        mode="search",
        author="Author",
        title="Title",
        extension="EPUB",
        output_dir=Path("/out"),
        output_pattern="%a/%a - %t.%e",
    ) == Path("/out/Author/Author - Title.epub")


def test_download_candidate_success_metadata_naming(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "\x01DCC SEND raw.epub 2130706433 5000 4\x01")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Meta Author", "Meta Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result == PackResult(True, tmp_path / "downloads" / "Meta Author" / "Meta Author - Meta Title.epub")
    assert result.destination_path is not None
    assert result.destination_path.read_bytes() == b"data"
    assert repo.is_completed(network="undernet", channel="#Bookz", bot="bot1", pack_number=101)
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]


def test_download_candidate_existing_destination_is_not_overwritten(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND x.epub 127.0.0.1 5000 4")
    )
    dest_dir = tmp_path / "downloads"
    dest_dir.mkdir()
    existing = dest_dir / "Meta Author" / "Meta Author - Meta Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"original")

    def fake_download(offer, dest, idle):
        p = dest / ".tmp.part"
        p.write_bytes(b"new")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=dest_dir,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Meta Author", "Meta Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.skipped and existing.read_bytes() == b"original"
    assert not any(p.suffix == ".part" for p in dest_dir.iterdir())


def test_download_candidate_retries_with_backoff_then_fails(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, wait=replace(cfg.wait, download_seconds=1, dcc_offer_seconds=0.5))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def failing_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        raise XdccError("transfer failed")

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=failing_download,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success and result.error == "transfer failed"
    assert len(irc.sent) == 4
    assert ft.sleeps.count(10.0) == 1 and ft.sleeps.count(20.0) == 1 and ft.sleeps.count(40.0) == 1


def test_download_candidate_does_not_retry_when_no_dcc_offer(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, wait=replace(cfg.wait, download_seconds=1, dcc_offer_seconds=0.5))
    irc.script = lambda n, t, text: None
    warnings: list[str] = []
    handler_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        result = download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=lambda o, d, i: Path("unused"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert not result.success and result.error == "no DCC offer received"
    assert len(irc.sent) == 1
    assert ft.sleeps == []
    assert any("after 1 attempt(s)" in line for line in warnings)
    with sqlite3.connect(cfg.database.path) as connection:
        record = connection.execute("SELECT status, last_error, attempts FROM packs").fetchone()
    assert record == ("failed", "no DCC offer received", 1)


def test_download_candidate_skips_completed_pack(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Author", "Title"))
    done = tmp_path / "done.epub"
    done.write_bytes(b"x")
    repo.mark_completed(rec.id, done)
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path,
        mode="search",
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.destination_path == tmp_path / "done.epub" and irc.sent == []


def test_download_candidate_does_not_skip_completed_record_with_different_filename(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Other.epub", "Author", "Title"))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    done = downloads / "done.epub"
    done.write_bytes(b"old")
    repo.mark_completed(rec.id, done)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and not result.skipped
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    stored = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Author", "Title"))
    assert stored.filename == "Author - Title.epub"
    second = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert second.success and second.skipped
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]


def test_download_candidate_failed_filename_mismatch_preserves_completed_record(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(
        cfg,
        wait=replace(cfg.wait, dcc_offer_seconds=0.1),
        retry=replace(cfg.retry, pack_retries=0),
    )
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Other.epub", "Author", "Title"))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    done = downloads / "done.epub"
    done.write_bytes(b"old")
    repo.mark_completed(rec.id, done)
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=lambda o, d, i: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    stored = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Other.epub", "Author", "Title"))
    assert stored.status == "completed"
    assert stored.filename == "Other.epub"
    assert stored.destination_path == str(done)
    assert stored.last_error is not None


def test_download_candidate_failed_cross_library_replacement_preserves_completed_record(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(
        cfg,
        wait=replace(cfg.wait, dcc_offer_seconds=0.1),
        retry=replace(cfg.retry, pack_retries=0),
    )
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Author", "Title"))
    library_a = tmp_path / "lib_a"
    library_a.mkdir()
    done = library_a / "done.epub"
    done.write_bytes(b"old")
    repo.mark_completed(rec.id, done)
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "lib_b",
        mode="search",
        downloader=lambda o, d, i: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    stored = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Author", "Title"))
    assert stored.status == "completed"
    assert stored.filename == "Author - Title.epub"
    assert stored.destination_path == str(done)
    assert stored.last_error is not None


def test_download_candidate_replacement_updates_author_title(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Old.epub", "Old Author", "Old Title"))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    done = downloads / "old.epub"
    done.write_bytes(b"old")
    repo.mark_completed(rec.id, done)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    replacement = candidate(filename="New.epub", author="New Author", title="New Title")
    result = download_candidate(
        replacement,
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: (None, None),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and not result.skipped
    stored = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "New.epub", "New Author", "New Title"))
    assert stored.filename == "New.epub"
    assert stored.author == "New Author" and stored.title == "New Title"


def test_download_candidate_replacement_clears_author_when_none(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Old.epub", "Old Author", "Old Title"))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    done = downloads / "old.epub"
    done.write_bytes(b"old")
    repo.mark_completed(rec.id, done)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    replacement = candidate(filename="New Title.epub", author=None, title="New Title")
    result = download_candidate(
        replacement,
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: (None, None),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and not result.skipped
    stored = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "New Title.epub", None, "New Title"))
    assert stored.filename == "New Title.epub"
    assert stored.author is None and stored.title == "New Title"


def test_download_candidate_logs_successful_request_after_send(tmp_path):
    from loguru import logger

    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: (
        irc.events.append(IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))
        if text == "xdcc send #101"
        else None
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"data")
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="INFO")
    try:
        result = download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=fake_download,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert result.success
    assert any("download request sent" in line and "xdcc send #101" in line for line in logged)


def test_download_candidate_metadata_failure_and_extension_fallback(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    def broken_metadata(path):
        raise RuntimeError("boom")

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=broken_metadata,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result == PackResult(True, tmp_path / "downloads" / "Author" / "Author - Title.epub")


def test_download_candidate_ignores_unrelated_events_before_offer(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)

    def on_send(network, target, text):
        if text == "xdcc send #101":
            irc.events.append(ChannelKick("undernet", "#Bookz"))
            irc.events.append(IrcMessage("undernet", "otherbot", "bookarr", "DCC SEND bad.epub 127.0.0.1 5000 4"))
            irc.events.append(IrcMessage("irchighway", "bot1", "bookarr", "DCC SEND bad.epub 127.0.0.1 5000 4"))
            irc.events.append(IrcMessage("undernet", "bot1", "bookarr", "not a dcc line"))
            irc.events.append(IrcMessage("undernet", "bot1", "bookarr", "DCC SEND good.epub 127.0.0.1 5000 4"))

    irc.script = on_send

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result == PackResult(True, tmp_path / "downloads" / "Author" / "Author - Title.epub")


def test_download_candidate_cleans_temp_when_placement_fails(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    created: list[Path] = []

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"data")
        created.append(path)
        return path

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="backlog",
        author_dir=None,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert created and not created[0].exists()


def test_resolve_destination_sanitizes_extension():
    out = Path("/out")
    pattern = "%a/%a - %t.%e"
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub*",
            output_dir=out,
            output_pattern=pattern,
        )
        == out / "Author" / "Author - Title."
    )
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern=pattern,
        )
        == out / "Author" / "Author - Title.epub"
    )


def test_download_candidate_rejects_unsupported_offer_suffix(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.txt 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


def test_download_candidate_does_not_retry_offer_in_non_allowed_format(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, wait=replace(cfg.wait, download_seconds=1, dcc_offer_seconds=0.5))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.mobi 127.0.0.1 5000 4")
    )
    warnings: list[str] = []
    handler_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        result = download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=lambda offer, dest, idle: Path("unused"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert not result.success
    assert "not an allowed download format" in (result.error or "")
    assert len(irc.sent) == 1
    assert ft.sleeps == []
    assert any("after 1 attempt(s)" in line for line in warnings)
    with sqlite3.connect(cfg.database.path) as connection:
        record = connection.execute("SELECT status, last_error, attempts FROM packs").fetchone()
    assert record[0] == "failed" and record[2] == 1
    assert "not an allowed download format" in record[1]


def test_download_candidate_drains_stale_dcc_offer_before_request(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.events.append(IrcMessage("undernet", "bot1", "bookarr", "DCC SEND stale.epub 127.0.0.1 5000 4"))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND fresh.epub 127.0.0.1 5000 4")
    )
    seen: list[str] = []

    def fake_download(offer, dest, idle):
        seen.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp"
        path.write_bytes(b"data")
        return path

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert seen == ["fresh.epub"]


def test_download_candidate_cleans_temp_on_keyboard_interrupt(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    created: list[Path] = []

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"data")
        created.append(path)
        return path

    def interrupted_metadata(path):
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=fake_download,
            metadata_reader=interrupted_metadata,
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    assert created and not created[0].exists()


def test_download_candidate_accepts_case_variant_bot_sender(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "Bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    result = download_candidate(
        candidate(bot="bot1"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success


def test_resolve_destination_limits_filename_bytes():
    out = Path("/out")
    title = "é" * 200
    pattern = "%a/%a - %t.%e"
    dest = resolve_destination(
        mode="search",
        author="Author",
        title=title,
        extension=".epub",
        output_dir=out,
        output_pattern=pattern,
    )
    assert len(dest.name.encode("utf-8")) <= 255 and dest.name.endswith(".epub")
    backlog = resolve_destination(
        mode="backlog",
        author=None,
        title=title,
        extension=".epub",
        output_dir=out,
        author_dir=Path("/lib"),
        output_pattern=pattern,
    )
    assert len(backlog.name.encode("utf-8")) <= 255 and backlog.name.endswith(".epub")


def test_download_candidate_logs_pack_failure_after_retries(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    logged: list[str] = []

    def failing_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        raise XdccError("transfer failed")

    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        result = download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=failing_download,
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert not result.success
    assert len(irc.sent) == 4
    assert any("after 4 attempt(s)" in line for line in logged)
    assert any("pack" in line.lower() and "failed" in line.lower() for line in logged)
    assert any("Author - Title.epub" in line for line in logged)


def test_download_candidate_retries_transfer_then_stops_on_no_dcc_offer(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, wait=replace(cfg.wait, download_seconds=1, dcc_offer_seconds=0.5))
    sends = 0

    def script(network, target, text):
        nonlocal sends
        sends += 1
        if sends == 1:
            irc.events.append(IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = script

    def failing_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        raise XdccError("transfer failed")

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        result = download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=failing_download,
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert not result.success and result.error == "no DCC offer received"
    assert len(irc.sent) == 2
    assert ft.sleeps.count(10.0) == 1
    assert any("after 2 attempt(s)" in line for line in logged)
    with sqlite3.connect(cfg.database.path) as connection:
        record = connection.execute("SELECT status, last_error, attempts FROM packs").fetchone()
    assert record == ("failed", "no DCC offer received", 2)


def test_resolve_destination_replaces_slashes_in_display_names():
    out = Path("/out")
    pattern = "%a/%a - %t.%e"
    assert (
        resolve_destination(
            mode="search",
            author="AC/DC",
            title="Frost/Nixon",
            extension=".epub",
            output_dir=out,
            output_pattern=pattern,
        )
        == out / "AC_DC" / "AC_DC - Frost_Nixon.epub"
    )
    assert resolve_destination(
        mode="backlog",
        author=None,
        title="Frost/Nixon",
        extension=".epub",
        output_dir=out,
        author_dir=Path("/lib"),
        output_pattern=pattern,
    ) == Path("/lib/Unknown Author - Frost_Nixon.epub")


def test_resolve_destination_expands_pattern_tokens_and_literals():
    out = Path("/out")
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%t by %a.%e",
        )
        == out / "Author" / "Title by Author.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern="%a 100%%/%t.%e",
        )
        == out / "Author 100%" / "Title.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern="%%a/%e",
        )
        == out / "%a" / "epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author="A, B",
            title="T",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%a - %t.%e",
        )
        == out / "A, B" / "A, B - T.epub"
    )


def test_resolve_destination_sanitises_token_values_as_single_components():
    out = Path("/out")
    assert (
        resolve_destination(
            mode="search",
            author="../Evil",
            title="Frost/Nixon",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%a - %t.%e",
        )
        == out / "_Evil" / "_Evil - Frost_Nixon.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author="Back\\Slash?",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%a - %t.%e",
        )
        == out / "Back_Slash_" / "Back_Slash_ - Title.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author=None,
            title="",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%a - %t.%e",
        )
        == out / "Unknown Author" / "Unknown Author - unknown.epub"
    )


def test_download_candidate_copies_across_devices_for_absolute_pattern(tmp_path, monkeypatch):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    destination = tmp_path / "other" / "Author - Title.epub"
    cfg = replace(cfg, search=replace(cfg.search, output_pattern=str(tmp_path / "other" / "%a - %t.%e")))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    temp_path = tmp_path / "downloads" / ".part.tmp"

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        temp_path.write_bytes(b"data")
        temp_path.chmod(0o640)
        return temp_path

    original_replace = Path.replace

    def fake_replace(self, target):
        if self == temp_path and Path(target) == destination:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fake_replace)
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.destination_path == destination
    assert destination.read_bytes() == b"data"
    assert destination.stat().st_mode & 0o777 == 0o640
    assert not temp_path.exists()


def test_download_candidate_copies_across_devices_with_long_destination_name(tmp_path, monkeypatch):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    destination = tmp_path / "other" / ("A" * 250 + ".epub")
    cfg = replace(cfg, search=replace(cfg.search, output_pattern=str(tmp_path / "other" / "%a.%e")))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    temp_path = tmp_path / "downloads" / ".part.tmp"

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        temp_path.write_bytes(b"data")
        return temp_path

    original_replace = Path.replace

    def fake_replace(self, target):
        if self == temp_path and Path(target) == destination:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fake_replace)
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("A" * 300, "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.destination_path == destination
    assert destination.read_bytes() == b"data"


def test_download_candidate_cleans_staging_on_copy_oserror(tmp_path, monkeypatch):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    destination = tmp_path / "other" / "Author - Title.epub"
    cfg = replace(cfg, search=replace(cfg.search, output_pattern=str(tmp_path / "other" / "%a - %t.%e")))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    temp_path = tmp_path / "downloads" / ".part.tmp"

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        temp_path.write_bytes(b"data")
        return temp_path

    original_replace = Path.replace

    def fake_replace(self, target):
        if self == temp_path and Path(target) == destination:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fake_replace)
    monkeypatch.setattr(
        "bookarr.runner.shutil.copyfileobj", lambda source, target: (_ for _ in ()).throw(OSError("disk full"))
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert list((tmp_path / "other").iterdir()) == []
    assert not temp_path.exists()


def test_download_candidate_cleans_staging_on_copy_interrupt(tmp_path, monkeypatch):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    destination = tmp_path / "other" / "Author - Title.epub"
    cfg = replace(cfg, search=replace(cfg.search, output_pattern=str(tmp_path / "other" / "%a - %t.%e")))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    temp_path = tmp_path / "downloads" / ".part.tmp"

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        temp_path.write_bytes(b"data")
        return temp_path

    original_replace = Path.replace

    def fake_replace(self, target):
        if self == temp_path and Path(target) == destination:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fake_replace)
    monkeypatch.setattr(
        "bookarr.runner.shutil.copyfileobj", lambda source, target: (_ for _ in ()).throw(KeyboardInterrupt())
    )
    with pytest.raises(KeyboardInterrupt):
        download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=fake_download,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    assert list((tmp_path / "other").iterdir()) == []
    assert not temp_path.exists()


def test_download_candidate_keeps_existing_destination_with_parent_segment(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, search=replace(cfg.search, output_pattern="%a/../%a.%e"))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    existing = downloads / "Author.epub"
    existing.write_bytes(b"old")
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"new")
        return path

    result = download_candidate(
        candidate(author="Other"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert result.success and result.skipped and not result.preflight_skip
    assert existing.read_bytes() == b"old"


@pytest.mark.parametrize("pattern", ["%a/.%e", "%a/..%e"])
def test_download_candidate_does_not_skip_directory_destination(tmp_path, pattern):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, search=replace(cfg.search, output_pattern=pattern))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        (dest / "Author").mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"data")
        return path

    result = download_candidate(
        candidate(filename="Author - Title", author="Author", title="Title"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success


def test_download_candidate_does_not_replace_directory_symlink_destination(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    author_dir = downloads / "Author"
    author_dir.mkdir(parents=True)
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    destination = author_dir / "Author - Title.epub"
    destination.symlink_to(target_dir, target_is_directory=True)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert destination.is_symlink() and destination.is_dir()


def test_resolve_destination_absolute_and_parent_literal_pattern_text():
    out = Path("/out")
    assert resolve_destination(
        mode="search",
        author="Author",
        title="Title",
        extension=".epub",
        output_dir=out,
        output_pattern="/abs/%a/%t.%e",
    ) == Path("/abs/Author/Title.epub")
    assert resolve_destination(
        mode="search",
        author="Author",
        title="Title",
        extension=".epub",
        output_dir=out,
        output_pattern="../other/%a.%e",
    ) == Path("/out/../other/Author.epub")


def test_resolve_destination_backlog_uses_final_pattern_segment():
    assert resolve_destination(
        mode="backlog",
        author="Author",
        title="Title",
        extension=".epub",
        output_dir=Path("/out"),
        author_dir=Path("/lib/Author"),
        output_pattern="%a/%t by %a.%e",
    ) == Path("/lib/Author/Title by Author.epub")


def test_resolve_destination_truncates_directory_and_tail_segments():
    out = Path("/out")
    long_dir = resolve_destination(
        mode="search",
        author="A" * 50,
        title="T",
        extension=".epub",
        output_dir=out,
        output_pattern="%a" * 20 + "/%e",
    )
    assert len(long_dir.parent.name.encode("utf-8")) == 255
    huge_tail = resolve_destination(
        mode="search",
        author="Author",
        title="T",
        extension=".epub",
        output_dir=out,
        output_pattern="%a/%e" + "z" * 300,
    )
    assert len(huge_tail.name.encode("utf-8")) == 255
    shoulder_tail = resolve_destination(
        mode="search",
        author="Author",
        title="T",
        extension=".epub",
        output_dir=out,
        output_pattern="     %a.%e" + "x" * 245,
    )
    assert len(shoulder_tail.name.encode("utf-8")) <= 255
    assert shoulder_tail.name.startswith("Author")


def test_resolve_destination_replaces_empty_expanded_segment():
    out = Path("/out")
    assert (
        resolve_destination(
            mode="search", author="Author", title="Title", extension=".txt", output_dir=out, output_pattern="%e"
        )
        == out / "unknown"
    )
    assert (
        resolve_destination(
            mode="search", author="Author", title="Title", extension=".txt", output_dir=out, output_pattern="%e/%a.%e"
        )
        == out / "unknown" / "Author."
    )
    assert resolve_destination(
        mode="backlog",
        author="Author",
        title="Title",
        extension=".txt",
        output_dir=out,
        author_dir=Path("/lib"),
        output_pattern="%e",
    ) == Path("/lib/unknown")


def test_resolve_destination_prefix_truncation_preserves_leading_literal_chars():
    dest = resolve_destination(
        mode="search",
        author="Author",
        title="é" * 200,
        extension=".epub",
        output_dir=Path("/out"),
        output_pattern="  %a - %t.%e",
    )
    assert dest.name.startswith("  Author - ")
    assert dest.name.endswith(".epub")
    assert len(dest.name.encode("utf-8")) <= 255


def test_download_candidate_uses_trigger_request_and_channel_target(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: (
        irc.events.append(IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))
        if text == "!bot1 Author - Title.epub"
        else None
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    trigger_candidate = candidate(request="!bot1 Author - Title.epub", request_target="#Bookz", pack_number=555)
    result = download_candidate(
        trigger_candidate,
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert irc.sent == [("undernet", "#Bookz", "!bot1 Author - Title.epub")]


def test_download_candidate_does_not_log_request_before_send(tmp_path):
    from loguru import logger

    cfg, irc, repo, pacer, ft = make_env(tmp_path)

    def fail_send(network, target, text):
        raise IrcError("network unavailable")

    irc.send_message = fail_send
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="INFO")
    try:
        result = download_candidate(
            candidate(),
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert not result.success
    assert not any("download request sent" in line.lower() for line in logged)


def test_download_offer_success_with_max_seconds(tmp_path):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.sendall(b"ok")
            try:
                while conn.recv(4):
                    pass
            except (TimeoutError, OSError):
                pass
        server.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    path = download_offer(
        DccOffer("Book.epub", "127.0.0.1", port, 2),
        tmp_path,
        idle_timeout=1.0,
        allow_private_hosts=True,
        max_seconds=5.0,
    )
    thread.join(2.0)
    assert path.read_bytes() == b"ok"


def test_download_offer_max_seconds_bounds_slow_drip(tmp_path):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def run():
        conn, _ = server.accept()
        with conn:
            conn.sendall(b"x")
            time.sleep(1.5)
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    started = time.monotonic()
    with pytest.raises(XdccError):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", port, 10),
            tmp_path,
            idle_timeout=5.0,
            allow_private_hosts=True,
            max_seconds=0.2,
        )
    assert time.monotonic() - started < 1.0
    assert list(tmp_path.iterdir()) == []
    thread.join(2.0)


def test_download_offer_enforces_absolute_deadline_before_recv(tmp_path, monkeypatch):
    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def settimeout(self, timeout):
            pass

    ticks = iter([0.0, 0.0, 2.0])
    seen: dict[str, float] = {}

    def fake_connect(address, timeout=None, **kwargs):
        seen["timeout"] = timeout
        return FakeConnection()

    monkeypatch.setattr("bookarr.xdcc.time.monotonic", lambda: next(ticks))
    monkeypatch.setattr("bookarr.xdcc.socket.create_connection", fake_connect)
    with pytest.raises(XdccError, match="timed out"):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", 5000, 4),
            tmp_path,
            idle_timeout=5.0,
            allow_private_hosts=True,
            max_seconds=1.0,
        )
    assert seen["timeout"] == pytest.approx(1.0)
    assert list(tmp_path.iterdir()) == []


def test_download_candidate_respects_dcc_offer_deadline(tmp_path):
    cfg, _irc, repo, _pacer, ft = make_env(tmp_path)
    cfg = replace(
        cfg,
        wait=replace(cfg.wait, download_seconds=0.1, dcc_offer_seconds=1.0),
        retry=replace(cfg.retry, pack_retries=0),
    )

    class NoiseIrc(FakeIrcGateway):
        def __init__(self):
            super().__init__([("undernet", "#Bookz")])
            self.timeouts: list[float] = []

        def get_event(self, timeout=None):
            if timeout == 0:
                return None
            self.timeouts.append(timeout)
            ft.now += 0.4
            return IrcMessage("undernet", "otherbot", "bookarr", "irrelevant chatter")

    irc = NoiseIrc()
    pacer = RequestPacer(cfg.wait, clock=ft.clock, sleeper=ft.sleeper)
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda o, d, i: Path("unused"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success and result.error == "no DCC offer received"
    assert irc.timeouts[0] == pytest.approx(1.0)
    assert len(irc.timeouts) == 3
    assert ft.now >= 1.0


def test_download_candidate_accepts_extensionless_offer_with_dotted_title(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND Dr. No 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert result.destination_path == tmp_path / "downloads" / "Author" / "Author - Title.epub"


@pytest.mark.parametrize("offer_name", ["raw.7z", "raw.123", "raw.notanextension", "raw.e-pub"])
def test_download_candidate_rejects_numeric_and_long_offer_suffixes(tmp_path, offer_name):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", f"DCC SEND {offer_name} 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


def test_download_candidate_accepts_dotted_stem_extensionless_offer(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND UFO.Crash.Secrets 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(filename="UFO.Crash.Secrets.epub", title="UFO Crash Secrets"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert result.destination_path == tmp_path / "downloads" / "Author" / "Author - Title.epub"


@pytest.mark.parametrize(
    "offer_name",
    ["Title.mobi (retail)", "Title.mobi!", "Title.mobi_", "Title.mobi.", ".mobi"],
)
def test_download_candidate_rejects_disallowed_offer_with_trailing_noise(tmp_path, offer_name):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", f"DCC SEND {offer_name} 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


def test_download_candidate_rejects_stem_equal_disallowed_offer(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND Author - Title.pdf 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(filename="Author - Title.pdf.epub"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


@pytest.mark.parametrize(
    "offer_name",
    [
        "[Tag] Author - Title.mobi (retail)",
        "Author - Title (v2).mobi [retail]",
        "Title.mobi?",
        "Title.mobi!x",
        "Title.mobi (retail) v2",
        "raw.e_pub",
        "Author - Title.mo_bi",
    ],
)
def test_download_candidate_rejects_annotated_or_odd_disallowed_offer(tmp_path, offer_name):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", f"DCC SEND {offer_name} 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


@pytest.mark.parametrize("offer_name", ["Title.epub (v1.2)", "Title (v1.2)", "Title (v1.2).", "Title.epub)"])
def test_download_candidate_accepts_allowed_or_extensionless_annotated_offer(tmp_path, offer_name):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", f"DCC SEND {offer_name} 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert result.destination_path == tmp_path / "downloads" / "Author" / "Author - Title.epub"


@pytest.mark.parametrize("offer_name", ["Title.MOBI", "Title (mobi)"])
def test_download_candidate_rejects_bracketed_or_uppercase_disallowed_offer(tmp_path, offer_name):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", f"DCC SEND {offer_name} 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


@pytest.mark.parametrize("offer_name", ["Title.mobi (epub)", "Title (mobi) (retail)", "raw.txt (epub)"])
def test_download_candidate_rejects_annotation_conflicting_with_suffix(tmp_path, offer_name):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", f"DCC SEND {offer_name} 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


def test_download_candidate_prefers_allowed_suffix_over_disallowed_annotation(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND Title.epub (mobi) 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert result.destination_path == tmp_path / "downloads" / "Author" / "Author - Title.epub"


def test_download_candidate_keeps_annotated_allowed_offer_extension(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, download=replace(cfg.download, formats=(".mobi", ".epub")))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND Title.mobi (retail) 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert result.destination_path == tmp_path / "downloads" / "Author" / "Author - Title.mobi"


@pytest.mark.parametrize("offer_name", ["'Title.epub'", "Title.epub-"])
def test_download_candidate_accepts_quoted_or_hyphenated_allowed_offer(tmp_path, offer_name):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", f"DCC SEND {offer_name} 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert result.destination_path == tmp_path / "downloads" / "Author" / "Author - Title.epub"


def test_download_candidate_rejects_quoted_disallowed_offer(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND 'Title.mobi' 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


def test_download_candidate_rejects_dotted_stem_offer_with_disallowed_annotation(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND UFO.Crash.Secrets (mobi) 127.0.0.1 5000 4")
    )

    result = download_candidate(
        candidate(filename="UFO.Crash.Secrets.epub", title="UFO Crash Secrets"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda offer, dest, idle: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    assert "not an allowed download format" in (result.error or "")


def test_download_candidate_keeps_annotation_only_allowed_offer_extension(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, download=replace(cfg.download, formats=(".mobi", ".epub")))
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND Title (mobi) 127.0.0.1 5000 4")
    )

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success
    assert result.destination_path == tmp_path / "downloads" / "Author" / "Author - Title.mobi"


def test_download_candidate_offer_format_error_preserves_completed_record(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, wait=replace(cfg.wait, dcc_offer_seconds=0.5), retry=replace(cfg.retry, pack_retries=3))
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Other.epub", "Author", "Title"))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    done = downloads / "done.epub"
    done.write_bytes(b"old")
    repo.mark_completed(rec.id, done)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.mobi 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=lambda o, d, i: Path("unused"),
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success
    stored = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Other.epub", "Author", "Title"))
    assert stored.status == "completed"
    assert stored.filename == "Other.epub"
    assert stored.destination_path == str(done)
    assert len(irc.sent) == 1 and ft.sleeps == []


def test_download_candidate_canonicalises_metadata_author_in_destination(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams, David", "Demon Dentist"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (
        tmp_path / "downloads" / "David Walliams" / "David Walliams - Demon Dentist.epub"
    )
    assert result.author == "Walliams, David"


def test_download_candidate_canonicalises_candidate_author_fallback(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(filename="CoAuthored.epub", author="Francesca Simon, Tony Ross", title="CoAuthored"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: (None, None),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (
        tmp_path / "downloads" / "Francesca Simon & Tony Ross" / "Francesca Simon & Tony Ross - CoAuthored.epub"
    )
    assert result.author == "Francesca Simon, Tony Ross"


def test_download_candidate_one_word_metadata_author_uses_matching_query(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(
            filename="David Walliams - Joe Millionnaire [FR].epub",
            author="David Walliams",
            title="Joe Millionnaire [FR]",
        ),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams", "Joe Millionnaire"),
        author_queries=("David walliams",),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (
        tmp_path / "downloads" / "David Walliams" / "David Walliams - Joe Millionnaire.epub"
    )
    assert result.author == "Walliams"


def test_download_candidate_one_word_author_stays_without_matching_query(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    cases = [
        (
            candidate(pack_number=101, filename="David Walliams - One.epub", author="David Walliams", title="One"),
            ("Walliams", "One"),
            ("Someone Else",),
            "One",
        ),
        (
            candidate(pack_number=102, filename="Walliams - Two.epub", author="Walliams", title="Two"),
            (None, None),
            ("David walliams",),
            "Two",
        ),
        (
            candidate(pack_number=103, filename="Walliams - Three.epub", author=None, title="Three"),
            ("Walliams", "Three"),
            ("David walliams",),
            "Three",
        ),
    ]
    for cand, meta, queries, title in cases:

        def read_meta(path, result=meta):
            return result

        result = download_candidate(
            cand,
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=fake_download,
            metadata_reader=read_meta,
            author_queries=queries,
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
        assert result.destination_path == (tmp_path / "downloads" / "Walliams" / f"Walliams - {title}.epub")


def test_download_candidate_missing_author_keeps_unknown_author(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(filename="No Author.epub", author=None, title="Title"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: (None, None),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (tmp_path / "downloads" / "Unknown Author" / "Unknown Author - Title.epub")


def test_download_candidate_preserves_old_and_existing_canonical_destinations(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    dest_dir = tmp_path / "downloads"
    old = dest_dir / "Walliams, David" / "Walliams, David - Demon Dentist.epub"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")
    canonical = dest_dir / "David Walliams" / "David Walliams - Demon Dentist.epub"

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    first = download_candidate(
        candidate(pack_number=101),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=dest_dir,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams, David", "Demon Dentist"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    second = download_candidate(
        candidate(pack_number=102),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=dest_dir,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams, David", "Demon Dentist"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert first.destination_path == canonical and canonical.read_bytes() == b"data"
    assert old.read_bytes() == b"old"
    assert second.success and second.skipped and canonical.read_bytes() == b"data"


def test_download_candidate_canonicalises_each_metadata_creator(tmp_path, monkeypatch):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    monkeypatch.setattr(
        "bookarr.runner.read_metadata_creators",
        lambda p: (("Walliams, David", "Tony Ross"), "Title"),
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (
        tmp_path / "downloads" / "David Walliams & Tony Ross" / "David Walliams & Tony Ross - Title.epub"
    )
    assert result.author == "Walliams, David, Tony Ross"


def test_download_candidate_skips_request_when_existing_candidate_destination(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "David Walliams" / "David Walliams - Demon Dentist.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    calls: list[str] = []
    metadata_reads: list[Path] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    def read_meta(path: Path) -> tuple[str | None, str | None]:
        metadata_reads.append(path)
        return ("Walliams, David", "Demon Dentist")

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(
            filename="Walliams, David - Demon Dentist.epub",
            author="Walliams, David",
            title="Demon Dentist",
        ),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.skipped and result.destination_path == existing
    assert not result.cache_hit and result.preflight_skip
    assert irc.sent == []
    assert calls == []
    assert metadata_reads == [existing]
    assert existing.read_bytes() == b"old"
    assert not repo.is_completed(network="undernet", channel="#Bookz", bot="bot1", pack_number=101)
    assert repo.user_scores() == {}


def test_download_candidate_backlog_skips_request_when_existing_destination(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    author_dir = tmp_path / "lib" / "Author"
    author_dir.mkdir(parents=True)
    existing = author_dir / "Author - Title.epub"
    existing.write_bytes(b"old")
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="backlog",
        author_dir=author_dir,
        downloader=recording_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.skipped and result.destination_path == existing
    assert not result.cache_hit
    assert irc.sent == []
    assert calls == []
    assert existing.read_bytes() == b"old"
    assert not repo.is_completed(network="undernet", channel="#Bookz", bot="bot1", pack_number=101)
    assert repo.user_scores() == {}


def test_download_candidate_does_not_skip_mismatched_existing_identity(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=lambda p: ("Other Author", "Other Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    new_destination = downloads / "Other Author" / "Other Author - Other Title.epub"
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert calls == ["raw.epub"]
    assert result.success and not result.skipped and result.destination_path == new_destination
    assert new_destination.read_bytes() == b"new"
    assert existing.read_bytes() == b"old"


def test_download_candidate_falls_through_when_pre_request_check_raises(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    loop = downloads / "Author"
    loop.symlink_to(loop)
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=lambda p: ("Safe Author", "Safe Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert calls == ["raw.epub"]
    assert result.success and not result.skipped
    assert result.destination_path == downloads / "Safe Author" / "Safe Author - Safe Title.epub"


def test_download_candidate_falls_through_when_existing_candidate_destination_is_directory(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, retry=replace(cfg.retry, pack_retries=0))
    downloads = tmp_path / "downloads"
    existing = downloads / "Author" / "Author - Title.epub"
    existing.mkdir(parents=True)
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert calls == ["raw.epub"]
    assert not result.success and existing.is_dir()


def test_download_candidate_post_transfer_collision_uses_existing_metadata(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def read_meta(path: Path) -> tuple[str | None, str | None]:
        if path == existing:
            return ("Other Author", "Other Title")
        return ("Author", "Title")

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert result.success and result.skipped
    assert result.author == "Other Author" and result.title == "Other Title"
    assert existing.read_bytes() == b"old"


def test_download_candidate_pre_request_skip_preserves_completed_record_with_changed_filename(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Other.epub", "Other Author", "Other Title"))
    done = tmp_path / "done.epub"
    done.write_bytes(b"done")
    repo.mark_completed(rec.id, done)
    downloads = tmp_path / "downloads"
    existing = downloads / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.skipped and result.destination_path == existing
    assert irc.sent == []
    stored = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Author", "Title"))
    assert stored.status == "completed"
    assert stored.filename == "Other.epub"
    assert stored.destination_path == str(done)
    assert stored.attempts == 0


def test_download_candidate_pre_request_skip_preserves_failed_record(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Other.epub", "Other Author", "Other Title"))
    repo.mark_failed(rec.id, "no DCC offer received")
    downloads = tmp_path / "downloads"
    existing = downloads / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.skipped and result.preflight_skip
    assert irc.sent == []
    with sqlite3.connect(cfg.database.path) as connection:
        row = connection.execute("SELECT status, last_error, filename FROM packs").fetchone()
    assert row == ("failed", "no DCC offer received", "Other.epub")


def test_download_candidate_does_not_skip_title_match_with_author_mismatch(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=lambda p: ("Other Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    new_destination = downloads / "Other Author" / "Other Author - Title.epub"
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert calls == ["raw.epub"]
    assert result.success and not result.skipped and result.destination_path == new_destination
    assert new_destination.read_bytes() == b"new"
    assert existing.read_bytes() == b"old"


def test_download_candidate_pre_request_skip_title_only_identity_match(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "Unknown Author" / "Unknown Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(filename="Title.epub", author=None, title="Title"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=lambda p: (None, "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.skipped and result.preflight_skip
    assert result.destination_path == existing
    assert irc.sent == [] and calls == []
    assert existing.read_bytes() == b"old"


def test_download_candidate_does_not_skip_title_only_candidate_with_existing_author(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "Unknown Author" / "Unknown Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(filename="Title.epub", author=None, title="Title"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=lambda p: ("Existing Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    new_destination = downloads / "Existing Author" / "Existing Author - Title.epub"
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert calls == ["raw.epub"]
    assert result.success and not result.skipped and result.destination_path == new_destination
    assert new_destination.read_bytes() == b"new"
    assert existing.read_bytes() == b"old"


def test_download_candidate_does_not_skip_missing_existing_author_for_named_candidate(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def read_meta(path: Path) -> tuple[str | None, str | None]:
        if path == existing:
            return (None, "Title")
        return ("Author", "Title")

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]
    assert calls == ["raw.epub"]
    assert result.success and result.skipped and not result.preflight_skip
    assert result.author == "Author" and result.title == "Title"
    assert existing.read_bytes() == b"old"


def test_download_candidate_pre_request_skip_matches_multi_creator_metadata(tmp_path, monkeypatch):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    downloads = tmp_path / "downloads"
    existing = downloads / "David Walliams & Tony Ross" / "David Walliams & Tony Ross - Demon Dentist.epub"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    calls: list[str] = []

    def recording_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".tmp.part"
        path.write_bytes(b"new")
        return path

    monkeypatch.setattr(
        "bookarr.runner.read_metadata_creators",
        lambda p: (("Walliams, David", "Tony Ross"), "Demon Dentist"),
    )
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    result = download_candidate(
        candidate(
            filename="David Walliams & Tony Ross - Demon Dentist.epub",
            author="David Walliams & Tony Ross",
            title="Demon Dentist",
        ),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=downloads,
        mode="search",
        downloader=recording_download,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.skipped and result.preflight_skip
    assert result.destination_path == existing
    assert irc.sent == [] and calls == []
    assert existing.read_bytes() == b"old"
