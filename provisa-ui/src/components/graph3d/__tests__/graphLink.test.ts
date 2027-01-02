// Copyright (c) 2026 Kenneth Stott
// Canary: 56ded579-6b39-44d3-a0db-480e15133890
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136: what a graph shows, as its link's parameters and back. Every setting is a parameter, so
// one added to a graph and not to its link fails here.

import { describe, expect, it } from "vitest";
import type { LinkSettings } from "../graphLink";
import { clearGraphView, isStep, linkText, readGraphState, writeGraphState } from "../graphLink";
import { PRODUCT_MAP_SCOPE } from "../graphModel";

const ONE: LinkSettings = {
  preset: "taxonomy",
  layers: ["ontology", "columns", "related"],
  orphans: false,
  rotate: true,
  attraction: 1.5,
  grid: true,
  layout: "layered",
  lateral: false,
  domains: ["sales & ops", "hr=eu"],
  edgeTypes: ["KIND_OF"],
  hiddenStatuses: ["draft"],
  tags: ["gold", "für alle"],
  sensitivities: ["pii"],
  flat: false,
  depth: "all",
  includeParameterized: true,
  includeViews: false,
};
/** Each setting at another value: every choice, or none. */
const OTHER: LinkSettings = {
  preset: "ontology",
  layers: [],
  orphans: true,
  rotate: false,
  attraction: 1,
  grid: false,
  layout: "auto",
  lateral: true,
  domains: null,
  edgeTypes: null,
  hiddenStatuses: [],
  tags: [],
  sensitivities: [],
  flat: true,
  depth: "2",
  includeParameterized: false,
  includeViews: true,
};

const there = (settings: LinkSettings, focus: string[], ticked: string[] | "every") => {
  const params = new URLSearchParams("product=c360");
  writeGraphState(params, { settings, focus, search: "" }, ticked, false);
  // As an address carries it.
  return readGraphState(new URLSearchParams(params.toString()), PRODUCT_MAP_SCOPE);
};

describe("a graph's link", () => {
  it.each([
    ["chosen", ONE, ["term:14", "p:a b"], ["sales"]],
    ["every choice, or none", OTHER, [], "every" as const],
    ["no domain, no edge type", { ...OTHER, domains: [], edgeTypes: [] }, [], []],
  ])("reads back as it was written: %s", (_, settings, focus, ticked) => {
    expect(there(settings, focus, ticked)).toEqual({
      link: { settings, focus, ticked },
      refused: [],
    });
  });

  it("states nothing it does not name", () => {
    expect(readGraphState(new URLSearchParams("graph=term:1&term=2"), PRODUCT_MAP_SCOPE)).toEqual({
      link: { settings: {}, focus: null, ticked: null },
      refused: [],
    });
  });

  it("is a step for a choice, and none for the domains, attraction or search passing by", () => {
    const text = (params: string) => linkText(new URLSearchParams(params), true);
    expect(isStep(text("g.view=2d"), text("g.view=3d"))).toBe(true);
    expect(isStep(text("g.domains=a"), text("g.every=domains"))).toBe(true);
    expect(isStep(text("g.attraction=1"), text("g.attraction=2"))).toBe(false);
    expect(isStep(text("g.every=ticked"), text("g.ticked=hr"))).toBe(false);
    expect(isStep(text("search=a"), text("search=ab"))).toBe(false);
  });

  it("closed, leaves the page's own parameters", () => {
    const params = new URLSearchParams("product=c360&search=x&graph=p:c360&g.view=2d");
    clearGraphView(params);
    expect(params.toString()).toBe("product=c360&search=x");
    const own = new URLSearchParams("panel=graph&search=x&g.view=2d&g.focus=");
    clearGraphView(own);
    expect(own.toString()).toBe("");
  });
});
