# Bookarr Config Generation and IRC Nickname Design

Date: 2026-12-19
Status: Draft for user review
Related: [ADR 0005](../decisions/0005-config-auto-generation.md), [ADR 0009](../decisions/0009-config-backfill-missing-defaults.md), [glossary](../glossary.md)

This spec amends the original [Bookarr design](2026-12-19-bookarr-design.md) for two first-run
usability issues and the IRC registration crash they exposed. Where this spec conflicts with the
original spec, this spec wins: the original rules "missing explicit `--config` file is an error"
and "when the default `configs/bookarr.yaml` is absent, built-in defaults apply without writing"
are replaced by the first-run generation rules below.

## Problem

1. On a first run with no configuration file, Bookarr silently uses built-in defaults and never
   creates a configuration file. Users have no discoverable file to edit, and an explicit
   `--config PATH` pointing to a new path fails instead of creating defaults there.
2. The IRC nickname defaults to `bookarr` in configuration, but the CLI has no top-level option to
   override it. The reported `bookarr search --title "the ickabog"` failure shows
   `IRC reactor stopped: NoneType object has no attribute nick`, followed by disconnect and
   registration failure. Current NOTICE routing sends source-less server lines such as
   `NOTICE AUTH :*** Looking up your hostname...` to `_dispatch_message`, which dereferences
   `event.source.nick`; jaraco `irc` parses that line with `source=None`, terminating the reactor.

## Goals and Non-Goals

### Goals

- Generate a complete, valid YAML config file with all built-in defaults when the target config
  file does not exist.
- Add a top-level `--nick` CLI option overriding the existing `irc.nick` configuration value,
  with `bookarr` as the default.
- Stop source-less IRC NOTICE/CTCP events from crashing the reactor while preserving normal
  sender-bearing NOTICE reply handling.
- Report nickname rejection clearly without automatic fallback.

### Non-Goals

- No config migration, key back-filling (beyond the initial config defaults added by the config generation/back-fill step), or rewriting of existing config values.
- No XDG, environment-only, or multi-file config discovery.
- No NickServ/authentication, no TLS, no alternate-nick fallback, and no CLI `--realname` option.
- No comments or documentation annotations written into the generated YAML.
- No changes to default networks, channels, waits, retries, paths, or search/backlog behaviour.

## Settled Decisions

| Decision | Rejected alternative | Source |
| --- | --- | --- |
| Missing target config file is generated at the explicit `--config PATH` when given, otherwise at `<project_root>/configs/bookarr.yaml`. | Keep missing explicit `--config` as an error; generate only the default path. | [ADR 0005](../decisions/0005-config-auto-generation.md), **Generated config** |
| Relative explicit `--config` paths resolve against the project root. | Resolve relative explicit paths against the current working directory. | [ADR 0005](../decisions/0005-config-auto-generation.md) |
| Generation creates missing parent directories, exits cleanly with an error if creating a missing file is impossible, and back-fills missing default keys into existing config files (preserving existing values and saving the original as `<file>.bak` when no backup exists yet; invalid back-fill candidates leave the file unchanged; back-fill failures warn and continue). | Require an existing parent directory; never modify existing files or fill missing defaults into existing files. | [ADR 0005](../decisions/0005-config-auto-generation.md), [ADR 0009](../decisions/0009-config-backfill-missing-defaults.md) |
| Generated content is full plain-YAML built-in defaults, including `irc.nick: bookarr`, with no comments and no persistence of CLI overrides from that run. | Write README-style comments; persist effective values including CLI overrides. | [ADR 0005](../decisions/0005-config-auto-generation.md), **Generated config** |
| Generate only after command inputs validate, before network/database work; invalid usage and `--help`/`--version` create no file. | Generate at config load; generate on invalid input; generate on help/version. | [ADR 0005](../decisions/0005-config-auto-generation.md) |
| Add top-level `--nick NICK` overriding `irc.nick` (default `bookarr`), with precedence CLI > YAML > built-in defaults. | `--nickname`; accept both aliases. | **IRC nickname** |
| If the server rejects the nickname (in use, invalid in server context, collision), report a clear registration failure and do not retry with alternate nicknames. | Retry with underscore suffixes; retry with numeric suffixes. | **IRC nickname** |
| Ignore IRC message/CTCP events with no source nick; sender-bearing PRIVMSG/NOTICE/CTCP events keep current behaviour. | Remove NOTICE routing entirely. | This spec |

