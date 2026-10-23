"use client";

// Project workspace: uploads, verification runs, and the two-pane review
// surface (plan canvas ↔ clause pane). Owns the selection model — an asset or a
// piece of drawing text, never both, with a drawing view (a section, a detail)
// opened over either — that keeps the panes in sync, and the one jump rule
// (lib/navigate.ts) every connection row and link follows: open the target's
// sheet, select it, and bring it into view. The selection is mirrored in the URL
// (?sheet=&asset=&ann=&view=), so a shared link reopens exactly that view.
// Ctrl/Cmd+K opens the command palette over the whole set.

import Link from "next/link";
import { use, useCallback, useEffect, useMemo, useRef, useState } from "react";

import AnnotationInspector from "@/components/AnnotationInspector";
import AssetIndex from "@/components/AssetIndex";
import AssetInspector from "@/components/AssetInspector";
import CodebookModal, { type CodebookView } from "@/components/CodebookModal";
import CodePane from "@/components/CodePane";
import CommandPalette from "@/components/CommandPalette";
import ConfirmDialog, { type ConfirmRequest } from "@/components/ConfirmDialog";
import ConnectionsPanel from "@/components/ConnectionsPanel";
import DetailInspector from "@/components/DetailInspector";
import ExplanationCard from "@/components/ExplanationCard";
import PlanViewer from "@/components/PlanViewer";
import RunProgress from "@/components/RunProgress";
import SheetTextIndex from "@/components/SheetTextIndex";
import Toasts, { useToasts } from "@/components/Toasts";
import { api } from "@/lib/api";
import { connectionsOnSheet } from "@/lib/connections";
import { buildDeepLink, parseDeepLink } from "@/lib/deeplink";
import { planJump } from "@/lib/navigate";
import type { Connection, FocusTarget, TextLayer } from "@/lib/overlay";
import { textTabView } from "@/lib/textTab";
import { useVerificationRun } from "@/lib/useVerificationRun";
import { verdictGlyph, worstBoxVerdict } from "@/lib/verdicts";
import type {
  Annotation,
  Asset,
  AssetContext,
  NodeRef,
  Results,
  Sheet,
  Verdict,
  ViewContext,
} from "@/lib/types";

const VERDICT_KEYS = [
  "verdict:VIOLATES",
  "verdict:COMPLIES_WITH",
  "verdict:NEEDS_REVIEW",
  "verdict:UNCHECKED",
];

interface Selection {
  sheetId: string;
  assetId: string;
}

interface TextSelection {
  sheetId: string;
  annotationId: string;
}

const NO_CONNECTIONS: Connection[] = [];

const KIND_ICON = { floorplan: "▤", codebook: "§" } as const;

