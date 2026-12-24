# Bookarr Design

Date: 2026-12-19
Status: Draft for user review
Amended by: [Good User Prioritisation Design](2026-12-21-good-user-prioritisation-design.md),
[Download Format Filter Design](2026-12-21-download-format-filter-design.md),
[Download Path Pattern Design](2026-12-23-download-path-pattern-design.md)

## Overview

Bookarr is a Python command-line application that discovers e-books on IRC through channel search
bots and downloads them over XDCC/DCC. It has two operating modes:

- **Search mode**: the user supplies comma-separated author names and/or book titles; Bookarr
  downloads all books by an author, or the specific requested title.
- **Backlog mode**: the user supplies comma-separated library paths; Bookarr detects the authors and
  existing books in each path, searches IRC for missing books by those authors and downloads them.

The project starts as a copy of the `AppName` Python framework template and is renamed and adapted
to Bookarr.

## Goals and Non-Goals

**Goals**

- Search by author and/or title from the CLI, with comma-separated values.
- Scan existing library paths, detect authors and owned books, and download missing books.
- Schedule backlog rechecks with a cron expression while also supporting one-shot runs.
- Configure all behaviour through CLI options and a YAML config file.
- Respect IRC flood limits by default: separate search/download waits defaulting to 10 seconds,
  configurable retries and join backoff.
- Reference default IRC networks/channels (`#Bookz` on Undernet, `#ebooks` on IRCHighWay),
  overridable with comma-separated lists.

**Non-goals**

- NickServ authentication or any account registration flow.
- Scraping external pack-list indexers; discovery uses channel search bots only.
- TLS connections, passive DCC, DCC resume of partial files, or e-book format conversion.
- A web UI, metadata writing into library files, or live-network automated tests.

## Settled Decisions (from the grill)

| Decision | Rejected alternative(s) | Record |
| --- | --- | --- |
| Use `irc` (jaraco) for IRC connectivity; implement XDCC/DCC directly on sockets | `irc3`, `pydle`, raw sockets | [ADR 0001](../decisions/0001-irc-library.md) |
| Discover books by sending configurable commands to channel search bots | XDCC pack lists, external indexers | [ADR 0004](../decisions/0004-channel-search-bot.md) |
| Per-channel network map; defaults `#Bookz` on Undernet, `#ebooks` on IRCHighWay | Both channels on Undernet, Undernet only, all on IRCHighWay | This spec |
| Backlog author/title detection from embedded metadata with filename fallback | Path-only, metadata-only, directory-layout-only | This spec |
| CLI subcommands with named comma-separated options | Positional args, single `--mode`, repeatable flags | This spec |
| Ownership decided by normalized exact title (and author) match | Fuzzy threshold, exact raw string, no ownership check | [Glossary](../glossary.md) `Normalized match`, `Owned book`, `Missing book` |
| Scheduling with built-in APScheduler daemon; one-shot by default, `--schedule` starts daemon | External cron only, always daemon | [ADR 0002](../decisions/0002-scheduling.md) |
| Persist pack history and pending queue in SQLite via SQLAlchemy | History only, result cache, no database | [ADR 0003](../decisions/0003-pack-history-db.md) |
| Output layout mirrors existing libraries; search downloads use `search.output_pattern` (default nested `downloads/<Author>/<Author> - <Title>.<ext>`) and backlog uses its final segment | Author/Title everywhere, bot filename, flat only | [Download path pattern spec](2026-12-23-download-path-pattern-design.md), [ADR 0008](../decisions/0008-download-path-pattern.md) |
| Separate search/download waits (default 10s each) through one global serial request queue | One shared wait, per-channel waits, per-bot waits | This spec |
| Config default `configs/bookarr.yaml`; precedence CLI > YAML > built-in defaults | XDG path, auto-discovery, env-only | This spec |
| No NickServ support; configured nick only | Env password, plaintext YAML password, keyring | This spec |
| Multi-channel race resolved as first valid candidate within title-group order with serial fallback, unresponsive-bot deferral/last resort, and good-user ranking per the 2026-12-21 spec | Parallel requests to all bots, fastest search reply only, fixed channel priority | This spec |
| Search bot command configured per channel, with auto-detect fallback | Global template, always auto-detect, CLI-only pattern | This spec |
| Downloaded file named from embedded metadata, falling back to search result | Parsed search result only, bot filename, title only | This spec |
| 3 configurable in-run retries with exponential backoff, retried on later runs | Permanent failure after 3, one attempt per run, one attempt permanent | This spec |
| Title query matches exact normalized title, one download per title; author query downloads all books by author | Substring matches, all packs, fuzzy best match | This spec |
| On kick/ban: back off, rejoin, abandon channel after configurable retries (default 3) | Stop on first kick, immediate rejoin, abort whole run | This spec |
| Result replies parsed with per-channel pattern plus built-in default; unparseable lines logged and ignored | Fixed parser only, loose heuristic only, CLI pattern only | This spec |
| Filename fallback recognises `Author/Title.ext`, flat `Author - Title.ext`, and nested `Author/Author - Title.ext` | Folder only, flat only, no configurable layout pattern | [Download path pattern spec](2026-12-23-download-path-pattern-design.md); this spec |
| Each library path is evaluated independently for ownership | Global union, download once then copy | This spec |
| Search mode default destination is project-root `downloads/` | `~/Downloads/Bookarr`, CWD `./downloads`, require explicit dir | This spec |
| Metadata read with third-party parsers: `ebookmeta`, `mobi`, `pypdf` (confirmed by user) | Stdlib EPUB/MOBI + `pypdf`, stdlib only | This spec |

