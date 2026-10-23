"use client";

// The Text tab: every line of text on the current sheet, grouped by what it is
// (room names, tags, dimensions, notes…) with a filter. Selecting a row selects
// that text and brings it into view on the canvas, zoomed until it is readable; a
// line selected elsewhere scrolls into view here. A real sheet carries thousands of
// lines, so the list is windowed: only the rows in view are rendered. A sheet with
// no text at all may predate the text layer: it offers a re-read.

import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState } from "react";

import { groupTextByRole } from "@/lib/connections";
import { familyTextClass, roleFamily } from "@/lib/links";
import { rowIndexOf, textRows, type TextTabView } from "@/lib/textTab";
import type { Annotation } from "@/lib/types";

// First guesses at row heights; each rendered row is measured, so these only
// matter until it is.
const GROUP_ROW_PX = 32;
const TEXT_ROW_PX = 29;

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
  if (view.annotations.length === 0) {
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

  return (
    <div className="flex h-full flex-col">
      <div className="shrink-0 border-b border-edge bg-surface-1 px-3 py-2">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter this sheet's text"
          aria-label="Filter this sheet's text"
          className="w-full rounded-lg border border-edge bg-surface-2 px-2.5 py-1 text-xs placeholder:text-ink-dim/60 focus:outline-2 focus:outline-accent"
        />
      </div>
      <TextList
        annotations={view.annotations}
        query={query}
        selectedAnnotationId={selectedAnnotationId}
        onSelect={onSelect}
      />
    </div>
  );
}

function TextList({
  annotations,
  query,
  selectedAnnotationId,
  onSelect,
}: {
  annotations: Annotation[];
  query: string;
  selectedAnnotationId: string | null;
  onSelect: (annotation: Annotation) => void;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const rows = useMemo(() => textRows(groupTextByRole(annotations, query)), [annotations, query]);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (index) => (rows[index].kind === "group" ? GROUP_ROW_PX : TEXT_ROW_PX),
    getItemKey: (index) => rows[index].key,
    overscan: 12,
  });

  // A new filter starts the list at its first match (declared first, so a selected
  // line that still matches is brought into view after it).
  useEffect(() => {
    scrollRef.current?.scrollTo({ top: 0 });
  }, [query]);

  // A line selected on the canvas (or reached through a link) is brought into view.
  useEffect(() => {
    const index = rowIndexOf(rows, selectedAnnotationId);
    if (index >= 0) virtualizer.scrollToIndex(index, { align: "auto" });
  }, [rows, selectedAnnotationId, virtualizer]);

  if (rows.length === 0) {
    return <p className="px-4 py-6 text-xs text-ink-dim">No text matches. Clear the filter.</p>;
  }

  return (
    <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto">
      <div className="relative w-full" style={{ height: virtualizer.getTotalSize() }}>
        {virtualizer.getVirtualItems().map((item) => {
          const row = rows[item.index];
          return (
            <div
              key={item.key}
              data-index={item.index}
              ref={virtualizer.measureElement}
              className="absolute top-0 left-0 w-full"
              style={{ transform: `translateY(${item.start}px)` }}
            >
              {row.kind === "group" ? (
                <h4 className={`px-4 pt-3 pb-1 text-xs font-medium ${familyTextClass(roleFamily(row.role))}`}>
                  {row.label} ({row.count})
                </h4>
              ) : (
                <button
                  onClick={() => onSelect(row.annotation)}
                  className={`flex w-full items-baseline gap-2 border-b border-edge px-4 py-1.5 text-left text-xs hover:bg-surface-2 focus:outline-2 focus:-outline-offset-2 focus:outline-accent ${
                    selectedAnnotationId === row.annotation.id ? "bg-surface-2" : ""
                  }`}
                >
                  <span className="min-w-0 flex-1 truncate text-ink">{row.annotation.text}</span>
                  {row.annotation.links.length > 0 && (
                    <span className="shrink-0 text-ink-dim tabular-nums">
                      {row.annotation.links.length} {row.annotation.links.length === 1 ? "link" : "links"}
                    </span>
                  )}
                </button>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
