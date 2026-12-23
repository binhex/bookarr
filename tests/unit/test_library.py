"""Unit tests for Bookarr library scanning and metadata extraction."""

import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from loguru import logger
from pypdf import PdfWriter

from bookarr.library import (
    OwnedBook,
    is_owned,
    parse_filename_metadata,
    read_metadata,
    scan_library,
)

pytestmark = pytest.mark.unit

CONTAINER = '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
OPF = '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title><dc:creator>{author}</dc:creator></metadata></package>'


def make_epub(path: Path, title: str, author: str) -> Path:
    with ZipFile(path, "w", ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("OEBPS/content.opf", OPF.format(title=title, author=author))
    return path


def make_pdf(path: Path, title: str, author: str) -> Path:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Title": title, "/Author": author})
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def test_read_metadata_epub_and_pdf_and_corrupt(tmp_path):
    epub = make_epub(tmp_path / "a.epub", "The Hobbit", "J.R.R. Tolkien")
    assert read_metadata(epub) == ("J.R.R. Tolkien", "The Hobbit")
    pdf = make_pdf(tmp_path / "b.pdf", "Dune", "Frank Herbert")
    assert read_metadata(pdf) == ("Frank Herbert", "Dune")
    bad = tmp_path / "bad.epub"
    bad.write_text("not a zip", encoding="utf-8")
    assert read_metadata(bad) == (None, None)
    assert read_metadata(tmp_path / "x.txt") == (None, None)


def test_read_metadata_mobi_extracts_then_cleans_temp(tmp_path, monkeypatch):
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    mobi_file = tmp_path / "c.mobi"
    mobi_file.write_bytes(b"stub")
    created: list[Path] = []

    def fake_unpack(infile, outdir, epubver="A"):
        created.append(Path(outdir))
        target = Path(outdir) / "mobi8" / f"{Path(infile).stem}.epub"
        target.parent.mkdir(parents=True)
        make_epub(target, "Mobi Book", "Mobi Author")

    monkeypatch.setattr("bookarr.library.kindleunpack.unpackBook", fake_unpack)
    assert read_metadata(mobi_file) == ("Mobi Author", "Mobi Book")
    assert created and not created[0].exists()
    assert list(temp_root.iterdir()) == []


def test_parse_filename_metadata_layouts(tmp_path):
    root = tmp_path / "lib"
    assert parse_filename_metadata(root / "Author" / "Title.epub", root) == ("Author", "Title")
    assert parse_filename_metadata(root / "Author" / "Author - Title.epub", root) == ("Author", "Title")
    assert parse_filename_metadata(root / "Author One, Author Two" / "Author One, Author Two - Title.epub", root) == (
        "Author One, Author Two",
        "Title",
    )
    assert parse_filename_metadata(root / "Author One" / "Author One, Author Two - Title.epub", root) == (
        "Author One",
        "Title",
    )
    assert parse_filename_metadata(root / "Author One, Author Two" / "Author One - Title.epub", root) == (
        "Author One, Author Two",
        "Title",
    )
    assert parse_filename_metadata(root / "Stephen King" / "The Long Walk by Stephen King.epub", root) == (
        "Stephen King",
        "The Long Walk",
    )
    assert parse_filename_metadata(root / "Author - Title.epub", root) == ("Author", "Title")
    assert parse_filename_metadata(root / "Title.epub", root) == (None, "Title")
    assert parse_filename_metadata(root / "Rowling, J. K." / "The Ickabog - Rowling, J. K..epub", root) == (
        "Rowling, J. K.",
        "The Ickabog",
    )


def test_scan_library_metadata_fallback_nested_default_layout(tmp_path):
    lib = tmp_path / "lib"
    (lib / "Author").mkdir(parents=True)
    (lib / "Author" / "Author - Title.epub").write_text("broken", encoding="utf-8")
    index = scan_library(lib)
    assert [(b.title, b.author) for b in index.books] == [("Title", "Author")]
    assert is_owned("Title", "Author", index.books)


def test_scan_library_metadata_fallback_authors_folders_and_owned(tmp_path):
    lib = tmp_path / "lib"
    (lib / "Existing Author").mkdir(parents=True)
    make_epub(lib / "Existing Author" / "Known.epub", "Known", "Metadata Author")
    (lib / "Folder Author").mkdir()
    (lib / "Folder Author" / "Fallback Title.epub").write_text("broken", encoding="utf-8")
    (lib / "Flat - Flat Title.epub").write_text("broken", encoding="utf-8")
    (lib / "ignored.txt").write_text("text", encoding="utf-8")
    (lib / " .epub").write_text("empty", encoding="utf-8")
    index = scan_library(lib)
    assert {b.title for b in index.books} == {"Known", "Fallback Title", "Flat Title"}
    assert index.authors == ("Metadata Author", "Flat", "Folder Author")
    assert index.author_folders == {
        "metadata author": lib / "Existing Author",
        "folder author": lib / "Folder Author",
    }
    assert len(index.skipped_paths) == 1
    assert is_owned("known", None, index.books)
    assert is_owned("fallback title", "folder author", index.books)
    assert not is_owned("fallback title", "Other", index.books)
    assert scan_library(tmp_path / "missing").books == ()


def test_scan_library_uses_injected_reader_and_missing_dir(tmp_path):
    lib = tmp_path / "lib"
    (lib / "Dir").mkdir(parents=True)
    (lib / "Dir" / "File.epub").write_text("x", encoding="utf-8")
    index = scan_library(lib, metadata_reader=lambda p: ("Reader Author", "Reader Title"))
    assert index.books == (OwnedBook(lib / "Dir" / "File.epub", "Reader Title", "Reader Author", ".epub"),)
    assert index.authors == ("Reader Author",)
    assert index.author_folders == {"reader author": lib / "Dir"}


def test_scan_library_logs_skipped_paths(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    bad = lib / " .epub"
    bad.write_text("empty", encoding="utf-8")
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="DEBUG")
    try:
        index = scan_library(lib)
    finally:
        logger.remove(handler_id)
    assert index.skipped_paths == (bad,)
    assert any("skipping" in line.lower() and str(bad) in line for line in logged)


def test_scan_library_skips_hidden_paths(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / ".hidden.epub").write_bytes(b"x")
    index = scan_library(lib, metadata_reader=lambda p: ("Author", "Title"))
    assert index.books == ()


def test_scan_library_nested_folder_maps_author_folder(tmp_path):
    lib = tmp_path / "lib"
    nested = lib / "Author" / "Series"
    nested.mkdir(parents=True)
    (nested / "Title.epub").write_bytes(b"x")
    index = scan_library(lib, metadata_reader=lambda p: (None, None))
    assert index.books[0].title == "Title" and index.books[0].author == "Author"
    assert index.author_folders == {"author": lib / "Author"}


def test_read_metadata_corrupt_pdf_returns_none(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    assert read_metadata(bad) == (None, None)


def test_read_metadata_corrupt_mobi_cleans_tempdir_and_falls_back(tmp_path, monkeypatch):
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    lib = tmp_path / "lib"
    (lib / "Author").mkdir(parents=True)
    bad = lib / "Author" / "Fallback Title.mobi"
    bad.write_bytes(b"not a mobi")
    assert read_metadata(bad) == (None, None)
    assert list(temp_root.iterdir()) == []
    index = scan_library(lib)
    assert [(b.title, b.author) for b in index.books] == [("Fallback Title", "Author")]
    assert list(temp_root.iterdir()) == []


def test_read_metadata_mobi7_reads_content_opf(tmp_path, monkeypatch):
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    mobi_file = tmp_path / "legacy.mobi"
    mobi_file.write_bytes(b"stub")

    def fake_unpack(infile, outdir, epubver="A"):
        mobi7 = Path(outdir) / "mobi7"
        mobi7.mkdir(parents=True)
        (mobi7 / "content.opf").write_text(
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Mobi7 Title</dc:title><dc:creator>Mobi7 Author</dc:creator>"
            "</metadata></package>",
            encoding="utf-8",
        )
        (mobi7 / "book.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr("bookarr.library.kindleunpack.unpackBook", fake_unpack)
    assert read_metadata(mobi_file) == ("Mobi7 Author", "Mobi7 Title")


def test_read_metadata_mobi_malformed_opf_and_empty_unpack(tmp_path, monkeypatch):
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    mobi_file = tmp_path / "book.mobi"
    mobi_file.write_bytes(b"stub")

    def bad_opf(infile, outdir, epubver="A"):
        path = Path(outdir) / "mobi7" / "content.opf"
        path.parent.mkdir(parents=True)
        path.write_text("<not-xml", encoding="utf-8")

    monkeypatch.setattr("bookarr.library.kindleunpack.unpackBook", bad_opf)
    assert read_metadata(mobi_file) == (None, None)

    def empty_unpack(infile, outdir, epubver="A"):
        (Path(outdir) / "mobi7").mkdir(parents=True)

    monkeypatch.setattr("bookarr.library.kindleunpack.unpackBook", empty_unpack)
    assert read_metadata(mobi_file) == (None, None)


def test_multi_creator_metadata_lists_each_author(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    epub_path = lib / "CoAuthored.epub"
    opf = (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>CoAuthored</dc:title>'
        "<dc:creator>Author One</dc:creator><dc:creator>Author Two</dc:creator></metadata></package>"
    )
    with ZipFile(epub_path, "w", ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("OEBPS/content.opf", opf)
    assert read_metadata(epub_path) == ("Author One, Author Two", "CoAuthored")
    index = scan_library(lib)
    assert index.authors == ("Author One", "Author Two")
    assert is_owned("CoAuthored", "Author Two", index.books)
    assert is_owned("CoAuthored", "Author One", index.books)
    assert is_owned("CoAuthored", "Author One, Author Two", index.books)
    assert not is_owned("CoAuthored", "Someone Else", index.books)


def test_two_creator_opf_from_mobi(tmp_path, monkeypatch):
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    mobi_file = tmp_path / "book.mobi"
    mobi_file.write_bytes(b"stub")

    def fake_unpack(infile, outdir, epubver="A"):
        opf = Path(outdir) / "mobi7" / "content.opf"
        opf.parent.mkdir(parents=True)
        opf.write_text(
            '<package xmlns="http://www.idpf.org/2007/opf"><metadata '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Mobi7 Co</dc:title>'
            "<dc:creator>Mobi A</dc:creator><dc:creator>Mobi B</dc:creator></metadata></package>",
            encoding="utf-8",
        )

    monkeypatch.setattr("bookarr.library.kindleunpack.unpackBook", fake_unpack)
    assert read_metadata(mobi_file) == ("Mobi A, Mobi B", "Mobi7 Co")
