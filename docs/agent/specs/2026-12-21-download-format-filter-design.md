# Bookarr Download Format Filter Design

Date: 2026-12-21
Status: Draft for user review
Related: [glossary](../glossary.md), [format filter ADR](../decisions/0006-download-format-filter.md),
[config auto-generation ADR](../decisions/0005-config-auto-generation.md),
[good user prioritisation spec](2026-12-21-good-user-prioritisation-design.md)

This spec adds a download format allow-list to Bookarr. Candidates whose file extension is not in
the configured ordered list are never downloaded. The built-in default is epub only, overridable
by YAML configuration and a global CLI option.

## Problem

Bookarr downloads every parsed search candidate regardless of file type. A user who reads epub
files has no way to stop `.mobi`, `.azw`, `.azw3` or `.pdf` downloads from being requested; each
unwanted format costs a pack request, a DCC transfer and a database row.

## Goals and Non-Goals

### Goals

- Only download candidates whose filename extension is in an ordered format list.
- Default to epub only: the built-in default list is `[epub]`.
- Override the list in YAML (`download.formats`) and on the CLI (global `--format`).
- Apply the filter to both search mode and backlog mode.
- Fail fast on an unknown, empty or malformed format list.

### Non-Goals

- No cross-format fallback: a title offered only in a non-allowed format is left undownloaded.
- No new supported file types: the valid values are the five extensions Bookarr already parses.
- No change to candidate recognition; the search parsers still recognise all five extensions.
- No change to owned-book matching, library scanning or metadata reading.
- No new summary counter and no change to the meaning of `candidates=`.
- No per-mode format setting and no format preference weights or scores.

## Settled Decisions

| Decision | Chosen | Rejected alternative | Source |
| --- | --- | --- | --- |
| Shape of the setting | Ordered list of formats | Single format value | [ADR 0006](../decisions/0006-download-format-filter.md); grill round 1 |
| Non-allowed formats | Dropped, no fallback | Fall back to another supported format | [ADR 0006](../decisions/0006-download-format-filter.md) `Allowed format`; grill round 1 |
| Mode scope | Both search and backlog | Search mode only | grill round 1 |
| Invalid value | Fail fast with error naming allowed formats | Warn and use epub | grill round 1 |
| Built-in default | `[epub]` only | `[epub, azw3, mobi, pdf]` | grill round 2 |
| Precedence inside a title group | Reliability class, then format-list position, then arrival order | Format list before reliability | [ADR 0006](../decisions/0006-download-format-filter.md); grill round 2 |
| Configuration surface | `download.formats` list plus global `--format` | `search.formats`; top-level `format` | [ADR 0006](../decisions/0006-download-format-filter.md); grill round 2 |
| Valid values | Only `epub`, `mobi`, `azw`, `azw3`, `pdf` | Any extension string | [ADR 0006](../decisions/0006-download-format-filter.md); grill round 2 |
| CLI list syntax | Comma-separated `--format epub,azw3` | Repeatable flag | grill round 3 |
| Value normalisation | Case-folded, optional leading dot stripped, dedupe keeping first | Strict exact names | [ADR 0006](../decisions/0006-download-format-filter.md); grill round 3 |
| Empty list | Fail fast | Treat as allow all | [ADR 0006](../decisions/0006-download-format-filter.md); grill round 3 |
| Dropped candidates in the summary | `candidates=` still counts all parsed results; drops logged at DEBUG | Count only allowed formats; new counter | grill round 3, round 4 |
| Owned-book check | Unchanged: a title owned in any format still blocks | Format-aware owned matching | [glossary](../glossary.md) `Owned book`; grill round 4 |

## Behaviour

A candidate's format is the lowercase file extension of its filename. A candidate is downloaded
only when that extension is in the format list; otherwise it is skipped with one DEBUG log line and
is never requested from a bot.

A received DCC offer whose filename carries a non-empty suffix that is not an allowed format (for
example `raw.txt` or a different supported format) is rejected before transfer. The pack is marked
failed without retry, and the next candidate in the title group is tried; an extensionless offer
filename keeps using the candidate's allowed extension. Offer suffixes ignore trailing bracketed annotations and trailing punctuation and are read as the first token after the last dot (a dot
followed by whitespace is not an extension); an offer equal to the candidate stem whose
suffix is not a supported format is treated as extensionless, and a trailing bracket
annotation naming a supported format is used when the stripped offer name has no suffix.

