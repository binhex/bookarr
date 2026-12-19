import click
import pytest
from click.testing import CliRunner

from bookarr.cli import BookarrGroup, cli
from bookarr.runner import RunSummary
from bookarr.utils import get_project_root

pytestmark = pytest.mark.unit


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


def test_relative_output_dir_resolves_against_project_root(tmp_path, monkeypatch):
    captured = {}

    def fake_run_search(config, queries, *, irc, repository):
        captured["output_dir"] = config.search.output_dir
        return RunSummary(queries=1)

    monkeypatch.setattr("bookarr.cli.run_search", fake_run_search)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, base_opts(tmp_path) + ["search", "--title", "T", "--output-dir", "relbooks"])
    assert result.exit_code == 0
    assert captured["output_dir"] == (get_project_root() / "relbooks").resolve()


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
