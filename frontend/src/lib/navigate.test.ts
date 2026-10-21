import { describe, expect, it } from "vitest";

import { planJump } from "./navigate";
import type { Asset, NodeRef, Sheet } from "./types";

function sheet(id: string, assetIds: string[] = []): Sheet {
  return {
    id, document_id: "doc", page_number: 0, width: 100, height: 100, scale_text: null,
    scale_in_per_point: null, sheet_number: id.toUpperCase(), title: null,
    assets: assetIds.map((a) => ({ id: a }) as Asset),
  };
}

function ref(label: NodeRef["label"], id: string, over: Partial<NodeRef> = {}): NodeRef {
  return {
    label, id, title: id, subtitle: "", text: null, role: null, kind: null, type: null,
    key: null, fields: null, sheet_id: "s2", page_number: 1, bbox: [1, 2, 3, 4],
    document_id: "doc", ...over,
  };
}

const SHEETS = [sheet("s1"), sheet("s2", ["a1"])];

describe("planJump", () => {
  it("selects an element on its own sheet and focuses it", () => {
    expect(planJump(ref("PhysicalAsset", "a1"), SHEETS)).toEqual({
      kind: "sheet", sheetIndex: 1, assetId: "a1", annotationId: null, bbox: [1, 2, 3, 4],
    });
  });

  it("selects a piece of text", () => {
    expect(planJump(ref("Annotation", "t1"), SHEETS)).toEqual({
      kind: "sheet", sheetIndex: 1, assetId: null, annotationId: "t1", bbox: [1, 2, 3, 4],
    });
  });

  it("only focuses schedule rows, notes and details", () => {
    for (const label of ["Definition", "Detail"] as const) {
      expect(planJump(ref(label, "x"), SHEETS)).toEqual({
        kind: "sheet", sheetIndex: 1, assetId: null, annotationId: null, bbox: [1, 2, 3, 4],
      });
    }
  });

  it("opens a sheet without a focus box", () => {
    expect(planJump(ref("Sheet", "s1", { sheet_id: "s1", bbox: null }), SHEETS)).toEqual({
      kind: "sheet", sheetIndex: 0, assetId: null, annotationId: null, bbox: null,
    });
  });

  it("sends a code clause to the clause pane", () => {
    expect(planJump(ref("Regulation", "r1", { sheet_id: null }), SHEETS)).toEqual({
      kind: "clause", regulationId: "r1",
    });
  });

  it("does not select an element its sheet no longer has", () => {
    expect(planJump(ref("PhysicalAsset", "gone"), SHEETS)).toMatchObject({ assetId: null });
  });

  it("is null when the target's sheet is not in the project", () => {
    expect(planJump(ref("Annotation", "t1", { sheet_id: "deleted" }), SHEETS)).toBeNull();
  });
});
