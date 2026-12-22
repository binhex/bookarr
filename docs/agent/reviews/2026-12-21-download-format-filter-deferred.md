# Bookarr Download Format Filter Deferred Findings

- Branch: main
- BASE_REF: `origin/main`
- Round reached: 10 (cap)
- Reviewer models: Reviewer A `opencode-go/deepseek-v4.1-flash:max`; Reviewer B `opencode-go/muse-ember-1.1:max`
- Why deferred: finding is outside the change's scope set and the user chose to reject it at the Scope Gate (round 10, cap round).

## Findings

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| LOW | `configs/bookarr.yaml:23` | Local gitignored config lacks `download.formats` and `search.prioritize_good_users` keys. Runtime is unaffected: deep-merge supplies defaults and existing files are never rewritten by design (ADR 0005). | rejected — gitignored local state, not part of this change |

## Status

- `rejected — local gitignored state, not part of this change`
