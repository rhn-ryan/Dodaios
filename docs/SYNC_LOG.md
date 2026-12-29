# Dodaios Fork — Upstream Sync Log

This fork (`rhn-ryan/Dodaios`) tracks the original project (`Dodaios/Dodaios`)
as `upstream`. Each row records one sync: the upstream range pulled, conflicts
resolved, and decisions made. Keep entries short; link to commits/tags.

## How to sync (see docs/FORK_CONTEXT.md and AGENTS.md)
1. Read `docs/FORK_CONTEXT.md` first so all fork features, changed files, and invariants are known.
2. `git fetch upstream`
3. Review: `git log upstream/main --oneline -20`
4. `git checkout -b sync/upstream-YYYYMMDD main`
5. `git merge upstream/main` — resolve conflicts, prefer keeping BOTH sides and preserving invariants in `docs/FORK_CONTEXT.md`
6. Run tests + `npm run build`
7. Update `docs/FORK_CONTEXT.md` and this log, merge to main, push, tag `sync-YYYYMMDD`

## Log

| Date | Upstream range | Conflicts resolved | Tag | Notes |
|------|----------------|--------------------|-----|-------|
| 2026-12-03 | (baseline) | — | safe-2026-12-03-main | Fork baseline before first sync; main = origin/main @ 17b294d + feature merge d0a994f |
| 2026-12-03 | 301 commits (Dodaios/Dodaios main, up to 6d0e993f) | provider_spec refactor (moved to dodaios/providers/catalog.py — re-added FreeLLMAPI there), runner_cli refactor into package (ported freebuff CLI_BINARIES/argv_prefix/plan/PTY turn), AGENTS.md merge, commands-reference provider list, uv.lock, silent-handlers baseline | sync-2026-12-03 | Resolved 16 conflicts keeping both sides. Freebuff ported to new package structure. 73 tests pass. |
| 2026-12-29 | 382 commits (Dodaios/Dodaios main, up to d75cd1c527) | 46 unmerged paths (38 both-modified, 8 deleted-by-upstream): kept Freebuff, FreeLLMApi, NVIDIA NIM default, PR #9 browser-voice fixes, `personal-data-hygiene`, deep links, `activations.*` i18n; adopted bundled `"Dodaios"` wake engine and upstream WebSocket/live refactors | sync-2026-12-29 | Removed `rolling_whisper_wake.py` + 2 orphaned wake tests and `realtime/session.py`; adapted `headless_voice.py` to `resolve_wake_plan()`; restored `CuratedModel.fast`, added `asks_on_near_miss=False` on `freebuff`, fixed `FolderPicker.test.tsx:1171`, fixed 7 blocking mypy errors (+ `dodaios.freebuff` baseline), trimmed `AGENTS.md` to ≤150 lines, synced `external-licenses/`, and made `measure_mic_dbfs()` honor `[audio].input_device`. |
