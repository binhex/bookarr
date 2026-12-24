# Bookarr Good User Prioritisation Design

Date: 2026-12-21
Status: Draft for user review
Related: [glossary](../glossary.md), [pack history ADR](../decisions/0003-pack-history-db.md),
[original design](2026-12-19-bookarr-design.md)
Amended by: [Download Format Filter Design](2026-12-21-download-format-filter-design.md)

This spec adds pack-user download reliability ranking to candidate selection. Where this spec
conflicts with the original design, this spec wins.

## Problem

Bookarr tries matching search candidates in arrival order. A bot that repeatedly fails to deliver
packs is tried at the same priority as a bot that reliably completes downloads, and a bot with a
track record of successful downloads is not preferred. The download outcomes already recorded in
the `packs` table are not used to order candidates.

## Goals and Non-Goals

### Goals

- Derive a reliability score per pack user from existing pack history in the SQLite database.
- Order candidates inside each title group so known good users are tried first, neutral users
  next, and known bad users last.
- Apply the ranking to both search mode and backlog mode.
- Provide a single YAML toggle, `search.prioritize_good_users`, defaulting to enabled.

### Non-Goals

- No new database table, migration, or schema change.
- No expiry, decay, or rolling window on pack history.
- No CLI flag for the ranking toggle.
- No separate reliability configuration section, thresholds, or weights.
- No change to title-group ordering, packet retry counts, backoff, or summary counters.

## Settled Decisions

| Decision | Chosen | Rejected alternative | Source |
| --- | --- | --- | --- |
| Meaning of "user" | Pack user = the IRC bot nick that offers the pack (`candidate.bot`) | Search-reply/DCC sender nick; channel/request target | [glossary](../glossary.md) `Pack user`; grill round 1 |
| User identity key | `(network, casefolded bot nick)`; same nick on another network is a different user | Global nick only; `(network, channel, bot)` | [glossary](../glossary.md) `Pack user`; grill round 1 |
| Good/bad signal | One completed pack = +1; one pack ending failed (any failure, including no DCC offer) = -1, once per pack row regardless of retry attempts | Transfer failures only; per-attempt scoring | [glossary](../glossary.md) `Reliability score`; grill rounds 1-2 |
| Classification | Score > 0 known good, score < 0 known bad, score 0 neutral | Any success = good; last outcome wins; thresholds | [glossary](../glossary.md) `Known good user`, `Known bad user`; grill round 1 |
| Score source | Derived from the existing `packs` table (`count(completed) - count(failed)` grouped by network and casefolded bot), no new table | Dedicated `pack_users` counter table; cached materialised scores | Pack history DB ADR; grill round 3 |
| History window | All history, no expiry, no reset command | Rolling window/decay; reset command | Grill round 3 |
| Pack status rule | Current final status of each pack row only; `completed` = +1, `failed` = -1, `pending`/`downloading` = 0 | Net-zero for packs that failed then later completed | Grill round 4 |
| Completed-but-kept-existing | A `completed` row counts +1 even when the destination already existed and the existing file was kept | Exclude kept-existing completions | Grill round 5 |
| Ranking scope | Within each title group only; title-group order unchanged | Good-user title groups first; flat re-rank across titles | Grill round 2 |
| Known bad users | Still tried, last within their title group | Never tried | Grill round 2 |
| Tie-break within class | Format-list position, then arrival order (existing server/channel order); see the download format filter spec | Sort by numeric score | Grill round 2 |
| Modes | Search mode and backlog mode | Search mode only | Grill round 3 |
| Config surface | Boolean `search.prioritize_good_users`, default `true`, YAML-only, no CLI flag | Toggle plus thresholds; CLI override | Grill rounds 3-4 |

## Behaviour

### Reliability score

For each pack user `(network, casefolded bot nick)`:

```text
score = count(pack rows with status = 'completed')
      - count(pack rows with status = 'failed')
```

- Every pack row contributes at most once, using its current status. A row that failed and is
  later reopened and completed counts +1 and no longer -1. A row left `pending` or `downloading`
  counts 0.
- Rows are grouped by the stored `network` and stored `bot` columns. `bot` is already stored
  casefolded by `PackRepository`; candidate lookup uses `(candidate.network, candidate.bot.casefold())`.
- No time filter, limit, or decay.
- Existing database rows participate immediately; no schema change or backfill.

### Candidate ordering

- `build_candidate_groups` filters and groups matching candidates as today (normalized-title
  groups, arrival order preserved across groups).
- When ranking is enabled, candidates inside each `CandidateGroup` are stably sorted into class
  buckets: known good users (score > 0), then neutral users (score = 0 or unknown user), then
  known bad users (score < 0). Arrival order is preserved inside each bucket.
- Title groups keep their existing order. `_execute_groups` still stops at the first successful
  candidate in a group and falls through to the next candidate on failure, so known bad users are
  tried only after earlier candidates fail, except that bots with a no-DCC-offer timeout are
  deferred behind untried responsive candidates and tried in group order as a last resort (see
  the 2026-12-19 design spec candidate-selection section).
- When `search.prioritize_good_users` is `false`, reliability classes are not applied, but
  candidates are still ordered by format-list position then arrival order (see the download format
  filter spec).
