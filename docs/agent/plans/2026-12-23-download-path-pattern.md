# Download Path Pattern Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use sub-agents (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make downloaded e-book paths configurable through a `%a`/`%t`/`%e` Download path pattern (`search.output_pattern`, global `--output-pattern`, default `%a/%a - %t.%e`) below the Download directory in search mode and as the final segment inside the library author folder in backlog mode.

**Architecture:** `config.py` owns the pattern grammar (`validate_output_pattern`) and expansion (`expand_output_pattern`); `SearchConfig`/`ConfigOverrides` carry the pattern and `cli.py` adds the global `--output-pattern` option. `runner.py` `resolve_destination` delegates to `expand_output_pattern`, with `_place_download` receiving `config.search.output_pattern` from `_attempt_pack`.

**Tech Stack:** Python 3.12, `uv`, click, PyYAML, pytest, stdlib `pathlib`, existing `sanitize_filename` and `SUPPORTED_EXTENSIONS` helpers.

**Spec:** `docs/agent/specs/2026-12-23-download-path-pattern-design.md`

## Global Constraints

- Python `>=3.12`; run all commands with `uv run ...`; no new dependencies.
- Tokens are case-sensitive `%a`, `%t`, `%e`, plus `%%` for a literal `%`; any other `%` sequence is a `ConfigError`.
- `%e` must appear in the final `/`-separated segment; a pattern ending in `/` is rejected at load.
- Config key `search.output_pattern`, string, default `%a/%a - %t.%e`; global CLI option `--output-pattern`; errors name `search.output_pattern` (config) or `output_pattern` (override).
- Help text exactly `Download path pattern for saved books (overrides search.output_pattern; default %a/%a - %t.%e).`
- `%a` and `%t` values are metadata-first (creators joined `", "`) with candidate fallback; fallbacks `Unknown Author` and `unknown`; values sanitised as single path components (`\` and `/` to `_`, then `sanitize_filename`).
- `%e` is the lowercase extension without its dot (only supported extensions survive, else empty); literal pattern text is used as written, including `..` and a leading `/`.
- Search expands the whole pattern below `search.output_dir`; backlog uses only the final `/` segment inside the library author folder.
- Segments over 255 UTF-8 bytes truncate UTF-8-safely; when a segment contains `%e`, preserve the extension tail from the final `%e` (including a single literal `.` immediately before it) when possible.
- Skip only when the exact computed destination exists; `_path_within_target` and completed-record handling are unchanged.
- Do not change `download.formats`, format filtering, candidate parsing/ordering, search results storage (`searches/`), database schema, summary counters or log formats; library scanning only gains filename fallback recognition for nested `Author/Author - Title.ext` files (review-approved).
- Follow existing patterns: frozen dataclasses, `ConfigError`, type hints on all functions, docstrings on public functions/classes, ASCII comments, 120-column prose, pytest `unit` marker, 95% coverage gate.
- No commit steps; the chain commits in `finalising`.

## Review Focus

- `%%` adjacent to a token char (`%%e`, `%%a`): `%a/%%e` must be rejected (the literal `%e` is not the extension token), and `%%a/%e` must expand to `%a/Author.epub`, never `Author/Author.epub`.
- Token values carrying separators or traversal (`../Evil`, `AC/DC`, `Frost/Nixon`): the value must stay one sanitised component inside the computed destination, never add a directory or escape via `..` from the substituted text.
- Escaping pattern literal text (`../outside/%a.%e`, `/abs/%a.%e`): search destination leaves `output_dir` as written; an existing file at the escaped destination is kept (skipped) instead of overwritten.
- Empty/unsupported extension (`%e` empty because `_safe_extension` yields nothing): literal text around `%e` stays as written (`%a - %t.%e` ends with a trailing dot) and no crash occurs.
- Overlong segments: `%e` tail survives truncation (`.epub` remains at the end, segment ≤255 bytes), overlong non-`%e` segments truncate to ≤255 bytes, and an oversized extension tail falls back to plain truncation.

---

### Task 1: `search.output_pattern` configuration and `--output-pattern` CLI option

**Files:**

- Modify: `src/bookarr/config.py` (`_DEFAULTS`, `SearchConfig`, `_parse_search`, `ConfigOverrides`, `_override_search`, new `validate_output_pattern`)
- Modify: `src/bookarr/cli.py` (global `--output-pattern` option and `ConfigOverrides` construction)
- Test: `tests/unit/test_config.py`
- Test: `tests/unit/test_cli.py`

**Interfaces:**

- Consumes: existing `ConfigError`, `reject_controls`, `_as_str`-style validation conventions.
- Produces:
  - `SearchConfig.output_pattern: str` (after `output_dir`, before `results_dir`)
  - `ConfigOverrides.output_pattern: str | None = None`
  - `validate_output_pattern(value: Any, name: str) -> str` (raises `ConfigError` naming `name`)
  - CLI global option `--output-pattern`

- [ ] **Step 1: Write failing config tests**

Update `test_defaults_match_spec` with `assert cfg.search.output_pattern == "%a/%a - %t.%e"` and update the generated-config assertion in `test_ensure_default_config_writes_full_plain_defaults` to:

```python
assert raw["search"] == {
    "output_dir": "downloads",
    "output_pattern": "%a/%a - %t.%e",
    "results_dir": "searches",
    "prioritize_good_users": True,
}
assert search_block.index("output_dir:") < search_block.index("output_pattern:") < search_block.index("results_dir:")
```

Append to `tests/unit/test_config.py`:

```python
def test_search_output_pattern_default_custom_and_deep_merge(tmp_path):
    assert load_config(None, project_root=tmp_path).search.output_pattern == "%a/%a - %t.%e"
    (tmp_path / "configs").mkdir()
    config_file = tmp_path / "configs" / "bookarr.yaml"
    config_file.write_text(
        yaml.safe_dump({"search": {"output_pattern": "%a/%t by %a.%e", "output_dir": "books"}}),
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.search.output_pattern == "%a/%t by %a.%e"
    assert cfg.search.output_dir == tmp_path / "books"
    config_file.write_text("search:\n  output_dir: books\n", encoding="utf-8")
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.search.output_pattern == "%a/%a - %t.%e"
    assert cfg.search.output_dir == tmp_path / "books"


@pytest.mark.parametrize("bad", ["", "   ", 5, True, None, "a\nb"])
def test_search_output_pattern_rejects_invalid_values(tmp_path, bad):
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"search": {"output_pattern": bad}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="search.output_pattern"):
        load_config(str(path), project_root=tmp_path)


@pytest.mark.parametrize(
    "bad",
    ["%x/%e", "%A/%e", "%a/%t", "%a/%e/", "%a/%%e", "%a - %t.%e%"],
)
def test_search_output_pattern_grammar_errors(tmp_path, bad):
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"search": {"output_pattern": bad}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="search.output_pattern"):
        load_config(str(path), project_root=tmp_path)


