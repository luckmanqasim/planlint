"use client";

// The nodes an agent's sentence rests on, as small chips after it — each jumps to
// its node (an element, a line of drawing text, a schedule row, a clause).

import { nodeKindLabel } from "@/lib/links";
import type { NodeRef } from "@/lib/types";

export default function CiteChips({
  cites,
  onNavigate,
}: {
  cites: NodeRef[];
  onNavigate: (node: NodeRef) => void;
}) {
  if (cites.length === 0) return null;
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
