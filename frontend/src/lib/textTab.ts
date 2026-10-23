// The Text tab's view of one sheet's text: still loading, loaded, or failed. Loaded
// text always wins — an error from an earlier attempt on the sheet never hides text
// that has since arrived. Loaded text is shown as one flat run of rows (a heading per
// role, then its lines) so a long sheet can be windowed: only the rows in view render.

import type { Annotation, AnnotationRole } from "./types";

export type TextTabView =
  | { kind: "loading" }
  | { kind: "ready"; annotations: Annotation[] }
  | { kind: "error"; message: string };

export function textTabView(
  annotations: Annotation[] | undefined,
  error: { sheetId: string; message: string } | null,
  sheetId: string | null,
): TextTabView {
  if (annotations) return { kind: "ready", annotations };
  if (error && error.sheetId === sheetId) return { kind: "error", message: error.message };
  return { kind: "loading" };
}

export type TextRow =
  | { kind: "group"; key: string; role: AnnotationRole; label: string; count: number }
  | { kind: "text"; key: string; annotation: Annotation };

/** Role groups as rows: each group's heading, then its lines. */
export function textRows(
  groups: { role: AnnotationRole; label: string; items: Annotation[] }[],
): TextRow[] {
  return groups.flatMap((group): TextRow[] => [
    { kind: "group", key: `group:${group.role}`, role: group.role, label: group.label, count: group.items.length },
    ...group.items.map((annotation): TextRow => ({ kind: "text", key: annotation.id, annotation })),
  ]);
}

/** The row showing an annotation, or -1 when it isn't listed (filtered out). */
export function rowIndexOf(rows: TextRow[], annotationId: string | null): number {
  if (!annotationId) return -1;
  return rows.findIndex((row) => row.kind === "text" && row.annotation.id === annotationId);
}
