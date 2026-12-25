// Copyright (c) 2026 Kenneth Stott
// Canary: 0919dc49-3b40-4775-bc9b-7f977d2f5ae5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2168: one column of a Cypher UNION holds a node in one row and a relationship in another; the
// graph draws both, and the table shows each.

import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { drawnElements } from "../graph-drawing";
import { TableView } from "../TableView";

const node = (label: string, id: number) => ({
  id,
  label,
  tableLabel: label.split(":")[1],
  properties: { id },
});
const rows = [
  { entity: "node", n: node("Entities:PetValues", 1) },
  {
    entity: "relationship",
    n: {
      identity: 7,
      start: 2,
      end: 3,
      type: "TREATED_BY",
      properties: { reason: "checkup" },
      startNode: node("PetStore:Pets", 2),
      endNode: node("PetStore:Vets", 3),
    },
  },
];

describe("a column of nodes and relationships", () => {
  it("is drawn as both", () => {
    const { nodes, edges } = drawnElements({ rows, graph_columns: { n: "node" } }, 300);
    expect([...nodes.values()].map((n) => n.label)).toEqual([
      "Entities:PetValues",
      "PetStore:Pets",
      "PetStore:Vets",
    ]);
    expect([...edges.values()].map((e) => e.type)).toEqual(["TREATED_BY"]);
  });

  it("is listed as both in the table", () => {
    render(
      <MantineProvider>
        <TableView
          columns={["entity", "n"]}
          rows={rows}
          colWidths={[100, 100]}
          setColWidths={() => {}}
        />
      </MantineProvider>,
    );
    const table = screen.getByTestId("table-view-table");
    expect(table.textContent).toContain('"label":"Entities:PetValues"');
    expect(table.textContent).toContain('"type":"TREATED_BY"');
  });
});
