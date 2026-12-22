# Search Results Storage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use sub-agents (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Save every downloaded search results archive plus a parsed JSON candidate listing into a configurable `search.results_dir` (default `searches` under the project root, overridable by global `--results-dir`), in both search and backlog modes.

**Architecture:** `SearchConfig` gains a `results_dir: Path` resolved by the existing `_resolve_path`; a new global `--results-dir` populates `ConfigOverrides.results_dir` handled by `_override_search`. In `runner.py`, `_load_search_results_archive` downloads into the existing temporary directory as today, copies the finished archive into the results directory with a timestamp/network/channel/offer-filename basename, parses it as today, then writes the `.parsed.json` listing beside the raw file. Save failures log warnings and never abort the search.

**Tech Stack:** Python 3.12, `uv`, PyYAML, click, pytest, pytest-cov, ruff, mypy, stdlib `json`/`datetime`.

**Spec:** `docs/agent/specs/2026-12-22-search-results-storage-design.md`

## Global Constraints

- Python `>=3.12`; run all commands with `uv run ...`; no new dependencies.
- Do not change `search.output_dir`, `search --output-dir`, candidate parsing/filtering/ordering, summary counters, or database schema.
- Config key `search.results_dir`, path string, default `searches`; relative paths resolve against the project root; `~` expanded; invalid values raise `ConfigError` naming `search.results_dir`.
- Global CLI option `--results-dir <path>`; override error messages name `results_dir`; help text exactly `Directory for saved search results files (overrides search.results_dir; default searches).`
- Filenames: `<UTC stamp YYYYMMDDTHHMMSSZ>-<sanitised network>-<sanitised channel>-<sanitised offer filename>` for the raw archive; parsed listing is the raw basename with its final suffix replaced by `.parsed.json`; overwrite existing files; combined basename capped at 255 bytes keeping the offer suffix.
- JSON listing: UTF-8, `indent=2`, `ensure_ascii=False`, trailing newline; keys `query`, `query_kind`, `network`, `channel`, `timestamp` (`YYYY-MM-DDTHH:MM:SSZ`), `source_filename`, `candidates` (each with `network`, `channel`, `bot`, `pack_number`, `filename`, `title`, `author`); every parsed candidate before owned-book and format filtering.
- All save failures (`mkdir`, raw write, JSON write) catch `OSError`, log a warning, and continue; parse failure keeps the raw archive and writes no JSON.
- Preserve existing patterns: frozen dataclasses in `config.py`, `ConfigError` for config errors, type hints, docstrings on public functions/classes, ASCII comments, 120-column limit, pytest `unit` marker, 95% coverage gate.
- No commit steps; the chain commits in `finalising`.

## Review Focus

- Offer filename containing path separators or `?` (`searchbot_results_for_../evil?.txt`): the saved pair must land directly inside `search.results_dir` with a sanitised basename, never outside it.
- Results directory unusable (exists as a regular file) or the parsed-listing path unwritable: a warning is logged and the parsed candidates still download.
- Parse/extraction failure after a successful transfer: the raw archive is saved, no `.parsed.json` is written, and `summary.failed_searches` increments.
- Same-name existing files in the results directory: both raw and parsed files are overwritten, not suffixed or skipped.
- Very long offer filename pushing the combined basename past 255 bytes: the offer stem is truncated, the `.txt`/`.zip` suffix is kept, and the file is written.

---

### Task 1: `search.results_dir` configuration and global `--results-dir` CLI option

**Files:**

- Modify: `src/bookarr/config.py` (`_DEFAULTS`, `SearchConfig`, `ConfigOverrides`, `_parse_search`, new `_override_search`, `_apply_overrides`)
- Modify: `src/bookarr/cli.py` (global `cli` options, `ConfigOverrides` construction)
- Test: `tests/unit/test_config.py`
- Test: `tests/unit/test_cli.py`

**Interfaces:**

- Consumes: existing `_resolve_path(value, name, project_root) -> Path`, `ConfigOverrides`, `SearchConfig`.
- Produces: `SearchConfig(output_dir: Path, results_dir: Path, prioritize_good_users: bool = True)`; `ConfigOverrides.results_dir: str | None = None`; `_override_search(cfg: AppConfig, overrides: ConfigOverrides, project_root: Path) -> SearchConfig`.

- [ ] **Step 1: Update existing config tests and add failing tests in `tests/unit/test_config.py`**