@pytest.mark.parametrize(
    "good",
    ["%a/%t by %a.%e", "%e", "%a 100%% - %t.%e", "%e/%a/%t.%e", "%%a/%e"],
)
def test_search_output_pattern_accepts_valid_patterns(tmp_path, good):
    path = tmp_path / "cfg.yaml"
    path.write_text(yaml.safe_dump({"search": {"output_pattern": good}}), encoding="utf-8")
    assert load_config(str(path), project_root=tmp_path).search.output_pattern == good


def test_search_output_pattern_error_names_unsupported_token(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"search": {"output_pattern": "%a/%T.%e"}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="search.output_pattern.*unsupported token '%T'"):
        load_config(str(path), project_root=tmp_path)


def test_output_pattern_override_replaces_only_pattern(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "bookarr.yaml").write_text(
        yaml.safe_dump({"search": {"output_dir": "books", "output_pattern": "%a/%t.%e", "results_dir": "yamlresults"}}),
        encoding="utf-8",
    )
    cfg = load_config(None, project_root=tmp_path, overrides=ConfigOverrides(output_pattern="%t - %a.%e"))
    assert cfg.search.output_pattern == "%t - %a.%e"
    assert cfg.search.output_dir == tmp_path / "books"
    assert cfg.search.results_dir == tmp_path / "yamlresults"
    for bad in ("", "%x/%e", "%a/%t"):
        with pytest.raises(ConfigError, match="output_pattern"):
            load_config(None, project_root=tmp_path, overrides=ConfigOverrides(output_pattern=bad))
