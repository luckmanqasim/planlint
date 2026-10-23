import { describe, expect, it } from "vitest";

import { buildDeepLink, parseDeepLink } from "./deeplink";

describe("parseDeepLink", () => {
  it("reads the selection from the query string", () => {
    expect(parseDeepLink("?sheet=s1&asset=a1&tab=x")).toEqual({ sheet: "s1", asset: "a1", ann: undefined, view: undefined });
    expect(parseDeepLink("?sheet=s1&view=d1").view).toBe("d1");
  });
  it("ignores empty values", () => {
    expect(parseDeepLink("?sheet=&ann=")).toEqual({ sheet: undefined, asset: undefined, ann: undefined, view: undefined });
  });
});

describe("buildDeepLink", () => {
  it("replaces the selection and keeps unrelated parameters", () => {
    expect(buildDeepLink("?tab=x&sheet=old&asset=a1", { sheet: "s2", ann: "n1" })).toBe("?tab=x&sheet=s2&ann=n1");
  });
  it("drops the query string entirely when nothing is selected", () => {
    expect(buildDeepLink("?sheet=s1&asset=a1", {})).toBe("");
  });
  it("round-trips", () => {
    const state = { sheet: "s1", asset: "a 1", ann: undefined, view: "detail-1" };
    expect(parseDeepLink(buildDeepLink("", state))).toEqual(state);
  });
});
