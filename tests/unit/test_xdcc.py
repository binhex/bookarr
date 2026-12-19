"""Unit tests for Bookarr XDCC formatting and DCC downloading."""

import io
import socket
import threading
import time
import zipfile

import pytest

from bookarr.library import read_metadata
from bookarr.xdcc import DccOffer, XdccError, download_offer, format_pack_request, parse_dcc_send

pytestmark = pytest.mark.unit


def test_parse_dcc_send_and_pack_request():
    assert parse_dcc_send("\x01DCC SEND Author - Book.epub 2130706433 5000 5\x01") == DccOffer(
        "Author - Book.epub", "127.0.0.1", 5000, 5
    )
    assert parse_dcc_send("DCC SEND Book.epub 10.0.0.2 6000 12") == DccOffer("Book.epub", "10.0.0.2", 6000, 12)
    assert parse_dcc_send("DCC SEND bad") is None
    assert parse_dcc_send("\x01DCC SEND Book.epub notanip 6000 12\x01") is None
    assert format_pack_request(101) == "xdcc send #101"


def test_parse_dcc_send_edge_cases():
    assert parse_dcc_send('dcc send "Author - Book With Spaces.epub" 2130706433 5000 5') == DccOffer(
        "Author - Book With Spaces.epub", "127.0.0.1", 5000, 5
    )
    assert parse_dcc_send("DCC SEND Empty.epub 10.0.0.2 6000 0") is None
    assert parse_dcc_send("DCC SEND Book.epub 10.0.0.2 0 12") is None
    assert parse_dcc_send("DCC SEND Book.epub 10.0.0.2 65536 12") is None
    assert parse_dcc_send("DCC SEND Book.epub 10.0.0.2 6000 -1") is None
    assert parse_dcc_send("DCC SEND Book.epub 10.0.0.2 6000 many") is None
    assert parse_dcc_send("DCC SEND Book.epub 4294967296 6000 12") is None
    assert parse_dcc_send("DCC CHAT Book.epub 10.0.0.2 6000 12") is None
    assert parse_dcc_send("DCC SEND  6000 12") is None
    assert parse_dcc_send("") is None


def serve_once(payload: bytes, received_acks: list[bytes]) -> tuple[int, threading.Thread]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def run():
        conn, _ = server.accept()
        with conn:
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            conn.settimeout(2.0)
            try:
                while True:
                    ack = conn.recv(4)
                    if not ack:
                        break
                    received_acks.append(ack)
            except TimeoutError:
                pass
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return port, thread


def serve_stall() -> tuple[int, threading.Thread]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def run():
        conn, _ = server.accept()
        with conn:
            time.sleep(0.6)
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return port, thread


def test_download_offer_success_and_cleanup(tmp_path):
    acks: list[bytes] = []
    payload = b"hello-ebook"
    port, thread = serve_once(payload, acks)
    offer = DccOffer("Author - Title.epub", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True)
    thread.join(2.0)
    assert path.read_bytes() == payload
    assert path.name.startswith(".") and path.name.endswith("-Author - Title.epub")
    assert acks
    assert list(tmp_path.iterdir()) == [path]


def test_download_offer_sanitizes_filename(tmp_path):
    port, thread = serve_once(b"data", [])
    offer = DccOffer("../../evil:name.epub", "127.0.0.1", port, 4)
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True)
    thread.join(2.0)
    assert path.parent == tmp_path
    assert path.name.startswith(".") and path.name.endswith("-evil_name.epub")


def test_download_offer_size_mismatch_and_refused(tmp_path):
    port, thread = serve_once(b"short", [])
    offer = DccOffer("Book.epub", "127.0.0.1", port, 20)
    with pytest.raises(XdccError):
        download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True)
    thread.join(2.0)
    assert list(tmp_path.iterdir()) == []
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    dead_port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(XdccError):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", dead_port, 1),
            tmp_path,
            idle_timeout=0.2,
            connect_timeout=0.2,
            allow_private_hosts=True,
        )


def test_download_offer_oversized_and_stalled(tmp_path):
    port, thread = serve_once(b"too-much-data", [])
    with pytest.raises(XdccError):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", port, 5), tmp_path, idle_timeout=1.0, allow_private_hosts=True
        )
    thread.join(2.0)
    assert list(tmp_path.iterdir()) == []
    stall_port, stall_thread = serve_stall()
    with pytest.raises(XdccError):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", stall_port, 5), tmp_path, idle_timeout=0.2, allow_private_hosts=True
        )
    stall_thread.join(2.0)
    assert list(tmp_path.iterdir()) == []


def serve_hold(payload: bytes, hold_seconds: float = 0.6) -> tuple[int, threading.Thread]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def run():
        conn, _ = server.accept()
        with conn:
            conn.sendall(payload)
            time.sleep(hold_seconds)
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return port, thread


def epub_bytes(title: str, author: str) -> bytes:
    container = '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
    opf = f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title><dc:creator>{author}</dc:creator></metadata></package>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
    return buf.getvalue()


