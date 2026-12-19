"""Unit tests for Bookarr runner search and backlog orchestration."""

import io
import zipfile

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
    assert (cfg.search.output_dir / "Author - Title.epub").exists()
    assert irc.closed
    assert ("undernet", "#Bookz", "@search Title") in irc.sent
    assert ("undernet", "searchbot", "xdcc send #101") in irc.sent


def test_run_search_skips_owned_and_serial_falls_back(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    (cfg.search.output_dir / "Author - Owned.epub").write_text("x", encoding="utf-8")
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
    assert (library / "Author" / "Meta Title.epub").read_bytes() == b"data"
    assert irc.available_channels() == [("undernet", "#Bookz")]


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
    assert (library / "New Author" / "Missing.epub").read_bytes() == b"data"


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
        assert (lib / "Author" / "Missing.epub").read_bytes() == b"data"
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
    existing = cfg.search.output_dir / "Author - Title.epub"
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
    assert (library / "AC_DC" / "Missing.epub").read_bytes() == b"data"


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


def test_run_search_collision_does_not_claim_discarded_metadata(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    existing = cfg.search.output_dir / "Author - Title.epub"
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
