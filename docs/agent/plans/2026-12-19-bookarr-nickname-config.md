# Bookarr Config Generation and IRC Nickname Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use sub-agents (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generate a full-defaults YAML config on the first valid CLI run, add a top-level `--nick` override, clarify nickname rejection, and stop source-less IRC NOTICE/CTCP events crashing the reactor.

**Architecture:** Keep `load_config` read-only and add a shared config path resolver plus an exclusive-create defaults writer in `config.py`; the Click subcommands call the writer only after validating their inputs. Add `nick` to `ConfigOverrides` and validate it in the existing IRC override layer. Guard source-less IRC events at the jaraco handle dispatch boundary and add network/nick/reason detail to existing registration-failure logs without changing per-network failure semantics.

**Tech Stack:** Python 3.12, `uv`, click, loguru, PyYAML, SQLAlchemy, APScheduler, jaraco `irc`, pytest, pytest-cov, ruff, mypy.

**Spec:** `docs/agent/specs/2026-12-19-bookarr-config-nickname-design.md`

## Global Constraints

- Python `>=3.12`; run commands with `uv run ...`.
- Do not add dependencies; use the existing runtime and dev dependencies only.
- Default generated config values: `irc.nick: bookarr`, `irc.realname: Bookarr`, `irc.allow_private_dcc: false`; networks `undernet -> irc.undernet.org:6667`, `irchighway -> irc.irchighway.net:6667`; channels `#Bookz@undernet` and `#ebooks@irchighway` with `search_command: "@search {query}"`, `search_bot: ""`, `result_pattern: ""`; `search.output_dir: downloads`; waits `search_seconds: 10.0`, `download_seconds: 10.0`, `search_reply_seconds: 30.0`, `dcc_offer_seconds: 60.0`, `dcc_idle_seconds: 120.0`; retries `pack_retries: 3`, `pack_backoff_seconds: 10.0`, `join_retries: 3`, `join_backoff_seconds: 30.0`; `logging.level: INFO`, `logging.path: logs/bookarr.log`; `database.path: db/Bookarr.db`.
- Config generation target: explicit `--config` path (relative paths resolve against project root) when given, otherwise `<project_root>/configs/bookarr.yaml`.
- Generated config: full built-in defaults as plain YAML, no comments, newline-terminated, round-trips through `load_config`, creates missing parents, never overwrites an existing regular file, cleans up partial file on failure, raises `ConfigError` on filesystem problems.
- Generation timing: only after command input validation, before repository/scheduler/IRC work; no file for `--help`, `--version`, Click usage errors, invalid queries, invalid output dir, invalid library path, invalid cron, or invalid config/global overrides.
- `load_config` never writes files; a missing target yields defaults; existing partial YAML files are never rewritten.
- Top-level `--nick` overrides YAML `irc.nick`, which overrides built-in default `bookarr`; invalid nick exits 1 with no traceback; generated config still contains `nick: bookarr`.
- No alternate-nick fallback on server rejection; clear warning names network, effective nick, and rejection event/reason; per-network failure skips that network and leaves other networks running.
- Source-less IRC message/CTCP events are ignored; sender-bearing PRIVMSG/NOTICE/CTCP routing stays enabled.
- Preserve existing patterns: frozen dataclasses in `config.py`, `_fail` for CLI errors, loguru logging, `ConfigError` for configuration failures, exception classes ending in `Error`, type hints, docstrings on public modules/classes/functions, ASCII comments, line length 120.
- Tests use the existing pytest patterns (`unit` marker, CliRunner, fake IRC handles); coverage gate remains 95%; no commit steps in this plan.

## Review Focus

- Existing config files, concurrent creators, directory targets, and unwritable paths must never be overwritten or left partially written; failures must be clean `ConfigError`/exit 1. Pinned in Task 2 and Task 5 tests.
- A valid first `search`/`backlog` must generate config before repository/scheduler/IRC work even when `--nick` is supplied, while invalid inputs and help/version leave a missing file absent. Pinned in Task 5 tests.
- Relative `--config` paths must resolve against the project root from a different working directory, on both read and generation paths. Pinned in Task 1 and Task 5 tests.
- Source-less server `NOTICE`/CTCP events (including the `NOTICE AUTH ...` shape) must not stop the reactor or trigger disconnect, while sender-bearing NOTICE replies still dispatch. Pinned in Task 6 tests.
- Registration rejection must log network/nick/reason, attempt no alternate nick, skip only the rejecting network, let another network join, and retain exit 2 on failure summaries. Pinned in Task 7 tests.

## File Structure

- `src/bookarr/config.py` — add `resolve_config_path`, `ensure_default_config`, nickname override field/validation, and read-only missing-target loading; keep config parsing/validation centered here.
- `src/bookarr/cli.py` — add `--nick`, carry `config_path`/`project_root` on `CliContext`, add `_ensure_config_file`, invoke it after `search` and `backlog` input validation.
- `src/bookarr/irc_client.py` — add source-nick guard helper for dispatch, store connected nick for registration logging, improve registration rejection logs.
- `tests/unit/test_config.py` — path resolution, read-only loading, generation, nick override tests; update obsolete missing-explicit-config assertion.
- `tests/unit/test_cli.py` — isolate project root fixture, nick/generation timing/error/exit tests; update obsolete test expectations.
- `tests/unit/test_irc_client.py` — source-less notice/CTCP/reactor and registration logging tests.
- `README.md` — document generated config, explicit `--config` behavior, relative config path policy, `--nick`, and nick-rejection behavior.

