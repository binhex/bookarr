import click
import pytest
import yaml
from click.testing import CliRunner

from bookarr.cli import BookarrGroup, cli
from bookarr.config import ConfigError
from bookarr.runner import RunSummary

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolated_project_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr("bookarr.cli.get_project_root", lambda: root)
    return root


def base_opts(tmp_path):
    return ["--database-path", str(tmp_path / "d.db"), "--log-path", str(tmp_path / "l.log")]


def test_help_and_input_errors(tmp_path):
    runner = CliRunner()
    assert runner.invoke(cli, ["--help"]).exit_code == 0
    result = runner.invoke(cli, base_opts(tmp_path) + ["search"])
    assert result.exit_code == 1 and "author" in result.output.lower()
    result = runner.invoke(cli, base_opts(tmp_path) + ["search", "--author", "a,,b"])
    assert result.exit_code == 1
    bad_config = tmp_path / "bad.yaml"
    bad_config.write_text("wait: [\n", encoding="utf-8")
    result = runner.invoke(cli, ["--config", str(bad_config), "search", "--title", "T"])
    assert result.exit_code == 1
    result = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(tmp_path / "missing")])
    assert result.exit_code == 1


def test_search_wires_queries_config_and_exit_codes(tmp_path, monkeypatch, isolated_project_root):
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
    assert captured["config"].search.results_dir == isolated_project_root / "searches"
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
    scheduled: dict[str, str | bool] = {}
    monkeypatch.setattr(
        "bookarr.cli.run_scheduled_backlog",
        lambda cron, job: scheduled.update(cron=cron, job=callable(job)),
    )
    result = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(lib), "--schedule", "0 4 * * *"])
    assert result.exit_code == 0 and scheduled["cron"] == "0 4 * * *" and scheduled["job"]
    bad = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(lib), "--schedule", "bad cron"])
    assert bad.exit_code == 1


def test_backlog_input_and_failure_exit_codes(tmp_path, monkeypatch):
    runner = CliRunner()
    assert runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", "a,,b"]).exit_code == 1
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    assert runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(file_path)]).exit_code == 1
    monkeypatch.setattr("bookarr.cli.run_backlog", lambda *a, **k: RunSummary(failed_packs=1))
    assert runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(tmp_path)]).exit_code == 2


def test_scheduled_backlog_job_runs_and_handles_errors(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    captured = {}
    jobs = []

    def fake_run_scheduled(cron, job):
        captured["cron"] = cron
        jobs.append(job)

    outcomes = [RunSummary(queries=2, downloaded=1), RuntimeError("boom")]

    def fake_run_backlog(config, library_paths, *, irc, repository):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        captured["summary"] = outcome
        return outcome

    monkeypatch.setattr("bookarr.cli.run_scheduled_backlog", fake_run_scheduled)
    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    runner = CliRunner()
    result = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(lib), "--schedule", "0 4 * * *"])
    assert result.exit_code == 0 and captured["cron"] == "0 4 * * *" and len(jobs) == 1
    jobs[0]()
    assert captured["summary"] == RunSummary(queries=2, downloaded=1)
    jobs[0]()
    assert outcomes == []


def test_relative_output_dir_resolves_against_project_root(tmp_path, monkeypatch, isolated_project_root):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["output_dir"] = config.search.output_dir
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", "relbooks"])
    assert result.exit_code == 0
    assert captured["output_dir"] == (isolated_project_root / "relbooks").resolve()


def test_control_chars_in_cli_query_exit_1(tmp_path, monkeypatch):
    called = []

    def fake_run_search(*args, **kwargs):
        called.append(True)
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--author", "A\nB"])
    assert result.exit_code == 1
    assert called == []


def test_click_usage_errors_exit_1(tmp_path):
    runner = CliRunner()
    missing = runner.invoke(cli, base_opts(tmp_path) + ["backlog"])
    assert missing.exit_code == 1
    bad_type = runner.invoke(cli, base_opts(tmp_path) + ["--pack-retries", "abc", "search", "--title", "T"])
    assert bad_type.exit_code == 1


def test_tilde_output_dir_expands_home(tmp_path, monkeypatch):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["output_dir"] = config.search.output_dir
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.setenv("HOME", str(tmp_path))
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", "~/books"])
    assert result.exit_code == 0
    assert captured["output_dir"] == tmp_path / "books"


