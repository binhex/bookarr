# First-run config generation and explicit config paths

On the first valid `search` or `backlog` invocation Bookarr creates the target YAML configuration
file with every built-in default when it is absent, including `configs/bookarr.yaml` by default or
an explicit `--config` path. Descriptions that follow this decision: an explicit relative
`--config` resolves against the project root (not the current directory); missing parent
directories are created; existing files are never overwritten; CLI overrides from that invocation
are not persisted; and generation happens only after command inputs validate, so failed usage
checks and `--help`/`--version` create no file.

## Considered Options

- **Missing explicit `--config` remains an error**: rejects typos but gives no discoverable defaults
  file for first-run users.
- **Write effective config including CLI overrides**: turns a first-run flag such as `--nick` into
  persistent state silently.
- **Resolve relative `--config` against CWD**: conventional CLI behaviour, but inconsistent with the
  project-root default config and other project-relative paths.
- **Fill missing defaults into existing files**: mutates user-maintained files and risks clobbering
  intent.
