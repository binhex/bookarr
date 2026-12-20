"""Search command building, reply parsing and candidate grouping for Bookarr."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from bookarr.config import ConfigError, validate_nick
from bookarr.library import is_owned
from bookarr.normalize import (
    normalize_text,
    split_filename_stem,
    strip_supported_extension,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Literal

    from bookarr.config import ChannelConfig
    from bookarr.events import IrcMessage
    from bookarr.library import OwnedBook

DEFAULT_SEARCH_COMMAND = "@search {query}"

_PACK_MARKER = re.compile(
    r"(?:(?:\bxdcc\s+(?:send\s+)?|\bpack\s+)#?|#)(?P<pack>\d{1,6})\b",
    re.IGNORECASE,
)
_EXTENSION = re.compile(r"\.(?:epub|mobi|azw|azw3|pdf)\b", re.IGNORECASE)
_FILENAME = re.compile(
    r"(?P<filename>.+?\.(?:epub|mobi|azw|azw3|pdf))\b",
    re.IGNORECASE,
)
_LEADING_SEPARATORS = re.compile(r"""^[\s:'"|\-–—]+""")
_SIZE_ANNOTATION = re.compile(r"\d+(?:\.\d+)?\s*(?:b|kb|mb|gb|kib|mib|gib|bytes?)\b", re.IGNORECASE)
_ANNOTATION = re.compile(r"^(?:\(([^()]*)\)|\[([^\[\]]*)\])\s*")


@dataclass(frozen=True)
class Query:
    """A search query for an author or a title."""

    kind: Literal["author", "title"]
    value: str


@dataclass(frozen=True)
class Candidate:
    """A candidate pack parsed from an IRC search reply."""

    network: str
    channel: str
    bot: str
    pack_number: int
    filename: str
    title: str
    author: str | None


@dataclass(frozen=True)
class CandidateGroup:
    """Candidates sharing one normalized title, in arrival order."""

    title_key: str
    candidates: tuple[Candidate, ...]


def _strip_leading_annotations(text: str) -> str:
    while True:
        annotation = _ANNOTATION.match(text)
        if annotation is None:
            return text
        inner = annotation.group(1) if annotation.group(1) is not None else annotation.group(2) or ""
        if _SIZE_ANNOTATION.search(inner) is None:
            return text
        text = text[annotation.end() :]


def _extract_filename(text: str, sender: str) -> str | None:
    text = _strip_leading_annotations(text)
    match = _FILENAME.search(text)
    if match is None:
        return None
    filename = match.group("filename").strip(" \t\r\n'\"")
    prefix = f"{sender}:"
    if filename.casefold().startswith(prefix.casefold()):
        filename = filename[len(prefix) :].lstrip(" \t:-–—")
    return filename or None


def _find_pack_marker(text: str) -> re.Match[str] | None:
    for candidate in _PACK_MARKER.finditer(text):
        if _EXTENSION.match(text, candidate.end()) is None:
            return candidate
    return None


def default_parse_result(text: str, sender: str) -> tuple[str, int, str] | None:
    """Parse a reply using the built-in pack-marker and e-book filename rules."""
    marker = _find_pack_marker(text)
    if marker is None:
        return None
    pack_number = int(marker.group("pack"))
    if not 1 <= pack_number <= 999_999:
        return None
    after = _LEADING_SEPARATORS.sub("", text[marker.end() :])
    filename = _extract_filename(after, sender)
    if filename is None:
        remainder = _LEADING_SEPARATORS.sub("", text[: marker.start()] + text[marker.end() :])
        filename = _extract_filename(remainder, sender)
    if filename is None:
        return None
    return sender, pack_number, filename


def build_candidate(
    message: IrcMessage,
    bot: str,
    pack_number: int,
    filename: str,
    channel: str | None = None,
) -> Candidate:
    """Build a candidate from an IRC message and parsed pack details."""
    author, title = split_filename_stem(strip_supported_extension(filename))
    return Candidate(
        network=message.network,
        channel=channel or message.target,
        bot=bot,
        pack_number=pack_number,
        filename=filename,
        title=title,
        author=author,
    )


def candidate_matches_query(candidate: Candidate, query: Query) -> bool:
    """Return whether a candidate matches an author or title query."""
    if query.kind == "author":
        return candidate.author is None or normalize_text(candidate.author) == normalize_text(query.value)
    return normalize_text(candidate.title) == normalize_text(query.value)


def build_candidate_groups(
    query: Query,
    candidates: Sequence[Candidate],
    owned_books: Sequence[OwnedBook],
) -> list[CandidateGroup]:
    """Filter matching, unowned candidates and group them by normalized title."""
    grouped: dict[str, list[Candidate]] = {}
    seen: set[tuple[str, str, int]] = set()
    for candidate in candidates:
        if not candidate_matches_query(candidate, query):
            continue
        if is_owned(candidate.title, candidate.author, owned_books):
            continue
        identity = (candidate.network, candidate.bot.casefold(), candidate.pack_number)
        if identity in seen:
            continue
        seen.add(identity)
        grouped.setdefault(normalize_text(candidate.title), []).append(candidate)
    return [CandidateGroup(title_key, tuple(items)) for title_key, items in grouped.items()]


def _is_valid_bot(value: str) -> bool:
    try:
        validate_nick(value, "bot")
    except ConfigError:
        return False
    return True


def _parse_pack_number(value: str | None) -> int | None:
    if not value:
        return None
    try:
        pack_number = int(value)
    except ValueError:
        return None
    if not 1 <= pack_number <= 999_999:
        return None
    return pack_number


class ChannelSearchState:
    """Per-channel search command template and reply parsing state."""

    def __init__(self, channel: ChannelConfig) -> None:
        self._channel = channel
        self._pattern = re.compile(channel.result_pattern) if channel.result_pattern else None
        self._detected_bot: str | None = None

    @property
    def detected_bot(self) -> str | None:
        """Return the bot recorded by auto-detection, if any."""
        return self._detected_bot

    @property
    def channel(self) -> ChannelConfig:
        """Return the channel configuration tracked by this state."""
        return self._channel

    def command_for(self, query: str) -> str:
        """Build the channel search command for a query string."""
        template = self._channel.search_command or DEFAULT_SEARCH_COMMAND
        return template.replace("{query}", query)

    def parse(self, message: IrcMessage) -> Candidate | None:
        """Parse an IRC message into a candidate, applying configured bot restrictions."""
        if self._channel.search_bot and message.sender.casefold() != self._channel.search_bot.casefold():
            return None
        candidate = self._parse_message(message)
        if candidate is None:
            logger.debug(
                "ignoring unparseable IRC reply network={} channel={} sender={} target={} text={!r}",
                message.network,
                self._channel.name,
                message.sender,
                message.target,
                message.text,
            )
            return None
        if self._channel.search_command != "":
            return candidate
        return self._apply_auto_detect(candidate, message.sender)

    def _parse_message(self, message: IrcMessage) -> Candidate | None:
        if self._pattern is not None:
            return self._parse_pattern(message)
        parsed = default_parse_result(message.text, message.sender)
        if parsed is None:
            return None
        bot, pack_number, filename = parsed
        if not _is_valid_bot(bot):
            return None
        return build_candidate(message, bot, pack_number, filename, channel=self._channel.name)

    def _pattern_bot(self, groups: dict[str, str | None], message: IrcMessage) -> str | None:
        bot = message.sender if self._channel.search_command == "" else groups.get("bot") or message.sender
        return bot if _is_valid_bot(bot) else None

    def _parse_pattern(self, message: IrcMessage) -> Candidate | None:
        match = self._pattern.search(message.text) if self._pattern is not None else None
        if match is None:
            return None
        groups = match.groupdict()
        pack_number = _parse_pack_number(groups.get("pack"))
        filename = groups.get("filename")
        if pack_number is None or not filename:
            return None
        bot = self._pattern_bot(groups, message)
        if bot is None:
            return None
        return build_candidate(message, bot, pack_number, filename, channel=self._channel.name)

    def _apply_auto_detect(self, candidate: Candidate, sender: str) -> Candidate | None:
        if self._detected_bot is None:
            self._detected_bot = sender
            return candidate
        if sender.casefold() != self._detected_bot.casefold():
            return None
        return candidate