---

### Task 1: Config path resolution and read-only loading

**Files:**

- Modify: `src/bookarr/config.py:174-193,681-698`
- Test: `tests/unit/test_config.py`
- Test: `tests/unit/test_cli.py:23`

**Interfaces:**

- Consumes: `_DEFAULTS`, `_load_yaml(path: Path) -> dict[str, Any]`, `_deep_merge`, `_parse_config`, `_apply_overrides`, `ConfigOverrides`, `ConfigError`, `reject_controls`.
- Produces: `resolve_config_path(config_path: str | None, *, project_root: Path) -> Path`; `load_config(config_path: str | None, *, project_root: Path, overrides: ConfigOverrides | None = None) -> AppConfig` returns defaults for a missing target without writing.

- [ ] **Step 1: Write the failing tests**

Add these imports/tests to `tests/unit/test_config.py`:

```python
from pathlib import Path

from bookarr.config import (
    ChannelConfig,
    ConfigError,
    ConfigOverrides,
    NetworkConfig,
    load_config,
    parse_channels,
    parse_csv_list,
    parse_servers,
    resolve_config_path,
    validate_cron,
)


def test_resolve_config_path_defaults_and_relative_paths(tmp_path):
    root = tmp_path / "project"
    assert resolve_config_path(None, project_root=root) == root / "configs" / "bookarr.yaml"
    assert resolve_config_path("custom/bookarr.yaml", project_root=root) == root / "custom" / "bookarr.yaml"
    absolute = tmp_path / "absolute.yaml"
    assert resolve_config_path(str(absolute), project_root=root) == absolute


def test_resolve_config_path_expands_tilde_and_rejects_invalid(tmp_path, monkeypatch):
    root = tmp_path / "project"
    monkeypatch.setenv("HOME", str(tmp_path))
    assert resolve_config_path("~/bookarr.yaml", project_root=root) == tmp_path / "bookarr.yaml"
    for bad in ("", "   ", "bad\x00name.yaml", "bad\nname.yaml", "~definitely_no_such_user_9f3c/c.yaml"):
        with pytest.raises(ConfigError):
            resolve_config_path(bad, project_root=root)


def test_missing_config_target_is_read_only_defaults(tmp_path):
    root = tmp_path / "project"
    default = load_config(None, project_root=root)
    assert default.irc.nick == "bookarr"
    assert not (root / "configs" / "bookarr.yaml").exists()
    explicit = root / "nested" / "custom.yaml"
    loaded = load_config(str(explicit), project_root=root)
    assert loaded.irc.nick == "bookarr"
    assert not explicit.exists()
```

Update the existing `tests/unit/test_config.py::test_explicit_missing_config_and_invalid_values_raise` to:

```python
def test_missing_explicit_config_returns_defaults_and_invalid_values_raise(tmp_path):
    missing = tmp_path / "missing.yaml"
    assert load_config(str(missing), project_root=tmp_path).irc.nick == "bookarr"
    assert not missing.exists()
    bad = tmp_path / "bad.yaml"
    bad.write_text("wait:\n  search_seconds: 0\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(bad), project_root=tmp_path)
    bad.write_text("irc:\n  channels:\n    - name: '#x'\n      network: nope\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(bad), project_root=tmp_path)
```

Replace the missing-explicit-config assertion in `tests/unit/test_cli.py::test_help_and_input_errors` (line 23) with an invalid YAML file check so the test does not reach IRC:

```python
    bad_config = tmp_path / "bad.yaml"
    bad_config.write_text("wait: [\n", encoding="utf-8")
    result = runner.invoke(cli, ["--config", str(bad_config), "search", "--title", "T"])
    assert result.exit_code == 1
```

Note: keep the existing imports used by other tests in the file.

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/unit/test_config.py::test_resolve_config_path_defaults_and_relative_paths \
  tests/unit/test_config.py::test_resolve_config_path_expands_tilde_and_rejects_invalid \
  tests/unit/test_config.py::test_missing_config_target_is_read_only_defaults \
  tests/unit/test_config.py::test_missing_explicit_config_returns_defaults_and_invalid_values_raise -v
```

Expected: FAIL with `ImportError: cannot import name 'resolve_config_path'` (and later failures show missing explicit config should no longer raise).

- [ ] **Step 3: Implement path resolution and read-only loading in `src/bookarr/config.py`**

Add `resolve_config_path` immediately before `_load_yaml`:

```python
def resolve_config_path(config_path: str | None, *, project_root: Path) -> Path:
    """Resolve the default or explicit configuration path against project_root."""
    root = Path(project_root)
    if config_path is None:
        return root / "configs" / "bookarr.yaml"
    if not config_path.strip():
        raise ConfigError("configuration path must not be empty")
    reject_controls(config_path, "configuration path")
    try:
        path = Path(config_path).expanduser()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"cannot resolve configuration file {config_path}: {exc}") from exc
    return path if path.is_absolute() else root / path
