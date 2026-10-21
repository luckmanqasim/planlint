import { describe, expect, it } from "vitest";

import { annotationAt, edgeToward, focusZoom, nextTextLayer, textLayerItems } from "./overlay";
import type { Annotation } from "./types";

function ann(id: string, bbox: [number, number, number, number], linked: boolean): Annotation {
  return {
    id, sheet_id: "s", page_number: 0, text: id, bbox, role: "note", font_size: 7,
    source: "text-layer", role_source: "rule", confidence: 1, key: null, value: null,
    unit: null, citations: [], refs: [],
    links: linked
      ? [{ kind: "ANNOTATES", direction: "out", method: "leader", confidence: 0.9, rationale: "",
           node: { label: "PhysicalAsset", id: "a", title: "D1", subtitle: "door", text: null,
                   role: null, kind: null, type: "door", key: null, fields: null,
                   sheet_id: "s", page_number: 0, bbox: [0, 0, 1, 1], document_id: null } }]
      : [],
  };
}

const LINKED = ann("linked", [0, 0, 40, 10], true);
const LOOSE = ann("loose", [100, 0, 140, 10], false);
const INNER = ann("inner", [10, 2, 20, 8], true);

describe("textLayerItems", () => {
  it("shows nothing, only linked text, or everything", () => {
    expect(textLayerItems([LINKED, LOOSE], "off")).toEqual([]);
    expect(textLayerItems([LINKED, LOOSE], "linked").map((a) => a.id)).toEqual(["linked"]);
    expect(textLayerItems([LINKED, LOOSE], "all").map((a) => a.id)).toEqual(["linked", "loose"]);
  });
});

describe("nextTextLayer", () => {
  it("cycles off → linked → all → off", () => {
    expect(nextTextLayer("off")).toBe("linked");
    expect(nextTextLayer("linked")).toBe("all");
    expect(nextTextLayer("all")).toBe("off");
  });
});

describe("annotationAt", () => {
  it("picks the smallest text box under the point", () => {
    expect(annotationAt([LINKED, INNER], 15, 5)?.id).toBe("inner");
    expect(annotationAt([LINKED, INNER], 35, 5)?.id).toBe("linked");
  });
  it("is null away from any text", () => {
    expect(annotationAt([LINKED, INNER], 70, 50)).toBeNull();
  });
});

describe("edgeToward", () => {
  it("leaves a box on the side facing its target", () => {
    expect(edgeToward([0, 0, 10, 10], [20, 4, 30, 6])).toEqual([10, 5]);
    expect(edgeToward([0, 0, 10, 10], [4, 20, 6, 30])).toEqual([5, 10]);
  });
  it("starts from the centre when the target overlaps the box", () => {
    expect(edgeToward([0, 0, 10, 10], [2, 2, 4, 4])).toEqual([3, 3]);
  });
});

describe("focusZoom", () => {
  it("zooms in until small text is readable, within limits", () => {
    // 7 pt text at a 0.5 fit-width scale is 3.5 px tall: zoom to make it ~14 px
    expect(focusZoom(7, 0.5, 1)).toBe(4);
    expect(focusZoom(7, 0.5, 5)).toBe(5); // never zooms back out
    expect(focusZoom(300, 0.5, 1)).toBe(1); // a big box needs no zoom
    expect(focusZoom(1, 0.5, 1, 6)).toBe(6); // capped
  });
});
