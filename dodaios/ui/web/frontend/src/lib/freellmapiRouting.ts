import type { CuratedModel } from "@/lib/agentChatApi";

/**
 * FreeLLMApi's named fallback chains, offered as per-chat routing modes.
 *
 * The router documents them in its Fallback chains page: a chain is callable as
 * ``auto:<name>`` in ``/v1/models``, so picking one is a normal model pick — it
 * applies to this chat only and never rewrites the router's global strategy.
 * The names below are the chains that ship with the router (the same four
 * strategy presets plus the cheapest chain); a chain that does not exist is
 * rejected by the router with a clear "Profile '<name>' not found" error.
 */
const CHAINS: { id: string; labelKey: string }[] = [
  { id: "auto:fastest", labelKey: "agent_chat.freellmapi_fastest" },
  { id: "auto:smartest", labelKey: "agent_chat.freellmapi_smartest" },
  { id: "auto:balanced", labelKey: "agent_chat.freellmapi_balanced" },
  { id: "auto:reliable", labelKey: "agent_chat.freellmapi_reliable" },
  { id: "auto:cheapest", labelKey: "agent_chat.freellmapi_cheapest" },
];

/** The chain rows, plus the active chain as plain ``auto``, in a stable order. */
export function freellmapiRoutingModels(t: (key: string) => string): CuratedModel[] {
  const note = t("agent_chat.freellmapi_chain_note");
  return [
    { id: "auto", label: t("agent_chat.freellmapi_auto"), note: t("agent_chat.freellmapi_auto_note") },
    ...CHAINS.map((chain) => ({ id: chain.id, label: t(chain.labelKey), note })),
  ];
}

/** True for the ids this module owns, so the live catalog does not duplicate them. */
export function isFreellmapiRoutingId(id: string): boolean {
  return id === "auto" || id.startsWith("auto:");
}