In `test_defaults_match_spec` add after the `output_dir` assertion:

```python
    assert cfg.search.results_dir == tmp_path / "searches"
```

In `test_ensure_default_config_writes_full_plain_defaults` change the search assertion to:

```python
    assert raw["search"] == {"output_dir": "downloads", "results_dir": "searches", "prioritize_good_users": True}
```

Append these tests:

```python
def test_search_results_dir_relative_absolute_and_tilde(tmp_path, monkeypatch):
    (tmp_path / "configs").mkdir()
    config_file = tmp_path / "configs" / "bookarr.yaml"
    config_file.write_text("search:\n  results_dir: out/results\n", encoding="utf-8")
    assert load_config(None, project_root=tmp_path).search.results_dir == tmp_path / "out" / "results"
    absolute = tmp_path / "abs"
    config_file.write_text(f"search:\n  results_dir: {absolute}\n", encoding="utf-8")
    assert load_config(None, project_root=tmp_path).search.results_dir == absolute
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config_file.write_text("search:\n  results_dir: ~/saved\n", encoding="utf-8")
    assert load_config(None, project_root=tmp_path).search.results_dir == tmp_path / "home" / "saved"


@pytest.mark.parametrize("bad", ["", "   ", "5", "true", "null", '"a\\nb"'])
def test_search_results_dir_rejects_invalid_values(tmp_path, bad):
    path = tmp_path / "bad.yaml"
    path.write_text(f"search:\n  results_dir: {bad}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="search.results_dir"):
        load_config(str(path), project_root=tmp_path)


def test_results_dir_override_replaces_only_results_dir(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        "search:\n  output_dir: books\n  results_dir: yamlresults\n", encoding="utf-8"
    )
    cfg = load_config(None, project_root=tmp_path, overrides=ConfigOverrides(results_dir="cliresults"))
    assert cfg.search.results_dir == tmp_path / "cliresults"
    assert cfg.search.output_dir == tmp_path / "books"
    with pytest.raises(ConfigError, match="results_dir"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(results_dir=""))
```

- [ ] **Step 2: Run the config tests to verify they fail**

Run: `uv run pytest tests/unit/test_config.py -q`
Expected: FAIL — `SearchConfig` has no `results_dir` / `ConfigOverrides` rejects `results_dir` / generated `raw["search"]` lacks `results_dir`.

- [ ] **Step 3: Implement the config changes in `src/bookarr/config.py`**

- `_DEFAULTS["search"] = {"output_dir": "downloads", "results_dir": "searches", "prioritize_good_users": True}`.
- `SearchConfig` fields in order: `output_dir: Path`, `results_dir: Path`, `prioritize_good_users: bool = True`.
- `ConfigOverrides` gains `results_dir: str | None = None` (place next to `nick`/`formats`).
- `_parse_search`: allowed keys `{"output_dir", "results_dir", "prioritize_good_users"}`; resolve with `results_dir = _resolve_path(section.get("results_dir"), "search.results_dir", project_root)`; return `SearchConfig(output_dir=output_dir, results_dir=results_dir, prioritize_good_users=prioritize)`.
- New `_override_search(cfg: AppConfig, overrides: ConfigOverrides, project_root: Path) -> SearchConfig`:

```python
def _override_search(cfg: AppConfig, overrides: ConfigOverrides, project_root: Path) -> SearchConfig:
    if overrides.results_dir is None:
        return cfg.search
    return replace(cfg.search, results_dir=_resolve_path(overrides.results_dir, "results_dir", project_root))
```

- `_apply_overrides` passes `search=_override_search(cfg, overrides, project_root)`.

- [ ] **Step 4: Run the config tests to verify they pass**

Run: `uv run pytest tests/unit/test_config.py -q`
Expected: PASS.

- [ ] **Step 5: Write failing CLI tests in `tests/unit/test_cli.py`**

Append:

