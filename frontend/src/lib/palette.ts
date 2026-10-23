// Command palette ordering: hits grouped by what they are, in the order a reviewer
// usually wants them, each numbered in display order so arrow keys walk the list
// exactly as it reads. In Ask mode the answer's citations lead the list.

import type { NodeLabel, NodeRef, SearchHit } from "./types";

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
  label: NodeLabel | "cited";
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

/** The groups with the answer's citations first ("Cited in the answer"), every row
 * renumbered so the keyboard walks them in display order. */
export function withAnswerCites(groups: HitGroup[], cites: NodeRef[]): HitGroup[] {
  if (cites.length === 0) return groups;
  let index = 0;
  const cited: HitGroup = {
    label: "cited",
    title: "Cited in the answer",
    items: cites.map((node) => ({ snippet: "", score: 0, via: [], ...node, index: index++ })),
  };
  return [
    cited,
    ...groups.map((group) => ({ ...group, items: group.items.map((h) => ({ ...h, index: index++ })) })),
  ];
}
