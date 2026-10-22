import { describe, expect, it } from "vitest";

import { groupHits, stepIndex, withAnswerCites } from "./palette";
import type { NodeLabel, SearchHit } from "./types";

function hit(id: string, label: NodeLabel, score = 1): SearchHit {
  return {
    label, id, title: id, subtitle: "", text: null, role: null, kind: null, type: null,
    key: null, fields: null, sheet_id: "s1", page_number: 0, bbox: [0, 0, 1, 1],
    document_id: null, snippet: id, score, via: ["keyword"],
  };
}

describe("groupHits", () => {
  it("groups hits by what they are, elements first, keeping rank within a group", () => {
    const groups = groupHits([
      hit("clause", "Regulation"),
      hit("text-a", "Annotation"),
      hit("door", "PhysicalAsset"),
      hit("text-b", "Annotation"),
      hit("row", "Definition"),
    ]);
    expect(groups.map((g) => [g.title, g.items.map((h) => h.id)])).toEqual([
      ["Elements", ["door"]],
      ["Drawing text", ["text-a", "text-b"]],
      ["Schedules and notes", ["row"]],
      ["Code clauses", ["clause"]],
    ]);
  });

  it("numbers hits in display order so the keyboard walks them top to bottom", () => {
    const groups = groupHits([hit("t", "Annotation"), hit("d", "PhysicalAsset")]);
    expect(groups.flatMap((g) => g.items.map((h) => [h.id, h.index]))).toEqual([
      ["d", 0],
      ["t", 1],
    ]);
  });
});

describe("stepIndex", () => {
  it("moves through the list and wraps at both ends", () => {
    expect(stepIndex(0, 1, 3)).toBe(1);
    expect(stepIndex(2, 1, 3)).toBe(0);
    expect(stepIndex(0, -1, 3)).toBe(2);
  });
  it("stays put on an empty list", () => {
    expect(stepIndex(0, 1, 0)).toBe(0);
  });
});

describe("withAnswerCites", () => {
  it("puts the answer's citations first and renumbers everything after them", () => {
    const groups = groupHits([hit("t", "Annotation"), hit("d", "PhysicalAsset")]);
    const cited = withAnswerCites(groups, [hit("r", "Regulation"), hit("d", "PhysicalAsset")]);
    expect(cited.map((g) => [g.title, g.items.map((h) => [h.id, h.index])])).toEqual([
      ["Cited in the answer", [["r", 0], ["d", 1]]],
      ["Elements", [["d", 2]]],
      ["Drawing text", [["t", 3]]],
    ]);
    expect(withAnswerCites(groups, [])).toEqual(groups);
  });
});