Inside a title group, candidates are tried in this order: reliability class (known good, then
neutral, then known bad), then position of the candidate's extension in the format list, then
arrival order. Reliability class stays first so a known-bad pack user's preferred format is not
tried before a known-good user's copy.

`summary.candidates` and `summary.skipped_owned` keep counting every parsed candidate, including
those dropped for format. The filtering happens after those counters are updated and before
candidate grouping.

Library scanning, metadata reading and the owned-book check are unchanged: the library recognises
all five supported extensions, and a title already owned in any supported format still counts as
owned in both modes.

## Configuration and CLI

YAML, a new top-level `download` section holding a list:

```yaml
download:
  formats:
    - epub
```

- Key: `download.formats`, list of strings, default `["epub"]`. A scalar string, non-string entry,
  empty list or empty entry is a `ConfigError` naming `download.formats`.
- Values are trimmed, case-folded and stripped of one leading dot, so `EPUB` and `.epub` both
  become `epub`. Duplicates are removed keeping the first occurrence; order is preserved.
- Unknown values raise a `ConfigError` listing the allowed formats as `azw, azw3, epub, mobi, pdf`.
- Unknown keys under `download` raise a `ConfigError` like other sections.
- Generated config files written by `ensure_default_config` include `download.formats: [epub]`
  because `_DEFAULTS` carries the key. Existing config files are back-filled with missing defaults
  on any valid run where defaults are missing, including `download.formats`
  ([ADR 0009](../decisions/0009-config-backfill-missing-defaults.md)).

CLI, a global option placed before the subcommand:

```bash
bookarr --format epub,azw3 search --title "Dune"
bookarr --format epub backlog --library "/books/scifi"
```

- `--format <list>`: comma-separated formats; replaces the whole `download.formats` list. When the
  option is absent the YAML/default list is used.
- An empty value or an entry with no value raises a usage error naming `--format`.
- The help text is `Comma-separated allowed download formats (overrides download.formats; default
  epub).`

## Design

### Configuration

`src/bookarr/config.py`:

- Add `_DEFAULTS["download"] = {"formats": ["epub"]}`, placed after `search` so generated YAML
  groups it near the other mode settings.
- Add a frozen dataclass `DownloadConfig` with one field, `formats: tuple[str, ...]` in canonical
  dotted form (`(".epub",)`), and add `download: DownloadConfig` to `AppConfig`.
- Add `ConfigOverrides.formats: str | None = None`.
- Add shared validation helpers in `src/bookarr/config.py` (the plan moved them there from
  `normalize.py` to keep `ConfigError` ownership and avoid a config-to-normalize import cycle) so
  config and CLI use one rule: `normalise_format(value: str, name: str) -> str` returning a
  canonical dotted extension and raising `ConfigError` for unknown or control-character values, and
  `normalise_formats(values, name) -> tuple[str, ...]` trimming, case-folding, stripping a leading
  dot, rejecting unknown values, and de-duplicating while preserving order.
- `_parse_download(value)` validates the mapping, allowed keys `{"formats"}`, list type, non-empty
  list, and calls `normalise_formats`. The `formats` value must be a YAML list; a scalar string in
  YAML is rejected.
- `_parse_config` adds `download` to the allowed root keys and parses `merged.get("download")`.
- `_override_download(cfg, overrides)` returns `cfg.download` unchanged when `overrides.formats` is
  `None`; otherwise it splits with the existing `parse_csv_list` and calls `normalise_formats`, so
  CLI errors surface through the existing `load_config` → `ConfigError` → CLI exit-1 path. A
  `parse_csv_list` failure is re-raised as
  `ConfigError("--format must be a non-empty comma-separated list of formats")` so the message names
  the option.
- `_apply_overrides` passes `download=_override_download(cfg, overrides)`.

### CLI

`src/bookarr/cli.py`:

- Add a global `@click.option("--format", "formats", default=None, help=...)` to the `cli` group
  and pass it into `ConfigOverrides(formats=formats)`.

### Candidate filtering and ordering

`src/bookarr/search.py` and `src/bookarr/runner.py`:

