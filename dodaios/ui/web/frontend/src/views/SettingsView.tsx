import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { LanguagesGroup } from "@/views/settings/LanguagesGroup";
import { AppSettingsGroup } from "@/views/settings/AppSettingsGroup";
import { RemoteTunnelCard } from "@/views/settings/RemoteTunnelCard";
import { VolumeGroup } from "@/views/settings/VolumeGroup";
import { AudioDevicesGroup } from "@/views/settings/AudioDevicesGroup";
import { SettingsGroupBoundary } from "@/views/settings/SettingsGroupBoundary";
import { settingsInputCls } from "@/views/settings/SettingsBlock";
import {
  SettingsCard,
  SettingsNote,
  SettingsPage,
  SettingsRow,
  SettingsSection,
  SettingsSelect,
} from "@/views/settings/SettingsLayout";
import {
  useWakeWord,
  useLocalSpeechInstall,
  type WakeWordSaveResult,
} from "@/hooks/useWakeWord";
import { WakeActivationsPanel } from "@/views/settings/WakeActivationsPanel";
import { WakeTrainerPanel } from "@/views/settings/WakeTrainerPanel";
import { deriveAssistantName } from "@/lib/deriveAssistantName";
import { backendMessage } from "@/lib/backendMessage";
import { WAKE_ENGINES, WAKE_ENGINE_I18N_KEY } from "@/constants/wakeEngines";
import { useEventStore } from "@/store/events";
import { fill, useT } from "@/i18n";

type WakeLanguage = "en" | "de" | "es" | "pt";

const WAKE_LANGUAGES: WakeLanguage[] = ["en", "de", "es", "pt"];

interface WakeSelfTestResult {
  ok: boolean;
  phrase: string;
  engine: string;
  language: string;
  wake_available: boolean;
  phrase_in_vocab: boolean | null;
  mic_ok: boolean;
  message: string;
  hint: string;
  message_code?: string;
  message_params?: Record<string, string>;
  hint_code?: string;
}

/**
 * The General settings page: one reading column of sections, each a heading
 * over a grouped card. Every group is fault-isolated — one panel throwing
 * costs that one panel, never the whole page. Section and row anchors keep the
 * `settings-<id>` ids the hub search and the first-run guide scroll to.
 *
 * The hub always shows one slice of it (`sections`); each group belongs to
 * exactly one slice, so nothing here is reachable in two places.
 */
export function SettingsView({ searchTarget, onSearchTargetHandled, sections, title }: {
  searchTarget?: string | null;
  onSearchTargetHandled?: () => void;
  /** Only these groups (a slice the hub nav picked); every group when absent. */
  sections?: readonly string[];
  /** The slice's own title; "General" for the whole page. */
  title?: string;
} = {}) {
  const t = useT();

  useEffect(() => {
    if (!searchTarget) return;
    const target = document.getElementById(`settings-${searchTarget}`);
    if (!target) return;
    target.scrollIntoView?.({ block: "start", behavior: "smooth" });
    onSearchTargetHandled?.();
  }, [searchTarget, onSearchTargetHandled, sections]);

  // A slice reads in the order its entry names its groups.
  const shown = sections
    ? sections.flatMap((id) => SECTIONS.filter((section) => section.id === id))
    : SECTIONS;

  return (
    <div data-testid="settings-scroll" className="h-full min-h-0">
      <SettingsPage title={title ?? t("settings_hub.general")}>
        {shown.map(renderSection)}
      </SettingsPage>
    </div>
  );
}

function renderSection(section: (typeof SECTIONS)[number]) {
  return (
    <div
      key={section.id}
      id={`settings-${section.id}`}
      data-settings-section={section.id}
      data-tour={`settings-${section.id}`}
      className="scroll-mt-6"
    >
      <SettingsGroupBoundary group={section.id}>
        {section.render()}
      </SettingsGroupBoundary>
    </div>
  );
}

/**
 * The voice rows share one card. Each keeps its own boundary and its own
 * `settings-<id>` anchor, so search still lands on the exact row. The
 * realtime provider a call uses is chosen on API Keys → Live calls, the one
 * place that also sets it up.
 */
