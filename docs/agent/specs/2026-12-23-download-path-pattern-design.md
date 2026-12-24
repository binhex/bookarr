# Bookarr Download Path Pattern Design

Date: 2026-12-23
Status: Draft for user review
Related: [glossary](../glossary.md), [download path pattern ADR](../decisions/0008-download-path-pattern.md),
[config auto-generation ADR](../decisions/0005-config-auto-generation.md),
[download format filter spec](2026-12-21-download-format-filter-design.md),
[search results storage spec](2026-12-22-search-results-storage-design.md)

This spec makes the path of each downloaded e-book configurable through a Download path pattern
built from author, title and extension tokens. The pattern is configured as `search.output_pattern`
(global CLI override `--output-pattern`) and resolved below the existing Download directory
(`search.output_dir`) in search mode, while backlog mode applies only its final `/`-separated
segment inside each library's author folder. The built-in default is `%a/%a - %t.%e`, which places
search downloads at `<project root>/downloads/<Author>/<Author> - <Title>.<ext>`.

## Problem

`resolve_destination` in `src/bookarr/runner.py` hardcodes the downloaded e-book's layout: search
mode writes `<output_dir>/<Author> - <Title>.<ext>` flat into the download directory, and backlog
mode writes `<author folder>/<Title>.<ext>`. Users cannot group downloads into author folders or
choose a filename style such as `Title by Author.epub`, and there is no way to set either through
YAML or the CLI beyond the download base directory (`search.output_dir` / `search --output-dir`).

## Goals and Non-Goals

### Goals

- Build downloaded e-book paths from a Download path pattern with tokens `%a` (author), `%t`
  (title) and `%e` (extension without leading dot), plus `%%` for a literal percent sign.
- Default to `%a/%a - %t.%e`: search downloads land in
  `<project root>/downloads/<Author>/<Author> - <Title>.<ext>`.
- Configure the pattern in YAML (`search.output_pattern`) and via a global CLI option
  (`--output-pattern`).
- Search mode expands the whole pattern below `search.output_dir`; backlog mode applies only the
  final `/`-separated segment inside the library's author folder.
- Keep metadata-first author/title resolution with candidate fallback, sanitise token values as
  single path components, truncate overlong path segments, and reject invalid patterns at load.
- Keep existing-file handling unchanged: skip only when the exact computed destination exists.

### Non-Goals

- No single full-path template replacing `search.output_dir` or `search --output-dir`.
- No search-only scope: backlog gets the filename portion too.
- No extra tokens beyond `%a`, `%t` and `%e`, and no auto-appending the extension when `%e` is
  missing from the pattern.
- No rejection of pattern literal text that leaves the Download directory (`..` segments or a
  leading `/`), and no validation of the pattern against the filesystem at startup.
- No scan of the Download directory to detect copies stored under other names or paths.
- No change to extension filtering (`download.formats`), candidate parsing, query matching,
  candidate ordering, owned-book matching rules, the database schema, summary counters, or search
  results storage (`searches/`).
- No change to library scanning beyond filename fallback recognition for the nested default layout.
- No per-mode pattern setting and no option on the `search`/`backlog` subcommands beyond the
  existing `search --output-dir`.

## Settled Decisions

