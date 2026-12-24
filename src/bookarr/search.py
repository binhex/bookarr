"""Search command building, reply parsing and candidate grouping for Bookarr."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from bookarr.config import ConfigError, validate_nick
from bookarr.library import is_owned
from bookarr.normalize import (
    author_matches,
    candidate_format,
    normalize_text,
    split_filename_stem,
    strip_supported_extension,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import Literal

    from bookarr.config import ChannelConfig
    from bookarr.events import IrcMessage
    from bookarr.library import OwnedBook
    from bookarr.xdcc import DccOffer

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
_IRC_FORMATTING = re.compile(r"[\x02\x0f\x11\x16\x1d\x1e\x1f]")
_COLOR_CODE = re.compile(r"\x03(?:\d{1,2}(?:,\d{1,2})?)?")
_IRC_MAX_MESSAGE_BYTES = 512
# Worst-case server prefix ":<30-byte nick>!<30-byte user>@<255-byte host> "
_IRC_MAX_NICK_BYTES = 30
_IRC_MAX_USER_BYTES = 30
_IRC_MAX_HOST_BYTES = 255
_IRC_SENDER_PREFIX_MARGIN = 1 + _IRC_MAX_NICK_BYTES + 1 + _IRC_MAX_USER_BYTES + 1 + _IRC_MAX_HOST_BYTES + 1
_DEFAULT_SEARCH_BOTS = {
    ("undernet", "#bookz"): "SearchOok",
    ("irchighway", "#ebooks"): "Search",
}
_LIVE_RESULT_LINE = re.compile(
    r"^!(?P<bot>[^\s!]+)\s+(?P<filename>.+?\.(?:epub|mobi|azw|azw3|pdf))(?:\s+|$)",
    re.IGNORECASE,
)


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
    request: str | None = None
    request_target: str | None = None


@dataclass(frozen=True)
class CandidateGroup:
    """Candidates sharing one normalized title.

    When user scores are supplied, candidates are ordered good, neutral, then bad by score class;
    when a Format list of Allowed format extensions is supplied, candidates are ordered by Format
    list position after reliability class; otherwise arrival order is preserved.
    """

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
    author, title = _split_book_filename(filename)
    return Candidate(
        network=message.network,
        channel=channel or message.target,
        bot=bot,
        pack_number=pack_number,
        filename=filename,
        title=title,
        author=author,
    )


def _trigger_pack_number(bot: str, filename: str) -> int:
    digest = hashlib.sha256(f"{bot.casefold()}\0{filename.casefold()}".encode()).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFF_FFFF_FFFF_FFFF or 1


def _split_book_filename(filename: str) -> tuple[str | None, str]:
    return split_filename_stem(strip_supported_extension(filename))


def parse_search_results_text(text: str, *, network: str, channel: str) -> list[Candidate]:
    """Parse live SearchBot result lines such as '!Bsk Author - Title.epub'."""
    candidates: list[Candidate] = []
    for raw_line in text.splitlines():
        match = _LIVE_RESULT_LINE.match(raw_line.strip())
        if match is None:
            continue
        bot = match.group("bot")
        filename = match.group("filename").strip()
        if not _is_valid_bot(bot):
            logger.debug("ignoring search result with invalid bot: {!r}", raw_line)
            continue
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in filename):
            logger.debug("ignoring search result with control characters: {!r}", raw_line)
            continue
        request = f"!{bot} {filename}"
        if len(f"PRIVMSG {channel} :{request}\r\n".encode()) > _IRC_MAX_MESSAGE_BYTES - _IRC_SENDER_PREFIX_MARGIN:
            logger.debug("ignoring search result that exceeds IRC message limit: {!r}", raw_line)
            continue
        author, title = _split_book_filename(filename)
        candidates.append(
            Candidate(
                network=network,
                channel=channel,
                bot=bot,
                pack_number=_trigger_pack_number(bot, filename),
                filename=filename,
                title=title,
                author=author,
                request=request,
                request_target=channel,
            )
        )
    return candidates


def candidate_matches_query(candidate: Candidate, query: Query) -> bool:
    """Return whether a candidate matches an author or title query."""
    if query.kind == "author":
        return candidate.author is not None and author_matches(candidate.author, query.value)
    return normalize_text(candidate.title) == normalize_text(query.value)


def _is_initials_like(token: str, folded: str) -> bool:
    if not token.isascii():
        return False
    if not token.isalpha():
        return False
    if not 2 <= len(token) <= 3:
        return False
    if folded == "and":
        return False
    return token.isupper() or not any(vowel in folded for vowel in "aeiouy")


def author_query_variant(value: str) -> str | None:
    """Return an author query with initials-like short ASCII tokens split, or None."""
    parts: list[str] = []
    changed = False
    for token in value.split():
        if _is_initials_like(token, token.casefold()):
            parts.extend(token)
            changed = True
        else:
            parts.append(token)
    return " ".join(parts) if changed else None


def filter_allowed_formats(candidates: Sequence[Candidate], formats: Sequence[str]) -> list[Candidate]:
    """Return candidates whose format is in the Format list of Allowed format extensions, preserving input order."""
    allowed = {fmt.lower() for fmt in formats}
    kept: list[Candidate] = []
    for candidate in candidates:
        extension = candidate_format(candidate.filename)
        if extension in allowed:
            kept.append(candidate)
            continue
        logger.debug(
            "dropping candidate with non-allowed format: bot={} filename={!r} format={!r}",
            candidate.bot,
            candidate.filename,
            extension,
        )
    return kept


def build_candidate_groups(
    query: Query,
    candidates: Sequence[Candidate],
    owned_books: Sequence[OwnedBook],
    *,
    user_scores: Mapping[tuple[str, str], int] | None = None,
    allowed_formats: Sequence[str] | None = None,
) -> list[CandidateGroup]:
    """Filter matching, unowned candidates and group them by normalized title.

    When user_scores is given (keyed by (network, casefolded bot)), each group's candidates are
    stably ordered by user score class: good (score > 0), neutral (score == 0 or unknown), then
    bad (score < 0). When allowed_formats is given, candidates are then ordered by position in the
    Format list of Allowed format extensions, with unlisted formats using index 0. Equal keys keep
    arrival order.
    """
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

    format_order = {fmt.lower(): index for index, fmt in reversed(list(enumerate(allowed_formats or ())))}

    def class_key(candidate: Candidate) -> tuple[int, int]:
        if user_scores is None:
            reliability_class = 0
        else:
            score = user_scores.get((candidate.network, candidate.bot.casefold()), 0)
            reliability_class = 0 if score > 0 else 2 if score < 0 else 1
        return reliability_class, format_order.get(candidate_format(candidate.filename), 0)

    return [CandidateGroup(title_key, tuple(sorted(items, key=class_key))) for title_key, items in grouped.items()]


def _is_valid_bot(value: str) -> bool:
    if not value.strip():
        return False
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


def _normalized_notice_text(text: str) -> str:
    return _IRC_FORMATTING.sub("", _COLOR_CODE.sub("", text)).casefold()


_NOTICE_QUERY_PHRASES = ("your search for", "searching for")
_NOTICE_QUOTE_CONTINUATION = re.compile(
    r"^[\s.,;:!?-]*(?:"
    r"has\s+been\s+accepted(?=\s*(?:[.,;!?]|$|\band\b|\bsearching\b|\bplease\b))|"
    r"has\s+returned\s+\d+\s+match(?:es)?\b(?=\s*(?:[.,;!?]+\s*(?:$|\b(?:sending|results|searching|please|and)\b)|$|\b(?:and|searching|please|sending)\b))|"
    r"returned\s+\d+\s+match(?:es)?\b(?=\s*(?:[.,;!?]+\s*(?:$|\b(?:sending|results|searching|please|and)\b)|$|\b(?:and|searching|please|sending)\b))|"
    r"was\s+accepted(?=\s*(?:[.,;!?]+\s*(?:$|\b(?:and|searching|please)\b)|$|\b(?:and|searching|please)\b))|"
    r"accepted(?=\s*(?:[.,;!?]+\s*(?:$|\b(?:and|searching|please)\b)|$|\b(?:and|searching|please)\b))|"
    r"searching(?=\s*(?:[.,;!?]+\s*(?:$|\b(?:and|please)\b)|$|\b(?:and|please)\b))|"
    r"please\s+wait(?=\s*(?:[.,;!?]+\s*(?:$|\b(?:searching|please|and)\b)|$|\b(?:and|searching|please)\b))|"
    r"is\s+being\s+processed(?=\s*(?:[.,;!?]+\s*(?:$|\b(?:searching|please|and)\b)|$|\b(?:and|searching|please)\b))"
    r")"
)
_NOTICE_QUOTE_END = re.compile(r"^[\s\"'.,;:!?-]*$")


def _structural_quote_count(value: str, quote: str) -> int:
    return sum(
        1
        for offset, char in enumerate(value)
        if char == quote
        and not (offset > 0 and value[offset - 1].isalnum() and offset + 1 < len(value) and value[offset + 1].isalnum())
    )


def _skip_notice_separators(normalized: str, offset: int) -> int:
    while offset < len(normalized) and (normalized[offset].isspace() or normalized[offset] in ":-"):
        offset += 1
    return offset


def _notice_phrase_openings(normalized: str, phrase: str) -> list[tuple[int, int]]:
    openings: list[tuple[int, int]] = []
    start = normalized.find(phrase)
    while start != -1:
        quote_start = _skip_notice_separators(normalized, start + len(phrase))
        if quote_start > start + len(phrase) and quote_start < len(normalized) and normalized[quote_start] in "\"'":
            openings.append((start, quote_start))
        start = normalized.find(phrase, start + 1)
    return openings


def _notice_opening_is_nested(
    normalized: str,
    opening: tuple[int, int],
    candidates: Sequence[tuple[int, int]],
) -> bool:
    start, _ = opening
    return any(
        previous_quote < start
        and _structural_quote_count(normalized[previous_quote:start], normalized[previous_quote]) % 2 == 1
        for previous_start, previous_quote in candidates
        if previous_start < start
    )


def _notice_opening_is_sentenced(normalized: str, phrase: str, start: int) -> bool:
    if phrase != "searching for":
        return False
    prefix = normalized[:start].rstrip()
    return bool(prefix) and prefix[-1] in ".!?"


def _notice_kept_openings(
    normalized: str,
    candidates: Sequence[tuple[int, int]],
    skipped: set[tuple[int, int]],
) -> list[tuple[int, int]]:
    kept = [opening for opening in candidates if not _notice_opening_is_nested(normalized, opening, candidates)]
    kept_unsentenced = [opening for opening in kept if opening not in skipped]
    if kept_unsentenced:
        return kept_unsentenced
    return kept


def _notice_query_openings(normalized: str) -> list[tuple[int, int]]:
    candidates: list[tuple[int, int]] = []
    skipped: set[tuple[int, int]] = set()
    for phrase in _NOTICE_QUERY_PHRASES:
        for start, quote_start in _notice_phrase_openings(normalized, phrase):
            candidates.append((start, quote_start))
            if _notice_opening_is_sentenced(normalized, phrase, start):
                skipped.add((start, quote_start))
    candidates.sort()
    return _notice_kept_openings(normalized, candidates, skipped)


def _notice_quote_end_kind(normalized: str, quote: str, end: int) -> str | None:
    """Return 'explicit', 'fallback' or None for a candidate closing quote at end."""
    if end + 1 < len(normalized) and normalized[end + 1].isalnum():
        return None
    suffix = normalized[end + 1 :]
    match = _NOTICE_QUOTE_CONTINUATION.match(suffix)
    if match is not None:
        tail = suffix[match.end() :]
        before_terminator = tail.split(".", 1)[0].split("!", 1)[0].split("?", 1)[0]
        if _structural_quote_count(before_terminator, quote) % 2 == 1:
            return None
        return "explicit"
    if _NOTICE_QUOTE_END.match(suffix):
        return "fallback"
    return None


def _notice_quoted_queries(normalized: str, quote_start: int) -> list[str]:
    quote = normalized[quote_start]
    explicit: list[str] = []
    fallback: list[str] = []
    for end in range(quote_start + 1, len(normalized)):
        if normalized[end] != quote:
            continue
        kind = _notice_quote_end_kind(normalized, quote, end)
        if kind == "explicit":
            explicit.append(normalized[quote_start + 1 : end])
        elif kind == "fallback":
            fallback.append(normalized[quote_start + 1 : end])
    if explicit:
        return explicit
    return fallback


def _notice_mentions_query(normalized: str, query: str) -> bool:
    expected = normalize_text(query)
    if not expected:
        return False
    for _, quote_start in _notice_query_openings(normalized):
        if any(normalize_text(quoted) == expected for quoted in _notice_quoted_queries(normalized, quote_start)):
            return True
    return False


def _notice_has_bot_marker(normalized: str) -> bool:
    return "<<searchbot>>" in normalized or (">>" in normalized and "searching for" in normalized)


class ChannelSearchState:
    """Per-channel search command template and reply parsing state."""

    def __init__(self, channel: ChannelConfig) -> None:
        self._channel = channel
        self._pattern = re.compile(channel.result_pattern) if channel.result_pattern else None
        self._detected_bot: str | None = None
        self._private_search_bots: set[str] = set()
        self._seen_archive_offers: set[tuple[str, str]] = set()
        self._warned_archive_offers: set[tuple[str, str]] = set()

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

    def begin_query(self) -> None:
        """Reset per-query private sender and archive observations before a new search."""
        self._private_search_bots.clear()
        self._seen_archive_offers.clear()
        self._warned_archive_offers.clear()

    def claim_archive_offer(self, sender: str, offer: DccOffer) -> bool:
        """Record an archive offer and return False when it repeats this query."""
        key = (sender.casefold(), offer.filename.casefold())
        if key in self._seen_archive_offers:
            return False
        self._seen_archive_offers.add(key)
        return True

    def release_archive_offer(self, sender: str, offer: DccOffer) -> None:
        """Release an archive offer claim after a failed download attempt."""
        self._seen_archive_offers.discard((sender.casefold(), offer.filename.casefold()))

    def claim_archive_warning(self, sender: str, offer: DccOffer) -> bool:
        """Return True only for the first rejection warning of this offer this query."""
        key = (sender.casefold(), offer.filename.casefold())
        if key in self._warned_archive_offers:
            return False
        self._warned_archive_offers.add(key)
        return True

    def _pinned_search_bot(self) -> str | None:
        if self._channel.search_bot:
            return self._channel.search_bot
        return _DEFAULT_SEARCH_BOTS.get((self._channel.network.casefold(), self._channel.name.casefold()))

    @property
    def pinned_search_bot(self) -> str | None:
        """Return the configured or default pinned private search bot for this channel."""
        return self._pinned_search_bot()

    def _sender_allowed_for_channel(self, folded: str) -> bool:
        pinned = self._pinned_search_bot()
        if pinned is not None:
            return folded == pinned.casefold()
        return not self._private_search_bots or folded in self._private_search_bots

    def observe_private_sender(self, sender: str, text: str, query: str) -> None:
        """Record the private search bot after its current-query notice."""
        if self._channel.search_bot or not _is_valid_bot(sender):
            return
        folded = sender.casefold()
        if not self._sender_allowed_for_channel(folded):
            return
        normalized = _normalized_notice_text(text)
        if not _notice_mentions_query(normalized, query) or not _notice_has_bot_marker(normalized):
            return
        self._private_search_bots.add(folded)

    def trusts_private_sender(self, sender: str) -> bool:
        """Return whether sender is the configured search bot or an observed private search bot this query."""
        folded = sender.casefold()
        if self._channel.search_bot:
            return folded == self._channel.search_bot.casefold()
        if folded not in self._private_search_bots:
            return False
        pinned = self._pinned_search_bot()
        return pinned is None or folded == pinned.casefold()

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
