# First-run config generation and explicit config paths

On the first valid `search` or `backlog` invocation Bookarr creates the target YAML configuration
file with every built-in default when it is absent, including `configs/bookarr.yaml` by default or
an explicit `--config` path. Descriptions that follow this decision: an explicit relative
`--config` resolves against the project root (not the current directory); missing parent
directories are created; existing values in existing files are preserved while missing defaults are
back-filled as amended by [ADR 0009](0009-config-backfill-missing-defaults.md); CLI overrides
from that invocation are not persisted; and generation happens only after command inputs
validate, so failed usage checks and `--help`/`--version` create no file.

Amended by: [Back-fill missing config defaults](0009-config-backfill-missing-defaults.md)
(existing files are back-filled with missing built-in defaults on any valid run where defaults
are missing, with the original copied to `<name>.bak` when no backup exists yet; creation and path
rules are unchanged).

## Considered Options

- **Missing explicit `--config` remains an error**: rejects typos but gives no discoverable defaults
  file for first-run users.
- **Write effective config including CLI overrides**: turns a first-run flag such as `--nick` into
  persistent state silently.
- **Resolve relative `--config` against CWD**: conventional CLI behaviour, but inconsistent with the
  project-root default config and other project-relative paths.
- **Fill missing defaults into existing files**: originally rejected as mutating user-maintained
  files; now adopted with a `.bak` backup and existing values preserved by
  [ADR 0009](0009-config-backfill-missing-defaults.md).
