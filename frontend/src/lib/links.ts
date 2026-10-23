// Single source of truth for how the link graph presents: what a piece of drawing
// text is (its role), how a link reads from the selected element's side, how it
// was established, and which color family it draws in. Colors come from the CSS
// theme tokens (like lib/verdicts.ts) so canvas strokes and Tailwind classes agree.

import { assetTypeLabel } from "./assets";
import type {
  AnnotationRole,
  Evidence,
  LinkEdge,
  LinkKind,
  LinkMethod,
  NodeRef,
} from "./types";

/** identify: text that names or describes an element; measure: text that carries
 * one of its measurements; reference: pointers elsewhere (sheets, codes); space:
 * plan topology between elements. */
export type LinkFamily = "identify" | "measure" | "reference" | "space";

const ROLE_LABEL: Record<AnnotationRole, string> = {
  title: "Drawing title",
  sheet_number: "Sheet number",
  title_block: "Title block",
  scale: "Scale",
  dimension: "Dimension",
  area: "Area",
  slope: "Slope",
  level: "Level",
  room_name: "Room name",
  room_number: "Room number",
  opening_tag: "Door or window tag",
  spec_tag: "Finish or fixture code",
  keynote_tag: "Keynote",
  callout: "Detail callout",
  grid_label: "Grid line",
  code_citation: "Code citation",
  note: "Note",
  schedule: "Schedule text",
  legend: "Legend",
  revision: "Revision",
  other: "Other text",
};

export function roleLabel(role: AnnotationRole): string {
  return ROLE_LABEL[role] ?? "Text";
}

// Specs carry no definition kind of their own, hence the "definition" fallback.
const DEFINITION_KIND: Record<string, string> = {
  door: "Door schedule",
  window: "Window schedule",
  room: "Room schedule",
  keynote: "Keynote",
  general_note: "General note",
  fixture: "Fixture spec",
  finish: "Finish spec",
  material: "Material spec",
  definition: "Spec",
};

const LABEL_KIND: Record<string, string> = {
  Detail: "Detail",
  Sheet: "Sheet",
  Regulation: "Code clause",
};

// A numbered drawing on a sheet, by what its title says it is.
const VIEW_KIND: Record<string, string> = {
  plan: "Plan",
  section: "Section",
  elevation: "Elevation",
  schedule: "Schedule",
  detail: "Detail",
};

export function viewKindLabel(kind: string | null): string {
  return VIEW_KIND[kind ?? ""] ?? "Detail";
}

/** What kind of thing a node is, in plain words ("Room name", "Door schedule"). */
export function nodeKindLabel(node: NodeRef): string {
  if (node.label === "Annotation" && node.role) return roleLabel(node.role as AnnotationRole);
  if (node.label === "Detail") return viewKindLabel(node.kind);
  if (node.label === "PhysicalAsset") return assetTypeLabel(node.type ?? "other");
  if (node.label === "Definition") return DEFINITION_KIND[node.kind ?? node.subtitle] ?? "Spec";
  return LABEL_KIND[node.label] ?? node.subtitle;
}

const MEASURE_ROLES = new Set<AnnotationRole>(["dimension", "area", "slope", "level"]);
const REFERENCE_ROLES = new Set<AnnotationRole>(["callout", "code_citation", "sheet_number"]);

/** The color family a piece of text draws in on the canvas. */
export function roleFamily(role: AnnotationRole): LinkFamily {
  if (MEASURE_ROLES.has(role)) return "measure";
  if (REFERENCE_ROLES.has(role)) return "reference";
  return "identify";
}

export function linkFamily(kind: LinkKind): LinkFamily {
  if (kind === "MEASURES") return "measure";
  if (kind === "REFERS_TO" || kind === "CITES") return "reference";
  if (kind === "CONNECTS" || kind === "WITHIN") return "space";
  return "identify";
}

const FAMILY_TOKEN: Record<LinkFamily, string> = {
  identify: "--color-link",
  measure: "--color-measure",
  reference: "--color-accent",
  space: "--color-ink-dim",
};

const FAMILY_FALLBACK: Record<LinkFamily, string> = {
  identify: "#b49cff",
  measure: "#67d8ee",
  reference: "#5b8cff",
  space: "#98a1b3",
};

const colorCache = new Map<LinkFamily, string>();

/** Resolved CSS color for a link family (client-only; falls back during SSR). */
export function familyColor(family: LinkFamily): string {
  const cached = colorCache.get(family);
  if (cached) return cached;
  if (typeof window === "undefined") return FAMILY_FALLBACK[family];
  const value = getComputedStyle(document.documentElement)
    .getPropertyValue(FAMILY_TOKEN[family])
    .trim();
  const color = value || FAMILY_FALLBACK[family];
  colorCache.set(family, color);
  return color;
}

/** Tailwind text class for a family — for chips and row markers in the DOM. */
export function familyTextClass(family: LinkFamily): string {
  return family === "identify"
    ? "text-link"
    : family === "measure"
      ? "text-measure"
      : family === "reference"
        ? "text-accent"
        : "text-ink-dim";
}

