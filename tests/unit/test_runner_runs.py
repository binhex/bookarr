"""Unit tests for Bookarr runner search and backlog orchestration."""

import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bookarr.config import load_config
from bookarr.db import PackRepository, PackSpec
from bookarr.events import ChannelKick, IrcMessage
from bookarr.irc_client import IrcError
from bookarr.runner import run_backlog, run_search
from bookarr.search import Query
from tests.fakes import FakeIrcGateway

pytestmark = pytest.mark.unit

YAML = """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
"""


FIXED_NOW = datetime(2026, 12, 22, 15, 25, 4, tzinfo=UTC)


def freeze_runner_time(monkeypatch):
    monkeypatch.setattr("bookarr.runner._utc_now", lambda: FIXED_NOW)


class FakeTime:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleeper(self, seconds):
        self.now += seconds


def make_config(tmp_path, extra=""):
    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(YAML + extra, encoding="utf-8")
    return load_config(None, project_root=tmp_path)


def _offer_download(offer, dest, idle):
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / offer.filename
    path.write_bytes(b"data")
    return path


def test_run_search_downloads_candidate_and_summary(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1 and summary.downloaded == 1 and not summary.had_failures
    assert (cfg.search.output_dir / "Author" / "Author - Title.epub").exists()
    assert irc.closed
    assert ("undernet", "#Bookz", "@search Title") in irc.sent
    assert ("undernet", "searchbot", "xdcc send #101") in irc.sent
    assert not cfg.search.results_dir.exists()


def test_run_search_retries_author_query_with_spaced_initials(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 Vi Keeland, Penelope Ward, TL Swan - All I Want For Christmas Is You.epub",
                )
            )
        elif text == "@search t l swan":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #202 T L Swan - [Stanton 01] - Stanton Adore.epub")
            )
        elif text == "xdcc send #202":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("T L Swan", "Stanton Adore"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert ("undernet", "#Bookz", "@search tl swan") in irc.sent
    assert ("undernet", "#Bookz", "@search t l swan") in irc.sent
    assert summary.candidates == 2
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "T. L. Swan" / "T. L. Swan - Stanton Adore.epub").is_file()


def test_run_search_falls_back_when_retry_has_no_matching_candidate(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 Vi Keeland, Penelope Ward, TL Swan - All I Want For Christmas Is You.epub",
                )
            )
        elif text == "@search t l swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #202 Someone Else - Other.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Vi Keeland", "All I Want For Christmas Is You"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 2
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Vi Keeland" / "Vi Keeland - All I Want For Christmas Is You.epub").is_file()


def test_run_search_falls_back_when_retry_is_empty(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 Vi Keeland, Penelope Ward, TL Swan - All I Want For Christmas Is You.epub",
                )
            )
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Vi Keeland", "All I Want For Christmas Is You"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Vi Keeland" / "Vi Keeland - All I Want For Christmas Is You.epub").is_file()


def test_run_search_owned_retry_match_falls_back_to_first_attempt(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    (cfg.search.output_dir / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 Vi Keeland, Penelope Ward, TL Swan - All I Want For Christmas Is You.epub",
                )
            )
        elif text == "@search t l swan":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #202 T L Swan - [Stanton 01] - Stanton Adore.epub")
            )
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    def read_meta(path):
        if path.name == "Owned.epub":
            return ("T L Swan", "Stanton Adore")
        return ("Vi Keeland", "All I Want For Christmas Is You")

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 2
    assert summary.skipped_owned == 1
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Vi Keeland" / "Vi Keeland - All I Want For Christmas Is You.epub").is_file()


def test_run_search_disallowed_format_retry_match_falls_back_to_first_attempt(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 Vi Keeland, Penelope Ward, TL Swan - All I Want For Christmas Is You.epub",
                )
            )
        elif text == "@search t l swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #202 T L Swan - Stanton Adore.mobi"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Vi Keeland", "All I Want For Christmas Is You"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Vi Keeland" / "Vi Keeland - All I Want For Christmas Is You.epub").is_file()


def test_run_search_retries_when_full_author_match_has_disallowed_format(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 T L Swan - Stanton Adore.mobi"))
        elif text == "@search t l swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #202 T L Swan - Stanton Adore.epub"))
        elif text == "xdcc send #202":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("T L Swan", "Stanton Adore"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert ("undernet", "#Bookz", "@search t l swan") in irc.sent
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "T. L. Swan" / "T. L. Swan - Stanton Adore.epub").is_file()


def test_run_search_full_author_list_matches_comma_coauthors_without_retry(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search TL Swan and Someone Long":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 TL Swan, Someone Long - A Book.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "TL Swan and Someone Long")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("TL Swan", "A Book"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [text for _, _, text in irc.sent if text.startswith("@search")] == ["@search TL Swan and Someone Long"]
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "T. L. Swan" / "T. L. Swan - A Book.epub").is_file()


def test_run_search_owned_full_match_on_first_attempt_still_retries(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    (cfg.search.output_dir / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 T L Swan - Stanton Adore.epub"))
        elif text == "@search t l swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #202 T L Swan - Dr Stanton.epub"))
        elif text == "xdcc send #202":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    def read_meta(path):
        if path.name == "Owned.epub":
            return ("T L Swan", "Stanton Adore")
        return ("T L Swan", "Dr Stanton")

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert ("undernet", "#Bookz", "@search t l swan") in irc.sent
    assert summary.skipped_owned == 1
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "T. L. Swan" / "T. L. Swan - Dr Stanton.epub").is_file()


def test_run_search_never_retries_title_query_with_initials_token(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    summary = run_search(
        cfg,
        [Query("title", "TL")],
        irc=irc,
        repository=repo,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [text for _, _, text in irc.sent if text.startswith("@search")] == ["@search TL"]
    assert summary.candidates == 0 and summary.downloaded == 0


def test_run_search_retry_send_failure_does_not_count_when_falling_back(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 Vi Keeland, Penelope Ward, TL Swan - All I Want For Christmas Is You.epub",
                )
            )
        elif text == "@search t l swan":
            raise IrcError("not connected")
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Vi Keeland", "All I Want For Christmas Is You"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert summary.failed_searches == 0
    assert (cfg.search.output_dir / "Vi Keeland" / "Vi Keeland - All I Want For Christmas Is You.epub").is_file()


def test_run_search_logs_disallowed_format_once_for_adopted_retry(tmp_path):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 Vi Keeland, Penelope Ward, TL Swan - All I Want For Christmas Is You.epub",
                )
            )
        elif text == "@search t l swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #202 T L Swan - Stanton Adore.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #203 T L Swan - Other.mobi"))
        elif text == "xdcc send #202":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="DEBUG")
    try:
        summary = run_search(
            cfg,
            [Query("author", "tl swan")],
            irc=irc,
            repository=repo,
            downloader=fake_download,
            metadata_reader=lambda p: ("T L Swan", "Stanton Adore"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    drops = [line for line in logged if "dropping candidate with non-allowed format" in line and "Other.mobi" in line]
    assert len(drops) == 1
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "T. L. Swan" / "T. L. Swan - Stanton Adore.epub").is_file()


def test_run_search_adopted_retry_candidate_grouped_with_effective_query(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Roberts, JR":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #101 Roberts, JR and Jane Doe - First.epub")
            )
        elif text == "@search Roberts, J R":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #202 J R Roberts - Target.epub"))
        elif text == "xdcc send #202":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "Roberts, JR")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("J R Roberts", "Target"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "J. R. Roberts" / "J. R. Roberts - Target.epub").is_file()


def test_run_search_author_query_with_and_keeps_coauthor_match(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Terry Pratchett and Neil Gaiman":
            irc.events.append(
                IrcMessage("undernet", "searchbot", target, "xdcc #101 Terry Pratchett, Neil Gaiman - Good Omens.epub")
            )
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "Terry Pratchett and Neil Gaiman")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Terry Pratchett", "Good Omens"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [text for _, _, text in irc.sent if text.startswith("@search")] == [
        "@search Terry Pratchett and Neil Gaiman"
    ]
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Terry Pratchett" / "Terry Pratchett - Good Omens.epub").is_file()


