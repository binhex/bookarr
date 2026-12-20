"""Unit tests for IRC events, join retries and connection management."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from bookarr.config import ChannelConfig, IrcConfig, NetworkConfig, RetryConfig
from bookarr.events import ChannelKick, IrcMessage
from bookarr.irc_client import (
    IrcConnectionManager,
    IrcError,
    JoinDecision,
    JoinRetryPolicy,
    _JaracoClientHandle,
)

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.unit


class FakeHandle:
    def __init__(self):
        self.connected: tuple[str, int, str, str] | None = None
        self.joined: list[str] = []
        self.sent: list[tuple[str, str]] = []
        self.closed = False
        self.on_message: Callable[[str, str, str], None] | None = None
        self.on_kick: Callable[[str], None] | None = None
        self.on_disconnect: Callable[[], None] | None = None

    def connect(self, host, port, nick, realname):
        self.connected = (host, port, nick, realname)

    def set_handlers(self, on_message, on_kick):
        self.on_message, self.on_kick = on_message, on_kick

    def join(self, channel):
        self.joined.append(channel)

    def privmsg(self, target, text):
        self.sent.append((target, text))

    def set_disconnect_handler(self, on_disconnect):
        self.on_disconnect = on_disconnect

    def close(self):
        self.closed = True


class FailingHandle(FakeHandle):
    def connect(self, host, port, nick, realname):
        raise IrcError("connect failed")


def make_irc():
    return IrcConfig(
        nick="bookarr",
        realname="Bookarr",
        networks={
            "undernet": NetworkConfig("irc.undernet.org", 6667),
            "other": NetworkConfig("irc.other.net", 6667),
        },
        channels=(ChannelConfig("#Bookz", "undernet"), ChannelConfig("#ebooks", "other")),
    )


def test_join_retry_policy_delays_and_abandon():
    policy = JoinRetryPolicy(3, 30.0)
    assert policy.record_failure("n", "#c") == JoinDecision(True, 30.0)
    assert policy.record_failure("n", "#c") == JoinDecision(True, 60.0)
    assert policy.record_failure("n", "#c") == JoinDecision(True, 120.0)
    assert policy.record_failure("n", "#c") == JoinDecision(False, 0.0)
    assert JoinRetryPolicy(0, 30.0).record_failure("n", "#c") == JoinDecision(False, 0.0)


def test_manager_connects_joins_sends_and_routes_events():
    handle = FakeHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda delay, fn: timers.append((delay, fn)),
    )
    mgr.connect_all()
    assert handle.connected == ("irc.undernet.org", 6667, "bookarr", "Bookarr")
    assert handle.joined == ["#Bookz"]
    assert mgr.available_channels() == [("undernet", "#Bookz"), ("other", "#ebooks")]
    mgr.send_message("undernet", "#Bookz", "hello")
    assert handle.sent == [("#Bookz", "hello")]
    with pytest.raises(IrcError):
        mgr.send_message("missing", "#x", "hi")
    assert handle.on_message is not None
    handle.on_message("bot", "#Bookz", "result text")
    assert mgr.get_event(timeout=0.01) == IrcMessage("undernet", "bot", "#Bookz", "result text")
    assert mgr.get_event(timeout=0.01) is None
    mgr.handle_kick("undernet", "#Bookz")
    assert timers and timers[0][0] == 30.0
    assert not mgr.is_available("undernet", "#Bookz")
    timers[0][1]()
    assert handle.joined == ["#Bookz", "#Bookz"]
    assert mgr.is_available("undernet", "#Bookz")
    mgr.close()
    assert handle.closed


def test_manager_abandons_after_retries_and_skips_failed_network():
    handles = {"undernet": FakeHandle(), "other": FailingHandle()}
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=1, join_backoff_seconds=30),
        handles=handles,
        timer_factory=lambda d, f: timers.append((d, f)),
    )
    mgr.connect_all()
    assert mgr.available_channels() == [("undernet", "#Bookz")]
    mgr.handle_kick("undernet", "#Bookz")
    assert len(timers) == 1
    timers[0][1]()
    mgr.handle_kick("undernet", "#Bookz")
    assert not mgr.is_available("undernet", "#Bookz")
    assert mgr.available_channels() == []
    assert ChannelKick("undernet", "#Bookz").channel == "#Bookz"


def test_manager_skips_networks_without_handle_and_real_timer_rejoins():
    only_one = {"undernet": FakeHandle()}
    mgr = IrcConnectionManager(make_irc(), RetryConfig(), handles=only_one)
    mgr.connect_all()
    assert mgr.available_channels() == [("undernet", "#Bookz")]
    mgr.close()

    handle = FakeHandle()
    irc = IrcConfig(
        nick="bookarr",
        realname="Bookarr",
        networks={"undernet": NetworkConfig("irc.undernet.org", 6667)},
        channels=(ChannelConfig("#Bookz", "undernet"),),
    )
    timed = IrcConnectionManager(
        irc,
        RetryConfig(join_retries=2, join_backoff_seconds=0.01),
        handles={"undernet": handle},
    )
    timed.connect_all()
    timed.handle_kick("undernet", "#Bookz")
    deadline = time.monotonic() + 1.0
    while len(handle.joined) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert handle.joined == ["#Bookz", "#Bookz"]
    timed.close()


class FakeConnection:
    def __init__(self):
        self.joined = []
        self.sent = []
        self.disconnected = False

    def join(self, channel):
        self.joined.append(channel)

    def privmsg(self, target, text):
        self.sent.append((target, text))

    def disconnect(self):
        self.disconnected = True

    def close(self):
        self.disconnected = True


def test_jaraco_handle_routes_events_and_bans():
    handle = _JaracoClientHandle("undernet")
    handle.client.connection.real_nickname = "bookarr"
    messages = []
    kicks: list[str] = []
    handle.set_handlers(lambda sender, target, text: messages.append((sender, target, text)), kicks.append)

    privmsg = SimpleNamespace(source=SimpleNamespace(nick="bot"), target="bookarr", arguments=["hello"])
    handle.client.on_privmsg(None, privmsg)
    pubmsg = SimpleNamespace(source=SimpleNamespace(nick="bot"), target="#Bookz", arguments=["result"])
    handle.client.on_pubmsg(None, pubmsg)
    ctcp = SimpleNamespace(
        source=SimpleNamespace(nick="bot"),
        target="bookarr",
        arguments=["DCC", "SEND raw.epub 127.0.0.1 5000 4"],
    )
    handle.client.on_ctcp(None, ctcp)
    handle.client.on_kick(None, SimpleNamespace(target="#Bookz", arguments=["bookarr", "kicked"]))
    ban = SimpleNamespace(target="bookarr", arguments=["#Bookz", "banned"])
    for entry in handle.client.reactor.handlers["bannedfromchan"]:
        entry.callback(None, ban)

    assert messages == [
        ("bot", "bookarr", "hello"),
        ("bot", "#Bookz", "result"),
        ("bot", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"),
    ]
    assert kicks == ["#Bookz", "#Bookz"]


def test_jaraco_handle_delegates_to_client_and_wraps_connect_errors(monkeypatch):
    handle = _JaracoClientHandle("undernet")
    connection = FakeConnection()
    handle.client.connection = connection
    handle.join("#Bookz")
    handle.privmsg("bot", "xdcc send #1")
    handle.close()
    assert connection.joined == ["#Bookz"]
    assert connection.sent == [("bot", "xdcc send #1")]
    assert connection.disconnected

    calls = []
    started = threading.Event()

    def fake_connect(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(handle.client, "connect", fake_connect)
    monkeypatch.setattr(handle.client.reactor, "process_once", lambda timeout=0: started.set())
    handle.connect("irc.undernet.org", 6667, "bookarr", "Bookarr")
    assert started.wait(timeout=1.0)
    assert calls == [
        (
            ("irc.undernet.org", 6667, "bookarr"),
            {
                "username": "bookarr",
                "ircname": "Bookarr",
                "connect_factory": calls[0][1]["connect_factory"],
            },
        )
    ]
    assert callable(calls[0][1]["connect_factory"])
    handle.close()

    def fail_connect(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(handle.client, "connect", fail_connect)
    with pytest.raises(IrcError):
        handle.connect("irc.undernet.org", 6667, "bookarr", "Bookarr")


def test_kick_only_self_and_join_failure_handlers():
    handle = _JaracoClientHandle("undernet")
    handle.client.connection.real_nickname = "bookarr"
    kicks: list[str] = []
    handle.set_handlers(lambda sender, target, text: None, kicks.append)
    handle.client.on_kick(None, SimpleNamespace(target="#Bookz", arguments=["other", "reason"]))
    handle.client.on_kick(None, SimpleNamespace(target="#Bookz", arguments=["Bookarr", "reason"]))
    assert kicks == ["#Bookz"]
    for event_name in ("nosuchchannel", "channelisfull", "inviteonlychan", "bannedfromchan", "badchannelkey"):
        handlers = handle.client.reactor.handlers.get(event_name)
        assert handlers, event_name
        for entry in handlers:
            entry.callback(None, SimpleNamespace(target="bookarr", arguments=["#failure", "reason"]))
    assert kicks.count("#failure") == 5


def test_rejoin_timer_ignored_after_manager_close():
    handle = FakeHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: timers.append((d, f)),
    )
    mgr.connect_all()
    mgr.handle_kick("undernet", "#Bookz")
    mgr.close()
    timers[0][1]()
    assert handle.joined == ["#Bookz"]


class _CloseableConnection:
    def __init__(self):
        self.closed = False

    def disconnect(self):
        self.closed = True

    def close(self):
        self.closed = True


def test_reactor_thread_stops_on_close(monkeypatch):
    handle = _JaracoClientHandle("undernet")
    handle.client.connection = _CloseableConnection()
    calls: list[float] = []

    def process_once(timeout=0):
        calls.append(timeout)
        time.sleep(0.005)

    monkeypatch.setattr(handle.client, "connect", lambda *a, **k: None)
    monkeypatch.setattr(handle.client.reactor, "process_once", process_once)
    handle.connect("irc.undernet.org", 6667, "bookarr", "Bookarr")
    deadline = time.monotonic() + 1.0
    while not calls and time.monotonic() < deadline:
        time.sleep(0.005)
    assert calls
    handle.close()
    time.sleep(0.05)
    count = len(calls)
    time.sleep(0.05)
    assert len(calls) == count


def test_manager_marks_network_disconnected_on_callback():
    handle = FakeHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    assert mgr.connected_networks() == {"undernet", "other"}
    assert handle.on_disconnect is not None
    handle.on_disconnect()
    assert "undernet" not in mgr.connected_networks()
    assert ("undernet", "#Bookz") not in mgr.available_channels()
    mgr.close()


def test_manager_counts_join_failure_during_connect():
    class JoinFailingHandle(FakeHandle):
        def join(self, channel):
            raise IrcError("join failed")

    handle = JoinFailingHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=0),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    assert ("undernet", "#Bookz") not in mgr.available_channels()
    assert not mgr.is_available("undernet", "#Bookz")
    mgr.close()


def test_concurrent_handle_kick_schedules_bounded_rejoins():
    handle = FakeHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=3, join_backoff_seconds=1),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: timers.append(f),
    )
    mgr.connect_all()
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        for _ in range(20):
            mgr.handle_kick("undernet", "#Bookz")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(timers) == 3
    assert not mgr.is_available("undernet", "#Bookz")
    mgr.close()


def test_handle_case_insensitive_kick_abandons_configured_channel():
    handle = FakeHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=0),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: timers.append(f),
    )
    mgr.connect_all()
    mgr.handle_kick("undernet", "#BOOKZ")
    assert not mgr.is_available("undernet", "#Bookz")
    mgr.close()


def test_send_value_error_does_not_disconnect_network():
    class ValueErrorHandle(FakeHandle):
        def privmsg(self, target, text):
            raise ValueError("bad message")

    handle = ValueErrorHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    with pytest.raises(IrcError):
        mgr.send_message("undernet", "#Bookz", "bad")
    assert "undernet" in mgr.connected_networks()
    mgr.close()


def test_pending_rejoin_timer_skipped_after_abandon():
    handle = FakeHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=1, join_backoff_seconds=1),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: timers.append(f),
    )
    mgr.connect_all()
    mgr.handle_kick("undernet", "#Bookz")
    mgr.handle_kick("undernet", "#Bookz")
    assert not mgr.is_available("undernet", "#Bookz")
    for callback in timers:
        callback()
    assert handle.joined == ["#Bookz"]
    mgr.close()


def test_registration_error_handlers_mark_handle_disconnected():
    handle = _JaracoClientHandle("undernet")
    disconnected: list[bool] = []
    handle.set_disconnect_handler(lambda: disconnected.append(True))
    for event_name in ("nicknameinuse", "erroneusnickname", "nickcollision"):
        assert handle.client.reactor.handlers.get(event_name), event_name
    for entry in handle.client.reactor.handlers["nicknameinuse"]:
        entry.callback(None, SimpleNamespace())
    assert disconnected


def test_client_on_disconnect_invokes_disconnect_callback():
    handle = _JaracoClientHandle("undernet")
    disconnected: list[bool] = []
    handle.set_disconnect_handler(lambda: disconnected.append(True))
    handle.client.on_disconnect(None, SimpleNamespace())
    assert disconnected


def test_send_oserror_marks_network_disconnected():
    class OsErrorHandle(FakeHandle):
        def privmsg(self, target, text):
            raise OSError("connection lost")

    handle = OsErrorHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    with pytest.raises(IrcError):
        mgr.send_message("undernet", "#Bookz", "hello")
    assert "undernet" not in mgr.connected_networks()
    assert ("undernet", "#Bookz") not in mgr.available_channels()
    mgr.close()


def test_disconnect_during_connect_leaves_network_unavailable():
    class DisconnectOnConnectHandle(FakeHandle):
        def connect(self, host, port, nick, realname):
            super().connect(host, port, nick, realname)
            assert self.on_disconnect is not None
            self.on_disconnect()

    handle = DisconnectOnConnectHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    assert "undernet" not in mgr.connected_networks()
    assert ("undernet", "#Bookz") not in mgr.available_channels()
    assert handle.closed
    mgr.close()


def test_rejoin_join_failure_counts_retry():
    class JoinFailHandle(FakeHandle):
        def join(self, channel):
            if self.joined:
                raise IrcError("join failed")
            super().join(channel)

    handle = JoinFailHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=1, join_backoff_seconds=1),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: timers.append((d, f)),
    )
    mgr.connect_all()
    mgr.handle_kick("undernet", "#Bookz")
    assert timers
    timers[0][1]()
    assert not mgr.is_available("undernet", "#Bookz")
    mgr.close()


def test_send_detects_silent_disconnect_without_exception():
    class SilentDisconnectHandle(FakeHandle):
        def privmsg(self, target, text):
            assert self.on_disconnect is not None
            self.on_disconnect()

    handle = SilentDisconnectHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    with pytest.raises(IrcError):
        mgr.send_message("undernet", "#Bookz", "hello")
    assert "undernet" not in mgr.connected_networks()
    mgr.close()


def test_channel_pending_rejoin_is_unavailable_until_rejoined():
    handle = FakeHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=3),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: timers.append(f),
    )
    mgr.connect_all()
    mgr.handle_kick("undernet", "#Bookz")
    assert not mgr.is_available("undernet", "#Bookz")
    assert ("undernet", "#Bookz") not in mgr.available_channels()
    timers[0]()
    assert mgr.is_available("undernet", "#Bookz")
    assert ("undernet", "#Bookz") in mgr.available_channels()
    mgr.close()


def test_handle_buffer_replaces_invalid_utf8():
    handle = _JaracoClientHandle("undernet")
    buffer_cls = handle.client.connection.buffer_class
    assert buffer_cls.errors == "replace"
    buffer = buffer_cls()
    buffer.feed(b"Ol\xe9\n")
    assert list(buffer.lines()) == ["Ol\ufffd"]


def test_handle_waits_for_welcome_registration():
    handle = _JaracoClientHandle("undernet")
    handlers = handle.client.reactor.handlers.get("welcome")
    assert handlers
    assert not handle.wait_registered(0.01)
    for entry in handlers:
        entry.callback(None, SimpleNamespace())
    assert handle.wait_registered(0.01)


def test_manager_waits_for_registration_before_join():
    events: list[str] = []

    class OrderingHandle(FakeHandle):
        def connect(self, host, port, nick, realname):
            events.append("connect")
            super().connect(host, port, nick, realname)

        def wait_registered(self, timeout=30.0):
            events.append("wait")
            return True

        def join(self, channel):
            events.append("join")
            super().join(channel)

    handle = OrderingHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    assert events[:3] == ["connect", "wait", "join"]
    mgr.close()


def test_manager_skips_join_when_registration_not_confirmed():
    class UnregisteredHandle(FakeHandle):
        def wait_registered(self, timeout=30.0):
            return False

    handle = UnregisteredHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    assert handle.joined == []
    assert "undernet" not in mgr.connected_networks()
    assert handle.closed
    mgr.close()


def test_connect_uses_bounded_socket_timeout(monkeypatch):
    handle = _JaracoClientHandle("undernet")
    captured = {}

    def fake_connect(*args, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(handle.client, "connect", fake_connect)
    monkeypatch.setattr(handle.client.reactor, "process_once", lambda timeout=0: None)
    made = {}

    class FakeSocket:
        def settimeout(self, timeout):
            made["reset_timeout"] = timeout

    def fake_create_connection(address, timeout):
        made["address"] = address
        made["timeout"] = timeout
        return FakeSocket()

    monkeypatch.setattr("bookarr.irc_client.socket.create_connection", fake_create_connection)
    handle.connect("irc.example.org", 6667, "bookarr", "Bookarr")
    factory = captured["connect_factory"]
    factory(("irc.example.org", 6667))
    assert made["address"] == ("irc.example.org", 6667)
    assert 0 < made["timeout"] <= 60
    handle.close()


def test_rejoin_does_not_clear_failure_recorded_during_join(monkeypatch):
    handle = FakeHandle()
    timers = []
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(join_retries=3, join_backoff_seconds=1),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: timers.append(f),
    )
    mgr.connect_all()
    original_join = handle.join
    join_count = {"n": 0}

    def join_with_kick(channel):
        join_count["n"] += 1
        original_join(channel)
        if join_count["n"] == 1:
            mgr.handle_kick("undernet", "#Bookz")

    monkeypatch.setattr(handle, "join", join_with_kick)
    mgr.handle_kick("undernet", "#Bookz")
    assert timers
    timers[0]()
    joins_after_first = len(handle.joined)
    assert len(timers) >= 2
    timers[-1]()
    assert len(handle.joined) == joins_after_first + 1
    mgr.close()


def test_notice_events_are_routed_to_handlers():
    handle = _JaracoClientHandle("undernet")
    messages = []
    handle.set_handlers(lambda sender, target, text: messages.append((sender, target, text)), lambda c: None)
    event = SimpleNamespace(source=SimpleNamespace(nick="bot"), target="#Bookz", arguments=["hello"])
    handle.client.on_pubnotice(None, event)
    event2 = SimpleNamespace(source=SimpleNamespace(nick="bot"), target="bookarr", arguments=["world"])
    handle.client.on_privnotice(None, event2)
    assert messages == [("bot", "#Bookz", "hello"), ("bot", "bookarr", "world")]


def test_send_message_rejects_invalid_target_and_control_text():
    handle = FakeHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    with pytest.raises(IrcError):
        mgr.send_message("undernet", "bad target", "hello")
    with pytest.raises(IrcError):
        mgr.send_message("undernet", "#Bookz", "bad\rtext")
    assert "undernet" in mgr.connected_networks()
    assert handle.sent == []
    mgr.close()


def test_manager_kick_queues_channel_kick_event():
    handle = FakeHandle()
    mgr = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": FakeHandle()},
        timer_factory=lambda d, f: None,
    )
    mgr.connect_all()
    mgr.handle_kick("undernet", "#Bookz")
    assert mgr.get_event(timeout=0.01) == ChannelKick("undernet", "#Bookz")
    mgr.close()


def test_source_less_notice_and_ctcp_events_are_ignored():
    handle = _JaracoClientHandle("undernet")
    messages = []
    handle.set_handlers(lambda sender, target, text: messages.append((sender, target, text)), lambda c: None)
    handle.client.on_privnotice(
        None, SimpleNamespace(source=None, target="AUTH", arguments=["*** Looking up your hostname..."])
    )
    handle.client.on_pubnotice(None, SimpleNamespace(source=SimpleNamespace(), target="#Bookz", arguments=["no nick"]))
    handle.client.on_privmsg(None, SimpleNamespace(source=None, target="bookarr", arguments=["hello"]))
    handle.client.on_ctcp(
        None,
        SimpleNamespace(
            source=None,
            target="bookarr",
            arguments=["DCC", "SEND raw.epub 127.0.0.1 5000 4"],
        ),
    )
    assert messages == []


def test_source_less_notice_does_not_stop_reactor(monkeypatch):
    handle = _JaracoClientHandle("undernet")
    processed = []
    disconnected = []
    handle.set_disconnect_handler(lambda: disconnected.append(True))

    def process_once(timeout=0):
        processed.append(timeout)
        handle.client.on_privnotice(
            None, SimpleNamespace(source=None, target="AUTH", arguments=["*** Looking up your hostname..."])
        )
        handle._stop_event.set()

    monkeypatch.setattr(handle.client, "connect", lambda *args, **kwargs: None)
    monkeypatch.setattr(handle.client.reactor, "process_once", process_once)
    handle.connect("irc.undernet.org", 6667, "bookarr", "Bookarr")
    assert handle._thread is not None
    handle._thread.join(timeout=1.0)
    assert processed
    assert disconnected == []
    handle.close()


def test_registration_rejection_logs_network_nick_and_reason_without_retry(monkeypatch):
    handle = _JaracoClientHandle("undernet")
    connect_calls = []
    monkeypatch.setattr(handle.client, "connect", lambda *a, **k: connect_calls.append((a, k)))
    monkeypatch.setattr(handle.client.reactor, "process_once", lambda timeout=0: None)
    disconnected = []
    handle.set_disconnect_handler(lambda: disconnected.append(True))
    logged = []
    handler_id = logger.add(lambda message: logged.append(str(message)), level="WARNING")
    try:
        handle.connect("irc.undernet.org", 6667, "alice", "Bookarr")
        for entry in handle.client.reactor.handlers["nicknameinuse"]:
            entry.callback(None, SimpleNamespace(type="nicknameinuse"))
    finally:
        logger.remove(handler_id)
        handle.close()
    assert disconnected
    assert len(connect_calls) == 1
    assert any("undernet" in message and "alice" in message and "nicknameinuse" in message for message in logged)


def test_manager_registration_rejection_warns_and_continues_other_network():
    class UnregisteredHandle(FakeHandle):
        def wait_registered(self, timeout=30.0):
            return False

    handle = UnregisteredHandle()
    other = FakeHandle()
    manager = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": other},
        timer_factory=lambda delay, callback: None,
    )
    logged = []
    handler_id = logger.add(lambda message: logged.append(str(message)), level="WARNING")
    try:
        manager.connect_all()
    finally:
        logger.remove(handler_id)
    assert handle.joined == [] and handle.closed
    assert other.joined == ["#ebooks"]
    assert manager.connected_networks() == {"other"}
    assert ("other", "#ebooks") in manager.available_channels()
    assert any("undernet" in message and "bookarr" in message for message in logged)
    manager.close()
