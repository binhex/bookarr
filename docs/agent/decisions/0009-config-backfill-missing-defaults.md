# Back-fill missing config defaults into existing config files

On any valid `search` or `backlog` run where an existing target YAML configuration file is missing
built-in defaults, Bookarr recursively adds them (including matching `irc.channels` entries by
network and name), preserving every existing user value. The target symlink is resolved so the
real file is updated. The resulting configuration is validated with the built-in config parser
before any backup or rewrite; if validation fails, the file is left unchanged and a warning is
logged. If no `<name>.bak` exists, the original file is copied to a fsynced staging file and
hard-linked atomically into that backup beside the resolved target file, so a concurrently created
backup is preserved (on filesystems without hard links an exclusive-create copy is used); an
existing backup is kept unchanged (for a symlinked config the backup is named after the real
target). The copied staging file is verified against the pre-backfill signature before the
backup is created, and a newly created backup is removed if the target changes before the
post-backup check. Staging files preserve mode and ownership best-effort before the target is
atomically replaced. Back-fill uses a best-effort signature check (size, mtime, content digest) and
aborts with a warning if the file changes between reading and replacing it; an edit landing in the
final check-to-replace window cannot be prevented without external locking. Creation of a missing
file, explicit `--config` resolution, validation timing, and CLI
overrides not being persisted remain as decided in [ADR 0005](0005-config-auto-generation.md);
this decision replaces only the rule that existing files are never modified. Back-fill read,
validation, backup, or write failures log a warning and the run continues with the loaded
config/defaults.

## Considered Options

- **Never modify existing config files**: original ADR 0005 rule; new defaults stay absent from
  existing files even though deep-merge applies them at runtime, which confuses users inspecting
  their generated file.
- **Warn only without rewriting**: avoids touching user files, but does not make new defaults
  discoverable or editable in place.
- **Rewrite without a `.bak` backup**: simpler, but loses user comments/formatting with no recovery.
- **Back-fill on every startup**: would rewrite on `--help`, `--version`, or invalid usage; rejected
  in favour of running only after command input validation, on a valid run where defaults are
  missing.
