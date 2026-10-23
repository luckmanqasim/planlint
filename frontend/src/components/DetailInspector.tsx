"use client";

// The selected drawing view — a section, an elevation, a detail — pinned atop the
// right pane in place of the asset inspector: what it is and its scale, the plan
// elements it applies to and why (a cut through them, the face they are in, the
// outline they sit in, a note on them, a view that calls this one out, a typical
// detail's title), the references on the drawings that name it, the views it calls
// out and is called out from, and the notes printed inside it. Every row jumps to
// what it names; a view row opens that view here.

import type { ReactNode } from "react";

import { nodeKindLabel, viewKindLabel } from "@/lib/links";
import type { NodeRef, ViewContext } from "@/lib/types";

interface Props {
  context: ViewContext | null;
  error: string | null;
  sheetNumberOf: (sheetId: string | null) => string | null;
  onNavigate: (node: NodeRef) => void;
  onClear: () => void;
}

const rowClass =
  "flex w-full flex-col gap-0.5 rounded border border-edge bg-surface-2/40 px-2 py-1.5 text-left text-xs " +
  "hover:bg-surface-1 focus:outline-2 focus:-outline-offset-2 focus:outline-accent";

interface RowProps {
  node: NodeRef;
  note?: string | null;
  sheet?: string | null;
  onNavigate: (node: NodeRef) => void;
}

function Row({ node, note, sheet, onNavigate }: RowProps) {
  return (
    <button onClick={() => onNavigate(node)} className={rowClass}>
      <span className="flex w-full items-baseline gap-2">
        <span className="min-w-0 flex-1 truncate text-ink">{node.title || "Untitled"}</span>
        <span className="shrink-0 text-ink-dim">
          {nodeKindLabel(node)}
          {sheet && ` on ${sheet}`}
        </span>
      </span>
      {note && <span className="text-ink-dim">{note}</span>}
    </button>
  );
}

function Section({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  if (count === 0) return null;
  return (
    <section className="mt-3">
      <h5 className="mb-1 text-xs font-medium text-ink-dim">
        {title} ({count})
      </h5>
      <div className="flex flex-col gap-1">{children}</div>
    </section>
  );
}

export default function DetailInspector({ context, error, sheetNumberOf, onNavigate, onClear }: Props) {
  const header = (label: string, sheetNumber: string | null) => (
    <div className="flex items-center gap-2 text-xs">
      <span className="text-accent">
        <span aria-hidden className="text-[9px]">●</span> {label}
      </span>
      {sheetNumber && <span className="text-ink-dim">on {sheetNumber}</span>}
      <button
        onClick={onClear}
        aria-label="Close this view"
        className="ml-auto rounded px-1.5 text-ink-dim hover:bg-surface-1 hover:text-ink"
      >
        ×
      </button>
    </div>
  );
  const frame = "border-b border-edge border-l-2 border-l-accent bg-surface-2 px-4 py-3 shadow-sm";

  if (error) {
    return (
      <div className={frame}>
        {header("View", null)}
        <p className="mt-1 text-xs text-fail">Couldn&apos;t load this view: {error}</p>
      </div>
    );
  }
  if (!context) {
    return (
      <div className={frame}>
        {header("View", null)}
        <p className="mt-1 text-xs text-ink-dim">Opening the view…</p>
      </div>
    );
  }

  const { detail } = context;
  const direct = context.elements.filter((e) => e.depth === 0);
  const through = context.elements.filter((e) => e.depth > 0);

  return (
    <div className={frame}>
      {header(viewKindLabel(detail.kind), detail.sheet_number)}
      <p className="mt-1 text-base font-semibold break-words text-ink">
        <span className="font-mono">
          {detail.number}/{detail.sheet_number}
        </span>{" "}
        {detail.title}
      </p>
      <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-dim">
        {detail.scale && <span>{detail.scale}</span>}
        <span>
          {context.text_count} piece{context.text_count === 1 ? "" : "s"} of text inside
        </span>
      </div>

      {context.elements.length === 0 && (
        <p className="mt-2 text-xs text-ink-dim">No element on the plans reaches this view yet.</p>
      )}
      <Section title="Applies to" count={direct.length}>
        {direct.map((hop, i) => (
          <Row
            key={`${hop.node.id}-${i}`}
            node={hop.node}
            note={hop.rationale}
            sheet={sheetNumberOf(hop.node.sheet_id)}
            onNavigate={onNavigate}
          />
        ))}
      </Section>
      <Section title="Through the views that call it out" count={through.length}>
        {through.map((hop, i) => (
          <Row
            key={`${hop.node.id}-${i}`}
            node={hop.node}
            note={hop.rationale}
            sheet={sheetNumberOf(hop.node.sheet_id)}
            onNavigate={onNavigate}
          />
        ))}
      </Section>
      <Section title="Named by" count={context.references.length}>
        {context.references.map((ref, i) => (
          <Row key={`${ref.node.id}-${i}`} node={ref.node} sheet={sheetNumberOf(ref.node.sheet_id)} onNavigate={onNavigate} />
        ))}
      </Section>
      <Section title="Calls out" count={context.calls.length}>
        {context.calls.map((node) => (
          <Row key={node.id} node={node} onNavigate={onNavigate} />
        ))}
      </Section>
      <Section title="Called out from" count={context.called_from.length}>
        {context.called_from.map((node) => (
          <Row key={node.id} node={node} onNavigate={onNavigate} />
        ))}
      </Section>
      <Section title="Notes inside" count={context.notes.length}>
        {context.notes.map((node) => (
          <Row key={node.id} node={node} onNavigate={onNavigate} />
        ))}
      </Section>
    </div>
  );
}