```python
def test_results_dir_cli_option_reaches_config_for_both_modes(tmp_path, monkeypatch, isolated_project_root):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["search"] = config.search.results_dir
        return RunSummary()

    def fake_run_backlog(config, library_paths, *, irc, repository):
        captured["backlog"] = config.search.results_dir
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    runner = CliRunner()
    result = runner.invoke(cli, base_opts(tmp_path) + ["--results-dir", "saved", "search", "--title", "T"])
    assert result.exit_code == 0 and captured["search"] == isolated_project_root / "saved"
    lib = tmp_path / "lib"
    lib.mkdir()
    result = runner.invoke(
        cli, base_opts(tmp_path) + ["--results-dir", str(tmp_path / "r"), "backlog", "--library", str(lib)]
    )
    assert result.exit_code == 0 and captured["backlog"] == tmp_path / "r"


def test_results_dir_cli_option_validation_and_help(tmp_path):
    runner = CliRunner()
    assert "--results-dir" in runner.invoke(cli, ["--help"]).output
    result = runner.invoke(cli, base_opts(tmp_path) + ["--results-dir", "", "search", "--title", "T"])
    assert result.exit_code == 1 and "results_dir" in result.output
    result = runner.invoke(cli, base_opts(tmp_path) + ["--results-dir", "bad\npath", "search", "--title", "T"])
    assert result.exit_code == 1 and "results_dir" in result.output
```

- [ ] **Step 6: Run the CLI tests to verify they fail**

Run: `uv run pytest tests/unit/test_cli.py -q -k results_dir`
Expected: FAIL — no such option `--results-dir`.

- [ ] **Step 7: Implement the CLI option in `src/bookarr/cli.py`**

- Add to the `cli` group options (after `--nick`):

```python
@click.option(
    "--results-dir",
    default=None,
    help="Directory for saved search results files (overrides search.results_dir; default searches).",
)
```

- Add `results_dir: str | None` parameter to `cli(...)` after `nick` and pass `results_dir=results_dir` into `ConfigOverrides(...)`.
- No subcommand options and no change to `_search_config` / `_resolve_output_dir`.

- [ ] **Step 8: Run the CLI tests to verify they pass**

Run: `uv run pytest tests/unit/test_cli.py -q`
Expected: PASS.

- [ ] **Step 9: Static checks for Task 1**

Run: `uv run ruff check --fix . && uv run ruff format . && uv run mypy .`
Expected: ruff clean, mypy clean (35 files).

---

### Task 2: Save raw archive and parsed JSON listing in the runner

**Files:**

- Modify: `src/bookarr/runner.py` (imports, new helpers `_utc_now`, `_saved_archive_name`, `_save_search_archive`, `_write_parsed_results`; thread `query` through `_collect_search_archive` and `_load_search_results_archive`)
- Test: `tests/unit/test_runner_runs.py`

**Interfaces:**

- Consumes: `config.search.results_dir` from Task 1; existing `sanitize_filename(value: str, *, max_bytes: int = 255) -> str`, `Query(kind, value)`, `DccOffer.filename`, `Candidate(network, channel, bot, pack_number, filename, title, author, ...)`, `download_offer(...)`.
- Produces: `_load_search_results_archive(offer: DccOffer, config: AppConfig, channel_cfg: ChannelConfig, query: Query, timeout_seconds: float) -> list[Candidate]`; `_collect_search_archive(channel_cfg: ChannelConfig, event: IrcMessage, offer: DccOffer, config: AppConfig, query: Query, summary: RunSummary, timeout_seconds: float) -> list[Candidate] | None`; `_utc_now() -> datetime`; `_saved_archive_name(offer_filename: str, network: str, channel: str, now: datetime) -> str`; `_save_search_archive(config: AppConfig, channel_cfg: ChannelConfig, offer: DccOffer, archive_path: Path, now: datetime) -> Path | None`; `_write_parsed_results(raw_path: Path, query: Query, channel_cfg: ChannelConfig, offer: DccOffer, candidates: Sequence[Candidate], now: datetime) -> None`.

- [ ] **Step 1: Add test imports and helper, and write failing tests in `tests/unit/test_runner_runs.py`**

Add at the top of the file: `import json`, `import re`, and `from datetime import UTC, datetime`. Add a module-level fixed clock helper:

```python
FIXED_NOW = datetime(2026, 12, 22, 15, 25, 4, tzinfo=UTC)


def freeze_runner_time(monkeypatch):
    monkeypatch.setattr("bookarr.runner._utc_now", lambda: FIXED_NOW)
```

In the existing `test_run_search_downloads_candidate_and_summary` append:

```python
    assert not cfg.search.results_dir.exists()
```

Append these tests:

```python
def test_run_search_saves_raw_archive_and_parsed_listing(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])
    raw_text = b"!Bsk J K Rowling - The Ickabog.epub\n"

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_bytes(raw_text)
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search the ickabog":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "the ickabog" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    "DCC SEND SearchBot_results_for_the ickabog.txt 2130706433 5000 4",
                )
            )
        elif text == "!Bsk J K Rowling - The Ickabog.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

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
        [Query("title", "the ickabog")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("J K Rowling", "The Ickabog"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.candidates == 1 and summary.downloaded == 1
    assert (cfg.search.output_dir / "J K Rowling - The Ickabog.epub").is_file()
    raw = cfg.search.results_dir / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_the ickabog.txt"
    assert raw.read_bytes() == raw_text
    parsed = raw.with_suffix(".parsed.json")
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert payload["query"] == "the ickabog"
    assert payload["query_kind"] == "title"
    assert payload["network"] == "undernet"
    assert payload["channel"] == "#Bookz"
    assert payload["timestamp"] == "2026-12-22T15:25:04Z"
    assert payload["source_filename"] == "SearchBot_results_for_the ickabog.txt"
    assert len(payload["candidates"]) == 1
    candidate = payload["candidates"][0]
    assert candidate["network"] == "undernet"
    assert candidate["channel"] == "#Bookz"
    assert candidate["bot"] == "Bsk"
    assert isinstance(candidate["pack_number"], int) and candidate["pack_number"] > 0
    assert candidate["filename"] == "J K Rowling - The Ickabog.epub"
    assert candidate["title"] == "The Ickabog"
    assert candidate["author"] == "J K Rowling"
    assert set(candidate) == {"network", "channel", "bot", "pack_number", "filename", "title", "author"}
    assert parsed.read_text(encoding="utf-8").endswith("\n")


def test_run_backlog_saves_results_archive_with_author_query(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Backlog Book.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Author" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Author.txt 2130706433 5000 4"
                )
            )
        elif text == "!Bsk Author - Backlog Book.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"bookdata")
        return path

    def read_meta(path):
        if path.name == "Owned.epub":
            return ("Author", "Owned")
        return ("Author", "Backlog Book")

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
    assert summary.downloaded == 1
    parsed = cfg.search.results_dir / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Author.parsed.json"
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert payload["query"] == "Author" and payload["query_kind"] == "author"
    assert payload["candidates"][0]["filename"] == "Author - Backlog Book.epub"


def test_run_search_parsed_listing_keeps_filtered_out_candidates(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.mobi\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.candidates == 1 and summary.downloaded == 0
    parsed = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.parsed.json"
    payload = json.loads(parsed.read_text(encoding="utf-8"))
    assert [c["filename"] for c in payload["candidates"]] == ["Author - Title.mobi"]


def test_run_search_overwrites_existing_results_files(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    results = tmp_path / "searches"
    results.mkdir()
    raw = results / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt"
    parsed = raw.with_suffix(".parsed.json")
    raw.write_text("old", encoding="utf-8")
    parsed.write_text("old", encoding="utf-8")

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt")
    assert summary.downloaded == 1
    assert raw.read_text(encoding="utf-8") == "!Bsk Author - Title.epub\n"
    assert json.loads(parsed.read_text(encoding="utf-8"))["query"] == "Title"


def test_run_search_keeps_raw_archive_without_listing_on_parse_failure(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.zip"
        path.write_bytes(b"not a zip")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "SearchBot_results_for_Title.txt.zip")
    assert summary.failed_searches == 1
    raw = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.txt.zip"
    assert raw.read_bytes() == b"not a zip"
    assert not raw.with_suffix(".parsed.json").exists()


def test_run_search_sanitises_unsafe_offer_filename_into_results_dir(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, "searchbot_results_for_../evil?.txt")
    assert summary.failed_searches == 0
    saved = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-evil_.txt"
    assert saved.is_file()
    assert [p.name for p in (tmp_path / "searches").iterdir() if p.is_file()] == [
        saved.name,
        "20261222T152504Z-undernet-#Bookz-evil_.parsed.json",
    ]
    assert not (tmp_path / "evil").exists() and not (tmp_path / "evil_.txt").exists()


def test_run_search_truncates_long_offer_filename_keeping_suffix(tmp_path, monkeypatch):
    freeze_runner_time(monkeypatch)
    long_name = "SearchBot_results_for_" + "A" * 300 + ".txt"

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    summary = _run_archive_case(tmp_path, monkeypatch, fake_download_offer, long_name)
    assert summary.failed_searches == 0
    saved = list((tmp_path / "searches").glob("20261222T152504Z-undernet-#Bookz-*.txt"))
    assert len(saved) == 1
    assert len(saved[0].name.encode("utf-8")) <= 255
    assert saved[0].name.endswith(".txt")
    assert saved[0].with_suffix(".parsed.json").is_file()


def test_run_search_warns_and_continues_when_results_dir_unusable(tmp_path, monkeypatch):
    from loguru import logger

    freeze_runner_time(monkeypatch)
    cfg = make_config(tmp_path, extra="search:\n  results_dir: blocked\n")
    (tmp_path / "blocked").write_text("not a directory", encoding="utf-8")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
                )
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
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
    finally:
        logger.remove(handler_id)
    assert summary.downloaded == 1
    assert any("cannot save search results archive" in line.lower() for line in logged)


def test_run_search_warns_when_parsed_listing_write_fails(tmp_path, monkeypatch):
    from loguru import logger

    freeze_runner_time(monkeypatch)
    parsed = tmp_path / "searches" / "20261222T152504Z-undernet-#Bookz-SearchBot_results_for_Title.parsed.json"
    parsed.mkdir(parents=True)
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def fake_download_offer(offer, dest, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "results.txt"
        path.write_text("!Bsk Author - Title.epub\n", encoding="utf-8")
        return path

    monkeypatch.setattr("bookarr.runner.download_offer", fake_download_offer)

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(
                IrcMessage(
                    network,
                    "SearchOok",
                    "bookarr",
                    '<<SearchBot>> Your search for "Title" has been accepted. Searching...',
                )
            )
            irc.events.append(
                IrcMessage(
                    network, "SearchOok", "bookarr", "DCC SEND SearchBot_results_for_Title.txt 2130706433 5000 4"
                )
            )
        elif text == "!Bsk Author - Title.epub":
            irc.events.append(IrcMessage(network, "Bsk", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / ".part.tmp"
        path.write_bytes(b"data")
        return path

    logged: list[str] = []
    handler_id = logger.add(lambda m: logged.append(str(m)), level="WARNING")
    try:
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
    finally:
        logger.remove(handler_id)
    assert summary.downloaded == 1
    assert any("cannot write parsed search results" in line.lower() for line in logged)
```

