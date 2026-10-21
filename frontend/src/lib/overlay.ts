// Pure geometry and filtering behind the plan canvas's link layer — which text is
// shown, which text box a click lands on, where a connector leaves one box and
// meets another, and how far to zoom so a jumped-to piece of text is readable.
// Kept out of PlanViewer so the decisions are testable without a canvas.

import type { LinkFamily } from "./links";
import type { Annotation } from "./types";

/** off: no text drawn; linked: only text that links to something; all: every line. */
export type TextLayer = "off" | "linked" | "all";

/** A connector drawn from the selected element to something linked to it on the
 * same sheet. AI-suggested links draw dashed. */
export interface Connection {
  bbox: number[];
  family: LinkFamily;
  ai: boolean;
}

/** A box to bring into view and pulse once; `nonce` makes repeat jumps re-fire. */
export interface FocusTarget {
  bbox: number[];
  nonce: number;
}

type Box = readonly [number, number, number, number] | readonly number[];

export function textLayerItems(annotations: Annotation[], mode: TextLayer): Annotation[] {
  if (mode === "off") return [];
  if (mode === "linked") return annotations.filter((a) => a.links.length > 0);
  return annotations;
}

export function nextTextLayer(mode: TextLayer): TextLayer {
  return mode === "off" ? "linked" : mode === "linked" ? "all" : "off";
}

function area(box: Box): number {
  return Math.max(0, box[2] - box[0]) * Math.max(0, box[3] - box[1]);
}

/** The smallest shown text box containing the point (sheet coordinates), padded
 * a little so thin single-line text is easy to hit. */
export function annotationAt(
  annotations: Annotation[],
  x: number,
  y: number,
  pad = 2,
): Annotation | null {
  let best: Annotation | null = null;
  for (const a of annotations) {
    const [x0, y0, x1, y1] = a.bbox;
    if (x >= x0 - pad && x <= x1 + pad && y >= y0 - pad && y <= y1 + pad) {
      if (best === null || area(a.bbox) < area(best.bbox)) best = a;
    }
  }
  return best;
}

/** Where a connector leaves `from`: the point on its edge nearest the centre of
 * `toward` (its own centre when the two overlap there). */
export function edgeToward(from: Box, toward: Box): [number, number] {
  const cx = (toward[0] + toward[2]) / 2;
  const cy = (toward[1] + toward[3]) / 2;
  return [Math.min(Math.max(cx, from[0]), from[2]), Math.min(Math.max(cy, from[1]), from[3])];
}

/** The zoom (relative to fit-width) that makes a jumped-to box at least
 * `targetPx` tall, never zooming out from `current` and capped at `max`. */
export function focusZoom(
  boxHeight: number,
  fitScale: number,
  current: number,
  max = 6,
  targetPx = 14,
): number {
  const needed = targetPx / Math.max(boxHeight * fitScale, 0.0001);
  return Math.min(max, Math.max(current, Math.round(needed * 4) / 4));
}
