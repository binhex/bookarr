"""Unit tests for Bookarr normalization and filename helpers."""

import pytest

from bookarr.normalize import (
    SUPPORTED_EXTENSIONS,
    is_normalized_match,
    normalize_text,
    sanitize_filename,
    split_filename_stem,
    strip_supported_extension,
)

pytestmark = pytest.mark.unit


def test_supported_extensions():
    expected = frozenset({".epub", ".mobi", ".azw", ".azw3", ".pdf"})
    assert expected == SUPPORTED_EXTENSIONS
    assert strip_supported_extension("Book.EPUB") == "Book"
    assert strip_supported_extension("Book.txt") == "Book.txt"


def test_normalize_text_rules():
    assert normalize_text("The Hobbit.epub") == "the hobbit"
    assert normalize_text("Dune: Messiah") == "dune messiah"
    assert normalize_text("  A   &   B  ") == "a and b"
    assert normalize_text("Café  Vol. 2") == "café vol 2"


def test_is_normalized_match_author_rules():
    assert is_normalized_match("The Hobbit", "J.R.R. Tolkien", "the hobbit", "j r r tolkien")
    assert is_normalized_match("The Hobbit", None, "The Hobbit", "Tolkien")
    assert is_normalized_match("The Hobbit", "Tolkien", "The Hobbit", None)
    assert not is_normalized_match("The Hobbit", "Tolkien", "The Hobbit", "Someone Else")
    assert not is_normalized_match("The Hobbit", "Tolkien", "The Silmarillion", "Tolkien")


def test_split_filename_stem():
    assert split_filename_stem("Author - Title") == ("Author", "Title")
    assert split_filename_stem("Author - Title - Part 2") == ("Author", "Title - Part 2")
    assert split_filename_stem("Just a title") == (None, "Just a title")


def test_sanitize_filename_strips_paths_and_unsafe_chars():
    assert sanitize_filename("../../Author/Book: One*.epub") == "Book_ One_.epub"
    assert sanitize_filename("bad\\name\x01?.pdf") == "badname_.pdf"
    assert sanitize_filename("  ..  ") == "unknown"


def test_sanitize_filename_strips_leading_dots_and_spaces():
    assert sanitize_filename(".NET") == "NET"
    assert sanitize_filename("  ..hidden  ") == "hidden"
