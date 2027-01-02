# Dodaios Fork Context (`rhn-ryan/Dodaios`)

Living context for external agents syncing this fork (`origin` -> `rhn-ryan/Dodaios`) with upstream (`upstream` -> `Dodaios/Dodaios`). Read this file alongside [SYNC_LOG.md](SYNC_LOG.md) before any `git merge upstream/main` or rebase so custom features and fixes are preserved during refactors.

## Hybrid Sync Protocol (For Any External Agent)

1. Fetch and inspect upstream without touching `main`: `git fetch upstream && git log upstream/main --oneline -20`.
2. Create a sync branch from `main`: `git checkout -b sync/upstream-YYYYMMDD main`.
3. Merge `upstream/main` (`git merge upstream/main`), preferring **both sides** on conflicts.
4. Audit every section in the **Fork Features & Fixes** registry below against the incoming upstream diff:
   - If upstream moved or renamed a module (for example `runner_cli` -> package, or `provider_spec` -> `dodaios/providers/catalog.py`), port our fork behavior into the new structure rather than dropping it.
   - If upstream removed a file we still call (see `headless_voice.py` in `3fb63cff`), restore our file or re-wire the call site.
5. Run project checks (`ruff check`, `mypy`, targeted `pytest`, `npm test` + `npm run build` in `dodaios/ui/web/frontend`, and `python scripts/agent_done_gate.py`).
6. Update **this file** (any moved/renamed paths or retired workarounds) and append a row to [SYNC_LOG.md](SYNC_LOG.md), then commit, tag `sync-YYYYMMDD`, and merge.

## Fork Features & Fixes Registry