```

Change `load_config` to resolve the target and read only when it exists:

```python
    root = Path(project_root)
    target = resolve_config_path(config_path, project_root=root)
    data = _load_yaml(target) if target.exists() else {}
```

Keep `_load_yaml` validation/read logic; it still reports a directory target or unreadable file as `ConfigError`.

- [ ] **Step 4: Run tests to verify they pass**

Run:

```bash
uv run pytest tests/unit/test_config.py tests/unit/test_cli.py -q
```

Expected: PASS (existing config/CLI tests green after the updated expectations).

---

### Task 2: Default config generation helper

**Files:**

- Modify: `src/bookarr/config.py` (add `ensure_default_config` after `resolve_config_path`)
- Test: `tests/unit/test_config.py`

**Interfaces:**

- Consumes: `_DEFAULTS`, `yaml`, `ConfigError`, `Path`.
- Produces: `ensure_default_config(path: Path) -> bool` — writes `_DEFAULTS` as plain YAML at `path` if absent, creating parents; returns `True` when it writes, `False` when a regular file already exists; raises `ConfigError` on directory target, blocked parent, or write failure, removing any partial file it created.

- [ ] **Step 1: Write the failing tests**

Add `import yaml`, add `ensure_default_config` to the `bookarr.config` import list, and add these tests to `tests/unit/test_config.py`:

```python
def test_ensure_default_config_writes_full_plain_defaults(tmp_path):
    root = tmp_path / "project"
    target = resolve_config_path(None, project_root=root)
    defaults = load_config(None, project_root=root)
    assert ensure_default_config(target) is True
    text = target.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert not any(line.lstrip().startswith("#") for line in text.splitlines())
    raw = yaml.safe_load(text)
    assert list(raw) == ["irc", "search", "wait", "retry", "logging", "database"]
    assert raw["irc"]["nick"] == "bookarr"
    assert raw["irc"]["realname"] == "Bookarr"
    assert raw["irc"]["allow_private_dcc"] is False
    assert raw["irc"]["networks"] == {
        "undernet": {"host": "irc.undernet.org", "port": 6667},
        "irchighway": {"host": "irc.irchighway.net", "port": 6667},
    }
    assert [channel["name"] for channel in raw["irc"]["channels"]] == ["#Bookz", "#ebooks"]
    assert all(
        set(channel) == {"name", "network", "search_command", "search_bot", "result_pattern"}
        for channel in raw["irc"]["channels"]
    )
    assert raw["search"] == {"output_dir": "downloads"}
    assert raw["wait"] == {
        "search_seconds": 10.0,
        "download_seconds": 10.0,
        "search_reply_seconds": 30.0,
        "dcc_offer_seconds": 60.0,
        "dcc_idle_seconds": 120.0,
    }
    assert raw["retry"] == {
        "pack_retries": 3,
        "pack_backoff_seconds": 10.0,
        "join_retries": 3,
        "join_backoff_seconds": 30.0,
    }
    assert raw["logging"] == {"level": "INFO", "path": "logs/bookarr.log"}
    assert raw["database"] == {"path": "db/Bookarr.db"}
    assert load_config(str(target), project_root=root) == defaults


def test_ensure_default_config_creates_parents_and_never_overwrites(tmp_path):
    nested = tmp_path / "new" / "nested" / "bookarr.yaml"
    assert ensure_default_config(nested) is True
    assert nested.is_file()
    existing = tmp_path / "existing.yaml"
    existing.write_text("wait:\n  search_seconds: 4\n", encoding="utf-8")
    before = existing.read_bytes()
    assert ensure_default_config(existing) is False
    assert existing.read_bytes() == before


def test_ensure_default_config_does_not_overwrite_concurrent_creation(tmp_path, monkeypatch):
    target = tmp_path / "bookarr.yaml"
    original = "wait:\n  search_seconds: 4\n"
    target.write_text(original, encoding="utf-8")
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: False if self == target else real_exists(self))
    assert ensure_default_config(target) is False
    assert target.read_text(encoding="utf-8") == original


def test_ensure_default_config_errors_for_directory_and_blocked_parent(tmp_path):
    directory_target = tmp_path / "dir.yaml"
    directory_target.mkdir()
    with pytest.raises(ConfigError):
        ensure_default_config(directory_target)
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    with pytest.raises(ConfigError):
        ensure_default_config(blocked / "config.yaml")
    assert not (blocked / "config.yaml").exists()


def test_ensure_default_config_cleans_up_partial_file_on_write_failure(tmp_path, monkeypatch):
    target = tmp_path / "configs" / "bookarr.yaml"
    real_open = Path.open

    class FailingWriter:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def write(self, text):
            raise OSError("disk full")

    def fake_open(self, *args, **kwargs):
        if self == target and args and args[0] == "x":
            target.parent.mkdir(parents=True, exist_ok=True)
            real_open(self, "x", encoding="utf-8").close()
            return FailingWriter()
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fake_open)
    with pytest.raises(ConfigError):
        ensure_default_config(target)
    assert not target.exists()
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/unit/test_config.py::test_ensure_default_config_writes_full_plain_defaults \
  tests/unit/test_config.py::test_ensure_default_config_creates_parents_and_never_overwrites \
  tests/unit/test_config.py::test_ensure_default_config_does_not_overwrite_concurrent_creation \
  tests/unit/test_config.py::test_ensure_default_config_errors_for_directory_and_blocked_parent \
  tests/unit/test_config.py::test_ensure_default_config_cleans_up_partial_file_on_write_failure -v
