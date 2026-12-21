# Good User Prioritisation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use sub-agents (recommended) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rank search candidates inside each title group by pack-user download reliability derived from the existing `packs` table, controlled by a new `search.prioritize_good_users` YAML toggle.

**Architecture:** `PackRepository.user_scores()` aggregates completed-minus-failed counts per `(network, casefolded bot)` from the existing `packs` table. `build_candidate_groups` stably buckets candidates within each title group as good, neutral, bad when given that mapping. `run_search` and `_process_backlog_author` load the mapping per query when the config toggle is enabled and pass it through.

**Tech Stack:** Python 3.12, `uv`, SQLAlchemy, PyYAML, click, pytest, pytest-cov, ruff, mypy.

**Spec:** `docs/agent/specs/2026-12-21-good-user-prioritisation-design.md`

## Global Constraints

- Python `>=3.12`; run all commands with `uv run ...`; no new dependencies.
- Do not add a database table, migration, schema column, CLI option, or `ConfigOverrides` field.
- Config key is `search.prioritize_good_users`, boolean, default `true`, generated under `search` after `output_dir`.
- Reliability score = `count(status='completed') - count(status='failed')` per `(network, stored bot)`; `pending`/`downloading` count 0; current pack-row status only; no expiry.
- Ranking is within each title group only; class order good (`score > 0`) -> neutral (`score == 0` or unknown) -> bad (`score < 0`); arrival order preserved inside each class; title-group order unchanged; known bad users remain fallback candidates.
- Ranking applies to both search mode and backlog mode; `false` restores pure arrival order.
- Use glossary terms `Pack user`, `Reliability score`, `Known good user`, `Known bad user`.
- Preserve existing patterns: frozen dataclasses in `config.py`, `ConfigError` for config errors, type hints, docstrings on public functions/classes, ASCII comments, 120-column limit, pytest `unit` marker, 95% coverage gate.
- No commit steps; the chain commits in `finalising`.

## Review Focus

- Candidate bot nick casing differs from stored pack rows (`Good` vs stored `good`): score lookup must use `candidate.bot.casefold()` so the user is still ranked.
- Same bot nick on two networks: a good score on `undernet` must not rank that nick on `irchighway`.
- Packs left `pending` or `downloading` and users with no history: score 0 / neutral, arrival order preserved.
- A pack row that failed, was reopened, and completed later counts +1 only.
- Non-boolean YAML for `search.prioritize_good_users` (string, int, null): must raise `ConfigError` naming the key; an absent key must use `true`.

---

### Task 1: Configuration toggle `search.prioritize_good_users`

**Files:**

- Modify: `src/bookarr/config.py` (`_DEFAULTS`, `SearchConfig`, `_parse_search`)
- Test: `tests/unit/test_config.py`

**Interfaces:**

- Produces: `SearchConfig.prioritize_good_users: bool = True`; YAML key `search.prioritize_good_users` parsed with `_as_bool`; default `True` in `_DEFAULTS["search"]`.

- [ ] **Step 1: Write failing config tests** in `tests/unit/test_config.py`

```python
def test_search_prioritize_good_users_defaults_true(tmp_path):
    cfg = load_config(None, project_root=tmp_path)
    assert cfg.search.prioritize_good_users is True


def test_search_prioritize_good_users_can_be_disabled(tmp_path):
    (tmp_path / "bookarr.yaml").write_text("search:\n  prioritize_good_users: false\n", encoding="utf-8")
    cfg = load_config(tmp_path / "bookarr.yaml", project_root=tmp_path)
    assert cfg.search.prioritize_good_users is False


@pytest.mark.parametrize("bad", ['"yes"', "1", "null"])
def test_search_prioritize_good_users_rejects_non_boolean(tmp_path, bad):
    path = tmp_path / "bad.yaml"
    path.write_text(f"search:\n  prioritize_good_users: {bad}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="search.prioritize_good_users must be a boolean"):
        load_config(path, project_root=tmp_path)
```

