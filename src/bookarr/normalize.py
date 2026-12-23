"""Text normalization and filename helpers for Bookarr."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".epub", ".mobi", ".azw", ".azw3", ".pdf"})

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')
_ID_PREFIX = re.compile(r"^[0-9a-f]{8,}\s*\|\s*", re.IGNORECASE)
_LEADING_TAG = re.compile(r"^\[[^\[\]]+\]\s+")
_LEADING_TITLE_TAG = re.compile(r"^\[[^\[\]]+\]\s+-\s+")
_LEADING_DASH = re.compile(r"^-\s+")
_SEPARATOR = re.compile(r"\s+-\s+")
_TRAILING_ANNOTATION = re.compile(
    r"\s*(?:\((?:epub|mobi|azw3?|pdf|retail|uk|us|v\d+)\)|\[(?:epub|mobi|azw3?|pdf|retail|uk|us|v\d+)\])\s*$",
    re.IGNORECASE,
)
_SERIES_AUTHOR_LAST = re.compile(
    r"^.+?\s+-\s+\[[^\[\]]+\](?:\s+-\s+\[[^\[\]]+\])*\s+-\s+(?P<title>.+)\s+-\s+(?P<author>[^\[\]]+)$"
)
_SERIES_TITLE_ONLY = re.compile(r"^(?P<prefix>.+?)\s+-\s+\[[^\[\]]+\](?:\s+-\s+\[[^\[\]]+\])*\s+-\s+(?P<title>.+)$")
_BY_AUTHOR = re.compile(r"^(?P<title>.+)\s+by\s+(?P<author>.+)$", re.IGNORECASE)
_BY_AUTHOR_STOPWORDS = frozenset({"a", "an", "the", "of", "in", "on", "at", "to", "for", "with", "from", "and", "or"})
_AUTHOR_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})


def candidate_format(filename: str) -> str:
    """Return the lowercase dotted extension of a candidate filename."""
    return Path(filename).suffix.lower()


def strip_supported_extension(filename: str) -> str:
    """Return filename without a trailing supported e-book extension."""
    stem, dot, extension = filename.rpartition(".")
    if dot and f".{extension.lower()}" in SUPPORTED_EXTENSIONS:
        return stem
    return filename


def normalize_text(value: str) -> str:
    """Normalize text for case- and punctuation-insensitive matching."""
    value = strip_supported_extension(value)
    value = unicodedata.normalize("NFKC", value)
    value = value.replace("&", " and ")
    value = value.casefold()
    value = "".join(char if char.isalnum() else " " for char in value)
    return " ".join(value.split())


def is_normalized_match(
    title_a: str,
    author_a: str | None,
    title_b: str,
    author_b: str | None,
) -> bool:
    """Return whether two titles and optional authors are normalized matches."""
    return normalize_text(title_a) == normalize_text(title_b) and (
        author_a is None or author_b is None or author_matches(author_a, author_b)
    )


def _compact_name(value: str) -> str:
    return "".join(char for char in value if char.isalnum())


def _swapped_author_key(author: str) -> str:
    parts = [part.strip() for part in author.split(",") if part.strip()]
    if len(parts) < 2:
        return ""
    surname = parts[0]
    given_words = parts[1].split()
    suffixes = parts[2:]
    if given_words and given_words[-1].rstrip(".") in _AUTHOR_SUFFIXES:
        suffixes.insert(0, given_words.pop())
    given = " ".join(given_words)
    return _compact_name(" ".join(part for part in [given, surname, *suffixes] if part))


def _segment_ends_with_initial(segment: str) -> bool:
    last = segment.split()[-1].rstrip(".")
    return len(last) == 1 and last.isalpha()


def _comma_coauthor_names(normalized: str) -> list[str]:
    segments = [segment.strip() for segment in normalized.split(",") if segment.strip()]
    if len(segments) < 2:
        return []
    if any(len(segment.split()) < 2 or _segment_ends_with_initial(segment) for segment in segments):
        return []
    return segments


def _comma_coauthor_keys(normalized: str) -> set[str]:
    return {_compact_name(segment) for segment in _comma_coauthor_names(normalized)}


def _author_names(value: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    names: list[str] = []
    for part in re.split(r"[&;]|\band\b", normalized):
        author = part.strip()
        if not author:
            continue
        comma_names = _comma_coauthor_names(author)
        names.extend(comma_names if comma_names else [author])
    return names


def _single_author_keys(author: str) -> set[str]:
    keys: set[str] = set()
    direct = _compact_name(author)
    if direct:
        keys.add(direct)
    swapped = _swapped_author_key(author)
    if swapped:
        keys.add(swapped)
    return keys


def _author_keys(value: str) -> set[str]:
    keys: set[str] = set()
    normalized = unicodedata.normalize("NFKC", value).casefold()
    for part in re.split(r"[&;]|\band\b", normalized):
        author = part.strip()
        if not author:
            continue
        keys.update(_single_author_keys(author))
        keys.update(_comma_coauthor_keys(author))
    return keys


def author_matches(author_a: str, author_b: str) -> bool:
    """Return whether two author names match ignoring comma surname-first order, punctuation and initials spacing.

    Individual names within comma-separated coauthor lists are matched as well.
    """
    return bool(_author_keys(author_a) & _author_keys(author_b))


def _names_fully_match(names_a: list[str], names_b: list[str]) -> bool:
    if not names_a or len(names_a) != len(names_b):
        return False
    matched: dict[int, int] = {}

    def augment(index_a: int, seen: set[int]) -> bool:
        for index_b, other in enumerate(names_b):
            if index_b in seen or not author_matches(names_a[index_a], other):
                continue
            seen.add(index_b)
            if index_b not in matched or augment(matched[index_b], seen):
                matched[index_b] = index_a
                return True
        return False

    return all(augment(index_a, set()) for index_a in range(len(names_a)))


def _whole_author_keys(value: str) -> set[str] | None:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    parts = [part.strip() for part in re.split(r"[&;]|\band\b", normalized) if part.strip()]
    if len(parts) != 1:
        return None
    return _single_author_keys(parts[0])


def author_matches_full(author_a: str, author_b: str) -> bool:
    """Return whether two author strings name the same complete set of authors."""
    if _names_fully_match(_author_names(author_a), _author_names(author_b)):
        return True
    whole_a = _whole_author_keys(author_a)
    whole_b = _whole_author_keys(author_b)
    return whole_a is not None and whole_b is not None and bool(whole_a & whole_b)


def strip_trailing_annotations(value: str) -> str:
    """Strip trailing format annotations such as (epub), (UK), [retail] or [v2]."""
    original = value
    while True:
        match = _TRAILING_ANNOTATION.search(value)
        if match is None:
            return value
        if match.start() == 0:
            return original
        value = value[: match.start()].rstrip()


def _clean_filename_parts(author: str | None, title: str) -> tuple[str | None, str]:
    cleaned_author = strip_trailing_annotations(author).strip() if author else None
    return cleaned_author or None, strip_trailing_annotations(title).strip()


def strip_repeated_trailing_author(author: str, title: str) -> str:
    """Drop a trailing hyphen segment that repeats the parsed author."""
    parts = re.split(_SEPARATOR, title)
    if len(parts) > 1 and author_matches_full(parts[-1], author):
        stripped = " - ".join(parts[:-1]).strip()
        return stripped or title
    return title


def _split_by_author(cleaned: str) -> tuple[str, str] | None:
    match = _BY_AUTHOR.match(cleaned)
    if match is None:
        return None
    title = match.group("title").strip()
    author = strip_trailing_annotations(match.group("author")).strip()
    author_words = author.split()
    if len(title.split()) < 2 or len(author_words) < 2:
        return None
    if author_words[0].casefold() in _BY_AUTHOR_STOPWORDS:
        return None
    return author, title


def _strip_leading_prefixes(cleaned: str) -> str:
    while True:
        updated = _ID_PREFIX.sub("", cleaned)
        updated = _LEADING_TAG.sub("", updated)
        updated = _LEADING_DASH.sub("", updated)
        updated = updated.strip()
        if updated == cleaned:
            return cleaned
        cleaned = updated


def _parse_series_filename(cleaned: str) -> tuple[str | None, str] | None:
    author_match = _SERIES_AUTHOR_LAST.match(cleaned)
    if author_match is not None:
        return author_match.group("author").strip(), author_match.group("title").strip()
    title_match = _SERIES_TITLE_ONLY.match(cleaned)
    if title_match is None:
        return None
    prefix = title_match.group("prefix")
    if any(mark in prefix for mark in (",", "&", ";")):
        return None
    if not (prefix.startswith("[") or any(char.isdigit() for char in prefix)):
        return None
    return None, title_match.group("title").strip()


def _strip_leading_title_tags(title: str) -> str:
    while match := _LEADING_TITLE_TAG.match(title):
        title = title[match.end() :].strip()
    return title


def split_filename_stem(stem: str) -> tuple[str | None, str]:
    """Split a filename stem into (author, title), handling archive filename formats."""
    cleaned = " ".join(stem.replace("_", " ").split())
    cleaned = strip_trailing_annotations(cleaned).strip()
    series = _parse_series_filename(cleaned)
    if series is not None:
        return _clean_filename_parts(series[0], series[1])
    cleaned = _strip_leading_prefixes(cleaned)
    separator = _SEPARATOR.search(cleaned)
    if separator is not None:
        author = cleaned[: separator.start()].strip() or None
        title = _strip_leading_title_tags(cleaned[separator.end() :].strip())
        cleaned_author, cleaned_title = _clean_filename_parts(author, title)
        return cleaned_author, strip_repeated_trailing_author(cleaned_author or "", cleaned_title)
    by_split = _split_by_author(cleaned)
    if by_split is not None:
        return _clean_filename_parts(by_split[0], by_split[1])
    return _clean_filename_parts(None, cleaned)


def _truncate_utf8(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    truncated = encoded[:max_bytes].decode("utf-8", "ignore")
    return truncated.strip(" .") or "unknown"


def sanitize_filename(value: str, *, max_bytes: int = 255) -> str:
    """Return a safe filename with path components and control characters removed, unsafe characters replaced by "_"."""
    cleaned = value.replace("\\", "").rsplit("/", 1)[-1]
    cleaned = _CONTROL_CHARS.sub("", cleaned)
    cleaned = _UNSAFE_FILENAME_CHARS.sub("_", cleaned)
    cleaned = cleaned.strip(" .") or "unknown"
    return _truncate_utf8(cleaned, max_bytes)
