# Bookarr Notice Matching and Ledger Triage Residuals

- Branch: main
- BASE_REF: HEAD (336f27bf6e0faa58b65f9f067d5b21de06bd10f7)
- Round reached: 10 (circuit breaker cap)
- Round cap: 10 (`CIRCUIT_BREAKER_ROUNDS`)
- Reviewer models: Reviewer A `opencode-go/deepseek-v4.1-flash:max`; Reviewer B `opencode-go/muse-ember-1.1:max` (provider-directed replacement for deprecated `muse-ember-1.1-free`)

## Findings From the Cap Round

Each fix was applied after the last reviewer pass and has test-suite evidence only; none was independently re-reviewed because the round cap ended the loop.

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| MEDIUM | `src/bookarr/search.py:322-327` | Kept-only nesting check allowed depth-2 nested search-phrase openings to escape filtering and grant pinned-bot trust; fixed by checking all earlier candidate openings. | applied, not independently re-reviewed |
| MEDIUM | `src/bookarr/search.py:292-298` | Structural quote parity counts word-final plural-possessive apostrophes as quotes, misclassifying sibling openings and rejecting valid semicolon possessive tails. | not fixed |
| MEDIUM | `src/bookarr/search.py:278,347-349` | Continuation leading class swallowed outer closing quote characters, allowing outer-closed mixed-quote subspans to trust the pinned bot; fixed by removing quote characters from the leading class. | applied, not independently re-reviewed |
| MEDIUM | `docs/agent/reviews/2026-12-20-bookarr-notice-query-residuals.md:68` | Recorded evidence said 360 tests/97.1% coverage while the reviewed tree had more; refreshed wording and evidence. | applied, not independently re-reviewed |
| MEDIUM | `src/bookarr/search.py:352-353` | Quote-before-terminator parity segment ignores `;` and the punctuation that satisfied the lookahead, causing one subspan false positive (`Accepted. And More`) and one possessive false negative (`accepted; authors' picks`). | not fixed |
| MEDIUM | `src/bookarr/search.py:279-286` | Continuation follow-on matrix is inconsistent across verbs and `sending`/`results` alternatives are untested. | not fixed |
| LOW | `src/bookarr/search.py:349-350` | Quote-after-keyword guard was dead for all continuation alternatives; removed. | applied, not independently re-reviewed |

## Provenance

Per-round de-duplicated findings (all prior fixes were applied with test and static-gate evidence; exact per-round counts are recorded in the scratch ledger `/tmp/code-review/bookarr-2026-12-21-1239/`).

- Round 1: MEDIUM 1, LOW 4 — fixed greedy closing-quote regression via regex continuation and tests; docs/ledger/`.gitignore` updates.
- Round 2: MEDIUM 2, LOW 3 — added tests for continuation branches, fixed malformed/continuation handling, updated spec wording, added `.gitignore` patterns.
- Round 3: MEDIUM 2, LOW 2 — fixed explicit-vs-fallback candidate handling and nested opening coverage.
- Round 4: MEDIUM 2, LOW 2 — added internal-quote ending tests, anchoring `.gitignore` patterns, spec grammar.
- Round 5: MEDIUM 1, LOW 3 — fixed parity apostrophe handling, added guard coverage, ignored `.scratch`/`.vscode`, updated ledger.
- Round 6: MEDIUM 2, LOW 3 — replaced parity with boundary-checked continuation patterns, added nested opening filtering, `progress.md` ignore.
- Round 7: MEDIUM 5, LOW 3 — tightened repair/terminator handling, added nested-opening and fallback tests, updated ledger wording.
- Round 8: MEDIUM 4, LOW 2 — fixed quote-before-terminator structural count, kept-only nesting, uniform follow-ons, dedupe/scaffold/ledger updates.
- Round 9: MEDIUM 3, LOW 2 — fixed depth-2 nesting, mixed-quote leading class, dead guard, ledger evidence count.
- Round 10: cap round, 6 MEDIUM, 1 LOW — see cap findings above; 4 applied with test-suite evidence, 3 not fixed.

Growth Budget: original diff 143 lines; review fixes grew to 900+ lines. The user chose "Continue at current size" at the round-2 growth gate. Static gates after the final cap-round edits: `uv run ruff check --fix .` passed, `uv run ruff format .` unchanged, `uv run mypy .` passed (35 files), `uv run pytest -q` passed with 375 tests and 97.11% coverage (gate 95%).

## Verification Gap

The cap round's applied fixes were never independently re-reviewed (`CIRCUIT_BREAKER_ROUNDS = 10` ended the loop). Evidence is parent-run only: ruff/format/mypy clean, pytest 375 passed with 97.11% coverage. The notice-matching heuristic remains a residual-risk area with 3 unfixed cap-round MEDIUM findings recorded above. No live IRC/DCC network verification was performed.

## Status

- Cap-round findings: 4 `applied, not independently re-reviewed`; 3 `not fixed`.
- Previous ledgers remain in place with their triage stamps; finalising owns any cleanup.
