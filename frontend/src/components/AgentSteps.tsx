"use client";

// One agent run, step by step: what it looked up and what each lookup found, the
// corrections its validators forced, then its answer — the audit trail behind an
// explanation, an answer, or an AI-suggested link. Fetched on demand; the request
// is aborted when the view closes or switches run.

import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { stepLabel } from "@/lib/agents";
import type { AgentRun } from "@/lib/types";

interface Props {
  runId: string;
  onClose?: () => void;
}

export default function AgentSteps({ runId, onClose }: Props) {
  const [run, setRun] = useState<AgentRun | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setRun(null);
    setError(null);
    api
      .agentRun(runId, controller.signal)
      .then(setRun)
      .catch((e) => {
        if (!controller.signal.aborted) setError(String(e));
      });
    return () => controller.abort();
  }, [runId]);

  return (
    <div className="rounded border border-edge bg-surface-1 px-3 py-2 text-xs">
      <div className="flex items-center gap-2">
        <h6 className="font-medium text-ink">How this was written</h6>
        {run && (
          <span className="text-ink-dim">
            {run.status === "offline" ? "without AI" : run.model}
            {run.status === "failed" && <span className="text-fail"> (failed)</span>}
          </span>
        )}
        {onClose && (
          <button
            onClick={onClose}
            aria-label="Hide the steps"
            className="ml-auto rounded px-1.5 text-ink-dim hover:bg-surface-2 hover:text-ink"
          >
            ×
          </button>
        )}
      </div>
      {error && <p className="mt-1 text-fail">Couldn&apos;t load the steps: {error}</p>}
      {!run && !error && <p className="mt-1 text-ink-dim">Loading the steps…</p>}
      {run && (
        <>
          <ol className="mt-1.5 list-decimal space-y-1 pl-5 marker:text-ink-dim/70">
            {run.steps.map((step, i) => (
              <li key={i} className={step.kind === "retry" ? "text-review" : "text-ink-dim"}>
                <span className={step.kind === "answer" ? "text-ink" : undefined}>{stepLabel(step)}</span>
              </li>
            ))}
          </ol>
          {run.requests > 0 && (
            <p className="mt-1.5 text-[11px] text-ink-dim/70 tabular-nums">
              {run.requests} model {run.requests === 1 ? "request" : "requests"},{" "}
              {run.input_tokens.toLocaleString()} tokens in, {run.output_tokens.toLocaleString()} out
            </p>
          )}
        </>
      )}
    </div>
  );
}
