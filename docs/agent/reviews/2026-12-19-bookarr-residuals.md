# Bookarr Code Review Residuals

- Branch: main
- Commit: b6b0cf808425d0656fe81686335e094443e5db8f (BASE_REF; review fixes remain uncommitted working-tree changes)
- Round reached: 10
- Round cap: 10 (`CIRCUIT_BREAKER_ROUNDS`)
- Reviewer models: opencode-go/deepseek-v4.1-flash:max (Reviewer A and Reviewer B; both deepseek per user instruction for rounds 2-10)

## Findings From the Cap Round

All cap-round findings are in scope. Each fix was applied after the last reviewer pass and has test-suite evidence only; none was independently re-reviewed by another review round because the cap ended the loop.

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| MEDIUM | `src/bookarr/irc_client.py:145-146` | IRC `NOTICE` replies (`pubnotice`/`privnotice`) were never routed, so notice-based search bots produced zero candidates silently. Fixed by aliasing both handlers to `on_privmsg`. | applied, not independently re-reviewed |
| MEDIUM | `src/bookarr/runner.py:166-172` | On destination collision, `_place_download` returned metadata from the discarded temp download and the owned-book ledger recorded it for the pre-existing file. Fixed by reading metadata from the existing destination before returning. | applied, not independently re-reviewed |
| LOW | `src/bookarr/cli.py:181,235,308` | Startup logging/database I/O errors (`create_logger`, repository initialize/run) escaped as tracebacks. Fixed by clean `_fail` handling for `OSError`/`SQLAlchemyError` (exit 1). | applied, not independently re-reviewed |
| LOW | `src/bookarr/irc_client.py:434` | `ChannelKick` was in `IrcEvent` but never produced by the manager. Fixed by enqueueing `ChannelKick(network, channel)` from `handle_kick`; runner already ignores non-`IrcMessage` events safely. | applied, not independently re-reviewed |
| LOW | `src/bookarr/db.py:129-134` | `list_pending` docstring claimed no stored candidate fields exist; corrected to state pending rows are retried when matching candidates reappear in a later search. | applied, not independently re-reviewed |
| LOW | `src/bookarr/search.py:168,225,247`, `src/bookarr/irc_client.py:400` | Custom `result_pattern` `bot` group could be used as an unvalidated PRIVMSG target (spaces/bare CR). Fixed by validating candidate bot nicks with `config.validate_nick` and rejecting whitespace/control targets and control text in `send_message`. | applied, not independently re-reviewed |
| LOW | `src/bookarr/config.py:174`, `src/bookarr/cli.py:196-205` | CLI `--config`/`--output-dir` bypassed control-character validation; NUL raised uncaught `ValueError`. Fixed by validating controls, catching `ValueError`/`RuntimeError`, and making `--config` a plain string option handled by config validation. | applied, not independently re-reviewed |
| LOW | `src/bookarr/normalize.py:32`, `src/bookarr/library.py:213-224` | `is_normalized_match` duplicated ownership logic and was unused in production. Fixed by delegating `is_owned` to `is_normalized_match` for each creator/joined author. | applied, not independently re-reviewed |

## Provenance (rounds 1-10)

Per-round counts are de-duplicated in-scope findings. All findings were recorded as `new`; no fix-induced count was recorded in the scratch ledger (no plateau stop occurred). Scratch patches and red evidence remain in `/tmp/code-review/bookarr-2026-12-19-1211/`.