```

Add to `tests/unit/test_cli.py`:

```python
def test_output_pattern_cli_option_reaches_config_for_both_modes(tmp_path, monkeypatch, isolated_project_root):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["search"] = config.search.output_pattern
        return RunSummary()

    def fake_run_backlog(config, library_paths, *, irc, repository):
        captured["backlog"] = config.search.output_pattern
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    runner = CliRunner()
    result = runner.invoke(cli, base_opts(tmp_path) + ["--output-pattern", "%a/%t by %a.%e", "search", "--title", "T"])
    assert result.exit_code == 0 and captured["search"] == "%a/%t by %a.%e"
    lib = tmp_path / "lib"
    lib.mkdir()
    result = runner.invoke(
        cli,
        base_opts(tmp_path) + ["--output-pattern", "%t.%e", "backlog", "--library", str(lib)],
    )
    assert result.exit_code == 0 and captured["backlog"] == "%t.%e"
    target = isolated_project_root / "configs" / "bookarr.yaml"
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["search"]["output_pattern"] == "%a/%a - %t.%e"


def test_output_pattern_cli_option_validation_and_help(tmp_path):
    runner = CliRunner()
    assert "--output-pattern" in runner.invoke(cli, ["--help"]).output
    for bad in ("", "%x/%e", "%a/%t"):
        result = runner.invoke(cli, base_opts(tmp_path) + ["--output-pattern", bad, "search", "--title", "T"])
        assert result.exit_code == 1 and "output_pattern" in result.output
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `uv run pytest tests/unit/test_config.py tests/unit/test_cli.py -q -k "output_pattern or defaults_match or ensure_default_config_writes_full_plain_defaults"`
Expected: FAIL (no `output_pattern` attribute/config key, `--output-pattern` unknown option).

- [ ] **Step 3: Implement configuration and CLI**

In `src/bookarr/config.py`:

- `_DEFAULTS["search"]` becomes `{"output_dir": "downloads", "output_pattern": "%a/%a - %t.%e", "results_dir": "searches", "prioritize_good_users": True}`.
- `SearchConfig` fields become `output_dir: Path`, `output_pattern: str`, `results_dir: Path`, `prioritize_good_users: bool = True`.
- `validate_output_pattern(value: Any, name: str) -> str`: non-`str` -> `ConfigError(f"{name} must be a string")`; `reject_controls(value, name)`; blank `value.strip()` -> `ConfigError(f"{name} must not be empty")`; scan with an index over `%`: `%%` literal, `%a`/`%t`/`%e` tokens, any other next char -> `ConfigError(f"{name} contains an unsupported token '%{token}'")`, trailing `%` -> `ConfigError(f"{name} contains an unsupported token '%'")`; track whether a real `%e` token occurs in the substring after the last `/` and otherwise raise `ConfigError(f"{name} must contain %e in its final path segment")`; return `value`.
- `_parse_search`: allow `output_pattern` in the key set and build `SearchConfig(output_dir=..., output_pattern=validate_output_pattern(section.get("output_pattern"), "search.output_pattern"), results_dir=..., prioritize_good_users=...)`.
- `ConfigOverrides` gains `output_pattern: str | None = None`.
- `_override_search(cfg, overrides, project_root)`: start from `cfg.search`; apply `results_dir` override as today; apply `output_pattern = validate_output_pattern(overrides.output_pattern, "output_pattern")` when not `None`; return `replace(cfg.search, ...)` with changed fields only, or `cfg.search` unchanged when neither override is set.

