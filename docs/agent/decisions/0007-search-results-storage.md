# Search results storage: raw archive plus parsed JSON listing

Bookarr saves each downloaded search results archive to the search results directory together with a
JSON parsed results listing. The directory is configured as `search.results_dir` (default
`searches`, resolved against the project root) and overridden by the global `--results-dir` option.
Saving applies to both search and backlog modes. Previously the archive was downloaded into a
temporary directory and discarded after parsing, leaving no record of what a search bot returned.

Files are stored flat with paired basenames: the raw archive keeps its received extension and the
parsed listing shares its basename with a `.parsed.json` suffix. Names carry a UTC timestamp,
network, channel and offer filename. An existing file with the same name is overwritten. The
parsed listing is a JSON object with search metadata (query, network, channel, timestamp, source
filename) plus every candidate parsed from the archive before owned-book and format filtering.
The raw archive is kept if parsing fails; no parsed listing is written for it. A write failure logs
a warning and the search continues with the parsed candidates.

## Considered Options

- **Parsed listing only**: loses the original archive bytes and the ability to re-parse later.
- **Raw archive only**: requires re-parsing to inspect what a search returned.
- **Plain text or TSV parsed listing**: readable, but escaping titles containing tabs or newlines is
  ambiguous; JSON carries structured fields unambiguously.
- **Counter-suffixed filenames on collision**: preserves every copy, but accumulates near-duplicate
  files; overwrite keeps the directory small because the timestamp already distinguishes runs.
- **Storing chat-line search replies too**: adds a capture path for replies that were never
  downloaded and creates files when nothing was fetched.
