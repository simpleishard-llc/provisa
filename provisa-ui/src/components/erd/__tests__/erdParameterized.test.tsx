// Copyright (c) 2026 Kenneth Stott
// Canary: 4fb831b9-c089-407b-b624-b57f0476c045
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): the ERD leaves parameterized
// tables out by default, with their relationships, and says how many it hid; its Include
// parameterized tables checkbox draws them, the choice is kept in the browser, and a table the
// diagram is centred on is always drawn. ErdPanel is real; the graph it hands its spec to is a
// stand-in that lists the tables and lines it was given and renders its header row.

import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { render } from "../../../test-utils/render";
import type { GraphSpec } from "../../provisa-graph/model";
import type { ListedTable, Relationship } from "../../../types/admin";

vi.mock("../../provisa-graph/ProvisaGraph", () => ({
  ProvisaGraph: ({ graph, header }: { graph: GraphSpec; header: React.ReactNode }) => (
    <div>
      {header}
      <output data-testid="drawn-tables">
        {graph.nodes
          .map((n) => n.id)
          .sort()
          .join(",")}
      </output>
      <output data-testid="drawn-lines">{graph.edges.length}</output>
    </div>
  ),
}));

import { ErdPanelAt } from "../../../test-utils/ErdPanelAt";

const column = (columnName: string, nativeFilterType: string | null = null) => ({
  columnName,
  nativeFilterType,
  isPrimaryKey: false,
  isForeignKey: false,
});
const table = (id: number, columns: ReturnType<typeof column>[]) =>
  ({
    id,
    tableName: `t${id}`,
    domainId: "sales",
    sourceId: "src",
    columns,
    withdrawn: false,
    sourceWithdrawn: false,
  }) as unknown as ListedTable;

// t1 and t2 are plain; t3 is parameterized (a query parameter), and t4 too (a path parameter).
const TABLES = [
  table(1, [column("id")]),
  table(2, [column("id")]),
  table(3, [column("id"), column("_nf_city", "query_param")]),
  table(4, [column("_nf_id", "path_param")]),
];
const rel = (id: number, source: number, target: number) =>
  ({
    id,
    sourceTableId: source,
    targetTableId: target,
    cardinality: "many-to-one",
    cypherType: `R${id}`,
    withdrawn: false,
  }) as unknown as Relationship;
const RELATIONSHIPS = [rel(1, 1, 2), rel(2, 1, 3)];

function open(
  highlightTableIds?: number[],
  tables = TABLES,
  checkedDomains: Set<string> | null = null,
) {
  return render(
    <ErdPanelAt
      tables={tables}
      relationships={RELATIONSHIPS}
      domains={[{ id: "sales", description: "" } as never]}
      checkedDomains={checkedDomains}
      opens={{ table: () => true, relationships: true, entities: true }}
      onTableClick={() => undefined}
      highlightTableIds={highlightTableIds}
    />,
  );
}

const drawn = () => screen.getByTestId("drawn-tables").textContent;

describe("REQ-2174: the ERD and parameterized tables", () => {
  it("leaves them out by default, with their relationships, and says how many", () => {
    open();
    expect(drawn()).toBe("t:1,t:2");
    expect(screen.getByTestId("drawn-lines").textContent).toBe("1");
    const box = screen.getByTestId("erd-include-parameterized") as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(screen.getByTestId("erd-include-parameterized")).toHaveAccessibleName(
      "Include parameterized tables (2)",
    );
    expect(screen.queryByText(/hidden/)).toBeNull();
  });

  it("draws them when the box is checked, and keeps the choice in the browser", () => {
    const { unmount } = open();
    fireEvent.click(screen.getByTestId("erd-include-parameterized"));
    expect(drawn()).toBe("t:1,t:2,t:3,t:4");
    expect(screen.getByTestId("drawn-lines").textContent).toBe("2");
    expect(screen.getByTestId("erd-include-parameterized")).toHaveAccessibleName(
      "Include parameterized tables",
    );
    unmount();

    open();
    expect((screen.getByTestId("erd-include-parameterized") as HTMLInputElement).checked).toBe(
      true,
    );
    expect(drawn()).toBe("t:1,t:2,t:3,t:4");
  });

  it("always draws the parameterized table it is centred on", () => {
    open([3]);
    expect(drawn()).toBe("t:1,t:2,t:3");
    expect(screen.getByTestId("erd-include-parameterized")).toHaveAccessibleName(
      "Include parameterized tables (1)",
    );
  });

  // Amended 2026-12-24, AN OPTION WITH NOTHING TO SHOW IS NOT DRAWN.
  it("draws no option where the diagram has no parameterized table", () => {
    open(undefined, TABLES.slice(0, 2));
    expect(drawn()).toBe("t:1,t:2");
    expect(screen.queryByTestId("erd-include-parameterized")).toBeNull();
  });

  it("draws no option for one in a domain the page's filter leaves out", () => {
    const away = { ...TABLES[2], domainId: "hr" } as ListedTable;
    const { unmount } = open(undefined, [TABLES[0], away], new Set(["sales"]));
    expect(screen.queryByTestId("erd-include-parameterized")).toBeNull();
    unmount();
    open(undefined, [TABLES[0], away], new Set(["sales", "hr"]));
    expect(screen.getByTestId("erd-include-parameterized")).toBeInTheDocument();
  });
});