```

Expected: FAIL with `ImportError: cannot import name 'ensure_default_config'` or missing behavior.

- [ ] **Step 3: Implement `ensure_default_config(path: Path) -> bool` in `src/bookarr/config.py`**

Use `path.exists()` first (`False` for regular existing file; `ConfigError` for non-file), create parents, serialize `_DEFAULTS` with `yaml.safe_dump(_DEFAULTS, sort_keys=False, default_flow_style=False)` ensuring a trailing newline, and open with `path.open("x", encoding="utf-8")`. On `FileExistsError` return `False` if `path.is_file()` else raise `ConfigError`; on other `OSError` unlink the newly created partial file and raise `ConfigError`. The create/cleanup sequence is:

```python
    target = Path(path)
    if target.exists():
        if not target.is_file():
            raise ConfigError(f"configuration path is not a regular file: {target}")
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        text = yaml.safe_dump(_DEFAULTS, sort_keys=False, default_flow_style=False)
        if not text.endswith("\n"):
            text += "\n"
    except OSError as exc:
        raise ConfigError(f"cannot prepare configuration file {target}: {exc}") from exc
    created = False
    try:
        with target.open("x", encoding="utf-8") as handle:
            created = True
            handle.write(text)
    except FileExistsError as exc:
        if target.is_file():
            return False
        raise ConfigError(f"configuration path is not a regular file: {target}") from exc
    except OSError as exc:
        if created:
            target.unlink(missing_ok=True)
        raise ConfigError(f"cannot write configuration file {target}: {exc}") from exc
    return True
```

- [ ] **Step 4: Run tests to verify they pass**

Run:

```bash
uv run pytest tests/unit/test_config.py -q
```

Expected: PASS.

---

### Task 3: Config nickname override

**Files:**

- Modify: `src/bookarr/config.py:159-171,614-631`
- Test: `tests/unit/test_config.py`

**Interfaces:**

- Consumes: `validate_nick`, `_as_str`, `ConfigOverrides`, `IrcConfig`.
- Produces: `ConfigOverrides.nick: str | None = None`; `_override_irc` sets `nick` to `validate_nick(_as_str(overrides.nick, "irc.nick"), "irc.nick")` when supplied, else keeps YAML/default nick.

- [ ] **Step 1: Write the failing test**

Add to `tests/unit/test_config.py`:

```python
def test_nick_override_precedence_and_validation(tmp_path):
    config_file = tmp_path / "nick.yaml"
    config_file.write_text("irc:\n  nick: from-yaml\n", encoding="utf-8")
    overridden = load_config(str(config_file), project_root=tmp_path, overrides=ConfigOverrides(nick="alice"))
    assert overridden.irc.nick == "alice"
    assert load_config(str(config_file), project_root=tmp_path).irc.nick == "from-yaml"
    assert load_config(None, project_root=tmp_path).irc.nick == "bookarr"
    for bad in ("", "   ", "bad/name", "a" * 31, "-leading", "bad\nnick", "b\u00f6okarr"):
        with pytest.raises(ConfigError):
            load_config(None, project_root=tmp_path, overrides=ConfigOverrides(nick=bad))
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/unit/test_config.py::test_nick_override_precedence_and_validation -v
```

Expected: FAIL because `ConfigOverrides` does not accept `nick`.

- [ ] **Step 3: Implement the override**

Add `nick: str | None = None` to `ConfigOverrides`. In `_override_irc`, compute:

```python
    nick = cfg.irc.nick
    if overrides.nick is not None:
        nick = validate_nick(_as_str(overrides.nick, "irc.nick"), "irc.nick")
