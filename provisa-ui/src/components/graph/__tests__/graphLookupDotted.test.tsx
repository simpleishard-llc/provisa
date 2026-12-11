// Copyright (c) 2026 Kenneth Stott
// Canary: 7c1d4e9a-52b8-4f3a-9e60-1b8a3d7f2c45
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (amended 2026-12-10, LOOKUP DRAWS DOTTED): in the 2D graph a lookup relationship is
// drawn with a dotted line and the legend says so; identity, hierarchical and related stay solid;
// a line style the user set on a type still wins.

import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { graphTokens } from "../../provisa-graph/tokens";
import { buildGraphStylesheet } from "../graph-stylesheet";
import { lookupRelTypes, relLine } from "../graph-lines";
import { EdgeKindLegend } from "../EdgeKindLegend";
import type { Relationship, RelationKind } from "../../../types/admin";

const rel = (cypherType: string | null, relationKind: RelationKind) =>
  ({ cypherType, relationKind }) as Relationship;

const RELS = [
  rel("USES_CODE", "lookup"),
  rel("SAME_AS", "identity"),
  rel("PARENT_OF", "hierarchical"),
  rel("RELATES_TO", "related"),
  rel(null, "lookup"),
];

type Rule = { selector: string; style: Record<string, unknown> };

/** The line style the page's stylesheet draws each edge type in. */
function drawn(overrides: Record<string, { width: number; style: "solid" | "dashed" | "dotted" }>) {
  const rules = buildGraphStylesheet(
    {
      colorOverridesRef: { current: {} },
      sizeOverridesRef: { current: {} },
      labelPropertyRef: { current: {} },
      relLineOverridesRef: { current: overrides },
      lookupTypesRef: { current: lookupRelTypes(RELS) },
    },
    graphTokens(false),
  ) as Rule[];
  const edge = rules.find((r) => r.selector === "edge");
  expect(edge).toBeDefined();
  const lineStyle = edge!.style["line-style"] as (ele: unknown) => string;
  return (type: string) =>
    lineStyle({ data: (key: string) => (key === "label" ? type : undefined) });
}

describe("a lookup relationship draws dotted", () => {
  it("lists the Cypher types of lookup relationships only", () => {
    expect([...lookupRelTypes(RELS)]).toEqual(["USES_CODE"]);
  });

  it("draws lookup dotted and identity, hierarchical and related solid", () => {
    const style = drawn({});
    expect(style("USES_CODE")).toBe("dotted");
    expect(style("SAME_AS")).toBe("solid");
    expect(style("PARENT_OF")).toBe("solid");
    expect(style("RELATES_TO")).toBe("solid");
  });

  it("keeps a line style the user set on the type", () => {
    const style = drawn({ USES_CODE: { width: 3, style: "dashed" } });
    expect(style("USES_CODE")).toBe("dashed");
  });

  it("gives the line menu the same default", () => {
    const lookups = lookupRelTypes(RELS);
    expect(relLine("USES_CODE", {}, lookups)).toEqual({ width: 1.5, style: "dotted" });
    expect(relLine("SAME_AS", {}, lookups)).toEqual({ width: 1.5, style: "solid" });
    expect(relLine("USES_CODE", { USES_CODE: { width: 2, style: "solid" } }, lookups)).toEqual({
      width: 2,
      style: "solid",
    });
  });
});

describe("the legend keys the dotted line", () => {
  it("says a dotted line is a lookup when one is drawn", () => {
    render(<EdgeKindLegend drawsLookup />);
    const entry = screen.getByTestId("edge-kind-legend-lookup");
    expect(entry.textContent).toContain("Lookup");
    expect(entry.querySelector("line")?.getAttribute("stroke-dasharray")).not.toBeNull();
  });

  it("is absent when no lookup is drawn", () => {
    render(<EdgeKindLegend drawsLookup={false} />);
    expect(screen.queryByTestId("edge-kind-legend-lookup")).toBeNull();
  });
});
