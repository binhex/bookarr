"""Integration test for search mode downloading a pack over a real DCC socket."""

import io
import socket
import threading
import zipfile

import pytest

from bookarr.config import load_config
from bookarr.db import PackRepository
from bookarr.events import IrcMessage
from bookarr.runner import run_search
from bookarr.search import Query
from tests.fakes import FakeIrcGateway

pytestmark = pytest.mark.integration

YAML = """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  allow_private_dcc: true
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


def test_search_mode_downloads_via_dcc_socket(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(YAML, encoding="utf-8")
    cfg = load_config(None, project_root=tmp_path)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    payload = b"fake-ebook"

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            conn.settimeout(1.0)
            try:
                while conn.recv(4):
                    pass
            except TimeoutError:
                pass
        server.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(
                IrcMessage(network, "searchbot", target, f"DCC SEND raw.epub 127.0.0.1 {port} {len(payload)}")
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
    thread.join(timeout=1.0)
    assert summary.downloaded == 1 and not summary.had_failures
    assert (cfg.search.output_dir / "Author" / "Author - Title.epub").read_bytes() == payload
    assert not list(cfg.search.output_dir.glob("*.part"))


def _serve_payload(payload: bytes) -> tuple[int, threading.Thread]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.sendall(payload)
            conn.settimeout(1.0)
            try:
                while conn.recv(4):
                    pass
            except (TimeoutError, OSError):
                pass
        server.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return port, thread


def test_search_mode_downloads_archive_results_via_dcc_socket(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(YAML, encoding="utf-8")
    cfg = load_config(None, project_root=tmp_path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("results.txt", "!Bsk Author - Title.epub\n")
    archive_payload = buf.getvalue()
    book_payload = b"archive-ebook"
    archive_port, archive_thread = _serve_payload(archive_payload)
    book_port, book_thread = _serve_payload(book_payload)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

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
                    f"DCC SEND SearchBot_results_for_Title.txt.zip 127.0.0.1 {archive_port} {len(archive_payload)}",
                )
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(
                IrcMessage(
                    network,
                    "Bsk",
                    "bookarr",
                    f"DCC SEND raw.epub 127.0.0.1 {book_port} {len(book_payload)}",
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
    archive_thread.join(timeout=1.0)
    book_thread.join(timeout=1.0)
    assert summary.candidates == 1 and summary.downloaded == 1 and not summary.had_failures
    assert ("undernet", "#Bookz", "!Bsk Author - Title.epub") in irc.sent
    assert (cfg.search.output_dir / "Author" / "Author - Title.epub").read_bytes() == book_payload
    assert not list(cfg.search.output_dir.glob("*.part"))
