# Bookarr Search Results Storage Design

Date: 2026-12-22
Status: Draft for user review
Related: [glossary](../glossary.md), [search results storage ADR](../decisions/0007-search-results-storage.md),
[config auto-generation ADR](../decisions/0005-config-auto-generation.md),
[download format filter spec](2026-12-21-download-format-filter-design.md)

This spec makes Bookarr save every downloaded search results archive into a configurable search
results directory, together with a parsed JSON listing of the candidates parsed from it. The
default directory is `searches` under the project root; downloaded e-books keep going to
`search.output_dir` (`downloads` by default) unchanged.

## Problem

When a search bot replies with a DCC `.zip` or `.txt` results archive, Bookarr downloads it into a
temporary directory, parses it and deletes it. There is no record of what a search bot returned:
once the run finishes the archive and the parsed candidate list are gone, so a failed or surprising
search cannot be inspected afterwards.

## Goals and Non-Goals

### Goals

- Save each downloaded search results archive to a configurable directory, default `searches`
  under the project root.
- Save a JSON parsed results listing beside each archive with the search metadata and every parsed
  candidate.
- Apply to both search mode and backlog mode.
- Configure via YAML (`search.results_dir`) and a global CLI option (`--results-dir`).
- Keep saving failures non-fatal: log a warning and continue the search with the parsed candidates.

### Non-Goals

- No change to the e-book download destination (`search.output_dir`, default `downloads`) or
  `search --output-dir`.
- No storage of chat-line search replies; only downloaded DCC archives are saved.
- No retention policy, cleanup, rotation or size cap on the results directory.
- No new database table, column, summary counter or log-summary field.
- No change to search parsing, candidate filtering, candidate ordering or download behaviour.
- No per-mode setting and no CLI option on the subcommands.

## Settled Decisions

| Decision | Chosen | Rejected alternative | Source |
| --- | --- | --- | --- |
| What is stored | Raw archive as received plus a parsed JSON listing | Parsed listing only; raw only | [ADR 0007](../decisions/0007-search-results-storage.md); grill round 1, round 2 |
| Mode scope | Both search and backlog | Search mode only | grill round 1 |
| Configuration surface | `search.results_dir` plus global `--results-dir` | Per-subcommand option; top-level `searches.dir` | [ADR 0007](../decisions/0007-search-results-storage.md); grill round 1 |
| Default location | `searches` under the project root | `downloads/searches`; CWD-relative | grill round 1; [glossary](../glossary.md) `Search results directory` |
| Write failure | Log a warning and continue | Fail that search; fail fast at startup | grill round 1 |
| Parsed listing format | JSON object with metadata plus candidates | Plain text lines; TSV with header | [ADR 0007](../decisions/0007-search-results-storage.md); grill round 2 |
| File layout | Flat directory, paired basenames (`<name>.zip` + `<name>.parsed.json`) | One folder per archive; folder per query | [ADR 0007](../decisions/0007-search-results-storage.md); grill round 2 |
| File naming | UTC timestamp, network, channel and offer filename | Offer filename only; query text plus timestamp | [ADR 0007](../decisions/0007-search-results-storage.md); grill round 2 |
| Name collision | Overwrite the existing file | Append counter suffix; skip the new file | [ADR 0007](../decisions/0007-search-results-storage.md); grill round 2 |
| Stored sources | Downloaded archives only | Also chat-line search replies | [glossary](../glossary.md) `Search results archive`; grill round 3 |
| Candidate scope in JSON | Every candidate parsed from the archive, before owned-book and format filtering | Only filtered candidates | [glossary](../glossary.md) `Parsed results listing`; grill round 3 |
| Parse failure | Keep the raw archive; write no parsed listing | Delete the raw archive; raw plus error note | [ADR 0007](../decisions/0007-search-results-storage.md); grill round 3 |

## Behaviour

When a trusted search bot archive offer (`.zip` or `.txt`) is accepted and the DCC transfer
completes, Bookarr saves the archive bytes into the search results directory as the raw archive and
then parses it exactly as today. Chat-line search replies and rejected or duplicate archive offers
write nothing.

Saved file pair, flat inside the search results directory:

- Raw archive: `<stamp>-<network>-<channel>-<offer filename>`, for example
  `20261222T152504Z-irchighway-#ebooks-searchbot_results_for_dune.zip`. The offer keeps its
  received extension and bytes.
- Parsed listing: the same basename with its final suffix replaced by `.parsed.json`, for example
  `20261222T152504Z-irchighway-#ebooks-searchbot_results_for_dune.parsed.json`.

`<stamp>` is the UTC time of saving formatted as `YYYYMMDDTHHMMSSZ`. Network, channel and offer
filename are sanitised with the existing `sanitize_filename` rules so no component can introduce a
path separator or control character; the combined basename is capped at 255 bytes by truncating the
offer filename stem while keeping its final suffix.

An existing file with the same name is overwritten. The directory is created on demand with
`mkdir(parents=True, exist_ok=True)` when the first archive is saved.

Parsed listing content (UTF-8 JSON, `indent=2`, trailing newline, `ensure_ascii=False`):

