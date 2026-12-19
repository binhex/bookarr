import pytest

from bookarr.config import (
    ChannelConfig,
    ConfigError,
    ConfigOverrides,
    NetworkConfig,
    load_config,
    parse_channels,
    parse_csv_list,
    parse_servers,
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


def test_explicit_missing_config_and_invalid_values_raise(tmp_path):
    with pytest.raises(ConfigError):
        load_config(str(tmp_path / "missing.yaml"), project_root=tmp_path)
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