- [ ] **Step 2: Run the new runner tests to verify they fail**

Run: `uv run pytest tests/unit/test_runner_runs.py -q -k "saves_raw_archive or saves_results_archive or keeps_filtered_out or overwrites_existing or keeps_raw_archive or sanitises_unsafe or truncates_long or results_dir_unusable or parsed_listing_write_fails"`
Expected: FAIL — `bookarr.runner._utc_now` does not exist / `searches` directory is never created.

- [ ] **Step 3: Implement saving in `src/bookarr/runner.py`**

- Imports: add `import json`, `from datetime import UTC, datetime`.
- Add helpers:

```python
def _utc_now() -> datetime:
    """Return the current UTC instant for saved search results timestamps."""
    return datetime.now(UTC)


def _saved_archive_name(offer_filename: str, network: str, channel: str, now: datetime) -> str:
    """Return the sanitised basename for a saved search results archive."""
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    prefix = f"{stamp}-{sanitize_filename(network)}-{sanitize_filename(channel)}-"
    suffix = Path(offer_filename).suffix
    stem_source = offer_filename[: len(offer_filename) - len(suffix)] if suffix else offer_filename
    reserve = max(len(suffix.encode("utf-8")), len(".parsed.json"))
    budget = max(1, 255 - len(prefix.encode("utf-8")) - reserve)
    return f"{prefix}{sanitize_filename(stem_source, max_bytes=budget)}{suffix}"


def _save_search_archive(
    config: AppConfig,
    channel_cfg: ChannelConfig,
    offer: DccOffer,
    archive_path: Path,
    now: datetime,
) -> Path | None:
    target = config.search.results_dir / _saved_archive_name(offer.filename, channel_cfg.network, channel_cfg.name, now)
    try:
        config.search.results_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive_path.read_bytes())
    except OSError as exc:
        logger.warning("cannot save search results archive to {}: {}", target, exc)
        return None
    logger.info("saved search results archive: path={}", target)
    return target


def _write_parsed_results(
    raw_path: Path,
    query: Query,
    channel_cfg: ChannelConfig,
    offer: DccOffer,
    candidates: Sequence[Candidate],
    now: datetime,
) -> None:
    parsed_path = raw_path.with_suffix(".parsed.json")
    payload = {
        "query": query.value,
        "query_kind": query.kind,
        "network": channel_cfg.network,
        "channel": channel_cfg.name,
        "timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_filename": offer.filename,
        "candidates": [
            {
                "network": candidate.network,
                "channel": candidate.channel,
                "bot": candidate.bot,
                "pack_number": candidate.pack_number,
                "filename": candidate.filename,
                "title": candidate.title,
                "author": candidate.author,
            }
            for candidate in candidates
        ],
    }
    try:
        parsed_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("cannot write parsed search results to {}: {}", parsed_path, exc)
        return
    logger.info("wrote parsed search results: path={}", parsed_path)
```