Update the existing generated-config assertion in `test_ensure_default_config_writes_full_plain_defaults`:

```python
assert raw["search"] == {"output_dir": "downloads", "prioritize_good_users": True}
```

- [ ] **Step 2: Run the tests to verify failure**

Run: `uv run pytest tests/unit/test_config.py -k prioritize_good_users -v`
Expected: FAIL (unexpected keyword / unknown key / missing attribute).

- [ ] **Step 3: Implement in `src/bookarr/config.py`**

Add `prioritize_good_users: bool = True` to `SearchConfig` after `output_dir: Path`. Change `_DEFAULTS["search"]` to `{"output_dir": "downloads", "prioritize_good_users": True}` (keep this key order). In `_parse_search`:

```python
_check_keys(section, {"output_dir", "prioritize_good_users"}, "search")
output_dir = _resolve_path(section.get("output_dir"), "search.output_dir", project_root)
prioritize = _as_bool(section.get("prioritize_good_users", True), "search.prioritize_good_users")
return SearchConfig(output_dir=output_dir, prioritize_good_users=prioritize)
```

- [ ] **Step 4: Run config tests**

Run: `uv run pytest tests/unit/test_config.py -v`
Expected: PASS (all tests, including the updated generated-config assertion).

---

### Task 2: `PackRepository.user_scores()`

**Files:**

- Modify: `src/bookarr/db.py` (imports `case`, `func`; new method on `PackRepository`)
- Test: `tests/unit/test_db.py`

**Interfaces:**

- Produces: `PackRepository.user_scores(self) -> dict[tuple[str, str], int]`, keys `(network, bot)` with bot exactly as stored (casefolded), values completed-count minus failed-count.

- [ ] **Step 1: Write failing DB tests** in `tests/unit/test_db.py`

Use the existing module helper `spec(pack=..., bot=...)` and extend it with optional network/channel parameters only if needed for the cross-network case. Tests:

```python
def test_user_scores_aggregates_completed_minus_failed(tmp_path):
    repo = PackRepository(tmp_path / "db.sqlite")
    repo.initialize()
    done = repo.get_or_create(spec(pack=1, bot="GoodBot"))
    repo.mark_completed(done.id, tmp_path / "a.epub")
    done2 = repo.get_or_create(spec(pack=2, bot="GoodBot"))
    repo.mark_completed(done2.id, tmp_path / "b.epub")
    failed = repo.get_or_create(spec(pack=3, bot="GoodBot"))
    repo.mark_failed(failed.id, "boom")
    other_channel = repo.get_or_create(PackSpec("undernet", "#Other", "GoodBot", 4, "A - T.epub", "A", "T"))
    repo.mark_completed(other_channel.id, tmp_path / "c.epub")
    bad = repo.get_or_create(spec(pack=5, bot="BadBot"))
    repo.mark_failed(bad.id, "no offer")
    pending = repo.get_or_create(spec(pack=6, bot="PendingBot"))
    repo.mark_downloading(pending.id)
    assert repo.user_scores() == {("undernet", "goodbot"): 2, ("undernet", "badbot"): -1}
    repo.close()


def test_user_scores_keeps_networks_separate(tmp_path):
    repo = PackRepository(tmp_path / "db.sqlite")
    repo.initialize()
    a = repo.get_or_create(spec(pack=1, bot="BotX"))
    repo.mark_completed(a.id, tmp_path / "a.epub")
    b = repo.get_or_create(PackSpec("irchighway", "#ebooks", "BotX", 1, "A - T.epub", "A", "T"))
    repo.mark_failed(b.id, "boom")
    assert repo.user_scores() == {("undernet", "botx"): 1, ("irchighway", "botx"): -1}
    repo.close()


def test_user_scores_counts_reopened_completed_pack_only_as_success(tmp_path):
    repo = PackRepository(tmp_path / "db.sqlite")
    repo.initialize()
    rec = repo.get_or_create(spec(pack=1, bot="BotY"))
    repo.mark_failed(rec.id, "timeout")
    reopened = repo.get_or_create(spec(pack=1, bot="BotY"))
    repo.mark_completed(reopened.id, tmp_path / "a.epub")
    assert repo.user_scores() == {("undernet", "boty"): 1}
    repo.close()
```

