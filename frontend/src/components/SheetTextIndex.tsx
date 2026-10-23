"use client";

// The Text tab: every line of text on the current sheet, grouped by what it is
// (room names, tags, dimensions, notes…) with a filter. Selecting a row selects
// that text and brings it into view on the canvas, zoomed until it is readable.
// A sheet with no text at all may predate the text layer: it offers a re-read.

import { useState } from "react";

import { groupTextByRole } from "@/lib/connections";
import { familyTextClass, roleFamily } from "@/lib/links";
import type { TextTabView } from "@/lib/textTab";
import type { Annotation } from "@/lib/types";

interface Props {
  view: TextTabView;
  onRetry: () => void;
  selectedAnnotationId: string | null;
  onSelect: (annotation: Annotation) => void;
  /** Re-read this sheet's drawing (re-ingest + verify); absent while running. */
  onReread?: () => void;
}

export default function SheetTextIndex({
  view,
  onRetry,
  selectedAnnotationId,
  onSelect,
  onReread,
}: Props) {
  const [query, setQuery] = useState("");

  if (view.kind === "error") {
    return (
      <div className="px-4 py-6 text-xs">
        <p className="text-fail">Couldn&apos;t load this sheet&apos;s text: {view.message}</p>
        <button
          onClick={onRetry}
          className="mt-3 rounded-lg border border-edge bg-surface-2 px-3 py-1.5 text-ink hover:bg-edge focus:outline-2 focus:outline-accent"
        >
          Try again
        </button>
      </div>
    );
  }
  if (view.kind === "loading") {
    return <p className="px-4 py-6 text-xs text-ink-dim">Reading the sheet&apos;s text…</p>;
  }
  const { annotations } = view;
  if (annotations.length === 0) {
    return (
      <div className="px-4 py-6 text-xs text-ink-dim">
        <p>
          No text was read from this sheet. A drawing ingested before PlanLint read
          drawing text has none; re-reading it builds its text and connections.
        </p>
        {onReread && (
          <button
            onClick={onReread}
            className="mt-3 rounded-lg border border-edge bg-surface-2 px-3 py-1.5 text-ink hover:bg-edge focus:outline-2 focus:outline-accent"
          >
            Re-read this drawing
          </button>
        )}
      </div>
    );
  }

  const groups = groupTextByRole(annotations, query);

  return (
    <div>
      <div className="sticky top-0 z-10 border-b border-edge bg-surface-1/95 px-3 py-2 backdrop-blur">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter this sheet's text"
          aria-label="Filter this sheet's text"
          className="w-full rounded-lg border border-edge bg-surface-2 px-2.5 py-1 text-xs placeholder:text-ink-dim/60 focus:outline-2 focus:outline-accent"
        />
      </div>

      {groups.length === 0 ? (
        <p className="px-4 py-6 text-xs text-ink-dim">No text matches. Clear the filter.</p>
      ) : (
        groups.map((group) => (
          <section key={group.role}>
            <h4 className={`px-4 pt-3 pb-1 text-xs font-medium ${familyTextClass(roleFamily(group.role))}`}>
              {group.label} ({group.items.length})
            </h4>
            {group.items.map((annotation) => (
              <button
                key={annotation.id}
                onClick={() => onSelect(annotation)}
                className={`flex w-full items-baseline gap-2 border-b border-edge px-4 py-1.5 text-left text-xs hover:bg-surface-2 focus:outline-2 focus:-outline-offset-2 focus:outline-accent ${
                  selectedAnnotationId === annotation.id ? "bg-surface-2" : ""
                }`}
              >
                <span className="min-w-0 flex-1 truncate text-ink">{annotation.text}</span>
                {annotation.links.length > 0 && (
                  <span className="shrink-0 text-ink-dim tabular-nums">
                    {annotation.links.length} {annotation.links.length === 1 ? "link" : "links"}
                  </span>
                )}
              </button>
            ))}
          </section>
        ))
      )}
    </div>
  );
}
