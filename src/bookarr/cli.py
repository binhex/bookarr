"""Command-line interface for Bookarr."""

from __future__ import annotations

from dataclasses import dataclass, replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import click
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError

from bookarr.config import (
    ConfigError,
    ConfigOverrides,
    ensure_default_config,
    load_config,
    parse_csv_list,
    reject_controls,
    resolve_config_path,
    validate_cron,
)
from bookarr.db import PackRepository
from bookarr.irc_client import IrcConnectionManager
from bookarr.logger import create_logger
from bookarr.runner import RunSummary, run_backlog, run_search
from bookarr.scheduler import run_scheduled_backlog
from bookarr.search import Query
from bookarr.utils import get_project_root

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from typing import Any

    from bookarr.config import AppConfig

try:
    _VERSION = version("Bookarr")
except PackageNotFoundError:
    _VERSION = "unknown"

# Compute default database path (project_root/db/Bookarr.db)
_PROJECT_ROOT = get_project_root()
_DEFAULT_DB_PATH = f"{_PROJECT_ROOT}/db/Bookarr.db"
_DEFAULT_LOGS_PATH = f"{_PROJECT_ROOT}/logs/bookarr.log"

_LOG_FORMAT = "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>"


@dataclass
class CliContext:
    """Shared Click context carrying the loaded configuration, config path and project root."""

    config: AppConfig
    config_path: str | None
    project_root: Path


def _log_summary(run_name: str, summary: RunSummary) -> None:
    """Log the counters of a completed search or backlog run."""
    logger.info(
        "{} complete: queries={} candidates={} downloaded={} skipped_owned={} "
        "failed_packs={} failed_channels={} unavailable_networks={} failed_searches={}",
        run_name,
        summary.queries,
        summary.candidates,
        summary.downloaded,
        summary.skipped_owned,
        summary.failed_packs,
        summary.failed_channels,
        summary.unavailable_networks,
        summary.failed_searches,
    )


def _fail(message: str) -> NoReturn:
    """Print an error message to stderr and exit with status 1."""
    click.echo(message, err=True)
    raise click.exceptions.Exit(1)


def _handle_usage_error(exc: click.UsageError, standalone_mode: bool) -> NoReturn:
    if not standalone_mode:
        raise exc
    exc.show()
    raise SystemExit(1) from exc


def _handle_click_exception(exc: click.ClickException, standalone_mode: bool) -> NoReturn:
    if not standalone_mode:
        raise exc
    exc.show()
    raise SystemExit(exc.exit_code) from exc


def _handle_abort(exc: click.Abort, standalone_mode: bool) -> NoReturn:
    if not standalone_mode:
        raise exc
    click.echo("Aborted!", err=True)
    raise SystemExit(1) from exc


class BookarrGroup(click.Group):
    """Click group that reports usage errors with Bookarr's exit code 1."""

    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        **extra: Any,
    ) -> Any:
        """Run the group, mapping Click usage errors to exit status 1."""
        try:
            exit_code = super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                **extra,
            )
        except click.UsageError as exc:
            _handle_usage_error(exc, standalone_mode)
        except click.ClickException as exc:
            _handle_click_exception(exc, standalone_mode)
        except click.Abort as exc:
            _handle_abort(exc, standalone_mode)
        if standalone_mode:
            raise SystemExit(exit_code or 0)
        return exit_code or 0


