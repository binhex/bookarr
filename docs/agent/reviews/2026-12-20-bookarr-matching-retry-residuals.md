# Bookarr Matching and Retry Review Residuals

- Branch: main
- Commit: 5741c7d1b9eae31316288b7e0d42b1e3c6446867
- Round reached: 6
- Round cap: 10 (`CIRCUIT_BREAKER_ROUNDS`)
- Reviewer models: Reviewer A `opencode-go/deepseek-v4.1-flash:max`; Reviewer B `opencode-go/muse-ember-1.1:max` (provider deprecated `muse-ember-1.1-free` before round 1 completion; re-dispatched with updated ID from round 2 onward)
- Stop reason: user-consented plateau stop — two consecutive rounds had the same non-zero fix-induced count (2, then 2)

## Findings From Round 6

All round-6 findings are in scope. Each fix was applied after the last reviewer pass on the
round-6 state and has test-suite evidence only; none was independently re-reviewed because the
user chose the plateau stop before round 7.

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| MEDIUM | `src/bookarr/normalize.py:139-150`, `docs/agent/specs/2026-12-19-bookarr-design.md:205-209` | `_SERIES_TITLE_ONLY` over-matched author-first stems (`John Smith - [Book 1] - The Title`, `Author - Title - [Tag] - Extra`) and the prefix guard was undocumented. Fixed by constraining title-only series to series-looking prefixes (digit or leading bracket, no comma/`&`/`;`), stripping leading bracketed title tags after separator split, and documenting the rules. | applied, not independently re-reviewed |
| MEDIUM | `tests/unit/test_normalize.py:42-105`, `src/bookarr/normalize.py:146-148,109-111,119` | New branch coverage gaps: title-only prefix guard and per-part author annotation stripping (`Author (UK) - Title`, `Author [retail] - Title`) were untested. Added guard-path, author-first bracket-tag, multiple-prefix and annotation-author regression tests. | applied, not independently re-reviewed |

## Provenance

Per-round de-duplicated findings. Fix-induced classification follows the prior round's diff
hunks; plateau reached at round 6 when the count stayed at 2.

