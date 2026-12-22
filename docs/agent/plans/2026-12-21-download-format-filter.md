# Download Format Filter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use sub-agents (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Only download search candidates whose file extension is in an ordered format allow-list, defaulting to epub only, overridable by `download.formats` in YAML and a global `--format` CLI option.

**Architecture:** `config.py` gains a `DownloadConfig` with a validated `formats` tuple and a `ConfigOverrides.formats` CLI override; `normalize.py` extracts a candidate's format and `search.py` filters candidates and extends candidate grouping with format-list ordering; `runner.py` calls the filter in both search and backlog modes after the existing summary counters. The existing `SUPPORTED_EXTENSIONS` set stays the single source of valid formats.

**Tech Stack:** Python 3.12, `uv`, PyYAML, click, loguru, pytest, pytest-cov, ruff, mypy.

**Spec:** `docs/agent/specs/2026-12-21-download-format-filter-design.md`

## Global Constraints

- Python `>=3.12`; run all commands with `uv run ...`; no new dependencies.
- Use glossary terms `Format list` and `Allowed format` in names, docstrings and comments; do not use their `_Avoid_` words.
- Format list default is `[epub]`; valid values are `epub`, `mobi`, `azw`, `azw3`, `pdf` only.
- Canonical stored form is the lowercase dotted extension (`".epub"`), matching `SUPPORTED_EXTENSIONS` in `src/bookarr/normalize.py:8`.
- Unknown value error text: `<name> must be one of: azw, azw3, epub, mobi, pdf`; empty list error names the key; empty/malformed CLI value error is exactly `--format must be a non-empty comma-separated list of formats`.
- Strict filter, no cross-format fallback; both search and backlog modes; `summary.candidates` and `summary.skipped_owned` still count all parsed candidates.
- Ordering inside a title group: reliability class, then format-list position, then arrival order.
- Owned-book matching, library scanning, candidate parser regexes and metadata reading are unchanged.
- Preserve existing patterns: frozen dataclasses in `config.py`, `ConfigError` for config errors, type hints, docstrings on public functions/classes, ASCII comments, 120-column limit, pytest `unit` marker, 95% coverage gate.
- No commit steps; the chain commits in `finalising`.

**Implementation deviation from the spec, decided from the code:** `normalise_format` and
`normalise_formats` live in `src/bookarr/config.py`, not `normalize.py`. They raise `ConfigError`
(owned by `config.py`, like `validate_nick`), and `config.py` would import `normalize.py` while
`normalize.py` imported `config.py` back, creating a circular import. `normalize.py` only gains
`candidate_format`, which needs no `ConfigError`. Tests referenced as `test_runner.py` in the spec
live in `tests/unit/test_runner_runs.py`.

## Review Focus

- A candidate filename with an uppercase extension (e.g. `Author - Title.EPUB`) must still pass the filter and rank correctly; comparison must be case-insensitive.
- A candidate filename with no extension or a dotfile name (e.g. `Author - Title` or `.epub`) yields an empty or missing suffix and must be dropped, not raise.
- `download.formats` given as a scalar string, `null`, or a list containing non-string values (int, bool) must raise `ConfigError` naming `download.formats`, not crash or coerce.
- A format value containing control characters or only whitespace/`"."` must raise `ConfigError`, not produce an empty extension.
- `allowed_formats` entry whose order contains casing/duplicates, and a candidate extension absent from `allowed_formats`, must not raise `KeyError` when grouping (absent extension ranks as index 0).

---

### Task 1: Candidate format helper, format filter and format ordering

**Files:**
- Modify: `src/bookarr/normalize.py` (add `candidate_format`, `from pathlib import Path`)
- Modify: `src/bookarr/search.py` (`filter_allowed_formats`, `build_candidate_groups` keyword)
- Test: `tests/unit/test_normalize.py`
- Test: `tests/unit/test_search.py`

