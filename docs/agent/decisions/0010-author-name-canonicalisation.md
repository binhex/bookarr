# Canonical author names in download destinations

Download destinations use a canonical `<firstname> <surname>` value for `%a` only, leaving stored
records, search-results listings and author matching on the raw author text: a `Surname, Given`
name is reordered to `Given Surname` with any suffix (`Jr`, `Sr`, `II`, `III`, `IV`) appended as a
plain trailing word, whitespace is collapsed, trailing format annotations are stripped, initials
are rendered dotted with spaces (`J. K.`), multiple creators are canonicalised individually and
joined with ` & `; in search mode, when the candidate matches an author query, a one-word
resolved author takes the canonicalised spelling (all-lowercase words capitalised) of the first
such author query (input order), while backlog leaves one-word authors unchanged. The existing
co-author heuristic decides whether a comma list is separate creators or a single `Surname,
Given` name. Books already
downloaded under older non-canonical names are left in place; no migration is performed and the
exact-destination existence check is unchanged.

## Considered Options

- **Keep the raw metadata author**: preserves the file's own text but leaves the reported
  `Walliams, David` / `Walliams` / `David Walliams` folders inconsistent.
- **Rewrite author text everywhere**: would change stored records, listings and matching, and
  title-casing metadata risks damaging names such as `McDonald` or `de la Cruz`.
- **Join multiple creators with `,`**: keeps the existing join, but collides with the
  `Surname, Given` comma form.
- **Migrate existing downloads to canonical folders**: cleans old folders but changes paths
  recorded in the database and risks collisions; the user chose to leave existing files alone.
- **Leave one-word authors unchanged**: `downloads/Walliams` would never merge with
  `downloads/David Walliams` even when the user searched `--author David walliams`.
