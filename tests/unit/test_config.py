from pathlib import Path

import pytest
import yaml

from bookarr.config import (
    ChannelConfig,
    ConfigError,
    ConfigOverrides,
    NetworkConfig,
    ensure_default_config,
    load_config,
    parse_channels,
    parse_csv_list,
    parse_servers,
    resolve_config_path,
    validate_cron,
)

pytestmark = pytest.mark.unit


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
    assert cfg.search.output_pattern == "%a/%a - %t.%e"
    assert cfg.search.results_dir == tmp_path / "searches"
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


def test_invalid_wait_and_unknown_channel_network_raise(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("wait:\n  search_seconds: 0\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(bad), project_root=tmp_path)
    bad.write_text("irc:\n  channels:\n    - name: '#x'\n      network: nope\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(bad), project_root=tmp_path)


def test_load_config_empty_and_malformed_yaml(tmp_path):
    empty = tmp_path / "empty.yaml"
    empty.write_text("# empty\n", encoding="utf-8")
    assert load_config(str(empty), project_root=tmp_path).irc.nick == "bookarr"
    bad_syntax = tmp_path / "syntax.yaml"
    bad_syntax.write_text("wait: [1, 2\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(bad_syntax), project_root=tmp_path)
    non_mapping = tmp_path / "list.yaml"
    non_mapping.write_text("- item\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(non_mapping), project_root=tmp_path)


def test_load_config_rejects_invalid_values(tmp_path):
    invalid = [
        "irc: []\n",
        "unknown: 1\n",
        "irc:\n  nick: 5\n",
        "irc:\n  nick: '   '\n",
        "irc:\n  channels:\n    - name: '#x'\n      network: undernet\n      search_bot: 5\n",
        "irc:\n  networks:\n    undernet:\n      host: h\n      port: true\n",
        "wait:\n  search_seconds: true\n",
        "retry:\n  pack_retries: -1\n",
        "retry:\n  pack_backoff_seconds: -1\n",
        "irc:\n  networks:\n    undernet:\n      host: h\n      port: 70000\n",
        "logging:\n  level: 5\n",
        "logging:\n  level: NOPE\n",
        "database:\n  path: '   '\n",
        "database:\n  path: 5\n",
        "irc:\n  channels:\n    - name: '#x'\n      network: undernet\n      result_pattern: '['\n",
        "irc:\n  channels:\n    - name: '#x'\n      network: undernet\n      result_pattern: '(?P<pack>\\d+)'\n",
        "irc:\n  channels:\n    - name: '#x'\n      network: undernet\n      result_pattern: '(?P<pack>\\d+)(?P<filename>.+)(?P<extra>.)'\n",
        "irc:\n  networks:\n    ' ':\n      host: h\n",
        "irc:\n  networks:\n    newnet:\n      port: 6667\n",
        "irc:\n  channels: {}\n",
        "irc:\n  channels:\n    - network: undernet\n",
        "irc:\n  channels:\n    - name: '#x'\n",
        "irc:\n  channels:\n    - name: x\n      network: undernet\n",
    ]
    path = tmp_path / "bad.yaml"
    for text in invalid:
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)


def test_override_servers_must_cover_existing_channel_networks(tmp_path):
    with pytest.raises(ConfigError):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(servers="solo=host:7000"))


def test_parse_servers_and_channels_and_csv():
    servers = parse_servers("undernet=irc.undernet.org:6667,localhost")
    assert servers == {
        "undernet": NetworkConfig("irc.undernet.org", 6667),
        "default": NetworkConfig("localhost", 6667),
    }
    networks = {"undernet": NetworkConfig("h", 1), "default": NetworkConfig("d", 2)}
    channels = parse_channels("#x@undernet,#y", networks, ())
    assert [c.network for c in channels] == ["undernet", "default"]
    custom = ChannelConfig("#Bookz", "undernet", "@find {query}", "bot", r"(?P<pack>\d+) (?P<filename>.+)")
    preserved = parse_channels("#Bookz", {"undernet": NetworkConfig("h", 1)}, (custom,))
    assert preserved == (custom,)
    remapped = parse_channels("#Bookz@default", networks, (custom,))
    assert remapped == (ChannelConfig("#Bookz", "default", "@find {query}", "bot", custom.result_pattern),)
    with pytest.raises(ConfigError):
        parse_channels("#x", {"a": NetworkConfig("h", 1), "b": NetworkConfig("g", 2)}, ())
    with pytest.raises(ConfigError):
        parse_channels("#x@", networks, ())
    with pytest.raises(ConfigError):
        parse_channels("#x@nope", networks, ())
    with pytest.raises(ConfigError):
        parse_channels("x", networks, ())
    with pytest.raises(ConfigError):
        parse_csv_list("")
    with pytest.raises(ConfigError):
        parse_csv_list("a,,b")
    assert parse_csv_list(" a , b ") == ["a", "b"]
    with pytest.raises(ConfigError):
        parse_servers("a=,b=x")
    with pytest.raises(ConfigError):
        parse_servers("a=b=c")
    with pytest.raises(ConfigError):
        parse_servers("=host")
    with pytest.raises(ConfigError):
        parse_servers("a=h,a=g")
    with pytest.raises(ConfigError):
        parse_servers("a=h:x")
    with pytest.raises(ConfigError):
        parse_servers("a=h:70000")


def test_validate_cron():
    validate_cron("0 4 * * *")
    with pytest.raises(ConfigError):
        validate_cron("not a cron")
    with pytest.raises(ConfigError):
        validate_cron("   ")


def test_non_finite_wait_and_backoff_values_are_rejected(tmp_path):
    path = tmp_path / "bad.yaml"
    for content in (
        "wait:\n  search_seconds: .nan\n",
        "wait:\n  download_seconds: .inf\n",
        "retry:\n  pack_backoff_seconds: .nan\n",
        "retry:\n  join_backoff_seconds: .inf\n",
    ):
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ConfigError):
            load_config(None, project_root=tmp_path, overrides=ConfigOverrides(search_wait=bad))
        with pytest.raises(ConfigError):
            load_config(None, project_root=tmp_path, overrides=ConfigOverrides(download_wait=bad))


def test_allow_private_dcc_defaults_false_and_parses_bool(tmp_path):
    assert load_config(None, project_root=tmp_path).irc.allow_private_dcc is False
    custom = tmp_path / "custom.yaml"
    custom.write_text("irc:\n  allow_private_dcc: true\n", encoding="utf-8")
    assert load_config(str(custom), project_root=tmp_path).irc.allow_private_dcc is True
    custom.write_text("irc:\n  allow_private_dcc: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(custom), project_root=tmp_path)


def test_control_characters_and_unsafe_irc_values_are_rejected(tmp_path):
    with pytest.raises(ConfigError):
        parse_csv_list("A\nB")
    with pytest.raises(ConfigError):
        parse_csv_list("A\rB")
    path = tmp_path / "bad.yaml"
    invalid = [
        'irc:\n  nick: "bad\\nnik"\n',
        'irc:\n  realname: "bad\\u0000name"\n',
        'irc:\n  channels:\n    - name: "#Bad Chan"\n      network: undernet\n',
        'irc:\n  channels:\n    - name: "#Bad,Chan"\n      network: undernet\n',
        'irc:\n  channels:\n    - name: "#Bad\\nChan"\n      network: undernet\n',
        'irc:\n  channels:\n    - name: "#ok"\n      network: undernet\n      search_command: "@search {query}\\nQUIT"\n',
        'irc:\n  channels:\n    - name: "#ok"\n      network: undernet\n      search_bot: "bad bot"\n',
    ]
    for content in invalid:
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)
    with pytest.raises(ConfigError):
        parse_servers("bad host:7000")


def test_empty_and_duplicate_channels_rejected(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("irc:\n  channels: []\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(path), project_root=tmp_path)
    path.write_text(
        "irc:\n  channels:\n    - name: '#Bookz'\n      network: undernet\n"
        "    - name: '#bookz'\n      network: undernet\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError):
        load_config(str(path), project_root=tmp_path)
    networks = {"undernet": NetworkConfig("h", 1)}
    with pytest.raises(ConfigError):
        parse_channels("#Bookz,#bookz@undernet", networks, ())


def test_channel_overrides_preserve_settings_case_insensitively():
    defaults = (ChannelConfig("#Bookz", "undernet", "@find {query}", "bot", r"(?P<pack>\d+) (?P<filename>.+)"),)
    parsed = parse_channels("#bookz@undernet", {"undernet": NetworkConfig("h", 1)}, defaults)
    assert parsed[0].search_command == "@find {query}"
    assert parsed[0].search_bot == "bot"
    assert parsed[0].result_pattern == defaults[0].result_pattern


def test_tilde_paths_expand_to_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    path.write_text("database:\n  path: '~/data.db'\nlogging:\n  path: '~/logs/app.log'\n", encoding="utf-8")
    cfg = load_config(str(path), project_root=tmp_path / "proj")
    assert cfg.database.path == tmp_path / "data.db"
    assert cfg.logging.path == tmp_path / "logs" / "app.log"


def test_nick_validation_rejects_invalid_chars_and_length(tmp_path):
    path = tmp_path / "nick.yaml"
    for nick in ("bad/name", "a" * 31, "-leading"):
        path.write_text(f'irc:\n  nick: "{nick}"\n', encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)


def test_additional_invalid_config_branches(tmp_path):
    with pytest.raises(ConfigError):
        parse_csv_list(123)  # type: ignore[arg-type]
    with pytest.raises(ConfigError):
        parse_servers("=host")
    path = tmp_path / "bad.yaml"
    for content in (
        "irc:\n  networks:\n    1:\n      host: h\n",
        "irc:\n  networks:\n    net:\n      host: 'h h'\n",
        "irc:\n  channels:\n    - name: '#x'\n      network: undernet\n      search_bot: 'bad/name'\n",
    ):
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)


def test_parse_servers_invalid_unicode_and_long_ports_raise_config_error():
    with pytest.raises(ConfigError):
        parse_servers("host:\u00b2")
    with pytest.raises(ConfigError):
        parse_servers("host:" + "9" * 5000)


def test_config_path_expands_tilde(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "bookarr.yaml").write_text("wait:\n  search_seconds: 2\n", encoding="utf-8")
    cfg = load_config("~/bookarr.yaml", project_root=tmp_path / "proj")
    assert cfg.wait.search_seconds == 2.0


def test_resolve_path_rejects_control_characters(tmp_path):
    path = tmp_path / "bad.yaml"
    for section in ("database:\n  path:", "logging:\n  path:", "search:\n  output_dir:"):
        for value in ('"a\\x00b"', '"a\\nb"'):
            path.write_text(f"{section} {value}\n", encoding="utf-8")
            with pytest.raises(ConfigError):
                load_config(str(path), project_root=tmp_path)


def test_nick_validation_rejects_non_ascii(tmp_path):
    path = tmp_path / "nick.yaml"
    for nick in ("b\u00f6okarr", "bookarr\u0661", "caf\u00e9"):
        path.write_text(f'irc:\n  nick: "{nick}"\n', encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)
        path.write_text(
            f'irc:\n  channels:\n    - name: "#x"\n      network: undernet\n      search_bot: "{nick}"\n',
            encoding="utf-8",
        )
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)


def test_blank_search_command_is_normalized_to_auto_detect(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        'irc:\n  channels:\n    - name: "#x"\n      network: undernet\n      search_command: "   "\n',
        encoding="utf-8",
    )
    cfg = load_config(str(path), project_root=tmp_path)
    assert cfg.irc.channels[0].search_command == ""


def test_unresolvable_tilde_paths_raise_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config("~definitely_no_such_user_9f3c/c.yaml", project_root=tmp_path)
    path = tmp_path / "bad.yaml"
    for section in ("database:\n  path:", "logging:\n  path:", "search:\n  output_dir:"):
        path.write_text(f'{section} "~definitely_no_such_user_9f3c/x"\n', encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(str(path), project_root=tmp_path)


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


def test_ensure_default_config_writes_full_plain_defaults(tmp_path):
    root = tmp_path / "project"
    target = resolve_config_path(None, project_root=root)
    defaults = load_config(None, project_root=root)
    assert ensure_default_config(target) is True
    text = target.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert not any(line.lstrip().startswith("#") for line in text.splitlines())
    raw = yaml.safe_load(text)
    assert list(raw) == ["irc", "search", "download", "wait", "retry", "logging", "database"]
    assert raw["download"] == {"formats": ["epub"]}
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
    assert raw["search"] == {
        "output_dir": "downloads",
        "output_pattern": "%a/%a - %t.%e",
        "results_dir": "searches",
        "prioritize_good_users": True,
    }
    search_block = text.split("search:\n", 1)[1].split("download:\n", 1)[0]
    assert (
        search_block.index("output_dir:") < search_block.index("output_pattern:") < search_block.index("results_dir:")
    )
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


def test_config_path_oserror_becomes_config_error(tmp_path):
    too_long = tmp_path / ("a" * 300)
    with pytest.raises(ConfigError):
        load_config(str(too_long), project_root=tmp_path)
    with pytest.raises(ConfigError):
        ensure_default_config(too_long)


def test_ensure_default_config_cleanup_error_does_not_mask_config_error(tmp_path, monkeypatch):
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

    def fail_unlink(self, *args, **kwargs):
        raise OSError("cannot unlink")

    monkeypatch.setattr(Path, "open", fake_open)
    monkeypatch.setattr(Path, "unlink", fail_unlink)
    with pytest.raises(ConfigError):
        ensure_default_config(target)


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


def test_search_prioritize_good_users_defaults_true(tmp_path):
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.search.prioritize_good_users is True


def test_search_prioritize_good_users_can_be_disabled(tmp_path):
    (tmp_path / "bookarr.yaml").write_text("search:\n  prioritize_good_users: false\n", encoding="utf-8")
    cfg = load_config(str(tmp_path / "bookarr.yaml"), project_root=tmp_path)
    assert cfg.search.prioritize_good_users is False


@pytest.mark.parametrize("bad", ['"yes"', "1", "null"])
def test_search_prioritize_good_users_rejects_non_boolean(tmp_path, bad):
    path = tmp_path / "bad.yaml"
    path.write_text(f"search:\n  prioritize_good_users: {bad}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="search.prioritize_good_users must be a boolean"):
        load_config(str(path), project_root=tmp_path)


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
    with pytest.raises(ConfigError, match="download"):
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


@pytest.mark.parametrize("bad", ["", "   ", "epub,,mobi", "epub,", ",epub", "."])
def test_format_override_malformed_reports_format_option(tmp_path, bad):
    with pytest.raises(ConfigError, match="^--format must be a non-empty comma-separated list of formats$"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(formats=bad))


@pytest.mark.parametrize("bad", ["ep\nub", "epub\n", "\tepub"])
def test_format_override_rejects_control_characters(tmp_path, bad):
    with pytest.raises(ConfigError, match="--format must not contain control characters"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(formats=bad))


def test_format_override_unknown_value_names_option(tmp_path):
    with pytest.raises(ConfigError, match="--format must be one of: azw, azw3, epub, mobi, pdf"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(formats="epub,txt"))


def test_format_override_rejects_non_string(tmp_path):
    with pytest.raises(ConfigError, match="--format must be a string"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(formats=5))  # type: ignore[arg-type]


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


def test_search_rejects_unknown_key_after_results_dir(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("search:\n  results_dir: saved\n  bogus: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown key\\(s\\) in search: bogus"):
        load_config(str(path), project_root=tmp_path)


def test_search_output_pattern_default_custom_and_deep_merge(tmp_path):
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


def test_output_pattern_rejects_lone_surrogate(tmp_path):
    with pytest.raises(ConfigError, match="output_pattern must be valid UTF-8"):
        load_config(None, project_root=tmp_path, overrides=ConfigOverrides(output_pattern="%a/\udcff.%e"))