**Interfaces:**
- Consumes: `Candidate` dataclass in `src/bookarr/search.py` (fields `network, channel, bot, pack_number, filename, title, author`, plus `request`, `request_target`); `Query`, `CandidateGroup`; `logger` (loguru) already imported in `search.py`; `SUPPORTED_EXTENSIONS` in `normalize.py`.
- Produces:
  - `candidate_format(filename: str) -> str` in `bookarr.normalize` — lowercase dotted suffix such as `".epub"`, `""` when no suffix.
  - `filter_allowed_formats(candidates: Sequence[Candidate], formats: Sequence[str]) -> list[Candidate]` in `bookarr.search` — keeps input order, drops non-allowed, DEBUG log per drop.
  - `build_candidate_groups(query: Query, candidates: Sequence[Candidate], owned_books: Sequence[OwnedBook], *, user_scores: Mapping[tuple[str, str], int] | None = None, allowed_formats: Sequence[str] | None = None) -> list[CandidateGroup]`.

- [ ] **Step 1: Write the failing tests for `candidate_format`**

Add to `tests/unit/test_normalize.py` (import `candidate_format` alongside the existing `bookarr.normalize` imports):

```python
def test_candidate_format_returns_lowercase_dotted_suffix():
    assert candidate_format("Author - Title.EPUB") == ".epub"
    assert candidate_format("Author - Title.mobi") == ".mobi"
    assert candidate_format("Author - Title") == ""
    assert candidate_format(".epub") == ""
    assert candidate_format("Author - Title.epub.txt") == ".txt"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/unit/test_normalize.py::test_candidate_format_returns_lowercase_dotted_suffix -v`
Expected: FAIL with `ImportError: cannot import name 'candidate_format'`.

- [ ] **Step 3: Implement `candidate_format` in `src/bookarr/normalize.py`**

Add `from pathlib import Path` and:

```python
def candidate_format(filename: str) -> str:
    """Return the lowercase dotted extension of a candidate filename."""
    return Path(filename).suffix.lower()
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `uv run pytest tests/unit/test_normalize.py::test_candidate_format_returns_lowercase_dotted_suffix -v`
Expected: PASS.

- [ ] **Step 5: Write the failing tests for the format filter**

Add to `tests/unit/test_search.py` (import `filter_allowed_formats` from `bookarr.search`; `logger` is already imported):

```python
def test_filter_allowed_formats_keeps_allowed_in_input_order():
    epub = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.EPUB", "Title", "Author")
    mobi = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.mobi", "Title", "Author")
    pdf = Candidate("undernet", "#Bookz", "bot3", 3, "Author - Title.pdf", "Title", "Author")
    assert filter_allowed_formats([mobi, epub, pdf], (".epub", ".mobi")) == [mobi, epub]
    assert filter_allowed_formats([], (".epub",)) == []


def test_filter_allowed_formats_drops_extensionless_candidate():
    bare = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title", "Title", "Author")
    assert filter_allowed_formats([bare], (".epub",)) == []


def test_filter_allowed_formats_logs_dropped_candidate_at_debug():
    mobi = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.mobi", "Title", "Author")
    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="DEBUG")
    try:
        assert filter_allowed_formats([mobi], (".epub",)) == []
    finally:
        logger.remove(handler_id)
    assert any("Title.mobi" in line and "mobi" in line and "bot2" in line for line in logged)
```

- [ ] **Step 6: Run the tests to verify they fail**

Run: `uv run pytest tests/unit/test_search.py -k filter_allowed_formats -v`
Expected: FAIL with `ImportError: cannot import name 'filter_allowed_formats'`.

- [ ] **Step 7: Implement `filter_allowed_formats` in `src/bookarr/search.py`**

Import `candidate_format` from `bookarr.normalize`. Implementation rule: build
`allowed = {fmt.lower() for fmt in formats}`; for each candidate compute
`extension = candidate_format(candidate.filename)`; keep when `extension in allowed`, otherwise log
one `logger.debug` line containing the bot, the filename and the extension (for example
`"dropping candidate with non-allowed format: bot={} filename={!r} format={!r}"`). Return a list in
input order.

- [ ] **Step 8: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_search.py -k filter_allowed_formats -v`
Expected: PASS.

- [ ] **Step 9: Write the failing tests for format ordering in `build_candidate_groups`**

Add to `tests/unit/test_search.py`:

```python
def test_build_candidate_groups_orders_format_list_after_reliability_class():
    good_mobi = Candidate("undernet", "#Bookz", "goodbot", 1, "Author - Title.mobi", "Title", "Author")
    good_epub = Candidate("undernet", "#Bookz", "goodbot2", 2, "Author - Title.epub", "Title", "Author")
    bad_epub = Candidate("undernet", "#Bookz", "badbot", 3, "Author - Title.epub", "Title", "Author")
    scores = {("undernet", "goodbot"): 2, ("undernet", "goodbot2"): 1, ("undernet", "badbot"): -2}
    groups = build_candidate_groups(
        Query("title", "Title"),
        [good_mobi, bad_epub, good_epub],
        [],
        user_scores=scores,
        allowed_formats=(".epub", ".mobi"),
    )
    assert [c.bot for c in groups[0].candidates] == ["goodbot2", "goodbot", "badbot"]


def test_build_candidate_groups_format_order_keeps_arrival_within_same_format():
    first = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.epub", "Title", "Author")
    second = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.epub", "Title", "Author")
    mobi = Candidate("undernet", "#Bookz", "bot3", 3, "Author - Title.mobi", "Title", "Author")
    groups = build_candidate_groups(
        Query("title", "Title"), [mobi, first, second], [], allowed_formats=(".epub", ".mobi")
    )
    assert [c.bot for c in groups[0].candidates] == ["bot1", "bot2", "bot3"]


def test_build_candidate_groups_unlisted_format_uses_index_zero():
    pdf = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.pdf", "Title", "Author")
    mobi = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.mobi", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [pdf, mobi], [], allowed_formats=(".mobi",))
    assert [c.bot for c in groups[0].candidates] == ["bot1", "bot2"]


def test_build_candidate_groups_without_allowed_formats_keeps_arrival_order():
    mobi = Candidate("undernet", "#Bookz", "bot1", 1, "Author - Title.mobi", "Title", "Author")
    epub = Candidate("undernet", "#Bookz", "bot2", 2, "Author - Title.epub", "Title", "Author")
    groups = build_candidate_groups(Query("title", "Title"), [mobi, epub], [])
    assert [c.bot for c in groups[0].candidates] == ["bot1", "bot2"]
```

- [ ] **Step 10: Run the tests to verify they fail**

Run: `uv run pytest tests/unit/test_search.py -k build_candidate_groups -v`
Expected: the new tests FAIL with `TypeError: build_candidate_groups() got an unexpected keyword argument 'allowed_formats'`; existing grouping tests PASS.

- [ ] **Step 11: Implement the `allowed_formats` keyword in `build_candidate_groups`**

Add keyword `allowed_formats: Sequence[str] | None = None`. Build
`format_order = {fmt.lower(): index for index, fmt in enumerate(allowed_formats or ())}` once. Make
`class_key` return a tuple: the existing reliability class (`0` good, `1` neutral, `2` bad, or `0`
when `user_scores is None`) followed by `format_order.get(candidate_format(candidate.filename), 0)`
(for example `return (klass, format_order.get(candidate_format(candidate.filename), 0))`). Keep
`sorted(items, key=class_key)` so equal keys preserve arrival order. Update the docstring to
describe format-list ordering after reliability class.

- [ ] **Step 12: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_search.py tests/unit/test_normalize.py -v`
Expected: PASS, including all pre-existing tests.

---

### Task 2: `download.formats` configuration and `ConfigOverrides.formats`

**Files:**
- Modify: `src/bookarr/config.py` (`_DEFAULTS`, `DownloadConfig`, `SearchConfig` neighbour, `AppConfig`, `ConfigOverrides`, `_parse_download`, `_parse_config`, `_override_download`, `_apply_overrides`)
- Test: `tests/unit/test_config.py`

**Interfaces:**
- Consumes: `SUPPORTED_EXTENSIONS` from `bookarr.normalize` (add import); existing helpers `_as_mapping`, `_check_keys`, `reject_controls`, `parse_csv_list`, `replace` from `dataclasses`; `candidate_format` not needed here.
- Produces:
  - `DownloadConfig` frozen dataclass in `bookarr.config` with `formats: tuple[str, ...] = (".epub",)`.
  - `AppConfig.download: DownloadConfig` (placed after `search`).
  - `ConfigOverrides.formats: str | None = None`.
  - `normalise_format(value: Any, name: str) -> str` in `bookarr.config` — returns lowercase dotted extension; raises `ConfigError`.
  - `normalise_formats(values: Sequence[Any], name: str) -> tuple[str, ...]` in `bookarr.config` — validates list type, non-empty, each entry via `normalise_format`, dedupes keeping first, preserves order.
  - `_parse_download(value: Any) -> DownloadConfig` and `_override_download(cfg: AppConfig, overrides: ConfigOverrides) -> DownloadConfig`.

- [ ] **Step 1: Write the failing tests for default, normalisation and round-trip**

Add to `tests/unit/test_config.py`:

```python
def test_download_formats_defaults_to_epub(tmp_path):
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.download.formats == (".epub",)


