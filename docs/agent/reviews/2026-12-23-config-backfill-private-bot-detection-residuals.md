# Config Back-Fill and Private-Bot Auto-Detection Residuals

- Branch: main
- BASE_REF: HEAD (`90a389d2f498e64177c205c3334e28dc80c26d3d`)
- Round reached: 6 (user-consented plateau stop; fix-induced counts 2 then 2)
- Round cap: 10 (`CIRCUIT_BREAKER_ROUNDS`)
- Reviewer models: Reviewer A `opencode-go/deepseek-v4.1-flash:max`; Reviewer B `opencode-go/muse-ember-1.1:max`

## Findings From the Final (Round 6) Review

The plateau-stop fixes were applied after the last reviewer pass and have test-suite evidence only; none was independently re-reviewed because the user chose to stop at the plateau. The accepted custom-channel spoofing risk was explicitly accepted by the user in round 2 and is recorded rather than fixed.

| Severity | File:line | Description | Status |
| --- | --- | --- | --- |
| HIGH (accepted risk) | `src/bookarr/search.py:531-548`, `src/bookarr/runner.py:607,878` | Unpinned custom-channel first-valid-notice auto-detection trusts any sender who sees the query; user accepted documented risk in round 2. | not fixed — accepted risk per user decision |
| MEDIUM | `src/bookarr/runner.py:596-1040`, `src/bookarr/search.py:494-520` | Delayed private replies on multi-channel networks could be attributed to the next channel, sending the `!Bot` trigger to the wrong channel; fixed by routing private events to the channel whose pinned or observed bot matches, resetting states per query, and documenting the remaining unpinned custom-reply limitation. | applied, not independently re-reviewed |
| MEDIUM | `src/bookarr/config.py:287`, `tests/unit/test_config.py` | `_copy_owner` called `os.chown` unconditionally, crashing on platforms without it (Windows); guarded with `getattr` and suppressed `OSError`/`NotImplementedError`. | applied, not independently re-reviewed |
| MEDIUM | `src/bookarr/config.py:339-405`, `tests/unit/test_config.py` | A torn backup copy could become the permanent `.bak`; staging is now verified against the pre-backfill signature before link/exclusive-create, and a newly created backup is removed if the post-backup check aborts. | applied, not independently re-reviewed |
| MEDIUM | `tests/unit/test_config.py` | File-mode preservation on back-fill was claimed but untested; added `0o640` mode assertions for target and `.bak`. | applied, not independently re-reviewed |
| MEDIUM | `tests/unit/test_config.py:524` | Staging-cleanup assertion globbed `.rewrite.yaml.*.tmp`, which never matched `.bookarr-*.tmp`; changed to `.bookarr-*.tmp`. | applied, not independently re-reviewed |
| LOW | `tests/unit/test_config.py` | `FileExistsError` branch of exclusive backup creation lacked a concurrent-backup test; added test preserving an existing backup while hard links fail. | applied, not independently re-reviewed |
| LOW | `tests/unit/test_cli.py:423` | Test compared log output with unresolved `str(target)` rather than resolved path; changed to `str(target.resolve())`. | applied, not independently re-reviewed |

## Provenance

Per-round de-duplicated findings, new vs fix-induced tags, and fixes applied:

Round 1: H 0, M 8, L 3 — 11 new, 0 fix-induced
  new: src/bookarr/config.py:243-253 — MEDIUM recursive fill skipped list entries (partial irc.channels never back-filled); added identity-matched list recursion; evidence: RED test_ensure_default_config_backfill_fills_partial_channel_entry failed KeyError search_command, then passed.
  new: src/bookarr/config.py:281-282 — MEDIUM existing .bak overwritten / non-atomic copy could corrupt backup; preserve existing backup, atomic staging copy+replace, cleanup; evidence: RED tests preserves_existing_backup + partial_backup_copy_failure failed, then passed.
  new: src/bookarr/config.py:269 — MEDIUM symlinked config path replaced by regular file; resolve target before back-fill; evidence: RED symlink test failed is_symlink false, then passed.
  new: docs/agent/specs/2026-12-19-bookarr-config-nickname-design.md:103-104,244,257,298 — MEDIUM contradictory no-overwrite/no-update clauses; updated to back-fill/.bak/symlink/change-detection behavior; evidence: stale grep matches removed.
  new: src/bookarr/search.py:520-542 — MEDIUM custom channel trusted every valid notice sender instead of first; restrict unpinned channel to first recorded sender; evidence: RED test_private_sender_observation_only_trusts_first_custom_sender failed Attacker trusted, then passed.
  new: README.md:143 + docs/agent/specs/2026-12-19-bookarr-design.md:311-314 — MEDIUM docs said strict <<SearchBot>> only while code also accepts >> ... Searching for ...; docs updated to both accepted forms; evidence: strict grep none.
  new: src/bookarr/config.py:276-283 — MEDIUM no change detection between read and replace (concurrent edits clobbered); stat signature before/after backup and abort warning; evidence: RED race test failed ensure returned True, then passed False with raced content preserved.
  new: tests/unit/test_cli.py — MEDIUM missing test that back-fill does not persist CLI overrides; added --nick/--format/--output-pattern existing-config test; evidence: passes (captured overrides applied, YAML preserves file/defaults).
  new: src/bookarr/config.py:283 — LOW yaml.YAMLError escaped warn-and-continue; catch yaml.YAMLError and serialize before backup; evidence: RED dump-error test raised YAMLError, then returned False warning with target/backup unchanged.
  new: tests/unit/test_runner_runs.py:2822,2864 — LOW stale vacuous no-multiple-channels assertion; renamed test and assert untrusted-sender warning; evidence: full suite passes.
  new: docs/agent/decisions/0009-config-backfill-missing-defaults.md — LOW untracked ADR linked by docs; ADR updated for preserved backup/list fill/symlink/change detection and staged for commit; evidence: git status shows A.
  fixes: static gates ruff/format/mypy clean; full suite 580 passed, coverage 97.34%.