def test_download_offer_exact_size_sender_stays_open(tmp_path):
    payload = b"complete"
    port, thread = serve_hold(payload, hold_seconds=0.6)
    offer = DccOffer("Book.epub", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=0.2, allow_private_hosts=True)
    assert path.read_bytes() == payload
    thread.join(1.0)


def test_download_offer_returns_metadata_readable_path(tmp_path):
    payload = epub_bytes("Real Title", "Real Author")
    port, thread = serve_once(payload, [])
    offer = DccOffer("raw.epub", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True)
    thread.join(2.0)
    assert path.suffix == ".epub"
    assert read_metadata(path) == ("Real Author", "Real Title")


def test_download_offer_rejects_non_global_host_by_default(tmp_path, monkeypatch):
    def forbidden_connect(*args, **kwargs):
        raise AssertionError("must not connect to non-global DCC host")

    monkeypatch.setattr("bookarr.xdcc.socket.create_connection", forbidden_connect)
    offer = DccOffer("Book.epub", "127.0.0.1", 5000, 1)
    with pytest.raises(XdccError, match="non-global"):
        download_offer(offer, tmp_path, idle_timeout=0.1)


def test_download_offer_allows_private_host_when_enabled(tmp_path):
    payload = b"data"
    port, thread = serve_once(payload, [])
    offer = DccOffer("Book.epub", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True)
    thread.join(2.0)
    assert path.read_bytes() == payload


def test_parse_dcc_send_rejects_size_over_4gib():
    assert parse_dcc_send("DCC SEND Book.epub 10.0.0.2 6000 4294967296") is None


def test_download_offer_rejects_oversized_offer(tmp_path, monkeypatch):
    monkeypatch.setattr("bookarr.xdcc.socket.create_connection", lambda *a, **k: pytest.fail("must not connect"))
    with pytest.raises(XdccError):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", 5000, 4294967296), tmp_path, idle_timeout=0.1, allow_private_hosts=True
        )


def test_download_offer_cleans_part_on_unexpected_exception(tmp_path, monkeypatch):
    class BadConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def settimeout(self, timeout):
            pass

        def recv(self, size):
            raise RuntimeError("boom")

    monkeypatch.setattr("bookarr.xdcc.socket.create_connection", lambda *a, **k: BadConnection())
    with pytest.raises((XdccError, RuntimeError)):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", 5000, 4), tmp_path, idle_timeout=0.1, allow_private_hosts=True
        )
    assert list(tmp_path.iterdir()) == []


def test_zero_byte_offer_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr("bookarr.xdcc.socket.create_connection", lambda *a, **k: pytest.fail("must not connect"))
    with pytest.raises(XdccError):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", 5000, 0), tmp_path, idle_timeout=0.1, allow_private_hosts=True
        )
    assert list(tmp_path.iterdir()) == []


def test_extensionless_offer_uses_expected_suffix_and_metadata(tmp_path):
    payload = epub_bytes("Real Title", "Real Author")
    port, thread = serve_once(payload, [])
    offer = DccOffer("raw", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True, expected_suffix=".epub")
    thread.join(2.0)
    assert path.suffix == ".epub"
    assert read_metadata(path) == ("Real Author", "Real Title")


def test_unsupported_offer_suffix_uses_expected_suffix_for_temp(tmp_path):
    payload = epub_bytes("Real Title", "Real Author")
    port, thread = serve_once(payload, [])
    offer = DccOffer("raw.zip", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True, expected_suffix=".epub")
    thread.join(2.0)
    assert path.suffix == ".epub"
    assert read_metadata(path) == ("Real Author", "Real Title")


def test_download_offer_limits_temp_filename_bytes(tmp_path):
    payload = b"data"
    port, thread = serve_once(payload, [])
    offer = DccOffer("é" * 200 + ".epub", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True)
    thread.join(2.0)
    assert len(path.name.encode("utf-8")) <= 255
    assert path.suffix == ".epub" and path.read_bytes() == payload


def test_parse_dcc_send_invalid_host_and_empty_filename():
    assert parse_dcc_send("DCC SEND 10.0.0.2 5000 12") is None
    assert parse_dcc_send("DCC SEND Book.epub 999.0.0.1 5000 12") is None


def test_download_offer_unsupported_suffix_without_expected_falls_back(tmp_path):
    payload = b"data"
    port, thread = serve_once(payload, [])
    offer = DccOffer("raw.zip", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0, allow_private_hosts=True)
    thread.join(2.0)
    assert path.read_bytes() == payload and path.suffix == ".zip"


def test_download_offer_rejects_multicast_and_reserved_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr("bookarr.xdcc.socket.create_connection", lambda *a, **k: pytest.fail("must not connect"))
    for host in ("224.0.0.1", "239.255.255.250", "192.88.99.1"):
        with pytest.raises(XdccError, match="non-global"):
            download_offer(DccOffer("Book.epub", host, 5000, 1), tmp_path, idle_timeout=0.1)
