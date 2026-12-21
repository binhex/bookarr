import tomllib
from pathlib import Path

import pytest

from bookarr.cli import _DEFAULT_DB_PATH, _DEFAULT_LOGS_PATH
from bookarr.logger import create_logger
from bookarr.utils import get_project_root

pytestmark = pytest.mark.unit


def test_package_renamed_and_defaults_updated():
    root = get_project_root()
    assert f"{root}/db/Bookarr.db" == _DEFAULT_DB_PATH
    assert f"{root}/logs/bookarr.log" == _DEFAULT_LOGS_PATH
    assert (root / "downloads" / ".gitignore").exists()


def test_license_metadata_matches_shipped_license():
    root = get_project_root()
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    license_text = (root / "LICENSE").read_text(encoding="utf-8")
    assert project["project"]["license"] == "GPL-3.0-only"
    assert "GNU GENERAL PUBLIC LICENSE" in license_text
    assert "Version 3" in license_text


def test_scaffold_checks_work_from_foreign_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert Path(get_project_root(), "downloads", ".gitignore").exists()


def test_package_data_does_not_declare_missing_py_typed():
    root = get_project_root()
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    package_data = project["tool"]["setuptools"].get("package-data", {})
    assert not any("py.typed" in files for files in package_data.values())


def test_create_logger_accepts_bare_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    create_logger("{message}", log_level="INFO", log_path="bare.log")
    assert (tmp_path / "bare.log").exists()


def test_get_project_root_falls_back_to_cwd_when_not_checkout(tmp_path, monkeypatch):
    import bookarr.utils as utils

    fake = tmp_path / "inst" / "lib" / "python3.12" / "site-packages" / "bookarr" / "utils.py"
    fake.parent.mkdir(parents=True)
    fake.write_text("", encoding="utf-8")
    monkeypatch.setattr(utils, "__file__", str(fake))
    monkeypatch.chdir(tmp_path)
    assert utils.get_project_root() == Path.cwd()


def test_build_system_requires_setuptools_with_pep639_support():
    root = get_project_root()
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    requires = project["build-system"]["requires"]
    setuptools_req = next(req for req in requires if req.startswith("setuptools"))
    version = int(setuptools_req.split(">=")[1].split(".")[0])
    assert version >= 77


def test_unused_template_dependencies_removed():
    root = get_project_root()
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    deps = {dep.split(">=")[0].split("<")[0].split("==")[0].strip() for dep in project["project"]["dependencies"]}
    assert deps.isdisjoint({"backoff", "daemonize", "apprise", "requests", "urllib3"})


def test_key_text_files_end_with_newline():
    root = get_project_root()
    paths = [
        root / "LICENSE",
        root / ".gitignore",
        root / "configs" / ".gitignore",
        root / "db" / ".gitignore",
        root / "downloads" / ".gitignore",
        root / "logs" / ".gitignore",
    ]
    for path in paths:
        assert path.read_bytes().endswith(b"\n"), path


def test_root_gitignore_covers_generated_artifacts():
    lines = (get_project_root() / ".gitignore").read_text(encoding="utf-8").splitlines()
    expected_lines = {
        ".venv/",
        "__pycache__/",
        "*.py[cod]",
        ".pytest_cache/",
        ".mypy_cache/",
        ".ruff_cache/",
        ".coverage",
        ".coverage.*",
        "coverage.xml",
        "htmlcov/",
        "/searches/",
        ".scratch/",
        ".vscode/",
        "*.egg-info/",
        "progress.md",
    }
    for expected in sorted(expected_lines):
        assert expected in lines, expected