Round 2: H 0, M 4, L 4 — 4 new, 4 fix-induced
  fix-induced: src/bookarr/config.py:251-276 + tests/unit/test_config.py — MEDIUM missing tests that list-valued settings (download.formats [mobi], custom-only channels) are preserved and default channels/epub not appended; added tests; evidence: tests pass.
  fix-induced: src/bookarr/config.py:308-311 — LOW `.bak` directory silently skipped backup and rewrote; backup path must be regular file or warn/abort; evidence: RED test_ensure_default_config_backfill_rejects_non_file_backup_path failed True, then passed False.
  fix-induced: src/bookarr/config.py:296,343 — MEDIUM race window during rewrite staging→os.replace; pass expected signature into _rewrite_config_file and re-stat before replace; evidence: RED test_ensure_default_config_backfill_aborts_when_file_changes_during_rewrite failed True, then passed False with raced content preserved.
  fix-induced: tests/unit/test_config.py — LOW case-insensitive channel identity untested; added #bookz/UNDERNET partial-channel back-fill test; evidence: test passes.
  new: docs/agent/specs/2026-12-19-bookarr-config-nickname-design.md:116-118,200,228-229,285-286,300-302 — MEDIUM stale error/never-overwrite clauses; scoped missing-target failures to exit 1 and documented back-fill warn-and-continue/rewrite; evidence: stale grep none.
  new: docs/agent/glossary.md:55-57 + docs/agent/specs/2026-12-19-bookarr-design.md:141-144 — LOW back-fill omitted; updated Generated config and master config paragraph; evidence: grep shows back-filled text.
  new: src/bookarr/cli.py:284-294 — LOW log-label race from existed pre-check; moved success logging into config functions where created vs backfilled is known; evidence: full suite CLI generation/back-fill log tests pass.
  new: src/bookarr/search.py:520-535, runner.py:878,934 — MEDIUM spoofable first-notice trust on unpinned custom channels; user explicitly chose to keep documented unauthenticated auto-detection and accept the risk (no code change); recorded accepted risk.
  fixes: static gates ruff/format/mypy clean; full suite 584 passed, coverage 97.35%.
Round 3: H 0, M 1, L 5 — 5 new, 1 fix-induced
  fix-induced: src/bookarr/config.py:305-307 + tests/unit/test_config.py — MEDIUM `_file_signature` only size/mtime_ns missed same-size edits with unchanged timestamp; added sha256 content digest and tests restore mtime to prove detection; evidence: RED same-mtime race tests failed ensure True, then passed False.
  new: src/bookarr/config.py:299 — LOW `_rewrite_config_file` cleaned staging only on OSError; catch BaseException and re-raise; evidence: RED interrupt test left .tmp, then passed no tmp.
  new: README/ADR/spec/glossary — LOW symlinked config backup location docs said `<file>.bak`; documented backup beside resolved real target; evidence: grep updated text.
  new: src/bookarr/search.py:304 + tests/unit/test_search.py — LOW `_is_valid_bot` accepted empty sender; reject blank sender; evidence: RED empty-sender trust test failed, then passed.
  new: README.md:92 — LOW CLI flags wording "without rewriting config" false on back-fill; reworded "without writing overrides into config"; evidence: grep updated wording.
  new: docs/agent/decisions/0009-config-backfill-missing-defaults.md — LOW race check should be documented best-effort; added size/mtime/content-digest best-effort wording and final-window caveat; evidence: grep updated text.
  fixes: static gates ruff/format/mypy clean; full suite 586 passed, coverage 97.35%.
