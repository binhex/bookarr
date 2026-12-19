# Bookarr Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use sub-agents (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the renamed `AppName` Python template into Bookarr, a CLI that searches IRC channel search bots for e-books and downloads missing titles via XDCC/DCC in search and backlog modes.

**Architecture:** Thin click CLI wires pure, unit-tested modules: config loading/merging, normalization, library scanning with metadata parsers, SQLAlchemy pack history/pending queue, a global request pacer, a jaraco-irc connection manager, per-channel search-reply parsing and candidate selection, raw-socket XDCC/DCC downloading, an orchestration runner, and an APScheduler daemon for scheduled backlog passes. IRC, filesystem and clock boundaries are injected so the runner is tested with fakes.

**Tech Stack:** Python 3.12, `uv`, click, loguru, PyYAML, SQLAlchemy (SQLite), APScheduler 3.x, `irc` (jaraco), `ebookmeta`, `mobi`, `pypdf`, pytest/pytest-cov/pytest-mock, ruff, mypy.

**Spec:** `docs/agent/specs/2026-12-19-bookarr-design.md`

## Global Constraints

- Python `>=3.12`; run commands with `uv run ...`.
- Runtime dependencies: existing template deps plus `irc`, `ebookmeta`, `mobi`, `pypdf`; pin `apscheduler>=3.10,<4` for the `BlockingScheduler`/`CronTrigger.from_crontab` API. Do not add other dependencies without user approval (`mobi` is GPL-3.0-only; approved by user).
- Exact defaults: `irc.nick: bookarr`, `irc.realname: Bookarr`, `search.output_dir: downloads`, `logging.path: logs/bookarr.log`, `database.path: db/Bookarr.db`; networks `undernet -> irc.undernet.org:6667`, `irchighway -> irc.irchighway.net:6667`; channels `#Bookz@undernet` and `#ebooks@irchighway`, both `search_command: "@search {query}"`; waits `search_seconds: 10`, `download_seconds: 10`, `search_reply_seconds: 30`, `dcc_offer_seconds: 60`, `dcc_idle_seconds: 120`; retries `pack_retries: 3`, `pack_backoff_seconds: 10`, `join_retries: 3`, `join_backoff_seconds: 30`.
- Scanned extensions: `.epub`, `.mobi`, `.azw`, `.azw3`, `.pdf`.
- No NickServ, TLS, passive DCC, DCC resume, external indexers, ebook conversion, or live-network tests.
- Canonical glossary terms: Bookarr, search mode, backlog mode, library path, search bot, pack, candidate, pending download, normalized match, owned book, missing book (`docs/agent/glossary.md`).
- Exception classes end with `Error`; type hints on all functions; docstrings on public modules/functions/classes; ASCII comments; line length 120; pytest coverage gate 95%, test markers `unit`/`integration`.
- No commit steps in this plan; the chain commits during `finalising`.

## Review Focus

1. **Corrupt or unreadable e-book metadata** — a library containing a broken EPUB/PDF/MOBI must not crash the scan; it falls back to filename parsing and still detects author/title when possible (Task 4 test).
2. **Mid-run kick/ban** — a channel kicked repeatedly (or a join failure) backs off, rejoins at most `join_retries` times, then becomes unavailable while other channels/networks keep working (Task 7, Task 11 tests).
3. **Stalled or oversized DCC transfer** — a bot that stops sending or sends more bytes than offered must raise `XdccError`, delete `.part`, and mark the pack failed rather than hanging or writing a bad file (Task 9, Task 10 tests).
4. **Collisions and duplicates** — an already existing destination file is never overwritten, and the same normalized title offered by several bots causes only one successful pack request with serial fallback on failure (Task 10, Task 11 tests).
5. **Invalid CLI/config input** — empty comma entries, missing `--library` path, non-directory library path, bad cron expression, or missing explicit `--config` exit with code 1 before any IRC connection (Task 2, Task 13 tests).

## File Map

| Path | Responsibility |
| --- | --- |
| `src/bookarr/__init__.py` | package marker |
| `src/bookarr/cli.py` | click group/subcommands, config/logger wiring, exit codes |
| `src/bookarr/config.py` | config dataclasses, YAML merge, CLI overrides, validation, CSV/server/channel/cron parsers |
| `src/bookarr/normalize.py` | normalization, match predicate, filename stem split, sanitization, extension helpers |
| `src/bookarr/library.py` | metadata readers (`ebookmeta`/`mobi`/`pypdf`), filename fallback, library scan, ownership check |
| `src/bookarr/models.py`, `src/bookarr/db.py` | `PackRecord` schema and `PackRepository` |
| `src/bookarr/queue.py` | `RequestClass` and `RequestPacer` |
| `src/bookarr/events.py` | `IrcMessage`, `ChannelKick` dataclasses |
| `src/bookarr/irc_client.py` | `IrcGateway` protocol, join retry policy, jaraco client manager, rejoin timers |
| `src/bookarr/search.py` | search commands, default/custom reply parsing, auto-detect bot, candidate matching/grouping |
| `src/bookarr/xdcc.py` | DCC SEND parsing, pack request text, DCC file receiver |
| `src/bookarr/runner.py` | destination naming, single-candidate download retries, `run_search`, `run_backlog`, `RunSummary` |
| `src/bookarr/scheduler.py` | APScheduler backlog daemon builder |
| `src/bookarr/logger.py`, `src/bookarr/utils.py` | renamed template helpers |
| `pyproject.toml`, `.pre-commit-config.yaml`, `README.md`, `downloads/.gitignore` | rename, dependencies, tooling, usage docs |
| `tests/fakes.py`, `tests/unit/*`, `tests/integration/*` | fakes, unit tests, integration flows |

---

### Task 1: Rename template scaffold and configure dependencies

**Files:**
- Move: `src/appname/*.py` -> `src/bookarr/*.py` (`__init__.py`, `cli.py`, `logger.py`, `utils.py`)
- Modify: `pyproject.toml`, `.pre-commit-config.yaml`, `README.md`, `src/bookarr/cli.py`, `src/bookarr/logger.py`
- Create: `downloads/.gitignore`, `tests/unit/test_scaffold.py`

**Interfaces:**
- Consumes: existing template modules (`create_logger`, `get_project_root`).
- Produces: package `bookarr` with entry point `bookarr = "bookarr.cli:cli"`; `bookarr.utils.get_project_root() -> Path`; `bookarr.logger.create_logger(log_format: str, log_level: str = "INFO", log_path: str | None = None)`; constants `_DEFAULT_DB_PATH` and `_DEFAULT_LOGS_PATH` in `bookarr.cli`.

- [ ] **Step 1: Move the package and update identifiers**

```bash
mkdir -p src/bookarr
mv src/appname/__init__.py src/appname/cli.py src/appname/logger.py src/appname/utils.py src/bookarr/
rmdir src/appname
printf '*\n!.gitignore\n' > downloads/.gitignore
```

Edit `src/bookarr/cli.py`: docstring `"""Command-line interface for Bookarr."""`; imports `from bookarr.logger import create_logger` and `from bookarr.utils import get_project_root`; `version("Bookarr")`; `_DEFAULT_DB_PATH = f"{get_project_root()}/db/Bookarr.db"`; `_DEFAULT_LOGS_PATH = f"{get_project_root()}/logs/bookarr.log"`; `@click.version_option(version=_VERSION, prog_name="Bookarr")`; keep the stub body for now.
Edit `src/bookarr/logger.py` docstring to `"""Logging utilities for Bookarr."""`.

- [ ] **Step 2: Update `pyproject.toml`, `.pre-commit-config.yaml`, `README.md`**

`pyproject.toml`: `name = "Bookarr"`, `description = "Download e-books from IRC channels"`, `keywords = ["ebooks", "irc", "xdcc", "automation", "library"]`; dependencies replace `"apscheduler"` with `"apscheduler>=3.10,<4"` and append `"irc"`, `"ebookmeta"`, `"mobi"`, `"pypdf"`; `[project.scripts]` becomes `bookarr = "bookarr.cli:cli"`; `known-first-party = ["bookarr"]`; pytest `--cov=src/bookarr`; add mypy overrides:

```toml
[[tool.mypy.overrides]]
module = ["irc", "irc.*", "ebookmeta", "ebookmeta.*", "mobi", "mobi.*"]
ignore_missing_imports = true
```

`.pre-commit-config.yaml` mypy `additional_dependencies` add: `irc`, `ebookmeta`, `mobi`, `pypdf`, `apscheduler`, `sqlalchemy`, `pyyaml`, `loguru`. `README.md` title `# Bookarr`, description "Command-line tool to search and download e-books over IRC (XDCC) and maintain existing e-book libraries.", clone paths `.../Bookarr`, usage `bookarr --help`.

- [ ] **Step 3: Sync the environment**

Run: `uv sync && uv run python -c "import bookarr, irc, ebookmeta, mobi, pypdf, apscheduler"`
Expected: exit 0.

- [ ] **Step 4: Write the scaffold test**