def test_click_group_non_standalone_propagates_usage_error():
    with pytest.raises(click.UsageError):
        cli.main(["backlog"], prog_name="bookarr", standalone_mode=False)


def test_bookarr_group_maps_click_exception_and_abort(monkeypatch):
    class FailingGroup(BookarrGroup):
        def __init__(self, exc):
            super().__init__(name="failing", no_args_is_help=False)
            self._exc = exc

        def invoke(self, ctx):
            raise self._exc

    exc_group = FailingGroup(click.ClickException("bad"))
    with pytest.raises(SystemExit) as exc_info:
        exc_group.main([], prog_name="bookarr")
    assert exc_info.value.code == 1
    abort_group = FailingGroup(click.Abort())
    with pytest.raises(SystemExit) as exc_info:
        abort_group.main([], prog_name="bookarr")
    assert exc_info.value.code == 1
    with pytest.raises(click.Abort):
        abort_group.main([], prog_name="bookarr", standalone_mode=False)


def test_search_failed_searches_exit_code_2(tmp_path, monkeypatch):
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: RunSummary(failed_searches=1))
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert result.exit_code == 2


def test_output_dir_rejects_blank_and_file(tmp_path, monkeypatch):
    called = []

    def fake_run_search(*args, **kwargs):
        called.append(True)
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    runner = CliRunner()
    for value in ("", "   "):
        result = runner.invoke(cli, base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", value])
        assert result.exit_code == 1
    file_path = tmp_path / "file"
    file_path.write_text("x", encoding="utf-8")
    result = runner.invoke(cli, base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", str(file_path)])
    assert result.exit_code == 1
    assert called == []


def test_relative_output_dir_validates_against_project_root(tmp_path, monkeypatch):
    project_root = tmp_path / "proj"
    (project_root / "books").mkdir(parents=True)
    (tmp_path / "books").write_text("cwd file", encoding="utf-8")
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["output_dir"] = config.search.output_dir
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.get_project_root", lambda: project_root)
    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", "books"])
    assert result.exit_code == 0
    assert captured["output_dir"] == (project_root / "books").resolve()


def test_blank_database_and_log_paths_exit_1(tmp_path, monkeypatch):
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: RunSummary(queries=1))
    runner = CliRunner()
    db_blank = runner.invoke(
        cli, ["--database-path", "", "--log-path", str(tmp_path / "l.log"), "search", "--title", "T"]
    )
    assert db_blank.exit_code == 1
    assert "Traceback" not in db_blank.output
    log_blank = runner.invoke(
        cli, ["--database-path", str(tmp_path / "d.db"), "--log-path", "", "search", "--title", "T"]
    )
    assert log_blank.exit_code == 1
    assert "Traceback" not in log_blank.output


def test_unresolvable_tilde_cli_paths_exit_1(tmp_path, monkeypatch):
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: RunSummary(queries=1))
    runner = CliRunner()
    cases = [
        ["--config", "~definitely_no_such_user_9f3c/c.yaml", "search", "--title", "T"],
        base_opts(tmp_path) + ["--database-path", "~definitely_no_such_user_9f3c/x.db", "search", "--title", "T"],
        base_opts(tmp_path) + ["--log-path", "~definitely_no_such_user_9f3c/x.log", "search", "--title", "T"],
        base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", "~definitely_no_such_user_9f3c/books"],
        base_opts(tmp_path) + ["backlog", "--library", "~definitely_no_such_user_9f3c/lib"],
    ]
    for args in cases:
        result = runner.invoke(cli, args)
        assert result.exit_code == 1, args
        assert "Traceback" not in result.output, args
        assert isinstance(result.exception, SystemExit), args


def test_cli_rejects_control_chars_in_config_and_output_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: RunSummary(queries=1))
    runner = CliRunner()
    for args in (
        ["--config", "bad\x00name.yaml", "search", "--title", "T"],
        base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", "bad\x00dir"],
        base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", "bad\ndir"],
    ):
        result = runner.invoke(cli, args)
        assert result.exit_code == 1
        assert "Traceback" not in result.output
        assert isinstance(result.exception, SystemExit)


