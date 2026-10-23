"use client";

// Ctrl/Cmd+K: search the whole drawing set — elements, drawing text, schedule rows
// and notes, details, sheets and code clauses — by keyword and by meaning; or ask it
// a question. Input that reads as a question (or Tab) switches to Ask: the ask agent's
// answer sits above the search results, its citations first in the list. Typing is
// debounced and every superseded request aborted; arrow keys walk the grouped rows,
// Enter jumps (switch sheet → select → focus), Escape closes and hands focus back.

import { useEffect, useId, useRef, useState } from "react";

import AgentSteps from "@/components/AgentSteps";
import CiteChips from "@/components/CiteChips";
import { api } from "@/lib/api";
import { isQuestion, runCredit } from "@/lib/agents";
import { nodeKindLabel } from "@/lib/links";
import { MAX_QUERY_LENGTH, groupHits, stepIndex, withAnswerCites } from "@/lib/palette";
import type { AskResult, NodeRef, SearchHit, Sheet } from "@/lib/types";

const DEBOUNCE_MS = 180;
const ASK_DEBOUNCE_MS = 450; // an answer costs an agent run: wait for the question to settle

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
  const [askOverride, setAskOverride] = useState<boolean | null>(null); // null: decide from the input
  const [answer, setAnswer] = useState<AskResult | null>(null);
  const [answerStatus, setAnswerStatus] = useState<"idle" | "loading" | "done" | "error">("idle");
  const [answerError, setAnswerError] = useState<string | null>(null);
  const [showSteps, setShowSteps] = useState(false);
  const asking = askOverride ?? isQuestion(query);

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

  useEffect(() => {
    const q = query.trim();
    if (!asking || !q) {
      setAnswer(null);
      setAnswerStatus("idle");
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setAnswerStatus("loading");
      api
        .ask(projectId, q, controller.signal)
        .then((result) => {
          setAnswer(result);
          setAnswerStatus("done");
          setShowSteps(false);
          setActive(0);
        })
        .catch((e) => {
          if (controller.signal.aborted) return;
          setAnswerError(String(e));
          setAnswerStatus("error");
        });
    }, ASK_DEBOUNCE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, projectId, asking]);

  const searched = groupHits(hits);
  const groups = asking && answer && answerStatus === "done" ? withAnswerCites(searched, answer.cites) : searched;
  const count = groups.reduce((n, g) => n + g.items.length, 0);
  const flat = groups.flatMap((g) => g.items);

  useEffect(() => {
    document.getElementById(`${listId}-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [active, listId]);

  function choose(node: NodeRef) {
    onClose();
    onNavigate(node);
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
      event.preventDefault(); // the input is the dialog's only stop; Tab switches mode
      setAskOverride(!asking);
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
        aria-label="Search or ask the drawing set"
        className="relative w-full max-w-xl overflow-hidden rounded-xl border border-edge bg-surface-1 shadow-2xl"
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
          placeholder="Search the set, or ask it a question"
          className="w-full border-b border-edge bg-transparent py-3 pr-20 pl-4 text-sm text-ink placeholder:text-ink-dim/60 focus:outline-none"
        />
        <button
          onClick={() => {
            setAskOverride(!asking);
            inputRef.current?.focus();
          }}
          aria-pressed={asking}
          title="Switch between searching the set and asking it (Tab)"
          className={`absolute top-2.5 right-3 rounded px-2 py-0.5 text-[11px] font-medium ${
            asking ? "bg-link/15 text-link" : "bg-surface-2 text-ink-dim hover:text-ink"
          }`}
        >
          {asking ? "Ask" : "Search"}
        </button>

        <div className="max-h-[55vh] overflow-y-auto">
          {asking && query.trim() && (
            <div className="border-b border-edge px-4 py-3 text-xs">
              {(answerStatus === "idle" || answerStatus === "loading") && (
                <p className="text-ink-dim">Reading the drawings…</p>
              )}
              {answerStatus === "error" && (
                <p className="text-fail">Couldn&apos;t answer that: {answerError}</p>
              )}
              {answer && answerStatus === "done" && (
                <>
                  <p className={`text-sm ${answer.found ? "text-ink" : "text-ink-dim"}`}>
                    {answer.sentences.map((sentence, i) => (
                      <span key={i}>
                        {i > 0 && " "}
                        {sentence.text}
                        <CiteChips cites={sentence.cites} onNavigate={choose} />
                      </span>
                    ))}
                  </p>
                  {answer.degraded && <p className="mt-1 text-review">{answer.degraded}</p>}
                  <div className="mt-2 flex flex-wrap items-center gap-x-3 text-[11px] text-ink-dim">
                    <span>{runCredit(answer)}</span>
                    <button
                      onClick={() => setShowSteps((open) => !open)}
                      aria-expanded={showSteps}
                      className="rounded px-1 hover:bg-surface-2 hover:text-ink"
                    >
                      {showSteps ? "Hide steps" : "Show steps"}
                    </button>
                  </div>
                  {showSteps && (
                    <div className="mt-2">
                      <AgentSteps runId={answer.agent_run_id} onClose={() => setShowSteps(false)} />
                    </div>
                  )}
                </>
              )}
            </div>
          )}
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
                        key={`${group.label}-${hit.id}`}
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
                        {hit.via.length > 0 && !hit.via.includes("keyword") && (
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
          ↑ ↓ to move, Enter to open, Tab to switch between search and ask, Esc to close
        </p>
      </div>
    </div>
  );
}
