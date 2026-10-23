// The Text tab's view of one sheet's text: still loading, loaded, or failed. Loaded
// text always wins — an error from an earlier attempt on the sheet never hides text
// that has since arrived.

import type { Annotation } from "./types";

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
