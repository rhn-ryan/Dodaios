import { describe, expect, it } from "vitest";

import type { CuratedModel } from "@/lib/agentChatApi";
import { modelUnavailable, modelUsable } from "@/lib/modelAvailability";

const model = (patch: Partial<CuratedModel>): CuratedModel => ({ id: "m", label: "M", ...patch });

describe("modelAvailability", () => {
  it("reads FreeLLMApi's execution status, not just available", () => {
    // A configured key is not enough: every route can be cooling down.
    expect(modelUnavailable(model({ available: true, execution_status: "exhausted" }))).toBe("exhausted");
    expect(modelUnavailable(model({ available: false, execution_status: "needsKey" }))).toBe("needs_key");
    expect(modelUsable(model({ available: true, execution_status: "ready" }))).toBe(true);
  });

  it("treats unknown availability as usable", () => {
    // Every non-FreeLLMApi provider, and FreeLLMApi's aliases (auto/fusion),
    // leave the fields unset — they must never be hidden by the filter.
    expect(modelUnavailable(model({}))).toBeNull();
    expect(modelUsable(model({}))).toBe(true);
    expect(modelUnavailable(model({ available: null, execution_status: null }))).toBeNull();
  });
});