def test_run_search_does_not_retry_when_author_query_matches(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search tl swan":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #101 T L Swan - [Stanton 01] - Stanton Adore.epub")
            )
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("author", "tl swan")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("T L Swan", "Stanton Adore"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [text for _, _, text in irc.sent if text.startswith("@search")] == ["@search tl swan"]
    assert summary.downloaded == 1


def test_run_search_skips_unresponsive_bot_for_later_groups(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - One.epub"))
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #104 Author - Two.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND one.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #104":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / offer.filename
        path.write_bytes(b"data")
        return path

    def read_meta(path):
        return ("Author", "One") if path.name == "one.epub" else ("Author", "Two")

    summary = run_search(
        cfg,
        [Query("author", "Author")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #104"]
    assert summary.downloaded == 2 and summary.failed_packs == 1


def test_run_search_skips_unresponsive_bot_across_queries(tmp_path):
    from loguru import logger

    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #104 Author - Two.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND one.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #104":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / offer.filename
        path.write_bytes(b"data")
        return path

    def read_meta(path):
        return ("Author", "One") if path.name == "one.epub" else ("Author", "Two")

    logged: list[str] = []
    handler_id = logger.add(lambda message: logged.append(str(message)), level="INFO")
    try:
        summary = run_search(
            cfg,
            [Query("title", "One"), Query("title", "Two")],
            irc=irc,
            repository=repo,
            downloader=fake_download,
            metadata_reader=read_meta,
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #104"]
    assert summary.downloaded == 2 and summary.failed_packs == 1
    assert any("deferring unresponsive bot 'Bad'" in line for line in logged)


def test_run_search_skips_unresponsive_bot_within_same_title_group(tmp_path):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #103 Author - Title.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND one.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda message: logged.append(str(message)), level="INFO")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            downloader=_offer_download,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #103"]
    assert summary.downloaded == 1 and summary.failed_packs == 1
    assert any("deferring unresponsive bot 'Bad'" in line for line in logged)


def test_run_search_retries_marked_bot_after_new_bot_times_out(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "OldBad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "NewBad", target, "xdcc #102 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "OldBad", target, "xdcc #103 Author - Two.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "OldBad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", "One" if p.name == "One.epub" else "Two"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #103"]
    assert summary.downloaded == 1 and summary.failed_packs == 2


def test_run_search_retries_marked_bot_after_responsive_failure(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Two.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.mobi 127.0.0.1 5000 4"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", "One" if p.name == "One.epub" else "Two"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #103"]
    assert summary.downloaded == 1 and summary.failed_packs == 2


def test_run_search_retries_skipped_bot_after_responsive_failure(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #103 Author - Title.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.mobi 127.0.0.1 5000 4"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #103", "xdcc send #102"]
    assert summary.downloaded == 1 and summary.failed_packs == 2


def test_run_search_cache_hit_does_not_clear_unresponsive_mark(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Two.epub"))
        elif text == "@search Three":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #104 Author - Three.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #105 Author - Three.epub"))
        elif text == "xdcc send #105":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND three.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    record = repo.get_or_create(PackSpec("undernet", "#Bookz", "Bad", 103, "Author - Two.epub", "Author", "Two"))
    completed = cfg.search.output_dir / "done.epub"
    completed.parent.mkdir(parents=True, exist_ok=True)
    completed.write_bytes(b"cached")
    repo.mark_completed(record.id, completed)
    ft = FakeTime()

    def read_meta(path):
        if path.name == "done.epub":
            return ("Other Author", "Other Title")
        return ("Author", path.stem.capitalize())

    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two"), Query("title", "Three")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #105"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_search_retries_marked_bot_as_last_resort_and_clears_mark(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Two.epub"))
        elif text == "@search Three":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Three.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #104 Author - Three.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND three.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two"), Query("title", "Three")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", p.stem.capitalize()),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #103"]
    assert summary.downloaded == 2 and summary.failed_packs == 1


def test_run_search_does_not_mark_bot_after_offer_format_failure(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #104 Author - Two.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND raw.mobi 127.0.0.1 5000 4"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", "One" if p.name == "One.epub" else "Two"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #103"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_search_skips_unresponsive_bot_case_insensitively(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - One.epub"))
            irc.events.append(IrcMessage(network, "bAd", target, "xdcc #103 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #104 Author - Two.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND one.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #104":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("author", "Author")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", "One" if p.name == "one.epub" else "Two"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #104"]
    assert summary.downloaded == 2 and summary.failed_packs == 1


def test_run_search_keeps_same_bot_on_other_network_responsive(tmp_path):
    cfg = make_config(
        tmp_path,
        '    - name: "#ebooks"\n      network: irchighway\nsearch:\n  prioritize_good_users: false\n',
    )
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("irchighway", "#ebooks")])

    def on_send(network, target, text):
        if text == "@search One" and target == "#Bookz":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two" and target == "#ebooks":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #103 Author - Two.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND three.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", p.stem.capitalize()),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_backlog_skips_unresponsive_bot_across_authors(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    library = tmp_path / "lib"
    for author in ("Author One", "Author Two"):
        (library / author).mkdir(parents=True)
        (library / author / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author One - Missing.epub"))
        elif text == "@search Author Two":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author Two - Missing.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #103 Author Two - Missing.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def read_meta(path):
        if path.name == "Owned.epub":
            return (path.parent.name, "Owned")
        return ("Author Two", "Missing")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #103"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_search_retries_marked_bots_in_group_order(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "A", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "A", target, "xdcc #102 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "B", target, "xdcc #103 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "B", target, "xdcc #104 Author - Title.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "A", target, "DCC SEND two.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #104":
            irc.events.append(IrcMessage(network, "B", target, "DCC SEND four.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #103", "xdcc send #102"]
    assert summary.downloaded == 1 and summary.failed_packs == 2


def test_run_search_retries_prior_marked_bots_in_group_order(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "A", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "A", target, "xdcc #102 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "B", target, "xdcc #103 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "B", target, "xdcc #104 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "A", target, "xdcc #105 Author - Two.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "A", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=lambda p: ("Author", p.stem.capitalize()),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #103", "xdcc send #102"]
    assert summary.downloaded == 1 and summary.failed_packs == 2


def test_run_search_does_not_mark_bot_after_generic_transfer_failure(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Two.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #103 Author - Two.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND one.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        if offer.filename == "one.epub":
            raise RuntimeError("transfer stalled")
        return _offer_download(offer, dest, idle)

    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", p.stem.capitalize()),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert "xdcc send #102" in requested
    assert "xdcc send #103" not in requested
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_search_keep_existing_success_clears_unresponsive_mark(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Two.epub"))
        elif text == "@search Three":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Three.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #104 Author - Three.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND two.epub 127.0.0.1 5000 4"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND three.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    existing = cfg.search.output_dir / "Other Author" / "Other Author - Other Title.epub"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"existing")
    ft = FakeTime()

    def read_meta(path):
        if path.name == "two.epub":
            return ("Other Author", "Other Title")
        return ("Author", path.stem.capitalize())

    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two"), Query("title", "Three")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #103"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_search_logs_deferred_bot_when_group_fails(tmp_path):
    from loguru import logger

    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Title.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.mobi 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda message: logged.append(str(message)), level="INFO")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            downloader=_offer_download,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #102", "xdcc send #103"]
    assert summary.downloaded == 0 and summary.failed_packs == 3
    assert any("deferring unresponsive bot 'Bad'" in line for line in logged)


def test_run_search_does_not_retry_when_author_query_has_no_variant(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Tolkien":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Someone Else - Other.epub"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    summary = run_search(
        cfg,
        [Query("author", "Tolkien")],
        irc=irc,
        repository=repo,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [text for _, _, text in irc.sent if text.startswith("@search")] == ["@search Tolkien"]
    assert summary.downloaded == 0


def test_run_search_skips_owned_and_serial_falls_back(tmp_path):
    cfg = make_config(tmp_path)
    existing = cfg.search.output_dir / "Author" / "Author - Owned.epub"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("x", encoding="utf-8")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Owned.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #103 Author - Missing.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #104 Author - Missing.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "searchbot", target, "no dcc here"))
        elif text == "xdcc send #104":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if "Owned" in path.name else ("Author", "Missing")

    summary = run_search(
        cfg,
        [Query("author", "Author")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [t for _, _, t in irc.sent if t.startswith("xdcc")]
    assert "xdcc send #102" not in requested
    assert "xdcc send #103" in requested and "xdcc send #104" in requested
    assert requested.count("xdcc send #104") == 1
    assert summary.skipped_owned == 1
    assert summary.downloaded == 1 and summary.failed_packs == 1 and summary.had_failures


def test_run_backlog_writes_into_existing_author_folder(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Meta Author", "Meta Title")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1 and summary.downloaded == 1
    assert (library / "Author" / "Meta Author - Meta Title.epub").read_bytes() == b"data"
    assert irc.available_channels() == [("undernet", "#Bookz")]


def test_run_backlog_retries_author_query_with_spaced_initials(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "TL Swan").mkdir(parents=True)
    (library / "TL Swan" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search TL Swan":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Pepper Swan - A Little Merry.epub"))
        elif text == "@search T L Swan":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #202 T L Swan - [Stanton 01] - Stanton Adore.epub")
            )
        elif text == "xdcc send #202":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    def read_meta(path):
        return ("TL Swan", "Owned") if path.name == "Owned.epub" else ("TL Swan", "Stanton Adore")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [text for _, _, text in irc.sent if text.startswith("@search")] == ["@search TL Swan", "@search T L Swan"]
    assert summary.downloaded == 1
    assert (library / "TL Swan" / "T. L. Swan - Stanton Adore.epub").read_bytes() == b"data"


def test_run_search_reports_failed_channels_and_unavailable_networks(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        YAML + '    - name: "#ebooks"\n      network: irchighway\n', encoding="utf-8"
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(cfg, [Query("title", "Title")], irc=irc, repository=repo, clock=ft.clock, sleeper=ft.sleeper)
    assert summary.queries == 1 and summary.candidates == 0
    assert summary.failed_channels == 1 and summary.unavailable_networks == 1
    assert summary.had_failures and irc.closed


def test_run_search_skips_completed_pack_in_groups(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "searchbot", 101, "Author - Title.epub", "Author", "Title"))
    done = cfg.search.output_dir / "done.epub"
    done.parent.mkdir(parents=True, exist_ok=True)
    done.write_bytes(b"x")
    repo.mark_completed(rec.id, done)
    ft = FakeTime()
    summary = run_search(cfg, [Query("title", "Title")], irc=irc, repository=repo, clock=ft.clock, sleeper=ft.sleeper)
    assert summary.candidates == 1 and summary.downloaded == 0 and not summary.had_failures
    assert all("xdcc send" not in text for _, _, text in irc.sent)


def test_run_search_ignores_kicks_other_networks_and_unconfigured_channels(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Other")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(ChannelKick("undernet", "#Bookz"))
            irc.events.append(IrcMessage("irchighway", "searchbot", "#ebooks", "xdcc #999 Other - Nope.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "just chatting"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(cfg, [Query("title", "Title")], irc=irc, repository=repo, clock=ft.clock, sleeper=ft.sleeper)
    assert summary.queries == 1 and summary.candidates == 0 and not summary.had_failures
    assert ("undernet", "#Other", "@search Title") not in irc.sent


def test_run_backlog_uses_new_author_folder_fallback(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    library.mkdir()
    (library / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search New Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #201 New Author - Missing.epub"))
        elif text == "xdcc send #201":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("New Author", "Owned") if path.name == "Owned.epub" else ("New Author", "Missing")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1 and summary.downloaded == 1
    assert (library / "New Author" / "New Author - Missing.epub").read_bytes() == b"data"


def test_run_search_rejects_replies_from_other_targets(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "other", "bookarr", "xdcc #999 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "searchbot", "#Other", "xdcc #998 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "searchbot", "#Bookz", "xdcc #101 Author - Title.epub"))
        elif text.startswith("xdcc send #"):
            irc.events.append(IrcMessage(network, target, "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    pack_requests = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert pack_requests == ["xdcc send #101"]
    assert summary.downloaded == 1


def test_run_search_drains_stale_events_before_query(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    irc.events.append(IrcMessage("undernet", "stalebot", "#Bookz", "xdcc #000 Author - Title.epub"))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", "#Bookz", "xdcc #101 Author - Title.epub"))
        elif text.startswith("xdcc send #"):
            irc.events.append(IrcMessage(network, target, "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert "xdcc send #000" not in [text for _, _, text in irc.sent]
    assert "xdcc send #101" in [text for _, _, text in irc.sent]
    assert summary.candidates == 1


def test_run_search_connected_network_with_abandoned_channel_not_unavailable(tmp_path):
    cfg = make_config(tmp_path)

    class FakeConnectedIrc(FakeIrcGateway):
        def connected_networks(self) -> set[str]:
            return {"undernet"}

    irc = FakeConnectedIrc([])
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.failed_channels == 1
    assert summary.unavailable_networks == 0


def test_run_backlog_downloads_same_pack_independently_per_library(tmp_path):
    cfg = make_config(tmp_path)
    libraries = []
    for name in ("a", "b"):
        lib = tmp_path / name
        (lib / "Author").mkdir(parents=True)
        (lib / "Author" / "Owned.epub").write_bytes(b"corrupt")
        libraries.append(lib)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Missing.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Author", "Missing")

    summary = run_backlog(
        cfg,
        libraries,
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 2 and summary.downloaded == 2
    for lib in libraries:
        assert (lib / "Author" / "Author - Missing.epub").read_bytes() == b"data"
    assert [t for _, _, t in irc.sent if t == "xdcc send #101"] == ["xdcc send #101", "xdcc send #101"]


def test_run_search_survives_channel_send_failure(tmp_path):
    cfg = make_config(tmp_path)

    class FailingSendIrc(FakeIrcGateway):
        def send_message(self, network, target, text):
            raise IrcError("not connected")

    irc = FailingSendIrc([("undernet", "#Bookz")])
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1
    assert summary.failed_searches == 1 and summary.had_failures
    assert irc.closed


def test_run_backlog_skips_control_character_authors_and_counts_failure(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    library.mkdir()
    (library / "Bad.epub").write_bytes(b"x")
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Bad\rAuthor", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.failed_searches == 1 and summary.had_failures
    assert all("\r" not in text for _, _, text in irc.sent)
    assert not [text for _, _, text in irc.sent if text.startswith("@search")]


def test_run_search_does_not_count_existing_destination_as_downloaded(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    existing = cfg.search.output_dir / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"old")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"new")
        return path

    def read_meta(path):
        return ("Other", "Other") if path.name == "Author - Title.epub" else ("Author", "Title")

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 0
    assert existing.read_bytes() == b"old"


def test_run_search_refreshes_owned_books_between_queries(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    searches = []
    offers = []

    def on_send(network, target, text):
        if text == "@search Title":
            searches.append(text)
            pack = 101 if len(searches) == 1 else 102
            irc.events.append(IrcMessage(network, "searchbot", target, f"xdcc #{pack} Author - Title.epub"))
        elif text in ("xdcc send #101", "xdcc send #102"):
            offers.append(text)
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("title", "Title"), Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert offers == ["xdcc send #101"]
    assert summary.downloaded == 1


def test_run_search_owned_ledger_uses_metadata_naming(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Dune":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Herbert - Dune.epub"))
        elif text == "@search Dune Deluxe":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Frank Herbert - Dune Deluxe.epub"))
        elif text.startswith("xdcc send #"):
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("title", "Dune"), Query("title", "Dune Deluxe")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Frank Herbert", "Dune Deluxe"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #101"]
    assert summary.downloaded == 1


def test_run_backlog_replaces_slashes_in_fallback_author_folder(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    library.mkdir()
    (library / "Book.epub").write_bytes(b"x")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search AC/DC":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 AC_DC - Missing.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    def read_meta(path):
        return ("AC/DC", "Owned") if path.name == "Book.epub" else ("AC/DC", "Missing")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (library / "AC_DC" / "AC_DC - Missing.epub").read_bytes() == b"data"


def test_run_search_search_bot_ignores_other_channel_target(tmp_path):
    cfg = make_config(tmp_path, '      search_bot: "Bot"\n')
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Bot", "#Other", "xdcc #998 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Bot", "#Bookz", "xdcc #101 Author - Title.epub"))
        elif text.startswith("xdcc send #"):
            irc.events.append(IrcMessage(network, "Bot", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #101"]


def _epub_bytes(title: str, creators: tuple[str, ...]) -> bytes:
    container = '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
    creator_xml = "".join(f"<dc:creator>{name}</dc:creator>" for name in creators)
    opf = (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title>'
        f"{creator_xml}</metadata></package>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
    return buf.getvalue()


def test_run_search_same_run_coauthor_ownership(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author One":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author One - CoAuthored.epub"))
        elif text == "@search Author Two":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author Two - CoAuthored.epub"))
        elif text.startswith("xdcc send #"):
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.epub"
        path.write_bytes(_epub_bytes("CoAuthored", ("Author One", "Author Two")))
        return path

    summary = run_search(
        cfg,
        [Query("author", "Author One"), Query("author", "Author Two")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    pack_requests = [t for _, _, t in irc.sent if t.startswith("xdcc send")]
    assert pack_requests == ["xdcc send #101"]
    assert summary.downloaded == 1


def test_run_search_respects_search_reply_deadline(tmp_path):
    cfg = make_config(tmp_path)
    ft = FakeTime()

    class NoiseIrc(FakeIrcGateway):
        def __init__(self):
            super().__init__([("undernet", "#Bookz")])
            self.timeouts: list[float] = []

        def get_event(self, timeout=None):
            if timeout == 0:
                return None
            self.timeouts.append(timeout)
            ft.now += 0.4
            return IrcMessage("undernet", "searchbot", "#Bookz", "channel chatter")

    irc = NoiseIrc()
    repo = PackRepository(cfg.database.path)
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1 and summary.candidates == 0
    assert irc.timeouts[0] == pytest.approx(1.0)
    assert len(irc.timeouts) == 3
    assert ft.now >= 1.0


def test_run_search_reads_live_search_bot_results_archive(tmp_path, monkeypatch):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    seen = {}

    def fake_download_offer(offer, dest, **kwargs):
        seen["filename"] = offer.filename
        seen["max_seconds"] = kwargs.get("max_seconds")
        seen["idle_timeout"] = kwargs.get("idle_timeout")
        seen["allow_private_hosts"] = kwargs.get("allow_private_hosts")
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "results.txt",
                "Search results from SearchBot\n!Bsk J K Rowling - The Ickabog.epub  ::INFO:: 6.7MB\n",
            )
        path.write_bytes(buf.getvalue())
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search the ickabog":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "the ickabog" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_ the ickabog.txt.zip 2130706433 5000 4",
                )
            )
        elif text == "!Bsk J K Rowling - The Ickabog.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="INFO")
    try:
        summary = run_search(
            cfg,
            [Query("title", "the ickabog")],
            irc=irc,
            repository=repo,
            downloader=fake_download,
            metadata_reader=lambda p: ("J K Rowling", "The Ickabog"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert seen["filename"] == "SearchBot_results_for_ the ickabog.txt.zip"
    assert seen["max_seconds"] == 1
    assert seen["idle_timeout"] == 1.0
    assert seen["allow_private_hosts"] is False
    assert summary.candidates == 1 and summary.downloaded == 1
    assert ("undernet", "#Bookz", "!Bsk J K Rowling - The Ickabog.epub") in irc.sent
    assert (cfg.search.output_dir / "J. K. Rowling" / "J. K. Rowling - The Ickabog.epub").is_file()
    assert any("search results archive" in line.lower() for line in logged)
    assert any("search bot private message" in line.lower() for line in logged)
    assert any("search command sent" in line.lower() for line in logged)


def test_run_search_logs_failed_live_results_archive(tmp_path, monkeypatch):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def failing_download_offer(*args, **kwargs):
        raise OSError("dcc refused")

    monkeypatch.setattr("bookarr.runner.download_offer", failing_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt.zip 2130706433 5000 4"
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and summary.failed_searches == 1
    assert any("failed to read search results" in line.lower() for line in logged)


def test_run_search_ignores_untrusted_private_archive_and_chatter(tmp_path, monkeypatch):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []

    def fake_download_offer(*args, **kwargs):
        called.append(True)
        raise AssertionError("must not download untrusted archive")

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "attacker", "bookarr", "hello there"))
            irc.events.append(IrcMessage(network, "attacker", "bookarr", "DCC SEND results.zip 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="INFO")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and called == []
    assert not any("search bot private message" in line.lower() for line in logged)
    assert any("untrusted" in line.lower() and "archive" in line.lower() for line in logged)


def test_run_search_archive_requires_configured_search_bot(tmp_path, monkeypatch):
    from loguru import logger

    cfg = make_config(tmp_path, '      search_bot: "SearchOok"\n')
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    seen: list[str] = []

    def fake_download_offer(offer, dest, **kwargs):
        seen.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("results.txt", "!Bsk J K Rowling - The Ickabog.epub\n")
        path.write_bytes(buf.getvalue())
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search the ickabog":
            irc.events.append(IrcMessage(network, "attacker", "bookarr", "DCC SEND evil.zip 2130706433 5000 4"))
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "the ickabog" has been accepted. Searching...',
                )
            )
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", "DCC SEND results.zip 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="INFO")
    try:
        summary = run_search(
            cfg,
            [Query("title", "the ickabog")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("J K Rowling", "The Ickabog"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert seen == ["results.zip"]
    assert summary.candidates == 1
    assert any("search bot private message" in line.lower() for line in logged)


def test_run_search_ignores_archive_when_result_pattern_configured(tmp_path, monkeypatch):
    cfg = make_config(tmp_path, "      result_pattern: '(?P<pack>\\d+) (?P<filename>.+\\.epub)'\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(network, "SearchOok", "bookarr", '<<SearchBot>> Your search for "Title" accepted')
            )
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", "DCC SEND results.zip 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 0 and summary.failed_searches == 0 and called == []


def test_run_search_rejects_oversized_archive_offer(tmp_path, monkeypatch):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt.zip 2130706433 5000 6291456",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and summary.failed_searches == 1 and called == []
    assert any("too large" in line.lower() for line in logged)


def test_run_search_rejects_oversized_extracted_results(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.txt", "x" * (2 * 1024 * 1024))
        path.write_bytes(buf.getvalue())
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt.zip 2130706433 5000 4"
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 0 and summary.failed_searches == 1


@pytest.mark.parametrize("payload", [b"not a zip", None])
def test_run_search_rejects_corrupt_or_textless_archives(tmp_path, monkeypatch, payload):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        if payload is None:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("other.bin", "no txt here")
            path.write_bytes(buf.getvalue())
        else:
            path.write_bytes(payload)
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt.zip 2130706433 5000 4"
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 0 and summary.failed_searches == 1


def test_run_search_accepts_plain_text_results_archive(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - The Ickabog.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Different":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Different" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Different.txt 2130706433 5000 4"
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Different")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_collision_does_not_claim_discarded_metadata(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    existing = cfg.search.output_dir / "Author" / "Author - Title.epub"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"old")
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    search_count = {"n": 0}

    def on_send(network, target, text):
        if text == "@search Title":
            search_count["n"] += 1
            pack = 101 if search_count["n"] == 1 else 102
            irc.events.append(IrcMessage(network, "searchbot", target, f"xdcc #{pack} Author - Title.epub"))
        elif text.startswith("xdcc send #"):
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"new")
        return path

    def read_meta(path):
        if path.name == "Author - Title.epub":
            return ("Other", "Other")
        return ("Author", "Title")

    run_search(
        cfg,
        [Query("title", "Title"), Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requests = [t for _, _, t in irc.sent if t.startswith("xdcc send")]
    assert requests == ["xdcc send #101", "xdcc send #102"]
    assert existing.read_bytes() == b"old"


def _run_archive_case(tmp_path, monkeypatch, fake_download_offer, offer_filename, offer_size=4):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(network, "SearchOok", "bookarr", f"DCC SEND {offer_filename} 2130706433 5000 {offer_size}")
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    return run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )


def test_run_search_rejects_generic_spoofed_private_archive(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "attacker", "bookarr", "searching for Title results"))
            irc.events.append(
                IrcMessage(
                    network,
                    "attacker",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt.zip 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 0 and summary.failed_searches == 0 and called == []


def test_run_search_rejects_unexpected_auto_archive_filename(tmp_path, monkeypatch):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", "DCC SEND evil.zip 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and called == []
    assert any("filename" in line.lower() and "archive" in line.lower() for line in logged)


def test_run_search_private_bot_trust_does_not_carry_to_next_query(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search First":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "First" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_First.txt 2130706433 5000 4"
                )
            )
        elif text == "@search Second":
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Second.txt 2130706433 5000 4"
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "First"), Query("title", "Second")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert called == ["SearchBot_results_for_First.txt"]
    assert summary.candidates == 1


def test_run_search_bounds_archive_download_by_remaining_reply_window(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    ft = FakeTime()
    seen = {}

    class AdvancingIrc(FakeIrcGateway):
        def get_event(self, timeout=None):
            if timeout == 0:
                return None
            ft.now = 0.9
            return super().get_event(timeout)

    irc = AdvancingIrc([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        seen["max_seconds"] = kwargs.get("max_seconds")
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.failed_searches == 0
    assert seen["max_seconds"] == pytest.approx(0.1)


def test_run_search_long_result_archive_filename_parses_as_zip(tmp_path, monkeypatch):
    long_name = f"SearchBot_results_for_ {'x' * 230}Title.txt.zip"

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "truncated"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.txt", "!Bsk J K Rowling - Unmatched.epub\n")
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, long_name)
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_aggregates_multiple_archive_text_members(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("a.txt", "!Bsk J K Rowling - First.epub\n")
            zf.writestr("b.txt", "!Bsk J K Rowling - Second.epub\n")
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.candidates == 2 and summary.failed_searches == 0


def test_run_search_rejects_archive_with_too_many_text_members(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for index in range(21):
                zf.writestr(f"m{index}.txt", "")
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.candidates == 0 and summary.failed_searches == 1


def test_run_search_rejects_oversized_plain_text_results(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_bytes(b"x" * (1024 * 1024 + 1))
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.candidates == 0 and summary.failed_searches == 1


def test_run_search_rejects_unreadable_results_path(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        return dest / "missing.txt"

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.candidates == 0 and summary.failed_searches == 1
    assert not (tmp_path / "searches").exists()


def test_run_search_detected_bot_requires_current_notice_for_private_archive(tmp_path, monkeypatch):
    cfg = make_config(tmp_path, '      search_command: ""\n')
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Mixed":
            irc.events.append(IrcMessage(network, "SearchOok", target, "xdcc #7 Author - Other.epub"))
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Mixed.txt 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Mixed")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.failed_searches == 0 and called == []


def test_run_search_ignores_archive_at_reply_window_boundary(tmp_path, monkeypatch):
    cfg = make_config(tmp_path, '      search_bot: "SearchOok"\n')
    ft = FakeTime()
    called = []

    class DeadlineIrc(FakeIrcGateway):
        def get_event(self, timeout=None):
            if timeout == 0:
                return None
            ft.now = 1.0
            return super().get_event(timeout)

    irc = DeadlineIrc([("undernet", "#Bookz")])
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", "DCC SEND results.zip 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 0 and summary.failed_searches == 0 and called == []


def test_run_search_ignores_duplicate_archive_offer(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            offer = "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", offer))
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", offer.replace(" 5000 ", " 5001 ")))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert called == ["SearchBot_results_for_Title.txt"]
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_accepts_pinned_private_archive_on_multi_channel_network(tmp_path, monkeypatch):
    from loguru import logger

    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
    - name: "#Other"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Other")])
    called = []
    queued = {"done": False}

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title" and not queued["done"]:
            queued["done"] = True
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4",
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5001 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    warnings = [line for line in logged if "ignoring search results archive" in line.lower()]
    assert warnings == []
    assert called == ["SearchBot_results_for_Title.txt"]
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_auto_detects_private_bot_on_custom_channel(tmp_path, monkeypatch):
    from loguru import logger

    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
    - name: "#Custom"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Custom")])
    called = []

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title" and target == "#Custom":
            irc.events.append(
                IrcMessage(
                    network,
                    "Oatmeal",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "Oatmeal",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    warnings = [line for line in logged if "ignoring" in line.lower()]
    assert warnings == []
    assert called == ["SearchBot_results_for_Title.txt"]
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_rejects_noticeless_custom_channel_private_archive(tmp_path, monkeypatch):
    from loguru import logger

    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
    - name: "#Custom"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Custom")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title" and target == "#Custom":
            irc.events.append(
                IrcMessage(
                    network,
                    "Oatmeal",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and called == []
    assert any("untrusted sender" in line.lower() for line in logged)


def test_run_search_rejects_second_sender_archive_on_custom_channel(tmp_path, monkeypatch):
    from loguru import logger

    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
    - name: "#Custom"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Custom")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title" and target == "#Custom":
            irc.events.append(
                IrcMessage(
                    network,
                    "Oatmeal",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "Attacker",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and called == []
    assert any("untrusted sender" in line.lower() for line in logged)


def test_run_search_routes_delayed_pinned_private_archive_to_its_channel(tmp_path, monkeypatch):
    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
    - name: "#Custom"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Custom")])
    called = []

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title" and target == "#Custom":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4",
                )
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(IrcMessage(network, "Bsk", target, "DCC SEND raw.epub 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert "SearchBot_results_for_Title.txt" in called
    assert summary.candidates == 1
    assert ("undernet", "#Bookz", "!Bsk Author - Title.epub") in irc.sent
    assert not any(target == "#Custom" and text == "!Bsk Author - Title.epub" for _, target, text in irc.sent)


def test_run_search_routes_delayed_observed_custom_archive_to_its_channel(tmp_path, monkeypatch):
    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#CustomA"
      network: undernet
    - name: "#CustomB"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#CustomA"), ("undernet", "#CustomB")])
    called = []

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title" and target == "#CustomA":
            irc.events.append(
                IrcMessage(
                    network,
                    "Oatmeal",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
        elif text == "@search Title" and target == "#CustomB":
            irc.events.append(
                IrcMessage(
                    network,
                    "Oatmeal",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4",
                )
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(IrcMessage(network, "Bsk", target, "DCC SEND raw.epub 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert "SearchBot_results_for_Title.txt" in called
    assert summary.candidates == 1
    assert ("undernet", "#CustomA", "!Bsk Author - Title.epub") in irc.sent
    assert not any(target == "#CustomB" and text == "!Bsk Author - Title.epub" for _, target, text in irc.sent)


def test_run_search_rejects_forged_strict_notice_from_arbitrary_sender(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "attacker",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "attacker",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt.zip 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 0 and summary.failed_searches == 0 and called == []


def test_run_search_does_not_trust_self_certifying_archive_event(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "attacker",
                    "bookarr",
                    'DCC SEND SearchBot_results_for_ <<SearchBot>> Your search for "Title" has been accepted.zip 2130706433 5000 4',
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 0 and summary.failed_searches == 0 and called == []


def test_run_search_rejects_archive_whose_text_members_exceed_total_cap(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("a.txt", "A" * (600 * 1024))
            zf.writestr("b.txt", "B" * (600 * 1024))
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.candidates == 0 and summary.failed_searches == 1


def test_run_search_parses_misnamed_zip_results_archive(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.txt", "!Bsk J K Rowling - Unmatched.epub\n")
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_reoffers_archive_after_transient_failure(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    attempts = []

    def fake_download_offer(offer, dest, **kwargs):
        attempts.append(offer.filename)
        if len(attempts) == 1:
            raise OSError("temporary dcc failure")
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            offer = "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", offer))
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", offer))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert attempts == ["SearchBot_results_for_Title.txt", "SearchBot_results_for_Title.txt"]
    assert summary.candidates == 1 and summary.failed_searches == 1


def test_run_search_warns_once_for_repeated_untrusted_archive(tmp_path, monkeypatch):
    from loguru import logger

    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title":
            offer = "DCC SEND results.zip 2130706433 5000 4"
            irc.events.append(IrcMessage(network, "attacker", "bookarr", offer))
            irc.events.append(IrcMessage(network, "attacker", "bookarr", offer))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    warnings = [line for line in logged if "ignoring search results archive" in line.lower()]
    assert len(warnings) == 1
    assert summary.candidates == 0 and called == []


def test_run_backlog_downloads_archive_trigger_into_author_folder(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    called = []

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Backlog Book.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Author" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Author.txt 2130706433 5000 4",
                )
            )
        elif text == "!Bsk Author - Backlog Book.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"bookdata")
        return path

    def read_meta(path):
        if path.name == "Owned.epub":
            return ("Author", "Owned")
        return ("Author", "Backlog Book")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1 and summary.candidates == 1 and summary.downloaded == 1
    assert summary.failed_searches == 0
    assert called == ["SearchBot_results_for_Author.txt"]
    assert (library / "Author" / "Author - Backlog Book.epub").read_bytes() == b"bookdata"
    assert ("undernet", "#Bookz", "!Bsk Author - Backlog Book.epub") in irc.sent


def test_run_search_reads_plain_text_under_zip_offer_name(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_archive_works_on_multi_channel_network_with_search_bot(tmp_path, monkeypatch):
    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
      search_bot: SearchOok
    - name: "#Other"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Other")])
    called = []
    queued = {"done": False}

    def fake_download_offer(offer, dest, **kwargs):
        called.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title" and not queued["done"]:
            queued["done"] = True
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND results.txt 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert called == ["results.txt"]
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_reports_encrypted_results_archive(tmp_path, monkeypatch):
    from loguru import logger

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.txt", "!Bsk J K Rowling - Unmatched.epub\n")
        data = bytearray(buf.getvalue())
        data[6] |= 1
        central = data.find(b"PK\x01\x02")
        data[central + 8] |= 1
        path.write_bytes(bytes(data))
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = _run_archive_case(
            tmp_path,
            monkeypatch,
            fake_download_offer,
            "SearchBot_results_for_Title.txt.zip",
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and summary.failed_searches == 1
    assert any("invalid search results zip archive" in line.lower() for line in logged)


def test_run_search_reports_corrupt_deflate_results_archive(tmp_path, monkeypatch):
    from loguru import logger

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.txt", "!Bsk J K Rowling - Unmatched.epub\n" * 40)
        data = bytearray(buf.getvalue())
        name_length = int.from_bytes(data[26:28], "little")
        extra_length = int.from_bytes(data[28:30], "little")
        data_start = 30 + name_length + extra_length
        data[data_start : data_start + 4] = b"\xff\xff\xff\xff"
        path.write_bytes(bytes(data))
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = _run_archive_case(
            tmp_path,
            monkeypatch,
            fake_download_offer,
            "SearchBot_results_for_Title.txt.zip",
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and summary.failed_searches == 1
    assert any("invalid search results zip archive" in line.lower() for line in logged)


def test_run_search_rejects_untrusted_private_archive_on_unconfigured_other_channel(tmp_path, monkeypatch):
    from loguru import logger

    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
      search_bot: SearchOok
    - name: "#Other"
      network: undernet
""",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz"), ("undernet", "#Other")])
    called = []
    monkeypatch.setattr("bookarr.runner.download_offer", lambda *a, **k: called.append(True))

    def on_send(network, target, text):
        if text == "@search Title" and target == "#Other":
            irc.events.append(
                IrcMessage(
                    network,
                    "Attacker",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4",
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.candidates == 0 and called == []
    assert any("untrusted sender" in line.lower() for line in logged)


def test_run_search_decodes_cp1252_archive_text(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_bytes("!Bsk Author - Café.epub\n".encode("cp1252"))
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Café":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Café" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_Cafe.txt 2130706433 5000 4",
                )
            )
        elif text == "!Bsk Author - Café.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    summary = run_search(
        cfg,
        [Query("title", "Café")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Café"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.downloaded == 1 and summary.failed_searches == 0
    assert ("undernet", "#Bookz", "!Bsk Author - Café.epub") in irc.sent


def test_run_search_strips_utf8_bom_from_archive_text(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_bytes(b"\xef\xbb\xbf!Bsk J K Rowling - Unmatched.epub\n")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_accepts_archive_offer_at_exact_size_cap(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk J K Rowling - Unmatched.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(
        tmp_path,
        monkeypatch,
        fake_download_offer,
        "SearchBot_results_for_Title.txt",
        offer_size=5 * 1024 * 1024,
    )
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_accepts_archive_with_exact_member_cap(tmp_path, monkeypatch):
    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("m0.txt", "!Bsk J K Rowling - Unmatched.epub\n")
            for index in range(1, 20):
                zf.writestr(f"m{index}.txt", "")
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_accepts_archive_at_exact_extracted_total_cap(tmp_path, monkeypatch):
    line = "!Bsk J K Rowling - Unmatched.epub\n"
    payload = line + "x" * (1024 * 1024 - len(line))

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.txt", payload)
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.candidates == 1 and summary.failed_searches == 0


def test_run_search_accepts_plain_text_at_exact_size_cap(tmp_path, monkeypatch):
    line = "!Bsk J K Rowling - Unmatched.epub\n"
    payload = line + "x" * (1024 * 1024 - len(line))

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text(payload, encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.candidates == 1 and summary.failed_searches == 0


def seed_score(repo: PackRepository, *, bot: str, pack_number: int, completed: bool, tmp_path: Path) -> None:
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", bot, pack_number, "Seed - Seed.epub", "Seed", "Seed"))
    if completed:
        repo.mark_completed(rec.id, tmp_path / f"seed-{pack_number}.epub")
    else:
        repo.mark_failed(rec.id, "seed failure")


def test_run_search_tries_known_good_user_before_earlier_neutral(tmp_path):
    cfg = make_config(tmp_path)
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Good", pack_number=901, completed=True, tmp_path=tmp_path)
    seed_score(repo, bot="Bad", pack_number=902, completed=False, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #103 Author - Title.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [t for _, _, t in irc.sent if t.startswith("xdcc send")]
    assert requested == ["xdcc send #103"]
    assert summary.downloaded == 1


def test_run_search_respects_prioritize_good_users_false(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Good", pack_number=901, completed=True, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "Neutral", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #101"]
    assert summary.downloaded == 1


def test_run_search_falls_back_to_known_bad_user_after_neutral_fails(tmp_path):
    cfg = make_config(tmp_path)
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Bad", pack_number=901, completed=False, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Neutral", target, "no dcc here"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #102", "xdcc send #101"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_backlog_tries_known_good_user_before_earlier_neutral(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Good", pack_number=901, completed=True, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Meta Author", "Meta Title")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #102"]
    assert summary.downloaded == 1


def test_run_backlog_respects_prioritize_good_users_false(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Good", pack_number=901, completed=True, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "Neutral", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Meta Author", "Meta Title")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #101"]
    assert summary.downloaded == 1


def test_run_search_refreshes_scores_between_queries(tmp_path):
    cfg = make_config(tmp_path)
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search First":
            irc.events.append(IrcMessage(network, "Promote", target, "xdcc #201 Author - First.epub"))
        elif text == "xdcc send #201":
            irc.events.append(IrcMessage(network, "Promote", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))
        elif text == "@search Second":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Second.epub"))
            irc.events.append(IrcMessage(network, "Promote", target, "xdcc #102 Author - Second.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Promote", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    metas = iter([("Author", "First"), ("Author", "Second")])
    summary = run_search(
        cfg,
        [Query("title", "First"), Query("title", "Second")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda path: next(metas),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [t for _, _, t in irc.sent if t.startswith("xdcc send")]
    assert requested == ["xdcc send #201", "xdcc send #102"]
    assert summary.downloaded == 2


def test_run_search_drops_non_allowed_formats_but_counts_all_candidates(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.mobi"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Title.EPUB"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 2 and summary.downloaded == 1
    assert ("undernet", "searchbot", "xdcc send #101") not in irc.sent
    assert ("undernet", "searchbot", "xdcc send #102") in irc.sent


def test_run_search_owned_book_in_other_format_still_skips(tmp_path):
    cfg = make_config(tmp_path)
    existing = cfg.search.output_dir / "Author" / "Author - Owned.mobi"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("x", encoding="utf-8")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Owned.epub"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    summary = run_search(
        cfg,
        [Query("author", "Author")],
        irc=irc,
        repository=repo,
        downloader=lambda offer, dest, idle: dest,
        metadata_reader=lambda p: ("Author", "Owned"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.skipped_owned == 1 and summary.downloaded == 0
    assert ("undernet", "searchbot", "xdcc send #101") not in irc.sent


def test_run_backlog_drops_non_allowed_formats(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.mobi"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Title.azw3"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #103 Author - Title.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Meta Author", "Meta Title")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 3 and summary.downloaded == 1
    assert ("undernet", "searchbot", "xdcc send #101") not in irc.sent
    assert (library / "Author" / "Meta Author - Meta Title.epub").read_bytes() == b"data"


def test_run_search_rejects_dcc_offer_in_non_allowed_format(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.mobi 127.0.0.1 5000 4"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1 and summary.failed_packs == 1
    assert (cfg.search.output_dir / "Author" / "Author - Title.epub").exists()
    assert not list(cfg.search.output_dir.glob("**/*.mobi"))


def test_run_search_respects_format_order(tmp_path):
    cfg = make_config(tmp_path, "download:\n  formats:\n    - mobi\n    - epub\n")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #103 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.mobi"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.mobi 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requests = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requests == ["xdcc send #101"]
    assert summary.downloaded == 1 and not summary.had_failures


def test_run_backlog_respects_format_order_and_falls_back(tmp_path):
    cfg = make_config(tmp_path, "download:\n  formats:\n    - mobi\n    - epub\n")
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #103 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.mobi"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "no offer"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Meta Author", "Meta Title")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requests = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requests == ["xdcc send #101", "xdcc send #103"]
    assert summary.downloaded == 1 and summary.failed_packs == 1
    assert (library / "Author" / "Meta Author - Meta Title.epub").read_bytes() == b"data"


def test_run_search_counts_owned_candidate_dropped_for_format(tmp_path):
    cfg = make_config(tmp_path)
    existing = cfg.search.output_dir / "Author" / "Author - Owned.mobi"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("x", encoding="utf-8")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Owned.mobi"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("author", "Author")],
        irc=irc,
        repository=repo,
        downloader=lambda offer, dest, idle: dest,
        metadata_reader=lambda p: ("Author", "Owned"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.skipped_owned == 1 and summary.downloaded == 0
    assert not any(text.startswith("xdcc send") for _, _, text in irc.sent)


def test_run_backlog_counts_owned_candidate_dropped_for_format(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.mobi").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Owned.mobi"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=lambda offer, dest, idle: dest,
        metadata_reader=lambda p: ("Author", "Owned"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.skipped_owned == 1 and summary.downloaded == 0
    assert not any(text.startswith("xdcc send") for _, _, text in irc.sent)


def test_run_search_format_order_applies_when_good_user_ranking_disabled(tmp_path):
    cfg = make_config(
        tmp_path, "search:\n  prioritize_good_users: false\ndownload:\n  formats:\n    - mobi\n    - epub\n"
    )
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #103 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.mobi"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.mobi 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requests = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requests == ["xdcc send #101"]
    assert summary.downloaded == 1 and not summary.had_failures


def test_run_search_saves_raw_archive_and_parsed_listing(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    raw_text = b"!Bsk J K Rowling - The Ickabog.epub\n"

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_bytes(raw_text)
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search the ickabog":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "the ickabog" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_the ickabog.txt 2130706433 5000 4",
                )
            )
        elif text == "!Bsk J K Rowling - The Ickabog.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "the ickabog")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("J K Rowling", "The Ickabog"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.downloaded == 1
    assert (cfg.search.output_dir / "J. K. Rowling" / "J. K. Rowling - The Ickabog.epub").is_file()
    raw = cfg.search.results_dir / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_the ickabog.txt"
    assert raw.read_bytes() == raw_text
    parsed = raw.with_suffix(".parsed.json")
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert payload["query"] == "the ickabog"
    assert payload["query_kind"] == "title"
    assert payload["network"] == "undernet"
    assert payload["channel"] == "#Bookz"
    assert payload["timestamp"] == "2026-12-22T15:25:04Z"
    assert payload["source_filename"] == "SearchBot_results_for_the ickabog.txt"
    assert len(payload["candidates"]) == 1
    candidate = payload["candidates"][0]
    assert candidate["network"] == "undernet"
    assert candidate["channel"] == "#Bookz"
    assert candidate["bot"] == "Bsk"
    assert isinstance(candidate["pack_number"], int) and candidate["pack_number"] > 0
    assert candidate["filename"] == "J K Rowling - The Ickabog.epub"
    assert candidate["title"] == "The Ickabog"
    assert candidate["author"] == "J K Rowling"
    assert set(candidate) == {"network", "channel", "bot", "pack_number", "filename", "title", "author"}
    assert parsed.read_text(encoding="utf-8").endswith("\n")


def test_run_backlog_saves_results_archive_with_author_query(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Backlog Book.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Author" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Author.txt 2130706433 5000 4"
                )
            )
        elif text == "!Bsk Author - Backlog Book.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"bookdata")
        return path

    def read_meta(path):
        if path.name == "Owned.epub":
            return ("Author", "Owned")
        return ("Author", "Backlog Book")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    parsed = cfg.search.results_dir / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Author.parsed.json"
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert payload["query"] == "Author" and payload["query_kind"] == "author"
    assert payload["candidates"][0]["filename"] == "Author - Backlog Book.epub"


def test_run_search_parsed_listing_keeps_filtered_out_candidates(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.mobi\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.candidates == 1 and summary.downloaded == 0
    parsed = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.parsed.json"
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert [c["filename"] for c in payload["candidates"]] == ["Author - Title.mobi"]


def test_run_search_overwrites_existing_results_files(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    results = tmp_path / "searches"
    results.mkdir()
    raw = results / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt"
    parsed = raw.with_suffix(".parsed.json")
    raw.write_text("old", encoding="utf-8")
    parsed.write_text("old", encoding="utf-8")

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.downloaded == 1
    assert raw.read_text(encoding="utf-8") == "!Bsk Author - Title.epub\n"
    assert json.loads(parsed.read_text(encoding="utf-8"))["query"] == "Title"


def test_run_search_keeps_raw_archive_without_listing_on_parse_failure(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        path.write_bytes(b"not a zip")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.failed_searches == 1
    raw = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt.zip"
    assert raw.read_bytes() == b"not a zip"
    assert not raw.with_suffix(".parsed.json").exists()


def test_run_search_sanitises_unsafe_offer_filename_into_results_dir(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "searchbot_results_for_../evil?.txt")
    assert summary.failed_searches == 0
    saved = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-evil_.txt"
    assert saved.is_file()
    assert sorted(p.name for p in (tmp_path / "searches").iterdir() if p.is_file()) == sorted(
        [
            saved.name,
            "20261222T152504Z-undernet-#Bookz-evil_.parsed.json",
        ]
    )
    assert not (tmp_path / "evil").exists() and not (tmp_path / "evil_.txt").exists()


def test_run_search_truncates_long_offer_filename_keeping_suffix(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    long_name = "SearchBot_results_for_" + "A" * 300 + ".txt"

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, long_name)
    assert summary.failed_searches == 0
    saved = list((tmp_path / "searches").glob("20261222T152504Z-undernet-#Bookz-*.txt"))
    assert len(saved) == 1
    assert len(saved[0].name.encode("utf-8")) <= 255
    assert saved[0].name.endswith(".txt")
    assert saved[0].with_suffix(".parsed.json").is_file()


def test_run_search_warns_and_continues_when_results_dir_unusable(tmp_path, monkeypatch):
    from loguru import logger

    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path, extra="search:\n  results_dir: blocked\n")
    (tmp_path / "blocked").write_text("not a directory", encoding="utf-8")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
                )
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            downloader=fake_download,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.downloaded == 1
    assert any("cannot save search results archive" in line.lower() for line in logged)


def test_run_search_warns_when_parsed_listing_write_fails(tmp_path, monkeypatch):
    from loguru import logger

    freeze_runner_time(monkeypatch)
    parsed = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.parsed.json"
    parsed.mkdir(parents=True)
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
                )
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            downloader=fake_download,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.downloaded == 1
    assert any("cannot write parsed search results" in line.lower() for line in logged)


def test_run_search_caps_saved_basename_for_long_network_and_channel(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    long_network = "n" * 300
    long_channel = "#" + "c" * 300
    long_offer = "SearchBot_results_for_" + "A" * 300 + ".txt"
    cfg = make_config(
        tmp_path,
        extra=f"irc:\n  networks:\n    {long_network}:\n      host: irc.example.org\n      port: 6667\n"
        f"  channels:\n    - name: '{long_channel}'\n      network: {long_network}\n      search_bot: SearchOok\n",
    )
    irc = FakeIrcGateway([(long_network, long_channel)])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", f"DCC SEND {long_offer} 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.failed_searches == 0
    files = sorted((tmp_path / "searches").iterdir())
    assert len(files) == 2
    raw = next(p for p in files if p.name.endswith(".txt"))
    parsed = raw.with_name(raw.name[: -len(".txt")] + ".parsed.json")
    assert len(raw.name.encode("utf-8")) <= 255
    assert len(parsed.name.encode("utf-8")) <= 255
    assert parsed.is_file()


def test_run_search_warns_and_continues_on_unencodable_query(tmp_path, monkeypatch):
    from loguru import logger

    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text.startswith("@search "):
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
                )
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title\ud800")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.failed_searches == 0
    assert summary.candidates == 1
    assert any("cannot write parsed search results" in line.lower() for line in logged)
    raw = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt"
    assert raw.is_file()


def test_run_search_hidden_archive_suffix_and_dotted_network_pair(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    cfg = make_config(
        tmp_path,
        extra="irc:\n  networks:\n    under.net:\n      host: irc.example.org\n      port: 6667\n"
        "  channels:\n    - name: '#Bookz'\n      network: under.net\n      search_bot: SearchOok\n",
    )
    irc = FakeIrcGateway([("under.net", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", "DCC SEND .txt 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.failed_searches == 0
    raw = tmp_path / "searches" / "20261222T152504Z-under.net-#Bookz-unknown.txt"
    assert raw.is_file()
    parsed = raw.with_name(raw.name[: -len(".txt")] + ".parsed.json")
    assert parsed.is_file()
    assert json.loads(parsed.read_text(encoding="utf-8"))["source_filename"] == ".txt"


def test_run_search_saves_zip_archive_and_pairs_parsed_listing(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("results.txt", "!Bsk Author - Title.epub\n")
        path.write_bytes(buf.getvalue())
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.failed_searches == 0 and summary.candidates == 1
    raw = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt.zip"
    assert raw.is_file()
    parsed = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt.parsed.json"
    assert parsed.is_file()
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert payload["query"] == "Title" and payload["candidates"][0]["filename"] == "Author - Title.epub"


def test_run_search_parsed_listing_writes_null_author(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Title.epub\n", encoding="utf-8")
        return path

    _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    parsed = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.parsed.json"
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert payload["candidates"][0]["filename"] == "Title.epub"
    assert payload["candidates"][0]["author"] is None


def test_run_search_parsed_listing_keeps_non_ascii_literal(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Café - Title.epub\n", encoding="utf-8")
        return path

    _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    parsed = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.parsed.json"
    text = parsed.read_text(encoding="utf-8")
    assert "Café" in text and "\\u00e9" not in text


def test_run_search_parse_failure_clears_stale_parsed_listing_on_overwrite(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    results = tmp_path / "searches"
    results.mkdir()
    raw = results / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt.zip"
    parsed = results / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt.parsed.json"
    raw.write_text("old", encoding="utf-8")
    parsed.write_text("old-listing", encoding="utf-8")

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        path.write_bytes(b"not a zip")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.failed_searches == 1
    assert raw.read_bytes() == b"not a zip"
    assert not parsed.exists()


def test_run_search_warns_and_continues_on_unencodable_offer_filename(tmp_path, monkeypatch):
    from loguru import logger

    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    bad_offer = "SearchBot_results_for_\ud800.txt"

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(IrcMessage(network, "SearchOok", "bookarr", f"DCC SEND {bad_offer} 2130706433 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
        summary = run_search(
            cfg,
            [Query("title", "Title")],
            irc=irc,
            repository=repo,
            metadata_reader=lambda p: ("Author", "Title"),
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
    finally:
        logger.remove(handler_id)
    assert summary.failed_searches == 0
    assert summary.candidates == 0
    assert any("cannot save search results archive" in line.lower() for line in logged)
    assert not cfg.search.results_dir.exists()


def test_run_search_custom_output_pattern(tmp_path):
    cfg = make_config(tmp_path, 'search:\n  output_pattern: "%a/%t by %a.%e"\n')
    assert cfg.search.output_pattern == "%a/%t by %a.%e"
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Author" / "Title by Author.epub").read_bytes() == b"data"


def test_run_backlog_custom_output_pattern_uses_final_segment(tmp_path):
    cfg = make_config(tmp_path, 'search:\n  output_pattern: "%a/%t by %a.%e"\n')
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Missing.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Author", "Missing")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (library / "Author" / "Missing by Author.epub").read_bytes() == b"data"


def test_run_search_joins_multiple_creators_in_output_pattern(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search CoAuthored":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author One - CoAuthored.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.epub"
        p.write_bytes(_epub_bytes("CoAuthored", ("Author One", "Author Two")))
        return p

    summary = run_search(
        cfg,
        [Query("title", "CoAuthored")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Author One & Author Two" / "Author One & Author Two - CoAuthored.epub").exists()


def test_run_search_escaped_pattern_skips_existing_destination(tmp_path):
    cfg = make_config(tmp_path, 'search:\n  output_pattern: "../outside/%a.%e"\n')
    outside = tmp_path / "outside"
    outside.mkdir()
    existing = outside / "Author.epub"
    existing.write_bytes(b"old")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"new")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 0
    assert [text for _, _, text in irc.sent if text.startswith("xdcc send")] == []
    assert existing.read_bytes() == b"old"


def test_run_search_canonicalises_one_word_metadata_author_from_author_query(tmp_path):
    cfg = make_config(tmp_path)
    old_folder = cfg.search.output_dir / "Walliams, David"
    old_folder.mkdir(parents=True)
    old_file = old_folder / "Walliams, David - Demon Dentist.epub"
    old_file.write_bytes(b"old")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search David walliams":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 David Walliams - Joe Millionnaire [FR].epub",
                )
            )
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("author", "David walliams")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams", "Joe Millionnaire"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    destination = cfg.search.output_dir / "David Walliams" / "David Walliams - Joe Millionnaire.epub"
    assert summary.downloaded == 1
    assert destination.read_bytes() == b"data"
    assert old_file.read_bytes() == b"old"
    assert repo.is_completed(network="undernet", channel="#Bookz", bot="searchbot", pack_number=101)
    record = repo.get_or_create(
        PackSpec(
            "undernet",
            "#Bookz",
            "searchbot",
            101,
            "David Walliams - Joe Millionnaire [FR].epub",
            "David Walliams",
            "Joe Millionnaire [FR]",
        )
    )
    assert record.author == "David Walliams"
    assert record.destination_path == str(destination)


def test_run_search_uses_first_matching_author_query_in_input_order(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search david walliams":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Other Author - Other.epub"))
        elif text == "@search David WALLIAMS":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #102 David Walliams - Joe Millionnaire.epub")
            )
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("author", "david walliams"), Query("author", "David WALLIAMS")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams", "Joe Millionnaire"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "David Walliams" / "David Walliams - Joe Millionnaire.epub").read_bytes() == b"data"
    assert not (cfg.search.output_dir / "David WALLIAMS").exists()


def test_run_backlog_keeps_one_word_metadata_author_and_canonicalises_filename(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "David Walliams").mkdir(parents=True)
    (library / "David Walliams" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search David Walliams":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 David Walliams - Missing.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("David Walliams", "Owned") if path.name == "Owned.epub" else ("Walliams", "Missing")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (library / "David Walliams" / "Walliams - Missing.epub").read_bytes() == b"data"
    assert not (library / "David Walliams" / "David Walliams - Missing.epub").exists()


def test_run_search_title_matched_candidate_uses_run_author_query_fallback(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search David walliams":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Other Author - Other.epub"))
        elif text == "@search Joe Millionnaire":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #102 David Walliams - Joe Millionnaire.epub")
            )
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("author", "David walliams"), Query("title", "Joe Millionnaire")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams", "Joe Millionnaire"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "David Walliams" / "David Walliams - Joe Millionnaire.epub").read_bytes() == b"data"


def test_run_search_skips_request_when_candidate_destination_exists(tmp_path):
    cfg = make_config(tmp_path)
    existing = cfg.search.output_dir / "Author" / "Author - Title.epub"
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_bytes(b"old")
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    calls: list[str] = []

    def fake_download(offer, dest, idle):
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"new")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 0 and summary.failed_packs == 0
    assert [text for _, _, text in irc.sent if text.startswith("xdcc")] == []
    assert calls == []
    assert existing.read_bytes() == b"old"


def test_run_search_pre_request_skip_does_not_clear_unresponsive_mark(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    existing = cfg.search.output_dir / "Author" / "Author - Two.epub"
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search One":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - One.epub"))
        elif text == "@search Two":
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_bytes(b"existing")
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Two.epub"))
        elif text == "@search Three":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #103 Author - Three.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #104 Author - Three.epub"))
        elif text == "xdcc send #104":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def read_meta(path):
        if path.name == "Author - Two.epub":
            return ("Author", "Two")
        if path.name == "raw.epub":
            return ("Author", "Three")
        return ("Author", "Two")

    summary = run_search(
        cfg,
        [Query("title", "One"), Query("title", "Two"), Query("title", "Three")],
        irc=irc,
        repository=repo,
        downloader=_offer_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [text for _, _, text in irc.sent if text.startswith("xdcc send")]
    assert requested == ["xdcc send #101", "xdcc send #104"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_backlog_skips_request_when_candidate_destination_exists(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    author_dir = library / "Author"
    author_dir.mkdir(parents=True)
    owned = author_dir / "Owned.epub"
    owned.write_bytes(b"corrupt")
    existing = author_dir / "Author - Title.epub"
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            existing.write_bytes(b"old")
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    calls: list[str] = []

    def fake_download(offer, dest, idle):
        calls.append(offer.filename)
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"new")
        return p

    def read_meta(path):
        if path.name == "Owned.epub":
            return ("Author", "Owned")
        return ("Author", "Title")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 0 and summary.failed_packs == 0
    assert [text for _, _, text in irc.sent if text.startswith("xdcc")] == []
    assert calls == []
    assert existing.read_bytes() == b"old"