```

Pass `nick=nick` to the returned `IrcConfig`.

- [ ] **Step 4: Run test to verify it passes**

Run:

```bash
uv run pytest tests/unit/test_config.py::test_nick_override_precedence_and_validation -v
```

Expected: PASS.

---

### Task 4: Top-level `--nick` CLI option

**Files:**

- Modify: `src/bookarr/cli.py:112-167`
- Modify: `README.md` (Options and YAML configuration sections)
- Test: `tests/unit/test_cli.py`

**Interfaces:**

- Consumes: `ConfigOverrides.nick` from Task 3.
- Produces: `cli(..., nick: str | None, ...)` with top-level `--nick` option; passes `nick=nick` into `ConfigOverrides`; adds `--nick` to `--help`.

- [ ] **Step 1: Write the failing test**

Add to `tests/unit/test_cli.py`:

```python
def test_nick_cli_option_precedence_and_invalid_values(tmp_path, monkeypatch):
    calls = []
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        calls.append(True)
        captured["nick"] = config.irc.nick
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    config_file = tmp_path / "config.yaml"
    config_file.write_text("irc:\n  nick: from-yaml\n", encoding="utf-8")
    opts = ["--config", str(config_file), *base_opts(tmp_path)]
    runner = CliRunner()

    overridden = runner.invoke(cli, [*opts, "--nick", "alice", "search", "--title", "T"])
    assert overridden.exit_code == 0 and captured["nick"] == "alice"

    from_yaml = runner.invoke(cli, [*opts, "search", "--title", "T"])
    assert from_yaml.exit_code == 0 and captured["nick"] == "from-yaml"

    default_missing = tmp_path / "missing.yaml"
    default_run = runner.invoke(cli, ["--config", str(default_missing), *base_opts(tmp_path), "search", "--title", "T"])
    assert default_run.exit_code == 0 and captured["nick"] == "bookarr"

    calls.clear()
    for bad in ("", "   ", "bad/name", "a" * 31, "-leading", "bad\nnick", "b\u00f6okarr"):
        result = runner.invoke(cli, [*base_opts(tmp_path), "--nick", bad, "search", "--title", "T"])
        assert result.exit_code == 1
        assert "Traceback" not in result.output
        assert isinstance(result.exception, SystemExit)
    assert calls == []
    assert "--nick" in runner.invoke(cli, ["--help"]).output
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/unit/test_cli.py::test_nick_cli_option_precedence_and_invalid_values -v
```

Expected: FAIL with `No such option: --nick`.

- [ ] **Step 3: Implement the CLI option**

Add a global option with `default=None` and help `"IRC nickname (overrides irc.nick; default bookarr)."` to the `@click.group` options, add `nick: str | None` to the `cli` signature, and pass `nick=nick` to `ConfigOverrides`. Update `README.md`:

- Add a global option bullet: `--nick <nick>`: IRC nickname overriding `irc.nick` (default `bookarr`); runtime-only and not written into generated config.
- In the YAML configuration section, note CLI flags (including `--nick`) override YAML values without rewriting the config file.

- [ ] **Step 4: Run test to verify it passes**

Run:

```bash
uv run pytest tests/unit/test_cli.py::test_nick_cli_option_precedence_and_invalid_values -v
```

Expected: PASS.

---

### Task 5: CLI config generation after input validation

**Files:**

- Modify: `src/bookarr/cli.py:14,42-47,112-182,223-241,294-312`
- Modify: `README.md` (Usage, Options, YAML configuration sections)
- Test: `tests/unit/test_cli.py`

**Interfaces:**

- Consumes: `resolve_config_path`, `ensure_default_config` from Task 1/Task 2; `logger`; `ConfigError`.
- Produces: `CliContext(config: AppConfig, config_path: str | None, project_root: Path)`; `_ensure_config_file(ctx: CliContext) -> None` writes defaults if missing after validation and logs `"Generated default configuration at {}"` at INFO; `search` and `backlog` call it after input/schedule validation and before repository/scheduler/IRC work.

- [ ] **Step 1: Write the failing tests and update existing test isolation**

Add imports `yaml` and `from loguru import logger` plus the autouse fixture to `tests/unit/test_cli.py`:

```python
import yaml
from loguru import logger

from bookarr.config import ConfigError


@pytest.fixture(autouse=True)
def isolated_project_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr("bookarr.cli.get_project_root", lambda: root)
    return root
```

Update `tests/unit/test_cli.py::test_relative_output_dir_resolves_against_project_root` to accept `isolated_project_root` and assert `captured["output_dir"] == (isolated_project_root / "relbooks").resolve()`.

Add these tests:

```python
def test_valid_search_generates_default_config_before_runner(tmp_path, monkeypatch, isolated_project_root):
    captured = {}
    logged = []

    def fake_run_search(config, queries, *, irc, repository):
        captured["exists"] = (isolated_project_root / "configs" / "bookarr.yaml").is_file()
        captured["nick"] = config.irc.nick
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    handler_id = logger.add(lambda message: logged.append(str(message)), level="INFO")
    try:
        result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    finally:
        logger.remove(handler_id)
    target = isolated_project_root / "configs" / "bookarr.yaml"
    assert result.exit_code == 0
    assert captured == {"exists": True, "nick": "bookarr"}
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["irc"]["nick"] == "bookarr"
    assert any("Generated default configuration" in message and str(target) in message for message in logged)


def test_search_with_nick_generates_default_bookarr(tmp_path, monkeypatch, isolated_project_root):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["nick"] = config.irc.nick
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["--nick", "alice", "search", "--title", "T"])
    target = isolated_project_root / "configs" / "bookarr.yaml"
    assert result.exit_code == 0 and captured["nick"] == "alice"
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["irc"]["nick"] == "bookarr"


def test_explicit_relative_config_generates_at_project_root_from_other_cwd(
    tmp_path, monkeypatch, isolated_project_root
):
    called = []
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: (called.append(True), RunSummary())[1])
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    result = CliRunner().invoke(cli, ["--config", "nested/custom.yaml", *base_opts(tmp_path), "search", "--title", "T"])
    target = isolated_project_root / "nested" / "custom.yaml"
    assert result.exit_code == 0 and called
    assert target.is_file()
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["irc"]["nick"] == "bookarr"
    assert not (other / "nested" / "custom.yaml").exists()


