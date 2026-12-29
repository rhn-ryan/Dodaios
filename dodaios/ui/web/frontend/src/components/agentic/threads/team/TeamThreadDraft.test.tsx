import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import type { IdeProject } from "@/lib/agenticIdeApi";
import { TeamThreadDraft } from "./TeamThreadDraft";

vi.mock("@/i18n", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/i18n")>()),
  useT: () => (key: string) => key,
  fill: (template: string, vars: Record<string, unknown>) => `${template} ${JSON.stringify(vars)}`,
}));

// Plain stand-ins for the pickers, so a test can pick an option by its words.
vi.mock("@/components/ui/select", () => ({
  BrandedSelect: ({ options, onValueChange, testId, value, disabled }: {
    options: { value: string; label: string; badge?: string }[]; onValueChange: (value: string) => void; testId: string; value: string; disabled?: boolean;
  }) => <div data-testid={testId} data-value={value} data-disabled={disabled ? "true" : "false"}>
    {options.map((option) => <button key={option.value} type="button" onClick={() => onValueChange(option.value)}>{option.label}{option.badge ? ` ${option.badge}` : ""}</button>)}
  </div>,
}));
vi.mock("@/components/ui/combobox", () => ({
  Combobox: ({ groups, onChange, testId, value, fallbackLabel }: {
    groups: { id: string; label?: string; options: { value: string; label: string; hint?: string }[] }[];
    onChange: (value: string) => void; testId: string; value: string; fallbackLabel?: string;
  }) => <div data-testid={testId} data-value={value} data-label={fallbackLabel}>
    {groups.map((group) => <div key={group.id} data-testid={`${testId}-group-${group.id}`}>
      {group.options.map((option) => <button key={option.value} type="button" onClick={() => onChange(option.value)}>
        {option.label}{option.hint ? ` (${option.hint})` : ""}
      </button>)}
    </div>)}
  </div>,
}));

const project: IdeProject = { id: "p1", name: "shop", path: "/work/shop" } as IdeProject;