- [ ] **Step 2: Run the tests to verify failure**

Run: `uv run pytest tests/unit/test_db.py -k user_scores -v`
Expected: FAIL with `AttributeError: 'PackRepository' object has no attribute 'user_scores'`.

- [ ] **Step 3: Implement `user_scores` in `src/bookarr/db.py`**

Import `case` and `func` from `sqlalchemy`. Add:

```python
def user_scores(self) -> dict[tuple[str, str], int]:
    """Return completed-minus-failed pack counts keyed by (network, stored bot)."""
    completed = func.sum(case((PackRecord.status == "completed", 1), else_=0))
    failed = func.sum(case((PackRecord.status == "failed", 1), else_=0))
    statement = (
        select(PackRecord.network, PackRecord.bot, (completed - failed).label("score"))
        .where(PackRecord.status.in_(("completed", "failed")))
        .group_by(PackRecord.network, PackRecord.bot)
    )
    with self._session_factory() as session:
        rows = session.execute(statement)
        return {(network, bot): int(score) for network, bot, score in rows}
```

- [ ] **Step 4: Run DB tests**

Run: `uv run pytest tests/unit/test_db.py -v`
Expected: PASS.

---

### Task 3: Candidate ranking in `build_candidate_groups`

**Files:**

- Modify: `src/bookarr/search.py` (`build_candidate_groups`; import `Mapping` under `TYPE_CHECKING`)
- Test: `tests/unit/test_search.py`

**Interfaces:**

- Produces: `build_candidate_groups(query: Query, candidates: Sequence[Candidate], owned_books: Sequence[OwnedBook], *, user_scores: Mapping[tuple[str, str], int] | None = None) -> list[CandidateGroup]`. With `user_scores` not `None`, each group's candidates are stably sorted by class key (`score > 0` = 0, `score == 0` or unknown = 1, `score < 0` = 2) using `(candidate.network, candidate.bot.casefold())`.

- [ ] **Step 1: Write failing grouping tests** in `tests/unit/test_search.py`

```python
def test_build_candidate_groups_orders_good_neutral_bad_stably():
    neutral = Candidate("undernet", "#Bookz", "Neutral", 1, "A - Title.epub", "Title", "A")
    bad = Candidate("undernet", "#Bookz", "Bad", 2, "A - Title.epub", "Title", "A")
    good_first = Candidate("undernet", "#Bookz", "GoodOne", 3, "A - Title.epub", "Title", "A")
    good_second = Candidate("undernet", "#Bookz", "GoodTwo", 4, "A - Title.epub", "Title", "A")
    scores = {
        ("undernet", "goodone"): 1,
        ("undernet", "goodtwo"): 5,
        ("undernet", "bad"): -2,
    }
    groups = build_candidate_groups(
        Query("title", "Title"), [neutral, bad, good_first, good_second], [], user_scores=scores
    )
    assert [c.bot for c in groups[0].candidates] == ["GoodOne", "GoodTwo", "Neutral", "Bad"]


def test_build_candidate_groups_matches_casefolded_bot_and_keeps_network_scope():
    good = Candidate("undernet", "#Bookz", "GoodBot", 1, "A - Title.epub", "Title", "A")
    other_network = Candidate("irchighway", "#ebooks", "GoodBot", 2, "A - Title.epub", "Title", "A")
    neutral = Candidate("undernet", "#Bookz", "Neutral", 3, "A - Title.epub", "Title", "A")
    scores = {("undernet", "goodbot"): 1}
    groups = build_candidate_groups(Query("title", "Title"), [neutral, other_network, good], [], user_scores=scores)
    assert [c.network for c in groups[0].candidates] == ["undernet", "undernet", "irchighway"]
    assert [c.bot for c in groups[0].candidates] == ["GoodBot", "Neutral", "GoodBot"]


def test_build_candidate_groups_keeps_title_group_order_when_ranking():
    first = Candidate("undernet", "#Bookz", "Bad", 1, "A - First.epub", "First", "A")
    second = Candidate("undernet", "#Bookz", "Good", 2, "A - Second.epub", "Second", "A")
    groups = build_candidate_groups(
        Query("author", "A"),
        [first, second],
        [],
        user_scores={("undernet", "good"): 1, ("undernet", "bad"): -1},
    )
    assert [g.title_key for g in groups] == ["first", "second"]
    assert [c.bot for c in groups[0].candidates] == ["Bad"]


def test_build_candidate_groups_without_user_scores_keeps_arrival_order():
    first = Candidate("undernet", "#Bookz", "Bad", 1, "A - Title.epub", "Title", "A")
    second = Candidate("undernet", "#Bookz", "Good", 2, "A - Title.epub", "Title", "A")
    groups = build_candidate_groups(Query("title", "Title"), [first, second], [])
    assert [c.bot for c in groups[0].candidates] == ["Bad", "Good"]
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_search.py -k "orders_good or casefolded_bot or keeps_title_group_order or without_user_scores" -v`
Expected: FAIL (`unexpected keyword argument 'user_scores'`).

