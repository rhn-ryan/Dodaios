import { describe, expect, it } from "vitest";

import { freellmapiRoutingModels, isFreellmapiRoutingId } from "@/lib/freellmapiRouting";

const t = (key: string) => key;

describe("freellmapiRoutingModels", () => {
  it("offers the named chains as per-chat auto:<name> model ids", () => {
    expect(freellmapiRoutingModels(t).map((model) => model.id)).toEqual([
      "auto",
      "auto:fastest",
      "auto:smartest",
      "auto:balanced",
      "auto:reliable",
      "auto:cheapest",
    ]);
  });

  it("owns only the routing ids, so the live catalog keeps its real models", () => {
    expect(isFreellmapiRoutingId("auto")).toBe(true);
    expect(isFreellmapiRoutingId("auto:fastest")).toBe(true);
    expect(isFreellmapiRoutingId("claude-fable-5.2")).toBe(false);
    expect(isFreellmapiRoutingId("kilo-auto")).toBe(false);
  });
});