## Project Rename and Template Changes

The copied template keeps the following stale identifiers; all are renamed:

- `pyproject.toml`: `name = "Bookarr"`, description mentioning IRC e-book downloading, keywords
  updated, `[project.scripts]` becomes `bookarr = "bookarr.cli:cli"` (fixes the broken
  `cli.main:cli`), `[tool.ruff.lint.isort] known-first-party = ["bookarr"]`, pytest
  `--cov=src/bookarr`.
- Package directory `src/appname/` becomes `src/bookarr/`; all imports change accordingly.
- `src/bookarr/cli.py`: default database path `db/Bookarr.db`, default log path
  `logs/bookarr.log` (replaces `trimarr.log`), `AppName` occurrences replaced by `Bookarr`.
- `src/bookarr/logger.py`: module docstring updated from `trimarr`.
- `README.md`: title, description, usage examples for `bookarr`.
- `pyproject.toml` runtime dependencies gain `irc`, `ebookmeta`, `mobi`, `pypdf`. Existing
  template dependencies remain unless unused; `apscheduler`, `click`, `loguru`, `pyyaml`,
  `sqlalchemy` are used by this design.

## Configuration

Built-in defaults, matched by `configs/bookarr.yaml` when present:

```yaml
irc:
  nick: bookarr
  realname: Bookarr
  allow_private_dcc: false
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
      search_command: "@search {query}"
      search_bot: ""
      result_pattern: ""
    - name: "#ebooks"
      network: irchighway
      search_command: "@search {query}"
      search_bot: ""
      result_pattern: ""
search:
  output_dir: downloads
  output_pattern: "%a/%a - %t.%e"
  results_dir: searches
  prioritize_good_users: true
download:
  formats:
    - epub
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

- Relative paths (`search.output_dir`, `search.results_dir`, `logging.path`, `database.path`) resolve against the
  project root. The [config generation and IRC nickname design](2026-12-19-bookarr-config-nickname-design.md)
  supersedes `--config` handling: an explicit relative `--config` resolves against the project root,
  a missing target (explicit or default `configs/bookarr.yaml`) is generated with built-in defaults
  on the first valid command; an existing target has missing defaults back-filled on a valid run
  where defaults are missing, with existing values preserved and its original saved as
  `<file>.bak` when no backup exists yet.
- YAML partially overrides defaults (deep merge by key); lists such as `irc.channels` replace the
  default list wholesale.
- CLI options override YAML values.

## Command-Line Interface

Global options apply before the subcommand: `bookarr [GLOBAL OPTIONS] <mode> [MODE OPTIONS]`.

- `--config PATH`, `--database-path PATH`, `--log-level LEVEL`, `--log-path PATH`
- `--format LIST` — comma-separated allowed download formats replacing `download.formats`;
  default `epub` only
- `--results-dir PATH` — directory for saved search results archives and their parsed JSON
  listings, replacing `search.results_dir` (default `searches` under the project root)
- `--output-pattern PATTERN` — download path pattern replacing `search.output_pattern` for both
  modes; tokens `%a` (author), `%t` (title), `%e` (extension without leading dot) and `%%`
  (literal `%`), default `%a/%a - %t.%e`; search mode expands it below `search.output_dir`, while
  backlog mode applies only its final `/`-separated segment inside the library author folder
- `--search-wait SECONDS`, `--download-wait SECONDS`
- `--pack-retries N`, `--join-retries N`
- `--servers SPEC`, `--channels SPEC` — comma-separated overrides:
  - `--servers`: entries `host[:port]` (labelled `default`) or `network=host[:port]`; replaces the
    effective network map.
  - `--channels`: entries `#name` or `#name@network`; replaces the channel list. A bare channel
    attaches to network `default` if defined, else to the single configured network; otherwise it
    is a configuration error.

