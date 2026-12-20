# Bookarr Search Archive Live-Fix Residuals

- Branch: main
- Commit: f5fa55493d8a0099e97872395b531fab238a6d80 (BASE_REF; review fixes remain uncommitted working-tree changes)
- Round reached: 10
- Round cap: 10 (`CIRCUIT_BREAKER_ROUNDS`)
- Reviewer models: opencode-go/deepseek-v4.1-flash:max (Reviewer A), opencode-go/muse-ember-1.1:max (Reviewer B)
- Scope expansions approved by user: `src/bookarr/xdcc.py`, `src/bookarr/db.py`, `tests/integration/test_search_flow.py`, `docs/agent/specs/2026-12-19-bookarr-design.md`

## Findings From the Cap Round

All cap-round findings are in scope. Each fix was applied after the last reviewer pass and has test-suite evidence only; none was independently re-reviewed by another review round because the cap ended the loop.

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| MEDIUM | `src/bookarr/runner.py:488-535` | Results-archive text was decoded as UTF-8 with replacement, corrupting cp1252 filenames and leaving a UTF-8 BOM on the first result line. Fixed with `_decode_archive_text` (`utf-8-sig`, falling back to `cp1252` with replacement) for both zip members and plain text; cp1252 and BOM tests added. | applied, not independently re-reviewed |
| MEDIUM | `tests/unit/test_runner_runs.py:2090-2190` | Exact-cap archive boundaries had only over-cap rejection tests, so a `>` to `>=` regression could reject legitimate archives. Added acceptance tests at exactly 5 MiB offer, 20 `.txt` members, 1 MiB extracted total, and 1 MiB plain text. | applied, not independently re-reviewed |

## Provenance (rounds 1-10)

Per-round counts are de-duplicated in-scope findings. All findings were recorded as `new`; no fix-induced count was recorded (no plateau stop occurred). Scratch patches, red evidence, and the full provenance ledger remain in `/tmp/code-review/bookarr-2026-12-20-1019/`.

| Round | Findings | New / fix-induced | Fixes applied |
| --- | --- | --- | --- |
| 1 | 4 HIGH, 5 MEDIUM, 1 LOW | 10 new / 0 recorded | Live SearchBot private archive parsing/DCC download, channel `!Bot filename` trigger requests, sender/archive trust gates, archive/text/member caps, absolute DCC deadline, post-send INFO logging, README/tests. |
| 2 | 1 HIGH, 7 MEDIUM, 2 LOW | 10 new / 0 recorded | Tightened/observed trust to pinned/notice shape, per-query reset, remaining reply-window archive deadline, 64-byte sender prefix margin, offer-name ZIP dispatch, 63-bit SHA-256 pack ids, dedupe/completion filename checks, log dedup, tests/README. |
| 3 | 0 HIGH, 2 MEDIUM, 8 LOW | 10 new / 0 recorded | Preserve completed row on failed replacement and persist replacement filename/author/title, remove channel-detected-bot private trust, boundary expiry skip, warning reasons, duplicate archive claims, dedupe aligned with DB key, docs/tests. |
| 4 | 1 HIGH, 3 MEDIUM, 2 LOW | 6 new / 0 recorded | Pin configured/default bots only, never observe trust from DCC events, persist replacement author/title, positive deadline/kwargs tests, real-socket integration archive test, docstrings. |
| 5 | 0 HIGH, 3 MEDIUM, 2 LOW | 5 new / 0 recorded | Clear replacement author when candidate author is `None`, worst-case sender prefix margin, collapse archive decision helper, positive INFO log/cumulative cap/single-quote tests. |
| 6 | 0 HIGH, 4 MEDIUM, 4 LOW | 8 new / 0 recorded | ZIP magic sniffing/plain-text fallback, release claim on failed archive download, dedupe duplicate/rejected warnings, record preserved-row errors, include filename/request in failure warnings, backlog archive flow test, connect-timeout assertion. |
| 7 | 0 HIGH, 2 MEDIUM, 4 LOW | 6 new / 0 recorded | Per-query claim/warning reset tests, multi-channel network with configured `search_bot` test, plain-text under `.zip` offer test, ambiguous warning dedupe, remove dead guards, README duplicate-offer wording. |
| 8 | 0 HIGH, 2 MEDIUM, 2 LOW | 4 new / 0 recorded | Strip only known trailing title format/region tags, preserve completed row for any unusable completed result (cross-library), wrap encrypted/unsupported ZIP errors, size IRC prefix margin for 255-byte hostnames. |
| 9 | 0 HIGH, 3 MEDIUM, 3 LOW | 6 new / 0 recorded | Narrow title annotation tags, strip italic/formatting codes in notices, single-read archive with BytesIO and `zlib`/`lzma` error wrapping, ambiguous-network debug when configured bot exists, update design spec, remove dead helper branch. |
| 10 | 0 HIGH, 2 MEDIUM, 0 LOW | 2 new / 0 recorded | See Findings From the Cap Round above: cp1252/BOM decode helper and exact-cap acceptance tests. |

## Verification Gap

The round-10 cap-round fixes were applied after the last reviewer pass and were never independently re-reviewed by another review round (`CIRCUIT_BREAKER_ROUNDS = 10` ends the loop). Evidence after the fixes is parent-run only: `uv run ruff check --fix .` passed, `uv run ruff format .` passed, `uv run mypy .` passed across 35 source files, and `uv run pytest` passed with 283 tests and 96.87% coverage (gate 95%). No live IRC/DCC network verification was performed during the review loop.

## Status

- All cap-round findings: `applied, not independently re-reviewed`.
- Prior shipped ledgers unchanged: `docs/agent/reviews/2026-12-19-bookarr-residuals.md` and `docs/agent/reviews/2026-12-19-bookarr-deferred.md`.