- [ ] **Step 3: Implement in `src/bookarr/search.py`**

Add `Mapping` to the `TYPE_CHECKING` `collections.abc` import. Change `build_candidate_groups` to accept `*, user_scores: Mapping[tuple[str, str], int] | None = None` and, after building `grouped` and before constructing `CandidateGroup`:

```python
def class_key(candidate: Candidate) -> int:
    if user_scores is None:
        return 0
    score = user_scores.get((candidate.network, candidate.bot.casefold()), 0)
    return 0 if score > 0 else 2 if score < 0 else 1


return [CandidateGroup(title_key, tuple(sorted(items, key=class_key))) for title_key, items in grouped.items()]
```

`list.sort`/`sorted` is stable, so arrival order inside each class is preserved. Title-group iteration order stays `grouped` insertion order.

- [ ] **Step 4: Run search tests**

Run: `uv run pytest tests/unit/test_search.py -v`
Expected: PASS.

---

### Task 4: Runner wiring (search + backlog) and README docs

**Files:**

- Modify: `src/bookarr/runner.py` (`run_search`, `_process_backlog_author`)
- Modify: `README.md` (config example and ranking behaviour note)
- Test: `tests/unit/test_runner_runs.py`

**Interfaces:**

- Consumes: `SearchConfig.prioritize_good_users` (Task 1), `PackRepository.user_scores()` (Task 2), `build_candidate_groups(..., user_scores=...)` (Task 3).
- Produces: per-query `scores = repository.user_scores() if config.search.prioritize_good_users else None` passed as `user_scores=scores` in both `run_search` and `_process_backlog_author`.

- [ ] **Step 1: Write failing runner tests** in `tests/unit/test_runner_runs.py`

Seed helper inside tests:

```python
def seed_score(repo, *, bot: str, pack_number: int, completed: bool, tmp_path):
    rec = repo.get_or_create(PackSpec("undernet", "#Bookz", bot, pack_number, "Seed - Seed.epub", "Seed", "Seed"))
    if completed:
        repo.mark_completed(rec.id, tmp_path / f"seed-{pack_number}.epub")
    else:
        repo.mark_failed(rec.id, "seed failure")
```

Tests:

