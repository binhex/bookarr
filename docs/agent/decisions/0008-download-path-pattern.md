# Download destinations: download directory plus path pattern

A downloaded e-book's path is built by expanding a Download path pattern (`search.output_pattern`,
default `%a/%a - %t.%e`, overridden by global `--output-pattern`) of `%a`, `%t`, `%e` and literal
text below the existing Download directory (`search.output_dir`, overridden for search by
`--output-dir`). The token values are metadata-first author/title sanitised as single path
components, while the pattern's literal text is trusted as written (including `..` and a leading
`/`). Search mode uses the whole pattern; backlog mode applies only the final `/`-separated segment
inside each library's author folder, and a download is skipped only when its exact computed
destination already exists.

## Considered Options

- **Single full-path template replacing `search.output_dir`**: one value for path and name, but it
  discards the existing Download directory key and `--output-dir` flag and mixes a base path with
  the pattern.
- **Search mode only**: simpler, but backlog downloads would keep the hardcoded `Title.ext` naming
  the user asked to make configurable.
- **Backlog uses the whole pattern under the author folder**: preserves directory structure but
  nests author folders inside author folders and contradicts the existing library layout.
- **Reject escaping patterns (`..`, leading `/`)**: safer against a shared config, but rejected so
  the pattern literal text stays fully under the user's control; token values are still sanitised
  to single components.
- **Scan the download directory for existing copies**: would avoid re-downloads after a pattern
  change, but adds a metadata-scanning pass to every search run.