```python
# tests/unit/test_scaffold.py
from pathlib import Path

from bookarr.cli import _DEFAULT_DB_PATH, _DEFAULT_LOGS_PATH
from bookarr.utils import get_project_root


def test_package_renamed_and_defaults_updated():
    assert _DEFAULT_DB_PATH.endswith("/db/Bookarr.db")
    assert _DEFAULT_LOGS_PATH.endswith("/logs/bookarr.log")
    assert get_project_root().name == "bookarr"
    assert Path("downloads/.gitignore").exists()
```

- [ ] **Step 5: Run the test**

Run: `uv run pytest tests/unit/test_scaffold.py -v`
Expected: PASS.

---

### Task 2: Configuration loading, merging and validation

**Files:**
- Create: `src/bookarr/config.py`, `tests/unit/test_config.py`

**Interfaces:**
- Consumes: nothing from other new modules.
- Produces: `ConfigError`, `NetworkConfig`, `ChannelConfig`, `IrcConfig`, `SearchConfig`, `WaitConfig`, `RetryConfig`, `LoggingConfig`, `DatabaseConfig`, `AppConfig`, `ConfigOverrides`, `load_config(config_path: str | None, *, project_root: Path, overrides: ConfigOverrides | None = None) -> AppConfig`, `parse_csv_list(value: str) -> list[str]`, `parse_servers(spec: str) -> dict[str, NetworkConfig]`, `parse_channels(spec: str, networks: Mapping[str, NetworkConfig], defaults: Sequence[ChannelConfig]) -> tuple[ChannelConfig, ...]`, `validate_cron(expression: str) -> None`.

- [ ] **Step 1: Write failing config tests**

```python
# tests/unit/test_config.py
import pytest

from bookarr.config import (
    ChannelConfig,
    ConfigError,
    ConfigOverrides,
    NetworkConfig,
    load_config,
    parse_channels,
    parse_csv_list,
    parse_servers,
    validate_cron,
)


def test_defaults_match_spec(tmp_path):
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.irc.nick == "bookarr" and cfg.irc.realname == "Bookarr"
    assert cfg.irc.networks["undernet"] == NetworkConfig("irc.undernet.org", 6667)
    assert cfg.irc.networks["irchighway"] == NetworkConfig("irc.irchighway.net", 6667)
    assert [(c.name, c.network, c.search_command) for c in cfg.irc.channels] == [
        ("#Bookz", "undernet", "@search {query}"),
        ("#ebooks", "irchighway", "@search {query}"),
    ]
    assert (cfg.wait.search_seconds, cfg.wait.download_seconds) == (10.0, 10.0)
    assert (cfg.wait.search_reply_seconds, cfg.wait.dcc_offer_seconds, cfg.wait.dcc_idle_seconds) == (30.0, 60.0, 120.0)
    assert (cfg.retry.pack_retries, cfg.retry.pack_backoff_seconds) == (3, 10.0)
    assert (cfg.retry.join_retries, cfg.retry.join_backoff_seconds) == (3, 30.0)
    assert cfg.search.output_dir == tmp_path / "downloads"
    assert cfg.logging.path == tmp_path / "logs" / "bookarr.log"
    assert cfg.database.path == tmp_path / "db" / "Bookarr.db"


def test_yaml_deep_merge_and_channel_defaults(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        "wait:\n  search_seconds: 2\nirc:\n  channels:\n    - name: '#custom'\n      network: undernet\n",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.wait.search_seconds == 2.0
    assert cfg.wait.download_seconds == 10.0
    assert cfg.irc.channels == (ChannelConfig("#custom", "undernet", "@search {query}", "", ""),)


def test_cli_overrides_beat_yaml(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text("wait:\n  search_seconds: 2\n", encoding="utf-8")
    cfg = load_config(
        None,
        project_root=tmp_path,
        overrides=ConfigOverrides(
            search_wait=1.0,
            download_wait=3.0,
            pack_retries=5,
            join_retries=0,
            log_level="debug",
            servers="myhost:7000",
            channels="#a@default,#b@default",
        ),
    )
    assert cfg.wait.search_seconds == 1.0 and cfg.wait.download_seconds == 3.0
    assert cfg.retry.pack_retries == 5 and cfg.retry.join_retries == 0
    assert cfg.logging.level == "DEBUG"
    assert cfg.irc.networks == {"default": NetworkConfig("myhost", 7000)}
    assert [c.network for c in cfg.irc.channels] == ["default", "default"]


def test_explicit_missing_config_and_invalid_values_raise(tmp_path):
    with pytest.raises(ConfigError):
        load_config(str(tmp_path / "missing.yaml"), project_root=tmp_path)
    bad = tmp_path / "bad.yaml"
    bad.write_text("wait:\n  search_seconds: 0\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(bad), project_root=tmp_path)
    bad.write_text("irc:\n  channels:\n    - name: '#x'\n      network: nope\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(bad), project_root=tmp_path)


def test_parse_servers_and_channels_and_csv():
    servers = parse_servers("undernet=irc.undernet.org:6667,localhost")
    assert servers == {"undernet": NetworkConfig("irc.undernet.org", 6667), "default": NetworkConfig("localhost", 6667)}
    networks = {"undernet": NetworkConfig("h", 1), "default": NetworkConfig("d", 2)}
    channels = parse_channels("#x@undernet,#y", networks, ())
    assert [c.network for c in channels] == ["undernet", "default"]
    custom = ChannelConfig("#Bookz", "undernet", "@find {query}", "bot", r"(?P<pack>\d+) (?P<filename>.+)")
    preserved = parse_channels("#Bookz", {"undernet": NetworkConfig("h", 1)}, (custom,))
    assert preserved == (custom,)
    with pytest.raises(ConfigError):
        parse_channels("#x", {"a": NetworkConfig("h", 1), "b": NetworkConfig("g", 2)}, ())
    with pytest.raises(ConfigError):
        parse_csv_list("")
    with pytest.raises(ConfigError):
        parse_csv_list("a,,b")
    assert parse_csv_list(" a , b ") == ["a", "b"]
    with pytest.raises(ConfigError):
        parse_servers("a=,b=x")


def test_validate_cron():
    validate_cron("0 4 * * *")
    with pytest.raises(ConfigError):
        validate_cron("not a cron")
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.config'`.

- [ ] **Step 3: Implement config dataclasses, loader, parsers and validators**

Frozen dataclasses with fields in spec order: `NetworkConfig(host: str, port: int = 6667)`, `ChannelConfig(name: str, network: str, search_command: str = "@search {query}", search_bot: str = "", result_pattern: str = "")`, `IrcConfig(nick: str, realname: str, networks: dict[str, NetworkConfig], channels: tuple[ChannelConfig, ...])`, `SearchConfig(output_dir: Path)`, `WaitConfig(search_seconds: float = 10.0, download_seconds: float = 10.0, search_reply_seconds: float = 30.0, dcc_offer_seconds: float = 60.0, dcc_idle_seconds: float = 120.0)`, `RetryConfig(pack_retries: int = 3, pack_backoff_seconds: float = 10.0, join_retries: int = 3, join_backoff_seconds: float = 30.0)`, `LoggingConfig(level: str = "INFO", path: Path = ...)` (concrete default filled by loader), `DatabaseConfig(path: Path)`, `AppConfig(irc, search, wait, retry, logging, database)`, `ConfigOverrides(database_path=None, log_level=None, log_path=None, search_wait=None, download_wait=None, pack_retries=None, join_retries=None, servers=None, channels=None)` (all `str | float | int | None`). `ConfigError(ValueError)`.

`load_config`: YAML from explicit `config_path` (missing file -> `ConfigError`) or `project_root / "configs" / "bookarr.yaml"` when it exists else empty dict; root must be a mapping; deep-merge dicts, replace lists; reject unknown keys/wrong types with `ConfigError`; fill channel defaults for omitted fields; apply `overrides` (log level normalised uppercase); resolve relative `search.output_dir`, `logging.path`, `database.path` against `project_root` (YAML or CLI relative paths too). Validate waits > 0, retries >= 0, backoff bases >= 0, ports 1..65535, non-empty hosts/nick, log level in `{DEBUG, INFO, SUCCESS, WARNING, ERROR}`, channel names start `#` and reference existing networks, non-empty `result_pattern` compiles and defines named groups `pack` and `filename` (optional `bot`). `parse_servers`: comma entries `host[:port]` (label `default`) or `name=host[:port]`; trim; empty host/label, duplicate label, bad port raise `ConfigError`. `parse_channels`: entries `#name` or `#name@network`; explicit network must exist; bare resolves to `default` if present else the sole configured network else `ConfigError`; attributes for a name matching `defaults` are reused, otherwise `ChannelConfig(name, network)` defaults. `parse_csv_list`: comma split, trim, reject empty value or empty entry. `validate_cron`: `CronTrigger.from_crontab(expression)` inside try/except `ValueError` -> `ConfigError`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_config.py -v`
Expected: PASS.

---

### Task 3: Normalization and filename helpers

**Files:**
- Create: `src/bookarr/normalize.py`, `tests/unit/test_normalize.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `SUPPORTED_EXTENSIONS: frozenset[str]`; `strip_supported_extension(filename: str) -> str`; `normalize_text(value: str) -> str`; `is_normalized_match(title_a: str, author_a: str | None, title_b: str, author_b: str | None) -> bool`; `split_filename_stem(stem: str) -> tuple[str | None, str]`; `sanitize_filename(value: str) -> str`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_normalize.py
from bookarr.normalize import (
    SUPPORTED_EXTENSIONS,
    is_normalized_match,
    normalize_text,
    sanitize_filename,
    split_filename_stem,
    strip_supported_extension,
)