def test_cli_reports_directory_log_and_database_paths_cleanly(tmp_path):
    runner = CliRunner()
    log_dir_case = runner.invoke(
        cli, ["--database-path", str(tmp_path / "d.db"), "--log-path", str(tmp_path), "search", "--title", "T"]
    )
    assert log_dir_case.exit_code == 1
    assert "Traceback" not in log_dir_case.output
    assert isinstance(log_dir_case.exception, SystemExit)
    db_dir_case = runner.invoke(
        cli, ["--database-path", str(tmp_path), "--log-path", str(tmp_path / "l.log"), "search", "--title", "T"]
    )
    assert db_dir_case.exit_code == 1
    assert "Traceback" not in db_dir_case.output
    assert isinstance(db_dir_case.exception, SystemExit)


def test_cli_long_paths_exit_1_cleanly(tmp_path, monkeypatch):
    called = []

    def fake_run_search(*args, **kwargs):
        called.append(True)
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    long_name = "a" * 300
    cases = [
        ["--config", long_name, *base_opts(tmp_path), "search", "--title", "T"],
        [*base_opts(tmp_path), "search", "--title", "T", "--output-dir", long_name],
        [*base_opts(tmp_path), "backlog", "--library", long_name],
    ]
    runner = CliRunner()
    for args in cases:
        result = runner.invoke(cli, args)
        assert result.exit_code == 1, (args, result.output)
        assert "Traceback" not in result.output, args
        assert isinstance(result.exception, SystemExit), args
    assert called == []


def test_nick_cli_option_precedence_and_invalid_values(tmp_path, monkeypatch, isolated_project_root):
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
    assert default_missing.is_file()
    assert yaml.safe_load(default_missing.read_text(encoding="utf-8"))["irc"]["nick"] == "bookarr"

    calls.clear()
    for bad in ("", "   ", "bad/name", "a" * 31, "-leading", "bad\nnick", "b\u00f6okarr"):
        result = runner.invoke(cli, [*base_opts(tmp_path), "--nick", bad, "search", "--title", "T"])
        assert result.exit_code == 1
        assert "Traceback" not in result.output
        assert isinstance(result.exception, SystemExit)
    assert calls == []
    assert not (isolated_project_root / "configs" / "bookarr.yaml").exists()
    assert "--nick" in runner.invoke(cli, ["--help"]).output


def test_valid_search_generates_default_config_before_runner(tmp_path, monkeypatch, isolated_project_root):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["exists"] = (isolated_project_root / "configs" / "bookarr.yaml").is_file()
        captured["nick"] = config.irc.nick
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    target = isolated_project_root / "configs" / "bookarr.yaml"
    assert result.exit_code == 0
    assert captured == {"exists": True, "nick": "bookarr"}
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["irc"]["nick"] == "bookarr"
    assert "Generated default configuration" in result.output and str(target) in result.output


def test_valid_search_backfills_existing_config_before_runner(tmp_path, monkeypatch, isolated_project_root):
    target = isolated_project_root / "configs" / "bookarr.yaml"
    target.parent.mkdir(parents=True)
    original = "# keep backup\nsearch:\n  output_dir: books\n"
    target.write_text(original, encoding="utf-8")
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["pattern"] = config.search.output_pattern
        captured["output_dir"] = config.search.output_dir
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert result.exit_code == 0
    assert captured["pattern"] == "%a/%a - %t.%e"
    assert captured["output_dir"] == isolated_project_root / "books"
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert data["search"]["output_dir"] == "books"
    assert data["search"]["output_pattern"] == "%a/%a - %t.%e"
    assert target.with_name("bookarr.yaml.bak").read_text(encoding="utf-8") == original
    assert "Back-filled missing configuration defaults" in result.output and str(target.resolve()) in result.output


def test_invalid_usage_does_not_backfill_existing_config(tmp_path, isolated_project_root):
    target = isolated_project_root / "configs" / "bookarr.yaml"
    target.parent.mkdir(parents=True)
    original = "search:\n  output_dir: books\n"
    target.write_text(original, encoding="utf-8")
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search"])
    assert result.exit_code == 1
    assert target.read_text(encoding="utf-8") == original
    assert not target.with_name("bookarr.yaml.bak").exists()


def test_backfill_failure_warns_and_continues_runner(tmp_path, monkeypatch, isolated_project_root):
    target = isolated_project_root / "configs" / "bookarr.yaml"
    target.parent.mkdir(parents=True)
    original = "search:\n  output_dir: books\n"
    target.write_text(original, encoding="utf-8")
    called = []

    def fake_run_search(config, queries, *, irc, repository):
        called.append(True)
        return RunSummary(queries=1)

    def fail_copy(source, destination):
        raise OSError("permission denied")

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.setattr("bookarr.config.shutil.copy2", fail_copy)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert result.exit_code == 0 and called == [True]
    assert target.read_text(encoding="utf-8") == original
    assert "cannot back-fill configuration defaults" in result.output


