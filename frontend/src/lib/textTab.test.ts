import { describe, expect, it } from "vitest";

import { textTabView } from "./textTab";
import type { Annotation } from "./types";

function ann(id: string, text = id): Annotation {
  return {
    id, sheet_id: "s1", page_number: 0, text, bbox: [0, 0, 1, 1], role: "note", font_size: 7,
    source: "text-layer", role_source: "rule", confidence: 1, key: null, value: null,
    unit: null, citations: [], refs: [], links: [],
  };
}

describe("textTabView", () => {
  it("shows loaded text even when an earlier attempt on the sheet failed", () => {
    const text = [ann("a1")];
    expect(textTabView(text, { sheetId: "s1", message: "500" }, "s1")).toEqual({
      kind: "ready",
      annotations: text,
    });
  });

  it("shows the sheet's own error while its text is missing", () => {
    expect(textTabView(undefined, { sheetId: "s1", message: "500 boom" }, "s1")).toEqual({
      kind: "error",
      message: "500 boom",
    });
  });

  it("is loading when the only error belongs to another sheet", () => {
    expect(textTabView(undefined, { sheetId: "s2", message: "500" }, "s1")).toEqual({ kind: "loading" });
    expect(textTabView(undefined, null, "s1")).toEqual({ kind: "loading" });
  });
});
