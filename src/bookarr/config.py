"""Configuration loading, merging and validation for Bookarr."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import math
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from apscheduler.triggers.cron import CronTrigger
from loguru import logger

from bookarr.normalize import SUPPORTED_EXTENSIONS, sanitize_filename

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Any


_DEFAULT_PORT = 6667
_DEFAULT_SEARCH_COMMAND = "@search {query}"
_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR"})
_PATTERN_PIECE = re.compile(r"%%|%[ate]|[^%]+|%")

_DEFAULTS: dict[str, Any] = {
    "irc": {
        "nick": "bookarr",
        "realname": "Bookarr",
        "allow_private_dcc": False,
        "networks": {
            "undernet": {"host": "irc.undernet.org", "port": _DEFAULT_PORT},
            "irchighway": {"host": "irc.irchighway.net", "port": _DEFAULT_PORT},
        },
        "channels": [
            {
                "name": "#Bookz",
                "network": "undernet",
                "search_command": _DEFAULT_SEARCH_COMMAND,
                "search_bot": "",
                "result_pattern": "",
            },
            {
                "name": "#ebooks",
                "network": "irchighway",
                "search_command": _DEFAULT_SEARCH_COMMAND,
                "search_bot": "",
                "result_pattern": "",
            },
        ],
    },
    "search": {
        "output_dir": "downloads",
        "output_pattern": "%a/%a - %t.%e",
        "results_dir": "searches",
        "prioritize_good_users": True,
    },
    "download": {"formats": ["epub"]},
    "wait": {
        "search_seconds": 10.0,
        "download_seconds": 10.0,
        "search_reply_seconds": 30.0,
        "dcc_offer_seconds": 60.0,
        "dcc_idle_seconds": 120.0,
    },
    "retry": {
        "pack_retries": 3,
        "pack_backoff_seconds": 10.0,
        "join_retries": 3,
        "join_backoff_seconds": 30.0,
    },
    "logging": {"level": "INFO", "path": "logs/bookarr.log"},
    "database": {"path": "db/Bookarr.db"},
}


class ConfigError(ValueError):
    """Raised when configuration loading, parsing or validation fails."""


@dataclass(frozen=True)
class NetworkConfig:
    """IRC network endpoint."""

    host: str
    port: int = _DEFAULT_PORT


@dataclass(frozen=True)
class ChannelConfig:
    """IRC channel and its search command settings."""

    name: str
    network: str
    search_command: str = _DEFAULT_SEARCH_COMMAND
    search_bot: str = ""
    result_pattern: str = ""


@dataclass(frozen=True)
class IrcConfig:
    """IRC identity, networks, channels and DCC host policy."""

    nick: str
    realname: str
    networks: dict[str, NetworkConfig]
    channels: tuple[ChannelConfig, ...]
    allow_private_dcc: bool = False


@dataclass(frozen=True)
class SearchConfig:
    """Search mode output directory, output path pattern, results directory and candidate-ranking settings."""

    output_dir: Path
    output_pattern: str
    results_dir: Path
    prioritize_good_users: bool = True


@dataclass(frozen=True)
class DownloadConfig:
    """Format list of Allowed format extensions in lowercase dotted form."""

    formats: tuple[str, ...] = (".epub",)


@dataclass(frozen=True)
class WaitConfig:
    """Wait and timeout settings in seconds."""

    search_seconds: float = 10.0
    download_seconds: float = 10.0
    search_reply_seconds: float = 30.0
    dcc_offer_seconds: float = 60.0
    dcc_idle_seconds: float = 120.0


@dataclass(frozen=True)
class RetryConfig:
    """Retry counts and backoff bases."""

    pack_retries: int = 3
    pack_backoff_seconds: float = 10.0
    join_retries: int = 3
    join_backoff_seconds: float = 30.0


@dataclass(frozen=True)
class LoggingConfig:
    """Logging level and log file path."""

    level: str = "INFO"
    path: Path = Path("logs/bookarr.log")


@dataclass(frozen=True)
class DatabaseConfig:
    """SQLite database path."""

    path: Path


@dataclass(frozen=True)
class AppConfig:
    """Fully merged and validated application configuration."""

    irc: IrcConfig
    search: SearchConfig
    download: DownloadConfig
    wait: WaitConfig
    retry: RetryConfig
    logging: LoggingConfig
    database: DatabaseConfig


@dataclass(frozen=True)
class ConfigOverrides:
    """CLI option overrides applied on top of YAML and built-in defaults."""

    database_path: str | None = None
    log_level: str | None = None
    log_path: str | None = None
    search_wait: float | None = None
    download_wait: float | None = None
    pack_retries: int | None = None
    join_retries: int | None = None
    servers: str | None = None
    channels: str | None = None
    nick: str | None = None
    formats: str | None = None
    results_dir: str | None = None
    output_pattern: str | None = None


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


def _path_exists(path: Path, name: str) -> bool:
    try:
        return path.exists()
    except OSError as exc:
        raise ConfigError(f"cannot inspect {name} {path}: {exc}") from exc


def _path_is_file(path: Path, name: str) -> bool:
    try:
        return path.is_file()
    except OSError as exc:
        raise ConfigError(f"cannot inspect {name} {path}: {exc}") from exc


def _yaml_config_text(data: Mapping[str, Any]) -> str:
    text = yaml.safe_dump(data, sort_keys=False, default_flow_style=False)
    if not text.endswith("\n"):
        text += "\n"
    return text


def _default_config_text() -> str:
    return _yaml_config_text(_DEFAULTS)


def _config_list_identity(item: Mapping[str, Any]) -> tuple[str, str] | None:
    name = item.get("name")
    network = item.get("network")
    if isinstance(name, str) and isinstance(network, str):
        return network.casefold(), name.casefold()
    return None


def _collect_default_list_entries(defaults: list[Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    default_by_identity: dict[tuple[str, str], Mapping[str, Any]] = {}
    for item in defaults:
        if not isinstance(item, Mapping):
            continue
        identity = _config_list_identity(item)
        if identity is not None:
            default_by_identity.setdefault(identity, item)
    return default_by_identity


def _fill_list_item(item: dict[str, Any], default_by_identity: Mapping[tuple[str, str], Mapping[str, Any]]) -> bool:
    identity = _config_list_identity(item)
    if identity is None:
        return False
    default = default_by_identity.get(identity)
    if default is None:
        return False
    return _fill_missing_defaults(default, item)


def _fill_missing_list_defaults(defaults: list[Any], target: list[Any]) -> bool:
    default_by_identity = _collect_default_list_entries(defaults)
    changed = False
    for item in target:
        if isinstance(item, dict):
            changed = _fill_list_item(item, default_by_identity) or changed
    return changed


def _fill_default_entry(default: Any, target: dict[str, Any], key: str) -> bool:
    if key not in target:
        target[key] = copy.deepcopy(default)
        return True
    existing = target[key]
    if isinstance(default, Mapping) and isinstance(existing, dict):
        return _fill_missing_defaults(default, existing)
    if isinstance(default, list) and isinstance(existing, list):
        return _fill_missing_list_defaults(default, existing)
    return False


def _fill_missing_defaults(defaults: Mapping[str, Any], target: dict[str, Any]) -> bool:
    changed = False
    for key, default in defaults.items():
        changed = _fill_default_entry(default, target, key) or changed
    return changed


def _copy_owner(source: Path, target: Path) -> None:
    chown = getattr(os, "chown", None)
    if chown is None:
        return
    stat = source.stat()
    with contextlib.suppress(OSError, NotImplementedError):
        chown(target, stat.st_uid, stat.st_gid)


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_directory(path: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _rewrite_config_file(target: Path, text: str, expected_signature: tuple[int, int, bytes]) -> None:
    payload = text.encode("utf-8")
    staging: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=".bookarr-config-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            staging = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        shutil.copymode(target, staging)
        _copy_owner(target, staging)
        if _file_signature(target) != expected_signature:
            raise OSError("configuration file changed during back-fill")
        os.replace(staging, target)
        _fsync_directory(target.parent)
    except BaseException:
        if staging is not None:
            with contextlib.suppress(OSError):
                staging.unlink(missing_ok=True)
        raise


def _file_signature(path: Path) -> tuple[int, int, bytes]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, hashlib.sha256(path.read_bytes()).digest()


def _create_backup_exclusive(staging: Path, backup: Path, owner_source: Path) -> bool:
    try:
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        if not backup.is_file():
            raise OSError(f"backup path is not a regular file: {backup}") from exc
        return False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(staging.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        shutil.copystat(staging, backup)
        _copy_owner(owner_source, backup)
    except BaseException:
        with contextlib.suppress(OSError):
            backup.unlink(missing_ok=True)
        raise
    return True


def _backup_config_file(target: Path, expected_signature: tuple[int, int, bytes]) -> bool:
    backup = target.with_name(f"{target.name}.bak")
    if backup.exists():
        if backup.is_file():
            return False
        raise OSError(f"backup path is not a regular file: {backup}")
    staging: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=".bookarr-bak-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            staging = Path(handle.name)
        shutil.copy2(target, staging)
        _copy_owner(target, staging)
        if _file_signature(staging) != expected_signature:
            raise OSError("configuration file changed during back-up")
        _fsync_file(staging)
        created = False
        try:
            os.link(staging, backup)
            created = True
        except FileExistsError as exc:
            if not backup.is_file():
                raise OSError(f"backup path is not a regular file: {backup}") from exc
        except OSError:
            created = _create_backup_exclusive(staging, backup, target)
        _fsync_directory(target.parent)
        return created
    finally:
        if staging is not None:
            with contextlib.suppress(OSError):
                staging.unlink(missing_ok=True)


def _backfill_config_file(target: Path) -> bool:
    try:
        before = _file_signature(target)
        data = _load_yaml(target)
        if not _fill_missing_defaults(_DEFAULTS, data):
            return False
        _parse_config(data, target.parent)
        text = _yaml_config_text(data)
        if _file_signature(target) != before:
            raise OSError("configuration file changed during back-fill")
        created_backup = _backup_config_file(target, before)
        if _file_signature(target) != before:
            if created_backup:
                with contextlib.suppress(OSError):
                    target.with_name(f"{target.name}.bak").unlink(missing_ok=True)
            raise OSError("configuration file changed during back-fill")
        _rewrite_config_file(target, text, before)
    except (ConfigError, OSError, UnicodeError, yaml.YAMLError) as exc:
        logger.warning("cannot back-fill configuration defaults in {}: {}", target, exc)
        return False
    logger.info("Back-filled missing configuration defaults at {}", target)
    return True


def _write_new_config(target: Path, text: str) -> bool:
    created = False
    try:
        with target.open("x", encoding="utf-8") as handle:
            created = True
            handle.write(text)
    except FileExistsError as exc:
        if _path_is_file(target, "configuration path"):
            return False
        raise ConfigError(f"configuration path is not a regular file: {target}") from exc
    except OSError as exc:
        if created:
            with contextlib.suppress(OSError):
                target.unlink(missing_ok=True)
        raise ConfigError(f"cannot write configuration file {target}: {exc}") from exc
    return True


def ensure_default_config(path: Path) -> bool:
    """Write built-in defaults when path is absent; back-fill missing defaults when it exists.

    Returns True when the file was created or rewritten with missing defaults.
    """
    target = Path(path)
    if _path_exists(target, "configuration path"):
        if not _path_is_file(target, "configuration path"):
            raise ConfigError(f"configuration path is not a regular file: {target}")
        try:
            resolved = target.resolve()
        except (OSError, RuntimeError) as exc:
            raise ConfigError(f"cannot resolve configuration file {target}: {exc}") from exc
        return _backfill_config_file(resolved)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        text = _default_config_text()
    except OSError as exc:
        raise ConfigError(f"cannot prepare configuration file {target}: {exc}") from exc
    written = _write_new_config(target, text)
    if written:
        logger.info("Generated default configuration at {}", target)
    return written


def _load_yaml(path: Path) -> dict[str, Any]:
    """Read and parse a YAML mapping from path."""
    try:
        reject_controls(str(path), "configuration path")
        path = Path(path).expanduser()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"cannot resolve configuration file {path}: {exc}") from exc
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ConfigError(f"cannot read configuration file {path}: {exc}") from exc
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    if loaded is None:
        return {}
    if not isinstance(loaded, Mapping):
        raise ConfigError(f"configuration root in {path} must be a mapping")
    return dict(loaded)


def _deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-merge mappings; non-mapping values and lists replace base values."""
    merged: dict[str, Any] = copy.deepcopy(dict(base))
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(value, Mapping) and isinstance(existing, dict):
            merged[key] = _deep_merge(existing, value)
        else:
            merged[key] = value
    return merged


