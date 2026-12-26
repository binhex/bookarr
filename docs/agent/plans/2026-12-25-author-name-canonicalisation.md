# Author Name Canonicalisation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use sub-agents (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the `%a` token in download destinations a Canonical author name (`<firstname> <surname>`) while keeping stored records, listings, matching, library folders and existing downloads raw.

**Architecture:** `normalize.py` gains a pure `canonical_author_name(value, *, title_case=False)` helper covering reordering, tidying, initials, suffixes and co-author joining. `runner.py` computes the destination author in a small placement helper from the raw metadata creators tuple (or candidate fallback) and threads the run's ordered author queries from `run_search` through `_execute_groups` -> `download_candidate` -> `_attempt_pack` -> `_place_download`; backlog passes no author queries. `resolve_destination` and `expand_output_pattern` stay unchanged and receive the already canonical string.

**Tech Stack:** Python 3.12, `uv`, pytest, existing `normalize.py` helpers (`_AUTHOR_SUFFIXES`, `_segment_ends_with_initial`, `strip_trailing_annotations`), `bookarr.search.Candidate`/`Query`/`candidate_matches_query`, stdlib `re`.

**Spec:** `docs/agent/specs/2026-12-25-author-name-canonicalisation-design.md`

## Global Constraints

- Python `>=3.12`; run all commands with `uv run ...`; no new dependencies.
- Canonical format for `%a`: `Surname, Given` reordered to `Given Surname`; whitespace collapsed; trailing
  format annotations stripped; initials rendered dotted and spaced (`J. K.`); suffix
  `Jr`/`Sr`/`II`/`III`/`IV` appended as a trailing word with no comma (`Martin Luther King Jr.`);
  multiple names joined with ` & `.
- Co-author split uses the existing `_author_names` (`&`, `;`, `and`) and
  `_comma_coauthor_names` (every comma segment >=2 words and not ending in a single-letter initial)
  rules, preserving original text and case.
- Casing: metadata author casing preserved; only query-sourced names are title-cased (capitalise a
  word part split on whitespace/hyphen/apostrophe when it is entirely lowercase).
- One-word author (`canonicalised` value has no whitespace): in search mode only, use the
  title-cased spelling of the first author query in input order for which
  `candidate_matches_query(candidate, Query("author", value))` is true; backlog passes no author
  queries; missing/blank authors keep the existing `Unknown Author` fallback; no query replacement
  for `None`/missing authors.
- Source priority unchanged: embedded metadata creators first (`metadata_authors`), candidate
  `candidate.author` fallback.
- Scope: only the `%a` string passed to `resolve_destination` changes. Do not change
  `Candidate.author`, `PackRecord` fields, parsed search-results listings, logs,
  `PackResult.author`/`authors`, same-run owned ledger, `author_matches`/`author_matches_full`/
  `is_owned`, library scanning, backlog author discovery/queries, `author_dir`, or
  `expand_output_pattern`/pattern grammar/sanitisation/truncation (`%t`, `%e`).
- No migration, rename or scan of existing downloads or old author folders; existing
  exact-destination skip, completed-record lookup and `_path_within_target` remain unchanged.
- No new CLI options or config keys; `resolve_destination` keeps its current signature and
  direct-call contract.
- Follow existing project patterns: type hints on all functions, docstrings on public
  functions/classes, ASCII comments, 120-column prose, pytest `unit` marker, 95% coverage gate.
- No commit steps; the chain commits in `finalising`.

## Review Focus

- Combined input such as `King, Martin Luther, Jr. (epub)` must strip the annotation, extract the
  suffix and reorder to `Martin Luther King Jr.` without treating `Jr.`/`II` as initials.
- Non-initials dotted or short names such as `St. John`, `Li Wei` and `John Smith Jr.` must not gain
  dotted initials (`St.` stays `St.`, `Li` stays `Li`, `Jr.` stays `Jr.`).
- Mixed separators and suffixes in one value such as `Francesca Simon, Tony Ross; Someone Else and
  Fourth Writer` must split into all individual names and join with ` & `, while non-co-author
  multi-comma forms (`Walliams, David, Tony Ross`) stay in tidied source order.
- One-word metadata authors when `candidate.author` is `None`, when no query accepts the candidate,
  or in backlog mode must stay unchanged and never crash or borrow a query spelling.
- Old non-canonical files beside a new canonical destination must be preserved (never overwritten
  or removed), and an existing canonical destination must still be kept/skipped by the exact-path
  check.

