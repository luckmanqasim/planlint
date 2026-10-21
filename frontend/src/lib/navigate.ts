// Where a jump to any node of the link graph lands: which sheet opens, what gets
// selected there, and which box the canvas brings into view — or, for a code
// clause, the clause pane. One rule for connection rows, search hits and links.

import type { NodeRef, Sheet } from "./types";

export type Jump =
  | {
      kind: "sheet";
      sheetIndex: number;
      assetId: string | null;
      annotationId: string | null;
      bbox: number[] | null;
    }
  | { kind: "clause"; regulationId: string };

/** The jump for `node`, or null when its sheet is no longer in the project.
 * Elements and text are selected; schedule rows, notes and details are only
 * brought into view, since the canvas has nothing to select for them. */
export function planJump(node: NodeRef, sheets: Sheet[]): Jump | null {
  if (node.label === "Regulation") return { kind: "clause", regulationId: node.id };
  const sheetIndex = sheets.findIndex((s) => s.id === node.sheet_id);
  if (sheetIndex < 0) return null;
  const assetId =
    node.label === "PhysicalAsset" && sheets[sheetIndex].assets.some((a) => a.id === node.id)
      ? node.id
      : null;
  return {
    kind: "sheet",
    sheetIndex,
    assetId,
    annotationId: node.label === "Annotation" ? node.id : null,
    bbox: node.label === "Sheet" ? null : node.bbox,
  };
}
