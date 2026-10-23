import { describe, expect, it } from "vitest";

import { isQuestion, otherCites, runCredit, stepLabel } from "./agents";
import type { AgentStep, NodeRef } from "./types";

function step(kind: AgentStep["kind"], tool = "", summary = ""): AgentStep {
  return { kind, tool, args: {}, summary, seen: [] };
}

describe("isQuestion", () => {
  it("reads questions as questions and lookups as lookups", () => {
    expect(isQuestion("which doors are fire rated")).toBe(true);
    expect(isQuestion("fire doors?")).toBe(true);
    expect(isQuestion("Does D4 comply with 404.2.3")).toBe(true);
    expect(isQuestion("D4")).toBe(false);
    expect(isQuestion("panic hardware")).toBe(false);
    expect(isQuestion("is")).toBe(false);
  });
});

describe("stepLabel", () => {
  it("says what each step of a run did", () => {
    expect(stepLabel(step("tool", "open_asset", "door D2: 2 reading(s)"))).toBe("Opened: door D2: 2 reading(s)");
    expect(stepLabel(step("tool", "search_set", "3 match(es) for “D4”"))).toBe("Searched: 3 match(es) for “D4”");
    expect(stepLabel(step("tool", "elements_near"))).toBe("Looked around");
    expect(stepLabel(step("tool", "open_view", "3/A5.1 DOOR JAMB"))).toBe("Opened drawing: 3/A5.1 DOOR JAMB");
    expect(stepLabel(step("retry", "", "Write a full sentence."))).toBe("Corrected: Write a full sentence.");
    expect(stepLabel(step("answer", "", "D2 was held for review."))).toBe("Answered");
  });
});

describe("runCredit", () => {
  it("credits the model and the lookups, or says it was written without AI", () => {
    expect(runCredit({ model: "gpt-x", lookups: 3, offline: false })).toBe("From 3 lookups by gpt-x");
    expect(runCredit({ model: "gpt-x", lookups: 1, offline: false })).toBe("From 1 lookup by gpt-x");
    expect(runCredit({ model: "offline", lookups: 1, offline: true })).toBe(
      "Written without AI, from the drawing's own record",
    );
  });
});

describe("otherCites", () => {
  it("drops citations of the asset being explained — the reader is already on it", () => {
    const node = (id: string) => ({ id } as unknown as NodeRef);
    expect(otherCites([node("asset-d4"), node("def-d4")], "asset-d4").map((n) => n.id)).toEqual(["def-d4"]);
    expect(otherCites([node("asset-d4")], "asset-d4")).toEqual([]);
  });
});
