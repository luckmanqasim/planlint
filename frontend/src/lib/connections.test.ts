import { describe, expect, it } from "vitest";

import { connectionsOnSheet, drawingTree, formatReading, groupTextByRole, phraseGroups } from "./connections";
import { formatInches } from "./verdicts";
import type { Annotation, AnnotationRole, LinkEdge, LinkKind, LinkMethod, NodeRef } from "./types";

function node(id: string, over: Partial<NodeRef> = {}): NodeRef {
  return {
    label: "Annotation", id, title: id, subtitle: "note", text: null, role: null, kind: null,
    type: null, key: null, fields: null, sheet_id: "s1", page_number: 0, bbox: [0, 0, 10, 10],
    document_id: null, ...over,
  };
}

function edge(kind: LinkKind, direction: "in" | "out", method: LinkMethod, far: NodeRef): LinkEdge {
  return { kind, direction, method, confidence: 0.9, rationale: "", node: far };
}

function ann(id: string, role: AnnotationRole, text: string, links: LinkEdge[] = []): Annotation {
  return {
    id, sheet_id: "s1", page_number: 0, text, bbox: [0, 0, 1, 1], role, font_size: 7,
    source: "text-layer", role_source: "rule", confidence: 1, key: null, value: null,
    unit: null, citations: [], refs: [], links,
  };
}

describe("connectionsOnSheet", () => {
  it("draws only links whose far end sits on this sheet", () => {
    const here = edge("ANNOTATES", "in", "leader", node("n1"));
    const elsewhere = edge("REFERS_TO", "out", "registry", node("n2", { sheet_id: "s2" }));
    const clause = edge("CITES", "out", "registry", node("r1", { label: "Regulation", sheet_id: null, bbox: [1, 1, 2, 2] }));
    const boxless = edge("MENTIONS", "in", "key-match", node("n3", { bbox: null }));
    expect(connectionsOnSheet([here, elsewhere, clause, boxless], "s1")).toEqual([
      { bbox: [0, 0, 10, 10], family: "identify", ai: false },
    ]);
  });

  it("colors by link family and dashes AI links", () => {
    const measured = edge("MEASURES", "in", "dimension-line", node("d1"));
    const suggested = edge("ANNOTATES", "in", "ai", node("n1"));
    expect(connectionsOnSheet([measured, suggested], "s1")).toEqual([
      { bbox: [0, 0, 10, 10], family: "measure", ai: false },
      { bbox: [0, 0, 10, 10], family: "identify", ai: true },
    ]);
  });

  it("draws one connector per far end even when several links reach it", () => {
    const far = node("n1");
    const links = [edge("ANNOTATES", "out", "leader", far), edge("MENTIONS", "out", "key-match", far)];
    expect(connectionsOnSheet(links, "s1")).toHaveLength(1);
  });
});

describe("phraseGroups", () => {
  it("groups a text's links by how they read, AI suggestions last", () => {
    const groups = phraseGroups([
      edge("ANNOTATES", "out", "leader", node("a1", { label: "PhysicalAsset" })),
      edge("ANNOTATES", "out", "ai", node("a2", { label: "PhysicalAsset" })),
      edge("CITES", "out", "registry", node("r1", { label: "Regulation" })),
      edge("ANNOTATES", "out", "containment", node("a3", { label: "PhysicalAsset" })),
    ]);
    expect(groups.map((g) => [g.title, g.items.map((e) => e.node.id)])).toEqual([
      ["Describes", ["a1", "a3"]],
      ["Cites", ["r1"]],
      ["Suggested by AI", ["a2"]],
    ]);
  });

  it("is empty for unlinked text", () => {
    expect(phraseGroups([])).toEqual([]);
  });
});

describe("groupTextByRole", () => {
  const linked = edge("ANNOTATES", "out", "leader", node("a1", { label: "PhysicalAsset" }));
  const text = [
    ann("t1", "note", "ALL DOORS 36 IN CLEAR", [linked]),
    ann("t2", "room_name", "BEDROOM"),
    ann("t3", "dimension", "3'-0\""),
    ann("t4", "room_name", "KITCHEN", [linked]),
  ];

  it("groups the sheet's text by role in reading order of importance", () => {
    expect(groupTextByRole(text, "").map((g) => [g.role, g.items.map((a) => a.id)])).toEqual([
      ["room_name", ["t2", "t4"]],
      ["dimension", ["t3"]],
      ["note", ["t1"]],
    ]);
  });

  it("filters case-insensitively by text or role name", () => {
    expect(groupTextByRole(text, "kitch").flatMap((g) => g.items.map((a) => a.id))).toEqual(["t4"]);
    expect(groupTextByRole(text, "Dimension").flatMap((g) => g.items.map((a) => a.id))).toEqual(["t3"]);
  });
});

describe("formatReading", () => {
  it("shows a parsed value in its own unit", () => {
    expect(formatReading(36, "in")).toBe(formatInches(36));
    expect(formatReading(120, "ft2")).toBe("120 ft²");
    expect(formatReading(11.2, "m2")).toBe("11.2 m²");
    expect(formatReading(1 / 12, "ratio")).toBe("1:12 (8.3%)");
    expect(formatReading(5, null)).toBe("5");
  });
});

describe("drawingTree", () => {
  const view = (key: string, depth: number, parent: string | null) => ({
    depth,
    parent,
    node: {
      label: "Detail" as const, id: `detail-${key}`, title: `${key} TITLE`, subtitle: "detail", text: null,
      role: null, kind: "detail", type: null, key, fields: null, sheet_id: "s", page_number: null,
      bbox: null, document_id: null,
    },
  });
  it("puts each view under the view it was reached through, depth first", () => {
    const tree = drawingTree([
      view("1/A3.2", 0, null), view("4/A1.7", 0, null), view("3/A4.3", 2, "1/A3.2"),
      view("1/A4.2", 1, "4/A1.7"), view("4/A4.1", 2, "3/A4.1"), view("3/A4.1", 1, "4/A1.7"),
    ]);
    expect(tree.map(({ item, level }) => [item.node.key, level])).toEqual([
      ["1/A3.2", 0], ["3/A4.3", 1], ["4/A1.7", 0], ["1/A4.2", 1], ["3/A4.1", 1], ["4/A4.1", 2],
    ]);
  });
  it("keeps a view whose parent isn't listed at the top", () => {
    expect(drawingTree([view("5/A4.0", 1, "9/A9.9")]).map(({ level }) => level)).toEqual([0]);
  });
  it("never drops a view, even one whose parents only reach each other", () => {
    const tree = drawingTree([view("1/A1.1", 1, "2/A2.2"), view("2/A2.2", 1, "1/A1.1")]);
    expect(tree.map(({ item }) => item.node.key).sort()).toEqual(["1/A1.1", "2/A2.2"]);
  });
});