@click.group(cls=BookarrGroup)
@click.version_option(version=_VERSION, prog_name="Bookarr")
@click.option(
    "--config",
    "config_path",
    default=None,
    help="Path to a YAML configuration file.",
)
@click.option(
    "--database-path",
    default=None,
    help="Path to the SQLite database file.",
)
@click.option(
    "--log-level",
    type=click.Choice(["DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR"], case_sensitive=False),
    default=None,
    help="Logging level for console and file output.",
)
@click.option(
    "--log-path",
    default=None,
    help="Path to the log file.",
)
@click.option("--search-wait", type=float, default=None, help="Seconds to wait after sending a search command.")
@click.option("--download-wait", type=float, default=None, help="Seconds to wait between download requests.")
@click.option(
    "--pack-retries",
    type=int,
    default=None,
    help="Number of retries per pack download (missing DCC offers and disallowed-format offers are not retried).",
)
@click.option("--join-retries", type=int, default=None, help="Number of retries when rejoining a channel.")
@click.option("--servers", default=None, help="Comma-separated network specifications (label=host:port).")
@click.option("--channels", default=None, help="Comma-separated channel specifications (channel@network).")
@click.option("--nick", default=None, help="IRC nickname (overrides irc.nick; default bookarr).")
@click.option(
    "--results-dir",
    default=None,
    help="Directory for saved search results files (overrides search.results_dir; default searches).",
)
@click.option(
    "--output-pattern",
    default=None,
    help="Download path pattern for saved books (overrides search.output_pattern; default %a/%a - %t.%e).",
)
@click.option(
    "--format",
    "formats",
    default=None,
    help="Comma-separated allowed download formats (overrides download.formats; default epub).",
)
@click.pass_context
def cli(
    ctx: click.Context,
    config_path: str | None,
    database_path: str | None,
    log_level: str | None,
    log_path: str | None,
    search_wait: float | None,
    download_wait: float | None,
    pack_retries: int | None,
    join_retries: int | None,
    servers: str | None,
    channels: str | None,
    nick: str | None,
    results_dir: str | None,
    output_pattern: str | None,
    formats: str | None,
) -> None:
    """Search and download e-books over IRC (XDCC) and maintain e-book libraries."""
    overrides = ConfigOverrides(
        database_path=database_path,
        log_level=log_level,
        log_path=log_path,
        search_wait=search_wait,
        download_wait=download_wait,
        pack_retries=pack_retries,
        join_retries=join_retries,
        servers=servers,
        channels=channels,
        nick=nick,
        results_dir=results_dir,
        output_pattern=output_pattern,
        formats=formats,
    )
    root = get_project_root()
    try:
        config = load_config(
            config_path,
            project_root=root,
            overrides=overrides,
        )
    except ConfigError as exc:
        click.echo(str(exc), err=True)
        raise click.exceptions.Exit(1) from exc

    try:
        create_logger(_LOG_FORMAT, config.logging.level, str(config.logging.path))
    except (OSError, ValueError) as exc:
        _fail(f"cannot initialise logging: {exc}")
    ctx.obj = CliContext(config=config, config_path=config_path, project_root=root)


def _parse_queries(author: str, title: str) -> list[Query]:
    try:
        authors = parse_csv_list(author) if author.strip() else []
        titles = parse_csv_list(title) if title.strip() else []
    except ConfigError as exc:
        _fail(str(exc))
    if not authors and not titles:
        _fail("at least one of --author or --title is required")
    return [Query("author", value) for value in authors] + [Query("title", value) for value in titles]


def _resolve_output_dir(ctx: CliContext, output_dir: str) -> Path:
    if not output_dir.strip():
        _fail("output directory must not be empty")
    try:
        reject_controls(output_dir, "output directory")
        path = Path(output_dir).expanduser()
        resolved = path.resolve() if path.is_absolute() else (ctx.project_root / path).resolve()
    except ConfigError as exc:
        _fail(str(exc))
    except (OSError, RuntimeError, ValueError) as exc:
        _fail(f"invalid output directory: {exc}")
    _validate_output_directory(resolved)
    return resolved


def _validate_output_directory(resolved: Path) -> None:
    try:
        if resolved.exists() and not resolved.is_dir():
            _fail(f"output directory is not a directory: {resolved}")
    except OSError as exc:
        _fail(f"invalid output directory: {exc}")


