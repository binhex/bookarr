"""XDCC pack requests and DCC SEND file transfers for Bookarr."""

from __future__ import annotations

import ipaddress
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from bookarr.normalize import SUPPORTED_EXTENSIONS, sanitize_filename


class XdccError(Exception):
    """Raised when an XDCC pack request or DCC transfer fails."""


class NoDccOfferError(XdccError):
    """Raised when a pack request receives no DCC offer before the deadline."""


@dataclass(frozen=True)
class DccOffer:
    """A parsed DCC SEND offer from a bot."""

    filename: str
    host: str
    port: int
    size: int


def _parse_host(token: str) -> str | None:
    """Return an IPv4 host from a packed integer or address token."""
    try:
        if token.isdigit():
            return socket.inet_ntoa(struct.pack(">I", int(token)))
        socket.inet_aton(token)
    except (OSError, struct.error, ValueError, OverflowError):
        return None
    return token


def _parse_port_size(port_token: str, size_token: str) -> tuple[int, int] | None:
    try:
        port = int(port_token)
        size = int(size_token)
    except ValueError:
        return None
    if not 1 <= port <= 65535 or size <= 0 or size > 0xFFFFFFFF:
        return None
    return port, size


def parse_dcc_send(text: str) -> DccOffer | None:
    """Parse a CTCP DCC SEND line and return an offer, or None when malformed."""
    tokens = text.strip(" \t\r\n\x01").split()
    if len(tokens) < 6 or tokens[0].upper() != "DCC" or tokens[1].upper() != "SEND":
        return None
    filename = " ".join(tokens[2:-3]).strip().strip('"').strip()
    if not filename:
        return None
    ip_token, port_token, size_token = tokens[-3:]
    host = _parse_host(ip_token)
    port_size = _parse_port_size(port_token, size_token)
    if host is None or port_size is None:
        return None
    port, size = port_size
    return DccOffer(filename=filename, host=host, port=port, size=size)


def format_pack_request(pack_number: int) -> str:
    """Return the IRC command text requesting an XDCC pack."""
    return f"xdcc send #{pack_number}"


_DEPRECATED_IPV4 = ipaddress.ip_network("192.88.99.0/24")


def _validate_dcc_host(host: str, allow_private_hosts: bool) -> None:
    if allow_private_hosts:
        return
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise XdccError(f"DCC host {host!r} is not a valid IP address") from exc
    special_global = address.version == 4 and address in _DEPRECATED_IPV4
    if not address.is_global or address.is_multicast or address.is_reserved or special_global:
        raise XdccError(f"refusing non-global DCC host {host!r}; set irc.allow_private_dcc to allow private hosts")


def _supported_suffix(value: str) -> str:
    suffix = value.lower()
    if suffix and not suffix.startswith("."):
        suffix = f".{suffix}"
    return suffix if suffix in SUPPORTED_EXTENSIONS else ""


def _temp_name(filename: str, expected_suffix: str) -> str:
    path = Path(filename)
    raw_suffix = path.suffix.lower()
    raw_supported = _supported_suffix(raw_suffix)
    suffix = raw_supported if raw_supported else _supported_suffix(expected_suffix)
    if not suffix:
        return sanitize_filename(filename, max_bytes=216)
    stem_source = path.stem if raw_suffix else (path.name or filename)
    stem = sanitize_filename(stem_source, max_bytes=216 - len(suffix.encode("utf-8")))
    return stem + suffix


def _check_offer_size(size: int) -> None:
    if size <= 0:
        raise XdccError("DCC offer size must be positive")
    if size > 0xFFFFFFFF:
        raise XdccError(f"DCC offer size {size} exceeds the 4 GiB limit")


def _receive_to_part(
    connection: socket.socket,
    part_path: Path,
    offer: DccOffer,
    *,
    idle_timeout: float | None = None,
    deadline: float | None = None,
) -> int:
    total = 0
    with part_path.open("wb") as handle:
        while True:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise XdccError("DCC transfer timed out")
                if idle_timeout is not None:
                    connection.settimeout(min(idle_timeout, remaining))
            chunk = connection.recv(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > offer.size:
                raise XdccError(f"DCC transfer exceeded offered size {offer.size}")
            handle.write(chunk)
            connection.sendall(struct.pack(">I", total))
            if total == offer.size:
                break
    return total


def download_offer(
    offer: DccOffer,
    destination_dir: Path,
    *,
    idle_timeout: float,
    connect_timeout: float = 30.0,
    allow_private_hosts: bool = False,
    expected_suffix: str = "",
    max_seconds: float | None = None,
) -> Path:
    """Download a DCC offer into destination_dir and return the completed hidden temp path."""
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    _check_offer_size(offer.size)
    _validate_dcc_host(offer.host, allow_private_hosts)
    destination_dir.mkdir(parents=True, exist_ok=True)
    temp_name = _temp_name(offer.filename, expected_suffix)
    part_path = destination_dir / f".{uuid4().hex}-{temp_name}.part"
    final_path = part_path.with_suffix("")
    try:
        timeout = connect_timeout
        if deadline is not None:
            timeout = min(connect_timeout, max(0.001, deadline - time.monotonic()))
        with socket.create_connection((offer.host, offer.port), timeout=timeout) as connection:
            connection.settimeout(idle_timeout)
            total = _receive_to_part(connection, part_path, offer, idle_timeout=idle_timeout, deadline=deadline)
        if total != offer.size:
            raise XdccError(f"DCC transfer size mismatch: expected {offer.size}, got {total}")
        part_path.replace(final_path)
        return final_path
    except OSError as exc:
        raise XdccError(f"DCC transfer failed: {exc}") from exc
    finally:
        part_path.unlink(missing_ok=True)
