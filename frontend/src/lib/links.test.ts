import { describe, expect, it } from "vitest";

import {
  evidenceByParameter,
  groupConnections,
  linkPhrase,
  methodLabel,
  nodeKindLabel,
  roleFamily,
} from "./links";
import type { Evidence, LinkEdge, LinkKind, LinkMethod, NodeRef } from "./types";

const KINDS: LinkKind[] = [
  "ANNOTATES", "MEASURES", "KEYED_TO", "DEFINED_BY", "APPLIES_TO",
  "REFERS_TO", "CITES", "CONNECTS", "WITHIN", "MENTIONS",
];
const METHODS: LinkMethod[] = [
  "containment", "leader", "proximity", "key-match", "dimension-line",
  "scope", "geometry", "registry", "ai",
];

function node(id: string): NodeRef {
  return {
    label: "Annotation", id, title: id, subtitle: "note", text: null, role: null, kind: null,
    type: null, key: null, fields: null, sheet_id: "sheet-1", page_number: 0, bbox: [0, 0, 1, 1],
    document_id: null,
  };
}

function edge(kind: LinkKind, direction: "in" | "out", method: LinkMethod, id = kind): LinkEdge {
  return { kind, direction, method, confidence: 0.9, rationale: "", node: node(`${id}-${method}`) };
}

describe("linkPhrase", () => {
  it("reads every link kind from both ends", () => {
    for (const kind of KINDS) {
      for (const direction of ["in", "out"] as const) {
        expect(linkPhrase(kind, direction).length).toBeGreaterThan(0);
      }
    }
  });
  it("says what the other end is to the selected element", () => {
    expect(linkPhrase("DEFINED_BY", "out")).toBe("Defined by");
    expect(linkPhrase("MEASURES", "in")).toBe("Measured from");
    expect(linkPhrase("KEYED_TO", "out")).toBe("Means");
  });
});

describe("methodLabel", () => {
  it("names how every link was made", () => {
    for (const method of METHODS) expect(methodLabel(method).length).toBeGreaterThan(0);
    expect(methodLabel("ai")).toBe("Suggested by AI");
  });
});

describe("groupConnections", () => {
  it("orders groups by what an engineer checks first and keeps AI links apart", () => {
    const groups = groupConnections([
      edge("CONNECTS", "out", "geometry"),
      edge("ANNOTATES", "in", "ai", "note-ai"),
      edge("MEASURES", "in", "dimension-line"),
      edge("ANNOTATES", "in", "proximity"),
      edge("APPLIES_TO", "in", "scope"),
      edge("DEFINED_BY", "out", "key-match"),
    ]);
    expect(groups.map((g) => g.key)).toEqual(["defined", "governed", "measured", "text", "spaces", "ai"]);
    const ai = groups.find((g) => g.key === "ai")!;
    expect(ai.items.map((e) => e.node.id)).toEqual(["note-ai-ai"]);
    const text = groups.find((g) => g.key === "text")!;
    expect(text.items.every((e) => e.method !== "ai")).toBe(true);
  });
  it("omits empty groups", () => {
    expect(groupConnections([])).toEqual([]);
  });
  it("leaves a callout's binding to the views list, keeping a note that applies", () => {
    const callout = edge("APPLIES_TO", "in", "geometry", "bubble");
    callout.node.role = "callout";
    const note = edge("APPLIES_TO", "in", "containment", "see-note");
    note.node.role = "note";
    const groups = groupConnections([callout, note]);
    expect(groups.map((g) => [g.key, g.items.map((e) => e.node.id)])).toEqual([
      ["governed", ["see-note-containment"]],
    ]);
  });
});

describe("evidenceByParameter", () => {
  it("puts the chosen value first and the rivals after it", () => {
    const ev = (source: string, value: number, chosen = false): Evidence => ({
      parameter: "clear_width", value, source, confidence: 0.95, grounded: true, chosen,
      annotation_id: null, definition_id: null, detail_id: null, node: null,
    });
    const rows = evidenceByParameter([ev("dimension-grid", 30), ev("schedule", 36, true), ev("wall-gap", 30)]);
    expect(rows).toHaveLength(1);
    expect(rows[0].chosen?.source).toBe("schedule");
    expect(rows[0].rivals.map((e) => e.source)).toEqual(["dimension-grid", "wall-gap"]);
  });
});

describe("roleFamily", () => {
  it("colors text by what it does on the drawing", () => {
    expect(roleFamily("dimension")).toBe("measure");
    expect(roleFamily("callout")).toBe("reference");
    expect(roleFamily("note")).toBe("identify");
  });
});

describe("nodeKindLabel", () => {
  const base = node("x");
  it("names every kind of node in plain words", () => {
    expect(nodeKindLabel({ ...base, label: "Annotation", role: "room_name" })).toBe("Room name");
    expect(nodeKindLabel({ ...base, label: "PhysicalAsset", type: "door", subtitle: "door" })).toBe("Door");
    expect(nodeKindLabel({ ...base, label: "Definition", kind: "general_note", subtitle: "general_note" })).toBe("General note");
    expect(nodeKindLabel({ ...base, label: "Definition", kind: "door", subtitle: "door" })).toBe("Door schedule");
    expect(nodeKindLabel({ ...base, label: "Definition", kind: null, subtitle: "definition" })).toBe("Spec");
    expect(nodeKindLabel({ ...base, label: "Detail", subtitle: "detail" })).toBe("Detail");
    expect(nodeKindLabel({ ...base, label: "Detail", kind: "section", subtitle: "section" })).toBe("Section");
    expect(nodeKindLabel({ ...base, label: "Detail", kind: "elevation", subtitle: "elevation" })).toBe("Elevation");
    expect(nodeKindLabel({ ...base, label: "Detail", kind: "plan", subtitle: "plan" })).toBe("Plan");
    expect(nodeKindLabel({ ...base, label: "Sheet", subtitle: "sheet" })).toBe("Sheet");
    expect(nodeKindLabel({ ...base, label: "Regulation", subtitle: "clause" })).toBe("Code clause");
  });
});
