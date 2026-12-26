# Bookarr Author Name Canonicalisation Design

Date: 2026-12-25
Status: Implemented
Related: [glossary](../glossary.md),
[author name canonicalisation ADR](../decisions/0010-author-name-canonicalisation.md),
[download path pattern spec](2026-12-23-download-path-pattern-design.md),
[download path pattern ADR](../decisions/0008-download-path-pattern.md)

This spec makes the `%a` value used in download destinations a Canonical author name in the
`<firstname> <surname>` form. The same author currently lands in folders such as
`downloads/Walliams, David`, `downloads/David Walliams` and `downloads/Walliams` because `%a`
uses raw embedded metadata creator text. Only download destinations change: stored pack records,
search-results listings, `Candidate` fields, logs, library scanning and author matching keep the
raw author text. This supersedes the earlier `%a` join decision (multiple creators joined with
`", "`) in the [download path pattern spec](2026-12-23-download-path-pattern-design.md):
destinations now join canonical creators with ` & `; pattern grammar and tokens are unchanged.

## Problem

A downloaded e-book's destination comes from `resolve_destination` ->
`expand_output_pattern`, using the embedded metadata creators first and the candidate filename
author as fallback (`_placement_metadata` in `src/bookarr/runner.py`). Multiple metadata creators
are joined with `", "`. The three folders in `downloads/` show the result:

- `downloads/Walliams, David/Walliams, David - Demon Dentist.epub` - metadata creator
  `Walliams, David`.
- `downloads/Walliams/Walliams - Joe Millionnaire.epub` - metadata creator `Walliams`; its search
  candidate offer was `David Walliams - Joe Millionnaire [FR].epub`, matched by
  `--author "David walliams"` (`searches/20261223T184421Z-undernet-#Bookz-SearchBot_results_for_
  David Walliams.txt.parsed.json`).
- `downloads/David Walliams/David Walliams - Gangsta Granny.epub` - metadata creator
  `David Walliams`.

`author_matches` already treats `Walliams, David` and `David Walliams` as the same author for
matching, but the destination text is copied raw, so one author is split across several folders.

## Goals and Non-Goals

### Goals

- Compute one Canonical author name for the `%a` token in download destinations (search folders
  and filenames, and the backlog filename segment).
- Reorder `Surname, Given` names to `Given Surname`, tidy spacing and trailing format annotations,
  and render initials as dotted, spaced capitals (`J. K. Rowling`).
- Reorder a suffix form `King, Martin Luther, Jr.` to `Martin Luther King Jr.` without the comma.
- Canonicalise multiple creators individually and join them with ` & `.
- Keep metadata author casing; title-case query-sourced authors only.
- Resolve a single-word author in search mode from the author query that matched the candidate.
- Apply this to download destinations only; leave existing files, stored records, listings,
  matching and backlog library folders untouched.

### Non-Goals

- No change to `Candidate.author`, `Candidate` parsing, `PackRecord` author/title fields, parsed
  search-results listings, logs, `PackResult.author`/`authors`, or the same-run owned-book ledger.
- No change to `author_matches`, `author_matches_full`, `is_owned`, library scanning, backlog
  author discovery, backlog search queries, or `author_dir` selection.
- No renaming, moving, migrating or scanning of existing downloads or old author folders.
- No change to `search.output_pattern`, `--output-pattern`, pattern grammar, token sanitisation,
  segment truncation, extension handling or the title token `%t`.
- No change to metadata-first source priority (embedded metadata, candidate filename fallback) and
  no new metadata source or network lookup.
- No new CLI options, config keys or dependencies.

## Settled Decisions

