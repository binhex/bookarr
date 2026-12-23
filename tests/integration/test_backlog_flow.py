"""Integration test for backlog mode downloading a missing book over a real DCC socket."""

import socket
import threading

import pytest

from bookarr.config import load_config
from bookarr.db import PackRepository
from bookarr.events import IrcMessage
from bookarr.runner import run_backlog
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


def test_backlog_mode_downloads_missing_book_via_dcc_socket(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(YAML, encoding="utf-8")
    cfg = load_config(None, project_root=tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    corrupt = b"corrupt-existing"
    existing = library / "Author" / "Existing.epub"
    existing.write_bytes(corrupt)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    payload = b"new-book"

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
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Missing.epub"))
        elif text == "xdcc send #102":
            irc.events.append(
                IrcMessage(network, "searchbot", target, f"DCC SEND raw.epub 127.0.0.1 {port} {len(payload)}")
            )

    irc.script = on_send

    def read_meta(path):
        return ("Author", "Existing") if path.name == "Existing.epub" else ("Author", "Missing")

    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    thread.join(timeout=1.0)
    assert summary.downloaded == 1 and not summary.had_failures
    assert (library / "Author" / "Author - Missing.epub").read_bytes() == payload
    assert existing.read_bytes() == corrupt
    assert [text for _, _, text in irc.sent if "xdcc send" in text] == ["xdcc send #102"]

    irc.sent.clear()
    second_repo = PackRepository(tmp_path / "second.db")
    second_summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=second_repo,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert second_summary.downloaded == 0 and second_summary.skipped_owned == 1
    assert [text for _, _, text in irc.sent if "xdcc send" in text] == []