def test_supported_extensions():
    assert SUPPORTED_EXTENSIONS == frozenset({".epub", ".mobi", ".azw", ".azw3", ".pdf"})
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
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_normalize.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.normalize'`.

- [ ] **Step 3: Implement the helpers**

`strip_supported_extension` strips a trailing extension whose lowercase form is in `SUPPORTED_EXTENSIONS`. `normalize_text` strips a supported extension, applies `unicodedata.normalize("NFKC", value)`, replaces `&` with ` and `, casefolds, maps every non-alphanumeric char to a space, collapses whitespace and trims. `is_normalized_match` returns `normalize_text(title_a) == normalize_text(title_b) and (author_a is None or author_b is None or normalize_text(author_a) == normalize_text(author_b))`. `split_filename_stem` trims the stem, splits on the first `" - "` into trimmed `(author, title)` or returns `(None, stem)`. `sanitize_filename` replaces `\` with `/`, takes the final path segment, removes control characters, replaces `<>:"/\|?*` with `_`, strips trailing dots/spaces, returns `"unknown"` when empty.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_normalize.py -v`
Expected: PASS.

---

### Task 4: Library scanning and metadata extraction

**Files:**
- Create: `src/bookarr/library.py`, `tests/unit/test_library.py`

**Interfaces:**
- Consumes: `bookarr.normalize` from Task 3 (`SUPPORTED_EXTENSIONS`, `is_normalized_match`, `split_filename_stem`, `normalize_text`).
- Produces: `OwnedBook(path: Path, title: str, author: str | None, extension: str)`, `LibraryIndex(library_path: Path, books: tuple[OwnedBook, ...], authors: tuple[str, ...], author_folders: dict[str, Path], skipped_paths: tuple[Path, ...])`, `read_metadata(path: Path) -> tuple[str | None, str | None]`, `parse_filename_metadata(path: Path, library_root: Path) -> tuple[str | None, str]`, `scan_library(library_path: Path, *, metadata_reader: Callable[[Path], tuple[str | None, str | None]] = read_metadata) -> LibraryIndex`, `is_owned(title: str, author: str | None, owned_books: Sequence[OwnedBook]) -> bool`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_library.py
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from pypdf import PdfWriter

from bookarr.library import (
    OwnedBook,
    is_owned,
    parse_filename_metadata,
    read_metadata,
    scan_library,
)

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
    extracted_dir = tmp_path / "extracted"
    extracted_dir.mkdir()
    extracted = make_epub(extracted_dir / "out.epub", "Mobi Book", "Mobi Author")
    monkeypatch.setattr("bookarr.library.mobi.extract", lambda path: (str(extracted_dir), str(extracted)))
    mobi_file = tmp_path / "c.mobi"
    mobi_file.write_bytes(b"stub")
    assert read_metadata(mobi_file) == ("Mobi Author", "Mobi Book")
    assert not extracted_dir.exists()


def test_parse_filename_metadata_layouts(tmp_path):
    root = tmp_path / "lib"
    assert parse_filename_metadata(root / "Author" / "Title.epub", root) == ("Author", "Title")
    assert parse_filename_metadata(root / "Author - Title.epub", root) == ("Author", "Title")
    assert parse_filename_metadata(root / "Title.epub", root) == (None, "Title")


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
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_library.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.library'`.

- [ ] **Step 3: Implement `library.py`**

`read_metadata` dispatches on lowercase suffix: `.epub` -> `ebookmeta.get_metadata(str(path))`, `title = meta.title`, `author = ", ".join(meta.author_list) if meta.author_list else None`; `.mobi/.azw/.azw3` -> `tempdir, extracted = mobi.extract(str(path))`, read `read_metadata(Path(extracted))` when extracted suffix is supported, `shutil.rmtree(tempdir, ignore_errors=True)` in `finally`; `.pdf` -> `PdfReader(str(path)).metadata`, read `title`/`author` attributes via `getattr`. Any exception logs debug and returns `(None, None)`; blank strings become `None`; non-supported suffix -> `(None, None)`. `parse_filename_metadata`: `relative = path.relative_to(library_root)`; if `len(relative.parts) >= 2` return `(relative.parts[0], path.stem)`; else `split_filename_stem(path.stem)`. `scan_library`: return empty `LibraryIndex` when path missing/non-dir; recursively find files with supported suffix ignoring case, sorted by path; use metadata reader result when both author and title non-empty, else filename fallback; skip and record books whose stripped title is empty; build `authors` first-seen unique by `normalize_text`, `author_folders` normalized author -> `path.parent` for folder-layout books only (`len(relative.parts) >= 2`). `is_owned` returns `any(is_normalized_match(title, author, b.title, b.author) for b in owned_books)`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_library.py -v`
Expected: PASS.

---

### Task 5: Database models and pack repository

**Files:**
- Create: `src/bookarr/models.py`, `src/bookarr/db.py`, `tests/unit/test_db.py`

**Interfaces:**
- Consumes: nothing.
- Produces in `models.py`: `PACK_STATUSES`, `Base`, `PackRecord`. Produces in `db.py`: `PackSpec(network, channel, bot, pack_number, filename, author, title)`, `PackRepository(database_path: Path)` with `.initialize() -> None`, `.get_or_create(spec: PackSpec) -> PackRecord`, `.mark_downloading(record_id: int) -> PackRecord`, `.mark_completed(record_id: int, destination_path: Path) -> None`, `.mark_failed(record_id: int, error: str) -> None`, `.is_completed(*, network: str, channel: str, bot: str, pack_number: int) -> bool`, `.list_pending() -> list[PackRecord]`, `.close() -> None`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_db.py
from sqlalchemy import inspect

from bookarr.db import PackRepository, PackSpec
from bookarr.models import PACK_STATUSES, PackRecord


def spec(pack=101, bot="bot1"):
    return PackSpec(
        network="undernet",
        channel="#Bookz",
        bot=bot,
        pack_number=pack,
        filename="Author - Title.epub",
        author="Author",
        title="Title",
    )


def test_schema_and_pending_lifecycle(tmp_path):
    repo = PackRepository(tmp_path / "db" / "Bookarr.db")
    repo.initialize()
    assert "packs" in inspect(repo._engine).get_table_names()  # noqa: SLF001
    assert PACK_STATUSES == ("pending", "downloading", "completed", "failed")
    record = repo.get_or_create(spec())
    assert isinstance(record, PackRecord)
    assert record.status == "pending" and record.attempts == 0
    downloading = repo.mark_downloading(record.id)
    assert downloading.status == "downloading" and downloading.attempts == 1
    repo.mark_failed(record.id, "timeout")
    assert repo.list_pending() == []
    reopened = repo.get_or_create(spec())
    assert reopened.status == "pending" and reopened.id == record.id
    repo.mark_downloading(record.id)
    dest = tmp_path / "out.epub"
    repo.mark_completed(record.id, dest)
    assert repo.is_completed(network="undernet", channel="#Bookz", bot="bot1", pack_number=101)
    completed = repo.get_or_create(spec())
    assert completed.status == "completed" and completed.destination_path == str(dest)
    repo.close()


def test_initialize_resets_downloading_and_unique_key(tmp_path):
    path = tmp_path / "db.sqlite"
    repo = PackRepository(path)
    repo.initialize()
    record = repo.get_or_create(spec())
    repo.mark_downloading(record.id)
    assert repo.list_pending() == []
    assert repo.get_or_create(spec()).id == record.id
    other = repo.get_or_create(spec(pack=102))
    assert other.id != record.id
    repo.close()
    reopened = PackRepository(path)
    reopened.initialize()
    assert [r.id for r in reopened.list_pending()] == [record.id]
    reopened.mark_failed(record.id, "boom")
    assert reopened.get_or_create(spec()).last_error is None
    reopened.close()
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_db.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.models'`.

- [ ] **Step 3: Implement `models.py` and `db.py`**

`models.py`: `PACK_STATUSES = ("pending", "downloading", "completed", "failed")`; SQLAlchemy 2.0 `Base(DeclarativeBase)`; `PackRecord` table `packs` with columns from spec (`id` PK, `network`, `channel`, `bot`, `pack_number`, `filename`, `author` nullable, `title` nullable, `destination_path` nullable, `status` default `"pending"`, `attempts` default `0`, `last_error` nullable, `created_at`, `updated_at` UTC timezone-aware defaulting to now and onupdate) and `UniqueConstraint("network", "channel", "bot", "pack_number", name="uq_packs_pack")`.

`db.py`: `PackSpec` frozen dataclass. `PackRepository.__init__` builds `create_engine(f"sqlite:///{database_path}")` and `sessionmaker(bind=engine, expire_on_commit=False)`. `initialize` creates parent directory, `Base.metadata.create_all`, and resets `downloading` rows to `pending`. `get_or_create` finds by unique key; creates `pending` if absent; reopens `failed` to `pending` refreshing non-`None` filename/author/title; leaves `completed`/`downloading` untouched. `mark_downloading` sets status `downloading`, increments `attempts`, updates `updated_at`, returns refreshed record. `mark_completed` sets status, `destination_path=str(path)`, clears `last_error`. `mark_failed` sets status `failed` and `last_error`. `is_completed` checks the unique key's status. `list_pending` returns `pending` rows ordered by `id`. `close` disposes engine.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_db.py -v`
Expected: PASS.

