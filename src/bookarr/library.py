"""Library scanning, metadata extraction and ownership checks for Bookarr."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree import ElementTree

import ebookmeta
from loguru import logger
from mobi import kindleunpack
from pypdf import PdfReader

from bookarr.normalize import (
    SUPPORTED_EXTENSIONS,
    author_matches,
    is_normalized_match,
    normalize_text,
    split_filename_stem,
    strip_repeated_trailing_author,
    strip_trailing_annotations,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

_MOBI_EXTENSIONS = frozenset({".mobi", ".azw", ".azw3"})


@dataclass(frozen=True)
class OwnedBook:
    """A book file already present in a library path."""

    path: Path
    title: str
    author: str | None
    extension: str
    authors: tuple[str, ...] = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class LibraryIndex:
    """Books, authors and author folders discovered in one library path."""

    library_path: Path
    books: tuple[OwnedBook, ...]
    authors: tuple[str, ...]
    author_folders: dict[str, Path]
    skipped_paths: tuple[Path, ...]


def _blank_to_none(value: object) -> str | None:
    """Return stripped text, or None when the value is not a non-blank string."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _read_opf_metadata(path: Path) -> tuple[tuple[str, ...], str | None]:
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        logger.debug("failed to parse OPF {}: {}", path, exc)
        return (), None
    namespace = {"dc": "http://purl.org/dc/elements/1.1/"}
    title = _blank_to_none(root.findtext(".//dc:title", namespaces=namespace))
    authors = tuple(
        text for element in root.findall(".//dc:creator", namespace) if (text := _blank_to_none(element.text))
    )
    return authors, title


def _read_epub_metadata(path: Path) -> tuple[tuple[str, ...], str | None]:
    metadata = ebookmeta.get_metadata(str(path))
    title = _blank_to_none(metadata.title)
    if not metadata.author_list:
        return (), title
    creators = tuple(name for raw in metadata.author_list if (name := _blank_to_none(raw)))
    return creators, title


def _read_pdf_metadata(path: Path) -> tuple[tuple[str, ...], str | None]:
    metadata = PdfReader(str(path)).metadata
    title = _blank_to_none(getattr(metadata, "title", None))
    author = _blank_to_none(getattr(metadata, "author", None))
    return ((author,) if author else ()), title


def _read_metadata_details(path: Path) -> tuple[tuple[str, ...], str | None]:
    """Return (creator names, title) embedded metadata from a supported e-book path."""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        return (), None
    try:
        if suffix == ".epub":
            return _read_epub_metadata(path)
        if suffix in _MOBI_EXTENSIONS:
            return _read_mobi_metadata(path)
        return _read_pdf_metadata(path)
    except Exception as exc:
        logger.debug("failed to read metadata from {}: {}", path, exc)
        return (), None


def _read_mobi_metadata(path: Path) -> tuple[tuple[str, ...], str | None]:
    with tempfile.TemporaryDirectory(prefix="bookarr-mobi-") as tempdir:
        try:
            kindleunpack.unpackBook(str(path), tempdir, epubver="A")
        except Exception as exc:
            logger.debug("failed to unpack MOBI {}: {}", path, exc)
            return (), None
        root = Path(tempdir)
        opf_path = root / "mobi7" / "content.opf"
        if opf_path.exists():
            creators, title = _read_opf_metadata(opf_path)
            if creators or title is not None:
                return creators, title
        stem = path.stem
        candidates = (
            root / "mobi8" / f"{stem}.epub",
            root / f"{stem}.001.pdf",
        )
        for candidate in candidates:
            if candidate.exists() and candidate.suffix.lower() in SUPPORTED_EXTENSIONS:
                return _read_metadata_details(candidate)
        return (), None


def read_metadata_creators(path: Path) -> tuple[tuple[str, ...], str | None]:
    """Return (creator names, title) embedded metadata from a supported e-book path."""
    return _read_metadata_details(path)