// What the far end is, read from the selected node's side: "out" when the
// selected node is the link's source, "in" when it is the target.
const PHRASE: Record<LinkKind, { out: string; in: string }> = {
  ANNOTATES: { out: "Describes", in: "Text about it" },
  MEASURES: { out: "Measures", in: "Measured from" },
  KEYED_TO: { out: "Means", in: "Tagged by" },
  DEFINED_BY: { out: "Defined by", in: "Defines" },
  APPLIES_TO: { out: "Applies to", in: "Governed by" },
  REFERS_TO: { out: "Points to", in: "Referenced by" },
  CITES: { out: "Cites", in: "Cited by" },
  CONNECTS: { out: "Opens into", in: "Opening" },
  WITHIN: { out: "Inside", in: "Contains" },
  MENTIONS: { out: "Mentions", in: "Mentioned in" },
};

export function linkPhrase(kind: LinkKind, direction: "in" | "out"): string {
  return PHRASE[kind]?.[direction] ?? "Linked";
}

const METHOD_LABEL: Record<LinkMethod, string> = {
  containment: "Printed inside it",
  leader: "Leader line",
  proximity: "Printed beside it",
  "key-match": "Same mark",
  "dimension-line": "Dimension line",
  scope: "Note scope",
  geometry: "Plan geometry",
  registry: "Sheet index",
  ai: "Suggested by AI",
};

/** How a link was established, in words a reviewer can weigh. */
export function methodLabel(method: LinkMethod): string {
  return METHOD_LABEL[method] ?? method;
}

export function isAiLink(edge: { method: LinkMethod }): boolean {
  return edge.method === "ai";
}

export interface ConnectionGroup {
  key: string;
  title: string;
  items: LinkEdge[];
}

// Groups for an element's connections, in the order an engineer checks them:
// what it is, what governs it, where its numbers came from, the text around it,
// where it sits, what else names it, and finally what the AI suggested. A callout
// that applies a view to the element is listed with that view (the panel's
// drawings list, with its reason), not here a second time.
const GROUPS: { key: string; title: string; match: (e: LinkEdge) => boolean }[] = [
  { key: "defined", title: "Defined by", match: (e) => e.kind === "DEFINED_BY" && e.direction === "out" },
  {
    key: "governed",
    title: "Notes that apply",
    match: (e) => e.kind === "APPLIES_TO" && e.direction === "in" && e.node.role !== "callout",
  },
  { key: "measured", title: "Measured from", match: (e) => e.kind === "MEASURES" && e.direction === "in" },
  { key: "text", title: "Text on the drawing", match: (e) => e.kind === "ANNOTATES" && e.direction === "in" },
  { key: "spaces", title: "Spaces", match: (e) => e.kind === "CONNECTS" || e.kind === "WITHIN" },
  { key: "mentioned", title: "Mentioned in", match: (e) => e.kind === "MENTIONS" && e.direction === "in" },
  { key: "points", title: "Points to", match: (e) => e.kind === "REFERS_TO" || e.kind === "CITES" },
];

/** An element's links grouped for the Connections panel. AI-suggested links are
 * kept apart, in their own group, so a reviewer never mistakes one for a rule. */
export function groupConnections(links: LinkEdge[]): ConnectionGroup[] {
  const ruled = links.filter((e) => !isAiLink(e));
  const groups: ConnectionGroup[] = GROUPS.map(({ key, title, match }) => ({
    key,
    title,
    items: ruled.filter(match),
  }));
  groups.push({ key: "ai", title: "Suggested by AI", items: links.filter(isAiLink) });
  return groups.filter((g) => g.items.length > 0);
}

const PARAMETER_LABEL: Record<string, string> = {
  clear_width: "Clear width",
  area_m2: "Floor area",
  opening_height: "Opening height",
  threshold_height: "Threshold height",
  maneuvering_clearance: "Maneuvering clearance",
  slope: "Slope",
  riser_height: "Riser height",
  tread_depth: "Tread depth",
  landing_length: "Landing length",
};

export function parameterLabel(parameter: string): string {
  return PARAMETER_LABEL[parameter] ?? parameter.replace(/_/g, " ");
}

const SOURCE_LABEL: Record<string, string> = {
  schedule: "Schedule",
  "dimension-grid": "Dimension line",
  label: "Label beside it",
  "wall-gap": "Wall opening",
  "raster-gap": "Scanned opening",
  segment: "Longest line (estimate)",
  "detail-grid": "Detail dimension",
  "detail-vlm": "Detail, read and verified",
  elevation: "Elevation",
  "printed-area": "Printed area",
  "raster-fill": "Scanned room fill",
  "slope-label": "Slope label",
};

/** Where a measurement came from, in plain words. */
export function sourceLabel(source: string): string {
  return SOURCE_LABEL[source] ?? source;
}

/** Evidence grouped per parameter: the value the checker used, then its rivals. */
export function evidenceByParameter(
  evidence: Evidence[],
): { parameter: string; chosen: Evidence | null; rivals: Evidence[] }[] {
  const byParameter = new Map<string, Evidence[]>();
  for (const e of evidence) {
    byParameter.set(e.parameter, [...(byParameter.get(e.parameter) ?? []), e]);
  }
  return [...byParameter.entries()].map(([parameter, items]) => ({
    parameter,
    chosen: items.find((e) => e.chosen) ?? null,
    rivals: items.filter((e) => !e.chosen),
  }));
}
