# Bookarr Download Format Filter Residuals

- Branch: main
- Commit: `8b2f953` (changes under review uncommitted in the working tree)
- Round reached: 10 (circuit breaker cap)
- Round cap: 10 (`CIRCUIT_BREAKER_ROUNDS`)
- Reviewer models: Reviewer A `opencode-go/deepseek-v4.1-flash:max`; Reviewer B `opencode-go/muse-ember-1.1:max`

## Findings From the Cap Round

Each fix was applied after the last reviewer pass and has test-suite evidence only; none was independently re-reviewed because the round cap ended the loop.

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| LOW | `src/bookarr/runner.py:101` | `_strip_offer_annotations` did not strip an unmatched trailing `)`, `]` or `}`, so an allowed offer like `Title.epub)` was falsely rejected. Fixed by rstripping unmatched closers after the annotation loop. | applied, not independently re-reviewed |
| LOW | `tests/unit/test_runner_download.py` | `preserve_completed` interaction with `OfferFormatError` was untested. Added `test_download_candidate_offer_format_error_preserves_completed_record` (completed status/destination preserved, one attempt, no sleeps). | applied, not independently re-reviewed |
| LOW | `tests/unit/test_runner_runs.py` | No runner-level test combined `search.prioritize_good_users: false` with format-list ordering. Added `test_run_search_format_order_applies_when_good_user_ranking_disabled`. | applied, not independently re-reviewed |
| MEDIUM | `docs/agent/specs/2026-12-21-good-user-prioritisation-design.md:50,83` | Out-of-scope prior spec still said arrival order is the in-class tie-break and that disabling prioritisation restores pure arrival order. User chose "Fix it here": added Amended-by link to the format-filter spec and updated both lines. | applied, not independently re-reviewed |
| LOW | `configs/bookarr.yaml` | Out-of-scope local gitignored config lacks `download` and `prioritize_good_users` keys; runtime unaffected (deep-merge fills defaults, existing files never rewritten). User chose "Reject"; recorded in the deferred ledger. | rejected — local gitignored state, see deferred ledger |

## Provenance

De-duplicated per-round findings (all prior fixes were applied with test and static-gate evidence; scratch ledger in `/tmp/code-review/bookarr-2026-12-21-2018/`).

- Round 1: MEDIUM 4, LOW 2 — offer-filename bypass (`OfferFormatError` gate), runner ordering test gap, mixed-format baseline test gap, README ordering claim, spec helper location. All fixed.
- Round 2: MEDIUM 4, LOW 4 — offer gate still bypassable, runner ordering test, `skipped_owned` regression tests, `_override_download` control chars / `.` handling, first-occurrence format dedupe, README/spec wording. Out-of-scope `tests/unit/test_runner_download.py` added to scope by user approval.
- Round 3: MEDIUM 1, LOW 1 — dotted-title offer false rejection (`Dr. No`), invalid-YAML message assertion gap. All fixed.
- Round 4: MEDIUM 2, LOW 0 — `_offer_extension` regex heuristic misclassification, `skipped_owned` dropped-candidate regression tests. All fixed.
- Round 5: MEDIUM 1, LOW 1 — trailing-noise/annotation offer bypass, README dropping-vs-ordering wording. All fixed.
- Round 6: MEDIUM 2, LOW 0 — greedy bracket stripping and odd offer suffixes, `--format` generated-config runtime-only test. All fixed.
- Plateau check after round 6 (fix-induced counts 1, 1, 1, 1 in rounds 3-6): user chose "Continue to the cap".
- Round 7: MEDIUM 2, LOW 4 — out-of-scope master design doc stale (user chose "Fix it here"; added to scope), offer-suffix positive tests, trailing punctuation/annotation stripping edge cases, offer heuristic docs, README ordering clause. All fixed.
- Round 8: HIGH 1, MEDIUM 3, LOW 1 — annotation precedence over real suffix, multi-annotation handling, candidate-stem wording, `_override_download` non-str type check. Out-of-scope `docs/agent/specs/2026-12-19-bookarr-config-nickname-design.md` snapshot and `_safe_extension` annotation awareness both added to scope by user approval. All fixed.
- Round 9: HIGH 1, MEDIUM 2, LOW 2 — stem-equal branch discarding annotation, quote/hyphen offer stripping, `_safe_extension` annotated fallback, `--pack-retries` help text, master design runner bullet. All fixed.
- Round 10: MEDIUM 1, LOW 4 — cap round findings above.

Growth Budget: original diff 1698 lines; final diff 2743 lines (+1045) within budget (review fixes never exceeded the original diff). Scope set grew only by user-approved Scope Gate decisions (three doc/test files). Static gates after the cap-round edits: `uv run ruff check --fix .` passed, `uv run ruff format .` unchanged, `uv run mypy .` passed (35 files), `uv run pytest` passed with 460 tests and 97.24% coverage (gate 95%), `pytest --cov --crap --crap-threshold=9` reported 0 functions >= 9.

## Verification Gap

The cap round's applied fixes were never independently re-reviewed (`CIRCUIT_BREAKER_ROUNDS = 10` ended the loop). Evidence is parent-run only: ruff/format/mypy clean, pytest 460 passed with 97.24% coverage, CRAP max 8.81. No live IRC/DCC network verification was performed for the offer-filename heuristic.

## Status

- Cap-round findings: 4 `applied, not independently re-reviewed`; 1 `rejected` (see deferred ledger).
- Previous ledgers remain in place with their triage stamps; finalising owns any cleanup.