Mode subcommands:

- `bookarr search --author "A,B" --title "T1,T2" [--output-dir PATH]` — at least one of `--author`
  or `--title` is required. Both accept comma-separated lists; entries are trimmed and empty entries
  rejected.
- `bookarr backlog --library "/p1,/p2" [--schedule "CRON"]` — `--library` is required; every path
  must exist and be a directory. Without `--schedule` the command performs one backlog pass and
  exits. With `--schedule` it validates the cron expression and runs an APScheduler blocking daemon
  that fires backlog passes on that schedule (no immediate pass at startup).

Exit codes: `0` when all requested work completed; `1` for configuration, input, database, or
startup errors; `2` when the run completes but one or more channel or pack operations failed.

## Architecture and Components

Modules under `src/bookarr/`:

- `cli.py` — click group/subcommands, argument parsing, exit codes, logging setup.
- `config.py` — dataclasses for the config tree, YAML loading, deep-merge with defaults, CLI
  overlay, validation of networks/channels/waits/retries/cron, and `--servers`/`--channels` parsing.
- `normalize.py` — title/author normalization, `normalized match` comparison, filename oddities.
- `library.py` — scan a library path (or search output dir): enumerate supported files, read
  embedded metadata via `ebookmeta` (`.epub`), `mobi` (`.mobi`, `.azw`, `.azw3`), `pypdf` (`.pdf`),
  fall back to path/filename parsing for other extensions or failures; return per-library authors,
  owned books and existing author folders.
- `models.py`, `db.py` — SQLAlchemy model and repository for pack history/pending queue.
- `irc_client.py` — connection management over jaraco `irc` (`SimpleIRCClient`), channel joins,
  message capture, kick/ban detection, join backoff/abandon logic.
- `search.py` — build query requests, send channel search commands, collect replies until the
  reply window expires, parse candidates with per-channel regex or built-in default parser,
  auto-detect search bot fallback.
- `queue.py` — the global serial request queue and pacing (search/download waits, timeouts).
- `xdcc.py` — send pack request, receive CTCP `DCC SEND` offer, connect and stream file into a
  `.part` file with DCC ACKs, verify byte size, reject unsafe filenames.