| Decision | Chosen | Rejected alternative | Source |
| --- | --- | --- | --- |
| Canonical format | `Surname, Given` reordered to `Given Surname`; already given-first names keep their order | Keep raw metadata author; use candidate author only | [ADR 0010](../decisions/0010-author-name-canonicalisation.md); [glossary](../glossary.md) `Canonical author name`; grill round 1 |
| Tidy formatting | Collapse whitespace, strip trailing format annotations, render initials as `J. K.` | Leave initials as written; whitespace only | grill round 2 |
| Suffix | `King, Martin Luther, Jr.` -> `Martin Luther King Jr.` (comma dropped) | Keep `Martin Luther King, Jr.`; leave suffix forms unchanged | grill round 3 |
| Casing | Metadata author casing preserved; query-sourced names title-cased | Keep all casing; title-case all author names | grill round 2 |
| Multiple creators | Canonicalise each creator separately and join with ` & ` | Keep `,` join; first creator only | grill round 1 |
| Comma ambiguity | Use the existing co-author heuristic to separate co-authors from `Surname, Given` | Canonicalise metadata tuples only; swap any single-word-before-comma form | grill round 3 |
| One-word author | In search mode use the spelling of the matching author query (title-cased) | Leave one-word authors unchanged; fall back to candidate filename author | grill round 1 |
| Query selection | First author query in input order whose match accepts the candidate | Direct `author_matches(one-word, query)`; longest matching query | grill round 2, round 3 |
| Scope | Download paths only (`%a` in computed destinations) | Also stored records/listings; everywhere authors appear | [ADR 0010](../decisions/0010-author-name-canonicalisation.md); grill round 1 |
| Existing downloads | Leave old files and folders in place; exact computed destination check unchanged | Skip when an equivalent old file exists; rename existing files/folders | [ADR 0010](../decisions/0010-author-name-canonicalisation.md); grill round 2 |

## Behaviour

### Canonical author computation

The raw author is resolved as today: embedded metadata creators first (`metadata_authors`), then
`candidate.author` as fallback when no metadata author exists. Missing authors remain missing so
`expand_output_pattern` applies its existing `Unknown Author` fallback before sanitisation.

To build the Canonical author name:

1. Split each raw author value into individual names using the existing co-author rules, preserving
   original text and case:
   - split on `&`, `;` and the word `and` (the existing `_author_names` rules);
   - within each part, treat a comma list as separate co-authors only when every comma segment has
     at least two words and none ends with a single-letter initial (the existing
     `_comma_coauthor_names` rules);
   - otherwise keep the part as one name to process as a single author.
2. For each individual name:
   - Trim and collapse runs of whitespace to single spaces and strip trailing format annotations
     with the existing `strip_trailing_annotations` rules (for example `(epub)`, `[retail]`).
   - Detect a trailing suffix among `Jr`, `Sr`, `II`, `III`, `IV` (case-insensitive, optional
     trailing period) either as the final comma segment or as the final word of the last segment;
     remove it and keep it to append at the end.
   - After suffix removal, if the name has exactly one comma with non-empty `Surname, Given`
     parts, reorder it to `Given Surname`. If it has more comma segments that are not co-authors,
     leave the name in its tidied source order. A name with no comma keeps its order.
   - Normalise initials: a token made only of ASCII letters and periods that is an initials token
     (single letter with or without a period, a 2-3 letter ASCII token that is all uppercase or
     all lowercase and vowel-less using the shared `is_initials_like` rule, or dotted runs such as
     `J.K.`) becomes one single capital letter with a period per letter, separated by single
     spaces. So `J.K. Rowling`, `J. K. Rowling`, `JK Rowling` and `J K Rowling` all become
     `J. K. Rowling`; title-case short names such as `Ng` and vowel-containing all-caps names such
     as `BEN`, `TOM` and `LI` are not initials. Extracted suffixes (`II`, `III`, `IV`) are excluded
     from initials normalisation. Ordinary words keep their original casing.
   - Append the extracted suffix after the name with a single space and no comma, retaining its
     written period (`Jr.`).
3. Join all canonicalised individual names with ` & `.

The transformation is idempotent: canonicalising an already canonical name returns it unchanged.

### Query-sourced casing and single-word authors

Search mode (`run_search`) carries the run's author queries in input order (the `Query` objects
with `kind == "author"`, excluding the internal spaced-initials retry variants).

- Title-casing applies only to a name taken from an author query: capitalise the first letter of
  each word part (split on whitespace, hyphen and apostrophe) when that part is entirely lowercase;
  leave mixed-case or uppercase words untouched (`david walliams` -> `David Walliams`, `McDonald`
  unchanged, `de la Cruz` -> `De La Cruz`).