| Decision | Chosen | Rejected alternative | Source |
| --- | --- | --- | --- |
| Scope of the pattern | Both modes: search uses the whole pattern, backlog its final `/` segment | Search mode only; backlog whole pattern under author folder; flatten separators | [ADR 0008](../decisions/0008-download-path-pattern.md); [glossary](../glossary.md) `Download path pattern`; grill round 1, round 4 |
| Shape of the setting | Base Download directory plus relative pattern | Single full-path template replacing `search.output_dir` | [ADR 0008](../decisions/0008-download-path-pattern.md); [glossary](../glossary.md) `Download directory`; grill round 1 |
| Setting name | `search.output_pattern` / global `--output-pattern` | `output_format` (clashes with extension formats); `output_path` | [glossary](../glossary.md) `Download path pattern`; grill round 3 |
| Default pattern | `%a/%a - %t.%e` | Flat `<author> - <title>` layout; `<title> by <author>` default | grill round 1; comment context |
| Tokens and grammar | Case-sensitive `%a`, `%t`, `%e` and `%%` literal only; other `%` sequences rejected at load | Unknown tokens kept literal; case-insensitive tokens | [glossary](../glossary.md) `Download path pattern`; grill round 2 |
| Extension token | `%e` expands to lowercase extension without leading dot | Leading dot included | grill round 1 |
| Extension requirement | Pattern must contain `%e` in its final path segment | Auto-append extension; allow extensionless filenames | grill round 2; spec decision |
| Value source | Embedded metadata first, candidate filename fallback | Candidate filename values only; metadata only with failure | [glossary](../glossary.md) `Download path pattern`; grill round 1 |
| Multiple creators | Joined with `,` into one `%a` value | First creator only; joined with ` and ` | grill round 3 |
| Missing values | `%a` falls back to `Unknown Author`, `%t` to `unknown` | `Unknown` for both; empty string | grill round 3 |
| Pattern literal text | Used as written, including `..` and leading `/`; token values sanitised as single components | Reject escaping patterns; sanitise values only; no sanitisation | [ADR 0008](../decisions/0008-download-path-pattern.md); [glossary](../glossary.md) `Download path pattern`; grill round 2, round 4 |
| Backlog filename portion | Text after the last `/`; a pattern ending in `/` has no usable final segment and is rejected at load | Whole pattern under the author folder; flatten `/` to `_` | [ADR 0008](../decisions/0008-download-path-pattern.md); grill round 4 |
| Overlong segments | Truncate each expanded segment to 255 UTF-8 bytes, keeping the extension tail from the last `%e` where possible | Blind truncation; let the write fail | grill round 4 |
| Existing downloads | Skip only when the exact computed destination exists | Scan the Download directory for a normalized-title copy | [ADR 0008](../decisions/0008-download-path-pattern.md); grill round 2 |

## Behaviour

### Pattern expansion

The pattern is expanded left to right:

| Text | Expands to |
| --- | --- |
| `%a` | Author value resolved as metadata author(s) joined with `,`, else candidate author, else `Unknown Author`, sanitised as one path component |
| `%t` | Title value resolved as metadata title, else candidate title, sanitised as one path component (`unknown` when blank after sanitisation) |
| `%e` | Lowercase extension without the leading dot (for example `epub`); empty string when no supported extension is known |
| `%%` | A literal `%` |
| Any other character | Copied as written, including `/`, `.`, spaces and `..` segments |

- `%a` and `%t` values use the existing placement resolution in `_place_download`: metadata
  values first (creators joined `", "`), candidate values when metadata is missing. `resolve_destination`
  receives those resolved values directly; `Unknown Author` applies only when `%a`'s value is empty.
- Token values are sanitised as single path components using the existing component rules: `\` and
  `/` become `_`, unsafe filename characters (`<>:"|?*`) become `_`, control characters are removed,
  surrounding spaces and dots are trimmed, and a blank result becomes `unknown`. A token value can
  therefore never create an extra directory or escape the segment.
- `%e` is the extension selected by the existing `_safe_extension(offer.filename,
  candidate.filename)` path, normalised like today: lowercase; only one of the supported extensions
  (`epub`, `mobi`, `azw`, `azw3`, `pdf`) is kept, otherwise empty. When `%e` is empty, the literal
  text around it is kept as written (so `%a - %t.%e` ends with a trailing dot; real downloads always
  carry an allowed format extension because of the format filter).
- `%%` produces `%` without being treated as a token, so `%a%%` yields `Author%`.

### Destination paths

Search mode uses the whole expanded pattern below `config.search.output_dir`:

```text
search.output_dir = /data/bookarr/downloads
search.output_pattern = %a/%a - %t.%e
author = J K Rowling, title = The Ickabog, extension = .epub
-> /data/bookarr/downloads/J K Rowling/J K Rowling - The Ickabog.epub

search.output_pattern = %a/%t by %a.%e
-> /data/bookarr/downloads/J K Rowling/The Ickabog by J K Rowling.epub
```

- The pattern is joined to `search.output_dir` as written. A pattern whose first character is `/`
  is an absolute path and ignores `search.output_dir`; `..` segments resolve relative to
  `search.output_dir` and may leave it. No filesystem resolution or normalisation is done at load.
- Parent directories are created on demand with the existing
  `destination.parent.mkdir(parents=True, exist_ok=True)`, so nested folders such as `<Author>/`
  appear on first download.
- `search --output-dir` keeps changing only the base directory `search.output_dir`; the pattern
  always expands below the chosen base directory.

Backlog mode uses only the final `/`-separated segment of the pattern, expanded with the same
tokens and values, as the filename inside the library author folder:

