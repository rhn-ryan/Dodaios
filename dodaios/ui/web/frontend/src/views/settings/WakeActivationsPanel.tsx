import { useCallback, useEffect, useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SettingsNote, SettingsRow } from "@/views/settings/SettingsLayout";
import { fill, useT } from "@/i18n";
import type { WakeActivation } from "@/hooks/useWakeWord";

/**
 * The Settings "Recent activations" list (Phase 0/4 of
 * docs/plans/wake-false-activation.md).
 *
 * A false activation used to leave nothing behind but a log line, so every
 * report started from "it fired while the fans were on" and nothing else. The
 * detector now keeps the last few dozen candidate windows with the numbers each
 * gate saw (`dodaios/speech/wake_candidates.py`, served by
 * GET /api/settings/wake-word/activations); this panel shows them and lets the
 * person answer the one question the backend cannot: was that really them?
 *
 * The answer is diagnostic, not controlling: marking a row never changes a
 * threshold. It is what makes the list worth keeping — and one "that wasn't me"
 * is the moment Strict mode becomes the right suggestion.
 */
export interface WakeActivationsPanelProps {
  /** GET /api/settings/wake-word/activations — newest first. */
  fetchActivations: (limit?: number) => Promise<WakeActivation[]>;
  /** POST .../activations/{id}/feedback. False = the row aged out of the ring. */
  setActivationFeedback: (
    id: string,
    verdict: "me" | "not_me",
  ) => Promise<boolean>;
  /** Whether the opt-in Strict mode is currently on. */
  strictMode: boolean;
  /** Turn Strict mode on from the suggestion under a "not me" row. */
  onEnableStrictMode: () => void;
  strictEnabling?: boolean;
}

const DECISIONS = [
  "fired",
  "suppressed_silence",
  "suppressed_echo",
  "suppressed_no_speech",
  "suppressed_room_noise",
  "suppressed_no_followup",
] as const;

/** Translated decision label; an unknown value falls back to the raw string. */
function decisionLabel(t: (key: string) => string, decision: string): string {
  if (!(DECISIONS as readonly string[]).includes(decision)) {
    return decision || "—";
  }
  return t(`settings_view.wake_word.activations.decision.${decision}`);
}

function timeLabel(at: number): string {
  if (!at) return "—";
  try {
    return new Date(at * 1000).toLocaleTimeString();
  } catch {
    return "—";
  }
}

export function WakeActivationsPanel({
  fetchActivations,
  setActivationFeedback,
  strictMode,
  onEnableStrictMode,
  strictEnabling = false,
}: WakeActivationsPanelProps) {
  const t = useT();
  const [rows, setRows] = useState<WakeActivation[]>([]);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState("");

  const load = useCallback(async () => {
    setState("loading");
    setError("");
    try {
      setRows(await fetchActivations(20));
      setState("ready");
    } catch (e) {
      setError((e as Error).message);
      setState("error");
    }
  }, [fetchActivations]);

  useEffect(() => {
    void load();
  }, [load]);

  async function onFeedback(id: string, verdict: "me" | "not_me") {
    setBusyId(id);
    try {
      const kept = await setActivationFeedback(id, verdict);
      if (!kept) {
        // The row aged out of the bounded ring between load and click. Reload
        // instead of pretending the mark landed.
        await load();
        return;
      }
      setRows((prev) =>
        prev.map((row) => (row.id === id ? { ...row, feedback: verdict } : row)),
      );
    } catch (e) {
      setError((e as Error).message);
      setState("error");
    } finally {
      setBusyId("");
    }
  }

  // One "that wasn't me" is exactly the evidence the plan says should offer
  // Strict mode — so it is offered here, next to the row that produced it,
  // instead of in a Settings page nobody would connect to the event.
  const suggestStrict = !strictMode && rows.some((row) => row.feedback === "not_me");

  return (
    <SettingsRow
      title={t("settings_view.wake_word.activations.title")}
      description={t("settings_view.wake_word.activations.description")}
      // Its own anchor (not the card's): the list is the row a deep link such
      // as `/activations` lands on, and the card above it is long.
      id="settings-wake-word-activations"
      testId="wake-activations"
      control={
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void load()}
          disabled={state === "loading"}
        >
          <RefreshCw className={state === "loading" ? "animate-spin" : undefined} />
          {t("settings_view.wake_word.activations.refresh")}
        </Button>
      }
    >
      <div className="space-y-2">
        {state === "loading" && rows.length === 0 && (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            {t("settings_view.wake_word.activations.loading")}
          </p>
        )}

        {state === "error" && (
          <SettingsNote tone="error">
            <p>{t("settings_view.wake_word.activations.error")}</p>
            {error && (
              <p className="mt-1 font-mono text-micro text-muted-foreground">{error}</p>
            )}
          </SettingsNote>
        )}

        {state !== "loading" && state !== "error" && rows.length === 0 && (
          <p className="text-sm text-muted-foreground">
            {t("settings_view.wake_word.activations.empty")}
          </p>
        )}

        {rows.length > 0 && (
          <ul className="divide-y divide-border rounded-md bg-secondary/40">
            {rows.map((row) => (
              <li key={row.id} className="px-3 py-2.5">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                  <div className="min-w-0 flex-1">
                    <p className="text-sm text-foreground">
                      <span className="font-medium">{decisionLabel(t, row.decision)}</span>
                      {row.match && (
                        <span className="text-muted-foreground"> · “{row.match}”</span>
                      )}
                      <span className="text-muted-foreground">
                        {" · "}
                        {timeLabel(row.at)}
                      </span>
                    </p>
                    {row.transcript && (
                      <p className="truncate text-xs text-muted-foreground">
                        “{row.transcript}”
                      </p>
                    )}
                    <p className="mt-0.5 font-mono text-micro text-muted-foreground">
                      {fill(t("settings_view.wake_word.activations.diag"), {
                        rms: row.rms.toFixed(4),
                        snr: row.snr.toFixed(2),
                        speech: row.speech_ms >= 0 ? String(row.speech_ms) : "—",
                      })}
                    </p>
                  </div>

                  {row.feedback ? (
                    <p className="text-xs text-muted-foreground">
                      {t(
                        row.feedback === "me"
                          ? "settings_view.wake_word.activations.marked_me"
                          : "settings_view.wake_word.activations.marked_not_me",
                      )}
                    </p>
                  ) : (
                    <div className="flex items-center gap-1.5">
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busyId === row.id}
                        onClick={() => void onFeedback(row.id, "me")}
                      >
                        {t("settings_view.wake_word.activations.me")}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busyId === row.id}
                        onClick={() => void onFeedback(row.id, "not_me")}
                      >
                        {t("settings_view.wake_word.activations.not_me")}
                      </Button>
                    </div>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}

        {suggestStrict && (
          <SettingsNote tone="warning">
            <p>{t("settings_view.wake_word.activations.suggest_strict")}</p>
            <Button
              size="sm"
              className="mt-stack"
              disabled={strictEnabling}
              onClick={onEnableStrictMode}
            >
              {t("settings_view.wake_word.activations.enable_strict")}
            </Button>
          </SettingsNote>
        )}
      </div>
    </SettingsRow>
  );
}
