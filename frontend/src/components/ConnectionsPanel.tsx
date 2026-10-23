"use client";

// Everything the drawing set says about the selected asset, under its inspector:
// where each of its numbers came from (the value the checker used, and every rival
// reading), the schedule row that defines it, the notes that govern it, the text
// around it, the spaces it joins, the drawings that show it (each with why: the
// section that cuts it, the elevation it faces, the callout on it, the detail a
// view calls out), and the code clauses the drawing cites for it. When strong
// sources disagree, a banner says so — that disagreement is why the checker held
// the asset for review.

import type { CodebookView } from "@/components/CodebookModal";
import { LinkGroups } from "@/components/LinkRow";
import { formatMeasure } from "@/lib/assets";
import { drawingTree } from "@/lib/connections";
import {
  evidenceByParameter,
  groupConnections,
  parameterLabel,
  sourceLabel,
  viewKindLabel,
} from "@/lib/links";
import { verdictGlyph } from "@/lib/verdicts";
import type { AssetContext, Evidence, NodeRef } from "@/lib/types";

interface Props {
  context: AssetContext | null;
  error: string | null;
  onNavigate: (node: NodeRef) => void;
  onViewClause?: (view: CodebookView) => void;
}

function EvidenceRow({
  evidence,
  used,
  onNavigate,
}: {
  evidence: Evidence;
  used: boolean;
  onNavigate: (node: NodeRef) => void;
}) {
  const body = (
    <>
      <span className={`font-mono ${used ? "text-ink" : "text-ink-dim"}`}>
        {formatMeasure(evidence.parameter, evidence.value)}
      </span>
      <span className="min-w-0 flex-1 truncate text-ink-dim">
        {sourceLabel(evidence.source)}
        {evidence.node && <span className="text-ink-dim/70"> — {evidence.node.title}</span>}
      </span>
      {!evidence.grounded && <span className="shrink-0 text-review">unverified</span>}
      {used && <span className="shrink-0 text-accent">used</span>}
      <span className="shrink-0 text-[10px] text-ink-dim/70 tabular-nums">
        {Math.round(evidence.confidence * 100)}%
      </span>
    </>
  );
  const rowClass = `flex w-full items-baseline gap-2 rounded px-2 py-1 text-left text-xs ${
    used ? "bg-surface-2/60" : ""
  }`;
  if (!evidence.node) return <div className={rowClass}>{body}</div>;
  const node = evidence.node;
  return (
    <button
      onClick={() => onNavigate(node)}
      title="Show where this value is printed"
      className={`${rowClass} hover:bg-surface-2 focus:outline-2 focus:-outline-offset-2 focus:outline-accent`}
    >
      {body}
    </button>
  );
}