Round 4: H 0, M 5, L 3 — 8 new, 0 fix-induced
  new: tests/unit/test_config.py — MEDIUM missing negative tests for back-fill read/parse failure; added invalid-YAML and read-error tests that warn, keep target, and create no backup; evidence: tests passed (coverage gap, no production defect).
  new: src/bookarr/config.py:287-330 + tests/unit/test_config.py — LOW staging cleanup errors masked the original error; wrapped both cleanup unlink calls in contextlib.suppress(OSError); evidence: RED cleanup_error_does_not_mask_backup_error and cleanup_error_does_not_mask_rewrite_error failed with "cleanup boom" warning, then passed with original "copy denied"/"replace denied" warning.
  new: src/bookarr/config.py:341-350 — MEDIUM back-fill rewrote semantically invalid configs (e.g. unknown channel network) and produced a config rejected by load_config; validate the filled candidate with _parse_config before backup/rewrite; evidence: RED test_ensure_default_config_backfill_skips_invalid_config failed ensure True, then passed False with target unchanged and no backup.
  new: src/bookarr/config.py:311-333 + tests/unit/test_config.py — MEDIUM backup creation race could overwrite a concurrently created .bak via exists()+os.replace; create backup with os.link(staging, backup) and preserve existing backup on FileExistsError; evidence: RED test_ensure_default_config_backfill_backup_creation_race_preserves_existing failed backup overwritten, then passed preserving concurrent backup.
  new: src/bookarr/search.py:520-535, runner.py:878,934 — MEDIUM spoofable first-notice trust on unpinned custom channels; user explicitly chose to keep documented unauthenticated auto-detection and accept the risk (no code change); README/master spec now state anyone who sees the query can spoof a matching notice and advise pinning search_bot on untrusted networks; recorded accepted risk.
  new: docs/agent/specs/2026-12-19-bookarr-config-nickname-design.md:149-156 — MEDIUM generated YAML example omitted output_pattern and results_dir; added both lines; evidence: grep output_pattern/results_dir at lines 154-155.
  new: README.md:143 + docs/agent/specs/2026-12-19-bookarr-design.md:316-318 — MEDIUM docs contradicted custom-channel auto-detection ("not trusted from channel-detected nick alone") without stating spoofing risk; clarified private-notice requirement and explicit spoofing risk; evidence: grep shows "anyone who sees the query can send a matching private notice".
  new: README.md:47,57,92 + ADR 0005/0009 + glossary + specs — LOW back-fill wording said "first valid run" and omitted existing-backup/repeat-run caveat; updated to "any valid run where defaults are missing" and backup-only-when-absent; evidence: grep shows updated wording in ADR 0005/0009 and glossary; no executable reproduction for prose.
  fixes: static gates ruff/format/mypy clean; full suite 592 passed, coverage 97.39%.
Round 5: H 0, M 4, L 4 — 6 new, 2 fix-induced
  fix-induced: src/bookarr/config.py:329 + tests/unit/test_config.py — MEDIUM backup hard-link failure on filesystems without hard links blocked back-fill permanently; added exclusive-create copy fallback via _create_backup_exclusive; evidence: RED test_ensure_default_config_backfill_falls_back_when_hardlinks_unsupported failed ensure False, then passed True with backup preserved.
  new: src/bookarr/config.py:284-380 + tests/unit/test_config.py — MEDIUM temp replace/copy lost target ownership (chown not preserved); added best-effort _copy_owner on rewrite and backup staging and fallback backup; evidence: RED test_ensure_default_config_backfill_preserves_owner failed no chown calls, then passed.
  new: src/bookarr/config.py:288-292,320-324 + tests/unit/test_config.py — LOW full target basename in temp prefix caused ENAMETOOLONG for valid long filenames; switched to fixed short prefixes .bookarr-config-/.bookarr-bak-; evidence: RED test_ensure_default_config_backfill_handles_long_basename failed False with File name too long, then passed.
  new: src/bookarr/config.py:284-380 + tests/unit/test_config.py — LOW staging files and directories were not fsynced; added fsync of rewrite temp before replace, backup staging before link, exclusive backup before close, and best-effort directory fsync; evidence: RED test_ensure_default_config_backfill_fsync_failure_warns_and_keeps_file failed True, then passed False with warning and target unchanged.
  fix-induced: README.md:143 — LOW README contradicted configured search_bot behavior by claiming a private notice is always required; rewrote sentence to separate configured search_bot acceptance from empty-search_bot notice requirement; evidence: grep shows updated sentence; no executable reproduction for prose.
  new: tests/unit/test_runner_runs.py — MEDIUM runner-level negative tests missing for custom-channel auto-detection (notice-less archive and second-sender archive); added test_run_search_rejects_noticeless_custom_channel_private_archive and test_run_search_rejects_second_sender_archive_on_custom_channel; evidence: both pass, no production defect.
  new: tests/unit/test_cli.py — LOW backlog back-fill timing not tested with existing partial config; added test_valid_backlog_backfills_existing_config_before_runner and test_invalid_backlog_does_not_backfill_existing_config; evidence: both pass, no production defect.
  new: src/bookarr/search.py:522-548, runner.py:596-610,868-880 — HIGH/MEDIUM accepted risk: unpinned custom-channel first-notice trust is spoofable; user explicitly accepted documented risk in round 2; no code change; documented in README/design spec; recorded accepted risk (non-gating per prior user decision).
  fixes: static gates ruff/format/mypy clean; full suite 600 passed, coverage 97.16%.