- `normalize.py` gains `candidate_format(filename: str) -> str` returning
  `Path(filename).suffix.lower()` (empty string when there is no suffix).
- `search.py` gains `filter_allowed_formats(candidates, formats: Sequence[str]) -> list[Candidate]`
  that keeps candidates whose `candidate_format(filename)` is in `formats`, logging one
  `logger.debug` line per dropped candidate with its bot, filename and extension. Existing helpers
  in `search.py` already use `logger.debug` for skipped result lines.
- `build_candidate_groups` gains an optional keyword `allowed_formats: Sequence[str] | None = None`.
  Its sort key becomes `(reliability_class, format_index)` where `format_index` is the position of
  the candidate's extension in `allowed_formats`, or `0` when `allowed_formats` is `None` or the
  extension is not listed. The existing stable `sorted` keeps arrival order inside equal keys, so
  callers that do not pass `allowed_formats` see today's behaviour unchanged.
- `run_search` and `_process_backlog_author` call `filter_allowed_formats(candidates,
  config.download.formats)` after updating `summary.candidates` and `summary.skipped_owned`, then
  pass `allowed_formats=config.download.formats` to `build_candidate_groups`.

### Error handling

- Unknown format, empty list, non-list YAML value, non-string entry, scalar YAML value, empty CLI
  value and CLI entry with no value all fail before any IRC connection is opened, via the existing
  `ConfigError` handling. Unknown values from the CLI name `--format`; an empty or malformed CLI
  value reports `--format must be a non-empty comma-separated list of formats`, and a CLI value
  containing control characters reports `--format must not contain control characters`.
- Control characters in a YAML format value are rejected by the normalisation helper.
- Candidate filtering has no partial-failure path: each candidate is either kept or dropped. A
  rejected DCC offer marks its pack failed (one attempt, no retry), increments `failed_packs`, and
  falls through to the next candidate in the title group.

## Testing

Unit tests under `tests/unit/`, pytest `unit` marker, `uv run` commands, no new dependencies,
95% coverage gate:

- `test_config.py`: absent `download` section yields `(".epub",)`; list order preserved; `EPUB`
  and `.epub` normalise; duplicates dedupe keeping first; empty list, scalar string, non-string
  entry, empty entry and unknown extension each raise `ConfigError` naming the key or option;
  unknown key under `download` raises; `--format`-style override replaces the whole list;
  generated config text contains `download` with `formats: [epub]`.
- `test_cli.py`: `--format epub,azw3` reaches the config and overrides YAML; empty `--format`
  exits non-zero with an error mentioning `--format`; `--help` lists `--format`.
- `test_search.py`: `filter_allowed_formats` keeps allowed, drops others at DEBUG; title-group
  ordering is reliability class, then format-list position, then arrival; baseline ordering is
  unchanged when `allowed_formats` is omitted.
- `tests/unit/test_runner_runs.py`: search and backlog runs drop non-allowed candidates, never
  request their packs, and still report all parsed candidates in `summary.candidates`; both modes
  respect format-list ordering with group fallback; owned-book skip is unchanged for a library
  book of another format; a mismatched DCC offer is rejected and the next candidate is downloaded.
- `tests/unit/test_runner_download.py`: a DCC offer whose filename suffix is not an allowed format
  is rejected without retry (one request, no sleeps, pack `failed` with `attempts = 1`).

## Documentation

- `README.md` Options list gains `--format <list>` and a short `download.formats` mention.

## Decisions made while writing the spec

- The canonical stored form is the lowercase dotted extension (`(".epub",)`), matching
  `SUPPORTED_EXTENSIONS`; YAML and CLI accept `epub` or `.epub`, and generated YAML shows `epub`.
- `download.formats` must be a YAML list; the comma-separated form exists only on the CLI.
- Format validation and normalisation live in `config.py` so config and CLI cannot drift
  (moved from `normalize.py` to keep `ConfigError` ownership and avoid an import cycle);
  the CLI reuses `parse_csv_list` for splitting and checks `reject_controls` first.
- Filtering happens in the runner after the existing counters, implemented as a helper in
  `search.py`; ordering is added to `build_candidate_groups` as an optional keyword so existing
  callers and tests keep their current behaviour.
- Allowed-format error messages list the formats without dots, sorted alphabetically:
  `azw, azw3, epub, mobi, pdf`.
