"""Text normalization and filename helpers for Bookarr."""

from __future__ import annotations

import re
import unicodedata

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".epub", ".mobi", ".azw", ".azw3", ".pdf"})

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')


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
        author_a is None or author_b is None or normalize_text(author_a) == normalize_text(author_b)
    )


def split_filename_stem(stem: str) -> tuple[str | None, str]:
    """Split a filename stem on the first ' - ' into (author, title)."""
    cleaned = stem.strip()
    author, separator, title = cleaned.partition(" - ")
    if not separator:
        return None, cleaned
    return author.strip(), title.strip()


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