def test_download_formats_normalises_and_dedupes_preserving_order(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        "download:\n  formats:\n    - EPUB\n    - .mobi\n    - epub\n    - azw3\n    - mobi\n",
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.download.formats == (".epub", ".mobi", ".azw3")
```

- [ ] **Step 2: Write the failing tests for rejected values**

```python
@pytest.mark.parametrize(
    "yaml_text",
    [
        "download:\n  formats: epub\n",
        "download:\n  formats: []\n",
        "download:\n  formats:\n    - ''\n",
        "download:\n  formats:\n    - '   '\n",
        "download:\n  formats:\n    - .\n",
        "download:\n  formats:\n    - txt\n",
        "download:\n  formats:\n    - 5\n",
        "download:\n  formats:\n    - true\n",
        'download:\n  formats:\n    - "ep\\nub"\n',
        "download:\n  formats: null\n",
        "download:\n  extra: 1\n",
        "download: epub\n",
    ],
)
def test_download_formats_rejects_invalid_values(tmp_path, yaml_text):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(yaml_text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(None, project_root=tmp_path)


def test_download_formats_unknown_value_lists_allowed(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text("download:\n  formats:\n    - txt\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="download.formats must be one of: azw, azw3, epub, mobi, pdf"):
        load_config(None, project_root=tmp_path)


def test_format_override_replaces_config_list(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text("download:\n  formats:\n    - mobi\n", encoding="utf-8")
    cfg = load_config(None, project_root=tmp_path, overrides=ConfigOverrides(formats="epub,azw3"))
    assert cfg.download.formats == (".epub", ".azw3")


@pytest.mark.parametrize("bad", ["", "   ", "epub,,mobi", "epub,", ",epub"])
def test_format_override_malformed_reports_format_option(tmp_path, bad):
    with pytest.raises(ConfigError, match="^--format must be a non-empty comma-separated list of formats$"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(formats=bad))


def test_format_override_unknown_value_names_option(tmp_path):
    with pytest.raises(ConfigError, match=r"--format must be one of: azw, azw3, epub, mobi, pdf"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(formats="epub,txt"))
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/unit/test_config.py -k "download_formats or format_override" -v`
Expected: FAIL with `AttributeError: 'AppConfig' object has no attribute 'download'` and
`TypeError: ConfigOverrides.__init__() got an unexpected keyword argument 'formats'`.

- [ ] **Step 4: Implement the config layer in `src/bookarr/config.py`**

Implementation rules:

- `_DEFAULTS` gains `"download": {"formats": ["epub"]}` placed immediately after `"search"`, so
  generated YAML key order becomes `irc, search, download, wait, retry, logging, database`.
- `DownloadConfig` frozen dataclass with `formats: tuple[str, ...] = (".epub",)`; `AppConfig` gains
  `download: DownloadConfig` after `search`; `ConfigOverrides` gains `formats: str | None = None`.
- `normalise_format(value, name)`: non-string raises `ConfigError(f"{name} must be a string")`;
  reject control characters via `reject_controls(value, name)`; `text = value.strip().lower()`;
  strip one leading `"."`; empty text raises `ConfigError(f"{name} must not be empty")`; build
  `extension = f".{text}"`; if not in `SUPPORTED_EXTENSIONS`, raise
  `ConfigError(f"{name} must be one of: azw, azw3, epub, mobi, pdf")` (derive the list from
  `sorted(ext.lstrip(".") for ext in SUPPORTED_EXTENSIONS)` rather than hardcoding); return
  `extension`.
- `normalise_formats(values, name)`: not a `list`/`tuple` raises
  `ConfigError(f"{name} must be a list of formats")`; empty raises
  `ConfigError(f"{name} must not be empty")`; normalise each entry with `normalise_format`, append
  to the result when not already present, return the tuple.
- `_parse_download(value)`: `section = _as_mapping(value, "download")`;
  `_check_keys(section, {"formats"}, "download")`;
  `raw = section.get("formats", _DEFAULTS["download"]["formats"])`;
  return `DownloadConfig(formats=normalise_formats(raw, "download.formats"))`.
- `_parse_config`: add `"download"` to the `_check_keys` root set and
  `download=_parse_download(merged.get("download"))`.
- `_override_download(cfg, overrides)`: return `cfg.download` when `overrides.formats is None`;
  otherwise `parse_csv_list(overrides.formats)` inside `try/except ConfigError`, re-raising
  `ConfigError("--format must be a non-empty comma-separated list of formats") from exc`, then
  `replace(cfg.download, formats=normalise_formats(entries, "--format"))`.
- `_apply_overrides`: add `download=_override_download(cfg, overrides)`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_config.py -k "download_formats or format_override" -v`
Expected: PASS.

- [ ] **Step 6: Update the generated-config defaults test**

In `tests/unit/test_config.py::test_ensure_default_config_writes_full_plain_defaults`, change the
root key assertion to
`assert list(raw) == ["irc", "search", "download", "wait", "retry", "logging", "database"]` and add
`assert raw["download"] == {"formats": ["epub"]}`.

- [ ] **Step 7: Run the full config test file**

Run: `uv run pytest tests/unit/test_config.py -v`
Expected: PASS with the updated generated-config test.

---

### Task 3: Global `--format` CLI option and README entry

**Files:**
- Modify: `src/bookarr/cli.py` (group option, `cli` signature, `ConfigOverrides` call)
- Modify: `README.md` (Options list)
- Test: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: `ConfigOverrides(formats=...)` from Task 2; `RunSummary`, `base_opts`, `isolated_project_root` fixture and `CliRunner` already in `tests/unit/test_cli.py`.
- Produces: global option `--format` (click param name `formats`) on the `cli` group, help text `Comma-separated allowed download formats (overrides download.formats; default epub).`

- [ ] **Step 1: Write the failing CLI tests**

Add to `tests/unit/test_cli.py`:

```python
def test_format_option_overrides_config_and_help_lists_it(tmp_path, monkeypatch):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["config"] = config
        return RunSummary(queries=len(queries), downloaded=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    configs = tmp_path / "project" / "configs"
    configs.mkdir(parents=True)
    (configs / "bookarr.yaml").write_text("download:\n  formats:\n    - mobi\n", encoding="utf-8")
    runner = CliRunner()
    assert "--format" in runner.invoke(cli, ["--help"]).output
    result = runner.invoke(cli, base_opts(tmp_path) + ["--format", "epub,azw3", "search", "--title", "T"])
    assert result.exit_code == 0
    assert captured["config"].download.formats == (".epub", ".azw3")


def test_format_option_rejects_empty_and_unknown_values(tmp_path):
    runner = CliRunner()
    for bad in ["", "epub,,mobi", "txt"]:
        result = runner.invoke(cli, base_opts(tmp_path) + ["--format", bad, "search", "--title", "T"])
        assert result.exit_code == 1
        assert "--format" in result.output
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/unit/test_cli.py -k format_option -v`
Expected: FAIL — `--help` output lacks `--format` and the option is reported as no such option.

- [ ] **Step 3: Implement the CLI option in `src/bookarr/cli.py`**

Add to the `cli` group decorators:
`@click.option("--format", "formats", default=None, help="Comma-separated allowed download formats (overrides download.formats; default epub).")`.
Add parameter `formats: str | None` to `cli(...)` and pass `formats=formats` in the
`ConfigOverrides(...)` call.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_cli.py -k format_option -v`
Expected: PASS.

- [ ] **Step 5: Update the README Options list**

Add to the `## Options` bullet list in `README.md`, after the `--nick` bullet:
`- \`--format <list>\`: Comma-separated allowed download formats overriding \`download.formats\` (default \`epub\`); rejects unknown extensions.`

- [ ] **Step 6: Run the CLI test file**

Run: `uv run pytest tests/unit/test_cli.py -v`
Expected: PASS, including pre-existing CLI tests.

---

### Task 4: Filter and format ordering wired into search and backlog runs

**Files:**
- Modify: `src/bookarr/runner.py` (`run_search`, `_process_backlog_author`, import `filter_allowed_formats`)
- Test: `tests/unit/test_runner_runs.py`

**Interfaces:**
- Consumes: `config.download.formats` from Task 2; `filter_allowed_formats(candidates, formats)` and `build_candidate_groups(..., allowed_formats=...)` from Task 1; `make_config`, `FakeIrcGateway`, `FakeTime`, `PackRepository`, `run_search`, `run_backlog` already in `tests/unit/test_runner_runs.py`.
- Produces: no new public functions — both modes filter after the existing counter updates and pass the format list to candidate grouping.

- [ ] **Step 1: Write the failing search-mode test**

Add to `tests/unit/test_runner_runs.py` (same fixture helpers as `test_run_search_downloads_candidate_and_summary`):

```python
def test_run_search_drops_non_allowed_formats_but_counts_all_candidates(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.mobi"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Title.EPUB"))
        elif text == "xdcc send #102":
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
    assert summary.candidates == 2 and summary.downloaded == 1
    assert ("undernet", "searchbot", "xdcc send #101") not in irc.sent
    assert ("undernet", "searchbot", "xdcc send #102") in irc.sent


def test_run_search_owned_book_in_other_format_still_skips(tmp_path):
    cfg = make_config(tmp_path)
    cfg.search.output_dir.mkdir(parents=True, exist_ok=True)
    (cfg.search.output_dir / "Author - Owned.mobi").write_text("x", encoding="utf-8")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Owned.epub"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    summary = run_search(
        cfg,
        [Query("author", "Author")],
        irc=irc,
        repository=repo,
        downloader=lambda offer, dest, idle: dest,
        metadata_reader=lambda p: ("Author", "Owned"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.skipped_owned == 1 and summary.downloaded == 0
    assert ("undernet", "searchbot", "xdcc send #101") not in irc.sent
```

- [ ] **Step 2: Write the failing backlog-mode test**

```python
def test_run_backlog_drops_non_allowed_formats_and_respects_format_order(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Title.mobi"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #102 Author - Title.azw3"))
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #103 Author - Title.epub"))
        elif text == "xdcc send #103":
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
    assert summary.candidates == 3 and summary.downloaded == 1
    assert ("undernet", "searchbot", "xdcc send #101") not in irc.sent
    assert (library / "Author" / "Meta Title.epub").read_bytes() == b"data"
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/unit/test_runner_runs.py -k "non_allowed_formats or other_format_still_skips" -v`
Expected: FAIL — the mobi pack is requested and `summary.downloaded` is 2 in the search test, and
the mobi request appears in `irc.sent` in the backlog test.

- [ ] **Step 4: Wire the filter into `src/bookarr/runner.py`**

Import `filter_allowed_formats` from `bookarr.search`. In both `run_search` and
`_process_backlog_author`, immediately after the existing `summary.skipped_owned += ...` line and
before computing `scores`, insert
`candidates = filter_allowed_formats(candidates, config.download.formats)`; then pass
`allowed_formats=config.download.formats` to the existing `build_candidate_groups(...)` call.
Leave the counter lines above unchanged.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_runner_runs.py -k "non_allowed_formats or other_format_still_skips" -v`
Expected: PASS.

- [ ] **Step 6: Run the full unit suite and static gates**

Run: `uv run ruff check --fix . && uv run ruff format . && uv run mypy . && uv run pytest -v --cov=bookarr --cov-fail-under=95`
Expected: ruff and format clean, mypy clean, all tests PASS with coverage at or above 95%.