In `src/bookarr/cli.py`:

- Add global option `--output-pattern` with `default=None` and help
  `Download path pattern for saved books (overrides search.output_pattern; default %a/%a - %t.%e).`; add `output_pattern: str | None` parameter to `cli` and pass `output_pattern=output_pattern` into `ConfigOverrides`.
- Leave `search --output-dir`, `_search_config` and `_resolve_output_dir` unchanged.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_config.py tests/unit/test_cli.py -q`
Expected: PASS.

---

### Task 2: Pattern expansion and destination resolution

**Files:**

- Modify: `src/bookarr/config.py` (import `sanitize_filename`, new `expand_output_pattern` and private helpers)
- Modify: `src/bookarr/runner.py` (`resolve_destination`, `_place_download`, `_attempt_pack`)
- Test: `tests/unit/test_runner_download.py`

**Interfaces:**

- Consumes: `validate_output_pattern` from Task 1, `config.search.output_pattern`, existing `sanitize_filename` and `SUPPORTED_EXTENSIONS`.
- Produces:
  - `expand_output_pattern(pattern: str, *, author: str | None, title: str | None, extension: str, backlog: bool) -> Path` in `config.py` (extension parameter is without leading dot; search returns relative or absolute path `Path`, backlog returns filename `Path`)
  - `resolve_destination(*, mode: Literal["search", "backlog"], author: str | None, title: str, extension: str, output_dir: Path, output_pattern: str, author_dir: Path | None = None) -> Path`
  - `_place_download(..., author_dir: Path | None, output_pattern: str)`

- [ ] **Step 1: Update existing resolver tests and add new failing tests**

In `tests/unit/test_runner_download.py`, add `output_pattern="%a/%a - %t.%e"` to every `resolve_destination` call and update expectations:

```python
def test_resolve_destination():
    out = Path("/out")
    pattern = "%a/%a - %t.%e"
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title: 1",
            extension=".epub",
            output_dir=out,
            output_pattern=pattern,
        )
        == out / "Author" / "Author - Title_ 1.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author=None,
            title="Title",
            extension="epub",
            output_dir=out,
            output_pattern=pattern,
        )
        == out / "Unknown Author" / "Unknown Author - Title.epub"
    )
    assert resolve_destination(
        mode="backlog",
        author=None,
        title="Title",
        extension=".epub",
        output_dir=out,
        author_dir=Path("/lib/Author"),
        output_pattern=pattern,
    ) == Path("/lib/Author/Unknown Author - Title.epub")
```

Update these existing tests in the same file: `test_resolve_destination_backlog_requires_author_dir` (add `output_pattern`), `test_resolve_destination_lowercases_extension` (expect `Path("/out/Author/Author - Title.epub")`), `test_resolve_destination_sanitizes_extension` (`.epub*` expects `out / "Author" / "Author - Title."`; `.epub` expects `out / "Author" / "Author - Title.epub"`), `test_resolve_destination_limits_filename_bytes` (add `output_pattern="%a/%a - %t.%e"`), and `test_resolve_destination_replaces_slashes_in_display_names` (search expects `out / "AC_DC" / "AC_DC - Frost_Nixon.epub"`; backlog with `author=None` expects `Path("/lib/Unknown Author - Frost_Nixon.epub")`).

Append new tests:

```python
def test_resolve_destination_expands_pattern_tokens_and_literals():
    out = Path("/out")
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%t by %a.%e",
        )
        == out / "Author" / "Title by Author.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern="%a 100%%/%t.%e",
        )
        == out / "Author 100%" / "Title.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author="Author",
            title="Title",
            extension=".epub",
            output_dir=out,
            output_pattern="%%a/%e",
        )
        == out / "%a" / "epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author="A, B",
            title="T",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%a - %t.%e",
        )
        == out / "A, B" / "A, B - T.epub"
    )


