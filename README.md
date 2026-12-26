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

Bookarr generates `configs/bookarr.yaml` with all built-in defaults on the first valid `search` or `backlog` run if it is missing. On any valid `search` or `backlog` run where an existing file is missing built-in defaults, those defaults are back-filled, preserving existing values and saving the original as `<file>.bak` beside the resolved target file (an existing backup is kept unchanged; for a symlinked config the backup is named after the real target). Use `--config` to choose another path; a missing file is created there (including parent directories) after command inputs validate, and existing values in existing files are never overwritten. Relative `--config` paths resolve against the project root:

```bash
bookarr --config path/to/your-bookarr.yaml search --title "Dune"
```

## Options

Global options can be placed before the subcommand and override the YAML configuration and built-in defaults:

- `--config <path>`: YAML configuration file (defaults to `configs/bookarr.yaml`; generated with defaults on the first valid `search` or `backlog` run if absent; existing files have missing defaults back-filled on a valid run with the original copied to `<file>.bak` when no backup exists yet, while existing values are preserved; relative paths resolve against the project root).
- `--nick <nick>`: IRC nickname overriding `irc.nick` (default `bookarr`); runtime-only and not written into generated config.
- `--format <list>`: Comma-separated allowed download formats overriding `download.formats` (default `epub`); rejects unknown extensions.
- `--results-dir <path>`: directory for saved search results archives and their parsed JSON listings
  (default `searches` under the project root); overrides `search.results_dir` for both modes.
- `--output-pattern <pattern>`: Download path pattern for saved books; tokens `%a` (author), `%t` (title), `%e` (extension without leading dot) and `%%` (literal `%`); overrides `search.output_pattern` for both modes (default `%a/%a - %t.%e`; `%e` is required in the final path segment and other `%` sequences are rejected).
- `--database-path <path>`: SQLite database path (default `db/Bookarr.db`).
- `--log-level <level>`: `DEBUG`, `INFO`, `SUCCESS`, `WARNING` or `ERROR` (default `INFO`).
- `--log-path <path>`: log file path (default `logs/bookarr.log`).
- `--search-wait <seconds>` / `--download-wait <seconds>`: wait timers (default `10` seconds each).
- `--pack-retries <count>` / `--join-retries <count>`: retry counts (default `3` each); a pack request that receives no DCC offer within `dcc_offer_seconds` times out once and is not retried, and a DCC offer whose filename names a disallowed format is rejected once without retry.
- `--servers <spec>` / `--channels <spec>`: `--servers` replaces the network map (`host[:port]` is labelled `default`, or use `label=host[:port]`); without `--channels`, every configured channel's network must exist in the replacement map. `--channels` replaces the channel list with comma-separated `channel@network` entries (a bare channel uses `default` or the sole configured network), for example `--servers "undernet=irc.undernet.org:6667" --channels "#Bookz@undernet"`.

Subcommand options:

- `search`: `--author`, `--title` and `--output-dir` (default `downloads`).
- `backlog`: `--library` (required, comma-separated) and optional `--schedule` (cron expression).

Defaults:

- IRC networks: Undernet (`irc.undernet.org:6667`) and IRCHighWay (`irc.irchighway.net:6667`).
- IRC channels: Undernet `#Bookz` and IRCHighWay `#ebooks`, both using `@search {query}`.
- Waits: `10` seconds after sending a search and `10` seconds between download requests.
- No NickServ authentication, no TLS, and no passive or resumed DCC transfers.
- IRC nickname rejection: a rejected nickname (`nicknameinuse`, `erroneusnickname`, `nickcollision`) is reported with the network, nickname and rejection reason; Bookarr does not fall back to alternate nicknames, skips the failed network and continues other networks.
- DCC offers to loopback/private/link-local/multicast/reserved hosts are rejected by default.
- License: GPL-3.0-only (see `LICENSE`).
- Supported e-book extensions: `.epub`, `.mobi`, `.azw`, `.azw3`, `.pdf`.
- Download formats: only candidates whose extension is in `download.formats` are downloaded, with no fallback to another format; the default is `epub` only.
- Download path layout: with the default `search.output_pattern` (`%a/%a - %t.%e`), search downloads use the nested layout `downloads/<Author>/<Author> - <Title>.<ext>`, while backlog mode applies the pattern's final `/`-separated segment inside each library's author folder. The `%a` token expands to the Canonical author name: `Surname, Given` is reordered to `Given Surname`, whitespace and trailing format annotations are tidied, initials render as `J. K.`, multiple creators are joined with ` & `, metadata casing is kept, and in search mode a one-word resolved author takes the canonicalised spelling of the first matching author query (its all-lowercase words capitalised); existing downloaded files and folders are not renamed. A candidate whose candidate-derived destination is an existing regular file whose metadata matches the candidate's title/author is skipped before any download request is sent, keeping that file; the exact metadata-derived destination is still checked after transfer.
- Search results storage: downloaded search results archives are saved under `searches` with a parsed
  `.parsed.json` candidate listing beside each archive; save failures log a warning and never stop a search.

## YAML configuration