```text
pattern = %a/%a - %t.%e
author folder = /books/scifi/Rowling, J. K.
expanded filename = J. K. Rowling - The Ickabog.epub
-> /books/scifi/Rowling, J. K./J. K. Rowling - The Ickabog.epub
```

- Directory components before the last `/` are ignored in backlog mode; the library's existing
  author folder layout is unchanged (matched author folder, else `<library>/<author>`).
- With the default pattern, backlog mode now names new files `<Author> - <Title>.<ext>` instead of
  `<Title>.<ext>`; this is an intended consequence of applying the filename portion to both modes.
- Backlog mode does not use `search.output_dir`.

### Library filename fallback

When a library scan falls back to filename parsing because embedded metadata is missing or
partial, a nested file whose parsed filename author matches its folder author (fully or via a
shared co-author) yields that folder author and the parsed filename title, including nested
`Author - Title.ext` and `Title by Author.ext` filenames. Other legacy folder/title layouts whose
filename author does not match the folder author keep the existing folder-title rules.

### Segment length

After expansion, each `/`-separated path segment is checked in UTF-8 bytes:

- A segment of at most 255 bytes is kept unchanged.
- A segment longer than 255 bytes that contains an `%e` token keeps its extension tail: the
  expansion from the final `%e` onward plus a single literal `.` immediately before that `%e` when
  present (so `.epub` survives). The prefix before that tail is truncated UTF-8-safely to the
  remaining byte budget, trimming trailing spaces and dots; an empty prefix becomes `unknown`.
- A segment longer than 255 bytes without `%e` is truncated UTF-8-safely to 255 bytes and trimmed
  like the existing filename helper (`unknown` if the result is blank).
- If the preserved extension tail itself exceeds 255 bytes, or the truncated prefix (including an
  `unknown` fallback) combined with the tail still exceeds 255 bytes, the segment falls back to
  plain UTF-8-safe truncation.

### Existing files and failures

- After a successful transfer the destination is computed and, if that exact path is an existing
  regular file, the existing file is kept, the newly downloaded temporary file is discarded, and
  the result is marked skipped at INFO, exactly as today. A changed pattern may therefore download
  a book once again under its new path. A destination that resolves to a directory is not treated
  as an existing book and fails placement instead.
- Placement errors (for example a parent path component that is an existing regular file, or a
  permission failure while creating folders) follow the existing download failure handling and
  retry rules unchanged.
- A download that is not re-downloaded because its recorded completed destination lies outside
  the target root (possible only with an escaping pattern) is not treated as completed; the pack
  is requested again and the exact-destination skip keeps the existing file. The existing
  `_path_within_target` containment check is not changed.
- Summary counters, log formats, search results archive/JSON storage, format filtering, owned-book
  checks and database rows are unchanged. No new counter or log field is added.

## Configuration and CLI

YAML, a new key under the existing `search` section:

```yaml
search:
  output_dir: downloads
  output_pattern: "%a/%a - %t.%e"
  results_dir: searches
  prioritize_good_users: true
```

- Key: `search.output_pattern`, string, default `%a/%a - %t.%e`.
- A non-string value, blank/empty string or control characters raise a `ConfigError` naming
  `search.output_pattern`.
- Grammar validation (fail fast at config/CLI load, before any IRC connection):
  - `%a`, `%t`, `%e` and `%%` are recognised, case-sensitively.
  - Any other `%` sequence, including `%x`, `%A` and a trailing `%`, raises a `ConfigError` naming
    `search.output_pattern` and the unsupported sequence.
  - The final `/`-separated segment must contain at least one `%e`; a pattern without `%e` in its
    final segment (including one ending in `/`) raises a `ConfigError` naming
    `search.output_pattern`.
- `search` keeps rejecting unknown keys, so `output_pattern` is added to the allowed key set.
- Generated config files written by `ensure_default_config` include `output_pattern: "%a/%a - %t.%e"`
  after `output_dir`, because `_DEFAULTS["search"]` carries the key. Existing config files are
  back-filled with missing defaults on any valid run where defaults are missing, including
  `output_pattern`, with the original copied to `<file>.bak` when no backup exists yet
  ([ADR 0009](../decisions/0009-config-backfill-missing-defaults.md)).

CLI, a global option placed before the subcommand:

```bash
bookarr --output-pattern "%a/%t by %a.%e" search --title "Dune"
bookarr --output-pattern "%a/%t.%e" backlog --library "/books/scifi"
```

- `--output-pattern <pattern>`: overrides `search.output_pattern` for both modes. When absent the
  YAML/default value is used. CLI overrides are runtime-only and are not written into the config
  file.