---

### Task 1: `canonical_author_name` helper in `normalize.py`

**Files:**

- Modify: `src/bookarr/normalize.py:179-190` (add public function after `strip_trailing_annotations`)
- Test: `tests/unit/test_normalize.py`

**Interfaces:**

- Consumes: existing `strip_trailing_annotations`, `_AUTHOR_SUFFIXES`,
  `_segment_ends_with_initial`, `_comma_coauthor_names`.
- Produces: `canonical_author_name(value: str, *, title_case: bool = False) -> str`

- [ ] **Step 1: Write failing tests for `canonical_author_name`**

Add `canonical_author_name` to the existing `from bookarr.normalize import (...)` import block in
`tests/unit/test_normalize.py` and add these tests:

```python
def test_canonical_author_name_reorders_and_tidies():
    assert canonical_author_name("Walliams, David") == "David Walliams"
    assert canonical_author_name("David Walliams") == "David Walliams"
    assert canonical_author_name("  David   Walliams  ") == "David Walliams"
    assert canonical_author_name("Walliams, David (epub)") == "David Walliams"
    assert canonical_author_name("Walliams, David [retail]") == "David Walliams"


def test_canonical_author_name_normalises_initials_and_handles_non_initials():
    for value in ("J.K. Rowling", "J. K. Rowling", "JK Rowling", "J K Rowling"):
        assert canonical_author_name(value) == "J. K. Rowling"
    assert canonical_author_name("TL Swan") == "T. L. Swan"
    assert canonical_author_name("St. John") == "St. John"
    assert canonical_author_name("Li Wei") == "Li Wei"
    assert canonical_author_name("John Smith Jr.") == "John Smith Jr."


def test_canonical_author_name_reorders_suffix_without_comma():
    assert canonical_author_name("King, Martin Luther, Jr.") == "Martin Luther King Jr."
    assert canonical_author_name("King, Martin Luther, Jr. (epub)") == "Martin Luther King Jr."
    assert canonical_author_name("Smith, John, III") == "John Smith III"


def test_canonical_author_name_splits_and_joins_coauthors():
    assert canonical_author_name("Francesca Simon, Tony Ross") == "Francesca Simon & Tony Ross"
    assert canonical_author_name("Francesca Simon & Tony Ross") == "Francesca Simon & Tony Ross"
    assert canonical_author_name("Francesca Simon; Tony Ross") == "Francesca Simon & Tony Ross"
    assert canonical_author_name("Francesca Simon and Tony Ross") == "Francesca Simon & Tony Ross"
    assert (
        canonical_author_name("Francesca Simon, Tony Ross; Someone Else and Fourth Writer")
        == "Francesca Simon & Tony Ross & Someone Else & Fourth Writer"
    )
    assert canonical_author_name("Walliams, David, Tony Ross") == "Walliams, David, Tony Ross"


def test_canonical_author_name_title_case_applies_only_when_requested():
    assert canonical_author_name("david walliams", title_case=True) == "David Walliams"
    assert canonical_author_name("de la Cruz, juan", title_case=True) == "Juan De La Cruz"
    assert canonical_author_name("McDonald, ronald", title_case=True) == "Ronald McDonald"
    assert canonical_author_name("david walliams") == "david walliams"


def test_canonical_author_name_is_idempotent():
    values = (
        "Walliams, David",
        "J K Rowling",
        "King, Martin Luther, Jr.",
        "Francesca Simon, Tony Ross",
        "david walliams",
    )
    for value in values:
        once = canonical_author_name(value, title_case=True)
        assert canonical_author_name(once, title_case=True) == once
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `uv run pytest tests/unit/test_normalize.py -q --no-cov -k canonical_author_name`
Expected: collection fails with `ImportError: cannot import name 'canonical_author_name'`.

- [ ] **Step 3: Implement `canonical_author_name` and private helpers in `src/bookarr/normalize.py`**

Add module constants beside the existing author regexes:

```python
_AUTHOR_SEPARATOR = re.compile(r"[&;]|\band\b", re.IGNORECASE)
_DOTTED_INITIALS = re.compile(r"(?:[A-Za-z]\.)+[A-Za-z]\.?")
```

Add private helpers and the public function (all with type hints; docstring on the public function):

- `_title_case_author(value: str) -> str`: apply `re.sub(r"[^\s\-']+", ...)` where a matched word is
  replaced by `word[0].upper() + word[1:]` only when `word.islower()`; mixed-case/uppercase words
  are unchanged.
- `_is_initials_token(token: str) -> bool`: same rule as `search._is_initials_like` for a token
  with `token.isascii() and token.isalpha()`, length 2-3, not `and`, and (`token.isupper()` or no
  vowel in `aeiouy`).
- `_normalise_author_token(token: str) -> str`: if `token.rstrip(".").casefold() in _AUTHOR_SUFFIXES`
  return `token`; if `len(token) == 1 and token.isascii() and token.isalpha()` return
  `f"{token.upper()}."`; if `_DOTTED_INITIALS.fullmatch(token)` return the letters
  (`token.replace(".", "")`) as `" ".join(f"{ch.upper()}." for ch in letters)`; if
  `_is_initials_token(token)` do the same expansion; otherwise return `token`.
- `_normalise_author_initials(value: str) -> str`:
  `" ".join(_normalise_author_token(token) for token in value.split())`.
- `_canonical_single_name(name: str, *, title_case: bool) -> str`: collapse whitespace, call
  `strip_trailing_annotations` and strip; split on `,` keeping segments stripped; if there are >=2
  segments and the last segment stripped of trailing `.` casefolds to a member of
  `_AUTHOR_SUFFIXES`, pop it as `suffix` (keep its written text including `.`); set
  `core` to `f"{segments[1]} {segments[0]}"` when exactly two non-empty segments remain, to
  `segments[0]` for one remaining segment, or to `", ".join(segments)` for any other count; collapse
  whitespace; apply `_title_case_author(core)` when `title_case`; collapse whitespace; apply
  `_normalise_author_initials(core)`; append `f" {suffix}"` when a suffix was extracted.
- `_split_author_names(value: str) -> list[str]`: split on `_AUTHOR_SEPARATOR`; for each part strip
  and collapse whitespace, `strip_trailing_annotations(part).strip()`, skip empties; split the part
  on `,` into stripped non-empty segments and treat them as separate co-authors only when there are
  >=2 segments and every segment has >=2 whitespace-separated words and none satisfies
  `_segment_ends_with_initial`; otherwise keep the part as one name. Return the raw individual
  names in order.
- `canonical_author_name(value: str, *, title_case: bool = False) -> str`:
  return `" & ".join(_canonical_single_name(name, title_case=title_case) for name in _split_author_names(value))`.

- [ ] **Step 4: Run the new tests to verify they pass**

Run: `uv run pytest tests/unit/test_normalize.py -q --no-cov -k canonical_author_name`
Expected: PASS.

---

### Task 2: Destination author resolution and `author_queries` threading in `runner.py`

**Files:**

- Modify: `src/bookarr/runner.py` (imports ~line 27; add `_destination_author` after
  `_placement_metadata` ~line 227; `_place_download` 270-300; `_attempt_pack` 385-448;
  `download_candidate` 466-548; `_execute_groups` 1200-1271; `run_search` 1281-1332)
- Test: `tests/unit/test_runner_download.py`

**Interfaces:**

- Consumes: `canonical_author_name(value: str, *, title_case: bool = False) -> str` from Task 1;
  existing `candidate_matches_query(candidate: Candidate, query: Query) -> bool`, `Query`, and
  `_placement_metadata(metadata_reader, temp) -> tuple[tuple[str, ...], str | None, str | None]`.
- Produces:
  - `_destination_author(metadata_authors: tuple[str, ...], candidate: Candidate,
    author_queries: Sequence[str]) -> str | None`
  - `download_candidate(..., author_queries: Sequence[str] = ())`
  - `_execute_groups(..., author_queries: Sequence[str] = ())`
  - `_attempt_pack(..., author_queries: Sequence[str] = ())`
  - `_place_download(..., output_pattern: str, author_queries: Sequence[str] = ())`

- [ ] **Step 1: Write failing tests for canonical destination placement**

Add these tests to `tests/unit/test_runner_download.py` (uses existing `candidate`, `make_env`,
`IrcMessage`, `DccOffer`, `download_candidate` imports):

```python
def test_download_candidate_canonicalises_metadata_author_in_destination(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams, David", "Demon Dentist"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (
        tmp_path / "downloads" / "David Walliams" / "David Walliams - Demon Dentist.epub"
    )
    assert result.author == "Walliams, David"