```json
{
  "query": "Dune",
  "query_kind": "title",
  "network": "irchighway",
  "channel": "#ebooks",
  "timestamp": "2026-12-22T15:25:04Z",
  "source_filename": "searchbot_results_for_dune.zip",
  "candidates": [
    {
      "network": "irchighway",
      "channel": "#ebooks",
      "bot": "Search",
      "pack_number": 12,
      "filename": "Frank Herbert - Dune.epub",
      "title": "Dune",
      "author": "Frank Herbert"
    }
  ]
}
```

- `query` and `query_kind` (`author` or `title`) come from the `Query` that produced the archive;
  backlog mode records `query_kind: "author"`.
- `timestamp` is the same instant as the filename stamp, in ISO 8601 UTC.
- `source_filename` is the archive filename as offered by the search bot, unsanitised.
- `candidates` lists every candidate parsed from the archive, in parse order, before owned-book and
  format filtering; `author` is `null` when no author was parsed.

Failure handling:

- If creating the directory or writing the raw archive fails, Bookarr logs a warning naming the
  error and path and continues parsing the downloaded archive from the temporary directory; the
  search outcome is unaffected.
- If parsing or extraction fails after the raw archive was saved, the raw archive stays and no
  parsed listing is written; the existing failed-search warning path runs unchanged.
- If writing the parsed listing fails, Bookarr logs a warning and continues with the parsed
  candidates.
- Configuration errors (empty path, non-string value, control characters) still fail fast at
  config load like every other path setting. A results path that exists as a regular file is not
  validated at startup; it surfaces as a warning per saved archive.

`summary` counters, logging of archive offers and candidates, and the exit-code rules are
unchanged. Saving a raw archive and writing its parsed listing are each logged at `INFO` with the
written path.

## Configuration and CLI

YAML, a new key under the existing `search` section:

```yaml
search:
  output_dir: downloads
  results_dir: searches
  prioritize_good_users: true
```

- Key: `search.results_dir`, path string, default `searches`. Relative paths resolve against the
  project root, matching `search.output_dir`, `logging.path` and `database.path`; `~` is expanded.
- A missing value, non-string value, empty string or control characters raise a `ConfigError`
  naming `search.results_dir`.
- `search` keeps rejecting unknown keys, so `results_dir` is added to the allowed key set.
- Generated config files written by `ensure_default_config` include `results_dir: searches`
  because `_DEFAULTS["search"]` carries the key; existing config files are back-filled with
  missing defaults on any valid run where defaults are missing
  ([ADR 0009](../decisions/0009-config-backfill-missing-defaults.md)).

CLI, a global option placed before the subcommand:

```bash
bookarr --results-dir /tmp/searches search --title "Dune"
bookarr --results-dir /books/results backlog --library "/books/scifi"
```

- `--results-dir <path>`: overrides `search.results_dir` for both modes. Relative paths resolve
  against the project root like `--database-path`. When absent the YAML/default value is used.
- An empty value or a value with control characters fails config loading with an error naming
  `results_dir`, consistent with `--database-path` (`database_path`).
- Help text: `Directory for saved search results files (overrides search.results_dir; default
  searches).`
- `search --output-dir` is unchanged and still only affects downloaded e-books.

## Design

### Configuration

`src/bookarr/config.py`:

- `_DEFAULTS["search"]` gains `"results_dir": "searches"` after `"output_dir"` so generated YAML
  keeps the two directory keys together.
- `SearchConfig` gains `results_dir: Path` (before the defaulted `prioritize_good_users` field);
  `_parse_search` adds `results_dir` to the allowed key set and resolves it with
  `_resolve_path(section.get("results_dir"), "search.results_dir", project_root)`.
- `ConfigOverrides` gains `results_dir: str | None = None`.
- New `_override_search(cfg, overrides, project_root)` returns `cfg.search` unchanged when
  `overrides.results_dir` is `None`; otherwise it returns `replace(cfg.search,
  results_dir=_resolve_path(overrides.results_dir, "results_dir", project_root))`, so override
  errors use the same `ConfigError` path as `--database-path`.
- `_apply_overrides` passes `search=_override_search(cfg, overrides, project_root)`.

### CLI

`src/bookarr/cli.py`:

- Add a global `@click.option("--results-dir", default=None, help=...)` to the `cli` group and
  pass it into `ConfigOverrides(results_dir=results_dir)`.
- No subcommand option and no change to `_search_config` / `_resolve_output_dir`.

### Saving search results

`src/bookarr/runner.py`:

- Thread `query: Query` from `_collect_private_archive_candidates` through `_collect_search_archive`
  into `_load_search_results_archive`; `_collect_event_candidates` and `_collect_channel_candidates`
  already carry `query`.