export default function ProjectPage({ params }: { params: Promise<{ id: string }> }) {
  const { id: projectId } = use(params);
  const [results, setResults] = useState<Results | null>(null);
  const [sheetIndex, setSheetIndex] = useState(0);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [scaleInput, setScaleInput] = useState("");
  const [confirm, setConfirm] = useState<ConfirmRequest | null>(null);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [rightTab, setRightTab] = useState<"clauses" | "assets" | "text">("clauses");
  const [textSelection, setTextSelection] = useState<TextSelection | null>(null);
  const [textLayer, setTextLayer] = useState<TextLayer>("off");
  const [focus, setFocus] = useState<FocusTarget | null>(null);
  const focusSeq = useRef(0);
  const [paletteOpen, setPaletteOpen] = useState(false);
  // Each sheet's text layer, fetched the first time the sheet is shown and kept
  // until the results change — so text selected on one sheet still resolves
  // after a jump to another.
  const [textCache, setTextCache] = useState<Record<string, Annotation[]>>({});
  const [textError, setTextError] = useState<{ sheetId: string; message: string } | null>(null);
  const [textRetry, setTextRetry] = useState(0);
  const [context, setContext] = useState<AssetContext | null>(null);
  const [contextError, setContextError] = useState<{ assetId: string; message: string } | null>(
    null,
  );
  // A drawing view opened by a jump; it overlays the asset or text selection, which
  // shows again once the view is closed.
  const [viewId, setViewId] = useState<string | null>(null);
  const [view, setView] = useState<ViewContext | null>(null);
  const [viewError, setViewError] = useState<{ detailId: string; message: string } | null>(null);
  const [focusClauseId, setFocusClauseId] = useState<string | null>(null);
  const [codebookView, setCodebookView] = useState<CodebookView | null>(null);
  const [dragKind, setDragKind] = useState<"floorplan" | "codebook" | null>(null);
  const { toasts, push: pushToast } = useToasts();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const uploadKindRef = useRef<"floorplan" | "codebook">("floorplan");

  const refresh = useCallback(() => {
    api
      .results(projectId)
      .then((data) => {
        setResults(data);
        setError(null);
        // Keep the selection only if that asset still exists; clamp the
        // sheet index in case sheets shrank (document deleted).
        setSelection((prev) =>
          prev &&
          data.sheets.some(
            (s) => s.id === prev.sheetId && s.assets.some((a) => a.id === prev.assetId),
          )
            ? prev
            : null,
        );
        setTextSelection((prev) =>
          prev && data.sheets.some((s) => s.id === prev.sheetId) ? prev : null,
        );
        setTextCache({});
        setTextError(null);
        setSheetIndex((prev) => Math.max(0, Math.min(prev, data.sheets.length - 1)));
      })
      .catch((e) => setError(String(e)));
  }, [projectId]);

  useEffect(refresh, [refresh]);

  const { events, running, runError, start: verify } = useVerificationRun(projectId, refresh);

  const uploadPdf = useCallback(
    async (kind: "floorplan" | "codebook", file: File) => {
      if (!file.name.toLowerCase().endsWith(".pdf") && file.type !== "application/pdf") {
        setError("Only PDF files are supported.");
        return;
      }
      await api.uploadDocument(projectId, kind, file);
      pushToast(`Uploaded ${file.name} — run verification to analyze it`);
      await refresh();
    },
    [projectId, pushToast, refresh],
  );

  useEffect(() => {
    // Prevent browser navigation when a PDF is dropped outside a drop target.
    function preventGlobalDrop(event: DragEvent) {
      if (event.dataTransfer?.types.includes("Files")) {
        event.preventDefault();
      }
    }

    window.addEventListener("dragover", preventGlobalDrop);
    window.addEventListener("drop", preventGlobalDrop);
    return () => {
      window.removeEventListener("dragover", preventGlobalDrop);
      window.removeEventListener("drop", preventGlobalDrop);
    };
  }, []);

  const sheets = useMemo(() => results?.sheets ?? [], [results]);
  const sheet: Sheet | null = sheets[sheetIndex] ?? null;

  const selectedAsset: Asset | null = useMemo(() => {
    if (!selection) return null;
    return (
      sheets
        .find((s) => s.id === selection.sheetId)
        ?.assets.find((a) => a.id === selection.assetId) ?? null
    );
  }, [selection, sheets]);

  const sheetId = sheet?.id ?? null;
  const sheetText = sheetId ? textCache[sheetId] : undefined;

  // Fetch the current sheet's text layer once; a sheet switch aborts the fetch. A
  // failure shows until the sheet's next attempt starts (a revisit or "Try again"),
  // which reads as loading, never as the old error.
  useEffect(() => {
    if (!sheetId || sheetText) return;
    setTextError((prev) => (prev && prev.sheetId === sheetId ? null : prev));
    const controller = new AbortController();
    api
      .sheetAnnotations(sheetId, controller.signal)
      .then((items) => setTextCache((prev) => ({ ...prev, [sheetId]: items })))
      .catch((e) => {
        if (!controller.signal.aborted) setTextError({ sheetId, message: String(e) });
      });
    return () => controller.abort();
  }, [sheetId, sheetText, textRetry]);

  const textView = textTabView(sheetText, textError, sheetId);

  const selectedAssetId = selectedAsset?.id ?? null;

  // The selected asset's connections; re-fetched when results change, since a
  // verification run re-ingests and re-links.
  useEffect(() => {
    if (!selectedAssetId) return;
    const controller = new AbortController();
    api
      .assetContext(selectedAssetId, controller.signal)
      .then((data) => {
        setContext(data);
        setContextError(null);
      })
      .catch((e) => {
        if (!controller.signal.aborted) {
          setContextError({ assetId: selectedAssetId, message: String(e) });
        }
      });
    return () => controller.abort();
  }, [selectedAssetId, results]);

  // The open view's context; re-fetched when results change (a re-run re-links).
  useEffect(() => {
    if (!viewId) return;
    const controller = new AbortController();
    api
      .view(viewId, controller.signal)
      .then((data) => {
        setView(data);
        setViewError(null);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setViewError({ detailId: viewId, message: String(e) });
      });
    return () => controller.abort();
  }, [viewId, results]);

  const openView = view && view.detail.id === viewId ? view : null;
  const openViewError = viewError && viewError.detailId === viewId ? viewError.message : null;

  const assetContext = context && context.asset.id === selectedAssetId ? context : null;
  const assetContextError =
    contextError && contextError.assetId === selectedAssetId ? contextError.message : null;

  const selectedAnnotation: Annotation | null = useMemo(() => {
    if (!textSelection) return null;
    return (
      textCache[textSelection.sheetId]?.find((a) => a.id === textSelection.annotationId) ?? null
    );
  }, [textSelection, textCache]);

  // What the selection links to on the sheet in view — the canvas draws these.
  const connections = useMemo(() => {
    if (!sheetId) return NO_CONNECTIONS;
    if (selectedAnnotation) return connectionsOnSheet(selectedAnnotation.links, sheetId);
    if (assetContext) return connectionsOnSheet(assetContext.links, sheetId);
    return NO_CONNECTIONS;
  }, [sheetId, selectedAnnotation, assetContext]);

  function focusOn(bbox: number[] | null) {
    if (bbox) setFocus({ bbox, nonce: ++focusSeq.current });
  }

  // Mirror what is on screen into the URL. Declared before the restore below:
  // in the commit where results first arrive, it must not overwrite the incoming
  // link with the default view. history.replaceState (which the Next router
  // tracks) rather than router.replace: no history entry and no server round
  // trip per click.
  const restoredRef = useRef(false);
  const pendingTextFocusRef = useRef<string | null>(null);
  useEffect(() => {
    if (!restoredRef.current) return;
    const query = buildDeepLink(window.location.search, {
      sheet: sheetId ?? undefined,
      asset: selection && selection.sheetId === sheetId ? selection.assetId : undefined,
      ann:
        textSelection && textSelection.sheetId === sheetId ? textSelection.annotationId : undefined,
      view: viewId ?? undefined,
    });
    if (query !== window.location.search) {
      window.history.replaceState(null, "", `${window.location.pathname}${query}`);
    }
  }, [sheetId, selection, textSelection, viewId]);

  // Reopen a shared link once the project's results are in.
  useEffect(() => {
    if (!results || restoredRef.current) return;
    restoredRef.current = true;
    const link = parseDeepLink(window.location.search);
    if (!link.sheet) return;
    const index = results.sheets.findIndex((s) => s.id === link.sheet);
    if (index < 0) {
      pushToast("This link points to a sheet that is no longer in the project");
      return;
    }
    const target = results.sheets[index];
    setSheetIndex(index);
    const asset = link.asset ? target.assets.find((a) => a.id === link.asset) : undefined;
    if (asset) {
      setSelection({ sheetId: target.id, assetId: asset.id });
      focusOn(asset.bbox);
    } else if (link.ann) {
      setTextSelection({ sheetId: target.id, annotationId: link.ann });
      pendingTextFocusRef.current = link.ann; // its box is known once the text loads
    }
    if (link.view) setViewId(link.view);
  }, [results, pushToast]);

  useEffect(() => {
    if (selectedAnnotation && pendingTextFocusRef.current === selectedAnnotation.id) {
      pendingTextFocusRef.current = null;
      focusOn(selectedAnnotation.bbox);
    }
  }, [selectedAnnotation]);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function setSelectedAsset(sheet: Sheet | null, asset: Asset | null) {
    if (!sheet || !asset) {
      setSelection(null);
      return;
    }
    setSelection({ sheetId: sheet.id, assetId: asset.id });
  }

  const summary = useMemo(() => {
    const counts = { VIOLATES: 0, COMPLIES_WITH: 0, NEEDS_REVIEW: 0 };
    for (const s of sheets) {
      for (const a of s.assets) {
        const worst = worstBoxVerdict(a.verdicts);
        if (worst) counts[worst] += 1;
      }
    }
    return counts;
  }, [sheets]);

  function switchSheet(index: number) {
    setSheetIndex(index);
    setSelection(null); // a selection from another sheet would be invisible
    setTextSelection(null);
    setViewId(null);
  }

  function selectOnCurrentSheet(asset: Asset | null) {
    setSelectedAsset(sheet, asset);
    if (asset) {
      setTextSelection(null);
      setViewId(null);
    }
  }

  function selectText(annotation: Annotation | null) {
    setTextSelection(
      annotation ? { sheetId: annotation.sheet_id, annotationId: annotation.id } : null,
    );
    if (annotation) {
      setSelection(null);
      setViewId(null);
    }
  }

  // A jump keeps the current selection when the target has nothing to select
  // (a schedule row, a sheet), so the panel the reviewer came from stays; a view
  // opens over it, and closing the view brings it back.
  function navigateTo(node: NodeRef) {
    const jump = planJump(node, sheets);
    if (!jump) {
      pushToast("That item is no longer in this project");
      return;
    }
    if (jump.kind === "clause") {
      setRightTab("clauses");
      setFocusClauseId(jump.regulationId);
      return;
    }
    const target = sheets[jump.sheetIndex];
    setSheetIndex(jump.sheetIndex);
    if (jump.assetId) {
      setSelection({ sheetId: target.id, assetId: jump.assetId });
      setTextSelection(null);
      setViewId(null);
    } else if (jump.annotationId) {
      setTextSelection({ sheetId: target.id, annotationId: jump.annotationId });
      setSelection(null);
      setViewId(null);
    } else if (node.label === "Detail") {
      setViewId(node.id);
    }
    focusOn(jump.bbox);
  }

  function locateSelectedAsset() {
    if (!selection || !selectedAsset) return;
    const index = sheets.findIndex((s) => s.id === selection.sheetId);
    if (index < 0) return;
    setSheetIndex(index);
    focusOn(selectedAsset.bbox);
  }

  const toggleHidden = useCallback((key: string) => {
    setHidden((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  // Summary chip → show only this verdict (hide the others); click again clears.
  function onlyVerdict(v: Verdict) {
    const keep = `verdict:${v}`;
    const others = VERDICT_KEYS.filter((k) => k !== keep);
    const alreadyOnly = others.every((k) => hidden.has(k)) && !hidden.has(keep);
    setHidden(alreadyOnly ? new Set() : new Set(others));
  }

  function onSheetKeys(event: React.KeyboardEvent) {
    if (event.key === "ArrowLeft" && sheetIndex > 0) switchSheet(sheetIndex - 1);
    if (event.key === "ArrowRight" && sheetIndex < sheets.length - 1)
      switchSheet(sheetIndex + 1);
  }

  function pickFile(kind: "floorplan" | "codebook") {
    uploadKindRef.current = kind;
    fileInputRef.current?.click();
  }

  function firstDroppedFile(event: React.DragEvent): File | null {
    const files = event.dataTransfer.files;
    if (!files || files.length === 0) return null;
    return files[0] ?? null;
  }

  function onUploadDragOver(event: React.DragEvent, kind: "floorplan" | "codebook") {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    setDragKind(kind);
  }

  function onUploadDragLeave() {
    setDragKind(null);
  }

  async function onUploadDrop(event: React.DragEvent, kind: "floorplan" | "codebook") {
    event.preventDefault();
    setDragKind(null);
    const file = firstDroppedFile(event);
    if (!file) return;
    try {
      await uploadPdf(kind, file);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }

  async function onFileChosen(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      await uploadPdf(uploadKindRef.current, file);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }

  function requestDeleteDocument(documentId: string, filename: string, kind: string) {
    setConfirm({
      title: `Delete ${filename}?`,
      body:
        kind === "codebook"
          ? "Its clauses, extracted constraints, and every verdict against them will be removed."
          : "Its sheets, detected assets, and their verdicts will be removed.",
      onConfirm: async () => {
        try {
          await api.deleteDocument(documentId);
          pushToast(`Deleted ${filename}`);
          refresh();
        } catch (e) {
          setError(String(e));
        }
      },
    });
  }

  // A drawing ingested before the text layer existed: re-read it, then verify.
  async function rereadDrawing() {
    if (!sheet) return;
    try {
      await api.reingestDocument(sheet.document_id);
      setError(null);
      await verify();
    } catch (e) {
      setError(String(e));
    }
  }

  async function submitScale() {
    if (!sheet || !scaleInput.trim()) return;
    try {
      await api.setDocumentScale(sheet.document_id, scaleInput.trim());
      setScaleInput("");
      setError(null);
      await verify(); // re-ingest + re-verify with the manual scale
    } catch (e) {
      setError(String(e));
    }
  }

  const documents = results?.documents ?? [];
  const hasFloorplan = documents.some((doc) => doc.kind === "floorplan");
  const hasCodebook = documents.some((doc) => doc.kind === "codebook");
  const hasRequiredDocs = hasFloorplan && hasCodebook;

  return (
    <main className="flex h-screen flex-col">
      {/* Topbar */}
      <header className="flex h-14 shrink-0 items-center gap-3 border-b border-edge bg-surface-1 px-4">
        <Link
          href="/"
          className="shrink-0 text-ink-dim hover:text-ink"
          aria-label="Back to projects"
        >
          ←
        </Link>
        <nav className="min-w-0 text-ink-dim">
          <Link href="/" className="hover:text-ink">
            Projects
          </Link>
          <span className="mx-1.5">/</span>
          <span className="font-medium text-ink">
            {results?.project.name ?? projectId}
          </span>
        </nav>
        <button
          onClick={() => setPaletteOpen(true)}
          className="ml-2 flex min-w-40 items-center gap-3 rounded-lg border border-edge bg-surface-2 px-3 py-1.5 text-xs text-ink-dim hover:border-accent/60 hover:text-ink"
        >
          <span className="flex-1 text-left">Search the set</span>
          <kbd className="rounded border border-edge px-1 font-sans text-[10px]">Ctrl K</kbd>
        </button>
        <div className="flex-1" />
        {summary.VIOLATES > 0 && (
          <button
            onClick={() => onlyVerdict("VIOLATES")}
            title="Show only violations"
            className="rounded-full bg-fail/15 px-2.5 py-1 text-xs font-medium text-fail hover:bg-fail/25"
          >
            {verdictGlyph("VIOLATES")} {summary.VIOLATES} violation
            {summary.VIOLATES === 1 ? "" : "s"}
          </button>
        )}
        {summary.COMPLIES_WITH > 0 && (
          <button
            onClick={() => onlyVerdict("COMPLIES_WITH")}
            title="Show only passes"
            className="rounded-full bg-pass/15 px-2.5 py-1 text-xs font-medium text-pass hover:bg-pass/25"
          >
            {verdictGlyph("COMPLIES_WITH")} {summary.COMPLIES_WITH} pass
          </button>
        )}
        {summary.NEEDS_REVIEW > 0 && (
          <button
            onClick={() => onlyVerdict("NEEDS_REVIEW")}
            title="Show only needs-review"
            className="rounded-full bg-review/15 px-2.5 py-1 text-xs font-medium text-review hover:bg-review/25"
          >
            {verdictGlyph("NEEDS_REVIEW")} {summary.NEEDS_REVIEW} review
          </button>
        )}
        <button
          onClick={() => pickFile("floorplan")}
          onDragOver={(event) => onUploadDragOver(event, "floorplan")}
          onDrop={(event) => onUploadDrop(event, "floorplan")}
          onDragLeave={onUploadDragLeave}
          className="rounded-lg border border-edge bg-surface-2 px-3 py-1.5 hover:bg-edge"
        >
          + Floor plan
        </button>
        <button
          onClick={() => pickFile("codebook")}
          onDragOver={(event) => onUploadDragOver(event, "codebook")}
          onDrop={(event) => onUploadDrop(event, "codebook")}
          onDragLeave={onUploadDragLeave}
          className="rounded-lg border border-edge bg-surface-2 px-3 py-1.5 hover:bg-edge"
        >
          + Codebook
        </button>
        <button
          onClick={verify}
          disabled={running || documents.length === 0}
          className="flex items-center gap-2 rounded-lg bg-accent px-3.5 py-1.5 font-medium text-surface-0 hover:bg-accent/85 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {running && (
            <span
              aria-hidden
              className="size-3.5 animate-spin rounded-full border-2 border-surface-0/40 border-t-surface-0"
            />
          )}
          {running ? "Verifying…" : "Run verification"}
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept="application/pdf"
          className="hidden"
          onChange={onFileChosen}
          aria-label="Upload PDF document"
        />
      </header>

      {/* Documents strip */}
      {documents.length > 0 && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-edge bg-surface-1 px-4 py-2">
          {documents.map((doc) => (
            <span
              key={doc.id}
              className="inline-flex items-center gap-2 rounded-full border border-edge bg-surface-2 py-1 pr-1.5 pl-3 text-xs"
            >
              <span aria-hidden className="text-ink-dim">
                {KIND_ICON[doc.kind]}
              </span>
              {doc.filename}
              <span
                title={doc.ingested ? "Ingested" : "Awaiting ingestion"}
                className={`size-1.5 rounded-full ${doc.ingested ? "bg-pass" : "bg-ink-dim"}`}
              />
              <button
                aria-label={`Delete ${doc.filename}`}
                onClick={() => requestDeleteDocument(doc.id, doc.filename, doc.kind)}
                className="rounded-full px-1.5 py-0.5 text-ink-dim hover:bg-fail/20 hover:text-fail"
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}

      {/* Persistent error banners */}
      {(error || runError) && (
        <div className="shrink-0 border-b border-fail/40 bg-fail/10 px-4 py-2 text-fail">
          {error ?? runError}
        </div>
      )}
      <RunProgress events={events} />

      {/* Scale entry */}
      {sheet && sheet.scale_in_per_point == null && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-review/40 bg-review/10 px-4 py-2">
          <span className="text-xs font-medium text-review">
            ? Drawing scale not detected — dimensional checks need it
          </span>
          <input
            type="text"
            aria-label="Drawing scale"
            placeholder={'e.g. 1/4" = 1\'-0" or 1:50'}
            value={scaleInput}
            onChange={(e) => setScaleInput(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && submitScale()}
            className="w-64 rounded-lg border border-edge bg-surface-2 px-2.5 py-1 placeholder:text-ink-dim/60 focus:outline-2 focus:outline-accent"
          />
          <button
            onClick={submitScale}
            className="rounded-lg border border-edge bg-surface-2 px-3 py-1 hover:bg-edge"
          >
            Apply scale &amp; re-verify
          </button>
        </div>
      )}

      {/* Workspace */}
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <div className="overflow-x-hidden overflow-y-auto border-r border-edge bg-surface-1">
          {sheets.length > 1 && (
            <div
              role="tablist"
              aria-label="Sheets"
              onKeyDown={onSheetKeys}
              className="sticky top-0 z-10 flex gap-1 overflow-x-auto border-b border-edge bg-surface-1/95 px-3 py-2 backdrop-blur"
            >
              {sheets.map((s, i) => {
                const fails = s.assets.filter((a) =>
                  a.verdicts.some((v) => v.verdict === "VIOLATES"),
                ).length;
                return (
                  <button
                    key={s.id}
                    role="tab"
                    aria-selected={i === sheetIndex}
                    onClick={() => switchSheet(i)}
                    className={`flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-1 text-xs whitespace-nowrap ${
                      i === sheetIndex
                        ? "bg-surface-2 font-medium text-ink"
                        : "text-ink-dim hover:bg-surface-2/60 hover:text-ink"
                    }`}
                  >
                    {s.sheet_number ?? `Sheet ${s.page_number + 1}`}
                    {fails > 0 && (
                      <span className="rounded-full bg-fail/20 px-1.5 text-[10px] font-semibold text-fail">
                        {fails}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          )}

          {sheet ? (
            <PlanViewer
              sheet={sheet}
              selectedAssetId={selectedAsset?.id ?? null}
              onSelectAsset={selectOnCurrentSheet}
              hidden={hidden}
              onToggleHidden={toggleHidden}
              annotations={sheetText}
              textLayer={textLayer}
              onTextLayerChange={setTextLayer}
              selectedAnnotationId={textSelection?.annotationId ?? null}
              onSelectAnnotation={selectText}
              connections={connections}
              focus={focus}
            />
          ) : !hasRequiredDocs ? (
            <div className="flex h-full items-center justify-center p-8">
              <div className="w-full max-w-md rounded-xl border border-dashed border-edge p-8 text-center">
                <h2 className="text-base font-semibold">Empty project</h2>
                <p className="mt-1 text-ink-dim">
                  Add a floor plan and a codebook, then run verification.
                </p>
                <div className="mt-5 grid grid-cols-2 gap-3">
                  <button
                    onClick={() => pickFile("floorplan")}
                    onDragOver={(event) => onUploadDragOver(event, "floorplan")}
                    onDrop={(event) => onUploadDrop(event, "floorplan")}
                    onDragLeave={onUploadDragLeave}
                    className={`rounded-xl border bg-surface-2 px-4 py-6 hover:bg-edge ${
                      dragKind === "floorplan"
                        ? "border-accent ring-2 ring-accent/40"
                        : "border-edge hover:border-accent"
                    }`}
                  >
                    <div aria-hidden className="text-2xl">
                      {KIND_ICON.floorplan}
                    </div>
                    Add or drop a floor plan
                  </button>
                  <button
                    onClick={() => pickFile("codebook")}
                    onDragOver={(event) => onUploadDragOver(event, "codebook")}
                    onDrop={(event) => onUploadDrop(event, "codebook")}
                    onDragLeave={onUploadDragLeave}
                    className={`rounded-xl border bg-surface-2 px-4 py-6 hover:bg-edge ${
                      dragKind === "codebook"
                        ? "border-accent ring-2 ring-accent/40"
                        : "border-edge hover:border-accent"
                    }`}
                  >
                    <div aria-hidden className="text-2xl">
                      {KIND_ICON.codebook}
                    </div>
                    Add or drop a codebook
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <p className="p-6 text-ink-dim">
              No floor plan ingested yet — run verification to analyze uploaded
              documents.
            </p>
          )}

        </div>

        <div className="flex min-h-0 flex-col overflow-hidden bg-surface-1">
          <div className="max-h-[55%] shrink-0 overflow-y-auto">
            {viewId ? (
              <DetailInspector
                context={openView}
                error={openViewError}
                sheetNumberOf={(id) => sheets.find((s) => s.id === id)?.sheet_number ?? null}
                onNavigate={navigateTo}
                onClear={() => setViewId(null)}
              />
            ) : selectedAnnotation && textSelection ? (
              <AnnotationInspector
                annotation={selectedAnnotation}
                sheetNumber={sheets.find((s) => s.id === textSelection.sheetId)?.sheet_number ?? null}
                onNavigate={navigateTo}
                onClear={() => setTextSelection(null)}
              />
            ) : (
              <>
                <AssetInspector
                  asset={selectedAsset}
                  verified={sheets.some((s) => s.assets.some((a) => a.verdicts.length > 0))}
                  onFocusClause={(regId) => {
                    setRightTab("clauses");
                    setFocusClauseId(regId);
                  }}
                  onViewClause={setCodebookView}
                  onLocate={selectedAsset ? locateSelectedAsset : undefined}
                />
                {selectedAsset && (
                  <ExplanationCard
                    key={selectedAsset.id}
                    assetId={selectedAsset.id}
                    onNavigate={navigateTo}
                  />
                )}
                {selectedAsset && (
                  <ConnectionsPanel
                    context={assetContext}
                    error={assetContextError}
                    onNavigate={navigateTo}
                    onViewClause={setCodebookView}
                  />
                )}
              </>
            )}
          </div>
          <div
            role="tablist"
            aria-label="Review views"
            className="flex shrink-0 gap-1 border-b border-edge px-3 py-2"
          >
            {(["clauses", "assets", "text"] as const).map((tab) => (
              <button
                key={tab}
                role="tab"
                aria-selected={rightTab === tab}
                onClick={() => setRightTab(tab)}
                className={`rounded-lg px-3 py-1 text-xs capitalize ${
                  rightTab === tab
                    ? "bg-surface-2 font-medium text-ink"
                    : "text-ink-dim hover:bg-surface-2/60 hover:text-ink"
                }`}
              >
                {tab}
              </button>
            ))}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">
            {rightTab === "clauses" ? (
              <CodePane
                clauses={results?.clauses ?? []}
                documents={documents}
                sheet={sheet}
                selectedAsset={selectedAsset}
                onSelectAsset={selectOnCurrentSheet}
                focusClauseId={focusClauseId}
                onViewClause={setCodebookView}
              />
            ) : rightTab === "assets" ? (
              <AssetIndex
                assets={sheet?.assets ?? []}
                hidden={hidden}
                selectedAssetId={selectedAsset?.id ?? null}
                onSelect={selectOnCurrentSheet}
              />
            ) : (
              <SheetTextIndex
                view={textView}
                onRetry={() => {
                  setTextError(null);
                  setTextRetry((n) => n + 1);
                }}
                selectedAnnotationId={textSelection?.annotationId ?? null}
                onSelect={(annotation) => {
                  selectText(annotation);
                  focusOn(annotation.bbox);
                }}
                onReread={running ? undefined : rereadDrawing}
              />
            )}
          </div>
        </div>
      </div>

      <ConfirmDialog request={confirm} onClose={() => setConfirm(null)} />
      <CodebookModal view={codebookView} onClose={() => setCodebookView(null)} />
      <CommandPalette
        open={paletteOpen}
        projectId={projectId}
        sheets={sheets}
        onClose={() => setPaletteOpen(false)}
        onNavigate={navigateTo}
      />
      <Toasts toasts={toasts} />
    </main>
  );
}
