"use client";

// "Explain" for the selected asset: why it got its verdicts and what to check on the
// drawing, every sentence with chips for the nodes it rests on (each jumps there).
// Written by the explainer agent, or without AI by the offline composer — the credit
// line says which, and the steps behind it open on demand. Runs only when asked (an
// agent call costs money); the request is aborted if the asset changes.

import { useEffect, useRef, useState } from "react";

import AgentSteps from "@/components/AgentSteps";
import { api } from "@/lib/api";
import { otherCites, runCredit } from "@/lib/agents";
import { nodeKindLabel } from "@/lib/links";
import type { CitedPoint, ExplainResult, NodeRef } from "@/lib/types";

interface Props {
  assetId: string;
  onNavigate: (node: NodeRef) => void;
}

function Chips({ cites, onNavigate }: { cites: NodeRef[]; onNavigate: (node: NodeRef) => void }) {
  return (
    <span className="ml-1 inline-flex flex-wrap gap-1 align-baseline">
      {cites.map((node) => (
        <button
          key={node.id}
          onClick={() => onNavigate(node)}
          title={`${nodeKindLabel(node)}: ${node.title}`}
          className="max-w-40 truncate rounded bg-surface-2 px-1.5 py-px text-[10px] text-ink-dim hover:bg-edge hover:text-ink focus:outline-2 focus:outline-accent"
        >
          {node.title || nodeKindLabel(node)}
        </button>
      ))}
    </span>
  );
}

function Points({
  items,
  assetId,
  onNavigate,
}: {
  items: CitedPoint[];
  assetId: string;
  onNavigate: (node: NodeRef) => void;
}) {
  return (
    <ul className="mt-1 space-y-1">
      {items.map((item, i) => (
        <li key={i} className="text-ink-dim">
          <span className="text-ink">{item.text}</span>
          <Chips cites={otherCites(item.cites, assetId)} onNavigate={onNavigate} />
        </li>
      ))}
    </ul>
  );
}

export default function ExplanationCard({ assetId, onNavigate }: Props) {
  const [result, setResult] = useState<ExplainResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showSteps, setShowSteps] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => () => controllerRef.current?.abort(), []);

  function explain(refresh: boolean) {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    setError(null);
    api
      .explainAsset(assetId, refresh, controller.signal)
      .then((data) => {
        setResult(data);
        setShowSteps(false);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(String(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
  }

  if (!result) {
    return (
      <div className="border-b border-edge px-4 py-3">
        <button
          onClick={() => explain(false)}
          disabled={loading}
          className="rounded-lg border border-edge bg-surface-2 px-3 py-1.5 text-xs text-ink hover:bg-edge disabled:cursor-wait disabled:opacity-60 focus:outline-2 focus:outline-accent"
        >
          {loading ? "Explaining…" : "Explain these verdicts"}
        </button>
        {error && <p className="mt-2 text-xs text-fail">Couldn&apos;t explain this asset: {error}</p>}
      </div>
    );
  }

  const { explanation } = result;
  return (
    <div className="border-b border-edge px-4 pt-3 pb-4 text-xs">
      <h4 className="text-sm font-semibold text-ink">Why</h4>
      <p className="mt-1 text-sm text-ink">{explanation.summary}</p>
      {explanation.points.length > 0 && (
        <Points items={explanation.points} assetId={assetId} onNavigate={onNavigate} />
      )}
      {explanation.checks.length > 0 && (
        <section className="mt-3">
          <h5 className="text-xs font-medium text-ink-dim">Check on the drawing</h5>
          <Points items={explanation.checks} assetId={assetId} onNavigate={onNavigate} />
        </section>
      )}
      {result.degraded && (
        <p className="mt-2 rounded border border-review/40 bg-review/10 px-2 py-1 text-review">
          {result.degraded}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-dim">
        <span>{runCredit(result)}</span>
        <button
          onClick={() => setShowSteps((open) => !open)}
          aria-expanded={showSteps}
          className="rounded px-1 hover:bg-surface-2 hover:text-ink"
        >
          {showSteps ? "Hide steps" : "Show steps"}
        </button>
        <button
          onClick={() => explain(true)}
          disabled={loading}
          className="rounded px-1 hover:bg-surface-2 hover:text-ink disabled:cursor-wait disabled:opacity-60"
        >
          {loading ? "Explaining…" : "Explain again"}
        </button>
      </div>
      {showSteps && (
        <div className="mt-2">
          <AgentSteps runId={result.agent_run_id} onClose={() => setShowSteps(false)} />
        </div>
      )}
      {error && <p className="mt-2 text-fail">Couldn&apos;t explain this asset again: {error}</p>}
    </div>
  );
}