def test_resolve_destination_sanitises_token_values_as_single_components():
    out = Path("/out")
    assert (
        resolve_destination(
            mode="search",
            author="../Evil",
            title="Frost/Nixon",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%a - %t.%e",
        )
        == out / "_Evil" / "_Evil - Frost_Nixon.epub"
    )
    assert (
        resolve_destination(
            mode="search",
            author=None,
            title="",
            extension=".epub",
            output_dir=out,
            output_pattern="%a/%a - %t.%e",
        )
        == out / "Unknown Author" / "Unknown Author - unknown.epub"
    )


def test_resolve_destination_absolute_and_parent_literal_pattern_text():
    out = Path("/out")
    assert resolve_destination(
        mode="search",
        author="Author",
        title="Title",
        extension=".epub",
        output_dir=out,
        output_pattern="/abs/%a/%t.%e",
    ) == Path("/abs/Author/Title.epub")
    assert resolve_destination(
        mode="search",
        author="Author",
        title="Title",
        extension=".epub",
        output_dir=out,
        output_pattern="../other/%a.%e",
    ) == Path("/out/../other/Author.epub")


def test_resolve_destination_backlog_uses_final_pattern_segment():
    assert resolve_destination(
        mode="backlog",
        author="Author",
        title="Title",
        extension=".epub",
        output_dir=Path("/out"),
        author_dir=Path("/lib/Author"),
        output_pattern="%a/%t by %a.%e",
    ) == Path("/lib/Author/Title by Author.epub")


def test_resolve_destination_truncates_segments_and_keeps_extension_tail():
    out = Path("/out")
    dest = resolve_destination(
        mode="search",
        author="Author",
        title="é" * 200,
        extension=".epub",
        output_dir=out,
        output_pattern="%a/%a - %t.%e",
    )
    assert len(dest.name.encode("utf-8")) <= 255
    assert dest.name.endswith(".epub")
    assert dest.parent.name == "Author"
    long_dir = resolve_destination(
        mode="search",
        author="A" * 50,
        title="T",
        extension=".epub",
        output_dir=out,
        output_pattern="%a" * 20 + "/%e",
    )
    assert len(long_dir.parent.name.encode("utf-8")) == 255
    huge_tail = resolve_destination(
        mode="search",
        author="Author",
        title="T",
        extension=".epub",
        output_dir=out,
        output_pattern="%a/%e" + "z" * 300,
    )
    assert len(huge_tail.name.encode("utf-8")) == 255
