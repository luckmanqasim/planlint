// Command palette ordering: hits grouped by what they are, in the order a reviewer
// usually wants them, each numbered in display order so arrow keys walk the list
// exactly as it reads.

import type { NodeLabel, SearchHit } from "./types";

/** The longest query the API takes (it answers 422 beyond this). */
export const MAX_QUERY_LENGTH = 500;

const GROUPS: { label: NodeLabel; title: string }[] = [
  { label: "PhysicalAsset", title: "Elements" },
  { label: "Annotation", title: "Drawing text" },
  { label: "Definition", title: "Schedules and notes" },
  { label: "Detail", title: "Details" },
  { label: "Sheet", title: "Sheets" },
  { label: "Regulation", title: "Code clauses" },
];

export interface HitGroup {
  label: NodeLabel;
  title: string;
  items: (SearchHit & { index: number })[];
}

/** Hits grouped by node label, search rank kept within each group. */
export function groupHits(hits: SearchHit[]): HitGroup[] {
  let index = 0;
  return GROUPS.map(({ label, title }) => ({
    label,
    title,
    items: hits.filter((h) => h.label === label).map((h) => ({ ...h, index: index++ })),
  })).filter((group) => group.items.length > 0);
}

/** The active row after moving `delta` rows, wrapping at both ends. */
export function stepIndex(current: number, delta: number, count: number): number {
  if (count === 0) return 0;
  return (((current + delta) % count) + count) % count;
}
