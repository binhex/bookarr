"""IRC connection management, join retries and event routing for Bookarr."""

from __future__ import annotations

import queue
import socket
import threading
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Protocol

from irc.client import SimpleIRCClient
from loguru import logger

from bookarr.events import ChannelKick, IrcMessage

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from irc.client import Event

    from bookarr.config import IrcConfig, RetryConfig
    from bookarr.events import IrcEvent


class IrcError(RuntimeError):
    """Raised when an IRC connection or operation fails."""


@dataclass(frozen=True)
class JoinDecision:
    """Whether to retry a failed join and the delay before doing so."""

    rejoin: bool
    delay_seconds: float


@dataclass
class JoinRetryPolicy:
    """Track per-channel join failures and compute exponential backoff."""

    join_retries: int
    backoff_seconds: float
    _failures: dict[tuple[str, str], int] = field(default_factory=dict, init=False, repr=False)

    def record_failure(self, network: str, channel: str) -> JoinDecision:
        """Record a join failure and return the retry decision for it."""
        key = (network, channel.casefold())
        count = self._failures.get(key, 0) + 1
        self._failures[key] = count
        if count <= self.join_retries:
            return JoinDecision(True, float(self.backoff_seconds) * 2 ** (count - 1))
        return JoinDecision(False, 0.0)


class ClientHandle(Protocol):
    """Transport operations for one IRC network connection."""

    def connect(self, host: str, port: int, nick: str, realname: str) -> None:
        """Open a connection to host:port using nick and realname."""
        ...

    def set_handlers(
        self,
        on_message: Callable[[str, str, str], None],
        on_kick: Callable[[str], None],
    ) -> None:
        """Register callbacks for incoming messages and kicks or bans."""
        ...

    def set_disconnect_handler(self, on_disconnect: Callable[[], None]) -> None:
        """Register a callback invoked when the connection drops."""
        ...

    def join(self, channel: str) -> None:
        """Join a channel."""
        ...

    def privmsg(self, target: str, text: str) -> None:
        """Send text to target with PRIVMSG."""
        ...

    def close(self) -> None:
        """Close the connection."""
        ...


class IrcGateway(Protocol):
    """IRC operations consumed by search and download flows."""

    def connect_all(self) -> None:
        """Connect every configured network and join its channels."""
        ...

    def available_channels(self) -> list[tuple[str, str]]:
        """Return currently usable (network, channel) pairs."""
        ...

    def connected_networks(self) -> set[str]:
        """Return networks whose connection is currently established."""
        ...

    def send_message(self, network: str, target: str, text: str) -> None:
        """Send an IRC message on network."""
        ...

    def get_event(self, timeout: float | None = None) -> IrcEvent | None:
        """Return the next event, or None when timeout expires."""
        ...

    def close(self) -> None:
        """Close all network connections."""
        ...


def _schedule_timer(delay: float, callback: Callable[[], None]) -> None:
    """Run callback after delay on a daemon timer thread."""
    timer = threading.Timer(delay, callback)
    timer.daemon = True
    timer.start()


_CONNECT_TIMEOUT = 30.0


def _connect_factory(server_address: tuple[str, int]) -> socket.socket:
    sock = socket.create_connection(server_address, timeout=_CONNECT_TIMEOUT)
    sock.settimeout(None)
    return sock


class _BookarrIrcClient(SimpleIRCClient):
    """SimpleIRCClient that forwards IRC events to a Bookarr handle."""

    def __init__(self, handle: _JaracoClientHandle) -> None:
        super().__init__()
        self._handle = handle

    def on_privmsg(self, connection: object, event: Event) -> None:
        """Route private and channel messages to the handle."""
        self._handle._dispatch_message(event)

    # irc dispatches channel PRIVMSG as pubmsg, NOTICE as pubnotice/privnotice and CTCP as ctcp.
    on_pubmsg = on_privmsg
    on_pubnotice = on_privmsg
    on_privnotice = on_privmsg

    def on_ctcp(self, connection: object, event: Event) -> None:
        """Route DCC CTCP requests to the handle as message text."""
        self._handle._dispatch_ctcp(event)

    def on_kick(self, connection: object, event: Event) -> None:
        """Route kick events for this client to the handle."""
        self._handle._dispatch_kick_event(event)

    def on_disconnect(self, connection: object, event: Event) -> None:
        """Route connection loss to the handle."""
        self._handle._dispatch_disconnect()