def test_existing_config_preserved_on_valid_run(tmp_path, monkeypatch, isolated_project_root):
    target = isolated_project_root / "configs" / "bookarr.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("wait:\n  search_seconds: 4\n", encoding="utf-8")
    before = target.read_bytes()
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["search_seconds"] = config.wait.search_seconds
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert result.exit_code == 0 and captured["search_seconds"] == 4.0
    assert target.read_bytes() == before


def test_invalid_and_help_invocations_do_not_generate_config(tmp_path, monkeypatch, isolated_project_root):
    called = []
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: called.append("search") or RunSummary())
    monkeypatch.setattr("bookarr.cli.run_backlog", lambda *a, **k: called.append("backlog") or RunSummary())
    monkeypatch.setattr("bookarr.cli.run_scheduled_backlog", lambda *a, **k: called.append("scheduled"))
    library = tmp_path / "lib"
    library.mkdir()
    cases = [
        (["--help"], 0),
        (["--version"], 0),
        (base_opts(tmp_path) + ["search"], 1),
        (base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", " "], 1),
        (base_opts(tmp_path) + ["backlog", "--library", str(tmp_path / "missing")], 1),
        (base_opts(tmp_path) + ["backlog", "--library", str(library), "--schedule", "bad cron"], 1),
        (base_opts(tmp_path) + ["--search-wait", "0", "search", "--title", "T"], 1),
    ]
    target = isolated_project_root / "configs" / "bookarr.yaml"
    for args, expected in cases:
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == expected, (args, result.output)
        assert not target.exists(), args
    assert called == []


def test_generation_failure_exits_1_before_runner(tmp_path, monkeypatch, isolated_project_root):
    called = []
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: called.append(True) or RunSummary())

    def fail_generation(path):
        raise ConfigError("cannot write configuration file")

    monkeypatch.setattr("bookarr.cli.ensure_default_config", fail_generation)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert result.exit_code == 1
    assert "cannot write configuration file" in result.output
    assert "Traceback" not in result.output
    assert isinstance(result.exception, SystemExit)
    assert called == []


def test_valid_backlog_and_schedule_generate_config_after_validation(tmp_path, monkeypatch, isolated_project_root):
    calls = []
    monkeypatch.setattr("bookarr.cli.run_backlog", lambda *a, **k: calls.append("backlog") or RunSummary())
    monkeypatch.setattr(
        "bookarr.cli.run_scheduled_backlog",
        lambda cron, job: calls.append(("schedule", cron, callable(job))),
    )
    library = tmp_path / "lib"
    library.mkdir()
    target = isolated_project_root / "configs" / "bookarr.yaml"
    runner = CliRunner()
    first = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(library)])
    assert first.exit_code == 0 and target.is_file() and calls == ["backlog"]
    target.unlink()
    second = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(library), "--schedule", "0 4 * * *"])
    assert second.exit_code == 0 and target.is_file()
    assert calls[-1] == ("schedule", "0 4 * * *", True)
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/unit/test_cli.py::test_valid_search_generates_default_config_before_runner \
  tests/unit/test_cli.py::test_search_with_nick_generates_default_bookarr \
  tests/unit/test_cli.py::test_explicit_relative_config_generates_at_project_root_from_other_cwd \
  tests/unit/test_cli.py::test_existing_config_preserved_on_valid_run \
  tests/unit/test_cli.py::test_invalid_and_help_invocations_do_not_generate_config \
  tests/unit/test_cli.py::test_generation_failure_exits_1_before_runner \
  tests/unit/test_cli.py::test_valid_backlog_and_schedule_generate_config_after_validation -v
```

Expected: FAIL because config files are not generated and `ensure_default_config` is not imported in `cli`.

- [ ] **Step 3: Implement CLI wiring**

In `src/bookarr/cli.py`:

1. Import `ensure_default_config` and `resolve_config_path` from `bookarr.config`.
2. Extend `CliContext`:

```python
@dataclass
class CliContext:
    """Shared Click context carrying the loaded configuration and config path."""

    config: AppConfig
    config_path: str | None
    project_root: Path
```

1. In the `cli` group callback use one project root for loading and store both fields:

```python
    root = get_project_root()
    try:
        config = load_config(config_path, project_root=root, overrides=overrides)
    except ConfigError as exc:
        click.echo(str(exc), err=True)
        raise click.exceptions.Exit(1) from exc
    ...
    ctx.obj = CliContext(config=config, config_path=config_path, project_root=root)
```

1. Add the helper:

```python
def _ensure_config_file(ctx: CliContext) -> None:
    """Generate the default config file if the target path is missing."""
    try:
        target = resolve_config_path(ctx.config_path, project_root=ctx.project_root)
        written = ensure_default_config(target)
    except ConfigError as exc:
        _fail(str(exc))
    if written:
        logger.info("Generated default configuration at {}", target)
