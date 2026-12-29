/**
 * Tests for the WakeWordPanel (rendered via SettingsView).
 * Verifies custom wake-word controls, bundled Dodaios handling, the
 * degraded download-model recovery flow, and mounted WakeActivationsPanel.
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

vi.mock("@/hooks/useWebSocket", () => ({ useWebSocket: vi.fn() }));
vi.mock("@/hooks/useBrainStatus", () => ({ useBrainStatus: vi.fn() }));
vi.mock("@/hooks/useHotkey", () => ({
  useKeybinds: () => ({
    config: null,
    loading: true,
    error: null,
    saveKeybind: vi.fn(),
  }),
  chordToCombo: vi.fn(),
  codeToKeyToken: vi.fn(),
  composeCombo: vi.fn(() => ""),
  comboTokens: vi.fn(() => new Set<string>()),
  validateCombo: vi.fn(() => ({ status: "empty" })),
}));

vi.mock("@/views/settings/LanguagesGroup", () => ({
  LanguagesGroup: () => null,
}));
vi.mock("@/views/settings/AppSettingsGroup", () => ({
  AppSettingsGroup: () => null,
}));
vi.mock("@/views/settings/RemoteTunnelCard", () => ({
  RemoteTunnelCard: () => null,
}));

vi.mock("@/components/onboarding/OnboardingGate", () => ({
  OnboardingGate: () => null,
}));

import { SettingsView } from "@/views/SettingsView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function makeWakeWordGET(phrase: string, overrides: Record<string, unknown> = {}) {
  return {
    phrase,
    engine: "auto",
    custom_model_path: "",
    fuzzy_match_ratio: 0.8,
    language: "auto",
    engines: ["auto", "dodaios", "openwakeword", "vosk_kws", "stt_match", "custom_onnx"],
    instant_phrases: ["Dodaios"],
    local_whisper_available: false,
    wake_available: true,
    enabled: false,
    strict_mode: false,
    strict_followup_s: 4.0,
    ...overrides,
  };
}

describe("WakeWordPanel (via SettingsView)", () => {
  it("renders no quick-pick chips and mounts Recent activations panel", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url.startsWith("/api/settings/wake-word/activations")) {
          return Promise.resolve({
            ok: true,
            json: () => Promise.resolve({ ok: true, count: 0, activations: [] }),
          });
        }
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve(makeWakeWordGET("")),
        });
      }),
    );

    render(<SettingsView sections={["wake-word"]} />);

    await waitFor(() => {
      expect(screen.getByText("Wake Word")).toBeDefined();
    });

    expect(screen.queryByRole("button", { name: "Hey Jarvis" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Jarvis" })).toBeNull();
    expect(await screen.findByText("Recent activations")).toBeDefined();
  });

  it("shows placeholder 'e.g. Jonas' and starts empty when phrase is ''", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url.startsWith("/api/settings/wake-word/activations")) {
          return Promise.resolve({
            ok: true,
            json: () => Promise.resolve({ ok: true, count: 0, activations: [] }),
          });
        }
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve(makeWakeWordGET("")),
        });
      }),
    );

    render(<SettingsView sections={["wake-word"]} />);

    await waitFor(() => {
      screen.getByText("Wake Word");
    });

    const input = screen.queryByPlaceholderText("e.g. Jonas") as HTMLInputElement | null;
    expect(input).not.toBeNull();
    expect(input!.value).toBe("");
  });

  it("shows the 'Download wake model' button on a degraded save result and POSTs download-model", async () => {
    const calls: { url: string; method: string }[] = [];
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method });

      if (url === "/api/settings/wake-word" && method === "GET") {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve(makeWakeWordGET("")),
        });
      }
      if (url.startsWith("/api/settings/wake-word/activations")) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ ok: true, count: 0, activations: [] }),
        });
      }
      if (url === "/api/settings/wake-word" && method === "PUT") {
        return Promise.resolve({
          ok: true,
          json: () =>
            Promise.resolve({
              ok: true,
              phrase: "Jonas",
              engine: "auto",
              resolved_engine: "stt_match",
              degraded: true,
              wake_available: true,
              message:
                "Custom phrase 'Jonas' is on the local-Whisper transcript match — this is UNRELIABLE for a hard name.",
              persisted: true,
              restart_required: true,
            }),
        });
      }
      if (url === "/api/settings/wake-word/download-model" && method === "POST") {
        return Promise.resolve({
          ok: true,
          json: () =>
            Promise.resolve({
              ok: true,
              present: true,
              message: "Wake model ready.",
            }),
        });
      }
      return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SettingsView sections={["wake-word"]} />);

    await waitFor(() => screen.getByText("Wake Word"));

    const input = screen.getByPlaceholderText("e.g. Jonas") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "Jonas" } });

    const saveButton = screen.getByRole("button", { name: "Save wake word" });
    fireEvent.click(saveButton);

    const downloadButton = await screen.findByRole("button", {
      name: "Download wake model",
    });
    expect(downloadButton).toBeDefined();

    fireEvent.click(downloadButton);

    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.url === "/api/settings/wake-word/download-model" &&
            c.method === "POST",
        ),
      ).toBe(true);
    });
  });

  it("alerts and disables activation when bundled Dodaios model is unavailable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url.startsWith("/api/settings/wake-word/activations")) {
          return Promise.resolve({
            ok: true,
            json: () => Promise.resolve({ ok: true, count: 0, activations: [] }),
          });
        }
        return Promise.resolve({
          ok: true,
          json: () =>
            Promise.resolve(
              makeWakeWordGET("Dodaios", { engine: "dodaios", wake_available: false }),
            ),
        });
      }),
    );

    render(<SettingsView sections={["wake-word"]} />);
    expect((await screen.findByRole("alert")).textContent).toContain("Dodaios");
    expect(screen.getByRole("switch").hasAttribute("disabled")).toBe(true);
  });
});