class _JaracoClientHandle:
    """ClientHandle backed by jaraco-irc's SimpleIRCClient."""

    def __init__(self, network: str) -> None:
        self._network = network
        self._on_message: Callable[[str, str, str], None] | None = None
        self._on_kick: Callable[[str], None] | None = None
        self._on_disconnect: Callable[[], None] | None = None
        self._stop_event = threading.Event()
        self._registered = threading.Event()
        self._registration_failed = False
        self._thread: threading.Thread | None = None
        self.client = _BookarrIrcClient(self)
        connection = self.client.connection
        connection.buffer_class = type("BookarrDecodingLineBuffer", (connection.buffer_class,), {"errors": "replace"})
        for event_name in (
            "nosuchchannel",
            "channelisfull",
            "inviteonlychan",
            "bannedfromchan",
            "badchannelkey",
        ):
            self.client.reactor.add_global_handler(event_name, self._on_join_failure)
        for event_name in ("nicknameinuse", "erroneusnickname", "nickcollision"):
            self.client.reactor.add_global_handler(event_name, self._on_registration_error)
        self.client.reactor.add_global_handler("welcome", self._on_welcome)

    def connect(self, host: str, port: int, nick: str, realname: str) -> None:
        """Connect to host:port and run the reactor once-loop in a daemon thread."""
        self._registered.clear()
        self._registration_failed = False
        try:
            self.client.connect(
                host,
                port,
                nick,
                username=nick,
                ircname=realname,
                connect_factory=_connect_factory,
            )
        except Exception as exc:
            raise IrcError(f"{self._network}: failed to connect to {host}:{port}: {exc}") from exc
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_reactor, daemon=True)
        self._thread.start()

    def _run_reactor(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    self.client.reactor.process_once(timeout=0.1)
                except Exception as exc:
                    logger.warning("{}: IRC reactor stopped: {}", self._network, exc)
                    break
        finally:
            if not self._stop_event.is_set():
                self._dispatch_disconnect()

    def set_handlers(
        self,
        on_message: Callable[[str, str, str], None],
        on_kick: Callable[[str], None],
    ) -> None:
        """Store callbacks invoked for incoming messages and kicks or bans."""
        self._on_message = on_message
        self._on_kick = on_kick

    def set_disconnect_handler(self, on_disconnect: Callable[[], None]) -> None:
        """Store a callback invoked when the connection drops."""
        self._on_disconnect = on_disconnect

    def _on_welcome(self, connection: object, event: Event) -> None:
        self._registered.set()

    def wait_registered(self, timeout: float = 30.0) -> bool:
        """Wait for the server welcome event; return False on timeout or registration failure."""
        registered = self._registered.wait(timeout)
        return registered and not self._registration_failed

    def _dispatch_disconnect(self) -> None:
        if not self._registered.is_set():
            self._registration_failed = True
            self._registered.set()
        if self._on_disconnect is not None:
            self._on_disconnect()

    def join(self, channel: str) -> None:
        """Join channel through the underlying connection."""
        self.client.connection.join(channel)

    def privmsg(self, target: str, text: str) -> None:
        """Send a PRIVMSG through the underlying connection."""
        self.client.connection.privmsg(target, text)

    def close(self) -> None:
        """Stop the reactor loop and close the underlying connection."""
        self._stop_event.set()
        connection = getattr(self.client, "connection", None)
        close = getattr(connection, "close", None)
        if callable(close):
            close()
        else:
            disconnect = getattr(connection, "disconnect", None)
            if callable(disconnect):
                disconnect()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)

    def _dispatch_message(self, event: Event) -> None:
        if self._on_message is not None and event.arguments:
            self._on_message(event.source.nick, event.target, event.arguments[0])

    def _dispatch_ctcp(self, event: Event) -> None:
        if self._on_message is not None and event.arguments and str(event.arguments[0]).upper() == "DCC":
            text = " ".join(str(part) for part in event.arguments)
            self._on_message(event.source.nick, event.target, text)

    def _dispatch_kick(self, channel: str | None) -> None:
        if self._on_kick is not None and channel:
            self._on_kick(channel)

    def _dispatch_kick_event(self, event: Event) -> None:
        if not event.arguments:
            return
        try:
            own_nick = self.client.connection.get_nickname()
        except (AttributeError, TypeError):
            return
        if not own_nick or str(event.arguments[0]).casefold() != str(own_nick).casefold():
            return
        self._dispatch_kick(event.target)

    def _on_join_failure(self, connection: object, event: Event) -> None:
        channel = event.arguments[0] if event.arguments else event.target
        self._dispatch_kick(channel)

    def _on_registration_error(self, connection: object, event: Event) -> None:
        logger.warning("{}: IRC registration failed ({})", self._network, getattr(event, "type", "unknown"))
        self._dispatch_disconnect()