- An empty value, control characters or an invalid pattern fail config loading with an error
  naming `output_pattern`, consistent with `--results-dir`.
- Help text: `Download path pattern for saved books (overrides search.output_pattern; default %a/%a - %t.%e).`
- `search --output-dir` is unchanged and still only replaces `search.output_dir`.

## Design

### Configuration

`src/bookarr/config.py`:

- `_DEFAULTS["search"]` gains `"output_pattern": "%a/%a - %t.%e"` between `output_dir` and
  `results_dir` so generated YAML keeps the related keys together.
- `SearchConfig` gains `output_pattern: str` after `output_dir` and before `results_dir` (keeping
  the defaulted `prioritize_good_users` last).
- New `validate_output_pattern(value: Any, name: str) -> str`: requires a `str`, rejects control
  characters and blank values, scans the pattern for `%%`, `%a`, `%t`, `%e` (rejecting any other
  `%` sequence) and requires `%e` in the final `/`-separated segment. Every error names `name`.
- `_parse_search` adds `output_pattern` to the allowed key set and sets it from
  `validate_output_pattern(section.get("output_pattern"), "search.output_pattern")`.
- `ConfigOverrides` gains `output_pattern: str | None = None`.
- `_override_search(cfg, overrides, project_root)` applies `results_dir` (as today) and
  `validate_output_pattern(overrides.output_pattern, "output_pattern")` when present, returning a
  single `replace(cfg.search, ...)`; returns `cfg.search` unchanged when neither override is set.

### CLI

`src/bookarr/cli.py`:

- Add a global `--output-pattern` option to the `cli` group with help
  `Download path pattern for saved books (overrides search.output_pattern; default %a/%a - %t.%e).`
  and pass it into `ConfigOverrides(output_pattern=output_pattern)`.
- No subcommand option is added and `_search_config` / `_resolve_output_dir` are unchanged.

### Destination expansion

`src/bookarr/config.py` and `src/bookarr/runner.py`:

- New `expand_output_pattern(pattern, *, author, title, extension, backlog) -> Path` in
  `config.py`, next to the validator so both share the token grammar. Parameters: `pattern: str`,
  `author: str | None`, `title: str | None`, `extension: str`, `backlog: bool`:
  - For `backlog=True`, starts from the segment after the last `/` of the pattern; otherwise uses
    the whole pattern.
  - Expands `%a`, `%t`, `%e` and `%%` to text, sanitising `%a` and `%t` values with the component
    rules (`\` and `/` to `_`, then `sanitize_filename`, with `Unknown Author` applied to an empty
    author and `unknown` from a blank title).
  - Splits the expanded text on `/`, truncates each segment over 255 UTF-8 bytes per the rules
    above, rejoins with `/` and returns a relative/absolute `Path` (search) or final filename
    `Path` (backlog).
- `resolve_destination` gains a required keyword `output_pattern: str` and keeps its existing
  parameters and mode checks:
  - Normalises the extension exactly as today (leading dot added, lowercased, kept only when in
    `SUPPORTED_EXTENSIONS`, else empty) and passes the extension without the dot to
    `expand_output_pattern`.
  - Search mode returns `output_dir / expanded`; backlog mode requires `author_dir` and returns
    `author_dir / expanded_filename`.
- `_place_download` gains `output_pattern: str` and passes it through to `resolve_destination`;
  `_attempt_pack` supplies `config.search.output_pattern`. No other caller computes destinations.
- `_place_download` creates `destination.parent` (`parents=True, exist_ok=True`) before checking
  `destination.is_file()`; only existing regular files are kept as skipped.
- `_fetch_download` continues to download into the temporary location, and `_place_download`
  moves the temporary file into place through a new `_move_into_place(temp, destination)` helper:
  it tries `temp.replace(destination)` and, on `OSError` with `errno.EXDEV` (absolute/escaping
  patterns that land on another filesystem), copies the bytes into a `.bookarr-*.part` staging file
  in `destination.parent`, copies the temp file mode, replaces the destination, and cleans the
  staging file on any failure before re-raising. Other errors propagate unchanged, so a failed
  transfer leaves no partial file in a created download directory.

### Error handling

- Invalid pattern values in YAML or CLI fail at config load before IRC connection, through the
  existing `ConfigError` path.
- Destination computation does not raise on valid patterns; filesystem errors during `mkdir` or
  `replace` follow the existing download retry/failure path.
- No new dependencies: `re` (already imported in `config.py`), `pathlib`, existing
  `sanitize_filename`, `SUPPORTED_EXTENSIONS` and `_safe_extension`.

## Testing

Unit tests under `tests/unit/`, pytest `unit` marker, `uv run` commands, no new dependencies,
95% coverage gate:

- `test_config.py`: absent `output_pattern` yields `%a/%a - %t.%e`; valid custom patterns load;
  generated config contains `output_pattern: "%a/%a - %t.%e"` after `output_dir`; non-string,
  blank, control-character values raise `ConfigError` naming `search.output_pattern`; unknown
  `%x`, uppercase `%A`, trailing `%` and missing `%e` (including `%a/%t` and `%a/%e/`) are
  rejected naming `search.output_pattern`; `%%` literal and `%e` in non-final segment with `%e`
  also in final segment accepted; override replaces only `output_pattern` and errors name
  `output_pattern`; existing config lacking the key deep-merges the default.
- `test_cli.py`: global `--output-pattern` reaches config for both `search` and `backlog` without
  changing `output_dir`; blank or invalid pattern exits non-zero naming `output_pattern`; `--help`
  lists `--output-pattern`; `search --output-dir` still changes only `search.output_dir`.
- `test_runner_download.py`: `resolve_destination` default search path nested by author; custom
  `%a/%t by %a.%e`; `%%` expands to `%`; metadata-first author/title and candidate fallback;
  multiple creators joined `,`; `Unknown Author` / `unknown` fallbacks; token values with `/`,
  `\` and unsafe characters stay one component; `%e` values per extension and empty extension;
  absolute pattern ignores `output_dir`; `../` pattern escapes `output_dir`; backlog uses the
  final segment inside `author_dir`; overlong segments truncate to 255 bytes keeping `.ext`;
  existing destination is kept without replacing.
- `test_runner_runs.py`: search download creates the nested default author folder and lands at
  `output_dir/<Author>/<Author> - <Title>.epub`; custom pattern end-to-end; backlog download lands
  at `<author folder>/<Author> - <Title>.epub` by default and honours a custom final segment;
  existing tests asserting the old flat layout are updated to the new default.

## Documentation

- `README.md` global options list gains `--output-pattern <pattern>` with the default and token
  meaning (`%a`, `%t`, `%e`, `%%`); Defaults notes the nested default download layout
  `downloads/<Author>/<Author> - <Title>.<ext>` and that backlog applies the final segment inside
  the library author folder.
- The YAML example gains `output_pattern: "%a/%a - %t.%e"` under `search` after `output_dir`.
- The `search` subcommand option note still lists only `--output-dir`.

## Decisions made while writing the spec

- `%e` must appear in the final `/`-separated segment, not merely anywhere in the pattern, so a
  saved filename always carries the extension placement; a pattern ending in `/` fails the same
  check because its final segment is empty.
- Grammar validation and pattern expansion both live in `src/bookarr/config.py`
  (`validate_output_pattern`, `expand_output_pattern`) so config load and `resolve_destination`
  cannot drift; `runner.py` imports `expand_output_pattern` at runtime (config does not import
  runner).
- Token component sanitisation reuses the existing `\` and `/` replacement plus
  `sanitize_filename` rules (including blank-to-`unknown`), while `%a` applies its `Unknown Author`
  fallback before sanitisation.
- `%e` expands to the extension selected by the existing `_safe_extension` normalisation (only a
  supported extension survives, lowercased, without its dot); when it is empty the literal pattern
  text stays as written.
- Segment truncation keeps the literal `.` immediately before the final `%e` as part of the
  extension tail, so `%a - %t.%e` over 255 bytes keeps `.epub`; if the preserved tail alone
  exceeds 255 bytes the segment falls back to plain UTF-8-safe truncation.
- `resolve_destination` gains a required `output_pattern` keyword and `_place_download` gains
  `output_pattern`, threaded from `config.search.output_pattern` in `_attempt_pack`; the existing
  `_path_within_target` completed-record containment check is kept, so a destination escaped via
  `..` or a leading `/` is re-requested on later runs and then skipped by the exact-destination
  check.
- The default backlog filename changes to `<Author> - <Title>.<ext>` because the default pattern's
  final segment is `%a - %t.%e`; existing tests asserting `<Title>.<ext>` are updated.
- Config errors name `search.output_pattern` and override errors name `output_pattern`, matching
  the existing `results_dir` naming pattern.
