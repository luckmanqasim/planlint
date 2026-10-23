"use client";

// One link in a connections list — what the far end is and how the link was made —
// and the grouped list of them. An AI-suggested link is drawn dashed with its badge
// and the model's stated reason, so a reviewer weighs it rather than trusts it, and
// can open the steps of the agent run that proposed it. Every row jumps to its target.

import { Fragment, useState } from "react";

import AgentSteps from "@/components/AgentSteps";

import {
  familyTextClass,
  isAiLink,
  linkFamily,
  methodLabel,
  nodeKindLabel,
  type ConnectionGroup,
} from "@/lib/links";
import type { LinkEdge, NodeRef } from "@/lib/types";

interface RowProps {
  link: LinkEdge;
  onNavigate: (node: NodeRef) => void;
  /** Spell out the far end's fields — a schedule row's columns. */
  showFields?: boolean;
}

export function LinkRow({ link, onNavigate, showFields }: RowProps) {
  const ai = isAiLink(link);
  const [showSteps, setShowSteps] = useState(false);
  const fields = showFields && link.node.fields ? Object.entries(link.node.fields) : [];
  const runId = ai ? link.agent_run_id : null;
  const row = (
    <button
      onClick={() => onNavigate(link.node)}
      title={`${methodLabel(link.method)}${link.rationale ? `: ${link.rationale}` : ""} (${Math.round(link.confidence * 100)}% confidence)`}
      className={`flex w-full flex-col gap-1 rounded border px-2 py-1.5 text-left text-xs hover:bg-surface-2 focus:outline-2 focus:-outline-offset-2 focus:outline-accent ${
        ai ? "border-dashed border-link/60" : "border-edge bg-surface-2/40"
      }`}
    >
      <span className="flex w-full items-baseline gap-2">
        <span aria-hidden className={`shrink-0 text-[9px] ${familyTextClass(linkFamily(link.kind))}`}>
          ●
        </span>
        <span className="min-w-0 flex-1 truncate text-ink">{link.node.title || "Untitled"}</span>
        <span className="shrink-0 text-ink-dim">{nodeKindLabel(link.node)}</span>
        {ai ? (
          <span className="shrink-0 rounded bg-link/15 px-1 text-[10px] font-medium text-link">
            AI {Math.round(link.confidence * 100)}%
          </span>
        ) : (
          <span className="shrink-0 text-[10px] text-ink-dim/70">{methodLabel(link.method)}</span>
        )}
      </span>
      {fields.length > 0 && (
        <span className="ml-4 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
          {fields.map(([key, value]) => (
            <Fragment key={key}>
              <span className="text-ink-dim">{key}</span>
              <span className="font-mono text-ink">{value}</span>
            </Fragment>
          ))}
        </span>
      )}
      {ai && link.rationale && <span className="ml-4 text-ink-dim">{link.rationale}</span>}
    </button>
  );
  if (!runId) return row;
  return (
    <div className="flex flex-col gap-1">
      {row}
      <button
        onClick={() => setShowSteps((open) => !open)}
        aria-expanded={showSteps}
        className="ml-4 self-start rounded px-1 text-[11px] text-link hover:bg-surface-2"
      >
        {showSteps ? "Hide how the AI found this" : "How the AI found this"}
      </button>
      {showSteps && <AgentSteps runId={runId} onClose={() => setShowSteps(false)} />}
    </div>
  );
}

interface GroupsProps {
  groups: ConnectionGroup[];
  onNavigate: (node: NodeRef) => void;
}

export function LinkGroups({ groups, onNavigate }: GroupsProps) {
  return (
    <>
      {groups.map((group) => (
        <section key={group.key} className="mt-3">
          <h5 className="mb-1 text-xs font-medium text-ink-dim">
            {group.title} ({group.items.length})
          </h5>
          <div className="flex flex-col gap-1">
            {group.items.map((link, i) => (
              <LinkRow
                key={`${link.kind}-${link.direction}-${link.node.id}-${i}`}
                link={link}
                onNavigate={onNavigate}
                showFields={group.key === "defined"}
              />
            ))}
          </div>
        </section>
      ))}
    </>
  );
}