const SEATS = {
  seats: [
    {
      provider: "claude-api", label: "Claude", family: "claude", runner: "claude-cli", agent: "claude", model: "", ready: true, local: false,
      models: ["claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5"],
      model_options: [
        { id: "claude-opus-5-5", label: "Claude Opus 5.5", efforts: [], default_effort: "xhigh" },
        { id: "claude-fable-5-2", label: "Claude Fable 5.2", efforts: [], default_effort: "medium" },
        { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", efforts: ["low", "medium"], default_effort: "medium" },
      ],
      efforts: ["low", "medium", "high", "xhigh"],
      default_effort: "high",
    },
    {
      provider: "openai-codex", label: "Codex", family: "openai", runner: "codex-cli", agent: "codex", model: "", ready: true, local: false,
      models: [], model_options: [], efforts: [],
    },
    {
      provider: "gemini", label: "Gemini", family: "gemini", runner: "api", agent: "", model: "", ready: true, local: false,
      models: [], model_options: [], efforts: [],
    },
    {
      provider: "grok-build", label: "Grok", family: "xai", runner: "grok-cli", agent: "grok-build", model: "", ready: false, local: false,
      models: [], model_options: [], efforts: [],
    },
  ],
  default: [{ provider: "claude-api", model: "" }, { provider: "openai-codex", model: "" }],
  min_members: 2,
  max_members: 8,
};

const SEATS_WITH_FREEBUFF = {
  seats: [
    {
      provider: "claude-api", label: "Claude", family: "claude", runner: "claude-cli", agent: "claude", model: "", ready: true, local: false,
      models: ["claude-opus-5-5", "claude-sonnet-5-5"],
      model_options: [
        { id: "claude-opus-5-5", label: "Claude Opus 5.5", efforts: [] },
        { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", efforts: ["low", "medium"] },
      ],
      efforts: ["low", "medium", "high"],
    },
    {
      provider: "freebuff", label: "Freebuff", family: "freebuff", runner: "freebuff-cli", agent: "freebuff", model: "", ready: true, local: false,
      models: ["deepseek-v4.1-flash-efficient", "beam-1.0", "deepseek-v4.1-flash"],
      model_options: [
        { id: "deepseek-v4.1-flash-efficient", label: "DeepSeek V4.1 Flash Efficient • low", efforts: [], tier: "session-limited", note: "STANDARD · 1x usage (5 hrs/day), Promotional, Recommended" },
        { id: "beam-1.0", label: "Beam 1.0 • high", efforts: [], tier: "session-limited", note: "STANDARD · 3x usage (5 hrs/day), Reflection, coding, New" },
        { id: "deepseek-v4.1-flash", label: "DeepSeek V4.1 Flash • high", efforts: [], tier: "unlimited", note: "UNLIMITED · Free, no session limits" },
      ],
      efforts: [],
    },
    {
      provider: "gemini", label: "Gemini", family: "gemini", runner: "api", agent: "", model: "", ready: true, local: false,
      models: [], model_options: [], efforts: [],
    },
  ],
  default: [{ provider: "claude-api", model: "" }, { provider: "freebuff", model: "" }],
  min_members: 2,
  max_members: 8,
};

const SEATS_WITH_FREEBUFF_UNAVAILABLE = {
  seats: [
    {
      provider: "claude-api", label: "Claude", family: "claude", runner: "claude-cli", agent: "claude", model: "", ready: true, local: false,
      models: ["claude-opus-5-5", "claude-sonnet-5-5"],
      model_options: [
        { id: "claude-opus-5-5", label: "Claude Opus 5.5", efforts: [] },
        { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", efforts: ["low", "medium"] },
      ],
      efforts: ["low", "medium", "high"],
    },
    {
      provider: "freebuff", label: "Freebuff", family: "freebuff", runner: "freebuff-cli", agent: "freebuff", model: "", ready: false, local: false,
      models: ["deepseek-v4.1-flash-efficient"],
      model_options: [
        { id: "deepseek-v4.1-flash-efficient", label: "DeepSeek V4.1 Flash Efficient • low", efforts: [], tier: "session-limited", note: "STANDARD · 1x usage (5 hrs/day)" },
      ],
      efforts: [],
    },
    {
      provider: "gemini", label: "Gemini", family: "gemini", runner: "api", agent: "", model: "", ready: true, local: false,
      models: [], model_options: [], efforts: [],
    },
  ],
  default: [{ provider: "claude-api", model: "" }],
  min_members: 2,
  max_members: 8,
};

const SEATS_WITH_FREEBUFF_WAITING = {
  seats: [
    {
      provider: "claude-api", label: "Claude", family: "claude", runner: "claude-cli", agent: "claude", model: "", ready: true, local: false,
      models: ["claude-opus-5-5", "claude-sonnet-5-5"],
      model_options: [
        { id: "claude-opus-5-5", label: "Claude Opus 5.5", efforts: [] },
        { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", efforts: ["low", "medium"] },
      ],
      efforts: ["low", "medium", "high"],
    },
    {
      provider: "freebuff", label: "Freebuff", family: "freebuff", runner: "freebuff-cli", agent: "freebuff", model: "", ready: true, local: false,
      models: ["deepseek-v4.1-flash-efficient"],
      model_options: [
        { id: "deepseek-v4.1-flash-efficient", label: "DeepSeek V4.1 Flash Efficient • low", efforts: [], tier: "session-limited", note: "STANDARD · 1x usage (5 hrs/day)" },
      ],
      efforts: [],
    },
    {
      provider: "gemini", label: "Gemini", family: "gemini", runner: "api", agent: "", model: "", ready: true, local: false,
      models: [], model_options: [], efforts: [],
    },
  ],
  default: [{ provider: "claude-api", model: "" }, { provider: "freebuff", model: "" }],
  min_members: 2,
  max_members: 8,
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount() {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(init.body as string) : undefined });
    if (url.endsWith("/seats")) return { ok: true, json: async () => SEATS };
    return { ok: true, json: async () => ({ team_id: "t9", members: [], entries: [] }) };
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><TeamThreadDraft project={project} /></QueryClientProvider>);
  return calls;
}

const pick = (testId: string, words: string) => fireEvent.click(within(screen.getByTestId(testId)).getByText(words, { exact: false }));
const posted = (calls: ReturnType<typeof mount>) => calls.find((call) => call.method === "POST")?.body;

it("lets the person set each member's seat, model and effort", async () => {
  const calls = mount();
  await screen.findByTestId("team-draft-member-1");

  // Every row says what it is set to; the model starts on the seat's strongest model,
  // and the effort starts on that model's concrete default (never generic "Default effort").
  expect(screen.getByTestId("team-draft-select-0").dataset.value).toBe("claude-api");
  expect(screen.getByTestId("team-draft-model-0").dataset.value).toBe("claude-fable-5-2");
  expect(screen.getByTestId("team-draft-effort-0").dataset.value).toBe("medium");
  expect(within(screen.getByTestId("team-draft-effort-0")).queryByText("team_threads.draft.effort_default")).toBeNull();
  // A seat without a model list keeps its default and offers no effort.
  expect(screen.getByTestId("team-draft-model-1").dataset.disabled).toBe("true");
  expect(screen.queryByTestId("team-draft-effort-1")).toBeNull();
  // Coding agents and key providers are listed apart; a seat that is not ready is not offered.
  expect(screen.getByTestId("team-draft-select-0-group-agents").textContent).toBe("ClaudeCodex");
  expect(screen.getByTestId("team-draft-select-0-group-providers").textContent).toBe("Gemini");

  pick("team-draft-model-0", "Claude Opus 5.5");
  pick("team-draft-effort-0", "agent_chat.effort_high");
  // The second member becomes a provider reached with a key.
  pick("team-draft-select-1", "Gemini");
  expect(screen.getByTestId("team-draft-select-1").dataset.value).toBe("gemini");

  fireEvent.change(screen.getByTestId("team-draft-task"), { target: { value: "Add a retry" } });
  fireEvent.click(screen.getByTestId("team-draft-start"));
  await waitFor(() => expect(posted(calls)).toEqual({
    task: "Add a retry",
    cwd: "/work/shop",
    seats: [
      { provider: "claude-api", model: "claude-opus-5-5", effort: "high" },
      { provider: "gemini", model: "" },
    ],
  }));
});

it("asks which seat joins, and the same seat may join twice on another model", async () => {
  const calls = mount();
  await screen.findByTestId("team-draft-member-1");

  // Nothing joins until the person picks it.
  expect(screen.queryByTestId("team-draft-member-2")).toBeNull();
  expect(screen.getByTestId("team-draft-add").dataset.label).toBe("team_threads.draft.add");
  // The picker says how often a seat already sits in the team.
  expect(within(screen.getByTestId("team-draft-add")).getByText(/Claude \(team_threads\.draft\.in_team \{"count":1\}\)/)).toBeTruthy();
  pick("team-draft-add", "Claude");
  expect(screen.getByTestId("team-draft-select-2").dataset.value).toBe("claude-api");
  pick("team-draft-model-2", "Claude Sonnet 5.5");
  // The new model's own levels and default apply.
  expect(within(screen.getByTestId("team-draft-effort-2")).queryByText("agent_chat.effort_high")).toBeNull();
  expect(screen.getByTestId("team-draft-effort-2").dataset.value).toBe("medium");
  pick("team-draft-effort-2", "agent_chat.effort_medium");
  pick("team-draft-model-0", "Claude Opus 5.5");

  fireEvent.change(screen.getByTestId("team-draft-task"), { target: { value: "Add a retry" } });
  fireEvent.click(screen.getByTestId("team-draft-start"));
  await waitFor(() => expect(posted(calls)).toEqual({
    task: "Add a retry",
    cwd: "/work/shop",
    seats: [
      { provider: "claude-api", model: "claude-opus-5-5", effort: "xhigh" },
      { provider: "openai-codex", model: "" },
      { provider: "claude-api", model: "claude-sonnet-5-5", effort: "medium" },
    ],
  }));
});

it("updates default effort when switching models and drops unsupported overrides", async () => {
  mount();
  await screen.findByTestId("team-draft-member-1");

  // Starts on Fable 5.2's default (medium); switching to Opus 5.5 switches to its default (xhigh).
  expect(screen.getByTestId("team-draft-effort-0").dataset.value).toBe("medium");
  pick("team-draft-model-0", "Claude Opus 5.5");
  expect(screen.getByTestId("team-draft-effort-0").dataset.value).toBe("xhigh");

  // An explicit override that the next model does not offer falls back to the next model's default.
  pick("team-draft-effort-0", "agent_chat.effort_high");
  expect(screen.getByTestId("team-draft-effort-0").dataset.value).toBe("high");
  pick("team-draft-model-0", "Claude Sonnet 5.5");
  expect(screen.getByTestId("team-draft-effort-0").dataset.value).toBe("medium");
});

it("grows into a swarm of up to eight members and says what that costs", async () => {
  mount();
  await screen.findByTestId("team-draft-member-1");
  expect(screen.getByText("team_threads.draft.bounds")).toBeTruthy();
  expect(screen.queryByTestId("team-draft-swarm")).toBeNull();

  for (let count = 3; count <= 8; count += 1) pick("team-draft-add", count % 2 ? "Codex" : "Gemini");
  expect(screen.getByTestId("team-draft-member-7")).toBeTruthy();
  expect(screen.getByTestId("team-draft-count").textContent).toContain('{"count":8,"max":8}');
  // Full: no picker, and the bound the server uses for eight.
  expect(screen.queryByTestId("team-draft-add")).toBeNull();
  expect(screen.getByTestId("team-draft-full")).toBeTruthy();
  expect(screen.getByTestId("team-draft-swarm")).toBeTruthy();
  expect(screen.getByText("team_threads.draft.bounds")).toBeTruthy();

  // Planner and builder: the first two by position, six reviewers.
  fireEvent.click(screen.getByTestId("team-draft-mode-planner_builder"));
  expect([0, 1, 2, 7].map((index) => screen.getByTestId(`team-draft-role-${index}`).dataset.value))
    .toEqual(["planner", "builder", "reviewer", "reviewer"]);

  // A member leaves; the team can grow again.
  fireEvent.click(screen.getByTestId("team-draft-remove-7"));
  expect(screen.queryByTestId("team-draft-member-7")).toBeNull();
  expect(screen.getByTestId("team-draft-add")).toBeTruthy();
});

describe("Freebuff seat in team thread draft", () => {
  function mountWithSeats(seats: Record<string, unknown>) {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/seats")) return { ok: true, json: async () => seats };
      return { ok: true, json: async () => ({ team_id: "t9", members: [], entries: [] }) };
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><TeamThreadDraft project={project} /></QueryClientProvider>);
  }

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("shows Freebuff in the agents group when installed", async () => {
    mountWithSeats(SEATS_WITH_FREEBUFF);
    await screen.findByTestId("team-draft-member-1");

    // Freebuff should appear in the agents group
    expect(screen.getByTestId("team-draft-select-0-group-agents").textContent).toContain("Freebuff");
    expect(screen.getByTestId("team-draft-select-1").dataset.value).toBe("freebuff");
  });

  it("shows tier badges (Unlimited/Session-limited) in Freebuff model dropdown options", async () => {
    mountWithSeats(SEATS_WITH_FREEBUFF);
    await screen.findByTestId("team-draft-member-1");

    // Open the model dropdown for Freebuff (member 1)
    fireEvent.click(screen.getByTestId("team-draft-model-1"));
    
    // The BrandedSelect mock renders options as buttons in a div with testId
    // Find all option buttons and check their text content for tier badges
    const optionButtons = screen.getAllByRole("button", { name: /DeepSeek|Beam/ });
    const optionTexts = optionButtons.map(btn => btn.textContent || "");
    
    // Check that tier badges appear in the option labels
    const hasUnlimited = optionTexts.some(text => text.includes("Unlimited"));
    const hasSessionLimited = optionTexts.some(text => text.includes("Session-limited"));
    expect(hasUnlimited).toBe(true);
    expect(hasSessionLimited).toBe(true);
  });

  it("shows Freebuff as unavailable when not installed (not in default team)", async () => {
    mountWithSeats(SEATS_WITH_FREEBUFF_UNAVAILABLE);
    
    // With Freebuff not ready, the default team should only have Claude
    await screen.findByTestId("team-draft-member-0");
    expect(screen.queryByTestId("team-draft-member-1")).toBeNull();
    
    // Freebuff should not appear in the picker when not ready
    expect(screen.getByTestId("team-draft-select-0-group-agents").textContent).not.toContain("Freebuff");
    expect(screen.getByTestId("team-draft-select-0-group-providers").textContent).not.toContain("Freebuff");
  });

  it("shows Freebuff seat available for selection when installed", async () => {
    mountWithSeats(SEATS_WITH_FREEBUFF_WAITING);
    await screen.findByTestId("team-draft-member-1");

    // The member should be in the team (Freebuff is ready)
    expect(screen.getByTestId("team-draft-select-1").dataset.value).toBe("freebuff");
    
    // Verify the model dropdown shows Freebuff models
    fireEvent.click(screen.getByTestId("team-draft-model-1"));
    const optionButtons = screen.getAllByRole("button", { name: /DeepSeek/ });
    expect(optionButtons.length).toBeGreaterThan(0);
  });

  it("shows tier badges in model dropdown for Freebuff session-limited and unlimited models", async () => {
    mountWithSeats(SEATS_WITH_FREEBUFF);
    await screen.findByTestId("team-draft-member-1");

    // Open the model dropdown for Freebuff
    fireEvent.click(screen.getByTestId("team-draft-model-1"));
    
    // Get all option buttons and check their text content
    const optionButtons = screen.getAllByRole("button", { name: /DeepSeek|Beam/ });
    const optionTexts = optionButtons.map(btn => btn.textContent || "");
    
    // Verify both tier badges appear in option labels
    const hasUnlimited = optionTexts.some(text => text.includes("Unlimited"));
    const hasSessionLimited = optionTexts.some(text => text.includes("Session-limited"));
    expect(hasUnlimited).toBe(true);
    expect(hasSessionLimited).toBe(true);
    
    // Verify specific models appear
    const hasEfficient = optionTexts.some(text => text.includes("DeepSeek V4.1 Flash Efficient"));
    const hasBeam = optionTexts.some(text => text.includes("Beam 1.0"));
    const hasFlash = optionTexts.some(text => text.includes("DeepSeek V4.1 Flash"));
    expect(hasEfficient).toBe(true);
    expect(hasBeam).toBe(true);
    expect(hasFlash).toBe(true);
  });
});
