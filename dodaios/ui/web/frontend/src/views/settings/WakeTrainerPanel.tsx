import { useCallback, useEffect, useState } from "react";
import { HardDrive, Loader2, Mic, RefreshCw, Sparkles, Trash2, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SettingsNote, SettingsRow } from "@/views/settings/SettingsLayout";

interface StorageBucket {
  id: string;
  label: string;
  bytes: number;
  display: string;
  safety: "keep_required" | "keep_recommended" | "optional_delete" | "safe_delete";
  note: string;
}

interface EvalMetrics {
  pos_total: number;
  pos_hits: number;
  recall_pct: number;
  pos_mean: number;
  neg_total: number;
  neg_fp: number;
  fp_pct: number;
}

interface TrainerResult {
  candidate: string;
  sha256: string;
  threshold: number;
  v1_real: EvalMetrics;
  v2_real: EvalMetrics;
  v1_synth: EvalMetrics | null;
  v2_synth: EvalMetrics | null;
  recommend_promote: boolean;
}

interface TrainerStatus {
  ready: boolean;
  has_synth_replay: boolean;
  pos_count: number;
  neg_count: number;
  neg_seconds: number;
  active_model: string;
  active_exists: boolean;
  active_sha256: string;
  backup_v1_exists: boolean;
  job: {
    state: "idle" | "running" | "done" | "error";
    error: string;
    logs: string[];
    result: TrainerResult | null;
  };
  storage: {
    buckets: StorageBucket[];
    total_bytes: number;
    safe_to_delete_bytes: number;
    safe_to_delete_display: string;
    insights: string[];
  };
}

const SAFETY_STYLE: Record<StorageBucket["safety"], { text: string; cls: string }> = {
  keep_required: { text: "Never delete", cls: "text-emerald-400" },
  keep_recommended: { text: "Keep for retraining", cls: "text-sky-400" },
  optional_delete: { text: "Optional delete", cls: "text-amber-400" },
  safe_delete: { text: "Safe to delete", cls: "text-rose-400" },
};