def _search_config(ctx: CliContext, output_dir: str | None) -> AppConfig:
    if output_dir is None:
        return ctx.config
    resolved = _resolve_output_dir(ctx, output_dir)
    return replace(ctx.config, search=replace(ctx.config.search, output_dir=resolved))


def _ensure_config_file(ctx: CliContext) -> None:
    """Generate the default config file if the target path is missing."""
    try:
        target = resolve_config_path(ctx.config_path, project_root=ctx.project_root)
        written = ensure_default_config(target)
    except ConfigError as exc:
        _fail(str(exc))
    if written:
        logger.info("Generated default configuration at {}", target)


@cli.command()
@click.option("--author", default="", help="Comma-separated author names to search for.")
@click.option("--title", default="", help="Comma-separated book titles to search for.")
@click.option(
    "--output-dir",
    default=None,
    help="Directory for downloaded books (overrides search.output_dir).",
)
@click.pass_obj
def search(ctx: CliContext, author: str, title: str, output_dir: str | None) -> None:
    """Search IRC channels for books and download matching packs."""
    queries = _parse_queries(author, title)
    config = _search_config(ctx, output_dir)
    _ensure_config_file(ctx)
    repository = PackRepository(config.database.path)
    try:
        summary = run_search(
            config,
            queries,
            irc=IrcConnectionManager(config.irc, config.retry),
            repository=repository,
        )
    except (OSError, SQLAlchemyError) as exc:
        _fail(f"search failed: {exc}")
    finally:
        repository.close()
    _log_summary("search", summary)
    if summary.had_failures:
        raise click.exceptions.Exit(2)


def _parse_library_paths(library: str) -> list[Path]:
    try:
        raw_paths = parse_csv_list(library)
    except ConfigError as exc:
        _fail(str(exc))
    library_paths: list[Path] = []
    for entry in raw_paths:
        try:
            path = Path(entry).expanduser()
        except (OSError, RuntimeError, ValueError) as exc:
            _fail(f"invalid library path {entry!r}: {exc}")
        library_paths.append(path)
    for path in library_paths:
        try:
            valid = path.exists() and path.is_dir()
        except OSError as exc:
            _fail(f"invalid library path {path}: {exc}")
        if not valid:
            _fail(f"library path does not exist or is not a directory: {path}")
    return library_paths


def _run_backlog_pass(config: AppConfig, library_paths: list[Path]) -> RunSummary:
    repository = PackRepository(config.database.path)
    try:
        return run_backlog(
            config,
            library_paths,
            irc=IrcConnectionManager(config.irc, config.retry),
            repository=repository,
        )
    finally:
        repository.close()


def _backlog_job(config: AppConfig, library_paths: list[Path]) -> Callable[[], None]:
    def job() -> None:
        try:
            summary = _run_backlog_pass(config, library_paths)
        except Exception:
            logger.exception("scheduled backlog run failed")
        else:
            _log_summary("backlog", summary)

    return job


def _validate_schedule(schedule: str) -> None:
    try:
        validate_cron(schedule)
    except ConfigError as exc:
        _fail(str(exc))


@cli.command()
@click.option("--library", required=True, help="Comma-separated library directory paths.")
@click.option("--schedule", default=None, help="Five-field cron expression for scheduled backlog runs.")
@click.pass_obj
def backlog(ctx: CliContext, library: str, schedule: str | None) -> None:
    """Backfill missing books in existing library directories."""
    library_paths = _parse_library_paths(library)
    config = ctx.config
    if schedule is not None:
        _validate_schedule(schedule)
    _ensure_config_file(ctx)
    if schedule is not None:
        run_scheduled_backlog(schedule, _backlog_job(config, library_paths))
        return
    try:
        summary = _run_backlog_pass(config, library_paths)
    except (OSError, SQLAlchemyError) as exc:
        _fail(f"backlog failed: {exc}")
    _log_summary("backlog", summary)
    if summary.had_failures:
        raise click.exceptions.Exit(2)


if __name__ == "__main__":
    cli()
