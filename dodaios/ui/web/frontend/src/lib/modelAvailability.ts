import type { CuratedModel } from "@/lib/agentChatApi";

/**
 * Why a model cannot answer right now, when the provider says so.
 *
 * FreeLLMApi is the only provider that reports this per model: its
 * ``/v1/models`` carries ``execution_status`` — ``ready``, ``exhausted`` (every
 * route for the model is on a cooldown) or ``needsKey``. ``available`` alone is
 * not enough: a model with a configured key can still be exhausted, and that is
 * exactly the row that used to fail with a 503. Every other provider leaves the
 * fields unset, which means "unknown" and must never hide a row.
 */
export type ModelUnavailable = "exhausted" | "needs_key";

export function modelUnavailable(model: CuratedModel): ModelUnavailable | null {
  if (model.execution_status === "exhausted") return "exhausted";
  if (model.execution_status === "needsKey" || model.available === false) return "needs_key";
  return null;
}

/** Whether the model can answer now. Unknown availability counts as usable. */
export function modelUsable(model: CuratedModel): boolean {
  return modelUnavailable(model) === null;
}