def test_backfill_does_not_persist_cli_overrides(tmp_path, monkeypatch, isolated_project_root):
    target = isolated_project_root / "configs" / "bookarr.yaml"
    target.parent.mkdir(parents=True)
    original = "irc:\n  nick: from-yaml\nsearch:\n  output_dir: books\n"
    target.write_text(original, encoding="utf-8")
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["nick"] = config.irc.nick
        captured["formats"] = config.download.formats
        captured["pattern"] = config.search.output_pattern
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(
        cli,
        base_opts(tmp_path)
        + [
            "--nick",
            "alice",
            "--format",
            "mobi",
            "--output-pattern",
            "%t.%e",
            "search",
            "--title",
            "T",
        ],
    )
    assert result.exit_code == 0
    assert captured == {"nick": "alice", "formats": (".mobi",), "pattern": "%t.%e"}
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert data["irc"]["nick"] == "from-yaml"
    assert data["download"]["formats"] == ["epub"]
    assert data["search"]["output_pattern"] == "%a/%a - %t.%e"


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
    target = isolated_project_root / "nested" / "custom.yaml"
    captured = {}

    def fake_run_search(*args, **kwargs):
        captured["exists_at_run"] = target.is_file()
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    result = CliRunner().invoke(cli, ["--config", "nested/custom.yaml", *base_opts(tmp_path), "search", "--title", "T"])
    assert result.exit_code == 0
    assert captured["exists_at_run"] is True
    assert target.is_file()
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["irc"]["nick"] == "bookarr"
    assert not (other / "nested" / "custom.yaml").exists()


def test_explicit_absolute_config_generated_before_runner(tmp_path, monkeypatch, isolated_project_root):
    target = tmp_path / "custom-config.yaml"
    captured = {}

    def fake_run_search(*args, **kwargs):
        captured["exists_at_run"] = target.is_file()
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(cli, ["--config", str(target), *base_opts(tmp_path), "search", "--title", "T"])
    assert result.exit_code == 0 and captured["exists_at_run"] is True
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["irc"]["nick"] == "bookarr"


def test_existing_config_preserved_and_backfilled_on_valid_run(tmp_path, monkeypatch, isolated_project_root):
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
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert data["wait"]["search_seconds"] == 4
    assert data["search"]["output_pattern"] == "%a/%a - %t.%e"
    assert target.with_name("bookarr.yaml.bak").read_bytes() == before


def test_invalid_and_help_invocations_do_not_generate_config(tmp_path, monkeypatch, isolated_project_root):
    called = []

    def fake_run_search(*args, **kwargs):
        called.append("search")
        return RunSummary()

    def fake_run_backlog(*args, **kwargs):
        called.append("backlog")
        return RunSummary()

    def fake_run_scheduled(*args, **kwargs):
        called.append("scheduled")

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    monkeypatch.setattr("bookarr.cli.run_scheduled_backlog", fake_run_scheduled)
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

    def fake_run_search(*args, **kwargs):
        called.append(True)
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)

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
    calls: list[object] = []
    target = isolated_project_root / "configs" / "bookarr.yaml"

    def fake_run_backlog(*args, **kwargs):
        calls.append(("backlog", target.is_file()))
        return RunSummary()

    def fake_run_scheduled(cron, job):
        calls.append(("schedule", cron, callable(job), target.is_file()))

    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    monkeypatch.setattr("bookarr.cli.run_scheduled_backlog", fake_run_scheduled)
    library = tmp_path / "lib"
    library.mkdir()
    runner = CliRunner()
    first = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(library)])
    assert first.exit_code == 0 and calls == [("backlog", True)]
    target.unlink()
    second = runner.invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(library), "--schedule", "0 4 * * *"])
    assert second.exit_code == 0
    assert calls[-1] == ("schedule", "0 4 * * *", True, True)