## Current Code Facts

- `src/bookarr/config.py`: `_DEFAULTS` already contains the full default tree including
  `irc.nick: bookarr`; `IrcConfig.nick` is validated by `validate_nick`; `ConfigOverrides` has no
  `nick` field; `_override_irc` copies the configured nick unchanged; `load_config` loads an
  explicit path via `_load_yaml(Path(config_path))` (relative to CWD and an error when missing),
  otherwise loads `project_root/configs/bookarr.yaml` only if it exists, else `{}`.
- `src/bookarr/cli.py`: global options are `--config`, `--database-path`, `--log-level`,
  `--log-path`, waits, retries, `--servers`, `--channels`; `cli` loads config and initialises the
  logger in the group callback before subcommand input validation; `search` validates queries and
  output-dir, `backlog` validates library paths and cron before running.
- `src/bookarr/irc_client.py`: `_BookarrIrcClient` aliases `on_pubmsg`, `on_pubnotice` and
  `on_privnotice` to `on_privmsg`; `_dispatch_message` and `_dispatch_ctcp` read
  `event.source.nick`; registration errors (`nicknameinuse`, `erroneusnickname`, `nickcollision`)
  mark registration failed and disconnect; the manager logs a generic registration failure.
- `tests/unit/test_config.py` and `tests/unit/test_cli.py` currently assert that a missing explicit
  config path raises/exit 1; those expectations change under this design.

## Design

### 1. Config path resolution and read-only loading

Add one shared config path resolver used by both loading and generation:

- `config_path is None` -> `<project_root>/configs/bookarr.yaml`.
- Explicit `config_path` -> reject empty/whitespace and control characters, expand `~` (user
  lookup failures become `ConfigError`), leave absolute paths unchanged, and resolve relative paths
  against `project_root`.
- The resolver result is also the target path for first-run generation.

`load_config` remains read-only and never writes files:

- Resolve the target path with the shared resolver.
- If the target exists, read and validate it as YAML (unreadable/invalid YAML or non-mapping is
  still `ConfigError`).
- If the target is absent, use an empty override mapping over built-in defaults.
- Deep-merge YAML over defaults, parse/validate, then apply CLI overrides as today.
- An existing partial config file is back-filled with missing built-in defaults on any valid run where defaults are missing (original copied to `<file>.bak` beside the resolved target file when no backup exists yet; existing values preserved); `load_config` itself remains read-only and supplies missing keys in memory.

### 2. First-run config generation

Add a generation operation in the config layer that takes the resolved target path and writes
the built-in default mapping when the target is absent:

- Create missing parent directories recursively.
- Never overwrite or truncate existing values in an existing target. If a regular file already
  exists, back-fill missing built-in defaults recursively (including matching `irc.channels`
  entries by network/name), preserving existing values and saving the original to `<file>.bak`
  beside the resolved target file only when no backup exists (creating the backup atomically so a
  concurrently created backup is preserved, falling back to an exclusive-create copy when hard
  links are unavailable); verify the backup staging copy against the pre-backfill signature
  before linking, remove a newly created backup if the post-backup check aborts, fsync staging
  files before replace/link and preserve mode/ownership best-effort; resolve symlinked targets so
  the real file is updated.
  Validate the filled configuration with the built-in parser before any backup or rewrite; on
  validation failure leave the target unchanged and warn. If the
  target path exists but is not a regular file (for example a directory), raise `ConfigError`.
  Use exclusive creation semantics for a missing target; if a concurrent creator wins the race
  with a regular file, leave that file intact and do not overwrite it.