- If the canonicalised raw author consists of exactly one name with a single whitespace-free token
  (for example `Walliams`) and the run is search mode, find the first author query in input order
  for which `candidate_matches_query(candidate, Query("author", value))` is true. If one exists,
  replace the author with that query value title-cased and canonicalised by the same rules.
  If no author query matches, or the run is backlog mode, keep the canonical one-word author.
- Backlog mode never applies the query-author replacement; its internal per-library author query
  is not a run input author query. Its `%a` still gets the normal canonical formatting.
- A missing author is not replaced by a query; it keeps the existing `Unknown Author` fallback.

### Destination application

`_place_download` computes the destination author from `metadata_authors` (or the single fallback
author) and passes only that value to `resolve_destination` -> `expand_output_pattern`. Every `%a`
occurrence in the pattern expands with that canonical value. The raw
`author = meta_author or candidate.author` value continues to be returned in the placement result,
stored in `PackRecord`, written to listings and used for ownership records.

Search folders and filenames therefore use the canonical author, for example:

- metadata `Walliams, David` -> `downloads/David Walliams/David Walliams - Demon Dentist.epub`;
- metadata `Walliams` under a matching `--author "David walliams"` search ->
  `downloads/David Walliams/David Walliams - Joe Millionnaire.epub`;
- metadata `Walliams` with no matching author query or in backlog mode ->
  `downloads/Walliams/Walliams - Joe Millionnaire.epub`;
- metadata creators `Francesca Simon` and `Tony Ross` ->
  `downloads/Francesca Simon & Tony Ross/Francesca Simon & Tony Ross - <Title>.epub`;
- backlog download with metadata `Walliams, David` inside the library author folder `Walliams` ->
  `<library>/Walliams/David Walliams - <Title>.epub` (folder and `author_dir` unchanged).

### Existing files and failures

- No migration: existing `downloads/Walliams, David` and `downloads/Walliams` folders remain
  untouched.
- The existing exact-destination check is unchanged: a future download is skipped only when the
  exact computed canonical destination already exists; an old non-canonical file does not block
  placing the canonical path, and the old file is not removed.
- Completed pack records, their recorded `destination_path` lookup and `_path_within_target`
  checks are unchanged.
- Canonicalisation is a pure string transformation that does not raise for non-empty author text;
  `None` or blank author values keep the existing `Unknown Author` path. Sanitisation and segment
  truncation still happen in `expand_output_pattern`.

## Design

- `src/bookarr/normalize.py`: add a public `canonical_author_name(value: str, *, title_case: bool = False) -> str`
  (with docstring and type hints) that splits, reorders, tidies, normalises initials and joins with
  ` & `; reuse the existing co-author heuristic, suffix set and `strip_trailing_annotations`; add a
  shared public `is_initials_like(token: str, *, allow_uppercase_vowels: bool = False) -> bool`
  used by canonicalisation (strict default) and `search.author_query_variant`
  (`allow_uppercase_vowels=True` preserves its documented all-uppercase-or-vowel-less retry rule).
- `src/bookarr/runner.py`:
  - add a small helper that turns `metadata_authors` (or the fallback author), the candidate and
    the run's author queries into the destination author value using `canonical_author_name`;
  - thread `author_queries: Sequence[str] = ()` through `run_search` -> `_execute_groups` ->
    `download_candidate` -> `_attempt_pack` -> `_place_download`; `run_search` passes the
    input-order author query values (`query.value` for `query.kind == "author"`), and backlog
    passes the default empty sequence;
  - `_place_download` computes the destination author from the raw metadata creators tuple (not
    from the `", "`-joined display string) or candidate fallback, calls `resolve_destination` with
    it, and keeps returning the raw author/title/authors tuple.
- `src/bookarr/config.py`: unchanged. `expand_output_pattern` keeps receiving an already canonical
  author string and applies only its existing component sanitisation and truncation.
- `resolve_destination` keeps its signature and remains usable directly with arbitrary author
  strings; canonical formatting belongs to placement, not pattern expansion.

## Testing

Unit tests under `tests/unit/`, pytest `unit` marker, `uv run` commands, 95% coverage gate:

- `test_normalize.py`: `canonical_author_name` covers `Walliams, David` -> `David Walliams`;
  `David Walliams` unchanged; whitespace collapse; trailing annotation stripping; initials
  variants (`J.K. Rowling`, `J. K. Rowling`, `JK Rowling`, `J K Rowling`) -> `J. K. Rowling`;
  `King, Martin Luther, Jr.` -> `Martin Luther King Jr.`; co-author splitting of
  `Francesca Simon, Tony Ross` -> `Francesca Simon & Tony Ross`, `&`/`;`/`and` splitting;
  comma forms not matching the co-author heuristic (`Walliams, David`) reorder instead of split;
  multi-comma non-co-author names stay in source order; query `title_case=True` preserves
  mixed-case words; idempotence.
- `test_runner_download.py`: placement with metadata author `Walliams, David` writes
  `David Walliams/David Walliams - <Title>.<ext>` while `PackResult.author` stays
  `Walliams, David`; multiple metadata creators are canonicalised individually and join with
  ` & `; candidate-author fallback is canonicalised; one-word metadata author with matching author
  query uses title-cased query spelling; one-word author without a matching query or with a
  single-word candidate author that does not match the query stays unchanged; missing metadata
  author keeps
  `Unknown Author`; existing canonical destination is kept; an old non-canonical file does not
  block the canonical destination; direct `resolve_destination`/`expand_output_pattern` behaviour
  is unchanged.
- `test_runner_runs.py`: search run from the reported data (candidate
  `David Walliams - Joe Millionnaire [FR].epub`, metadata author `Walliams`, query
  `David walliams`) creates `downloads/David Walliams/David Walliams - ...epub` while the pack
  record keeps the raw candidate author `David Walliams` and parsed-listing assertions elsewhere
  keep raw candidate authors such as `J K Rowling`; first matching query in input order wins when two
  author queries match; retry spaced-initials run still canonicalises; a title-matched candidate
  uses the run-level author query list for one-word replacement; backlog run writes the
  canonical author into the filename inside the existing author folder and does not replace a
  one-word metadata author from the backlog author query; existing old folders are not renamed.
- `test_config.py`: no behaviour change expected; existing path-pattern tests remain green.

## Documentation

- `README.md` notes that `%a` expands to the Canonical author name: `Surname, Given` reordered to
  `Given Surname`, tidy spacing/annotations, dotted spaced initials, ` & `-joined multiple
  creators, query-source title-casing, and the search-only one-word author query fallback; existing
  downloaded files are not renamed.

## Decisions made while writing the spec

- Canonical formatting lives in `normalize.py` and is applied in runner placement, not inside
  `resolve_destination` or `expand_output_pattern`, so direct pattern expansion keeps its existing
  contract and tests and pattern sanitisation/truncation stay the only token transforms there.
- Multiple metadata creators are canonicalised from the creators tuple before joining; a single
  fallback string is split with the same co-author heuristic, so `"Walliams, David"` and
  `"Francesca Simon, Tony Ross"` are distinguished without re-parsing `" & "` output.
- A suffix is recognised from the suffix set (`Jr`, `Sr`, `II`, `III`, `IV`) and removed before
  initials normalisation, so `II`/`III`/`IV` are not rendered as initials; the suffix keeps its
  written period and is appended without a comma.
- Reordering applies only to a clean `Surname, Given` pair after suffix and co-author checks;
  other multi-comma names remain in tidied source order rather than guessing a split.
- Initials normalisation produces uppercase dotted tokens with single spaces (`J. K.`), applied
  per individual name before joining.
- Query-derived names are title-cased only on word parts that are entirely lowercase (split on
  whitespace, hyphen and apostrophe), preserving intentionally mixed-case names.
- Query matching for the one-word fallback uses `candidate_matches_query` against the run's
  original `Query("author", value)` sequence in input order; spaced-initial retry variants are
  generated internally and are not considered input author queries.
- The ordered author-query sequence is passed down from `run_search` to placement, and backlog
  uses the default empty sequence, so backlog's internal author query can never trigger the
  one-word replacement.
- `PackResult`, `PackRecord`, listings, logs and the same-run owned ledger keep raw author values;
  only the string passed to `resolve_destination` is canonicalised.
- Existing exact-destination skip, completed-record lookups and the `Unknown Author` fallback are
  untouched; an existing old-name file is neither migrated nor treated as the new canonical
  destination.
