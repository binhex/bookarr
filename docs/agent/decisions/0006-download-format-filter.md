# Download format allow-list with epub-only default

Bookarr only downloads candidates whose filename extension is in an ordered format list, configured
as `download.formats` (default `[epub]`) and overridden for both modes by the global comma-separated
`--format` option (`--format epub,azw3`), which replaces the whole list. Candidates in other
formats are dropped with no fallback, because the user asked to download one chosen format only.
Inside a title group the existing good-user reliability class still ranks first, then position in
the format list, then arrival order; reliability-first keeps a known-bad user's preferred format
from being tried before a known-good user's copy. Only the five extensions Bookarr already parses
(epub, mobi, azw, azw3, pdf) are valid values. Values are normalised (case-folded, optional leading
dot stripped, duplicates removed keeping the first, order preserved). An empty list fails fast, and
unknown values raise a config/usage error naming the allowed extensions. Dropped candidates are
logged at DEBUG; `candidates=` keeps its meaning of all parsed results. Owned-book matching is
unchanged, so a title owned in any format still blocks downloading an allowed format.

## Considered Options

- **Cross-format fallback** (prefer epub, else download another supported format): rejected because
  it would download unwanted formats.
- **Single format value**: rejected in favour of an ordered list so several formats can be allowed
  with a preference order.
- **`search.formats` key**: rejected because the filter governs backlog downloads too.
- **Any extension string**: rejected because the search parsers and library scanner only recognise
  the five supported extensions.
- **Format-aware owned check**: rejected to keep owned matching as defined in the glossary.
- **Empty list as "allow all"**: rejected because it silently changes the setting's meaning.