- Serialize all built-in defaults as plain YAML with no comments, preserving section/key order and
  ending with a newline. The file must round-trip through `load_config` to an `AppConfig` equal to
  the built-in defaults. All sections/keys are present, including `irc.nick: bookarr`,
  `irc.realname`, `irc.allow_private_dcc`, both default networks and channels with all per-channel
  fields, `search`, `download` (`formats: [epub]`), all five `wait` values, all four `retry` values,
  `logging`, and `database`.
- On any filesystem error while creating a missing target (parent creation, permission, target
  is a directory, write failure), remove any partial regular file created by this attempt and raise
  `ConfigError`; the CLI reports it and exits 1 before repository, scheduler or IRC work. Existing
  file back-fill read, validation, backup or write failures instead log a warning and the run
  continues with the loaded config/defaults.
- A successful creation is logged at `INFO` with the written path.

The generated YAML contains these built-in default values (formatting may vary as long as it is
valid plain YAML and round-trips to the same values):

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
  output_pattern: '%a/%a - %t.%e'
  results_dir: searches
  prioritize_good_users: true
download:
  formats:
    - epub
wait:
  search_seconds: 10.0
  download_seconds: 10.0
  search_reply_seconds: 30.0
  dcc_offer_seconds: 60.0
  dcc_idle_seconds: 120.0
retry:
  pack_retries: 3
  pack_backoff_seconds: 10.0
  join_retries: 3
  join_backoff_seconds: 30.0
logging:
  level: INFO
  path: logs/bookarr.log
database:
  path: db/Bookarr.db