```

1. In `search`, call `_ensure_config_file(ctx)` after `_search_config(ctx, output_dir)` and before `PackRepository(...)`.
2. In `backlog`, validate library paths and (when supplied) `_validate_schedule(schedule)`, then call `_ensure_config_file(ctx)` before starting `run_scheduled_backlog` or `_run_backlog_pass`.

Update `README.md`:

- Usage custom config paragraph: state Bookarr generates `configs/bookarr.yaml` with all built-in defaults on the first valid `search`/`backlog` run when missing; `--config PATH` creates that file (and parents) if missing; existing files are never overwritten; relative `--config` paths resolve against the project root.
- `--config <path>` option: default `configs/bookarr.yaml`; generated with defaults on first valid run if absent; existing files never overwritten; relative paths resolve against project root.
- YAML configuration intro: generated file contains all defaults as plain YAML (no comments), CLI flags are runtime overrides and are not persisted into a generated file; invalid command inputs, help/version and global config validation failures create no file.

- [ ] **Step 4: Run tests to verify they pass**

Run:

```bash
uv run pytest tests/unit/test_cli.py -q
```

Expected: PASS.

---

### Task 6: Ignore source-less NOTICE and CTCP IRC events

**Files:**

- Modify: `src/bookarr/irc_client.py:269-276`
- Test: `tests/unit/test_irc_client.py`

**Interfaces:**

- Consumes: `Event`, `_JaracoClientHandle._on_message`.
- Produces: private `_source_nick(event: Event) -> str | None`; `_dispatch_message(event: Event) -> None` and `_dispatch_ctcp(event: Event) -> None` only call `_on_message` when a non-empty source nick exists.

- [ ] **Step 1: Write the failing tests**

Add to `tests/unit/test_irc_client.py`:

```python
def test_source_less_notice_and_ctcp_events_are_ignored():
    handle = _JaracoClientHandle("undernet")
    messages = []
    handle.set_handlers(lambda sender, target, text: messages.append((sender, target, text)), lambda c: None)
    handle.client.on_privnotice(
        None, SimpleNamespace(source=None, target="AUTH", arguments=["*** Looking up your hostname..."])
    )
    handle.client.on_pubnotice(None, SimpleNamespace(source=SimpleNamespace(), target="#Bookz", arguments=["no nick"]))
    handle.client.on_privmsg(None, SimpleNamespace(source=None, target="bookarr", arguments=["hello"]))
    handle.client.on_ctcp(
        None,
        SimpleNamespace(
            source=None,
            target="bookarr",
            arguments=["DCC", "SEND raw.epub 127.0.0.1 5000 4"],
        ),
    )
    assert messages == []
    handle.client.on_pubnotice(
        None, SimpleNamespace(source=SimpleNamespace(nick="bot"), target="#Bookz", arguments=["sender notice"])
    )
    handle.client.on_privmsg(
        None, SimpleNamespace(source=SimpleNamespace(nick="bot"), target="bookarr", arguments=["hello"])
    )
    handle.client.on_ctcp(
        None,
        SimpleNamespace(
            source=SimpleNamespace(nick="bot"),
            target="bookarr",
            arguments=["DCC", "SEND raw.epub 127.0.0.1 5000 4"],
        ),
    )
    assert messages == [
        ("bot", "#Bookz", "sender notice"),
        ("bot", "bookarr", "hello"),
        ("bot", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4"),
    ]


def test_source_less_notice_does_not_stop_reactor(monkeypatch):
    handle = _JaracoClientHandle("undernet")
    processed = []
    disconnected = []
    handle.set_disconnect_handler(lambda: disconnected.append(True))

    def process_once(timeout=0):
        processed.append(timeout)
        handle.client.on_privnotice(
            None, SimpleNamespace(source=None, target="AUTH", arguments=["*** Looking up your hostname..."])
        )
        handle._stop_event.set()

    monkeypatch.setattr(handle.client, "connect", lambda *args, **kwargs: None)
    monkeypatch.setattr(handle.client.reactor, "process_once", process_once)
    handle.connect("irc.undernet.org", 6667, "bookarr", "Bookarr")
    assert handle._thread is not None
    handle._thread.join(timeout=1.0)
    assert processed
    assert disconnected == []
    handle.close()
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/unit/test_irc_client.py::test_source_less_notice_and_ctcp_events_are_ignored \
  tests/unit/test_irc_client.py::test_source_less_notice_does_not_stop_reactor -v
```

Expected: FAIL with `AttributeError: 'NoneType' object has no attribute 'nick'` (and reactor stop/disconnect in the second test).

- [ ] **Step 3: Implement the source guard**

Add helper and use it in both dispatch methods:

```python
def _source_nick(event: Event) -> str | None:
    source = getattr(event, "source", None)
    nick = getattr(source, "nick", None)
    return nick if isinstance(nick, str) and nick else None
```

In `_dispatch_message`: require `event.arguments`, get `nick = _source_nick(event)`; if `on_message` and nick and arguments, call `self._on_message(nick, event.target, event.arguments[0])`. In `_dispatch_ctcp`: require `event.arguments`, DCC marker (`str(event.arguments[0]).upper() == "DCC"`), and nick before joining arguments and calling `_on_message`. Keep NOTICE handler aliases unchanged.

- [ ] **Step 4: Run tests to verify they pass**

Run:

```bash
uv run pytest tests/unit/test_irc_client.py -q
```

Expected: PASS.

---

### Task 7: Clear registration rejection reporting and per-network failure tests

**Files:**

- Modify: `src/bookarr/irc_client.py:161-205,297-299,347-353`
- Modify: `README.md` (Defaults/notes)
- Test: `tests/unit/test_irc_client.py`
- Test: `tests/unit/test_cli.py`

**Interfaces:**

- Consumes: `_JaracoClientHandle` registration error handlers, `IrcConnectionManager.connect_all`, `_irc.nick`.
- Produces: `_JaracoClientHandle._nick: str` stored on `connect`; registration rejection warning includes network, connected nick (`"unknown"` if unavailable), and event type; manager registration-failure warning includes network and configured `self._irc.nick`; behavior remains close handle/pop/skip network/continue other networks with no reconnect or alternate nick.

- [ ] **Step 1: Write the failing tests**

Add to `tests/unit/test_irc_client.py`:

```python
from loguru import logger


def test_registration_rejection_logs_network_nick_and_reason_without_retry(monkeypatch):
    handle = _JaracoClientHandle("undernet")
    connect_calls = []
    monkeypatch.setattr(handle.client, "connect", lambda *a, **k: connect_calls.append((a, k)))
    monkeypatch.setattr(handle.client.reactor, "process_once", lambda timeout=0: None)
    disconnected = []
    handle.set_disconnect_handler(lambda: disconnected.append(True))
    logged = []
    handler_id = logger.add(lambda message: logged.append(str(message)), level="WARNING")
    try:
        handle.connect("irc.undernet.org", 6667, "alice", "Bookarr")
        for entry in handle.client.reactor.handlers["nicknameinuse"]:
            entry.callback(None, SimpleNamespace(type="nicknameinuse"))
    finally:
        logger.remove(handler_id)
        handle.close()
    assert disconnected
    assert len(connect_calls) == 1
    assert any("undernet" in message and "alice" in message and "nicknameinuse" in message for message in logged)


def test_manager_registration_rejection_warns_and_continues_other_network():
    class UnregisteredHandle(FakeHandle):
        def wait_registered(self, timeout=30.0):
            return False

    handle = UnregisteredHandle()
    other = FakeHandle()
    manager = IrcConnectionManager(
        make_irc(),
        RetryConfig(),
        handles={"undernet": handle, "other": other},
        timer_factory=lambda delay, callback: None,
    )
    logged = []
    handler_id = logger.add(lambda message: logged.append(str(message)), level="WARNING")
    try:
        manager.connect_all()
    finally:
        logger.remove(handler_id)
    assert handle.joined == [] and handle.closed
    assert other.joined == ["#ebooks"]
    assert manager.connected_networks() == {"other"}
    assert ("other", "#ebooks") in manager.available_channels()
    assert any("undernet" in message and "bookarr" in message for message in logged)
    manager.close()
```

Add to `tests/unit/test_cli.py`:

```python
def test_unavailable_network_failure_exits_2(tmp_path, monkeypatch, isolated_project_root):
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: RunSummary(unavailable_networks=1))
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert result.exit_code == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/unit/test_irc_client.py::test_registration_rejection_logs_network_nick_and_reason_without_retry \
  tests/unit/test_irc_client.py::test_manager_registration_rejection_warns_and_continues_other_network \
  tests/unit/test_cli.py::test_unavailable_network_failure_exits_2 -v