```

Also update the flat destination assertions produced by `download_candidate` in this file to the new default nested path:

- `tmp_path / "downloads" / "Meta Author - Meta Title.epub"` -> `tmp_path / "downloads" / "Meta Author" / "Meta Author - Meta Title.epub"`.
- Every `tmp_path / "downloads" / "Author - Title.epub"` -> `tmp_path / "downloads" / "Author" / "Author - Title.epub"`.
- Every `tmp_path / "downloads" / "Author - Title.mobi"` -> `tmp_path / "downloads" / "Author" / "Author - Title.mobi"`.
- Pre-created `done = downloads / "old.epub"` / `"done.epub"` fixtures used only for completed-record short-circuit tests stay unchanged.

- [ ] **Step 2: Run the runner download tests to verify they fail**

Run: `uv run pytest tests/unit/test_runner_download.py -q`
Expected: FAIL (`resolve_destination` unexpected keyword `output_pattern`; existing flat-path assertions).

- [ ] **Step 3: Implement expansion and destination resolution**

In `src/bookarr/config.py`:

- Import `sanitize_filename` from `bookarr.normalize` alongside `SUPPORTED_EXTENSIONS`.
- Add private helpers:
  - `_pattern_component(value: str) -> str` returns `sanitize_filename(value.replace("\\", "_").replace("/", "_"))`.
  - `_truncate_pattern_segment(value: str, max_bytes: int = 255) -> str` UTF-8-slices to `max_bytes` bytes decoding with `errors="ignore"`, then `.strip(" .") or "unknown"` (matching `_truncate_utf8`).
- Add `expand_output_pattern(pattern: str, *, author: str | None, title: str | None, extension: str, backlog: bool) -> Path`:
  - Build token values: author = `_pattern_component(author or "Unknown Author")`; title = `_pattern_component(title or "")`; extension = the passed value (already lowercase, without dot, empty when unknown).
  - `template = pattern.rsplit("/", 1)[-1] if backlog else pattern`.
  - Split template on `/` into template segments; expand each segment left to right keeping literal pieces vs `%e` pieces so the final `%e` position is known: `%%` -> literal `%`, `%a` -> author value, `%t` -> title value, `%e` -> extension value with an `is_extension` marker; copy other characters literally.
  - If a segment's expanded UTF-8 byte length is at most 255, keep it. If over 255 and it has an `%e` piece: tail is the expansion from the final `%e` piece onward plus a single literal `.` immediately before that `%e` when present; if tail > 255 bytes use plain truncation; otherwise truncate the prefix UTF-8-safely to `255 - len(tail)` bytes, `.strip(" .")`, use `unknown` when blank if it fits, and append tail; if the combined result still exceeds 255 bytes use plain truncation. If no `%e` piece, plain truncate the segment with `_truncate_pattern_segment`.
  - Join search segments with `/` and return `Path(joined)`; for `backlog=True` return `Path(expanded_segment)`.
- In `src/bookarr/runner.py` `resolve_destination`:
  - Add required keyword `output_pattern: str`.
  - Keep extension normalisation as today: `ext = (extension if extension.startswith(".") else f".{extension}").lower()`; if not in `SUPPORTED_EXTENSIONS`, `ext = ""`.
  - Call `expanded = expand_output_pattern(output_pattern, author=author, title=title, extension=ext[1:], backlog=mode == "backlog")`.
  - Search mode returns `output_dir / expanded`; backlog mode requires `author_dir` (existing `ValueError`) and returns `author_dir / expanded`.
- Import `expand_output_pattern` from `bookarr.config` at runtime in `runner.py`.
- `_place_download` gains `output_pattern: str` parameter and passes `output_pattern=output_pattern` into `resolve_destination`; `_attempt_pack` passes `output_pattern=config.search.output_pattern` to `_place_download`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_runner_download.py tests/unit/test_config.py -q`
Expected: PASS.

---

### Task 3: End-to-end default layout tests, custom pattern coverage and README

**Files:**

- Modify: `tests/unit/test_runner_runs.py`
- Modify: `README.md`

**Interfaces:**

- Consumes: `run_search` / `run_backlog` with `config.search.output_pattern` from Tasks 1-2; existing `_epub_bytes(title, creators)` helper in `test_runner_runs.py`.
- Produces: no production interfaces; integration tests and documentation.

- [ ] **Step 1: Add new end-to-end tests and update existing default-layout expectations**

Append to `tests/unit/test_runner_runs.py`:

```python
def test_run_search_custom_output_pattern(tmp_path):
    cfg = make_config(tmp_path, 'search:\n  output_pattern: "%a/%t by %a.%e"\n')
    assert cfg.search.output_pattern == "%a/%t by %a.%e"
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
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Author" / "Title by Author.epub").read_bytes() == b"data"


def test_run_backlog_custom_output_pattern_uses_final_segment(tmp_path):
    cfg = make_config(tmp_path, 'search:\n  output_pattern: "%a/%t by %a.%e"\n')
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author - Missing.epub"))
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
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Author", "Missing")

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
    assert (library / "Author" / "Missing by Author.epub").read_bytes() == b"data"


def test_run_search_joins_multiple_creators_in_output_pattern(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search CoAuthored":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Author One - CoAuthored.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.epub"
        p.write_bytes(_epub_bytes("CoAuthored", ("Author One", "Author Two")))
        return p

    summary = run_search(
        cfg,
        [Query("title", "CoAuthored")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "Author One, Author Two" / "Author One, Author Two - CoAuthored.epub").exists()


def test_run_search_escaped_pattern_skips_existing_destination(tmp_path):
    cfg = make_config(tmp_path, 'search:\n  output_pattern: "../outside/%a.%e"\n')
    outside = tmp_path / "outside"
    outside.mkdir()
    existing = outside / "Author.epub"
    existing.write_bytes(b"old")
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
        p.write_bytes(b"new")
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
    assert summary.downloaded == 0
    assert existing.read_bytes() == b"old"
```