- Keep `download_offer` into the existing `tempfile.TemporaryDirectory` so partial transfers never
  leave files in the results directory. After a successful transfer, a new helper saves the pair:
  - `_save_search_archive(config, channel_cfg, offer, archive_path, now)` builds the raw target
    path from the UTC stamp and sanitised components (network and channel capped at 50 bytes so
    the combined basename fits 255 bytes), creates `config.search.results_dir` on demand, writes
    the archive bytes (overwriting), logs the path at `INFO`, then returns the raw target path
    (or `None` when saving failed with a logged warning).
  - `_write_parsed_results(raw_path, query, channel_cfg, offer, candidates, now)` writes the JSON
    listing beside a saved raw path using `json.dumps(..., indent=2, ensure_ascii=False) + "\n"`,
    logging the path at `INFO` or a warning on `OSError`/`UnicodeError`.
  - Saving a raw archive removes any existing paired `.parsed.json` before parsing, so a parse
    failure on a same-name overwrite leaves no listing for the new raw archive.
  - The save instant comes from `_utc_now()` so the filename stamp and JSON `timestamp` share one
    instant; the parsed listing path strips the received `.txt`/`.zip` suffix and appends
    `.parsed.json`.
- `_load_search_results_archive` parses the archive from the downloaded temp path as today, then
  writes the parsed listing only when the raw archive was saved and parsing succeeded. Saving
  helpers catch `OSError` and `UnicodeError` and log warnings; they never raise into the search
  flow.
- Candidate objects are serialised field by field (`network`, `channel`, `bot`, `pack_number`,
  `filename`, `title`, `author`); internal `request` and `request_target` fields are not written.
- No new dependency: `json`, `datetime` (`UTC`) and existing `sanitize_filename`.

### Error handling

- Invalid config/CLI path values fail at config load before any IRC connection, through the
  existing `ConfigError` handling.
- All filesystem failures while saving (`mkdir`, raw write, JSON write) are caught per operation,
  logged as warnings, and never abort or fail the search.
- A parse/extract failure keeps the raw archive and skips the parsed listing, then follows the
  existing failed-search path (`summary.failed_searches` increments, warning logged).
- Overwrite is the write mode for both files, so a same-second identical search replaces the
  previous pair rather than failing.

## Testing

Unit tests under `tests/unit/`, pytest `unit` marker, `uv run` commands, no new dependencies,
95% coverage gate:

- `test_config.py`: absent `results_dir` yields `<project_root>/searches`; relative path resolves
  against project root; absolute path used as-is; `~` expanded; empty, non-string and
  control-character values raise `ConfigError` naming `search.results_dir`; unknown key under
  `search` still rejected; override replaces only `results_dir`; generated config text contains
  `results_dir: searches` after `output_dir`.
- `test_cli.py`: `--results-dir` reaches the config for both `search` and `backlog`; empty value
  exits non-zero with an error naming `results_dir`; `--help` lists `--results-dir`;
  `search --output-dir` still changes only `search.output_dir`.
- `tests/unit/test_runner_runs.py`: an archive download in search mode and in backlog mode writes
  the raw archive and parsed JSON into `search.results_dir`; filenames match
  `<stamp>-<network>-<channel>-<offer filename>` and `<basename>.parsed.json`; JSON metadata
  (`query`, `query_kind`, `network`, `channel`, `timestamp`, `source_filename`) and all parsed
  candidates are written before owned/format filtering; overwriting an existing same-name file
  replaces it; parse failure leaves the raw archive and writes no JSON; a save failure logs a
  warning and the candidates still proceed to download; chat-line replies write nothing; the
  e-book still lands in `search.output_dir`.

## Documentation

- `README.md` Options list gains `--results-dir <path>`; the YAML example gains
  `results_dir: searches` under `search`; the Defaults / configuration prose mentions that
  downloaded search results archives and their parsed JSON listings are saved under
  `searches` by default.

## Decisions made while writing the spec

- `search.results_dir` resolves against the project root via the existing `_resolve_path`, so the
  default `searches` is `<project root>/searches` and matches `output_dir`, `logging.path` and
  `database.path`.
- The override error name is `results_dir` (matching `database_path` / `log_path`), not
  `--results-dir`.
- Downloading stays in the temporary directory and the finished archive is copied into the results
  directory afterwards, so a failed or interrupted DCC transfer never leaves a partial file there
  and no hidden `.part` files appear in `searches/`.
- The parsed listing path replaces the raw archive's final suffix with `.parsed.json` (so a
  `.txt.zip` offer yields `<base>.txt.parsed.json`), giving paired basenames for every accepted
  extension.
- Filename components are sanitised with the existing `sanitize_filename`, and the combined
  basename is capped at 255 bytes by truncating the offer filename stem while keeping its final
  suffix.
- JSON keys are flat top-level metadata fields (`query`, `query_kind`, `network`, `channel`,
  `timestamp`, `source_filename`) plus a `candidates` array of the seven parsed candidate fields;
  `request` and `request_target` are internal and excluded.
- JSON is written with `indent=2`, `ensure_ascii=False` and a trailing newline so files are
  readable and diff-friendly.
- The results directory is not validated at startup; a bad path (for example a regular file)
  surfaces as a per-archive warning under the settled warn-and-continue rule.
- Saving logs at `INFO` (path written) and failures at `WARNING`, adding no new summary counter or
  log-summary field.