def read_metadata(path: Path) -> tuple[str | None, str | None]:
    """Return (author, title) embedded metadata from a supported e-book path."""
    creators, title = _read_metadata_details(path)
    author = ", ".join(creators) if creators else None
    return author, title


def parse_filename_metadata(path: Path, library_root: Path) -> tuple[str | None, str]:
    """Return (author, title) derived from the file's path within the library."""
    relative = path.relative_to(library_root)
    if len(relative.parts) >= 2:
        author = relative.parts[0]
        parsed_author, parsed_title = split_filename_stem(path.stem)
        if parsed_author is not None and author_matches(parsed_author, author):
            return author, parsed_title
        title = strip_trailing_annotations(path.stem)
        return author, strip_repeated_trailing_author(author, title)
    return split_filename_stem(path.stem)


def _iter_ebook_paths(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
            yield path


def _resolve_book_metadata(
    path: Path,
    root: Path,
    metadata_reader: Callable[[Path], tuple[str | None, str | None]],
) -> tuple[tuple[str, ...], str | None, str | None]:
    if metadata_reader is read_metadata:
        creators, title = _read_metadata_details(path)
        author = ", ".join(creators) if creators else None
    else:
        metadata_author, metadata_title = metadata_reader(path)
        author = _blank_to_none(metadata_author)
        title = _blank_to_none(metadata_title)
        creators = (author,) if author else ()
    if author is not None and title is not None:
        return creators, author, title
    fallback_author, fallback_title = parse_filename_metadata(path, root)
    author = _blank_to_none(fallback_author)
    title = _blank_to_none(fallback_title)
    creators = (author,) if author else ()
    return creators, author, title


def _author_folder(path: Path, root: Path) -> Path | None:
    relative_parts = path.relative_to(root).parts
    if len(relative_parts) >= 2:
        return root / relative_parts[0]
    return None


def _record_creator_authors(
    creators: tuple[str, ...],
    path: Path,
    root: Path,
    seen_authors: set[str],
    authors: list[str],
    author_folders: dict[str, Path],
) -> None:
    if not creators:
        return
    folder = _author_folder(path, root)
    for creator in creators:
        author_key = normalize_text(creator)
        if author_key not in seen_authors:
            seen_authors.add(author_key)
            authors.append(creator)
        if folder is not None:
            author_folders.setdefault(author_key, folder)


def scan_library(
    library_path: Path,
    *,
    metadata_reader: Callable[[Path], tuple[str | None, str | None]] = read_metadata,
) -> LibraryIndex:
    """Scan a library path for owned books, authors and existing author folders."""
    root = Path(library_path)
    if not root.is_dir():
        return LibraryIndex(root, (), (), {}, ())

    books: list[OwnedBook] = []
    authors: list[str] = []
    author_folders: dict[str, Path] = {}
    skipped_paths: list[Path] = []
    seen_authors: set[str] = set()

    for path in _iter_ebook_paths(root):
        creators, author, title = _resolve_book_metadata(path, root, metadata_reader)
        if title is None:
            skipped_paths.append(path)
            continue
        books.append(OwnedBook(path, title, author, path.suffix.lower(), authors=creators))
        _record_creator_authors(creators, path, root, seen_authors, authors, author_folders)

    for skipped in skipped_paths:
        logger.debug("skipping library file with no usable title: {}", skipped)

    return LibraryIndex(root, tuple(books), tuple(authors), author_folders, tuple(skipped_paths))


def is_owned(title: str, author: str | None, owned_books: Sequence[OwnedBook]) -> bool:
    """Return whether a title/author pair matches any owned book."""
    for book in owned_books:
        owners = book.authors
        if book.author is not None:
            owners = (*owners, book.author)
        if not owners:
            if is_normalized_match(title, author, book.title, None):
                return True
        elif any(is_normalized_match(title, author, book.title, owner) for owner in owners):
            return True
    return False
