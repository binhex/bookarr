# Bookarr

This software is under *HEAVY* development right now, expect lack of documentation, major bugs and missing functionality.

## Description

Command-line tool to search and download e-books over IRC (XDCC) and maintain existing e-book libraries.

## Prerequisites

- [Python 3.12+](https://www.python.org/downloads/)
- [Astral uv](https://github.com/astral-sh/uv#installation)

## Quick start

### Installation

```bash
git clone https://github.com/binhex/Bookarr
cd Bookarr
uv venv --quiet
uv sync
source .venv/bin/activate
```

### Usage

Search mode looks for the given authors and titles:

```bash
bookarr search --author "Tolkien, Herbert" --title "Dune"
bookarr search --title "Dune" --output-dir /books/incoming
```

Backlog mode scans existing library directories for missing books:

```bash
bookarr backlog --library "/books/scifi,/books/fantasy"
```

Run backlog mode on a schedule with a five-field cron expression:

```bash
bookarr backlog --library "/books/scifi" --schedule "0 4 * * *"
```

Use a custom configuration file with `--config` (no config file is shipped by default; create one wherever you prefer):

```bash
bookarr --config path/to/your-bookarr.yaml search --title "Dune"
```

## Options

Global options can be placed before the subcommand and override the YAML configuration and built-in defaults:

- `--config <path>`: YAML configuration file (defaults to `configs/bookarr.yaml` when present).
- `--database-path <path>`: SQLite database path (default `db/Bookarr.db`).
- `--log-level <level>`: `DEBUG`, `INFO`, `SUCCESS`, `WARNING` or `ERROR` (default `INFO`).
- `--log-path <path>`: log file path (default `logs/bookarr.log`).
- `--search-wait <seconds>` / `--download-wait <seconds>`: wait timers (default `10` seconds each).
- `--pack-retries <count>` / `--join-retries <count>`: retry counts (default `3` each).
- `--servers <spec>` / `--channels <spec>`: `--servers` replaces the network map (`host[:port]` is labelled `default`, or use `label=host[:port]`); without `--channels`, every configured channel's network must exist in the replacement map. `--channels` replaces the channel list with comma-separated `channel@network` entries (a bare channel uses `default` or the sole configured network), for example `--servers "undernet=irc.undernet.org:6667" --channels "#Bookz@undernet"`.

Subcommand options:

- `search`: `--author`, `--title` and `--output-dir` (default `downloads`).
- `backlog`: `--library` (required, comma-separated) and optional `--schedule` (cron expression).

Defaults:

- IRC networks: Undernet (`irc.undernet.org:6667`) and IRCHighWay (`irc.irchighway.net:6667`).
- IRC channels: Undernet `#Bookz` and IRCHighWay `#ebooks`, both using `@search {query}`.
- Waits: `10` seconds after sending a search and `10` seconds between download requests.
- No NickServ authentication, no TLS, and no passive or resumed DCC transfers.
- DCC offers to loopback/private/link-local/multicast/reserved hosts are rejected by default.
- License: GPL-3.0-only (see `LICENSE`).
- Supported e-book extensions: `.epub`, `.mobi`, `.azw`, `.azw3`, `.pdf`.

## YAML configuration

All options have built-in defaults; `configs/bookarr.yaml` is loaded automatically when present, or pass `--config <path>`. CLI flags override YAML values. This example matches the built-in defaults (lists replace defaults wholesale when set):

```yaml
irc:
  nick: bookarr
  realname: Bookarr
  allow_private_dcc: false  # true allows loopback/private DCC offer hosts for local/private bots
  networks:
    undernet:
      host: irc.undernet.org
      port: 6667
    irchighway:
      host: irc.irchighway.net
      port: 6667
  channels:
    - name: "#Bookz"
      network: undernet
      search_command: "@search {query}"  # set to "" to enable search-bot auto-detection
      search_bot: ""                     # optional nick to send search commands via PM
      result_pattern: ""                 # optional regex with named groups pack, filename, optional bot
    - name: "#ebooks"
      network: irchighway
      search_command: "@search {query}"
      search_bot: ""
      result_pattern: ""
search:
  output_dir: downloads
wait:
  search_seconds: 10
  download_seconds: 10
  search_reply_seconds: 30
  dcc_offer_seconds: 60
  dcc_idle_seconds: 120
retry:
  pack_retries: 3
  pack_backoff_seconds: 10
  join_retries: 3
  join_backoff_seconds: 30
logging:
  level: INFO
  path: logs/bookarr.log
database:
  path: db/Bookarr.db
```

Per-channel parsing controls: when `search_command` is empty, Bookarr sends `@search {query}` and auto-detects the search bot from the first parsed reply sender. When set, `{query}` is replaced by the author/title. `result_pattern` can override reply parsing with named groups `pack`, `filename`, and optional `bot`; otherwise the built-in parser recognizes explicit pack markers (`#N`, `pack N`, `xdcc send #N`) plus a supported e-book filename.

## Development

```bash
git clone https://github.com/binhex/Bookarr
cd Bookarr
uv venv --quiet
uv sync
source .venv/bin/activate
```

If you wish to perform linting on all files before committing (PR will not be
accepted if it does not pass all linting) then run `pre-commit run --all-files`.

## FAQ

WIP

___
If you appreciate my work, then please consider buying me a beer  :D

[![PayPal donation](https://www.paypal.com/en_US/i/btn/btn_donate_SM.gif)](https://www.paypal.com/cgi-bin/webscr?cmd=_s-xclick&hosted_button_id=MM5E27UX6AUU4)
