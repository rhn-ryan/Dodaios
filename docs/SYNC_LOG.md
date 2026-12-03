# Dodaios Fork — Upstream Sync Log

This fork (`rhn-ryan/Dodaios`) tracks the original project (`Dodaios/Dodaios`)
as `upstream`. Each row records one sync: the upstream range pulled, conflicts
resolved, and decisions made. Keep entries short; link to commits/tags.

## How to sync (see docs/PROJECT_PLAN.md / AGENTS.md)
1. `git fetch upstream`
2. Review: `git log upstream/main --oneline -20`
3. `git checkout -b sync/upstream-YYYYMMDD main`
4. `git merge upstream/main` — resolve conflicts, prefer keeping BOTH sides
5. Run tests + `npm run build`
6. Merge to main, push, tag `sync-YYYYMMDD`

## Log

| Date | Upstream range | Conflicts resolved | Tag | Notes |
|------|----------------|--------------------|-----|-------|
| 2026-12-03 | (baseline) | — | safe-2026-12-03-main | Fork baseline before first sync; main = origin/main @ 17b294d + feature merge d0a994f |
| 2026-12-03 | 301 commits (Dodaios/Dodaios main, up to 6d0e993f) | provider_spec refactor (moved to dodaios/providers/catalog.py — re-added FreeLLMAPI there), runner_cli refactor into package (ported freebuff CLI_BINARIES/argv_prefix/plan/PTY turn), AGENTS.md merge, commands-reference provider list, uv.lock, silent-handlers baseline | sync-2026-12-03 | Resolved 16 conflicts keeping both sides. Freebuff ported to new package structure. 73 tests pass. |
EOF