- `runner.py` — orchestrate search and backlog runs: candidate filtering (dropping candidates
  whose extension is not in `download.formats`), ownership checks, pack selection (first valid
  candidate in title-group order, with good-user ranking inside each group when
  `search.prioritize_good_users` is enabled and format-list position then arrival order inside
  each class, and serial fallback, with no-DCC-offer bots deferred behind untried responsive
  candidates and tried in group order as a last resort; see the 2026-12-21 good-user prioritisation spec and the 2026-12-21
  download format filter spec), retries, download placement, run summary.
- `scheduler.py` — APScheduler `CronTrigger.from_crontab` daemon wiring around the backlog pass.
- `logger.py`, `utils.py` — existing template helpers, renamed.

Each module has one responsibility and communicates through plain dataclasses
(`Candidate`, `LibraryIndex`, `OwnedBook`, `Query`, `PackResult`) and the DB repository; IRC and
filesystem I/O sit behind `irc_client` and `library` interfaces so `runner`, `queue` and `search`
can be unit-tested with fakes.

## Domain Behaviour Rules

### Normalization and ownership

- Normalization: drop the file extension; Unicode NFKC; casefold; replace `&` with `and`; strip
  punctuation and replace it with a space; collapse whitespace; trim. Articles are kept.
- A library book's title/author come from embedded metadata when both exist; otherwise from
  filename parsing: folder layout `Author/Title.ext` gives author and title, with a trailing
  `- <author>` segment that repeats the folder author dropped from the title; the nested download
  layout `Author/Author - Title.ext` uses the parsed filename title when the parsed filename author
  matches the folder author, and otherwise falls back to the folder layout rules; flat filename
  fallback shares filename parsing with search results: underscores become spaces, trailing
  format annotations such as `(epub)`, `(UK)` or `[retail]` are stripped from the whole stem and
  from parsed titles/authors, leading `[Tag]` prefixes and pipe-separated hex hash prefixes are
  stripped, `Series - [Tag] - Title - Author` (one or more bracketed tag segments; title may
  contain ` - `) gives author/title, title-only `Series - [Tag] - Title` yields unknown author
  only when the prefix contains a digit or starts with `[` (and no `,`/`&`/`;`), and otherwise
  `Author - Title.ext` / `Author_-_Title.ext` splits on the first whitespace-hyphen-whitespace
  separator with any leading `[Tag] - ` segment(s) dropped from the title and a trailing
  `- <author>` segment that repeats the parsed author dropped from the title. When none apply the
  cleaned stem is the title with unknown author. `Title by Author` (both library fallback and
  search results) is parsed only when both title and author have at least two words and the
  author does not start with a stopword. Unrecognised layouts are logged and skipped.
- A candidate is an **owned book** when its normalized title equals an existing book's normalized
  title AND their authors match with order- and initials-tolerant alphanumeric keys (split on
  `&`, `;`, the word `and` and comma-separated co-author lists when every non-empty segment has at
  least two name words and does not end with a single-letter initial, with `Last, First` keys added
  alongside the original, all Unicode NFKC-folded) or either side has no author. Otherwise it is a
  **missing book**.

### Search mode

- For each `--author` query, candidates whose parsed author matches the query author through the
  same author matching are considered; candidates whose author is unknown never match an author
  query. One pack per distinct normalized title is requested. When no eligible (allowed-format,
  unowned) candidate matches the full author string (comma co-author matches do not count) and the
  query has an initials-like ASCII token of two or three letters (all uppercase, or containing no
  vowels `a,e,i,o,u,y`, and not `and`), Bookarr retries the author query with each such token split
  into spaced letters
  (for example `tl swan` becomes `t l swan`). Full-author matching compares the complete author
  lists after normalising `&`, `;`, `and` and comma co-author separators; a surname-first comma
  spelling with a compound surname (for example `Le Guin, Ursula K.`) is also compared as one
  author. Retry results replace the first attempt only when the retry contains an eligible
  (allowed-format, unowned) candidate matching the retry query; otherwise the first attempt is kept.
  Adopted retry results are grouped against the retry query; first-attempt results against the
  original query. Failures from a discarded retry do not count toward `failed_searches`. Both
  attempts' parsed candidates count toward `candidates=` and `skipped_owned`. Title queries never
  retry.