function VoiceSettingsGroup() {
  const t = useT();
  return (
    <SettingsSection title={t("settings_view.sections.voice")}>
      <SettingsCard>
        <SettingsGroupBoundary group="volume" inline>
          <VolumeGroup />
        </SettingsGroupBoundary>
        <SettingsGroupBoundary group="audio-devices" inline>
          <AudioDevicesGroup />
        </SettingsGroupBoundary>
      </SettingsCard>
    </SettingsSection>
  );
}

/** The groups in page order. */
const SECTIONS: readonly { id: string; render: () => React.ReactNode }[] = [
  { id: "languages", render: () => <LanguagesGroup /> },
  {
    id: "app",
    render: () => (
      <div className="space-y-6">
        <AppSettingsGroup />
        <RemoteTunnelCard />
      </div>
    ),
  },
  { id: "voice", render: () => <VoiceSettingsGroup /> },
  { id: "wake-word", render: () => <WakeWordPanel /> },
];

function LanguageDropdown({
  value,
  options,
  placeholder,
  labelFor,
  onChange,
  disabled,
}: {
  value: string;
  options: WakeLanguage[];
  placeholder: string;
  labelFor: (code: WakeLanguage) => string;
  onChange: (code: WakeLanguage) => void;
  disabled?: boolean;
}) {
  return (
    <SettingsSelect
      value={value}
      onValueChange={(code) => onChange(code as WakeLanguage)}
      ariaLabel={placeholder}
      placeholder={placeholder}
      disabled={disabled}
      options={options.map((code) => ({
        value: code,
        label: labelFor(code),
      }))}
    />
  );
}

