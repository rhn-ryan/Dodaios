# Dodaios — Tech Debt Track

Deferred items to pick up after the skill-usage phases (Phase 4 landed).

## Skill quality gate (imported skills)
- Quality lint (`dodaios/skills/quality.py`) is advisory on import: warnings are
  returned as `quality_findings` but only errors stamp the skill DRAFT. Decide
  whether warnings should also block promotion.
- Quality findings are now surfaced in the upload dialog (`SkillUploadDialog`)
  alongside `lint_findings`, and drive the "will land as a draft" blocker.
  Still not surfaced in the skill detail page of the desktop Skills view —
  wire `quality_findings` into `SkillDetail`/`di` when a backend detail
  endpoint exposes them.
- Duplicate detection is term-collision based (warning only); exact-name
  duplicates are already rejected at import. Consider fuzzy name matching.
- Imported skills are not re-linted on edit; quality is only checked at import.

## Skill usage UI
- Top-performers widget added to Skills view only. Add a compact version to the
  chat/assistant sidebar if desired.
- No pagination or time-range selector for top performers (fixed 7-day window).

## Verification gaps
- Full test suite not run for Phases 3-4; only focused files.
- Frontend bundle rebuilt and string-verified, but no live desktop visual check
  performed (AGENTS.md requires visible verification before calling live).
- `tsc -b` is very slow in this environment; consider incremental build checks.