def test_download_candidate_canonicalises_candidate_author_fallback(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(filename="CoAuthored.epub", author="Francesca Simon, Tony Ross", title="CoAuthored"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: (None, None),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (
        tmp_path / "downloads" / "Francesca Simon & Tony Ross" / "Francesca Simon & Tony Ross - CoAuthored.epub"
    )
    assert result.author == "Francesca Simon, Tony Ross"


def test_download_candidate_one_word_metadata_author_uses_matching_query(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(
            filename="David Walliams - Joe Millionnaire [FR].epub",
            author="David Walliams",
            title="Joe Millionnaire [FR]",
        ),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams", "Joe Millionnaire"),
        author_queries=("David walliams",),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (
        tmp_path / "downloads" / "David Walliams" / "David Walliams - Joe Millionnaire.epub"
    )
    assert result.author == "Walliams"


def test_download_candidate_one_word_author_stays_without_matching_query(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    cases = [
        (
            candidate(pack_number=101, filename="David Walliams - One.epub", author="David Walliams", title="One"),
            ("Walliams", "One"),
            ("Someone Else",),
            "One",
        ),
        (
            candidate(pack_number=102, filename="Walliams - Two.epub", author="Walliams", title="Two"),
            (None, None),
            ("David walliams",),
            "Two",
        ),
        (
            candidate(pack_number=103, filename="Walliams - Three.epub", author=None, title="Three"),
            ("Walliams", "Three"),
            ("David walliams",),
            "Three",
        ),
    ]
    for cand, meta, queries, title in cases:
        result = download_candidate(
            cand,
            config=cfg,
            irc=irc,
            repository=repo,
            pacer=pacer,
            destination_dir=tmp_path / "downloads",
            mode="search",
            downloader=fake_download,
            metadata_reader=lambda p, meta=meta: meta,
            author_queries=queries,
            clock=ft.clock,
            sleeper=ft.sleeper,
        )
        assert result.destination_path == (tmp_path / "downloads" / "Walliams" / f"Walliams - {title}.epub")


def test_download_candidate_missing_author_keeps_unknown_author(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    result = download_candidate(
        candidate(filename="No Author.epub", author=None, title="Title"),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=tmp_path / "downloads",
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: (None, None),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert result.destination_path == (tmp_path / "downloads" / "Unknown Author" / "Unknown Author - Title.epub")


def test_download_candidate_preserves_old_and_existing_canonical_destinations(tmp_path):
    cfg, irc, repo, pacer, ft = make_env(tmp_path)
    irc.script = lambda n, t, text: irc.events.append(
        IrcMessage("undernet", "bot1", "bookarr", "DCC SEND raw.epub 127.0.0.1 5000 4")
    )
    dest_dir = tmp_path / "downloads"
    old = dest_dir / "Walliams, David" / "Walliams, David - Demon Dentist.epub"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")
    canonical = dest_dir / "David Walliams" / "David Walliams - Demon Dentist.epub"

    def fake_download(offer: DccOffer, dest: Path, idle: float) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".tmp.part"
        p.write_bytes(b"data")
        return p

    first = download_candidate(
        candidate(pack_number=101),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=dest_dir,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams, David", "Demon Dentist"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    second = download_candidate(
        candidate(pack_number=102),
        config=cfg,
        irc=irc,
        repository=repo,
        pacer=pacer,
        destination_dir=dest_dir,
        mode="search",
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams, David", "Demon Dentist"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert first.destination_path == canonical and canonical.read_bytes() == b"data"
    assert old.read_bytes() == b"old"
    assert second.success and second.skipped and canonical.read_bytes() == b"data"
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `uv run pytest tests/unit/test_runner_download.py -q --no-cov`
Expected: FAIL with wrong comma/initials paths and `TypeError` for unexpected `author_queries`.

- [ ] **Step 3: Implement destination author resolution and query threading in `src/bookarr/runner.py`**

- Import `canonical_author_name` from `bookarr.normalize`.
- Add `_destination_author` after `_placement_metadata`:

```python
def _destination_author(
    metadata_authors: tuple[str, ...],
    candidate: Candidate,
    author_queries: Sequence[str],
) -> str | None:
    raw_authors = metadata_authors or ((candidate.author,) if candidate.author else ())
    canonical = " & ".join(part for creator in raw_authors if creator and (part := canonical_author_name(creator)))
    if not canonical:
        return None
    if " " not in canonical:
        for value in author_queries:
            if candidate_matches_query(candidate, Query("author", value)):
                return canonical_author_name(value, title_case=True) or canonical
    return canonical
```

- In `_place_download`, add `author_queries: Sequence[str] = ()` after `output_pattern`; compute
  `destination_author = _destination_author(metadata_authors, candidate, author_queries)` and pass
  `author=destination_author` to `resolve_destination`; keep `author`, `title`, `authors` raw for
  the return tuple, existing-destination handling and `_keep_existing_destination` unchanged.
- In `_attempt_pack`, add keyword `author_queries: Sequence[str] = ()`; pass
  `author_queries=author_queries` to `_place_download`.
- In `download_candidate`, add keyword `author_queries: Sequence[str] = ()`; pass it to
  `_attempt_pack`.
- In `_execute_groups`, add keyword `author_queries: Sequence[str] = ()`; pass it to
  `download_candidate`. Leave `_process_backlog_author` untouched so backlog uses the empty default.
- In `run_search`, compute `author_queries = tuple(query.value for query in queries if query.kind == "author")`
  and pass `author_queries=author_queries` to the `_execute_groups` call.
- Do not change `resolve_destination`, `expand_output_pattern`, `_placement_metadata`,
  `_keep_existing_destination`, `_completed_pack_result` or DB/listing writes.

- [ ] **Step 4: Run the runner download tests to verify they pass**

Run: `uv run pytest tests/unit/test_runner_download.py -q --no-cov`
Expected: PASS (all new and existing download placement tests).

---

### Task 3: End-to-end search/backlog tests, existing expectation updates and README

**Files:**

- Modify: `tests/unit/test_runner_runs.py` (existing path expectations + three new tests)
- Modify: `README.md:86` (download layout bullet)

**Interfaces:**

- Consumes: Task 2's `author_queries` threading and `_destination_author` behavior; existing
  `run_search`, `run_backlog`, `_epub_bytes` helper and `FakeIrcGateway` in the test module.
- Produces: no new production interfaces; end-to-end verification and documentation.

- [ ] **Step 1: Update existing `tests/unit/test_runner_runs.py` path expectations for canonical authors**

Update only the destination path assertions (queries, raw `candidate`/listing assertions and
fixture creation stay unchanged except where noted):

- `test_run_search_retries_author_query_with_spaced_initials`,
  `test_run_search_retries_when_full_author_match_has_disallowed_format`,
  `test_run_search_owned_full_match_on_first_attempt_still_retries`,
  `test_run_search_logs_disallowed_format_once_for_adopted_retry`: metadata `T L Swan` paths become
  `T. L. Swan` folder and filename.
- `test_run_search_full_author_list_matches_comma_coauthors_without_retry`: metadata `TL Swan` path
  becomes `T. L. Swan` folder and filename.
- `test_run_search_adopted_retry_candidate_grouped_with_effective_query`: metadata `J R Roberts`
  path becomes `J. R. Roberts` folder and filename.
- `test_run_backlog_retries_author_query_with_spaced_initials`: keep the existing `TL Swan` library
  folder, expected downloaded filename becomes `T. L. Swan - Stanton Adore.epub`.
- `test_run_search_reads_live_search_bot_results_archive` and
  `test_run_search_saves_raw_archive_and_parsed_listing`: metadata `J K Rowling` paths become
  `J. K. Rowling`; leave the raw parsed-listing `candidate["author"] == "J K Rowling"` assertion
  unchanged.
- `test_run_search_joins_multiple_creators_in_output_pattern`: expected path becomes
  `Author One & Author Two / Author One & Author Two - CoAuthored.epub`.

- [ ] **Step 2: Add the new end-to-end tests to `tests/unit/test_runner_runs.py`**

```python
def test_run_search_canonicalises_one_word_metadata_author_from_author_query(tmp_path):
    cfg = make_config(tmp_path)
    old_folder = cfg.search.output_dir / "Walliams, David"
    old_folder.mkdir(parents=True)
    old_file = old_folder / "Walliams, David - Demon Dentist.epub"
    old_file.write_bytes(b"old")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search David walliams":
            irc.events.append(
                IrcMessage(
                    network,
                    "searchbot",
                    target,
                    "xdcc #101 David Walliams - Joe Millionnaire [FR].epub",
                )
            )
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("author", "David walliams")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams", "Joe Millionnaire"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    destination = cfg.search.output_dir / "David Walliams" / "David Walliams - Joe Millionnaire.epub"
    assert summary.downloaded == 1
    assert destination.read_bytes() == b"data"
    assert old_file.read_bytes() == b"old"
    assert repo.is_completed(network="undernet", channel="#Bookz", bot="searchbot", pack_number=101)
    record = repo.get_or_create(
        PackSpec(
            "undernet",
            "#Bookz",
            "searchbot",
            101,
            "David Walliams - Joe Millionnaire [FR].epub",
            "David Walliams",
            "Joe Millionnaire [FR]",
        )
    )
    assert record.author == "David Walliams"
    assert record.destination_path == str(destination)


def test_run_search_uses_first_matching_author_query_in_input_order(tmp_path):
    cfg = make_config(tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search david walliams":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 Other Author - Other.epub"))
        elif text == "@search David WALLIAMS":
            irc.events.append(
                IrcMessage(network, "searchbot", target, "xdcc #102 David Walliams - Joe Millionnaire.epub")
            )
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("author", "david walliams"), Query("author", "David WALLIAMS")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Walliams", "Joe Millionnaire"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (cfg.search.output_dir / "David Walliams" / "David Walliams - Joe Millionnaire.epub").read_bytes() == b"data"
    assert not (cfg.search.output_dir / "David WALLIAMS").exists()


def test_run_backlog_keeps_one_word_metadata_author_and_canonicalises_filename(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "David Walliams").mkdir(parents=True)
    (library / "David Walliams" / "Owned.epub").write_bytes(b"corrupt")
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search David Walliams":
            irc.events.append(IrcMessage(network, "searchbot", target, "xdcc #101 David Walliams - Missing.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "searchbot", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    repo = PackRepository(cfg.database.path)
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("David Walliams", "Owned") if path.name == "Owned.epub" else ("Walliams", "Missing")

    summary = run_backlog(
        cfg,
        [library],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=read_meta,
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert summary.downloaded == 1
    assert (library / "David Walliams" / "Walliams - Missing.epub").read_bytes() == b"data"
    assert not (library / "David Walliams" / "David Walliams - Missing.epub").exists()
```

- [ ] **Step 3: Run the runner runs tests to verify updates and new tests pass**

Run: `uv run pytest tests/unit/test_runner_runs.py -q --no-cov`
Expected: PASS.

- [ ] **Step 4: Document the canonical `%a` behavior in `README.md`**

Extend the `Download path layout` bullet at `README.md:86` after the existing backlog sentence with
the following text (keep the inline backticks; keep the bullet's existing line style):

```text
The `%a` token expands to the Canonical author name: `Surname, Given` is reordered to `Given Surname`,
whitespace and trailing format annotations are tidied, initials render as `J. K.`, multiple creators
are joined with ` & `, metadata casing is kept, and in search mode a one-word metadata author takes
the title-cased spelling of the first matching author query; existing downloaded files and folders
are not renamed.
```

- [ ] **Step 5: Run the full unit suite and verification gates**

Run: `uv run pytest tests/unit -q`
Expected: PASS with coverage at or above 95%.

Run: `uv run ruff check --fix . && uv run ruff format . && uv run mypy .`
Expected: ruff/format/mypy clean.

---

## Self-Review Notes

- **Spec coverage:** Task 1 covers all canonical formatting rules (reorder, whitespace/annotations,
  initials, suffix, co-author splitting/joining, title-case, idempotence) and the edge inputs from
  Review Focus. Task 2 covers placement-only scope, metadata tuple / candidate fallback sources,
  one-word query fallback (first input-order query via `candidate_matches_query`), backlog/empty
  query behavior, missing-author `Unknown Author`, old-file preservation and exact-destination skip.
  Task 3 covers the reported search scenario, first-matching-query order, backlog filename
  canonicalisation without query replacement, raw listing/record preservation via updated existing
  tests, and README documentation.
- **Types:** `canonical_author_name(value: str, *, title_case: bool = False) -> str`;
  `_destination_author(metadata_authors: tuple[str, ...], candidate: Candidate,
  author_queries: Sequence[str]) -> str | None`;
  `download_candidate`, `_execute_groups`, `_attempt_pack`, `_place_download` each gain
  `author_queries: Sequence[str] = ()`; `run_search` builds `tuple[str, ...]` of author query values
  in input order and passes it only to `_execute_groups`.
- **No changes:** `resolve_destination`, `expand_output_pattern`, `config.py`, `cli.py`, `search.py`,
  `library.py`, database schema/storage, parsed listings and log formats unchanged.
- **Proportion:** implementation detail is limited to the pure normalization helper and placement
  wiring; tests pin every spec behavior rather than transcribing the whole design.
