// Copyright (c) 2026 Kenneth Stott
// Canary: 5c8e2a71-0d39-4b6f-9e14-a3f7b2d6c058
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: a record and a graph widget draw an entity's record by the key a page value holds,
// with the product's own record view and instance graph; with no key they say what to set.

import { describe, expect, it, vi } from "vitest";
import type { AgentBlock } from "../../../api/agents";
import type { BlockProps } from "../../../pages/agents/AgentBlocks";
import { render, screen } from "../../../test-utils/render";

const opened = vi.hoisted(() => [] as [string | null, string | null][]);
vi.mock("../../../pages/context/useEntityRecord", () => ({
  useEntityRecord: (entity: string | null, key: string | null) => {
    opened.push([entity, key]);
    return { state: "loading" };
  },
  useHubGraph: () => ({ graph: { nodes: [] }, problem: null }),
}));
vi.mock("../../../pages/context/RecordView", () => ({
  RecordView: () => <div data-testid="record-view" />,
}));
vi.mock("../../entities/EntityInstanceGraph", () => ({
  EntityInstanceGraph: ({ root }: { root: { entity: string; key: string } }) => (
    <div data-testid="instance-graph">{`${root.entity}:${root.key}`}</div>
  ),
}));

import { GraphWidget, RecordWidget } from "../EntityWidgets";

const FILTER: AgentBlock = {
  widget: "filter",
  width: "whole",
  parameters: { name: "customer_id", label: "", type: "text", options: [], default: null },
};
const drawing = (widget: string): AgentBlock => ({
  widget,
  width: "whole",
  parameters: {
    source: { kind: "entity", name: "customer", sql: "", values: [], by: [] },
    key: "customer_id",
  },
});
const of = (key: string | null) =>
  ({
    page: { layout: [FILTER, drawing("record"), drawing("graph")] },
    values: { customer_id: key },
    onValue: () => {},
    readRows: async () => {
      throw new Error("an entity widget reads no rows");
    },
  }) as unknown as BlockProps["of"];

describe("an entity widget", () => {
  it("draws the record the page value names", () => {
    opened.length = 0;
    render(<RecordWidget block={drawing("record")} of={of("C-7")} />);
    expect(screen.getByTestId("record-view")).toBeInTheDocument();
    expect(opened).toContainEqual(["customer", "C-7"]);
  });

  it("draws the graph around the record the page value names", () => {
    render(<GraphWidget block={drawing("graph")} of={of("C-7")} />);
    expect(screen.getByTestId("instance-graph")).toHaveTextContent("customer:C-7");
  });

  it("says which value to set while the page value has none", () => {
    opened.length = 0;
    render(<RecordWidget block={drawing("record")} of={of(null)} />);
    expect(screen.getByTestId("agent-entity-no-key")).toHaveTextContent(
      "Set Customer id to show a record.",
    );
    expect(opened).toEqual([]);
    render(<GraphWidget block={drawing("graph")} of={of(null)} />);
    expect(screen.queryByTestId("instance-graph")).toBeNull();
  });
});
