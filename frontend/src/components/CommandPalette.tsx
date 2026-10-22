"use client";

// Ctrl/Cmd+K: search the whole drawing set — elements, drawing text, schedule rows
// and notes, details, sheets and code clauses — by keyword and by meaning. Typing
// is debounced and every superseded request aborted; arrow keys walk the grouped
// results, Enter jumps (switch sheet → select → focus), Escape closes and hands
// focus back to where it was.

import { useEffect, useId, useRef, useState } from "react";

import { api } from "@/lib/api";
import { nodeKindLabel } from "@/lib/links";
import { MAX_QUERY_LENGTH, groupHits, stepIndex } from "@/lib/palette";
import type { NodeRef, SearchHit, Sheet } from "@/lib/types";

const DEBOUNCE_MS = 180;

interface Props {
  open: boolean;
  projectId: string;
  sheets: Sheet[];
  onClose: () => void;
  onNavigate: (node: NodeRef) => void;
}

/** Mounted only while open, so every opening starts from an empty query. */
export default function CommandPalette({ open, ...rest }: Props) {
  return open ? <Palette {...rest} /> : null;
}

function Palette({ projectId, sheets, onClose, onNavigate }: Omit<Props, "open">) {
  const listId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [status, setStatus] = useState<"idle" | "loading" | "done" | "error">("idle");
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    inputRef.current?.focus();
    return () => previous?.focus?.();
  }, []);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setHits([]);
      setStatus("idle");
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setStatus("loading");
      api
        .search(projectId, q, controller.signal)
        .then((results) => {
          setHits(results);
          setActive(0);
          setStatus("done");
        })
        .catch((e) => {
          if (controller.signal.aborted) return;
          setError(String(e));
          setStatus("error");
        });
    }, DEBOUNCE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, projectId]);

  const groups = groupHits(hits);
  const count = groups.reduce((n, g) => n + g.items.length, 0);
  const flat = groups.flatMap((g) => g.items);

  useEffect(() => {
    document.getElementById(`${listId}-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [active, listId]);

  function choose(hit: SearchHit) {
    onClose();
    onNavigate(hit);
  }

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      setActive((i) => stepIndex(i, event.key === "ArrowDown" ? 1 : -1, count));
    } else if (event.key === "Enter") {
      const hit = flat[active];
      if (hit) {
        event.preventDefault();
        choose(hit);
      }
    } else if (event.key === "Escape") {
      event.preventDefault();
      onClose();
    } else if (event.key === "Tab") {
      event.preventDefault(); // the input is the dialog's only stop
    }
  }

  const sheetNumber = (id: string | null) => sheets.find((s) => s.id === id)?.sheet_number ?? null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-surface-0/70 p-4 pt-[12vh] backdrop-blur-sm"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Search the drawing set"
        className="w-full max-w-xl overflow-hidden rounded-xl border border-edge bg-surface-1 shadow-2xl"
      >
        <input
          ref={inputRef}
          role="combobox"
          aria-expanded={count > 0}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={count > 0 ? `${listId}-${active}` : undefined}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          maxLength={MAX_QUERY_LENGTH}
          onKeyDown={onKeyDown}
          placeholder="Search rooms, door tags, notes, schedule rows, code clauses"
          className="w-full border-b border-edge bg-transparent px-4 py-3 text-sm text-ink placeholder:text-ink-dim/60 focus:outline-none"
        />

        <div className="max-h-[50vh] overflow-y-auto">
          {status === "idle" && (
            <p className="px-4 py-5 text-xs text-ink-dim">
              Search by what the drawings say or by what you mean: a door tag like D4, a room
              name, &ldquo;grab bar height&rdquo;, or a clause number.
            </p>
          )}
          {status === "loading" && count === 0 && (
            <p className="px-4 py-5 text-xs text-ink-dim">Searching…</p>
          )}
          {status === "error" && (
            <p className="px-4 py-5 text-xs text-fail">Search failed: {error}</p>
          )}
          {status === "done" && count === 0 && (
            <p className="px-4 py-5 text-xs text-ink-dim">
              Nothing matches &ldquo;{query.trim()}&rdquo;. Try a tag, a room name or a clause
              number.
            </p>
          )}
          {count > 0 && (
            <div id={listId} role="listbox" aria-label="Results" className="pb-2">
              {groups.map((group) => (
                <div key={group.label} role="group" aria-labelledby={`${listId}-g-${group.label}`}>
                  <div
                    id={`${listId}-g-${group.label}`}
                    className="px-4 pt-3 pb-1 text-xs font-medium text-ink-dim"
                  >
                    {group.title}
                  </div>
                  {group.items.map((hit) => {
                    const number = sheetNumber(hit.sheet_id);
                    return (
                      <div
                        key={`${hit.label}-${hit.id}`}
                        id={`${listId}-${hit.index}`}
                        role="option"
                        aria-selected={hit.index === active}
                        onMouseMove={() => setActive(hit.index)}
                        onClick={() => choose(hit)}
                        className={`flex cursor-pointer items-baseline gap-2 px-4 py-1.5 text-xs ${
                          hit.index === active ? "bg-surface-2" : ""
                        }`}
                      >
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-ink">{hit.title || hit.snippet}</span>
                          {hit.snippet && hit.snippet !== hit.title && (
                            <span className="block truncate text-ink-dim">{hit.snippet}</span>
                          )}
                        </span>
                        <span className="shrink-0 text-ink-dim">{nodeKindLabel(hit)}</span>
                        {number && <span className="shrink-0 font-mono text-ink-dim">{number}</span>}
                        {!hit.via.includes("keyword") && (
                          <span
                            title="Matched by meaning, not by the words typed"
                            className="shrink-0 text-[10px] text-link"
                          >
                            by meaning
                          </span>
                        )}
                      </div>
                    );
                  })}
                </div>
              ))}
            </div>
          )}
        </div>

        <p className="border-t border-edge px-4 py-2 text-[11px] text-ink-dim">
          ↑ ↓ to move, Enter to open, Esc to close
        </p>
      </div>
    </div>
  );
}
