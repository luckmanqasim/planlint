// How links turn into what the reviewer sees around a selection: the connectors
// drawn on the current sheet, a piece of text's links grouped by how they read,
// and the sheet's text grouped by role for the Text tab.

import { isAiLink, linkFamily, linkPhrase, roleLabel, type ConnectionGroup } from "./links";
import type { Connection } from "./overlay";
import type { Annotation, AnnotationRole, LinkEdge } from "./types";
import { formatInches } from "./verdicts";

/** Connectors for the canvas: one per far end that sits on `sheetId` with a box.
 * A far end reached by several links draws solid unless every link is an AI
 * suggestion. */
export function connectionsOnSheet(links: LinkEdge[], sheetId: string): Connection[] {
  const byNode = new Map<string, Connection>();
  for (const link of links) {
    const { node } = link;
    if (node.sheet_id !== sheetId || !node.bbox) continue;
    const existing = byNode.get(node.id);
    if (existing) {
      if (!isAiLink(link)) existing.ai = false;
      continue;
    }
    byNode.set(node.id, { bbox: node.bbox, family: linkFamily(link.kind), ai: isAiLink(link) });
  }
  return [...byNode.values()];
}

/** A piece of text's links grouped by how they read from its side ("Describes",
 * "Cites"…), in first-seen order, with AI suggestions kept apart at the end. */
export function phraseGroups(links: LinkEdge[]): ConnectionGroup[] {
  const groups = new Map<string, ConnectionGroup>();
  for (const link of links.filter((l) => !isAiLink(l))) {
    const title = linkPhrase(link.kind, link.direction);
    const group = groups.get(title) ?? { key: title, title, items: [] };
    group.items.push(link);
    groups.set(title, group);
  }
  const suggested = links.filter(isAiLink);
  const result = [...groups.values()];
  if (suggested.length > 0) result.push({ key: "ai", title: "Suggested by AI", items: suggested });
  return result;
}

// The Text tab's order: what names the spaces and openings, the numbers, the
// prose that governs, the pointers elsewhere, then sheet furniture.
const ROLE_ORDER: AnnotationRole[] = [
  "room_name", "room_number", "opening_tag", "dimension", "area", "slope", "level",
  "note", "keynote_tag", "spec_tag", "callout", "code_citation", "grid_label",
  "schedule", "legend", "title", "sheet_number", "title_block", "scale", "revision", "other",
];

/** The sheet's text grouped by role, filtered by a case-insensitive query that
 * matches the text itself or the role's name. */
export function groupTextByRole(
  annotations: Annotation[],
  query: string,
): { role: AnnotationRole; label: string; items: Annotation[] }[] {
  const q = query.trim().toLowerCase();
  const matches = (a: Annotation) =>
    q === "" || a.text.toLowerCase().includes(q) || roleLabel(a.role).toLowerCase().includes(q);
  return ROLE_ORDER.map((role) => ({
    role,
    label: roleLabel(role),
    items: annotations.filter((a) => a.role === role && matches(a)),
  })).filter((group) => group.items.length > 0);
}

const AREA_UNIT: Record<string, string> = { ft2: "ft²", m2: "m²" };

/** A value parsed from drawing text, in the unit it was printed in. Slopes are
 * grade fractions, shown the way drawings print them: rise:run and percent. */
export function formatReading(value: number, unit: string | null): string {
  if (unit === "in") return formatInches(value);
  if (unit && AREA_UNIT[unit]) return `${value} ${AREA_UNIT[unit]}`;
  if (unit === "ratio" && value > 0) {
    const run = Math.round((1 / value) * 10) / 10;
    return `1:${run} (${Math.round(value * 1000) / 10}%)`;
  }
  return unit ? `${value} ${unit}` : `${value}`;
}