### 1. Native Window Launcher, Restart Reuse & Credential Autofill Fixes
- **Context:** Dodaios should open in a native GTK3/WebKit2 4.1 window by default (keeping Browser and Background modes), reuse/focus the existing window on restart, minimize the launcher once Dodaios opens, and prevent browsers/webviews from autofilling saved credentials into API key/base-URL inputs.
- **Key commits / PRs:** `7f700e89` (PR #5), `588bd55f`
- **Files:**
  - `tools/dodaios_launcher.py`
  - `tools/dodaios_native_window.py`
  - `dodaios/ui/web/launcher.py`
  - `dodaios/ui/web/frontend/src/views/apikeys/KeyField.tsx`
  - `dodaios/ui/web/frontend/src/views/voice/keys/KeyField.tsx`
  - `dodaios/ui/web/frontend/src/components/ApiKeyForm.tsx`
  - `tests/unit/tools/test_dodaios_native_window.py`, `tests/unit/ui/test_launcher_launch_mode.py`
- **Sync invariants:** Keep native window as default launch mode with Browser/Background fallback; keep `autoComplete="new-password"` on key fields and `autoComplete="off"` on base-URL fields.

### 2. Freebuff Integration, Model Catalog Expansion & Unlimited Fallback
- **Context:** Freebuff is a free terminal-only coding CLI with both session-limited and unlimited models. The fork adds Freebuff PTY execution, non-blocking PTY reads, model catalog/tier metadata, `/model` PTY selector, seat health, and unlimited-model fallback.
- **Key commits / PRs:** `e46315b3`, `2d3e79f2`, `bfbc2cd5`, `a0173153`, `05286f63`, `54869af8`, `a58bc6cc`, `02a409b2`, `f327d9fb`
- **Files:**
  - `dodaios/freebuff/pty_runner.py`
  - `dodaios/agent_chat/runner_cli/freebuff.py`, `base.py`, `drive.py`, `plans.py`, `__init__.py`
  - `dodaios/agent_chat/catalog.py`, `cli_catalog.py`, `model_fallback.py`
  - `dodaios/brain/model_catalog.py`, `seat_health.py`
  - `dodaios/workspace/agents.py`
  - `dodaios/ui/web/frontend/src/lib/curatedModel.ts`, `modelAvailability.ts`
  - `dodaios/ui/web/frontend/src/components/providers/tier/ProviderControls.tsx`
  - `tests/unit/agent_chat/test_model_fallback.py`, `tests/unit/brain/test_seat_health.py`
- **Sync invariants:** Preserve Freebuff in `CLI_BINARIES`, non-blocking PTY reads, unlimited fallback chain, `CuratedModel.fast` (restored post-merge on `sync/upstream-20261229`), and `execution_status`/`available` fields on `CuratedModel`. Keep `asks_on_near_miss=False` on `freebuff` in `dodaios/workspace/agents.py` so ordinary words like `"where"` do not false-match. *(Note: Freebuff account is currently blocked/inactive; defer further Freebuff-specific fixes — `dodaios.freebuff` carries baseline `5` in `scripts/ci/mypy-baseline.json`.)*

### 3. FreeLLMApi (FLA) & NVIDIA NIM Provider Support
- **Context:** Adds FreeLLMApi as a custom provider (routing, availability helpers, API runner wiring) and updates NVIDIA NIM's default model after upstream/vendor retirement of `nvidia/nemotron-3-super-120b-a12b`. On `sync/upstream-20261229`, upstream changed `GATEWAY_DEFAULTS["nvidia"]` in `dodaios/core/model_selection.py` to `moonshotai/kimi-k3.1-pro` while the fork kept `nvidia/nemotron-3.5-super-vl-120b-a12b` in `dodaios/plugins/brain/nvidia.py`.
- **Key commits / PRs:** `84b4b3b2`, `a0173153`, `323e3622`, `a635fd09`
- **Files:**
  - `dodaios/plugins/brain/freellmapi.py`
  - `dodaios/plugins/brain/nvidia.py` (`DEFAULT_MODEL`: `nvidia/nemotron-3.5-super-vl-120b-a12b`)
  - `dodaios/core/model_selection.py` (upstream `GATEWAY_DEFAULTS["nvidia"]`: `moonshotai/kimi-k3.1-pro`)
  - `dodaios/providers/catalog.py`
  - `dodaios/agent_chat/runner_api.py`
  - `dodaios/ui/web/frontend/src/lib/freellmapiRouting.ts`
- **Sync invariants:** Keep `freellmapi` registered in `dodaios/providers/catalog.py` and keep NVIDIA NIM default at `nvidia/nemotron-3.5-super-vl-120b-a12b` (do not revert to retired `nemotron-3-super-120b-a12b`).

### 4. Headless Voice Pipeline, Custom Wake Word & Activations UI i18n
- **Context:** Restores headless voice (`headless_voice.py`), custom wake-word detection alongside the bundled `"Dodaios"` model, wake-phrase-derived custom assistant naming, and `settings_view.wake_word.activations.*` i18n keys in `WakeActivationsPanel`. On `restore/combined`, the fork re-integrated custom wake-word stack (`rolling_whisper_wake.py`, `openwakeword_provider.py`, `vosk_kws_provider.py`, `wake_model_fetch.py`, `wake_verifier.py`, `embedding_model.onnx`, `melspectrogram.onnx`) and mounted `WakeActivationsPanel` in `SettingsView.tsx` while keeping the bundled `"Dodaios"` wake engine (`DodaiosWakeProvider` / `dodaios.npz`).
- **Key commits / PRs:** `93e9d2ff`, `74a44a9d`, `3fb63cff`, `e60c8dc1`, `78d4ecf1`, `1566f485`, `681e5e99`, `39d4eadc`, `f8a120c0` (PR #6), `restore/wake-word`, `restore/custom-name`
- **Files:**
  - `dodaios/speech/headless_voice.py`, `pipeline.py`, `diagnose.py` (`measure_mic_dbfs()` honors `[audio].input_device`), `rolling_whisper_wake.py`, `wake_candidates.py`, `wake_model_fetch.py`, `wake_phrase.py`, `wake_phrase_quality.py`, `wake_verifier.py`
  - `dodaios/plugins/wake/dodaios_provider.py` (`DodaiosWakeProvider`), `openwakeword_provider.py`, `vosk_kws_provider.py`, `vosk_native.py`
  - `dodaios/assets/wakeword/dodaios.npz`, `embedding_model.onnx`, `melspectrogram.onnx`
  - `dodaios/brain/assistant_name.py` (wake-phrase-derived naming + `agent_brand_from_name()`, `agentBrand.ts`)
  - `dodaios/audio/vad.py`, `wake_normalizer.py`
  - `dodaios/ui/web/frontend/src/views/settings/WakeActivationsPanel.tsx`, `SettingsView.tsx`, `hooks/useWakeWord.ts`
  - `dodaios/ui/web/frontend/src/i18n/locales/{en,de,es,pt,zh}.json`
  - `tests/unit/speech/test_wake_*.py`, `tests/unit/speech/test_rolling_whisper_wake_noise_gates.py`, `dodaios/ui/web/frontend/src/i18n/wake-activations-i18n-parity.test.ts`
- **Sync invariants:** Keep `headless_voice.py` (using `resolve_wake_plan()`) and its launcher call site; keep both the bundled `"Dodaios"` wake engine (`DodaiosWakeProvider`) and the custom wake-word stack (6-engine `WAKE_ENGINES`, `PUT /api/settings/wake-word`, `POST /api/settings/wake-word/download-model`); keep wake-phrase-derived assistant naming; keep `WakeActivationsPanel` mounted with the exported `WakeActivation` interface and all `settings_view.wake_word.activations.*` and `settings_view.wake_word.msg.stt_match_vosk_oov` keys across all 5 locales; emit `stt_match_vosk_oov` (and hide the Download wake model button in `SettingsView.tsx`) when Vosk is already installed but the phrase is OOV; keep custom `.npz` wake-model loading (`Detector(model_path=...)`, `DodaiosWakeProvider(model_path=..., keyword=...)`, `wake_phrase.py`, `pipeline.py`) and `--preset inaya` in `scripts/wake/corpus.py` (custom `.npz` threshold `0.80`, yields `self.supported_keywords[0]`); keep native in-app Wake Trainer (`dodaios/speech/wake_trainer.py`, `/api/settings/wake-word/trainer/*`, `WakeTrainerPanel.tsx`) with storage breakdown and safe cleanup that never deletes the active model or `inaya-v1.npz` backup.

### 5. Skill Usage Ledger & Personal Data Hygiene
- **Context:** Tracks local skill usage and enforces personal-data hygiene rules for the repo.
- **Key commits / PRs:** `d5dad540`, `323e3622`, `d0a994ff`
- **Files:**
  - `dodaios/skills/usage_log.py` *(pre-existing WIP: imports `skill_usage_db_path`, absent from `dodaios/core/paths.py` on both `main` and `323e3622e4`; zero callers/tests)*
  - `dodaios/skills/builtin/personal-data-hygiene/SKILL.md`, `dodaios/skills/builtin/__init__.py`
  - `AGENTS.md`

### 6. Live Browser-Voice Call Mode & Mute Freeze Fix
- **Context:** Prevents live browser-voice calls (`/ws/audio`) from hanging or crashing on mic/speaker mute toggles, audio backpressure, or WebSocket teardown. On `sync/upstream-20261229`, `dodaios/realtime/session.py` (`RealtimeVoiceSession`) was removed upstream and replaced by `dodaios/live/`.
- **Key commits / PRs:** `9b5e37d9` (PR #9)
- **Files:**
  - `dodaios/browser_voice/route.py`, `output_control.py`
  - `dodaios/live/native.py`, `session.py`, `subscription.py` (replacing removed `dodaios/realtime/session.py`)
  - `dodaios/ui/web/server_parts/websocket.py`
  - `dodaios/ui/web/frontend/src/lib/realtimeAudio.ts`, `components/home/useCallMute.ts`
- **Sync invariants:** Keep `_SafeWebSocket` teardown guards, `_drain_and_stop_sender()` racing `audio_queue.join()` against sender failure, `socket.onclose` resolving `this.finalized` immediately, and serialized `POST /api/voice/mic-mute` toggles.

### 7. Restored Fork Capabilities (`restore/combined`)
- **Groq Whisper STT (`restore/groq-stt`):** Restored `dodaios/plugins/stt/groq_api.py` (with bias prompt support), `groq-api` entry point in `pyproject.toml` (keeping all surviving STT entry points), and `tests/unit/plugins/stt/test_groq_api_bias_prompt.py`.
- **Voice Self-Mod Flow (`restore/self-mod`):** Restored `dodaios/voice/self_mod_flow.py` (`dodaios/voice/__init__.py`), `tests/unit/voice/test_self_mod_flow.py`, and selective relaxation in `dodaios/core/self_mod/forbidden.py` while keeping all hard locks and `is_forbidden()` normalization.
- **Marketplace Plugins & Skills (`restore/plugins`):** Restored 30 marketplace plugins, 29 usage cards, and 30 `plugin-*` builtin skills (47 total in `seed_catalog.json` and `plugin-e2e-audit.json`) while keeping `cloudflare` OAuth unchanged and retaining `personal-data-hygiene`, `peer-build`, and `planner-builder`.

## Maintenance Rule
Whenever any agent or developer adds, changes, or removes a custom feature/fix on `rhn-ryan/Dodaios`, update the relevant entry in this file (files, commits/PRs, invariants) in the same commit or PR.