Then update existing expectations in `tests/unit/test_runner_runs.py`:

- Search mode: every expected downloaded file `cfg.search.output_dir / "<Author> - <Title>.<ext>"` becomes
  `cfg.search.output_dir / "<Author>" / "<Author> - <Title>.<ext>"` using the author/title the test's
  `metadata_reader` returns (for example `Author/Author - Title.epub`, `T L Swan/T L Swan - Stanton Adore.epub`,
  `Vi Keeland/Vi Keeland - All I Want For Christmas Is You.epub`, `J K Rowling/J K Rowling - The Ickabog.epub`).
- Pre-created existing-file fixtures (for example `existing = cfg.search.output_dir / "Author - Title.epub"` and
  `(cfg.search.output_dir / "Author - Owned.epub")`, `Author - Owned.mobi`) move to
  `<output_dir>/<Author>/<Author> - <Title>.<ext>` and call `.parent.mkdir(parents=True, exist_ok=True)` before
  writing the old bytes. Assertions checking no `.mobi` was saved use `cfg.search.output_dir.glob("**/*.mobi")`.
- Backlog mode: every expected downloaded file `<library>/<author folder>/<Title>.<ext>` becomes
  `<library>/<author folder>/<Author> - <Title>.<ext>` using the author/title from that test's `read_meta`
  (for example `Author/Meta Author - Meta Title.epub`, `TL Swan/TL Swan - Stanton Adore.epub`,
  `New Author/New Author - Missing.epub`, `Author/Author - Missing.epub`, `AC_DC/AC_DC - Missing.epub`,
  `Author/Author - Backlog Book.epub`). Existing `library/<folder>/Owned.epub` fixtures stay unchanged.
- Read-only `run_search` tests that never download a file need no change.

Run: `uv run pytest tests/unit/test_runner_runs.py -q`
Expected before updating expectations: FAIL with old flat paths; after updating: PASS.

- [ ] **Step 2: Document the option and layout in `README.md`**

- Global options list: add after the `--results-dir` bullet:
  `--output-pattern <pattern>`: Download path pattern for saved books; tokens `%a` (author), `%t`
  (title), `%e` (extension without leading dot) and `%%` (literal `%`); overrides
  `search.output_pattern` for both modes (default `%a/%a - %t.%e`).
- YAML example: add `output_pattern: "%a/%a - %t.%e"` under `search` directly after `output_dir: downloads`.
- Defaults list: add a bullet noting search downloads use the nested default layout
  `downloads/<Author>/<Author> - <Title>.<ext>` and backlog mode applies the pattern's final `/`-separated
  segment inside each library's author folder; the `search` subcommand note still lists only `--output-dir`.

- [ ] **Step 3: Run the full unit suite to verify everything passes**

Run: `uv run pytest tests/unit -q`
Expected: PASS with coverage at or above 95%.

---

## Self-Review Notes

- Spec coverage: Task 1 covers config key/default/validation/generated YAML/overrides and global CLI option; Task 2 covers expansion, search/backlog destination rules, sanitisation, segment truncation and existing callers; Task 3 covers end-to-end search/backlog defaults, custom pattern, creator joining, escaped literal patterns, updated expectations and README documentation. No database, storage, format-filter or counter changes are required.
- Types: `validate_output_pattern(value: Any, name: str) -> str`, `expand_output_pattern(pattern: str, *, author: str | None, title: str | None, extension: str, backlog: bool) -> Path`, `resolve_destination(..., output_pattern: str)`, `_place_download(..., output_pattern: str)` are consistent across tasks.