- Scores are loaded once before each query's grouping (per query, not per run), so outcomes
  recorded by earlier queries or earlier downloads in the same run are reflected in subsequent
  queries.

### Configuration

- Add `search.prioritize_good_users: true` to built-in defaults and the generated default config
  under the existing `search` section, after `output_dir`.
- `_parse_search` accepts the key and validates it with the existing boolean validator
  (`ConfigError` naming `search.prioritize_good_users` for non-boolean values). Unknown-key
  rejection continues for other keys.
- No new CLI option and no `ConfigOverrides` field.
- README config example and behaviour notes include the new key.

## Architecture and Components

- `src/bookarr/db.py` — add a read method on `PackRepository`, `user_scores() -> dict[tuple[str, str], int]`,
  returning `{ (network, bot): completed_count - failed_count }` for pack users with at least one
  completed or failed row. Implemented as one SQLAlchemy aggregate query over `PackRecord`.
- `src/bookarr/config.py` — `SearchConfig` gains `prioritize_good_users: bool = True`; `_DEFAULTS`,
  `_parse_search` updated accordingly.
- `src/bookarr/search.py` — `build_candidate_groups` gains keyword-only
  `user_scores: Mapping[tuple[str, str], int] | None = None`; when provided, each group's
  candidates are stably sorted by user class (good, neutral, bad). `CandidateGroup` and
  `Candidate` shapes are unchanged.
- `src/bookarr/runner.py` — `run_search` and `_process_backlog_author` load `repository.user_scores()`
  once per query when `config.search.prioritize_good_users` is true and pass it to
  `build_candidate_groups`; when false they pass `None`.
- `README.md` — generated config example and a short description of ranking behaviour.
- `docs/agent/glossary.md` — already records Pack user, Reliability score, Known good user, Known
  bad user.

## Data Flow

1. Search command or backlog run sends queries and collects candidates per channel (unchanged).
2. Before grouping a query, runner reads `repository.user_scores()` when the toggle is enabled.
3. `build_candidate_groups` filters matching unowned candidates, groups by normalized title, and
   sorts each group's candidates good -> neutral -> bad with arrival-order stability.
4. `_execute_groups` downloads candidates in the resulting order, stopping at the first success
   in each group; bots that time out with no DCC offer are deferred behind untried responsive
   candidates for the rest of the run and retried in group order as a last resort (see the
   2026-12-19 design spec).
5. Each pack attempt updates the pack row status; the next query's `user_scores()` read reflects
   those updates.

## Error Handling

- An empty or absent database history yields an empty score mapping; all users are neutral and
  arrival order applies.
- Database read failures surface through the existing repository/CLI error handling; no new
  exception types.
- Invalid `search.prioritize_good_users` values fail config validation with `ConfigError` and
  exit code 1, like other invalid configuration values.
- No new network calls, retries, or logging paths.

## Constraints

- Python 3.12, existing toolchain (`uv`, click, loguru, PyYAML, SQLAlchemy, pytest, ruff, mypy).
- No new dependencies.
- Follow existing patterns: frozen dataclasses in `config.py`, `ConfigError` for config failures,
  type hints, docstrings on public modules/classes/functions, ASCII comments, 120-column limit.
- Coverage gate remains 95%; tests use existing unit markers and fake IRC gateways; no live
  network tests.

## Testing

- `tests/unit/test_db.py`: `user_scores` aggregates completed minus failed per `(network, bot)`
  casefolded key; pending/downloading rows count 0; rows across channels of the same network add;
  the same nick on different networks is separate; a failed row reopened and completed counts +1.
- `tests/unit/test_search.py`: within-group ordering good -> neutral -> bad, arrival order as
  tiebreak inside each class, title-group order unchanged, no `user_scores` leaves arrival order,
  unknown users treated as neutral.
- `tests/unit/test_config.py`: default is true, explicit false parses, non-boolean raises
  `ConfigError` naming the key, generated config includes `prioritize_good_users: true`.
- `tests/unit/test_runner_runs.py` / `tests/integration/`: search and backlog paths pass computed
  scores into grouping when enabled and arrival order when disabled; a good user is selected
  before an earlier-arriving neutral/bad user for the same title; bad user still tried after
  earlier failures.

## Out of Scope

- Ranking across different titles/title groups.
- Per-user blocking, expiry, decay, or manual score reset.
- Reliability of search bots or search-reply senders.
- New CLI options or generated-config re-generation for existing files.

## Decisions Made While Writing the Spec

- **Method name and shape:** `PackRepository.user_scores()` returns a plain dict keyed by
  `(network, bot)` (bot casefolded as stored) to keep the ranking logic in `search.py` DB-agnostic
  and unit-testable without a session.
- **Per-query score refresh:** scores are read once per query rather than once per run, so
  in-run outcomes influence later queries while keeping the aggregate query cheap.
- **No logging changes:** ranking is deterministic from the database and adds no log output;
  existing download/search logs remain the observable record.
- **Stable bucket sort:** candidates are sorted with a stable sort on class key only
  (`score > 0` = 0, `score == 0` = 1, `score < 0` = 2), preserving arrival order in each bucket
  exactly.
- **Glossary terms already written:** the `Download reliability` section in `docs/agent/glossary.md`
  was added during the grill step and is normative for this spec.