```text
Round 1: H 0 high, M 7 medium, L 3 low — 10 new, 0 fix-induced
  fixes: src/bookarr/normalize.py — by-author heuristic requires multiword title/author and no stopword start; additive author keys for &/and and comma variants; series author-last parse — evidence: targeted RED 5 failed/68 passed, targeted 73 passed after; full suite 287 passed
  fixes: src/bookarr/library.py — flat library filename fallback initially disabled by-author parsing (later aligned in round 4 by user approval) — evidence: parse_filename_metadata test RED then green
  fixes: src/bookarr/search.py — strip trailing annotations from author on live results — evidence: RED test then green
  fixes: src/bookarr/runner.py — removed unused path parameter from _read_zip_text_members — evidence: ruff --select ARG001 unused path before, ARG exit 0 after
  fixes: src/bookarr/cli.py — --pack-retries help notes missing DCC offers are not retried — evidence: --help output before/after
  fixes: docs/agent/specs/2026-12-19-bookarr-design.md — updated filename parsing, author matching, unknown-author query and retry behavior — evidence: grep before, read after
  fixes: tests/unit/test_normalize.py, tests/unit/test_search.py, tests/unit/test_runner_download.py — regression/edge/branch/log/DB assertions — evidence: 287 passed, 96.93% coverage

Round 2: H 0 high, M 5 medium, L 6 low — 11 new, 0 fix-induced
  fixes: src/bookarr/normalize.py — NFKC normalization in author keys; series match before prefix stripping; prefix loop strips tags/hash/dashes — evidence: targeted RED 4 failed/74 passed, 78 passed after; full 292 passed
  fixes: src/bookarr/search.py — shared _split_book_filename strips trailing annotations from author for both build_candidate and live results — evidence: RED test then green
  fixes: tests/unit/test_normalize.py — stopword, semicolon co-author, NFKC, combined tag+hash and series-tag tests — evidence: targeted 78 passed
  fixes: tests/unit/test_search.py — restored two trigger-length tests; added channel-reply annotation test — evidence: 292 passed
  fixes: tests/unit/test_runner_download.py — retry-exhaustion test uses offer+failing download and asserts 4 attempts; mixed transfer-failure then no-offer test asserts 2 attempts/1 backoff/DB state — evidence: 292 passed
  fixes: README.md, docs/agent/specs/2026-12-19-bookarr-design.md, docs/agent/glossary.md (user-approved scope) — clarified shared filename parsing, pipe-separated hash prefixes, normalized author matching and glossary definition — evidence: read verified

Round 3: H 0 high, M 4 medium, L 1 low — 5 new, 0 fix-induced
  fixes: src/bookarr/normalize.py — series regex repeated bracketed tags, greedy multi-part title and optional trailing bracketed author annotation; author-key swap handles generational suffixes — evidence: targeted RED 3 failed/44 passed, 47 passed after; full 293 passed, 97.00% coverage
  fixes: tests/unit/test_normalize.py, tests/unit/test_search.py — series parts, trailing annotations, repeated tags, surname suffix regression tests — evidence: full 293 passed
  fixes: docs/agent/specs/2026-12-19-bookarr-design.md — retry wording clarified — evidence: read verified

Round 4: H 0 high, M 3 medium, L 2 low — 4 new, 1 fix-induced
  fix-induced: src/bookarr/normalize.py:16 — series regex trailing annotation generalized
  fixes: src/bookarr/normalize.py — shared strip_trailing_annotations; Title by Author applies consistently; series regex allows repeated trailing tags; author_matches docstring qualified — evidence: RED then 93 targeted passed; full 293 passed
  fixes: src/bookarr/library.py — flat fallback aligned with search (user-approved); folder-layout annotations stripped — evidence: parse_filename_metadata and ownership test pass
  fixes: src/bookarr/search.py — removed duplicated annotation stripping helper, uses shared parser — evidence: full suite passed
  fixes: docs/agent/specs/2026-12-19-bookarr-design.md — documented shared parsing and annotation stripping — evidence: read verified
  fixes: tests/unit/test_normalize.py — library alignment, annotated flat/folder ownership, leading-dash and multiple-trailing-tag tests — evidence: 293 passed, 96.99% coverage

Round 5: H 0 high, M 2 medium, L 0 low — 0 new, 2 fix-induced
  fix-induced: src/bookarr/normalize.py — series regex mixed trailing annotations; strip annotations before series parsing
  fix-induced: src/bookarr/normalize.py — added title-only series form `Series - [Tag] - Title`
  fixes: src/bookarr/normalize.py — strip_trailing_annotations before parsing; _parse_series_filename handles author-last and title-only series — evidence: targeted RED 1 failed/8 passed, 61 passed after; full 293 passed 96.97%
  fixes: tests/unit/test_normalize.py — mixed annotation and title-only series regression tests — evidence: full 293 passed

Round 6: H 0 high, M 2 medium, L 0 low — 0 new, 2 fix-induced
  fix-induced: src/bookarr/normalize.py — _SERIES_TITLE_ONLY over-matched author-first stems; constrained prefix and stripped leading title tags; spec documented
  fix-induced: tests/unit/test_normalize.py — guard-path, author-first bracket-tag, annotation-author and multi-segment tests
  fixes: src/bookarr/normalize.py — constrained title-only series prefix, added _strip_leading_title_tags — evidence: RED 1 failed/8 passed, targeted 61 passed after; full 293 passed 97.02%
  fixes: docs/agent/specs/2026-12-19-bookarr-design.md — documented series precedence, title-only prefix constraints, annotation/tag stripping — evidence: read verified
  fixes: tests/unit/test_normalize.py — new guard-path and annotation regression assertions — evidence: 293 passed
```

## Verification Gap

The round-6 fixes were applied after the last reviewer pass and were never independently
re-reviewed because the user chose the plateau stop before round 7 (`CIRCUIT_BREAKER_ROUNDS = 10`
was not reached). Evidence after the fixes is parent-run only: `uv run ruff check --fix .`
passed, `uv run ruff format .` passed, `uv run mypy .` passed across 35 source files, and
`uv run pytest` passed with 293 tests and 97.02% coverage (gate 95%). No live IRC/DCC network
verification was performed.

## Status

- Round-6 findings: `applied, not independently re-reviewed`.
- Prior rounds' findings were reviewed by subsequent rounds; unresolved risk is repeated
  filename-format heuristic churn around `split_filename_stem`.
- No deferred ledger was needed; all out-of-scope findings during the run were approved by the
  user for in-scope fixing.
- Review stopped by user decision at the plateau (not at the round cap).
