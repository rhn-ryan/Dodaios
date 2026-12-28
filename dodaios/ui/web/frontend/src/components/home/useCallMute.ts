import { useCallback, useEffect } from "react";
import { create } from "zustand";

import { useT } from "@/i18n";
import { useEventStore } from "@/store/events";

/**
 * Whether the running call's microphone is off, shared by every control
 * that shows it (the composer's switch, the call window's status line).
 * `seq` orders reads and flips so an earlier answer never overwrites a
 * newer toggle made during rapid mute/unmute clicks.
 */
const useMuteStore = create<{ muted: boolean; seq: number }>(() => ({ muted: false, seq: 0 }));
let pendingToggle: Promise<void> = Promise.resolve();

/**
 * The running call's microphone switch (GET/POST /api/voice/mic-mute).
 * Read when a call starts, flipped by the person. Off a call nothing shows
 * it, and the next call reads it again.
 */
export function useCallMute(live: boolean): { muted: boolean; toggleMute: () => void } {
  const t = useT();
  const pushToast = useEventStore((s) => s.pushToast);
  const muted = useMuteStore((s) => s.muted);

  useEffect(() => {
    if (!live) return;
    const readSeq = useMuteStore.getState().seq;
    let alive = true;
    void fetch("/api/voice/mic-mute")
      .then((r) => (r.ok ? r.json() : null))
      .then(
        (body: { muted?: boolean } | null) => {
          if (alive && useMuteStore.getState().seq === readSeq && typeof body?.muted === "boolean") {
            useMuteStore.setState({ muted: body.muted });
          }
        },
        () => undefined,
      );
    return () => {
      alive = false;
    };
  }, [live]);

  const toggleMute = useCallback(() => {
    const seq = useMuteStore.getState().seq + 1;
    useMuteStore.setState({ seq });
    pendingToggle = pendingToggle.then(async () => {
      try {
        const r = await fetch("/api/voice/mic-mute", { method: "POST" });
        if (!r.ok) throw new Error(String(r.status));
        const body = (await r.json()) as { muted?: boolean };
        if (typeof body?.muted === "boolean" && useMuteStore.getState().seq === seq) {
          useMuteStore.setState({ muted: body.muted });
        }
      } catch {
        pushToast("error", t("home.call.mute_failed"));
      }
    });
  }, [pushToast, t]);

  return { muted, toggleMute };
}