| Round | Findings | New / fix-induced | Fixes applied |
| --- | --- | --- | --- |
| 1 | 2 HIGH, 9 MEDIUM, 6 LOW | 17 new / 0 recorded | Metadata temp extension, self-kick detection, join-failure numerics, reply target filter, reactor thread stop, rejoin timer guards, non-numeric pack handling, finite waits, GPL-3.0 license metadata, bounded DCC size, per-target completion, debug logging, PM candidate channel, stale-event drain, summary counters, DCC host policy (user-approved), test package imports. |
| 2 | 1 HIGH, 15 MEDIUM, 2 LOW | 18 new / 0 recorded | IRC send/join error isolation, disconnect callbacks, final extension validation, 4 GiB DCC cap/cleanup, control-char config validation, auto-detect sender tracking, extensionless offer metadata, hidden-temp cleanup/scanning, case-insensitive identifiers, zero-byte DCC, lock-protected state, per-library completion, relative `--output-dir`, stale DCC offer drain, corrupt MOBI cleanup, parser prefix handling, nested author folders, negative branch tests. |
| 3 | 0 HIGH, 11 MEDIUM, 7 LOW | 18 new / 0 recorded | MOBI7 OPF metadata, DCC sender casefold, counted search-send failures, rejoin abandonment guard, Click usage exit code 1, empty/duplicate channel rejection, case-insensitive channel settings, backlog author control validation, unit markers, README config/defaults, `py.typed` inconsistency, tilde path expansion, non-positive pack numbers, bare log filename, scaffold CWD coupling, existing-destination skipped accounting. |
| 4 | 0 HIGH, 6 MEDIUM, 15 LOW | 21 new / 0 recorded | IRC registration/nick handler, filename byte bounds, network-scoped dedupe, in-run owned-book refresh, transport error tests, pack failure logs, dead adapter removal, README YAML/CLI docs, setuptools>=77, negative branch tests, `~` config expansion, non-editable root fallback, connected-state race ordering, pending-queue docstring, bot selected by sender, blank `search_command` normalization, retry test, casefold DB bot keys, unused template deps removed, root `.gitignore` finding rejected by user and recorded in `2026-12-19-bookarr-deferred.md`. |
| 5 | 0 HIGH, 5 MEDIUM, 2 LOW | 7 new / 0 recorded | Trailing newlines for pre-commit, unicode/long port ConfigError, bot casefold identity/DB, `--config` tilde expansion, silent-disconnect send detection, leading-dot filename stripping, pending-rejoin availability tracking. |
| 6 | 0 HIGH, 6 MEDIUM, 3 LOW | 9 new / 0 recorded | Invalid UTF-8 IRC buffer replacement, metadata-derived owned-book refresh, zero-byte DCC rejection, multi-creator metadata/ownership, README YAML/`--servers` fixes, slash display-name sanitization, blank `--output-dir`/file validation, search-bot channel target filter, multi-creator OPF tests. |
| 7 | 0 HIGH, 3 MEDIUM, 0 LOW | 3 new / 0 recorded | Co-author creator tuple carried through placement/PackResult, reply decoration/prefix parsing, relative `--output-dir` validation against resolved project-root path. |
| 8 | 1 HIGH, 4 MEDIUM, 5 LOW | 10 new / 0 recorded | Welcome registration wait before JOIN, SQLAlchemy URL path escaping, rejoin token race, config control/non-ASCII nick validation, blank search command, connect socket timeout, blank path options, dead-code notes, completed-record metadata refresh. |
| 9 | 0 HIGH, 4 MEDIUM, 1 LOW | 5 new / 0 recorded | Multicast/reserved DCC host rejection, handle close on registration/connect failure, `~user` RuntimeError conversion to clean errors, joined-author ownership match, reply/offer deadline regression tests. |
| 10 | 0 HIGH, 2 MEDIUM, 6 LOW | 8 new / 0 recorded | See Findings From the Cap Round above. |

## Verification Gap

The round-10 cap-round fixes were applied after the last reviewer pass and were never independently re-reviewed by another review round (`CIRCUIT_BREAKER_ROUNDS = 10` ends the loop). Evidence after the fixes is parent-run only: `uv run ruff check .` passed, `uv run mypy .` passed (35 source files), `uv run pytest` passed with 187 tests and 97.05% coverage (gate 95%). No live IRC/DCC network verification was performed.

## Status

- All cap-round findings: `applied, not independently re-reviewed`.
- Prior out-of-scope finding (missing root `.gitignore`): rejected by user at the Scope Gate, recorded in `docs/agent/reviews/2026-12-19-bookarr-deferred.md`.