All options have built-in defaults; `configs/bookarr.yaml` is loaded automatically when present, or pass `--config <path>`. When missing, Bookarr generates it with all built-in defaults as plain YAML (no comments) on the first valid `search` or `backlog` run; when present, missing built-in defaults are back-filled recursively on any valid run where defaults are missing (including matching channel entries), preserving existing values and copying the original file to `<file>.bak` beside the resolved target file before rewriting it when no backup exists yet (an existing backup is kept; for a symlinked config the backup is named after the real target). The back-filled configuration is validated before any backup or rewrite, and the file is left unchanged if it is invalid. If the back-fill cannot be read, validated, backed up, or written, a warning is logged and the run continues with the loaded config/defaults. CLI flags (including `--nick`) are runtime overrides: they override YAML values for that run without writing the overrides into the config file. Failures during command input validation (queries, output directory, library paths, cron), `--help`/`--version`, and global config validation failures leave the config file unchanged. Startup failures detected only after validation and generation (for example an unwritable database path or directory) exit 1 and may leave the generated defaults file in place. This example matches the built-in defaults (lists replace defaults wholesale when set):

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
  output_pattern: "%a/%a - %t.%e"
  results_dir: searches
  prioritize_good_users: true  # try known good pack users first, known bad last within a title
download:
  formats:
    - epub  # ordered allowed download formats; earlier entries are tried first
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

Per-channel parsing controls: when `search_command` is empty, Bookarr sends `@search {query}` and auto-detects the search bot from the first parsed channel reply sender; private archives are not trusted from that channel-detected nick alone: with a configured `search_bot`, private archive offers from that nick are accepted; with an empty `search_bot`, acceptance requires a matching private notice observed from the sender this query (on custom channels the first valid private-notice sender). When set, `{query}` is replaced by the author/title. `result_pattern` can override reply parsing with named groups `pack`, `filename`, and optional `bot`; otherwise the built-in parser recognizes explicit pack markers (`#N`, `pack N`, `xdcc send #N`) plus a supported e-book filename. Results are filtered against the requested author/title using normalized text: archive filename formats such as `Author - Title`, `Author_-_Title`, `Title by Author`, leading `[Tag]` prefixes and pipe-separated hex hash prefixes are parsed, and author names match regardless of surname-first order, initials punctuation or comma-separated co-author lists (when every non-empty comma-separated co-author segment has at least two name words and does not end with a single-letter initial, so `el james` matches `James, E. L.`, and `TL Swan` matches a comma-separated co-author list containing `TL Swan`); candidates with no parsed author do not match an author query. When an author query has no eligible (allowed-format, unowned) full-author match and contains a two- or three-letter initials-like ASCII token (all uppercase, or containing no vowels `a,e,i,o,u,y` and not `and`), Bookarr retries the query once with those letters spaced out (`tl swan` becomes `t l swan`), replaces the first attempt only when the retry yields an eligible matching candidate (grouped against the retry query), and otherwise falls back to the first attempt. For channels whose search bot replies privately with a DCC `.txt`/`.zip` results archive (including `.txt.zip`, and the default `#Bookz` and `#ebooks` bots), Bookarr automatically downloads and extracts it, parses `!Bot filename` result lines, sends the `!Bot filename` trigger into the channel, and receives the resulting DCC book offer. Private archive offers are accepted from the configured `search_bot`, or with an empty `search_bot` from a private bot observed this query after a private notice mentioning the query with a `<<SearchBot>>` marker or `>> ... Searching for ...` wording: on the default channels the bot is pinned to `SearchOok` (`#Bookz`/undernet) or `Search` (`#ebooks`/irchighway) and other senders are rejected, while custom channels auto-detect the first valid notice sender. Custom-channel auto-detection is unauthenticated: anyone who sees the query can send a matching private notice and be trusted for that query, so set `search_bot` to pin the bot on untrusted networks. Without a configured `search_bot` the archive filename must start with `SearchBot_results_for_`; sender observations and seen archive offers reset per query, duplicate offers are ignored unless a prior attempt failed, and archives are ignored when `result_pattern` is configured. Private notices and archives are attributed to the channel whose pinned or observed bot matches the sender when unambiguous (including late replies from a pinned or already-observed bot), and otherwise to the channel currently being searched; on multi-channel networks delayed replies from unpinned custom bots can still be attributed to the next channel, so pin `search_bot` on multi-channel or untrusted networks. Candidate ordering within a title group tries known good pack users (completed packs minus failed packs > 0 for that network and bot) first and known bad users (score < 0) last, keeping title-group order and ordering by format-list position then arrival order inside each class; set `search.prioritize_good_users: false` to disable reliability-class ranking (format-list order still applies). After a bot times out with no DCC offer, later candidates from that bot are skipped while another responsive bot candidate is available for the title; if no responsive candidate remains, marked bots are still tried in order as a last resort, and a successful request clears that bot's unresponsive mark. Candidates whose extension is not in `download.formats` are dropped before grouping and never requested, so with the default of `epub` any `.mobi`, `.azw`, `.azw3` or `.pdf` candidate is skipped (`candidates=` still counts every parsed result). Inside each reliability class, the remaining candidates are ordered by position in `download.formats`. DCC offer suffixes are read after stripping trailing bracketed annotations and trailing punctuation, as the first token after the last dot (a dot followed by whitespace is not an extension); an offer equal to the candidate stem whose suffix is not a supported format is treated as extensionless, and a trailing bracket annotation naming a supported format is used when the stripped offer name has no suffix. IRC nicks are not authenticated: set `search_bot` to pin the bot on untrusted networks. Search commands, trusted search-bot notices, archive parsing, unresponsive-bot deferrals, and successful download requests are logged at `INFO`.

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