Round 6: H 1 accepted (non-gating), M 5, L 2 — 6 new, 2 fix-induced
  fix-induced: tests/unit/test_config.py — LOW FileExistsError branch of _create_backup_exclusive (added round 5) was untested; added test_ensure_default_config_backfill_fallback_preserves_concurrent_backup; evidence: test passed (branch coverage gap).
  fix-induced: src/bookarr/config.py:287 + tests/unit/test_config.py — MEDIUM _copy_owner added round 5 called os.chown unconditionally, crashing on Windows; guarded with getattr and suppressed NotImplementedError; evidence: RED test_ensure_default_config_backfill_handles_missing_chown raised AttributeError, then passed.
  new: tests/unit/test_config.py — MEDIUM file-mode preservation claimed but not tested; added test_ensure_default_config_backfill_preserves_file_modes asserting target and .bak modes 0o640; evidence: test passed (coverage gap).
  new: tests/unit/test_config.py — MEDIUM vacuous staging-cleanup glob (.rewrite.yaml.*.tmp) could never match .bookarr-*.tmp; changed glob to .bookarr-*.tmp; evidence: test passes; cleanup now actually asserted.
  new: src/bookarr/config.py:339-405 + tests/unit/test_config.py — MEDIUM torn backup copy could become permanent .bak before post-backup abort; verify staging signature against expected before link/exclusive copy, and remove newly created backup if post-backup check aborts; evidence: RED test_ensure_default_config_backfill_rejects_torn_backup_copy failed True, and test_ensure_default_config_backfill_aborts_when_file_changes failed backup present; then both passed.
  new: src/bookarr/runner.py:596-1010 + src/bookarr/search.py + tests/unit/test_runner_runs.py + README/design spec — MEDIUM delayed private replies on multi-channel networks could be attributed to the next channel (wrong trigger target); route private events to channel whose pinned/observed bot matches sender when unambiguous, reset all states per query, and document remaining unpinned custom delayed-reply limitation; evidence: RED test_run_search_routes_delayed_pinned_private_archive_to_its_channel failed trigger sent to #Custom, then passed with trigger to #Bookz; added observed-custom routing test.
  new: tests/unit/test_cli.py — LOW portability assertion used str(target) vs symlink-resolved log path; changed to str(target.resolve()); evidence: test passes; no executable reproduction for path portability.
  new: src/bookarr/search.py:531-548, runner.py:607,878 — HIGH accepted risk (user explicitly accepted documented unauthenticated custom-channel first-notice auto-detection in round 2); no code change; documented spoofing risk remains; recorded accepted risk (non-gating per prior user decision).
  fixes: static gates ruff/format/mypy clean; full suite 606 passed, coverage 97.29%.

## Verification Gap

The final round's applied fixes were never independently re-reviewed because the user chose to stop at the plateau after rounds 5 and 6 both had 2 fix-induced findings. Evidence is local only: `uv run ruff check --fix .`, `uv run ruff format .`, `uv run mypy .` clean, and `uv run pytest -q` passed 606 tests with 97.29% coverage (95% gate). No live IRC/DCC network or Windows filesystem verification was run. Residual risks: unpinned custom-channel first-notice trust is unauthenticated and spoofable (documented; pin `search_bot` on untrusted networks), and delayed replies from unpinned custom bots on multi-channel networks can still be attributed to the next channel.

## Status

- Round 6 findings: 7 `applied, not independently re-reviewed`; 1 accepted risk `not fixed — accepted risk per user decision`.
- Existing deferred ledger `docs/agent/reviews/2026-12-23-download-path-pattern-deferred.md` remains separate.
- Review ended by user-consented plateau stop; QA/finalising may proceed with these residuals surfaced.