export default function ConnectionsPanel({ context, error, onNavigate, onViewClause }: Props) {
  if (error) {
    return <p className="px-4 py-3 text-xs text-fail">Couldn&apos;t load connections: {error}</p>;
  }
  if (!context) {
    return <p className="px-4 py-3 text-xs text-ink-dim">Tracing connections…</p>;
  }

  const evidence = evidenceByParameter(context.evidence);
  // AI suggestions close the panel, after everything a rule established.
  const groups = groupConnections(context.links);
  const ruled = groups.filter((g) => g.key !== "ai");
  const suggested = groups.filter((g) => g.key === "ai");
  const details = drawingTree(
    [...context.details].sort((a, b) => a.depth - b.depth || a.node.title.localeCompare(b.node.title)),
  );
  const empty =
    evidence.length === 0 &&
    groups.length === 0 &&
    details.length === 0 &&
    context.references.length === 0 &&
    context.citations.length === 0;

  return (
    <div className="border-b border-edge px-4 pt-3 pb-4">
      <h4 className="text-sm font-semibold text-ink">Connections</h4>

      {context.disagreements.length > 0 && (
        <p className="mt-2 rounded border border-review/40 bg-review/10 px-2 py-1.5 text-xs text-review">
          {verdictGlyph("NEEDS_REVIEW")} Sources disagree on{" "}
          {context.disagreements.map((p) => parameterLabel(p).toLowerCase()).join(" and ")}. The
          checker held this asset for review rather than trust one value.
        </p>
      )}

      {empty && (
        <p className="mt-1 text-xs text-ink-dim">
          Nothing on the drawings links to this asset yet.
        </p>
      )}

      {evidence.length > 0 && (
        <section className="mt-3">
          <h5 className="mb-1 text-xs font-medium text-ink-dim">Where the numbers come from</h5>
          <div className="flex flex-col gap-2">
            {evidence.map(({ parameter, chosen, rivals }) => (
              <div key={parameter}>
                <div className="px-2 text-xs text-ink">{parameterLabel(parameter)}</div>
                {chosen && <EvidenceRow evidence={chosen} used onNavigate={onNavigate} />}
                {rivals.map((rival, i) => (
                  <EvidenceRow key={i} evidence={rival} used={false} onNavigate={onNavigate} />
                ))}
              </div>
            ))}
          </div>
        </section>
      )}

      <LinkGroups groups={ruled} onNavigate={onNavigate} />

      {details.length > 0 && (
        <section className="mt-3">
          <h5 className="mb-1 text-xs font-medium text-ink-dim">Drawings that show it ({details.length})</h5>
          <div className="flex flex-col gap-1">
            {details.map(({ item: detail, level }, i) => (
              <button
                key={`${detail.node.id}-${i}`}
                onClick={() => onNavigate(detail.node)}
                style={{ paddingLeft: `${0.5 + level * 0.9}rem` }}
                title={detail.depth > 0 ? `${detail.depth} hop(s) down the reference chain` : undefined}
                className="flex w-full flex-col gap-0.5 rounded border border-edge bg-surface-2/40 py-1.5 pr-2 text-left text-xs hover:bg-surface-2 focus:outline-2 focus:-outline-offset-2 focus:outline-accent"
              >
                <span className="flex w-full items-baseline gap-2">
                  {level > 0 && <span aria-hidden className="text-ink-dim/70">↳</span>}
                  <span className="min-w-0 flex-1 truncate font-mono text-ink">{detail.node.title}</span>
                  <span className="shrink-0 text-ink-dim">{viewKindLabel(detail.kind)}</span>
                </span>
                {detail.rationale && <span className="text-ink-dim">{detail.rationale}</span>}
              </button>
            ))}
          </div>
        </section>
      )}

      {context.references.length > 0 && (
        <section className="mt-3">
          <h5 className="mb-1 text-xs font-medium text-ink-dim">
            Referenced on ({context.references.length})
          </h5>
          <div className="flex flex-wrap gap-1">
            {context.references.map((ref, i) => (
              <button
                key={`${ref.node.id}-${i}`}
                onClick={() => onNavigate(ref.node)}
                title={`Open ${ref.node.title}`}
                className="inline-flex items-center gap-1 rounded border border-edge bg-surface-2/40 px-1.5 py-0.5 text-xs hover:bg-surface-2 focus:outline-2 focus:outline-accent"
              >
                <span className="capitalize text-ink-dim">{ref.kind}</span>
                <span className="font-mono text-ink">
                  {ref.detail_num ? `${ref.detail_num}/` : ""}
                  {ref.node.title.split(" — ")[0]}
                </span>
              </button>
            ))}
          </div>
        </section>
      )}

      {context.citations.length > 0 && (
        <section className="mt-3">
          <h5 className="mb-1 text-xs font-medium text-ink-dim">
            Codes the drawings cite ({context.citations.length})
          </h5>
          <div className="flex flex-col gap-1">
            {context.citations.map(({ node }) => (
              <div key={node.id} className="flex items-stretch gap-1">
                <button
                  onClick={() => onNavigate(node)}
                  className="flex-1 truncate rounded border border-edge bg-surface-2/40 px-2 py-1.5 text-left text-xs text-ink hover:bg-surface-2 focus:outline-2 focus:-outline-offset-2 focus:outline-accent"
                >
                  {node.title}
                </button>
                {onViewClause && node.document_id && node.page_number != null && (
                  <button
                    onClick={() =>
                      onViewClause({
                        documentId: node.document_id!,
                        page: node.page_number!,
                        bbox: node.bbox,
                      })
                    }
                    title="View in codebook"
                    aria-label="View in codebook"
                    className="shrink-0 rounded border border-edge bg-surface-2/40 px-1.5 text-xs text-ink-dim hover:bg-surface-2 hover:text-ink"
                  >
                    ⧉
                  </button>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      <LinkGroups groups={suggested} onNavigate={onNavigate} />
    </div>
  );
}
