# Bookarr Notice Query Matching Residuals

- Branch: main
- Commit: 1bd79b840115bdf4e932f5decb169f272d9862a5
- Round reached: 3
- Round cap: 10 (`CIRCUIT_BREAKER_ROUNDS`)
- Reviewer models: Reviewer A `opencode-go/deepseek-v4.1-flash:max`; Reviewer B
  `opencode-go/muse-ember-1.1:max` (configured `muse-ember-1.1-free` returned provider 410
  `ModelDeprecated` in round 1; re-dispatched with provider-directed `muse-ember-1.1:max` from
  round 2 onward)
- Stop reason: user-consented plateau stop — two consecutive rounds had the same non-zero
  fix-induced count (2, then 2); user chose "Stop now and record residuals". Growth budget was
  also exceeded (199 diff lines vs original 72, +127) and the user declined to continue.

## Findings From Round 3

All round-3 findings are in scope. Each fix was applied after the last reviewer pass and has
test-suite evidence only; none was independently re-reviewed because the user stopped the loop
at the plateau.

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| MEDIUM | `src/bookarr/search.py:279-288` | Greedy last-closing quote extraction rejected valid notices with trailing quoted text (`Your search for "Title" has been accepted. Searching for "Other"`), leaving the pinned bot untrusted and its archive rejected. Fixed by segmenting phrase openings and matching each segment. | applied, not independently re-reviewed |
| MEDIUM | `src/bookarr/search.py:261-277` | Earliest-phrase-only anchoring with immediate-quote requirement rejected earlier non-query phrase occurrences and `:`/`-` separators (`Your search for: "Title"`, `Searching for results... Your search for "Title"`). Fixed by iterating all phrase openings with separator skipping. | applied, not independently re-reviewed |

## Provenance

```text
Round 1: H 0 high, M 1 medium, L 2 low — 3 new, 0 fix-induced
  fixes: src/bookarr/search.py:258-282 — replaced sequential quote-pair regex with quote-span scanning, removed redundant `or ""` — evidence: RED targeted run 3 failed (apostrophe single-quote, double-quote in title, stray apostrophes), then 7 passed targeted; full suite 300 passed; ruff/ruff format/mypy clean
  fixes: tests/unit/test_search.py:324-386 — added regression tests for quote triggers, single-quoted punctuation query, punctuation-only guard, normalized mismatch — evidence: targeted 7 passed; full suite 300 passed
Round 2: H 0 high, M 1 medium, L 1 low — 0 new, 2 fix-induced
  fix-induced: src/bookarr/search.py:258 — quote-pair scanning accepted internal-quote subspans (e.g. query Devil matching 'Devil's Advocate' notice) — fixed with phrase-anchored single-scan parser that skips quotes followed by alphanumerics; evidence: RED test `test_private_sender_observation_rejects_query_matching_internal_quote_subspan` failed (trusted True), then GREEN; full suite 301 passed; ruff/ruff format/mypy clean
  fix-induced: src/bookarr/search.py:258 — O(n²)/O(n³) quote-pair scanning on quote-dense notices — fixed structurally by single scan (no executable reproduction; performance hardening); full suite 301 passed
  growth: current diff 163 lines vs original 72 (+91 > 72 budget) — user chose "Continue at current size"
Round 3: H 0 high, M 2 medium, L 0 low — 0 new, 2 fix-induced
  fix-induced: src/bookarr/search.py:279-288 — greedy last closing quote rejected notices with trailing quoted text — fixed by segmenting phrase openings and matching each segment; evidence: RED test `test_private_sender_observation_accepts_trailing_quoted_text` failed, then GREEN; full suite 304 passed; gates clean
  fix-induced: src/bookarr/search.py:261-277 — earliest-phrase/immediate-quote anchoring rejected earlier non-query phrase and `:`/`-` separators — fixed by iterating all phrase openings with separator skipping; evidence: RED tests `test_private_sender_observation_accepts_earlier_non_query_phrase` and `test_private_sender_observation_accepts_colon_separator_before_query` failed, then all 11 targeted passed; full suite 304 passed; gates clean
  growth: current diff 199 lines vs original 72 (+127 > 72 budget)
```

## Verification Gap

The round-3 fixes were applied after the last reviewer pass and were never independently
re-reviewed by another review round because the user stopped the loop at the plateau
(`CIRCUIT_BREAKER_ROUNDS = 10` was not reached). Evidence after the fixes is parent-run only:
`uv run pytest` passed with 304 tests and 97.02% coverage (gate 95%), `uv run ruff check --fix .`
passed, `uv run ruff format .` passed, and `uv run mypy .` passed across 35 source files. No live
IRC/DCC network verification was performed.

## Status

- Round-3 findings: applied, not independently re-reviewed.
- Stopped by user decision at the plateau before reaching the round cap.
- No deferred ledger was needed; all reviewer findings were in scope.
