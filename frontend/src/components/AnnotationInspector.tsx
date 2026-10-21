"use client";

// The selected piece of drawing text, pinned atop the right pane in place of the
// asset inspector: what the text is (its role, the value it reads as), how it was
// read, and everything it links to — the elements it describes or measures, the
// sheets and details it points at, the code clauses it cites. Citations the
// drawing makes that no loaded codebook can answer are listed, not dropped.

import { LinkGroups } from "@/components/LinkRow";
import { formatReading, phraseGroups } from "@/lib/connections";
import { familyTextClass, roleFamily, roleLabel } from "@/lib/links";
import type { Annotation, NodeRef } from "@/lib/types";

interface Props {
  annotation: Annotation;
  sheetNumber: string | null;
  onNavigate: (node: NodeRef) => void;
  onClear: () => void;
}

export default function AnnotationInspector({ annotation, sheetNumber, onNavigate, onClear }: Props) {
  const groups = phraseGroups(annotation.links);
  const value = annotation.value == null ? null : formatReading(annotation.value, annotation.unit);
  // A clause node's title starts with its clause id ("404.2.3 Clear width").
  const cited = annotation.links
    .filter((link) => link.kind === "CITES")
    .map((link) => link.node.title);
  const unanswered = annotation.citations.filter(
    (id) => !cited.some((title) => title === id || title.startsWith(`${id} `)),
  );

  return (
    <div className="border-b border-edge border-l-2 border-l-accent bg-surface-2 px-4 py-3 shadow-sm">
      <div className="flex items-center gap-2 text-xs">
        <span className={familyTextClass(roleFamily(annotation.role))}>
          <span aria-hidden className="text-[9px]">●</span> {roleLabel(annotation.role)}
        </span>
        {sheetNumber && <span className="text-ink-dim">on {sheetNumber}</span>}
        <button
          onClick={onClear}
          aria-label="Clear text selection"
          className="ml-auto rounded px-1.5 text-ink-dim hover:bg-surface-1 hover:text-ink"
        >
          ×
        </button>
      </div>
      <p className="mt-1 text-base font-semibold break-words text-ink">{annotation.text}</p>

      <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-dim">
        {value && (
          <span>
            Reads as <span className="font-mono text-ink">{value}</span>
          </span>
        )}
        {annotation.key && annotation.key !== annotation.text.trim() && (
          <span>
            Key <span className="font-mono text-ink">{annotation.key}</span>
          </span>
        )}
        {annotation.source === "ocr" && (
          <span className="text-review">
            Read by OCR ({Math.round(annotation.confidence * 100)}%)
          </span>
        )}
        {annotation.role_source === "ai" && <span className="text-link">Role suggested by AI</span>}
      </div>

      {groups.length > 0 ? (
        <LinkGroups groups={groups} onNavigate={onNavigate} />
      ) : (
        <p className="mt-2 text-xs text-ink-dim">This text doesn&apos;t link to anything yet.</p>
      )}

      {unanswered.length > 0 && (
        <p className="mt-3 text-xs text-ink-dim">
          Cites {unanswered.join(", ")}, which no loaded codebook contains.
        </p>
      )}
    </div>
  );
}