- `_load_search_results_archive(offer: DccOffer, config: AppConfig, channel_cfg: ChannelConfig, query: Query, timeout_seconds: float) -> list[Candidate]`: inside the `TemporaryDirectory` after `download_offer` returns `archive_path`, capture `now = _utc_now()` and `saved_path = _save_search_archive(config, channel_cfg, offer, archive_path, now)`, then extract text from `archive_path` as today; after leaving the `with` block parse candidates as today, then `if saved_path is not None: _write_parsed_results(saved_path, query, channel_cfg, offer, candidates, now)` and return candidates.
- `_collect_search_archive(channel_cfg, event, offer, config, query, summary, timeout_seconds)` accepts `query: Query` and passes it to `_load_search_results_archive(offer, config, channel_cfg, query, timeout_seconds)`.
- `_collect_private_archive_candidates` passes `query` into its `_collect_search_archive(...)` call.
- `_collect_search_archive` keeps its existing `try/except Exception` failed-search path unchanged, so a parse/extract failure increments `summary.failed_searches` after the raw file was saved.

- [ ] **Step 4: Run the runner tests to verify they pass**

Run: `uv run pytest tests/unit/test_runner_runs.py -q`
Expected: PASS (all new tests plus existing archive tests).

- [ ] **Step 5: Full static and test gates for Task 2**

Run: `uv run ruff check --fix . && uv run ruff format . && uv run mypy . && uv run pytest -q`
Expected: ruff and mypy clean; pytest all pass.

---

### Task 3: README documentation

**Files:**

- Modify: `README.md` (Options list, YAML example, configuration prose)

**Interfaces:**

- Consumes: Task 1 option/key names and Task 2 save behaviour.

- [ ] **Step 1: Update `README.md`**

- In the global Options list, after `--format <list>`, add this line:

```text
- `--results-dir <path>`: directory for saved search results archives and their parsed JSON listings
  (default `searches` under the project root); overrides `search.results_dir` for both modes.
```

- In the YAML example under `search:`, add `results_dir: searches` between `output_dir: downloads` and `prioritize_good_users: true`.
- In the Defaults list, add:
  `- Search results storage: downloaded search results archives are saved under \`searches\` with a parsed \`.parsed.json\` candidate listing beside each archive; save failures log a warning and never stop a search.`

- [ ] **Step 2: Verify README formatting**

Run: `markdownlint --fix README.md`
Expected: no new findings other than the repository's pre-existing MD013 80-column findings; all added lines are within 120 columns.

- [ ] **Step 3: Run the project gates**

Run: `uv run pytest -q`
Expected: PASS.

## Decisions made while writing the plan

- `_save_search_archive` takes `now: datetime` and no `query`: the save instant is captured once in `_load_search_results_archive` and passed to both helpers so the filename stamp and the JSON `timestamp` are the same instant; `query` is only needed by `_write_parsed_results`.
- `_utc_now()` is a one-line helper in `runner.py` so tests can monkeypatch a fixed UTC instant and assert exact filenames and timestamps.
- `_saved_archive_name` sanitises network, channel and the offer filename stem with the existing `sanitize_filename` and keeps the offer's final suffix unsanitised (only `.zip`/`.txt` offers are accepted before this point), computing the stem budget from the 255-byte limit minus the UTF-8 prefix and the longer of the offer suffix and `.parsed.json` (12 bytes) so the paired parsed listing also fits the 255-byte filename limit.
- The parsed listing path is computed with `raw_path.with_suffix(".parsed.json")`, which replaces the raw archive's final suffix as specified.
- Overwrite uses `Path.write_bytes` / `Path.write_text` default truncating modes, so existing files are replaced without any suffixing logic.