class IrcConnectionManager:
    """Manage IRC network connections, channel joins and rejoin timers."""

    def __init__(
        self,
        irc: IrcConfig,
        retry: RetryConfig,
        *,
        handles: Mapping[str, ClientHandle] | None = None,
        timer_factory: Callable[[float, Callable[[], None]], None] | None = None,
    ) -> None:
        self._irc = irc
        self._handles: dict[str, ClientHandle] = (
            dict(handles) if handles is not None else {name: _JaracoClientHandle(name) for name in irc.networks}
        )
        self._queue: queue.Queue[IrcEvent] = queue.Queue()
        self._policy = JoinRetryPolicy(retry.join_retries, retry.join_backoff_seconds)
        self._timer_factory: Callable[[float, Callable[[], None]], None] = timer_factory or _schedule_timer
        self._connected: set[str] = set()
        self._abandoned: set[tuple[str, str]] = set()
        self._pending_rejoin: set[tuple[str, str]] = set()
        self._rejoin_tokens: dict[tuple[str, str], int] = {}
        self._closed = False
        self._lock = threading.RLock()

    def connect_all(self) -> None:
        """Connect every network that has configured channels and join its channels."""
        for name, network in self._irc.networks.items():
            if not any(channel.network == name for channel in self._irc.channels):
                continue
            handle = self._handles.get(name)
            if handle is None:
                logger.warning("IRC network {} unavailable: no client handle", name)
                continue
            handle.set_handlers(partial(self.handle_privmsg, name), partial(self.handle_kick, name))
            handle.set_disconnect_handler(partial(self._handle_disconnect, name))
            with self._lock:
                self._connected.add(name)
            try:
                handle.connect(network.host, network.port, self._irc.nick, self._irc.realname)
            except Exception as exc:
                with self._lock:
                    self._connected.discard(name)
                logger.warning("IRC network {} unavailable: {}", name, exc)
                continue
            wait_registered = getattr(handle, "wait_registered", None)
            if callable(wait_registered) and not wait_registered():
                with self._lock:
                    self._connected.discard(name)
                logger.warning("IRC network {} registration failed or timed out", name)
                handle.close()
                self._handles.pop(name, None)
                continue
            with self._lock:
                still_connected = name in self._connected
            if not still_connected:
                handle.close()
                self._handles.pop(name, None)
                continue
            for channel in self._irc.channels:
                if channel.network == name:
                    try:
                        handle.join(channel.name)
                    except Exception as exc:
                        logger.warning("IRC join {} on {} failed: {}", channel.name, name, exc)
                        self.handle_kick(name, channel.name)

    def available_channels(self) -> list[tuple[str, str]]:
        """Return configured channels on connected networks that are usable right now."""
        with self._lock:
            return [
                (channel.network, channel.name)
                for channel in self._irc.channels
                if channel.network in self._connected
                and (channel.network, channel.name.casefold()) not in self._abandoned
                and (channel.network, channel.name.casefold()) not in self._pending_rejoin
            ]

    def connected_networks(self) -> set[str]:
        """Return networks whose connection is established."""
        with self._lock:
            return set(self._connected)

    def _handle_disconnect(self, network: str) -> None:
        with self._lock:
            if self._closed or network not in self._connected:
                return
            self._connected.discard(network)
        logger.warning("IRC network {} disconnected", network)

    def send_message(self, network: str, target: str, text: str) -> None:
        """Send text to target on a connected network or raise IrcError."""
        handle = self._handles.get(network)
        with self._lock:
            connected = network in self._connected
        if handle is None or not connected:
            raise IrcError(f"IRC network {network!r} is not available")
        if not target or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in target):
            raise IrcError(f"invalid IRC target {target!r}")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise IrcError("IRC message must not contain control characters")
        try:
            handle.privmsg(target, text)
        except ValueError as exc:
            raise IrcError(f"invalid IRC message on {network}: {exc}") from exc
        except Exception as exc:
            self._handle_disconnect(network)
            raise IrcError(f"IRC send on {network} failed: {exc}") from exc
        with self._lock:
            still_connected = network in self._connected
        if not still_connected:
            raise IrcError(f"IRC network {network!r} disconnected while sending")

    def get_event(self, timeout: float | None = None) -> IrcEvent | None:
        """Return the next queued IRC event, or None when timeout expires."""
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def handle_privmsg(self, network: str, sender: str, target: str, text: str) -> None:
        """Queue an incoming IRC message event."""
        if not self._closed:
            self._queue.put(IrcMessage(network, sender, target, text))

    def handle_kick(self, network: str, channel: str) -> None:
        """Record a kick, ban or join failure and schedule a rejoin when retries remain."""
        key = (network, channel.casefold())
        token = 0
        with self._lock:
            if self._closed:
                return
            self._queue.put(ChannelKick(network, channel))
            decision = self._policy.record_failure(network, channel)
            if not decision.rejoin:
                self._pending_rejoin.discard(key)
                self._abandoned.add(key)
                self._rejoin_tokens.pop(key, None)
                abandoned = True
            else:
                self._pending_rejoin.add(key)
                token = self._rejoin_tokens.get(key, 0) + 1
                self._rejoin_tokens[key] = token
                abandoned = False
        if abandoned:
            logger.warning("IRC channel {} on {} abandoned after join retries", channel, network)
            return
        if self._handles.get(network) is not None:
            self._timer_factory(decision.delay_seconds, lambda: self._rejoin(network, channel, token))

    def _rejoin(self, network: str, channel: str, token: int) -> None:
        key = (network, channel.casefold())
        with self._lock:
            if (
                self._closed
                or key in self._abandoned
                or key not in self._pending_rejoin
                or network not in self._connected
                or self._rejoin_tokens.get(key) != token
            ):
                return
            handle = self._handles.get(network)
        if handle is None:
            return
        try:
            handle.join(channel)
        except Exception as exc:
            logger.warning("IRC rejoin {} on {} failed: {}", channel, network, exc)
            self.handle_kick(network, channel)
            return
        with self._lock:
            if self._rejoin_tokens.get(key) == token:
                self._pending_rejoin.discard(key)

    def is_available(self, network: str, channel: str) -> bool:
        """Return True when connected and the channel is not abandoned or awaiting rejoin."""
        key = (network, channel.casefold())
        with self._lock:
            return network in self._connected and key not in self._abandoned and key not in self._pending_rejoin

    def close(self) -> None:
        """Close every client handle and discard queued events."""
        with self._lock:
            self._closed = True
            handles = list(self._handles.values())
        for handle in handles:
            handle.close()
        with self._lock:
            self._connected.clear()
            self._abandoned.clear()
            self._pending_rejoin.clear()
            self._rejoin_tokens.clear()
            self._queue = queue.Queue()
