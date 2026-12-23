# Bookarr Download Path Pattern Deferred Findings

- Branch: main
- BASE_REF: `origin/main`
- Round reached: 1 (loop continuing; deferred at Scope Gate)
- Reviewer models: Reviewer A `opencode-go/deepseek-v4.1-flash:max`; Reviewer B `opencode-go/muse-ember-1.1:max`
- Why deferred: pre-existing out-of-scope defect; the user chose "Defer to ledger" at the Scope Gate
  in round 1.

## Findings

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| LOW | `src/bookarr/normalize.py:272` | `sanitize_filename`/`_truncate_utf8` raises `UnicodeEncodeError` on lone surrogate strings. Pre-existing defect not introduced by this change; reachability from IRC/archive text is unproven. | deferred — outside this change |

## Status

- `deferred — outside this change`