```

### 3. CLI generation timing

Generation is a CLI action after all command inputs have validated, not a side effect of
`load_config`:

1. The group callback loads/validates config and global CLI overrides in memory and initialises
   logging as today (no config file write).
2. The `search` subcommand validates `--author`/`--title` CSV inputs and `--output-dir`; the
   `backlog` subcommand validates `--library` CSV paths and `--schedule` cron (when supplied).
3. Only after those input checks pass, the command ensures the target config exists (writing the
   defaults if absent), then proceeds to repository, scheduler and IRC work. `backlog --schedule`
   writes the file before starting the APScheduler daemon.

Consequences: `--help`, `--version`, Click usage/type errors, missing required options, bad search
queries/output directories, missing/non-directory library paths, and bad cron expressions create
no config file. Invalid global config overrides or an existing invalid config file fail during the
group callback and create no file. Explicit `--config PATH` with a missing file is valid: the file
is generated at that resolved PATH after input validation.

### 4. Top-level IRC nickname

- Add top-level option `--nick NICK` (placed with the other global options) and a `nick` field on
  `ConfigOverrides`.
- Effective nickname precedence remains CLI (`--nick`) > YAML `irc.nick` > built-in default
  `bookarr`. The value is passed to every network connection as today.
- Validate the override with the existing IRC nickname rules (non-empty string; rejects control
  characters, non-ASCII, over 30 characters, and invalid first/remaining characters). Invalid
  `--nick` exits 1 cleanly during global option validation, before config generation and before
  any IRC connection.
- `--nick` is runtime-only: it does not persist into an existing or newly generated config file
  (a generated file still contains `nick: bookarr`; an existing file keeps its own value).

### 5. IRC nickname rejection

- Server rejection events `nicknameinuse`, `erroneusnickname`, and `nickcollision` remain
  registration failures. Do not attempt alternate nicknames.
- Report a clear warning/error naming the network, the effective nickname, and the rejection
  reason/event type, instead of only a generic timeout/registration message.
- Registration rejection is a per-network failure using existing semantics: close that network's
  handle, skip its channels and joins, continue other networks, and count the unavailable network
  in `RunSummary`; a completed run with failed networks exits 2. Configuration-time invalid nick
  input still exits 1.

### 6. Source-less NOTICE and CTCP events

- In `_JaracoClientHandle` message and CTCP dispatch, require a source nick before invoking the
  message callback. If `event.source` is missing or has no non-empty `nick` (for example server
  `NOTICE AUTH ...` or `PING` lines), ignore the event (optionally debug-log it) without raising.
- Keep `on_pubmsg`, `on_pubnotice`, and `on_privnotice` routing to the same handler so
  sender-bearing channel/private PRIVMSG and NOTICE replies, including search-bot notices, still
  reach the search parser.
- This prevents the reactor thread from terminating on pre-registration server notices and stops
  the resulting disconnect/registration-failure cascade.

## Errors and Exit Codes

- Invalid config path (empty/control/`~user` resolution failure), invalid YAML/config values,
  invalid `--nick`, invalid command inputs, or failure creating a missing config file: exit 1
  with a clear stderr message and no traceback; no config file is written for validation failures.
  Existing-file back-fill failures (including validation failures) warn and continue.
- A valid run where one or more networks cannot register (including nickname rejection): continue
  other networks, log clear failure details, complete the run, and exit 2 if the summary records
  failures.
- Existing exit code 0/1/2 meanings remain otherwise unchanged.

## Expected File Changes

- `src/bookarr/config.py`: shared config path resolver; read-only missing-target loading; default
  config generation helper; `ConfigOverrides.nick`; nickname validation in override application.
- `src/bookarr/cli.py`: `--nick` global option; pass `nick` override; invoke generation after
  command input validation for `search` and `backlog`; clean generation error handling.
- `src/bookarr/irc_client.py`: source guard in message/CTCP dispatch; clearer registration failure
  reporting with network/nick/reason; keep no-fallback behaviour.
- `README.md`: document generated `configs/bookarr.yaml` / explicit `--config` creation,
  existing-file back-fill with `.bak` backup, project-root relative config paths, `--nick`,
  generated YAML defaults, and updated custom-config phrasing.
- Tests under `tests/unit/`: update obsolete missing-explicit-config expectations; add coverage for
  path resolution, generation content/round-trip/parents/failure, back-fill with
  existing values/backup preservation/partial channel entries/symlink targets/change detection/
  invalid-config skip/backup-creation race/cleanup-error handling,
  CLI timing and `--nick`, IRC source-less NOTICE/CTCP handling, and registration rejection reporting.
- `docs/agent/glossary.md`, `docs/agent/decisions/0005-config-auto-generation.md`, and this spec.
- Behavior-preserving complexity refactors from tech-debt remediation also touch `src/bookarr/runner.py`,
  `src/bookarr/library.py`, `src/bookarr/search.py`, and `src/bookarr/xdcc.py`, plus extracted private
  helpers in `src/bookarr/config.py`, `src/bookarr/cli.py`, and `src/bookarr/irc_client.py`; no public
  behavior changes.

## Testing Requirements

- **Config path/generation (unit):** default path and relative explicit `--config` resolve against
  project root; `~` and absolute paths preserve meaning; empty/control/`~user` errors are
  `ConfigError`; `load_config` never writes; generation writes full plain YAML defaults and
  round-trips; parent dirs are created; an existing partial config receives missing defaults
  with existing values preserved and an original `.bak` backup (existing backup preserved);
  symlink targets are resolved; concurrent file changes abort the back-fill; failed generation
  raises `ConfigError` and leaves no partial file.
- **CLI (unit/integration with patched runners):** first valid `search` and one-shot/scheduled
  `backlog` create the config at default or explicit relative/absolute path before invoking
  runners; invalid queries/output-dir/library/cron and missing required options create no file;
  `--help`/`--version` create no file; generation failure exits 1 and runners are not called;
  existing config edits are preserved; `--nick alice` reaches config/IRC while generated file
  still contains `nick: bookarr`; invalid `--nick` exits 1 before generation; precedence CLI >
  YAML > `bookarr` verified.
- **IRC (unit with fakes and jaraco handle):** source-less `privnotice`/`pubnotice` and CTCP events
  are ignored without exception; sender-bearing NOTICE and PRIVMSG still dispatch; a simulated
  `NOTICE AUTH ...` line does not stop the reactor or trigger disconnect; nickname rejection logs
  network/nick/reason, performs no alternate-nick retry, skips that network, lets another network
  connect, and results in failure exit status semantics.

## Decisions Made While Writing the Spec

- Keep generation out of `load_config`; implement it as a separate config-layer operation invoked
  by the CLI after command validation. This preserves read-only loading for tests and callers and
  satisfies the timing decision.
- Resolve relative explicit `--config` paths against the project root in one shared resolver so
  reading and generation cannot drift.
- Use exclusive creation and delete any partial file on write failure for a missing target;
  existing regular files are back-filled with missing defaults (`.bak` backup retained, symlink
  target resolved) and never lose existing values.
- Keep global override/config validation in the group callback; generation happens after
  subcommand input validation, so any invalid global or command input produces no file.
- Validate `--nick` with the existing nickname rules and non-empty string validation; report errors
  as configuration errors (exit 1) before generation or network work.
- Treat registration rejection as the existing per-network failure (skip that network, continue
  others, exit 2 when the run summary has failures) while making the log identify network, nick
  and reason.
- Guard source-less events in message/CTCP dispatch rather than removing NOTICE support, retaining
  the NOTICE routing fix for sender-bearing search notices.
- Log generated config creation at `INFO` with the path.

## Risks and Assumptions

- First-run generation of a missing target requires write permission to the project root
  (`configs/` default) or the explicit config target's parent directory; read-only installs fail
  with a clear exit-1 error instead of silently using defaults. Existing-file back-fill write
  failures warn and continue. If `get_project_root()` falls back to CWD outside a checkout, the
  default config location is CWD-relative as with other default paths.
- Existing partial config files are back-filled with newly added built-in defaults on any valid
  run where defaults are missing (existing values preserved, original `.bak` retained when first
  created, symlink targets resolved, concurrent changes abort with a warning, invalid candidates
  are left unchanged with a warning); write failures log a warning and continue with loaded
  config/defaults.
- Source-less NOTICE parsing (`source=None`) was verified against jaraco `irc` line handling, but
  live Undernet behavior is not exercised by automated tests; the guard covers any missing source
  or nick.

## Acceptance Criteria

1. A first valid `bookarr search` or `bookarr backlog` run with no existing config creates
   `<project_root>/configs/bookarr.yaml` containing all built-in defaults as plain YAML, and a
   subsequent run loads it without overwriting user edits.
2. `bookarr --config path/to/config.yaml ...` creates missing parent directories and full defaults
   at the project-root-resolved target; an existing target has missing defaults back-filled on a
   valid run with existing values preserved and the original copied to `<file>.bak` beside the
   resolved target file when no backup exists yet (real target name for symlinks).
3. Invalid command inputs, invalid config overrides, `--help`, and `--version` leave a missing
   config absent; generation failure exits 1 cleanly.
4. `bookarr --nick alice ...` connects with nickname `alice`; YAML `irc.nick` and default
   `bookarr` precedence works; invalid nick exits 1; generated config still says `nick: bookarr`.
5. Source-less server NOTICE lines no longer stop the IRC reactor; sender-bearing NOTICE
   replies still parse as candidates.
6. Rejected nickname produces a clear registration failure naming network, nick and reason, with
   no alternate-nick retry and normal per-network failure/exit handling.
7. README and glossary/ADR docs match the implemented behaviour, and all new behaviour has unit
   tests.