export function WakeTrainerPanel() {
  const [status, setStatus] = useState<TrainerStatus | null>(null);
  const [busy, setBusy] = useState<string>("");
  const [notice, setNotice] = useState<string>("");
  const [error, setError] = useState<string>("");

  const load = useCallback(async () => {
    try {
      const res = await fetch("/api/settings/wake-word/trainer/status");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as TrainerStatus;
      setStatus(data);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Poll while a fine-tuning job is actively running.
  useEffect(() => {
    if (status?.job?.state !== "running") return;
    const id = window.setInterval(() => void load(), 2000);
    return () => window.clearInterval(id);
  }, [status?.job?.state, load]);

  async function record(kind: "pos" | "neg", seconds: number) {
    setBusy(kind);
    setError("");
    setNotice(
      kind === "pos"
        ? `Recording ${seconds}s — say "Hey Inaya" now…`
        : `Recording ${seconds}s of background speech / noise…`,
    );
    try {
      const res = await fetch("/api/settings/wake-word/trainer/record", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind, seconds }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      setNotice(kind === "pos" ? "Saved voice take." : "Saved 10s negative clip.");
      await load();
    } catch (e) {
      setError((e as Error).message);
      setNotice("");
    } finally {
      setBusy("");
    }
  }

  async function undoLast() {
    setBusy("undo");
    setError("");
    try {
      const res = await fetch("/api/settings/wake-word/trainer/last-pos", { method: "DELETE" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setNotice("Removed last positive take.");
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function startTrain() {
    setBusy("train");
    setError("");
    setNotice("Starting local CPU fine-tune…");
    try {
      const res = await fetch("/api/settings/wake-word/trainer/train", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ epochs: 12, threshold: 0.8 }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      await load();
    } catch (e) {
      setError((e as Error).message);
      setNotice("");
    } finally {
      setBusy("");
    }
  }

  async function promote(candidatePath: string) {
    setBusy("promote");
    setError("");
    try {
      const res = await fetch("/api/settings/wake-word/trainer/promote", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ candidate_path: candidatePath }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      setNotice("Promoted! Restart Dodaios to activate the updated wake model.");
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function runCleanup(scope: "temp" | "old_backups" | "synth_cache") {
    setBusy(`clean_${scope}`);
    setError("");
    try {
      const res = await fetch("/api/settings/wake-word/trainer/cleanup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scope }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      setNotice(`Cleaned ${data.removed_files} file(s), freed ${data.freed_display}.`);
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  const jobRunning = status?.job?.state === "running";
  const result = status?.job?.result ?? null;
  const anyBusy = Boolean(busy) || jobRunning;

  return (
    <div className="mt-4 space-y-3 border-t border-border/60 pt-4">
      <SettingsRow
        title="Voice Trainer & Storage"
        description="Fine-tune your custom .npz wake model on real clips and keep training disk usage clean."
      >
        <Button size="sm" variant="outline" onClick={() => void load()} disabled={anyBusy}>
          <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
          Refresh
        </Button>
      </SettingsRow>

      {error && (
        <SettingsNote>
          <p className="text-destructive">{error}</p>
        </SettingsNote>
      )}
      {notice && (
        <SettingsNote>
          <p className="text-muted-foreground">{notice}</p>
        </SettingsNote>
      )}

      {status && status.job && status.storage && (
        <>
          <div className="rounded-lg border border-border/60 bg-muted/20 p-3 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-medium text-foreground">
                Samples: {status.pos_count} positive takes · {status.neg_seconds}s negative ({status.neg_count} clips)
              </span>
              <span className="font-mono text-muted-foreground">
                Active: {status.active_exists ? status.active_sha256 : "none"}
                {status.backup_v1_exists ? " (v1 backup safe)" : ""}
              </span>
            </div>

            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => void record("pos", 2)} disabled={anyBusy}>
                {busy === "pos" ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Mic className="mr-1.5 h-3.5 w-3.5" />}
                Record Take (2s)
              </Button>
              <Button size="sm" variant="outline" onClick={() => void record("neg", 10)} disabled={anyBusy}>
                {busy === "neg" ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Mic className="mr-1.5 h-3.5 w-3.5" />}
                Record Background (10s)
              </Button>
              <Button size="sm" variant="ghost" onClick={() => void undoLast()} disabled={anyBusy || status.pos_count === 0}>
                <Undo2 className="mr-1.5 h-3.5 w-3.5" />
                Undo Last
              </Button>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => void startTrain()}
                disabled={anyBusy || !status.ready || status.pos_count < 6}
              >
                {jobRunning ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Sparkles className="mr-1.5 h-3.5 w-3.5" />}
                {jobRunning ? "Training…" : "Fine-Tune & Compare"}
              </Button>
            </div>

            {status.job.state === "running" && status.job.logs.length > 0 && (
              <pre className="max-h-24 overflow-auto rounded bg-background/60 p-2 font-mono text-[11px] text-muted-foreground">
                {status.job.logs.slice(-5).join("\n")}
              </pre>
            )}
            {status.job.state === "error" && status.job.error && (
              <p className="text-xs text-destructive">{status.job.error}</p>
            )}

            {result && (
              <div className="space-y-1.5 rounded border border-border/60 bg-background/50 p-2.5 text-xs">
                <p className={result.recommend_promote ? "font-medium text-emerald-400" : "font-medium text-amber-400"}>
                  {result.recommend_promote ? "Recommend promote" : "Review before promoting"} — {result.candidate.split("/").pop()}
                </p>
                <p className="font-mono text-[11px] text-muted-foreground">
                  Real held-out: v1 {result.v1_real.recall_pct}% (FP {result.v1_real.neg_fp}/{result.v1_real.neg_total}) → v2 {result.v2_real.recall_pct}% (mean {result.v2_real.pos_mean}, FP {result.v2_real.neg_fp}/{result.v2_real.neg_total})
                </p>
                {result.v1_synth && result.v2_synth && (
                  <p className="font-mono text-[11px] text-muted-foreground">
                    Synthetic test: v1 {result.v1_synth.recall_pct}% / FP {result.v1_synth.fp_pct}% → v2 {result.v2_synth.recall_pct}% / FP {result.v2_synth.fp_pct}%
                  </p>
                )}
                <Button size="sm" onClick={() => void promote(result.candidate)} disabled={anyBusy}>
                  Promote Candidate
                </Button>
              </div>
            )}
          </div>

          <div className="rounded-lg border border-border/60 bg-muted/20 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="flex items-center gap-1.5 font-medium text-foreground">
                <HardDrive className="h-3.5 w-3.5" />
                Training Storage &amp; Cleanup Insights
              </span>
              <span className="text-muted-foreground">
                Safe to clean now: {status.storage.safe_to_delete_display}
              </span>
            </div>

            <div className="space-y-1 text-xs">
              {status.storage.buckets.map((b) => {
                const badge = SAFETY_STYLE[b.safety];
                return (
                  <div key={b.id} className="flex flex-wrap items-baseline justify-between gap-2 border-b border-border/30 py-1 last:border-b-0">
                    <div>
                      <span className="text-foreground">{b.label}</span>{" "}
                      <span className={badge.cls}>({badge.text})</span>
                      <p className="text-[11px] text-muted-foreground">{b.note}</p>
                    </div>
                    <span className="font-mono text-[11px] text-foreground">{b.display}</span>
                  </div>
                );
              })}
            </div>

            {status.storage.insights.length > 0 && (
              <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-muted-foreground">
                {status.storage.insights.map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ul>
            )}

            <div className="flex flex-wrap gap-2 pt-1">
              <Button size="sm" variant="outline" onClick={() => void runCleanup("temp")} disabled={anyBusy}>
                <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                Clean Temp
              </Button>
              <Button size="sm" variant="outline" onClick={() => void runCleanup("old_backups")} disabled={anyBusy}>
                <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                Prune Old Versions
              </Button>
              <Button size="sm" variant="ghost" onClick={() => void runCleanup("synth_cache")} disabled={anyBusy || !status.has_synth_replay}>
                Clear Synthetic Cache
              </Button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
