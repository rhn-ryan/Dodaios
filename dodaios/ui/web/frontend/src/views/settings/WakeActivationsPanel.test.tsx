/**
 * Recent activations panel (Settings → Wake Word).
 *
 * The list exists so a false activation is reviewable after the fact and the
 * person can answer the one thing the backend cannot: "was that really you?".
 * One "that wasn't me" is also the moment Strict mode is worth suggesting.
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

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

afterEach(cleanup);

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
});
