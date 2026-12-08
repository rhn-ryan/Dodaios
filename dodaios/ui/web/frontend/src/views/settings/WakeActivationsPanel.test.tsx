/**
 * Recent activations panel (Settings → Wake Word).
 *
 * The list exists so a false activation is reviewable after the fact and the
 * person can answer the one thing the backend cannot: "was that really you?".
 * One "that wasn't me" is also the moment Strict mode is worth suggesting.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { loadUiLocale, uiDictionary, useI18nStore, type UiLanguage } from "@/i18n";

vi.mock("@/i18n", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/i18n")>();
  return {
    ...actual,
    useT: () => actual.useT(),
    useUiLanguage: () => "en",
    useReplyLanguage: () => "auto",
  };
});

import { WakeActivationsPanel } from "@/views/settings/WakeActivationsPanel";
import type { WakeActivation } from "@/hooks/useWakeWord";

afterEach(() => {
  cleanup();
  useI18nStore.getState().setUi("en", { push: false });
});

function row(overrides: Partial<WakeActivation> = {}): WakeActivation {
  return {
    id: "abc123",
    at: 1_764_000_000,
    engine: "stt_match",
    phrase: "Hey Inaya",
    transcript: "hey inaya",
    match: "hey inaya",
    rms: 0.0312,
    peak: 0.21,
    noise_floor: 0.004,
    match_gate: 0.006,
    ambient: 0.0093,
    snr: 3.35,
    speech_ms: 900,
    speech_coverage: 0.5,
    confidence: 0.41,
    echo_confirm: "ran",
    decision: "fired",
    reason: "all wake gates passed",
    feedback: "",
    ...overrides,
  };
}

function renderPanel(
  activations: WakeActivation[],
  opts: {
    strictMode?: boolean;
    feedback?: (id: string, verdict: "me" | "not_me") => Promise<boolean>;
  } = {},
) {
  const fetchActivations = vi.fn(async () => activations);
  const setActivationFeedback =
    opts.feedback ?? vi.fn(async () => true);
  const onEnableStrictMode = vi.fn();
  render(
    <WakeActivationsPanel
      fetchActivations={fetchActivations}
      setActivationFeedback={setActivationFeedback}
      strictMode={opts.strictMode ?? false}
      onEnableStrictMode={onEnableStrictMode}
    />,
  );
  return { fetchActivations, setActivationFeedback, onEnableStrictMode };
}

describe("WakeActivationsPanel", () => {
  it("lists a recent activation with the gate numbers behind it", async () => {
    renderPanel([row()]);

    await screen.findByText("Woke up");
    expect(screen.getByText("“hey inaya”")).toBeDefined();
    // The numbers are the point of the list: a report can now name them.
    expect(screen.getByText(/rms 0\.0312/)).toBeDefined();
    expect(screen.getByRole("button", { name: "That was me" })).toBeDefined();
    expect(screen.getByRole("button", { name: "That wasn't me" })).toBeDefined();
  });

  it("marks a false activation and then suggests Strict mode", async () => {
    const feedback = vi.fn(async () => true);
    const { onEnableStrictMode } = renderPanel([row()], { feedback });

    const notMe = await screen.findByRole("button", { name: "That wasn't me" });
    fireEvent.click(notMe);

    await waitFor(() => {
      expect(feedback).toHaveBeenCalledWith("abc123", "not_me");
    });
    await screen.findByText("Marked as not you");

    // The suggestion appears only because the person just said it was not them.
    const enable = await screen.findByRole("button", {
      name: "Turn on Strict mode",
    });
    fireEvent.click(enable);
    expect(onEnableStrictMode).toHaveBeenCalledTimes(1);
  });

  it("offers no Strict-mode suggestion while the mode is already on", async () => {
    renderPanel([row({ feedback: "not_me" })], { strictMode: true });

    await screen.findByText("Marked as not you");
    expect(screen.queryByRole("button", { name: "Turn on Strict mode" })).toBeNull();
  });

  it("refetches when the row aged out of the bounded ring", async () => {
    const feedback = vi.fn(async () => false);
    const { fetchActivations } = renderPanel([row()], { feedback });

    fireEvent.click(await screen.findByRole("button", { name: "That was me" }));

    await waitFor(() => {
      expect(fetchActivations).toHaveBeenCalledTimes(2);
    });
  });

  it("says so plainly when there is nothing to show", async () => {
    renderPanel([]);
    await screen.findByText(/No activations yet/);
  });

  it("shows a load failure instead of an empty list", async () => {
    const fetchActivations = vi.fn(async () => {
      throw new Error("HTTP 500");
    });
    render(
      <WakeActivationsPanel
        fetchActivations={fetchActivations}
        setActivationFeedback={vi.fn(async () => true)}
        strictMode={false}
        onEnableStrictMode={vi.fn()}
      />,
    );

    await screen.findByText("Could not load the recent activations.");
    expect(screen.getByText("HTTP 500")).toBeDefined();
  });

  it("renders all decision rows with localized text and non-overlapping action buttons", async () => {
    const decisions = [
      { decision: "fired", label: "Woke up" },
      { decision: "suppressed_silence", label: "Ignored (too quiet)" },
      { decision: "suppressed_echo", label: "Ignored (echo)" },
      { decision: "suppressed_no_speech", label: "Ignored (no speech)" },
      { decision: "suppressed_room_noise", label: "Ignored (room noise)" },
      { decision: "suppressed_no_followup", label: "Ignored (no follow-up speech)" },
    ] as const;

    renderPanel(
      decisions.map((entry, idx) =>
        row({
          id: `row-${idx}`,
          decision: entry.decision,
          match: idx === 0 ? "hey inaya" : "",
          transcript: idx === 0 ? "hey inaya" : "",
        }),
      ),
    );

    await screen.findByText("Woke up");

    const panel = screen.getByTestId("wake-activations");
    expect(panel.textContent).not.toMatch(/settings_view\.wake_word/);

    const items = within(panel).getAllByRole("listitem");
    expect(items).toHaveLength(decisions.length);

    decisions.forEach((entry, idx) => {
      const item = items[idx];
      const rowContainer = item.firstElementChild as HTMLElement | null;
      expect(rowContainer).not.toBeNull();
      expect(rowContainer?.className).toContain("flex");
      expect(rowContainer?.className).toContain("flex-wrap");
      expect(rowContainer?.className).toContain("justify-between");
      expect(rowContainer?.className).toContain("gap-x-3");

      const infoBlock = rowContainer?.firstElementChild as HTMLElement | null;
      const actionsBlock = rowContainer?.lastElementChild as HTMLElement | null;
      expect(infoBlock).not.toBeNull();
      expect(actionsBlock).not.toBeNull();
      expect(infoBlock).not.toBe(actionsBlock);
      expect(infoBlock?.className).toContain("min-w-0");
      expect(infoBlock?.className).toContain("flex-1");
      expect(within(infoBlock!).getByText(entry.label)).toBeDefined();

      const meBtn = within(actionsBlock!).getByRole("button", { name: "That was me" });
      const notMeBtn = within(actionsBlock!).getByRole("button", { name: "That wasn't me" });
      expect(meBtn).not.toBe(notMeBtn);
      expect(infoBlock?.contains(meBtn)).toBe(false);
      expect(infoBlock?.contains(notMeBtn)).toBe(false);
    });
  });

  it("never renders raw translation keys in loading or marked feedback states", async () => {
    let resolveFetch!: (rows: WakeActivation[]) => void;
    const fetchActivations = vi.fn(
      () =>
        new Promise<WakeActivation[]>((resolve) => {
          resolveFetch = resolve;
        }),
    );

    render(
      <WakeActivationsPanel
        fetchActivations={fetchActivations}
        setActivationFeedback={vi.fn(async () => true)}
        strictMode={false}
        onEnableStrictMode={vi.fn()}
      />,
    );

    const panel = screen.getByTestId("wake-activations");
    await screen.findByText("Loading recent activations…");
    expect(panel.textContent).not.toMatch(/settings_view\.wake_word/);

    resolveFetch([
      row({ id: "me-1", feedback: "me" }),
      row({ id: "not-me-1", feedback: "not_me" }),
    ]);

    await screen.findByText("Marked as you");
    await screen.findByText("Marked as not you");
    await screen.findByRole("button", { name: "Turn on Strict mode" });
    expect(panel.textContent).not.toMatch(/settings_view\.wake_word/);
  });

  it.each(["en", "de", "es", "pt", "zh"] as const satisfies readonly UiLanguage[])(
    "resolves every activations key to localized text in %s without raw keys",
    async (lang) => {
      await loadUiLocale(lang);
      useI18nStore.getState().setUi(lang, { push: false });

      const dict = uiDictionary(lang) as {
        settings_view: {
          wake_word: {
            activations: {
              title: string;
              me: string;
              not_me: string;
              decision: Record<string, string>;
            };
          };
        };
      };
      const act = dict.settings_view.wake_word.activations;
      const decisionKeys = [
        "fired",
        "suppressed_silence",
        "suppressed_echo",
        "suppressed_no_speech",
        "suppressed_room_noise",
        "suppressed_no_followup",
      ] as const;

      renderPanel(
        decisionKeys.map((decision, idx) =>
          row({ id: `${lang}-${idx}`, decision }),
        ),
      );

      await screen.findByText(act.title);
      const panel = screen.getByTestId("wake-activations");
      expect(panel.textContent).not.toMatch(/settings_view\.wake_word/);

      for (const decision of decisionKeys) {
        const label = act.decision[decision];
        expect(label.trim().length).toBeGreaterThan(0);
        expect(label).not.toMatch(/settings_view\.wake_word/);
        expect(within(panel).getByText(label)).toBeDefined();
      }
      expect(within(panel).getAllByRole("button", { name: act.me })).toHaveLength(
        decisionKeys.length,
      );
      expect(within(panel).getAllByRole("button", { name: act.not_me })).toHaveLength(
        decisionKeys.length,
      );
    },
  );
});