- For each `--title` query, candidates whose normalized title exactly equals the normalized query
  title are considered. Each `--author` value and each `--title` value is an independent query (no
  author/title pairing or cross-product). One pack per requested title is requested.
- Before requesting packs, the search output dir is scanned with the library scanner; candidates
  matching owned books there are skipped so repeat runs do not redownload. A pack already recorded
  as `completed` in the database is skipped only when its recorded filename matches the candidate
  and its destination still exists under the current target root.
- Search downloads are saved below the output dir using the expanded `search.output_pattern`
  (default `%a/%a - %t.%e`, producing `<Author>/<Author> - <Title>.<ext>`; author/title from
  embedded metadata after download, falling back to the candidate's parsed values).

### Backlog mode

- Each library path is scanned independently. Detected authors and owned books belong to that path
  only; missing books are downloaded into that same path.
- For every detected author, the search flow queries all configured channels and builds missing
  candidates for that author. Downloads go into the existing author folder in that library when
  one was detected, otherwise `<library>/<Author display name>/`.
- Files are named using the final `/`-separated segment of `search.output_pattern` inside that
  author folder (default `%a - %t.%e`, producing `<Author> - <Title>.<ext>`); author/title are from
  embedded metadata after download, falling back to the candidate values.

### Search bot interaction

- For each query and channel, the request is queued through the global queue. The command
  `search_command` (`{query}` replaced by the user/author/title text) is sent in-channel, or as a
  private message to `search_bot` when configured.
- Replies from the channel or bot are collected until `wait.search_reply_seconds` passes after the
  query. Parsing uses `result_pattern` (regex with named groups `pack`, `filename`, and optional
  `bot`, defaulting to the message sender) when set; otherwise the built-in default parser looks
  for a supported e-book filename token and an explicit pack number marker (`#N`, `pack N`,
  `xdcc send #N`).
- Auto-detect fallback: when a channel has no `search_command` configured, Bookarr sends the
  built-in in-channel command `@search {query}`; the sender of the first successfully parsed
  candidate reply is recorded as that channel's search bot for the run, and only messages from that
  nick are then parsed for that channel's results.
- Unparseable reply lines are logged at debug level and ignored. Candidates are deduplicated by
  `(network, bot, pack number)`.
- Live SearchBot private results archives: when a channel bot replies with a private DCC
  `.txt`/`.zip` results archive, Bookarr downloads it within the remaining reply window, enforces
  archive size (5 MiB), extracted-text (1 MiB), and member-count (20 `.txt` entries) caps, parses
  `!Bot filename` result lines, and sends each `!Bot filename` trigger to the channel. The
  downloaded archive is saved in the search results directory (`search.results_dir`, default
  `searches`) with a `.parsed.json` listing of every parsed candidate beside it. Archive offers
  are accepted from a configured `search_bot`, or with an empty `search_bot` from a private bot
  observed this query after a private notice mentioning the query with a `<<SearchBot>>` marker
  or `>> ... Searching for ...` wording: default
  channels pin the bot (`SearchOok` on `#Bookz`/undernet, `Search` on `#ebooks`/irchighway) and
  reject other senders, while custom channels auto-detect the first valid notice sender
  (unauthenticated: anyone who sees the query can send a matching private notice and be trusted
  for that query; pin `search_bot` on untrusted networks). Private notices and archives are
  attributed to the channel whose pinned or observed bot matches the sender when unambiguous
  (including late replies from a pinned or already-observed bot), and otherwise to the channel
  currently being searched; on multi-channel networks delayed replies from unpinned custom bots
  can still be attributed to the next channel, so pin `search_bot` on multi-channel or untrusted
  networks.
  Seen and warned offers reset per query; a failed download releases the offer claim for
  re-offer.

### Candidate selection and pack downloads

- When a title is missing and multiple bots/channels offer a candidate, Bookarr takes the first
  valid candidate in title-group order. Candidates whose extension is not in `download.formats`
  (default `[epub]`) are dropped before grouping and never requested. Within each title group,
  when `search.prioritize_good_users` is enabled (default), candidates are ordered known good
  pack users first, neutral next, known bad users last, and within each class by position in
  `download.formats` then arrival order; when disabled, format-list position then arrival order
  is used. Only if that request fails does it try the
  next candidate (serial fallback). After a bot returns no DCC offer within
  `wait.dcc_offer_seconds`, later candidates from that bot are skipped while another responsive
  bot candidate remains for that title; if none remains, marked bots are tried in order as a last
  resort, and a successful request clears that bot's unresponsive mark. No two pack requests for
  the same normalized title run concurrently.
- Default pack request message: `PRIVMSG <bot> :xdcc send #<pack>`. Live results-archive
  candidates instead send `PRIVMSG <channel> :!<bot> <filename>` to the channel and expect the
  resulting DCC book offer from that bot. DCC offers must arrive within `wait.dcc_offer_seconds`;
  transfers stall if no data arrives for `wait.dcc_idle_seconds`, and archive downloads are bounded
  by the remaining search reply window.
- Downloads are strictly sequential: one pack is requested and transferred to completion or
  failure before the next pack request is sent.
- Data is written to a `.part` temporary file in the destination directory and renamed only after
  the received byte count equals the offered size. Filenames from the bot are sanitised (no path
  components or control characters). Partial `.part` files are deleted on failure; DCC resume is
  not implemented.
- After a successful transfer, embedded metadata is read for final author/title naming. If the
  resolved destination file already exists, the new download is discarded and logged, never
  overwriting existing library files.
- If a pack request or transfer fails, it is retried up to `retry.pack_retries` times after the
  initial attempt (default 3 retries) with exponential backoff starting at
  `retry.pack_backoff_seconds` (default 10s: 10s, 20s, 40s), still subject to queue pacing. A
  pack that receives no DCC offer within `wait.dcc_offer_seconds` is not retried further; it is
  recorded `failed` after that attempt. A DCC offer whose filename names a disallowed download
  format is also rejected without retry and the pack is recorded `failed`. Any pack still failing
  is recorded `failed` with its last
  error and may be requested again on a later run when it appears in search results.

### IRC pacing, kicks and bans

- All outbound IRC requests (search commands and pack requests) pass through one global FIFO queue
  served by a single worker. Before dispatching a request of class `C` (search or download),
  Bookarr waits until the class interval (`wait.search_seconds` or `wait.download_seconds`,
  default 10s) has elapsed since the previous outbound request of any class. This keeps at least
  the configured gap between any two outbound messages, even when alternating search and download.
- Incoming messages, DCC transfers and local processing do not block the queue beyond the
  sequential-download rule above.
- On a kick from a channel, Bookarr waits `retry.join_backoff_seconds * 2^(n-1)` (default base 30s),
  then rejoins. After `retry.join_retries` backed-off rejoin attempts fail or are followed by another
  kick (default 3), the channel is abandoned for the rest of the run and logged; other channels
  continue. Ban messages and failed joins count toward the same retry limit.
- Each network has one connection per run; a connection failure logs the network as unavailable and
  skips its channels without aborting other networks.

### Database

- Table `packs`: `id` PK, `network`, `channel`, `bot`, `pack_number`, `filename`, `author`,
  `title`, `destination_path`, `status` (`pending`, `downloading`, `completed`, `failed`),
  `attempts`, `last_error`, `created_at`, `updated_at`; unique on
  `(network, channel, bot, pack_number)`.
- Planned downloads are inserted as `pending`; the pending queue is the set of `pending` rows.
  On process startup, rows left in `downloading` are reset to `pending`. A `completed` row is skipped
  only when its recorded filename matches the candidate and its destination exists under the current
  target root; a successful replacement refreshes filename/author/title and destination, while a
  failed replacement preserves the previous `completed` row and stores its error. `failed` rows may
  become `pending` again when the same candidate is selected in a later run.

## Testing Strategy

- Unit tests (marked `unit`) cover: config merge/validation and CLI overrides, normalization and
  ownership matching, filename parsing and library scanning with generated EPUB/MOBI/PDF fixtures
  plus fallback cases, search reply parsing (default parser and per-channel regex), candidate
  filtering for author/title queries, selection with serial fallback, queue pacing with injectable
  clock, retry/backoff decisions, kick/join policy with a fake IRC client, pack DB repository
  against a temporary SQLite file, destination layout and collision behaviour.
- Integration tests (marked `integration`) use a fake IRC transport and a local DCC socket server
  to exercise search-to-download and backlog passes end to end without live IRC. No test connects
  to a real IRC network.
- Coverage gate stays at the template's 95%. All modules are tested through public functions/classes.

## Assumptions and Risks

- Default `@search {query}` commands and the built-in default result parser are unverified against
  live `#Bookz` and `#ebooks` bots; per-channel config can override command and result regex.
- `ebookmeta`, `mobi` and `pypdf` Python 3.12 compatibility and APIs are confirmed during
  implementation; if a parser rejects a file, Bookarr falls back to filename parsing.
- Active DCC requires the client host to accept/initiate direct TCP as the protocol requires;
  NAT/firewall setups may prevent transfers, which are reported as pack failures.
- Network defaults use plaintext ports 6667; TLS is out of scope for this version.

## Decisions Made While Writing the Spec

1. Rename details: package `bookarr`, entry point `bookarr`, DB `db/Bookarr.db`, log
   `logs/bookarr.log`, config `configs/bookarr.yaml`, README renamed; pytest coverage path fixed to
   `src/bookarr`.
2. Metadata dependencies: `ebookmeta` for EPUB, `mobi` for MOBI/AZW/AZW3, `pypdf` for PDF (user
   confirmed third-party parsers for all formats); scanned extensions `.epub`, `.mobi`, `.azw`,
   `.azw3`, `.pdf`.
3. Default networks: `undernet` = `irc.undernet.org:6667`, `irchighway` = `irc.irchighway.net:6667`;
   nick `bookarr`.
4. CLI server/channel override syntax (`network=host[:port]`, `channel@network`), config precedence
   and deep-merge rules.
5. Timeout defaults: search reply 30s, DCC offer 60s, DCC idle 120s; retry backoff bases 10s (pack)
   and 30s (join); retry counts configurable and exposed on CLI.
6. Queue pacing rule: class interval measured from the last outbound request of any class; single
   serial worker.
7. Downloads are strictly sequential; no DCC resume; partial `.part` files removed on failure;
   existing destination files are never overwritten.
8. Search mode scans its output directory for owned books to avoid repeat downloads.
9. Ownership author comparison tolerates an unknown author on either side; comparisons use
   order- and initials-tolerant author keys including `&`/`and`, `;`, and additive `Last, First`
   variants. Each `--author` and `--title` value creates an independent query; title queries match
   on normalized title only and unknown-author candidates never match author queries.
10. Built-in result parser semantics: sender is the bot, filename must have a supported extension,
    pack number must carry an explicit marker; per-channel regex can replace it.
11. APScheduler daemon fires at the next scheduled cron time only (no immediate startup pass).
12. Exit codes: 0 success, 1 config/startup error, 2 completed with failed channel/pack operations.
13. Backlog creates `<Author display name>/` under the library when no existing author folder was
    detected; backlog files use the final segment of `search.output_pattern` and search outputs use
    the full pattern below the output dir (default `<Author>/<Author> - <Title>.<ext>`).
14. `retry.pack_retries` counts retries after the initial attempt (initial + 3 retries by default);
    `retry.join_retries` counts backed-off rejoin attempts after the first kick (3 rejoins by
    default before the channel is abandoned).