def _as_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{name} must be a mapping")
    return value


def _check_keys(mapping: Mapping[str, Any], allowed: set[str], name: str) -> None:
    unknown = [str(key) for key in mapping if key not in allowed]
    if unknown:
        raise ConfigError(f"unknown key(s) in {name}: {', '.join(sorted(unknown))}")


def reject_controls(value: str, name: str) -> str:
    """Reject control characters in a configuration or CLI string value."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ConfigError(f"{name} must not contain control characters")
    return value


def _as_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string")
    if not value.strip():
        raise ConfigError(f"{name} must not be empty")
    return reject_controls(value, name)


def _as_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string")
    return reject_controls(value, name)


_NICK_FIRST_SPECIAL = frozenset("[]\\`_^{}|")
_NICK_SPECIAL = _NICK_FIRST_SPECIAL | {"-"}


def _valid_first_nick_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalpha() or ch in _NICK_FIRST_SPECIAL)


def _valid_rest_nick_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in _NICK_SPECIAL)


def _invalid_nick_error(name: str) -> ConfigError:
    return ConfigError(f"{name} must be a valid IRC nickname (max 30 chars, starts with a letter or special character)")


def validate_nick(value: str, name: str) -> str:
    if not value:
        return value
    if len(value) > 30:
        raise _invalid_nick_error(name)
    if not _valid_first_nick_char(value[0]):
        raise _invalid_nick_error(name)
    if not all(_valid_rest_nick_char(ch) for ch in value[1:]):
        raise _invalid_nick_error(name)
    return value


def _validate_channel_name(value: str, name: str) -> str:
    if not value.startswith("#"):
        raise ConfigError(f"{name} must start with '#'")
    if any(ch.isspace() or ch == "," or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ConfigError(f"{name} must not contain whitespace, commas or control characters")
    return value


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be an integer")
    return int(value)


def _as_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be a boolean")
    return value


def _as_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")
    return float(value)


def _positive_float(value: Any, name: str) -> float:
    number = _as_float(value, name)
    if not math.isfinite(number) or number <= 0:
        raise ConfigError(f"{name} must be a finite number greater than 0")
    return number


def _non_negative_int(value: Any, name: str) -> int:
    number = _as_int(value, name)
    if number < 0:
        raise ConfigError(f"{name} must be greater than or equal to 0")
    return number


def _non_negative_float(value: Any, name: str) -> float:
    number = _as_float(value, name)
    if not math.isfinite(number) or number < 0:
        raise ConfigError(f"{name} must be a finite number greater than or equal to 0")
    return number


def _validate_port(value: Any, name: str) -> int:
    port = _as_int(value, name)
    if not 1 <= port <= 65535:
        raise ConfigError(f"{name} must be between 1 and 65535")
    return port


def _normalise_log_level(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string")
    level = value.strip().upper()
    if level not in _VALID_LOG_LEVELS:
        allowed = ", ".join(sorted(_VALID_LOG_LEVELS))
        raise ConfigError(f"{name} must be one of: {allowed}")
    return level


def _resolve_path(value: Any, name: str, project_root: Path) -> Path:
    if isinstance(value, Path):
        reject_controls(str(value), name)
        try:
            path = value.expanduser()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"{name} is not a valid path: {exc}") from exc
    elif isinstance(value, str):
        if not value.strip():
            raise ConfigError(f"{name} must not be empty")
        reject_controls(value, name)
        try:
            path = Path(value).expanduser()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"{name} is not a valid path: {exc}") from exc
    else:
        raise ConfigError(f"{name} must be a path string")
    return path if path.is_absolute() else project_root / path


def _validate_result_pattern(pattern: str, name: str) -> None:
    if not pattern:
        return
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise ConfigError(f"{name} is not a valid regex: {exc}") from exc
    groups = set(compiled.groupindex)
    missing = {"pack", "filename"} - groups
    if missing:
        raise ConfigError(f"{name} must define named group(s): {', '.join(sorted(missing))}")
    unsupported = groups - {"pack", "filename", "bot"}
    if unsupported:
        raise ConfigError(f"{name} defines unsupported named group(s): {', '.join(sorted(unsupported))}")


def _parse_network_label(label: object) -> str:
    if not isinstance(label, str) or not label.strip():
        raise ConfigError("irc.networks labels must be non-empty strings")
    if any(ch.isspace() or ch == "," or ord(ch) < 32 or ord(ch) == 127 for ch in label):
        raise ConfigError(f"irc.networks label {label!r} contains unsafe characters")
    return label


def _parse_network_entry(label: str, entry: Any) -> NetworkConfig:
    name = f"irc.networks.{label}"
    entry_map = _as_mapping(entry, name)
    _check_keys(entry_map, {"host", "port"}, name)
    if "host" not in entry_map:
        raise ConfigError(f"{name}.host is required")
    host = _as_str(entry_map["host"], f"{name}.host")
    if any(ch.isspace() for ch in host):
        raise ConfigError(f"{name}.host must not contain whitespace")
    port = _validate_port(entry_map.get("port", _DEFAULT_PORT), f"{name}.port")
    return NetworkConfig(host=host, port=port)


def _parse_networks(value: Any) -> dict[str, NetworkConfig]:
    raw = _as_mapping(value, "irc.networks")
    networks: dict[str, NetworkConfig] = {}
    for raw_label, entry in raw.items():
        label = _parse_network_label(raw_label)
        networks[label] = _parse_network_entry(label, entry)
    if not networks:
        raise ConfigError("irc.networks must define at least one network")
    return networks


def _required_channel_field(entry: Mapping[str, Any], key: str, name: str) -> str:
    if key not in entry:
        raise ConfigError(f"{name}.{key} is required")
    return _as_str(entry[key], f"{name}.{key}")


def _ensure_channel_unique(network: str, channel_name: str, name: str, seen: set[tuple[str, str]]) -> None:
    channel_key = (network, channel_name.casefold())
    if channel_key in seen:
        raise ConfigError(f"{name}.name duplicates channel {channel_name!r} on network {network!r}")
    seen.add(channel_key)


def _parse_search_command(entry: Mapping[str, Any], name: str) -> str:
    search_command = _as_text(entry.get("search_command", _DEFAULT_SEARCH_COMMAND), f"{name}.search_command")
    return "" if not search_command.strip() else search_command


def _parse_channel_entry(
    index: int,
    item: Any,
    networks: Mapping[str, NetworkConfig],
    allowed: set[str],
    seen: set[tuple[str, str]],
) -> ChannelConfig:
    name = f"irc.channels[{index}]"
    entry = _as_mapping(item, name)
    _check_keys(entry, allowed, name)
    channel_name = _validate_channel_name(_required_channel_field(entry, "name", name), f"{name}.name")
    network = _required_channel_field(entry, "network", name)
    if network not in networks:
        raise ConfigError(f"{name}.network references unknown network {network!r}")
    _ensure_channel_unique(network, channel_name, name, seen)
    search_command = _parse_search_command(entry, name)
    search_bot = validate_nick(_as_text(entry.get("search_bot", ""), f"{name}.search_bot"), f"{name}.search_bot")
    result_pattern = _as_text(entry.get("result_pattern", ""), f"{name}.result_pattern")
    _validate_result_pattern(result_pattern, f"{name}.result_pattern")
    return ChannelConfig(channel_name, network, search_command, search_bot, result_pattern)


def _parse_channels_data(value: Any, networks: Mapping[str, NetworkConfig]) -> tuple[ChannelConfig, ...]:
    if not isinstance(value, list):
        raise ConfigError("irc.channels must be a list")
    allowed = {"name", "network", "search_command", "search_bot", "result_pattern"}
    seen: set[tuple[str, str]] = set()
    channels = [_parse_channel_entry(index, item, networks, allowed, seen) for index, item in enumerate(value)]
    if not channels:
        raise ConfigError("irc.channels must define at least one channel")
    return tuple(channels)


def _parse_irc(value: Any) -> IrcConfig:
    section = _as_mapping(value, "irc")
    _check_keys(section, {"nick", "realname", "networks", "channels", "allow_private_dcc"}, "irc")
    nick = validate_nick(_as_str(section.get("nick"), "irc.nick"), "irc.nick")
    realname = _as_str(section.get("realname"), "irc.realname")
    allow_private_dcc = _as_bool(section.get("allow_private_dcc", False), "irc.allow_private_dcc")
    networks = _parse_networks(section.get("networks"))
    channels = _parse_channels_data(section.get("channels"), networks)
    return IrcConfig(
        nick=nick,
        realname=realname,
        networks=networks,
        channels=channels,
        allow_private_dcc=allow_private_dcc,
    )


def _parse_search(value: Any, project_root: Path) -> SearchConfig:
    section = _as_mapping(value, "search")
    _check_keys(section, {"output_dir", "output_pattern", "results_dir", "prioritize_good_users"}, "search")
    output_dir = _resolve_path(section.get("output_dir"), "search.output_dir", project_root)
    output_pattern = validate_output_pattern(section.get("output_pattern"), "search.output_pattern")
    results_dir = _resolve_path(section.get("results_dir"), "search.results_dir", project_root)
    prioritize = _as_bool(section.get("prioritize_good_users", True), "search.prioritize_good_users")
    return SearchConfig(
        output_dir=output_dir,
        output_pattern=output_pattern,
        results_dir=results_dir,
        prioritize_good_users=prioritize,
    )


def _validate_pattern_tokens(value: str, name: str) -> list[str]:
    pieces: list[str] = []
    for match in _PATTERN_PIECE.finditer(value):
        piece = match.group()
        if piece == "%":
            token = value[match.start() : match.start() + 2]
            raise ConfigError(f"{name} contains an unsupported token '{token}'")
        pieces.append(piece)
    return pieces


def validate_output_pattern(value: Any, name: str) -> str:
    """Validate a download path pattern and return it unchanged."""
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ConfigError(f"{name} must be valid UTF-8") from exc
    reject_controls(value, name)
    if not value.strip():
        raise ConfigError(f"{name} must not be empty")
    _validate_pattern_tokens(value, name)
    final_segment = value.rsplit("/", 1)[-1]
    if "%e" not in _validate_pattern_tokens(final_segment, name):
        raise ConfigError(f"{name} must contain %e in its final path segment")
    return value


def _pattern_component(value: str) -> str:
    return sanitize_filename(value.replace("\\", "_").replace("/", "_"))


def _truncate_pattern_segment(value: str, max_bytes: int = 255) -> str:
    truncated = value.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")
    return truncated.strip(" .") or "unknown"


def _truncate_pattern_prefix(value: str, max_bytes: int) -> str:
    truncated = value.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")
    return truncated.rstrip(" .") or "unknown"


def _expand_pattern_pieces(segment: str, author: str, title: str, extension: str) -> list[tuple[str, bool]]:
    values = {"%a": (author, False), "%t": (title, False), "%e": (extension, True), "%%": ("%", False)}
    return [values.get(match.group(), (match.group(), False)) for match in _PATTERN_PIECE.finditer(segment)]


def _extension_tail(pieces: list[tuple[str, bool]], final_index: int) -> tuple[str, str]:
    prefix = "".join(text for text, _ in pieces[:final_index])
    tail = "".join(text for text, _ in pieces[final_index:])
    if prefix.endswith("."):
        return prefix[:-1], f".{tail}"
    return prefix, tail


def _truncate_pattern_pieces(pieces: list[tuple[str, bool]]) -> str:
    expanded = "".join(text for text, _ in pieces)
    if len(expanded.encode("utf-8")) <= 255:
        return expanded
    extension_indexes = [index for index, (_, is_extension) in enumerate(pieces) if is_extension]
    if not extension_indexes:
        return _truncate_pattern_segment(expanded)
    prefix, tail = _extension_tail(pieces, extension_indexes[-1])
    tail_bytes = len(tail.encode("utf-8"))
    if tail_bytes > 255:
        return _truncate_pattern_segment(expanded)
    prefix = _truncate_pattern_prefix(prefix, 255 - tail_bytes)
    combined = prefix + tail
    if len(combined.encode("utf-8")) > 255:
        return _truncate_pattern_segment(expanded)
    return combined


def expand_output_pattern(
    pattern: str,
    *,
    author: str | None,
    title: str | None,
    extension: str,
    backlog: bool,
) -> Path:
    """Expand a download path pattern into the search path or backlog filename path."""
    author_value = _pattern_component(author or "Unknown Author")
    title_value = _pattern_component(title or "")
    template = pattern.rsplit("/", 1)[-1] if backlog else pattern
    expanded_segments: list[str] = []
    for segment in template.split("/"):
        expanded = _truncate_pattern_pieces(_expand_pattern_pieces(segment, author_value, title_value, extension))
        if not expanded and segment:
            expanded = "unknown"
        expanded_segments.append(expanded)
    if backlog:
        return Path(expanded_segments[0])
    return Path("/".join(expanded_segments))


def normalise_format(value: Any, name: str) -> str:
    """Return one Allowed format as a lowercase dotted extension."""
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string")
    reject_controls(value, name)
    text = value.strip().lower()
    if text.startswith("."):
        text = text[1:]
    if not text:
        raise ConfigError(f"{name} must not be empty")
    extension = f".{text}"
    if extension not in SUPPORTED_EXTENSIONS:
        allowed = ", ".join(sorted(ext.lstrip(".") for ext in SUPPORTED_EXTENSIONS))
        raise ConfigError(f"{name} must be one of: {allowed}")
    return extension


def normalise_formats(values: Any, name: str) -> tuple[str, ...]:
    """Validate a Format list and return its Allowed formats, deduped in order."""
    if not isinstance(values, (list, tuple)):
        raise ConfigError(f"{name} must be a list of formats")
    if not values:
        raise ConfigError(f"{name} must not be empty")
    formats: list[str] = []
    for value in values:
        extension = normalise_format(value, name)
        if extension not in formats:
            formats.append(extension)
    return tuple(formats)


def _parse_download(value: Any) -> DownloadConfig:
    section = _as_mapping(value, "download")
    _check_keys(section, {"formats"}, "download")
    raw = section.get("formats", _DEFAULTS["download"]["formats"])
    return DownloadConfig(formats=normalise_formats(raw, "download.formats"))


def _parse_wait(value: Any) -> WaitConfig:
    section = _as_mapping(value, "wait")
    keys = ("search_seconds", "download_seconds", "search_reply_seconds", "dcc_offer_seconds", "dcc_idle_seconds")
    _check_keys(section, set(keys), "wait")
    values = [_positive_float(section.get(key), f"wait.{key}") for key in keys]
    return WaitConfig(*values)


def _parse_retry(value: Any) -> RetryConfig:
    section = _as_mapping(value, "retry")
    _check_keys(
        section,
        {"pack_retries", "pack_backoff_seconds", "join_retries", "join_backoff_seconds"},
        "retry",
    )
    pack_retries = _non_negative_int(section.get("pack_retries"), "retry.pack_retries")
    pack_backoff = _non_negative_float(section.get("pack_backoff_seconds"), "retry.pack_backoff_seconds")
    join_retries = _non_negative_int(section.get("join_retries"), "retry.join_retries")
    join_backoff = _non_negative_float(section.get("join_backoff_seconds"), "retry.join_backoff_seconds")
    return RetryConfig(
        pack_retries=pack_retries,
        pack_backoff_seconds=pack_backoff,
        join_retries=join_retries,
        join_backoff_seconds=join_backoff,
    )


def _parse_logging(value: Any, project_root: Path) -> LoggingConfig:
    section = _as_mapping(value, "logging")
    _check_keys(section, {"level", "path"}, "logging")
    level = _normalise_log_level(section.get("level"), "logging.level")
    path = _resolve_path(section.get("path"), "logging.path", project_root)
    return LoggingConfig(level=level, path=path)


def _parse_database(value: Any, project_root: Path) -> DatabaseConfig:
    section = _as_mapping(value, "database")
    _check_keys(section, {"path"}, "database")
    path = _resolve_path(section.get("path"), "database.path", project_root)
    return DatabaseConfig(path=path)


def _parse_config(merged: Mapping[str, Any], project_root: Path) -> AppConfig:
    _check_keys(merged, {"irc", "search", "download", "wait", "retry", "logging", "database"}, "config")
    return AppConfig(
        irc=_parse_irc(merged.get("irc")),
        search=_parse_search(merged.get("search"), project_root),
        download=_parse_download(merged.get("download")),
        wait=_parse_wait(merged.get("wait")),
        retry=_parse_retry(merged.get("retry")),
        logging=_parse_logging(merged.get("logging"), project_root),
        database=_parse_database(merged.get("database"), project_root),
    )


def parse_csv_list(value: str) -> list[str]:
    """Split a comma-separated string into trimmed, non-empty entries."""
    if not isinstance(value, str):
        raise ConfigError("comma-separated value must be a string")
    if not value.strip():
        raise ConfigError("comma-separated value must not be empty")
    entries = [entry.strip() for entry in value.split(",")]
    if any(not entry for entry in entries):
        raise ConfigError("comma-separated value contains an empty entry")
    return [reject_controls(entry, "comma-separated value") for entry in entries]


def _parse_port(port_text: str, entry: str) -> int:
    port_text = port_text.strip()
    if not port_text.isascii() or not port_text.isdigit() or len(port_text) > 5:
        raise ConfigError(f"network entry {entry!r} has an invalid port")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ConfigError(f"network entry {entry!r} has an invalid port") from exc
    if not 1 <= port <= 65535:
        raise ConfigError(f"network entry {entry!r} has an invalid port")
    return port


def _parse_host_port(host_port: str, entry: str) -> NetworkConfig:
    host, sep, port_text = host_port.partition(":")
    host = host.strip()
    if not host:
        raise ConfigError(f"network entry {entry!r} has an empty host")
    if any(ch.isspace() for ch in host):
        raise ConfigError(f"network entry {entry!r} has a host with whitespace")
    port = _parse_port(port_text, entry) if sep else _DEFAULT_PORT
    return NetworkConfig(host=host, port=port)


def _split_server_entry(entry: str) -> tuple[str, str]:
    if "=" not in entry:
        return "default", entry
    label, _, host_port = entry.partition("=")
    if "=" in host_port:
        raise ConfigError(f"invalid network entry {entry!r}")
    label = label.strip()
    host_port = host_port.strip()
    if not label:
        raise ConfigError(f"network entry {entry!r} has an empty label")
    if any(ch.isspace() or ch == "," for ch in label):
        raise ConfigError(f"network entry {entry!r} has an invalid label")
    return label, host_port


def parse_servers(spec: str) -> dict[str, NetworkConfig]:
    """Parse a --servers specification into a network map."""
    servers: dict[str, NetworkConfig] = {}
    for entry in parse_csv_list(spec):
        label, host_port = _split_server_entry(entry)
        if label in servers:
            raise ConfigError(f"duplicate network label {label!r}")
        servers[label] = _parse_host_port(host_port, entry)
    return servers


def _resolve_channel_network(entry: str, networks: Mapping[str, NetworkConfig]) -> tuple[str, str]:
    if "@" in entry:
        name, _, network = entry.partition("@")
        name = name.strip()
        network = network.strip()
        if not network:
            raise ConfigError(f"channel entry {entry!r} has an empty network")
        if network not in networks:
            raise ConfigError(f"channel entry {entry!r} references unknown network {network!r}")
        return name, network
    if "default" in networks:
        return entry, "default"
    if len(networks) == 1:
        return entry, next(iter(networks))
    raise ConfigError(f"channel entry {entry!r} has no network and no default network exists")


def _channel_for(name: str, network: str, defaults: Sequence[ChannelConfig]) -> ChannelConfig:
    folded = name.casefold()
    exact = next(
        (channel for channel in defaults if channel.name.casefold() == folded and channel.network == network),
        None,
    )
    if exact is not None:
        return exact
    named = next((channel for channel in defaults if channel.name.casefold() == folded), None)
    if named is not None:
        return replace(named, network=network)
    return ChannelConfig(name, network)


def parse_channels(
    spec: str,
    networks: Mapping[str, NetworkConfig],
    defaults: Sequence[ChannelConfig],
) -> tuple[ChannelConfig, ...]:
    """Parse a --channels specification into channel configurations."""
    channels: list[ChannelConfig] = []
    seen: set[tuple[str, str]] = set()
    for entry in parse_csv_list(spec):
        name, network = _resolve_channel_network(entry, networks)
        _validate_channel_name(name, f"channel name {name!r}")
        key = (network, name.casefold())
        if key in seen:
            raise ConfigError(f"duplicate channel entry {entry!r}")
        seen.add(key)
        channels.append(_channel_for(name, network, defaults))
    return tuple(channels)


def validate_cron(expression: str) -> None:
    """Validate a five-field crontab expression."""
    if not isinstance(expression, str) or not expression.strip():
        raise ConfigError("cron expression must be a non-empty string")
    try:
        CronTrigger.from_crontab(expression)
    except ValueError as exc:
        raise ConfigError(f"invalid cron expression {expression!r}: {exc}") from exc


def _override_irc(cfg: AppConfig, overrides: ConfigOverrides) -> IrcConfig:
    networks = cfg.irc.networks
    if overrides.servers is not None:
        networks = parse_servers(overrides.servers)
    channels = cfg.irc.channels
    if overrides.channels is not None:
        channels = parse_channels(overrides.channels, networks, cfg.irc.channels)
    elif overrides.servers is not None:
        for channel in channels:
            if channel.network not in networks:
                raise ConfigError(f"channel {channel.name!r} references unknown network {channel.network!r}")
    nick = cfg.irc.nick
    if overrides.nick is not None:
        nick = validate_nick(_as_str(overrides.nick, "irc.nick"), "irc.nick")
    return IrcConfig(
        nick=nick,
        realname=cfg.irc.realname,
        networks=networks,
        channels=channels,
        allow_private_dcc=cfg.irc.allow_private_dcc,
    )


def _override_download(cfg: AppConfig, overrides: ConfigOverrides) -> DownloadConfig:
    if overrides.formats is None:
        return cfg.download
    if not isinstance(overrides.formats, str):
        raise ConfigError("--format must be a string")
    reject_controls(overrides.formats, "--format")
    try:
        entries = parse_csv_list(overrides.formats)
    except ConfigError as exc:
        raise ConfigError("--format must be a non-empty comma-separated list of formats") from exc
    if any(entry.strip(".") == "" for entry in entries):
        raise ConfigError("--format must be a non-empty comma-separated list of formats")
    return replace(cfg.download, formats=normalise_formats(entries, "--format"))


def _override_wait(cfg: AppConfig, overrides: ConfigOverrides) -> WaitConfig:
    search_seconds = cfg.wait.search_seconds
    if overrides.search_wait is not None:
        search_seconds = _positive_float(overrides.search_wait, "search_wait")
    download_seconds = cfg.wait.download_seconds
    if overrides.download_wait is not None:
        download_seconds = _positive_float(overrides.download_wait, "download_wait")
    return replace(cfg.wait, search_seconds=search_seconds, download_seconds=download_seconds)


def _override_retry(cfg: AppConfig, overrides: ConfigOverrides) -> RetryConfig:
    pack_retries = cfg.retry.pack_retries
    if overrides.pack_retries is not None:
        pack_retries = _non_negative_int(overrides.pack_retries, "pack_retries")
    join_retries = cfg.retry.join_retries
    if overrides.join_retries is not None:
        join_retries = _non_negative_int(overrides.join_retries, "join_retries")
    return replace(cfg.retry, pack_retries=pack_retries, join_retries=join_retries)


def _override_logging(cfg: AppConfig, overrides: ConfigOverrides, project_root: Path) -> LoggingConfig:
    level = cfg.logging.level
    if overrides.log_level is not None:
        level = _normalise_log_level(overrides.log_level, "log_level")
    path = cfg.logging.path
    if overrides.log_path is not None:
        path = _resolve_path(overrides.log_path, "log_path", project_root)
    return LoggingConfig(level=level, path=path)


def _override_database(cfg: AppConfig, overrides: ConfigOverrides, project_root: Path) -> DatabaseConfig:
    if overrides.database_path is None:
        return cfg.database
    return DatabaseConfig(path=_resolve_path(overrides.database_path, "database_path", project_root))


def _override_search(cfg: AppConfig, overrides: ConfigOverrides, project_root: Path) -> SearchConfig:
    if overrides.results_dir is None and overrides.output_pattern is None:
        return cfg.search
    results_dir = cfg.search.results_dir
    if overrides.results_dir is not None:
        results_dir = _resolve_path(overrides.results_dir, "results_dir", project_root)
    output_pattern = cfg.search.output_pattern
    if overrides.output_pattern is not None:
        output_pattern = validate_output_pattern(overrides.output_pattern, "output_pattern")
    return replace(cfg.search, results_dir=results_dir, output_pattern=output_pattern)


def _apply_overrides(cfg: AppConfig, overrides: ConfigOverrides, project_root: Path) -> AppConfig:
    return AppConfig(
        irc=_override_irc(cfg, overrides),
        search=_override_search(cfg, overrides, project_root),
        download=_override_download(cfg, overrides),
        wait=_override_wait(cfg, overrides),
        retry=_override_retry(cfg, overrides),
        logging=_override_logging(cfg, overrides, project_root),
        database=_override_database(cfg, overrides, project_root),
    )


def load_config(
    config_path: str | None,
    *,
    project_root: Path,
    overrides: ConfigOverrides | None = None,
) -> AppConfig:
    """Load configuration from YAML, built-in defaults and CLI overrides."""
    root = Path(project_root)
    target = resolve_config_path(config_path, project_root=root)
    data = _load_yaml(target) if _path_exists(target, "configuration path") else {}
    merged = _deep_merge(_DEFAULTS, data)
    cfg = _parse_config(merged, root)
    if overrides is not None:
        cfg = _apply_overrides(cfg, overrides, root)
    return cfg