def test_valid_backlog_backfills_existing_config_before_runner(tmp_path, monkeypatch, isolated_project_root):
    target = isolated_project_root / "configs" / "bookarr.yaml"
    target.parent.mkdir(parents=True)
    original = "search:\n  output_dir: books\n"
    target.write_text(original, encoding="utf-8")
    library = tmp_path / "lib"
    library.mkdir()
    captured = {}

    def fake_run_backlog(config, library_paths, *, irc, repository):
        captured["pattern"] = config.search.output_pattern
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["backlog", "--library", str(library)])
    assert result.exit_code == 0
    assert captured["pattern"] == "%a/%a - %t.%e"
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["search"]["output_pattern"] == "%a/%a - %t.%e"
    assert target.with_name("bookarr.yaml.bak").read_text(encoding="utf-8") == original


def test_invalid_backlog_does_not_backfill_existing_config(tmp_path, isolated_project_root):
    target = isolated_project_root / "configs" / "bookarr.yaml"
    target.parent.mkdir(parents=True)
    original = "search:\n  output_dir: books\n"
    target.write_text(original, encoding="utf-8")
    library = tmp_path / "lib"
    library.mkdir()
    for args in (
        base_opts(tmp_path) + ["backlog", "--library", str(tmp_path / "missing")],
        base_opts(tmp_path) + ["backlog", "--library", str(library), "--schedule", "bad cron"],
    ):
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 1
        assert target.read_text(encoding="utf-8") == original
        assert not target.with_name("bookarr.yaml.bak").exists()


def test_unavailable_network_failure_exits_2(tmp_path, monkeypatch, isolated_project_root):
    monkeypatch.setattr("bookarr.cli.run_search", lambda *a, **k: RunSummary(unavailable_networks=1))
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T"])
    assert result.exit_code == 2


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


def test_search_with_format_generates_default_bookarr(tmp_path, monkeypatch, isolated_project_root):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["formats"] = config.download.formats
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["--format", "mobi", "search", "--title", "T"])
    target = isolated_project_root / "configs" / "bookarr.yaml"
    assert result.exit_code == 0 and captured["formats"] == (".mobi",)
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["download"] == {"formats": ["epub"]}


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


def test_output_pattern_cli_option_reaches_config_for_both_modes(tmp_path, monkeypatch, isolated_project_root):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["search"] = config.search.output_pattern
        captured["search_output_dir"] = config.search.output_dir
        return RunSummary()

    def fake_run_backlog(config, library_paths, *, irc, repository):
        captured["backlog"] = config.search.output_pattern
        captured["backlog_output_dir"] = config.search.output_dir
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.setattr("bookarr.cli.run_backlog", fake_run_backlog)
    runner = CliRunner()
    result = runner.invoke(cli, base_opts(tmp_path) + ["--output-pattern", "%a/%t by %a.%e", "search", "--title", "T"])
    assert result.exit_code == 0 and captured["search"] == "%a/%t by %a.%e"
    assert captured["search_output_dir"] == isolated_project_root / "downloads"
    lib = tmp_path / "lib"
    lib.mkdir()
    result = runner.invoke(
        cli,
        base_opts(tmp_path) + ["--output-pattern", "%t.%e", "backlog", "--library", str(lib)],
    )
    assert result.exit_code == 0 and captured["backlog"] == "%t.%e"
    assert captured["backlog_output_dir"] == isolated_project_root / "downloads"
    target = isolated_project_root / "configs" / "bookarr.yaml"
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["search"]["output_pattern"] == "%a/%a - %t.%e"


def test_output_pattern_cli_with_search_output_dir_keeps_both(tmp_path, monkeypatch):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["pattern"] = config.search.output_pattern
        captured["output_dir"] = config.search.output_dir
        return RunSummary()

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    result = CliRunner().invoke(
        cli,
        base_opts(tmp_path)
        + ["--output-pattern", "%a/%t.%e", "search", "--title", "T", "--output-dir", str(tmp_path / "out")],
    )
    assert result.exit_code == 0
    assert captured["pattern"] == "%a/%t.%e"
    assert captured["output_dir"] == (tmp_path / "out").resolve()


def test_output_pattern_cli_option_validation_and_help(tmp_path):
    runner = CliRunner()
    assert "--output-pattern" in runner.invoke(cli, ["--help"]).output
    for bad in ("", "%x/%e", "%a/%t"):
        result = runner.invoke(cli, base_opts(tmp_path) + ["--output-pattern", bad, "search", "--title", "T"])
        assert result.exit_code == 1 and "output_pattern" in result.output