```python
def test_run_search_tries_known_good_user_before_earlier_neutral(tmp_path):
    cfg = make_config(tmp_path)
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Good", pack_number=901, completed=True, tmp_path=tmp_path)
    seed_score(repo, bot="Bad", pack_number=902, completed=False, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #102 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #103 Author - Title.epub"))
        elif text == "xdcc send #103":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    requested = [t for _, _, t in irc.sent if t.startswith("xdcc send")]
    assert requested == ["xdcc send #103"]
    assert summary.downloaded == 1


def test_run_search_respects_prioritize_good_users_false(tmp_path):
    cfg = make_config(tmp_path, "search:\n  prioritize_good_users: false\n")
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Good", pack_number=901, completed=True, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "Neutral", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #101"]
    assert summary.downloaded == 1


def test_run_search_falls_back_to_known_bad_user_after_neutral_fails(tmp_path):
    cfg = make_config(tmp_path)
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Bad", pack_number=901, completed=False, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Title":
            irc.events.append(IrcMessage(network, "Bad", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Neutral", target, "no dcc here"))
        elif text == "xdcc send #101":
            irc.events.append(IrcMessage(network, "Bad", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    summary = run_search(
        cfg,
        [Query("title", "Title")],
        irc=irc,
        repository=repo,
        downloader=fake_download,
        metadata_reader=lambda p: ("Author", "Title"),
        clock=ft.clock,
        sleeper=ft.sleeper,
    )
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #102", "xdcc send #101"]
    assert summary.downloaded == 1 and summary.failed_packs == 1


def test_run_backlog_tries_known_good_user_before_earlier_neutral(tmp_path):
    cfg = make_config(tmp_path)
    library = tmp_path / "lib"
    (library / "Author").mkdir(parents=True)
    (library / "Author" / "Owned.epub").write_bytes(b"corrupt")
    repo = PackRepository(cfg.database.path)
    repo.initialize()
    seed_score(repo, bot="Good", pack_number=901, completed=True, tmp_path=tmp_path)
    irc = FakeIrcGateway([("undernet", "#Bookz")])

    def on_send(network, target, text):
        if text == "@search Author":
            irc.events.append(IrcMessage(network, "Neutral", target, "xdcc #101 Author - Title.epub"))
            irc.events.append(IrcMessage(network, "Good", target, "xdcc #102 Author - Title.epub"))
        elif text == "xdcc send #102":
            irc.events.append(IrcMessage(network, "Good", target, "DCC SEND raw.epub 127.0.0.1 5000 4"))

    irc.script = on_send
    ft = FakeTime()

    def fake_download(offer, dest, idle):
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / ".part.tmp"
        p.write_bytes(b"data")
        return p

    def read_meta(path):
        return ("Author", "Owned") if path.name == "Owned.epub" else ("Meta Author", "Meta Title")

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
    assert [t for _, _, t in irc.sent if t.startswith("xdcc send")] == ["xdcc send #102"]
    assert summary.downloaded == 1
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/unit/test_runner_runs.py -k "good_user or prioritize_good_users or known_bad" -v`
Expected: FAIL (neutral/bad requested first, or `xdcc send #103` absent).

- [ ] **Step 3: Wire ranking into `src/bookarr/runner.py`**

In `run_search`, replace the grouping line inside the query loop:

```python
scores = repository.user_scores() if config.search.prioritize_good_users else None
groups = build_candidate_groups(query, candidates, owned_books, user_scores=scores)
```

In `_process_backlog_author`, replace its `groups = build_candidate_groups(query, candidates, owned_books)` line with the same two lines (it already has `repository` and `config` parameters).

- [ ] **Step 4: Update README**

In the config example's `search:` block add, after `output_dir: downloads`:

```yaml
  prioritize_good_users: true  # try known good pack users first, known bad last within a title
```

After the per-channel parsing paragraph, add one sentence: candidate ordering within a title group
tries known good pack users (completed packs minus failed packs > 0 for that network and bot) first
and known bad users (score < 0) last, keeping title-group order and arrival order inside each class;
set `search.prioritize_good_users: false` to restore pure arrival order.

- [ ] **Step 5: Run task tests and full suite**

Run: `uv run pytest tests/unit/test_runner_runs.py tests/integration/test_backlog_flow.py tests/integration/test_search_flow.py -v`
Expected: PASS.

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy . && uv run pytest --cov=bookarr --cov-fail-under=95 -v`
Expected: exit 0, coverage >= 95%.