```

Expected: FAIL because rejection logs lack nick/reason detail (the network-continuation assertion should already hold, but the log assertion fails).

- [ ] **Step 3: Implement registration logging**

In `_JaracoClientHandle.__init__`, initialize `self._nick = ""`. In `connect`, set `self._nick = nick` before calling `self.client.connect(...)`. In `_on_registration_error`, replace the warning with:

```python
        reason = getattr(event, "type", "unknown")
        logger.warning(
            "{}: IRC registration rejected for nick {!r} ({})",
            self._network,
            self._nick or "unknown",
            reason,
        )
        self._dispatch_disconnect()
```

In `IrcConnectionManager.connect_all`, change the registration failure warning to include the configured nick:

```python
                logger.warning(
                    "IRC network {} registration failed or timed out for nick {!r}",
                    name,
                    self._irc.nick,
                )
```

Keep the existing close/pop/continue behavior and add no retry/alternate-nick path. In `README.md` defaults/notes, state that a rejected nickname reports registration failure with network/nick/reason and does not try alternate nicknames.

- [ ] **Step 4: Run tests to verify they pass**

Run:

```bash
uv run pytest tests/unit/test_irc_client.py tests/unit/test_cli.py -q
```

Expected: PASS.

---

## Final Verification

- [ ] Run the full Python gate on the completed tree:

```bash
uv run ruff check --fix .
uv run ruff format .
uv run mypy .
uv run pytest
```

Expected: ruff/mypy clean; all tests pass; coverage at or above 95%.

- [ ] Confirm no generated config was left in the repository root by the test suite:
  `test ! -e configs/bookarr.yaml` (the test fixture isolates project roots under `tmp_path`).

- [ ] Review documentation: `README.md` matches generated-config and `--nick` behavior; glossary/ADR/spec remain unchanged and committed.