function WakeWordPanel() {
  const t = useT();
  const {
    config,
    loading,
    error,
    saveWakeWord,
    refetch,
    setWakeLanguage,
    setWakeActivation,
    fetchActivations,
    setActivationFeedback,
    setWakeStrictMode,
  } = useWakeWord();
  const pushToast = useEventStore((s) => s.pushToast);
  const { status: installStatus, install } = useLocalSpeechInstall(refetch);

  const [wakeLang, setWakeLangLocal] = useState("auto");
  const [phrase, setPhrase] = useState("");
  const [engine, setEngine] = useState<string>("auto");
  const [customModelPath, setCustomModelPath] = useState("");
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState<WakeWordSaveResult | null>(null);
  const [selfTest, setSelfTest] = useState<{
    state: "idle" | "running" | "done";
    data: WakeSelfTestResult | null;
  }>({ state: "idle", data: null });
  const [enabled, setEnabled] = useState(false);
  const [togglingActivation, setTogglingActivation] = useState(false);
  const [enablingStrict, setEnablingStrict] = useState(false);
  const [wakeModelDownload, setWakeModelDownload] = useState<{
    state: "idle" | "running" | "done" | "error";
    message: string;
  }>({ state: "idle", message: "" });

  useEffect(() => {
    if (!config) return;
    setPhrase(config.phrase ?? "");
    setEngine(config.engine || "auto");
    setCustomModelPath(config.custom_model_path ?? "");
    setWakeLangLocal(config.language ?? "auto");
    setEnabled(config.enabled ?? false);
  }, [config]);

  async function onPickWakeLanguage(code: WakeLanguage) {
    const previous = wakeLang;
    setWakeLangLocal(code);
    try {
      await setWakeLanguage(code);
    } catch (e) {
      setWakeLangLocal(previous);
      pushToast("error", (e as Error).message);
    }
  }

  async function onToggleActivation(next: boolean) {
    setTogglingActivation(true);
    setEnabled(next);
    try {
      const activation = await setWakeActivation(next);
      if (!activation.persisted) {
        pushToast("error", t("settings_view.wake_word.msg.activation_not_persisted"));
        return;
      }
      pushToast(
        activation.restart_required ? "info" : "success",
        t(
          activation.restart_required
            ? "settings_view.wake_word.restart_required"
            : "settings_view.wake_word.activation_saved",
        ),
      );
    } catch (e) {
      setEnabled(!next);
      pushToast("error", (e as Error).message);
    } finally {
      setTogglingActivation(false);
    }
  }

  async function onEnableStrictMode() {
    setEnablingStrict(true);
    try {
      await setWakeStrictMode(true);
    } catch (e) {
      pushToast("error", (e as Error).message);
    } finally {
      setEnablingStrict(false);
    }
  }

  const localWhisperAvailable = config?.local_whisper_available ?? true;
  const trimmedPhrase = phrase.trim();
  const isBundledDodaios =
    engine === "dodaios" || (engine === "auto" && trimmedPhrase.toLowerCase() === "dodaios");
  const showNeedsWhisperHint =
    !localWhisperAvailable && trimmedPhrase.length > 0 && !isBundledDodaios;
  const derivedName = deriveAssistantName(phrase);
  const bundledMissing = config !== null && isBundledDodaios && config.wake_available === false;

  async function onSave() {
    if (!trimmedPhrase) return;
    setSaving(true);
    setResult(null);
    setWakeModelDownload({ state: "idle", message: "" });
    try {
      const res = await saveWakeWord({
        phrase: trimmedPhrase,
        engine,
        custom_model_path: engine === "custom_onnx" ? customModelPath.trim() : undefined,
        persist: true,
      });
      setResult(res);
      if (res.degraded) {
        pushToast(
          "warning",
          backendMessage(
            t,
            "settings_view.wake_word.msg",
            res.message_code,
            res.message_params,
            res.message,
          ),
        );
      } else {
        pushToast("success", t("settings_view.wake_word.saved"));
      }
    } catch (e) {
      pushToast("error", (e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function onDownloadWakeModel() {
    setWakeModelDownload({ state: "running", message: "" });
    try {
      const res = await fetch("/api/settings/wake-word/download-model", {
        method: "POST",
      });
      const data: {
        ok?: boolean;
        present?: boolean;
        message?: string;
        message_code?: string;
      } = await res.json().catch(() => ({}));
      const downloadMessage = backendMessage(
        t,
        "settings_view.wake_word.msg",
        data.message_code,
        null,
        typeof data.message === "string" ? data.message : "",
      );
      if (!res.ok) {
        setWakeModelDownload({
          state: "error",
          message: downloadMessage || `HTTP ${res.status}`,
        });
        return;
      }
      if (data.present) {
        setWakeModelDownload({ state: "done", message: downloadMessage });
        await onSave();
      } else {
        setWakeModelDownload({
          state: "error",
          message: downloadMessage || t("settings_view.wake_word.download_model_error"),
        });
      }
    } catch (e) {
      setWakeModelDownload({ state: "error", message: (e as Error).message });
    }
  }

  async function onSelfTest() {
    setSelfTest({ state: "running", data: null });
    try {
      const res = await fetch("/api/settings/wake-word/self-test", {
        method: "POST",
      });
      const data = (await res.json().catch(() => null)) as WakeSelfTestResult | null;
      setSelfTest({ state: "done", data });
    } catch (e) {
      setSelfTest({
        state: "done",
        data: {
          ok: false,
          phrase,
          engine,
          language: wakeLang,
          wake_available: false,
          phrase_in_vocab: null,
          mic_ok: false,
          message: (e as Error).message,
          hint: "",
        },
      });
    }
  }

  const showResultNote = selfTest.state === "done" && selfTest.data;
  const wakeSaveMessage = result
    ? backendMessage(
        t,
        "settings_view.wake_word.msg",
        result.message_code,
        result.message_params,
        result.message,
      )
    : "";

  return (
    <SettingsSection
      title={t("settings_view.wake_word.title")}
      description={t("settings_view.wake_word.description")}
    >
      <SettingsCard>
        <SettingsRow
          title={t("settings_view.wake_word.activation_title")}
          description={t("settings_view.wake_word.activation_hint")}
          control={
            <Switch
              checked={enabled}
              disabled={loading || togglingActivation || !config || (!enabled && bundledMissing)}
              aria-label={t("settings_view.wake_word.activation_title")}
              onCheckedChange={onToggleActivation}
            />
          }
        >
          {error && <p className="text-sm text-destructive">{error}</p>}
          {bundledMissing && (
            <p role="alert" className="text-sm text-destructive">
              {t("settings_view.wake_word.msg.model_missing")}
            </p>
          )}
        </SettingsRow>

        <SettingsRow
          title={t("settings_view.wake_word.phrase_label")}
          description={
            derivedName
              ? t("settings_view.wake_word.derived_name").replace("{0}", derivedName)
              : undefined
          }
          control={
            <input
              value={phrase}
              onChange={(e) => setPhrase(e.target.value)}
              maxLength={64}
              placeholder={t("settings_view.wake_word.phrase_placeholder")}
              aria-label={t("settings_view.wake_word.phrase_label")}
              disabled={loading}
              className={settingsInputCls + " h-8 w-56 disabled:opacity-50"}
            />
          }
        />

        <SettingsRow
          title={t("settings_view.wake_word.language_label")}
          description={t("settings_view.wake_word.language_callout_title")}
          control={
            <LanguageDropdown
              value={wakeLang}
              options={WAKE_LANGUAGES}
              placeholder={t("settings_view.wake_word.language_placeholder")}
              labelFor={(code) => t(`languages_view.options.${code}.label`)}
              onChange={(code) => void onPickWakeLanguage(code)}
              disabled={loading}
            />
          }
        >
          <p className="text-sm text-muted-foreground">
            {t("settings_view.wake_word.language_hint")}
          </p>
        </SettingsRow>

        <SettingsRow
          title={t("settings_view.wake_word.engine_label")}
          control={
            <SettingsSelect
              value={engine}
              onValueChange={setEngine}
              ariaLabel={t("settings_view.wake_word.engine_label")}
              disabled={loading}
              options={WAKE_ENGINES.map((wakeEngine) => ({
                value: wakeEngine,
                label: t(WAKE_ENGINE_I18N_KEY[wakeEngine]),
              }))}
            />
          }
        >
          {engine === "custom_onnx" && (
            <label className="block">
              <span className="mb-1.5 block text-sm text-muted-foreground">
                {t("settings_view.wake_word.custom_model_path_label")}
              </span>
              <input
                value={customModelPath}
                onChange={(e) => setCustomModelPath(e.target.value)}
                placeholder="C:\\Users\\...\\my_wakeword.onnx"
                disabled={loading}
                className={settingsInputCls + " font-mono text-sm disabled:opacity-50"}
              />
            </label>
          )}

          {showNeedsWhisperHint && (
            <SettingsNote>
              <p className="text-warning">
                {t("settings_view.wake_word.needs_whisper_hint")}
              </p>

              {installStatus.state === "idle" && (
                <Button size="sm" className="mt-stack" onClick={() => void install()}>
                  {t("settings_view.wake_word.enable_local_button")}
                </Button>
              )}

              {installStatus.state === "running" && (
                <p className="mt-stack flex items-center gap-2 text-muted-foreground">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  {t("settings_view.wake_word.enable_local_installing")}
                </p>
              )}

              {installStatus.state === "error" && (
                <div className="mt-stack text-destructive">
                  <p>{t("settings_view.wake_word.enable_local_error")}</p>
                  {installStatus.message && (
                    <p className="mt-1 font-mono text-micro text-muted-foreground">
                      {installStatus.message}
                    </p>
                  )}
                  <Button size="sm" className="mt-stack" onClick={() => void install()}>
                    {t("settings_view.wake_word.enable_local_retry")}
                  </Button>
                </div>
              )}

              {installStatus.state === "done" && (
                <p className="mt-stack text-success">
                  {t("settings_view.wake_word.enable_local_done")}
                </p>
              )}
            </SettingsNote>
          )}
        </SettingsRow>

        <div className="space-y-3 px-4 py-3.5">
          {showResultNote && selfTest.data && (
            <SettingsNote>
              <p className={selfTest.data.ok ? "text-success" : "text-destructive"}>
                {backendMessage(
                  t,
                  "settings_view.wake_word.msg",
                  selfTest.data.message_code,
                  selfTest.data.message_params,
                  selfTest.data.message,
                )}
              </p>
              {selfTest.data.hint && (
                <p className="mt-1 text-muted-foreground">
                  {backendMessage(
                    t,
                    "settings_view.wake_word.hint",
                    selfTest.data.hint_code,
                    selfTest.data.message_params,
                    selfTest.data.hint,
                  )}
                </p>
              )}
              <p className="mt-1 font-mono text-xs text-muted-foreground">
                {fill(t("settings_view.wake_word.diag_engine"), { engine: selfTest.data.engine })}
                {" · "}
                {fill(t("settings_view.wake_word.diag_language"), { language: selfTest.data.language })}
                {selfTest.data.phrase_in_vocab === false
                  ? ` · ${t("settings_view.wake_word.diag_not_in_vocab")}`
                  : ""}
                {selfTest.data.mic_ok ? "" : ` · ${t("settings_view.wake_word.diag_mic_quiet")}`}
              </p>
            </SettingsNote>
          )}

          {result && (
            <SettingsNote>
              <p className={result.degraded ? "text-warning" : "text-success"}>
                {result.degraded
                  ? t("settings_view.wake_word.degraded_warning")
                  : wakeSaveMessage}
              </p>
              <p className="mt-1 font-mono text-xs text-muted-foreground">
                {fill(t("settings_view.wake_word.diag_engine"), { engine: result.resolved_engine })}
              </p>
              {result.degraded && result.message && (
                <p className="mt-1 text-muted-foreground">{wakeSaveMessage}</p>
              )}
              {result.restart_required && (
                <p className="mt-1 text-muted-foreground">
                  {t("settings_view.wake_word.restart_required")}
                </p>
              )}

              {result.degraded && result.message_code !== "stt_match_vosk_oov" && (
                <div className="mt-stack">
                  {wakeModelDownload.state === "idle" && (
                    <Button size="sm" onClick={() => void onDownloadWakeModel()}>
                      {t("settings_view.wake_word.download_model_button")}
                    </Button>
                  )}

                  {wakeModelDownload.state === "running" && (
                    <p className="flex items-center gap-2 text-muted-foreground">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      {t("settings_view.wake_word.download_model_downloading")}
                    </p>
                  )}

                  {wakeModelDownload.state === "done" && (
                    <p className="text-success">
                      {wakeModelDownload.message ||
                        t("settings_view.wake_word.download_model_done")}
                    </p>
                  )}

                  {wakeModelDownload.state === "error" && (
                    <div className="text-destructive">
                      <p>
                        {wakeModelDownload.message ||
                          t("settings_view.wake_word.download_model_error")}
                      </p>
                      <Button
                        size="sm"
                        className="mt-stack"
                        onClick={() => void onDownloadWakeModel()}
                      >
                        {t("settings_view.wake_word.download_model_retry")}
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </SettingsNote>
          )}

          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button
              size="sm"
              variant="ghost"
              onClick={() => void onSelfTest()}
              disabled={selfTest.state === "running" || loading || !trimmedPhrase}
            >
              {selfTest.state === "running" ? (
                <>
                  <Loader2 className="animate-spin" />
                  {t("settings_view.wake_word.self_test_running")}
                </>
              ) : (
                t("settings_view.wake_word.self_test_button")
              )}
            </Button>
            <Button
              size="sm"
              onClick={onSave}
              disabled={saving || loading || !trimmedPhrase}
            >
              {saving
                ? t("settings_view.saving")
                : t("settings_view.wake_word.save")}
            </Button>
          </div>
          <WakeActivationsPanel
            fetchActivations={fetchActivations}
            setActivationFeedback={setActivationFeedback}
            strictMode={config?.strict_mode ?? false}
            onEnableStrictMode={() => void onEnableStrictMode()}
            strictEnabling={enablingStrict}
          />
          <WakeTrainerPanel />
        </div>
      </SettingsCard>
    </SettingsSection>
  );
}

/*
 * The keybind rows moved to their own Settings-hub page ("Keyboard shortcuts",
 * views/ShortcutsView). Re-exported so existing imports keep resolving.
 */
export { KeybindsPanel } from "@/views/settings/KeybindsPanel";