---

### Task 6: Global request pacer

**Files:**
- Create: `src/bookarr/queue.py`, `tests/unit/test_queue.py`

**Interfaces:**
- Consumes: `WaitConfig` from Task 2.
- Produces: `RequestClass(StrEnum)` with `SEARCH = "search"`, `DOWNLOAD = "download"`; `RequestPacer(wait: WaitConfig, *, clock: Callable[[], float] = time.monotonic, sleeper: Callable[[float], None] = time.sleep)` with `.acquire(request_class: RequestClass) -> None`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_queue.py
from bookarr.config import WaitConfig
from bookarr.queue import RequestClass, RequestPacer


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleeper(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_first_request_no_wait_and_same_class_spaced():
    ft = FakeTime()
    pacer = RequestPacer(WaitConfig(search_seconds=10, download_seconds=10), clock=ft.clock, sleeper=ft.sleeper)
    pacer.acquire(RequestClass.SEARCH)
    assert ft.sleeps == []
    pacer.acquire(RequestClass.SEARCH)
    assert ft.sleeps == [10.0]


def test_class_interval_measured_since_previous_request_of_any_class():
    ft = FakeTime()
    pacer = RequestPacer(WaitConfig(search_seconds=30, download_seconds=5), clock=ft.clock, sleeper=ft.sleeper)
    pacer.acquire(RequestClass.SEARCH)
    pacer.acquire(RequestClass.DOWNLOAD)
    assert ft.sleeps == [5.0]
    pacer.acquire(RequestClass.SEARCH)
    assert ft.sleeps == [5.0, 25.0]
    pacer.acquire(RequestClass.DOWNLOAD)
    assert ft.sleeps == [5.0, 25.0, 5.0]
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_queue.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.queue'`.

- [ ] **Step 3: Implement `RequestPacer`**

`RequestClass` subclasses `enum.StrEnum`. `RequestPacer` stores `_last_dispatch_at: float | None = None` and a `threading.Lock`. `acquire`: under lock compute `interval = wait.search_seconds` for `SEARCH` else `wait.download_seconds`; if `_last_dispatch_at is not None`, call `sleeper(max(0.0, interval - (clock() - _last_dispatch_at)))`; then set `_last_dispatch_at = clock()`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_queue.py -v`
Expected: PASS.

---

### Task 7: IRC events and connection manager

**Files:**
- Create: `src/bookarr/events.py`, `src/bookarr/irc_client.py`, `tests/unit/test_irc_client.py`

**Interfaces:**
- Consumes: `IrcConfig`, `ChannelConfig`, `NetworkConfig`, `RetryConfig` from Task 2.
- Produces in `events.py`: `IrcMessage(network, sender, target, text)` and `ChannelKick(network, channel)` frozen dataclasses; `IrcEvent = IrcMessage | ChannelKick`. Produces in `irc_client.py`: `IrcError`, `JoinDecision(rejoin: bool, delay_seconds: float)`, `JoinRetryPolicy(join_retries: int, backoff_seconds: float)` with `.record_failure(network: str, channel: str) -> JoinDecision`; `IrcGateway(Protocol)` (`connect_all`, `available_channels`, `send_message`, `get_event`, `close`); `ClientHandle(Protocol)` (`connect`, `set_handlers`, `join`, `privmsg`, `close`); `IrcConnectionManager(irc: IrcConfig, retry: RetryConfig, *, handles: Mapping[str, ClientHandle] | None = None, timer_factory: Callable[[float, Callable[[], None]], None] | None = None)` with `connect_all`, `available_channels`, `send_message(network, target, text)`, `get_event(timeout=None)`, `handle_privmsg(network, sender, target, text)`, `handle_kick(network, channel)`, `is_available(network, channel)`, `close()`, implementing `IrcGateway`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_irc_client.py
import pytest

from bookarr.config import ChannelConfig, IrcConfig, NetworkConfig, RetryConfig
from bookarr.events import ChannelKick, IrcMessage
from bookarr.irc_client import IrcConnectionManager, IrcError, JoinDecision, JoinRetryPolicy


class FakeHandle:
    def __init__(self):
        self.connected = None
        self.joined = []
        self.sent = []
        self.closed = False
        self.on_message = None
        self.on_kick = None

    def connect(self, host, port, nick, realname):
        self.connected = (host, port, nick, realname)

    def set_handlers(self, on_message, on_kick):
        self.on_message, self.on_kick = on_message, on_kick

    def join(self, channel):
        self.joined.append(channel)

    def privmsg(self, target, text):
        self.sent.append((target, text))

    def close(self):
        self.closed = True


class FailingHandle(FakeHandle):
    def connect(self, host, port, nick, realname):
        raise IrcError("connect failed")


def make_irc():
    return IrcConfig(
        nick="bookarr",
        realname="Bookarr",
        networks={"undernet": NetworkConfig("irc.undernet.org", 6667), "other": NetworkConfig("irc.other.net", 6667)},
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
    handle.on_message("bot", "#Bookz", "result text")
    assert mgr.get_event(timeout=0.01) == IrcMessage("undernet", "bot", "#Bookz", "result text")
    assert mgr.get_event(timeout=0.01) is None
    mgr.handle_kick("undernet", "#Bookz")
    assert timers and timers[0][0] == 30.0
    assert mgr.is_available("undernet", "#Bookz")
    timers[0][1]()
    assert handle.joined == ["#Bookz", "#Bookz"]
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
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_irc_client.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.events'`.

- [ ] **Step 3: Implement `events.py` and `irc_client.py`**

`events.py`: two frozen dataclasses and `IrcEvent` union. `JoinRetryPolicy` keeps `dict[tuple[str, str], int]`; `record_failure` increments count `n`, returns `JoinDecision(True, backoff_seconds * 2 ** (n - 1))` when `n <= join_retries` else `JoinDecision(False, 0.0)`.

`IrcConnectionManager`: holds the handles for each configured network (constructed from `handles` mapping when provided, otherwise `_JaracoClientHandle(network)`), a `queue.Queue[IrcEvent]`, a `JoinRetryPolicy`, default timer factory starting a daemon `threading.Timer(delay, fn)`, and disconnected/abandoned network/channel state. `connect_all`: for each network configure handlers `set_handlers(on_message=lambda sender, target, text: handle_privmsg(network, sender, target, text), on_kick=lambda channel: handle_kick(network, channel))`, then `handle.connect(host, port, nick, realname)`; catch `(IrcError, OSError)` logging the network unavailable and continue; on success join each of that network's channels. `handle_kick`: get policy decision; when `not decision.rejoin` mark channel unavailable and log warning; otherwise schedule `timer_factory(decision.delay_seconds, lambda: handle.join(channel))`. `handle_privmsg` enqueues `IrcMessage`; `get_event(timeout)` returns `queue.get(timeout=timeout)` or `None` on `queue.Empty` (non-blocking check when timeout is `None` is not required; use `timeout` value). `send_message` raises `IrcError` when network handle missing/unavailable, else `handle.privmsg(target, text)`. `available_channels` returns configured channel order filtered to connected, non-abandoned channels. `close` closes every handle and empty queue guard.

`_JaracoClientHandle` wraps a `SimpleIRCClient` subclass (import `from irc.client import SimpleIRCClient`): registers `on_privmsg` calling `on_message(event.source.nick, event.target, event.arguments[0])`, `on_kick` calling `on_kick(event.target)` (channel), and `add_global_handler("474", ...)` (ban) calling `on_kick(event.target or channel)`. `connect` calls `self.client.connect(host, port, nick, username=nick, ircname=realname)` then starts `self.client.start()` in a daemon thread; wraps failures in `IrcError`. `set_handlers` stores callbacks; `join`/`privmsg` delegate to `self.client.connection`; `close` calls `disconnect()`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_irc_client.py -v`
Expected: PASS.

---

### Task 8: Search command building, reply parsing and candidate grouping

**Files:**
- Create: `src/bookarr/search.py`, `tests/unit/test_search.py`

**Interfaces:**
- Consumes: `ChannelConfig` (Task 2), normalize helpers (Task 3), `OwnedBook`/`is_owned` (Task 4), `IrcMessage` (Task 7).
- Produces: `DEFAULT_SEARCH_COMMAND = "@search {query}"`; `Query(kind: Literal["author", "title"], value: str)`; `Candidate(network, channel, bot, pack_number: int, filename, title, author: str | None)`; `CandidateGroup(title_key: str, candidates: tuple[Candidate, ...])`; `default_parse_result(text: str, sender: str) -> tuple[str, int, str] | None`; `build_candidate(message: IrcMessage, bot: str, pack_number: int, filename: str) -> Candidate`; `candidate_matches_query(candidate: Candidate, query: Query) -> bool`; `build_candidate_groups(query: Query, candidates: Sequence[Candidate], owned_books: Sequence[OwnedBook]) -> list[CandidateGroup]`; `ChannelSearchState(channel: ChannelConfig)` with properties `detected_bot: str | None`, `channel: ChannelConfig` and methods `command_for(query: str) -> str`, `parse(message: IrcMessage) -> Candidate | None`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_search.py
from bookarr.config import ChannelConfig
from bookarr.events import IrcMessage
from bookarr.library import OwnedBook
from bookarr.search import (
    Candidate,
    ChannelSearchState,
    Query,
    build_candidate_groups,
    candidate_matches_query,
    default_parse_result,
)


def msg(text, sender="searchbot", network="undernet", channel="#Bookz"):
    return IrcMessage(network=network, sender=sender, target=channel, text=text)


def test_default_parse_result_variants():
    assert default_parse_result("#101 Author - Book.epub", "bot") == ("bot", 101, "Author - Book.epub")
    assert default_parse_result("pack 42 Title.mobi", "bot") == ("bot", 42, "Title.mobi")
    assert default_parse_result("xdcc send #7 'Some Title.pdf'", "bot") == ("bot", 7, "Some Title.pdf")
    assert default_parse_result("#5 Book.epub (2MB)", "bot") == ("bot", 5, "Book.epub")
    assert default_parse_result("no marker Book.epub", "bot") is None
    assert default_parse_result("#10 Book.txt", "bot") is None


def test_channel_state_custom_pattern_and_auto_detect():
    custom = ChannelSearchState(
        ChannelConfig(
            "#Bookz",
            "undernet",
            search_command="@find {query}",
            result_pattern=r"\[(?P<pack>\d+)\] (?P<filename>.+\.epub) by (?P<bot>\S+)",
        )
    )
    assert custom.command_for("Tolkien") == "@find Tolkien"
    cand = custom.parse(msg("[12] Author - Title.epub by bota"))
    assert cand == Candidate("undernet", "#Bookz", "bota", 12, "Author - Title.epub", "Title", "Author")
    assert custom.parse(msg("garbage")) is None

    auto = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_command=""))
    assert auto.command_for("Tolkien") == "@search Tolkien"
    first = auto.parse(msg("xdcc #5 First.epub", sender="botx"))
    assert first is not None and auto.detected_bot == "botx"
    assert auto.parse(msg("xdcc #6 Second.epub", sender="boty")) is None
    restricted = ChannelSearchState(ChannelConfig("#Bookz", "undernet", search_bot="realbot"))
    assert restricted.parse(msg("xdcc #9 Nope.epub", sender="other")) is None


def test_candidate_query_matching_and_groups():
    a = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.epub", "Title", "Author")
    b = Candidate("irchighway", "#ebooks", "bot2", 1, "Author - Title.epub", "Title", "Author")
    unknown = Candidate("undernet", "#Bookz", "bot3", 2, "Title.epub", "Title", None)
    other = Candidate("undernet", "#Bookz", "bot4", 3, "Other - Title.epub", "Title", "Other")
    assert candidate_matches_query(a, Query("author", " AUTHOR "))
    assert candidate_matches_query(unknown, Query("author", "Anyone"))
    assert not candidate_matches_query(other, Query("author", "Author"))
    assert candidate_matches_query(a, Query("title", "title"))
    assert not candidate_matches_query(unknown, Query("title", "Other"))
    owned = [OwnedBook("/lib/x.epub", "Title", "Author", ".epub")]
    groups = build_candidate_groups(Query("title", "Title"), [a, b, a, unknown], [])
    assert len(groups) == 1 and groups[0].title_key == "title"
    assert [c.network for c in groups[0].candidates] == ["undernet", "irchighway", "undernet"]
    assert build_candidate_groups(Query("title", "Title"), [a], owned) == []
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_search.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.search'`.

- [ ] **Step 3: Implement `search.py`**

`default_parse_result(text, sender)`: find pack marker with case-insensitive regex `(?:(?:xdcc\s+(?:send\s+)?|pack\s+)#?|#)(?P<pack>\d{1,6})\b`; if none return `None`; remove that match span from the text; strip leading separators `[\s:'"|\-–—]+`; find filename with `(?P<filename>.+?\.(?:epub|mobi|azw|azw3|pdf))\b` case-insensitive; strip trailing quote/whitespace; return `(sender, int(pack), filename)` or `None` when empty/no match. `ChannelSearchState`: compile custom `result_pattern`; `command_for` replaces `{query}` in `channel.search_command or DEFAULT_SEARCH_COMMAND`; `parse`: ignore when `channel.search_bot` set and sender differs; with custom pattern match `message.text` using named groups `pack`, `filename`, optional `bot` defaulting to message sender; without pattern call `default_parse_result`; build candidate; when `channel.search_command == ""` apply auto-detect: first candidate stores `detected_bot`, later candidates need `candidate.bot == detected_bot`. `build_candidate`: `author, title = split_filename_stem(strip_supported_extension(filename))`. `candidate_matches_query`: author query matches when candidate normalized author equals query author or author is `None`; title query requires normalized title equal. `build_candidate_groups`: filter by `candidate_matches_query`, drop candidates where `is_owned(candidate.title, candidate.author, owned_books)`, preserve arrival order, group by `normalize_text(candidate.title)`, dedupe candidates per group by `(network, channel, bot, pack_number)`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_search.py -v`
Expected: PASS.

---

### Task 9: XDCC request formatting and DCC downloader

**Files:**
- Create: `src/bookarr/xdcc.py`, `tests/unit/test_xdcc.py`

**Interfaces:**
- Consumes: `sanitize_filename` from Task 3.
- Produces: `XdccError`; `DccOffer(filename: str, host: str, port: int, size: int)`; `parse_dcc_send(text: str) -> DccOffer | None`; `format_pack_request(pack_number: int) -> str`; `download_offer(offer: DccOffer, destination_dir: Path, *, idle_timeout: float, connect_timeout: float = 30.0) -> Path`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_xdcc.py
import socket
import threading

import pytest

from bookarr.xdcc import DccOffer, XdccError, download_offer, format_pack_request, parse_dcc_send


def test_parse_dcc_send_and_pack_request():
    assert parse_dcc_send("\x01DCC SEND Author - Book.epub 2130706433 5000 5\x01") == DccOffer(
        "Author - Book.epub", "127.0.0.1", 5000, 5
    )
    assert parse_dcc_send("DCC SEND Book.epub 10.0.0.2 6000 12") == DccOffer("Book.epub", "10.0.0.2", 6000, 12)
    assert parse_dcc_send("DCC SEND bad") is None
    assert parse_dcc_send("\x01DCC SEND Book.epub notanip 6000 12\x01") is None
    assert format_pack_request(101) == "xdcc send #101"


def serve_once(payload: bytes, received_acks: list):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def run():
        conn, _ = server.accept()
        with conn:
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            conn.settimeout(2.0)
            try:
                while True:
                    ack = conn.recv(4)
                    if not ack:
                        break
                    received_acks.append(ack)
            except socket.timeout:
                pass
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return port, thread


def test_download_offer_success_and_cleanup(tmp_path):
    acks = []
    payload = b"hello-ebook"
    port, thread = serve_once(payload, acks)
    offer = DccOffer("Author - Title.epub", "127.0.0.1", port, len(payload))
    path = download_offer(offer, tmp_path, idle_timeout=1.0)
    thread.join(2.0)
    assert path.read_bytes() == payload
    assert path.name.startswith(".") and path.name.endswith("-Author - Title.epub.part")
    assert acks


def test_download_offer_size_mismatch_and_refused(tmp_path):
    port, thread = serve_once(b"short", [])
    offer = DccOffer("Book.epub", "127.0.0.1", port, 20)
    with pytest.raises(XdccError):
        download_offer(offer, tmp_path, idle_timeout=1.0)
    thread.join(2.0)
    assert list(tmp_path.iterdir()) == []
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    dead_port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(XdccError):
        download_offer(
            DccOffer("Book.epub", "127.0.0.1", dead_port, 1), tmp_path, idle_timeout=0.2, connect_timeout=0.2
        )
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_xdcc.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.xdcc'`.

- [ ] **Step 3: Implement `xdcc.py`**

`parse_dcc_send`: strip whitespace and `\x01`, split tokens; require leading `DCC SEND` (case-insensitive) and three trailing tokens (ip, port, size) after at least one filename token; filename joins the middle tokens and strips surrounding quotes; all-digit ip decodes via `socket.inet_ntoa(struct.pack(">I", int(ip)))`, otherwise validate with `socket.inet_aton`; validate `1 <= port <= 65535` and `size >= 0`; return `None` on any failure. `format_pack_request` returns `f"xdcc send #{pack_number}"`. `download_offer`: sanitize filename, create destination directory, create temp path `destination_dir / f".{uuid4().hex}-{sanitized}.part"`, connect via `socket.create_connection((offer.host, offer.port), timeout=connect_timeout)`, settimeout `idle_timeout`, write received chunks, send `struct.pack(">I", total)` ACK after each chunk, abort on timeout/`OSError`/total > `offer.size`/final total != `offer.size` by closing, unlinking temp and raising `XdccError`; on success close and return the temp path.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_xdcc.py -v`
Expected: PASS.

---

### Task 10: Runner placement and single-candidate download

**Files:**
- Create: `src/bookarr/runner.py`, `tests/fakes.py`, `tests/unit/test_runner_download.py`

**Interfaces:**
- Consumes: `AppConfig` (Task 2), normalize helpers (Task 3), `read_metadata` (Task 4), `PackRepository`/`PackSpec` (Task 5), `RequestPacer`/`RequestClass` (Task 6), `IrcGateway`/`IrcMessage`/`ChannelKick` (Task 7), `Candidate` (Task 8), `DccOffer`/`download_offer`/`parse_dcc_send`/`format_pack_request` (Task 9).
- Produces: `RunSummary(queries, candidates, downloaded, skipped_owned, failed_packs, failed_channels, unavailable_networks)` with `.had_failures -> bool`; `PackResult(success: bool, destination_path: Path | None = None, error: str | None = None)`; `Downloader = Callable[[DccOffer, Path, float], Path]`; `MetadataReader = Callable[[Path], tuple[str | None, str | None]]`; `resolve_destination(*, mode: Literal["search", "backlog"], author: str | None, title: str, extension: str, output_dir: Path, author_dir: Path | None = None) -> Path`; `download_candidate(candidate: Candidate, *, config: AppConfig, irc: IrcGateway, repository: PackRepository, pacer: RequestPacer, destination_dir: Path, mode: Literal["search", "backlog"], author_dir: Path | None = None, downloader: Downloader = download_offer, metadata_reader: MetadataReader = read_metadata, sleeper: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> PackResult`.

- [ ] **Step 1: Write failing tests plus shared fake**

```python
# tests/fakes.py
from collections import deque
from collections.abc import Callable

from bookarr.events import IrcEvent


class FakeIrcGateway:
    def __init__(self, channels: list[tuple[str, str]], script: Callable[[str, str, str], None] | None = None):
        self.channels = list(channels)
        self.sent: list[tuple[str, str, str]] = []
        self.events: deque[IrcEvent] = deque()
        self.script = script
        self.closed = False

    def connect_all(self) -> None:
        pass

    def available_channels(self) -> list[tuple[str, str]]:
        return list(self.channels)

    def send_message(self, network: str, target: str, text: str) -> None:
        self.sent.append((network, target, text))
        if self.script is not None:
            self.script(network, target, text)

    def get_event(self, timeout: float | None = None) -> IrcEvent | None:
        return self.events.popleft() if self.events else None

    def close(self) -> None:
        self.closed = True
```

```python
# tests/unit/test_runner_download.py
from dataclasses import replace
from pathlib import Path

from bookarr.config import load_config
from bookarr.db import PackRepository, PackSpec
from bookarr.events import IrcMessage
from bookarr.queue import RequestPacer
from bookarr.runner import PackResult, download_candidate, resolve_destination
from bookarr.search import Candidate
from bookarr.xdcc import DccOffer
from tests.fakes import FakeIrcGateway


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleeper(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def candidate(**overrides):
    values = dict(
        network="undernet",
        channel="#Bookz",
        bot="bot1",
        pack_number=101,
        filename="Author - Title.epub",
        title="Title",
        author="Author",
    )
    values.update(overrides)
    return Candidate(**values)


def make_env(tmp_path):
    cfg = load_config(None, project_root=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    ft = FakeTime()
    pacer = RequestPacer(cfg.wait, clock=ft.clock, sleeper=ft.sleeper)
    return cfg, irc, repo, pacer, ft


def test_resolve_destination():
    out = Path("/out")
    assert (
        resolve_destination(mode="search", author="Author", title="Title: 1", extension=".epub", output_dir=out)
        == out / "Author - Title_ 1.epub"
    )
    assert (
        resolve_destination(mode="search", author=None, title="Title", extension="epub", output_dir=out)
        == out / "Unknown Author - Title.epub"
    )
    assert resolve_destination(
        mode="backlog", author=None, title="Title", extension=".epub", output_dir=out, author_dir=Path("/lib/Author")
    ) == Path("/lib/Author/Title.epub")


def test_download_candidate_success_metadata_naming(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "\x01DCC SEND raw.epub 2130706433 5000 4\x01")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Meta Author", "Meta Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result == PackResult(True, tmp_path / "downloads" / "Meta Author - Meta Title.epub")
    assert result.destination_path.read_bytes() == b"data"
    assert repo.is_completed(network="undernet", channel="#Bookz", bot="bot1", pack_number=101)
    assert irc.sent == [("undernet", "bot1", "xdcc send #101")]


def test_download_candidate_existing_destination_is_not_overwritten(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND x.epub 127.0.0.1 5000 4")
    )
    dest_dir = tmp_path / "downloads"
    dest_dir.mkdir()
    existing = dest_dir / "Meta Author - Meta Title.epub"
    existing.write_bytes(b"original")

    def fake_download(offer, dest, idle):
        p = dest / ".tmp.part"
        p.write_bytes(b"new")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=dest_dir,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Meta Author", "Meta Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and existing.read_bytes() == b"original"
    assert not any(p.suffix == ".part" for p in dest_dir.iterdir())


def test_download_candidate_retries_with_backoff_then_fails(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    cfg = replace(cfg, wait=replace(cfg.wait, download_seconds=1, dcc_offer_seconds=0.5))
    irc.script = lambda n, t, text: None
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=lambda o, d, i: Path("unused"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert not result.success and result.error is not None
    assert len(irc.sent) == 4
    assert ft.sleeps.count(10.0) == 1 and ft.sleeps.count(20.0) == 1 and ft.sleeps.count(40.0) == 1


def test_download_candidate_skips_completed_pack(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", "bot1", 101, "Author - Title.epub", "Author", "Title"))
    repo.mark_completed(rec.id, tmp_path / "done.epub")
    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path,
        mode="search",
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.success and result.destination_path == tmp_path / "done.epub" and irc.sent == []
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_runner_download.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.runner'`.

- [ ] **Step 3: Implement placement and `download_candidate`**

`RunSummary` mutable dataclass with default-zero int fields `queries`, `candidates`, `downloaded`, `skipped_owned`, `failed_packs`, `failed_channels`, `unavailable_networks` and property `had_failures` = any of failed_packs, failed_channels, unavailable_networks. `PackResult` frozen dataclass. `resolve_destination`: `ext = extension if extension.startswith(".") else f".{extension}"` then lowercase; search mode returns `output_dir / (sanitize_filename(f"{author or 'Unknown Author'} - {title}") + ext)`; backlog mode requires `author_dir` (raise `ValueError` if `None`) and returns `author_dir / (sanitize_filename(title) + ext)`.

`download_candidate`: `record = repo.get_or_create(PackSpec(...))`; if `record.status == "completed"` return `PackResult(True, Path(record.destination_path))`. Loop `for attempt in range(config.retry.pack_retries + 1)`: `pacer.acquire(RequestClass.DOWNLOAD)`; `repo.mark_downloading(record.id)`; `irc.send_message(candidate.network, candidate.bot, format_pack_request(candidate.pack_number))`; wait for DCC offer until `deadline = clock() + config.wait.dcc_offer_seconds`: call `irc.get_event(timeout=max(0.0, deadline - clock()))`; `None` ends the wait; accept `IrcMessage` with matching `network` and `sender == candidate.bot` whose `parse_dcc_send(text)` is not `None` (ignore other events/messages); if no offer set error `"no DCC offer received"`. With an offer: call `downloader(offer, destination_dir, config.wait.dcc_idle_seconds)`; compute `meta_author, meta_title` from `metadata_reader(temp)` catching exceptions to `(None, None)`; prefer non-empty metadata values over `candidate.author`/`candidate.title`; extension from `Path(offer.filename).suffix.lower() or Path(candidate.filename).suffix.lower()`; `destination = resolve_destination(mode=mode, author=author, title=title, extension=extension, output_dir=destination_dir, author_dir=author_dir)`; if destination exists log and `temp.unlink(missing_ok=True)`, else `destination.parent.mkdir(parents=True, exist_ok=True)` and `temp.replace(destination)`; `repo.mark_completed(record.id, destination)`; return `PackResult(True, destination)`. On any failure exception: `repo.mark_failed(record.id, str(exc))`; if `attempt < config.retry.pack_retries` call `sleeper(config.retry.pack_backoff_seconds * 2 ** attempt)`; keep the error and continue; after the loop return `PackResult(False, None, last_error)`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_runner_download.py -v`
Expected: PASS.

---

### Task 11: Runner search and backlog orchestration

**Files:**
- Modify: `src/bookarr/runner.py` (add `run_search`, `run_backlog`)
- Create: `tests/unit/test_runner_runs.py`

**Interfaces:**
- Consumes: Task 10 interfaces plus `scan_library`/`is_owned` (Task 4), `ChannelSearchState`, `Query`, `build_candidate_groups` (Task 8).
- Produces: `run_search(config: AppConfig, queries: Sequence[Query], *, irc: IrcGateway, repository: PackRepository, downloader: Downloader = download_offer, metadata_reader: MetadataReader = read_metadata, clock: Callable[[], float] = time.monotonic, sleeper: Callable[[float], None] = time.sleep) -> RunSummary`; `run_backlog(config: AppConfig, library_paths: Sequence[Path], *, irc: IrcGateway, repository: PackRepository, downloader: Downloader = download_offer, metadata_reader: MetadataReader = read_metadata, clock: Callable[[], float] = time.monotonic, sleeper: Callable[[float], None] = time.sleep) -> RunSummary`.

- [ ] **Step 1: Write failing orchestration tests**

```python
# tests/unit/test_runner_runs.py
from pathlib import Path

from bookarr.config import load_config
from bookarr.db import PackRepository
from bookarr.events import IrcMessage
from bookarr.runner import run_backlog, run_search
from bookarr.search import Query
from tests.fakes import FakeIrcGateway

YAML = """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
"""


class FakeTime:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleeper(self, seconds):
        self.now += seconds


def make_config(tmp_path):
    (tmp_path / "configs").mkdir(exist_ok=True)
    (tmp_path / "configs" / "bookarr.yaml").write_text(YAML, encoding="utf-8")
    return load_config(None, project_root=tmp_path)


def test_run_search_downloads_candidate_and_summary(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1 and summary.downloaded == 1 and not summary.had_failures
    assert (cfg.search.output_dir / "Author - Title.epub").exists()
    assert irc.closed
    assert ("undernet", "#Bookz", "@search Title") in irc.sent
    assert ("undernet", "searchbot", "xdcc send #101") in irc.sent


def test_run_search_skips_owned_and_serial_falls_back(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    (cfg.search.output_dir / "Author - Owned.epub").write_text("x", encoding="utf-8")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Owned.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #103 Author - Missing.epub"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #104 Author - Missing.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "searchbot", target, "no dcc here"))
        elif text == "xdcc send #104":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if "Owned" in path.name else ("Author", "Missing")

    summary = run_search(
        cfg,
        [Query("author", "Author")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [t for _, _, t in irc.sent if t.startswith("xdcc")]
    assert "xdcc send #102" not in requested
    assert "xdcc send #103" in requested and "xdcc send #104" in requested
    assert requested.count("xdcc send #104") == 1
    assert summary.skipped_owned == 1
    assert summary.downloaded == 1 and summary.failed_packs == 1 and summary.had_failures


def test_run_backlog_writes_into_existing_author_folder(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Meta Author", "Meta Title")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.queries == 1 and summary.downloaded == 1
    assert (library / "Author" / "Meta Title.epub").read_bytes() == b"data"
    assert irc.available_channels() == [("undernet", "#Bookz")]
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_runner_runs.py -v`
Expected: FAIL with `ImportError: cannot import name 'run_search' from 'bookarr.runner'`.

- [ ] **Step 3: Implement `run_search` and `run_backlog`**

Internal helpers: `_collect_candidates(config, query, irc, pacer, states, clock)` loops `for network, channel_name in irc.available_channels()`; find matching `ChannelConfig`; state = `states.setdefault((network, channel_name), ChannelSearchState(channel_cfg))`; `pacer.acquire(RequestClass.SEARCH)`; `irc.send_message(network, channel_cfg.search_bot or channel_cfg.name, state.command_for(query.value))`; deadline = `clock() + config.wait.search_reply_seconds`; while `clock() < deadline`: call `irc.get_event(timeout=max(0.0, deadline - clock()))`; `None` breaks; for `IrcMessage` with `event.network == network` call `state.parse(event)` and collect non-`None` candidates; ignore `ChannelKick` events. `_execute_groups(config, groups, irc, repository, pacer, clock, sleeper, downloader, metadata_reader, destination_dir, mode, author_dir, summary)` loops groups then candidates: skip candidates where `repository.is_completed(...)`; call `download_candidate(...)`; on `result.success` increment `summary.downloaded` and break to next group; else increment `summary.failed_packs` and try next candidate (serial fallback).

`run_search`: `repository.initialize()`; `owned_books = scan_library(config.search.output_dir, metadata_reader=metadata_reader).books`; `pacer = RequestPacer(config.wait, clock=clock, sleeper=sleeper)`; `states: dict[tuple[str, str], ChannelSearchState] = {}`; `irc.connect_all()` inside try/finally `irc.close()`; for each query increment `summary.queries`; collect candidates; add to `summary.candidates`; count `summary.skipped_owned += sum(1 for c in candidates if is_owned(c.title, c.author, owned_books))`; groups = `build_candidate_groups(query, candidates, owned_books)`; `_execute_groups(..., destination_dir=config.search.output_dir, mode="search", author_dir=None)`; after loop compute configured channel pairs `{(c.network, c.name) for c in config.irc.channels}` minus `set(irc.available_channels())` into `summary.failed_channels`, and count configured networks referenced by channels with no available channel into `summary.unavailable_networks` before closing.

`run_backlog`: `repository.initialize()`; scan each library path into `indexes`; `pacer`; `states`; `irc.connect_all()` then in try/finally close; for each `(library_path, index)` and each `author in index.authors`: increment `queries`; query = `Query("author", author)`; collect candidates across available channels; build groups against `index.books`; compute `author_dir = index.author_folders.get(normalize_text(author), library_path / sanitize_filename(author))`; `_execute_groups` with `destination_dir=author_dir`, `mode="backlog"`, `author_dir=author_dir`. Update `skipped_owned`, candidates and failure counts the same way as `run_search`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_runner_runs.py -v`
Expected: PASS.

---

### Task 12: APScheduler backlog daemon

**Files:**
- Create: `src/bookarr/scheduler.py`, `tests/unit/test_scheduler.py`

**Interfaces:**
- Consumes: `validate_cron` from Task 2 where CLI validates input; APScheduler 3.x.
- Produces: `build_backlog_scheduler(cron_expression: str, job: Callable[[], None]) -> BlockingScheduler`; `run_scheduled_backlog(cron_expression: str, job: Callable[[], None]) -> None`.

- [ ] **Step 1: Write failing tests**

```python
# tests/unit/test_scheduler.py
from bookarr.scheduler import build_backlog_scheduler, run_scheduled_backlog


def test_build_backlog_scheduler_creates_cron_job():
    scheduler = build_backlog_scheduler("0 4 * * *", lambda: None)
    jobs = scheduler.get_jobs()
    assert len(jobs) == 1
    trigger_text = str(jobs[0].trigger)
    assert "hour='4'" in trigger_text and "minute='0'" in trigger_text


def test_run_scheduled_backlog_starts_blocking_scheduler(monkeypatch):
    events = []

    class FakeScheduler:
        def start(self):
            events.append("started")

    def fake_build(cron, job):
        events.append((cron, callable(job)))
        return FakeScheduler()

    monkeypatch.setattr("bookarr.scheduler.build_backlog_scheduler", fake_build)
    run_scheduled_backlog("0 4 * * *", lambda: None)
    assert events == [("0 4 * * *", True), "started"]
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_scheduler.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'bookarr.scheduler'`.

- [ ] **Step 3: Implement `scheduler.py`**

Create `BlockingScheduler()`, call `scheduler.add_job(job, CronTrigger.from_crontab(cron_expression))` using `from apscheduler.schedulers.blocking import BlockingScheduler` and `from apscheduler.triggers.cron import CronTrigger`, return scheduler. `run_scheduled_backlog` calls `build_backlog_scheduler(cron_expression, job).start()`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_scheduler.py -v`
Expected: PASS.

---

### Task 13: Click CLI wiring and README usage

**Files:**
- Modify: `src/bookarr/cli.py`, `README.md`
- Create: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: `load_config`, `ConfigOverrides`, `parse_csv_list`, `validate_cron`, `Query`, `run_search`, `run_backlog`, `PackRepository`, `IrcConnectionManager`, `run_scheduled_backlog`, `get_project_root`, `create_logger`.
- Produces: click group `cli` with subcommands `search` and `backlog`; module-level names `cli`, `CliContext`; module-level imported callables `run_search`, `run_backlog`, `run_scheduled_backlog` (so tests can monkeypatch them).

- [ ] **Step 1: Write failing CLI tests**

```python
# tests/unit/test_cli.py
from click.testing import CliRunner

from bookarr.cli import cli
from bookarr.runner import RunSummary


def base_opts(tmp_path):
    return ["--database-path", str(tmp_path / "d.db"), "--log-path", str(tmp_path / "l.log")]


def test_help_and_input_errors(tmp_path):
    runner = CliRunner()
    assert runner.invoke(cli, ["--help"]).exit_code == 0
    result = runner.invoke(cli, base_opts(tmp_path) + ["search"])
    assert result.exit_code == 1 and "author" in result.output.lower()
    result = runner.invoke(cli, base_opts(tmp_path) + ["search", "--author", "a,,b"])
    assert result.exit_code == 1
    result = runner.invoke(cli, ["--config", str(tmp_path / "nope.yaml"), "search", "--title", "T"])
    assert result.exit_code == 1
    result = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(tmp_path / "missing")])
    assert result.exit_code == 1


def test_search_wires_queries_config_and_exit_codes(tmp_path, monkeypatch):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["config"] = config
        captured["queries"] = queries
        return RunSummary(queries=len(queries), downloaded=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    (tmp_path / "configs").mkdir()
    config_file = tmp_path / "configs" / "bookarr.yaml"
    config_file.write_text("wait:\n  search_seconds: 4\n", encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "--config",
            str(config_file),
            *base_opts(tmp_path),
            "--search-wait",
            "2",
            "search",
            "--author",
            "A, B",
            "--title",
            "T",
            "--output-dir",
            str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 0
    assert captured["config"].wait.search_seconds == 2.0
    assert captured["config"].search.output_dir == (tmp_path / "out").resolve()
    assert [(q.kind, q.value) for q in captured["queries"]] == [("author", "A"), ("author", "B"), ("title", "T")]
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: RunSummary(failed_packs=1))
    failed = runner.invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert failed.exit_code == 2


def test_backlog_one_shot_and_schedule(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    captured = {}

    def fake_run_backlog(config, library_paths, *, irc, repository):
        captured["paths"] = list(library_paths)
        return RunSummary(queries=1, downloaded=1)

    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    runner = CliRunner()
    result = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", f"{lib},{lib}"])
    assert result.exit_code == 0 and captured["paths"] == [lib, lib]
    scheduled = {}
    monkeypatch.setattr(
        "bookarr.cli.run_scheduled_backlog", lambda cron, job: scheduled.update(cron=cron, job=callable(job))
    )
    result = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(lib), "--schedule", "0 4 * * *"])
    assert result.exit_code == 0 and scheduled["cron"] == "0 4 * * *" and scheduled["job"]
    bad = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(lib), "--schedule", "bad cron"])
    assert bad.exit_code == 1
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_cli.py -v`
Expected: FAIL (CLI still has no subcommands).

- [ ] **Step 3: Implement `cli.py` and update README**

Define `@dataclass class CliContext: config: AppConfig`. Click group `cli` with `@click.version_option(version=_VERSION, prog_name="Bookarr")` and options: `--config` (`click.Path(dir_okay=False, path_type=Path)`, default None), `--database-path`, `--log-level` (`click.Choice(["DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR"], case_sensitive=False)`, default None), `--log-path`, `--search-wait` (float), `--download-wait` (float), `--pack-retries` (int), `--join-retries` (int), `--servers`, `--channels`. Callback builds `ConfigOverrides`, calls `load_config(config_path, project_root=get_project_root(), overrides=overrides)` catching `ConfigError` -> `click.echo(str(exc), err=True); raise click.exceptions.Exit(1)`; creates logger with `"<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>"`, `config.logging.level`, `str(config.logging.path)`; sets `ctx.obj = CliContext(config=config)`.

`search` command options: `--author` (default `""`), `--title` (default `""`), `--output-dir` (`click.Path(file_okay=False, path_type=Path)`, default None). Parse non-empty values with `parse_csv_list` catching `ConfigError` -> echo error, `Exit(1)`; if both lists empty echo `"at least one of --author or --title is required"`, `Exit(1)`. Queries: author entries then title entries as `Query`. If output dir given, `replace(config, search=replace(config.search, output_dir=output_dir.resolve()))`. Create `PackRepository(config.database.path)`; call `run_search(config, queries, irc=IrcConnectionManager(config.irc, config.retry), repository=repo)` in try/finally `repo.close()`; log summary counts; if `summary.had_failures` `raise click.exceptions.Exit(2)` else return.

`backlog` command options: `--library` required str, `--schedule` default None. Parse library CSV catching `ConfigError` -> echo error, `Exit(1)`; every path must `exists()` and `is_dir()` else echo error, `Exit(1)`. If `--schedule` given: `validate_cron(schedule)` catching `ConfigError` -> echo error, `Exit(1)`; define `job()` closure that creates repository/manager, logs summary and catches `Exception` via `logger.exception`, then call `run_scheduled_backlog(schedule, job)` and return. One-shot: create repository, call `run_backlog(config, library_paths, irc=IrcConnectionManager(config.irc, config.retry), repository=repo)` in try/finally close; log summary; `Exit(2)` if `had_failures`.

Update README `## Usage` and `## Options` with concrete examples: `bookarr search --author "Tolkien, Herbert" --title "Dune"`, `bookarr backlog --library "/books/scifi,/books/fantasy"`, `bookarr backlog --library "/books/scifi" --schedule "0 4 * * *"`, `--config configs/bookarr.yaml`, and the defaults (Undernet `#Bookz`, IRCHighWay `#ebooks`, 10-second waits, no NickServ).

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/unit/test_cli.py -v`
Expected: PASS.

---

### Task 14: Integration flows and full quality gate

**Files:**
- Create: `tests/integration/test_search_flow.py`, `tests/integration/test_backlog_flow.py`

**Interfaces:**
- Consumes: `run_search`, `run_backlog` (Task 11), `FakeIrcGateway` (Task 10), `download_offer` (Task 9), `load_config`, `PackRepository`.

- [ ] **Step 1: Write integration tests using the real DCC downloader against local socket servers**

```python
# tests/integration/test_search_flow.py
import socket
import threading

import pytest

from bookarr.config import load_config
from bookarr.db import PackRepository
from bookarr.events import IrcMessage
from bookarr.runner import run_search
from bookarr.search import Query
from tests.fakes import FakeIrcGateway

pytestmark = pytest.mark.integration

YAML = """wait:
  search_seconds: 1
  download_seconds: 1
  search_reply_seconds: 1
  dcc_offer_seconds: 1
  dcc_idle_seconds: 1
irc:
  channels:
    - name: "#Bookz"
      network: undernet
"""


class FakeTime:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleeper(self, seconds):
        self.now += seconds


def test_search_mode_downloads_via_dcc_socket(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(YAML, encoding="utf-8")
    cfg = load_config(None, project_root=tmp_path)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    payload = b"fake-ebook"

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(
                IrcMessage(network, "searchbot", target, f"DCC SEND raw.epub 127.0.0.1 {port} {len(payload)}")
            )

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()
    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1 and not summary.had_failures
    assert (cfg.search.output_dir / "Author - Title.epub").read_bytes() == payload
    assert not list(cfg.search.output_dir.glob("*.part"))
```

`tests/integration/test_backlog_flow.py`: same YAML helper; library `Author/Existing.epub` with corrupt bytes; fake gateway replies to `@search Author` with `xdcc #102 Author - Missing.epub` and to `xdcc send #102` with a DCC SEND served by a local socket server sending `b"new-book"`; `metadata_reader` returns `("Author", "Existing")` for `Existing.epub` and `("Author", "Missing")` otherwise; `run_backlog(cfg, [library], ...)` downloads; assert `library/Author/Missing.epub == b"new-book"`, `Existing.epub` unchanged, and a second `run_backlog` call with the same fake gateway sends no `xdcc send` messages (owned scan skips the newly downloaded book); clean up by using a fresh repo? The same repo sees completed pack too; to prove owned scan use a new database path/config copy or clear DB; assert via gateway `sent` filtered for "xdcc send".

- [ ] **Step 2: Run integration tests**

Run: `uv run pytest tests/integration -v`
Expected: PASS.

- [ ] **Step 3: Run the project quality gates**

Run sequentially:
- `uv run ruff check --fix . && uv run ruff format .` -> no remaining errors.
- `uv run mypy .` -> `Success: no issues found`.
- `uv run pytest -v` -> all tests pass with coverage >= 95% (pyproject addopts enforces `--cov-fail-under=95`).
- `uv run pre-commit run --all-files` -> all hooks pass.
Expected: every command exits 0.

---

## Self-Review

- **Spec coverage:** template rename/deps/README (Tasks 1, 13); config defaults/merge/CLI overrides and resolution (Task 2); normalization/ownership (Tasks 3, 4); metadata parsers (`ebookmeta`/`mobi`/`pypdf`), filename fallback layouts, per-library independence (Tasks 4, 11); DB schema/history/queue/reset/reopen (Task 5); pacing and serialized requests (Tasks 6, 10, 11); channel search commands, reply parsing defaults/custom, auto-detect fallback (Task 8); kick/ban backoff and channel abandonment/network failure (Task 7); XDCC request and DCC send/size/idle/cleanup (Task 9); retries, destination layout, existing-file collision, completed-pack skip, candidate selection and serial fallback, search output scan, backlog author folders (Tasks 10, 11); APScheduler `--schedule` daemon with no startup pass (Task 12); CLI options, exit codes 0/1/2, validation (Task 13); testing strategy and no-live-IRC integration tests (Task 14); 95% coverage gate (Task 14).
- **Step scan:** each task has concrete signatures, exact default values and test assertions; no `TBD`, `TODO`, or placeholder steps.
- **Type consistency:** shared names are identical across tasks (`AppConfig`, `ChannelConfig`, `IrcMessage`, `ChannelKick`, `IrcGateway`, `Candidate`, `PackSpec`, `PackRepository`, `RequestPacer`, `RequestClass`, `DccOffer`, `OwnedBook`, `Query`, `LibraryIndex`, `run_search`, `run_backlog`, `RunSummary`, `PackResult`).
- **Review Focus:** each of the five listed failure classes has an owning test: corrupt metadata (Task 4), kick/ban abandonment (Task 7), stalled/oversized DCC (Tasks 9, 10), destination collision/duplicate selection (Tasks 10, 11), invalid CLI/config input (Tasks 2, 13).
- **Proportion:** plan specifies signatures, exact values, and tests; no full function bodies for straightforward logic.
