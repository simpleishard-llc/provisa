// Copyright (c) 2026 Kenneth Stott
// Canary: 97e1b5d8-46fa-4c03-8d2e-0b6a3f71c9e4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2506: "How do these connect?" on the SQL page's Canvas: cards selected by Shift-click, the
// routes between them in plain words, one previewed and then added; "Not connected" on a card no
// join ties to the rest; and "Keep only matches" for every join at once.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { JoinCanvas } from "../JoinCanvas";
import type { SqlCanvasModel, SqlJoinType, TableRoute } from "../../../api/admin";
import type { ListedTable } from "../../../types/admin";
import { freeSpot, isOnCanvas } from "../tableRoutes";

const canvasApi = vi.hoisted(() => ({ read: vi.fn(), edit: vi.fn(), routes: vi.fn() }));
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchSqlCanvas: canvasApi.read,
  editSqlCanvas: canvasApi.edit,
  fetchTableRoutes: canvasApi.routes,
}));

const table = (id: number, tableName: string, columns: string[]) =>
  ({
    id,
    tableName,
    columns: columns.map((columnName) => ({ columnName })),
  }) as unknown as ListedTable;

const TABLES = [
  table(1, "pets", ["name", "breed_name"]),
  table(2, "animal_breeds", ["name"]),
  table(3, "assignments", ["employee_id", "breed_name"]),
  table(4, "employees", ["id"]),
];

const ROUTE: TableRoute = {
  tables: [
    { tableId: 1, name: "pet_store.pets", alias: "pets", asked: 0 },
    { tableId: 2, name: "shelter.animal_breeds", alias: "animal_breeds", asked: null },
    { tableId: 3, name: "shelter.assignments", alias: "assignments", asked: null },
    { tableId: 4, name: "shelter.employees", alias: "employees", asked: 1 },
  ],
  steps: [
    ["breed_name", "name", "many-to-one"],
    ["name", "breed_name", "one-to-many"],
    ["employee_id", "id", "many-to-one"],
  ].map(([a, b, cardinality], i) => ({
    from: i,
    to: i + 1,
    fromColumns: [a],
    toColumns: [b],
    condition: `${a} = ${b}`,
    cardinality: cardinality as "many-to-one",
    relationships: [],
  })),
};

const LOOSE = "SELECT pets.name FROM pet_store.pets CROSS JOIN shelter.employees";
const joinedSql = (words: string) =>
  `SELECT pets.name FROM pet_store.pets ${words} shelter.animal_breeds ${words} shelter.assignments ${words} shelter.employees`;
const LEFT = joinedSql("LEFT JOIN");
const INNER = joinedSql("JOIN");

function drawn(aliases: string[], type: SqlJoinType | null): SqlCanvasModel {
  return {
    tables: aliases.map((alias, i) => ({
      alias,
      tableId: TABLES.find((tb) => tb.tableName === alias)!.id,
      group: type === null ? i : 0,
      unjoined: type === null,
    })),
    joins:
      type === null
        ? []
        : ROUTE.steps.map((s) => ({
            fromAlias: ROUTE.tables[s.from].alias,
            fromColumn: s.fromColumns[0],
            toAlias: ROUTE.tables[s.to].alias,
            toColumn: s.toColumns[0],
            approved: true,
            joined: ROUTE.tables[s.to].alias,
            type,
          })),
    joinTypes: type === null ? [] : [type],
    columns: [],
    renamed: [],
    expressions: [],
    metric: null,
    also: [],
    editable: true,
    error: null,
  };
}
const ALL = ["pets", "animal_breeds", "assignments", "employees"];
const DRAWN: Record<string, SqlCanvasModel> = {
  [LOOSE]: drawn(["pets", "employees"], null),
  [LEFT]: drawn(ALL, "left"),
  [INNER]: drawn(ALL, "inner"),
};

function Page({ domains = null }: { domains?: ReadonlySet<string> | null }) {
  const [sql, setSql] = useState(LOOSE);
  return (
    <>
      <JoinCanvas
        tables={TABLES}
        metrics={[]}
        sql={sql}
        onSqlChange={setSql}
        domains={domains}
        active
      />
      <pre data-testid="statement">{sql}</pre>
    </>
  );
}

const card = (alias: string) => screen.getByTestId(`canvas-table-card-${alias}`);
const statement = () => screen.getByTestId("statement").textContent;
/** A Shift-click on a column of a card: it selects the card and ticks nothing. */
const shiftClick = (alias: string) =>
  fireEvent.click(card(alias).querySelector("[data-table]")!, { shiftKey: true });

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  canvasApi.read.mockReset().mockImplementation(async (sql: string) => DRAWN[sql]);
  canvasApi.edit.mockReset().mockImplementation(async (_sql: string, edit: { op: string }) => {
    const sql = edit.op === "setJoinTypes" ? INNER : LEFT;
    return { sql, canvas: DRAWN[sql] };
  });
  canvasApi.routes.mockReset().mockResolvedValue({ routes: [ROUTE], cut: false, maxBetween: 5 });
});

describe("REQ-2506 how do these connect", () => {
  it("lists the route in plain words, previews it, adds it, then keeps only matches", async () => {
    const user = userEvent.setup();
    render(<Page />);
    await screen.findByTestId("canvas-table-card-pets");
    shiftClick("pets");
    expect(screen.queryByTestId("join-canvas-ask-connect")).toBeNull();
    shiftClick("employees");
    expect(card("pets")).toHaveAttribute("data-picked", "true");
    expect(canvasApi.edit).not.toHaveBeenCalled();

    await user.click(screen.getByTestId("join-canvas-ask-connect"));
    expect(canvasApi.routes).toHaveBeenCalledWith(
      { tables: [1, 4], domains: null, joined: [] },
      expect.anything(),
    );
    expect(await screen.findByTestId("connect-route-0-tables")).toHaveTextContent(
      "pets → animal_breeds → assignments → employees",
    );
    expect(screen.getByTestId("connect-route-0-meaning")).toHaveTextContent(
      "Each pets row can match many employees rows, through animal_breeds and assignments.",
    );
    expect(statement()).toBe(LOOSE);

    await user.hover(screen.getByTestId("connect-route-0"));
    expect(screen.getByTestId("canvas-preview-animal_breeds")).toBeInTheDocument();
    expect(screen.getByTestId("canvas-preview-assignments")).toBeInTheDocument();
    expect(screen.queryByTestId("canvas-preview-pets")).toBeNull();
    expect(screen.getAllByTestId("canvas-preview-line")).toHaveLength(3);
    const at = screen.getByTestId("canvas-preview-assignments").style.left;
    await user.unhover(screen.getByTestId("connect-route-0"));
    expect(screen.queryByTestId("canvas-preview-animal_breeds")).toBeNull();
    expect(canvasApi.edit).not.toHaveBeenCalled();
    expect(statement()).toBe(LOOSE);

    await user.click(screen.getByTestId("connect-route-0-add"));
    expect(canvasApi.edit).toHaveBeenCalledWith(LOOSE, {
      op: "addRoute",
      type: "left",
      tables: [
        { tableId: 1, alias: "pets" },
        { tableId: 2, alias: null },
        { tableId: 3, alias: null },
        { tableId: 4, alias: "employees" },
      ],
      steps: ROUTE.steps.map(({ from, to, fromColumns, toColumns }) => ({
        from,
        to,
        fromColumns,
        toColumns,
      })),
    });
    await waitFor(() => expect(statement()).toBe(LEFT));
    // Each new card is where it was previewed, and the panel has done its work.
    expect(card("assignments").style.left).toBe(at);
    expect(screen.queryByTestId("connect-panel")).toBeNull();
    expect(screen.queryByTestId("canvas-table-card-not-connected")).toBeNull();

    const only = screen.getByTestId("join-canvas-only-matches");
    expect(only).not.toBeChecked();
    await user.click(only);
    expect(canvasApi.edit).toHaveBeenLastCalledWith(LEFT, { op: "setJoinTypes", type: "inner" });
    await waitFor(() => expect(statement()).toBe(INNER));
    expect(only).toBeChecked();
  });

  it("a card no join ties to the rest says so, and asks for it and the rest of the Canvas", async () => {
    const user = userEvent.setup();
    render(<Page domains={new Set(["shelter"])} />);
    await screen.findByTestId("canvas-table-card-employees");
    const tag = within(card("employees")).getByTestId("canvas-table-card-not-connected");
    expect(tag).toHaveTextContent("Not connected");
    await user.click(tag);
    expect(canvasApi.routes).toHaveBeenCalledWith(
      { tables: [4, 1], domains: ["shelter"], joined: [[0], [1]] },
      expect.anything(),
    );
    expect(await screen.findByTestId("connect-panel")).toHaveTextContent(
      "Every row of this table is paired with every row of the others until it is joined.",
    );
  });

  it("says when nothing connects them, and when the search was cut", async () => {
    const user = userEvent.setup();
    canvasApi.routes.mockResolvedValueOnce({ routes: [], cut: false, maxBetween: 5 });
    render(<Page domains={new Set(["shelter"])} />);
    await screen.findByTestId("canvas-table-card-pets");
    shiftClick("pets");
    shiftClick("employees");
    await user.click(screen.getByTestId("join-canvas-ask-connect"));
    expect(await screen.findByTestId("connect-panel-none")).toHaveTextContent(
      "No approved relationships connect these tables within the selected domains.",
    );
    await user.click(screen.getByTestId("connect-panel-close"));
    canvasApi.routes.mockResolvedValueOnce({ routes: [], cut: true, maxBetween: 5 });
    await user.click(screen.getByTestId("join-canvas-ask-connect"));
    expect(await screen.findByTestId("connect-panel-none")).toHaveTextContent(
      "No connection found with up to 5 tables in between.",
    );
  });

  it("a table joined while Keep only matches is on is joined INNER", async () => {
    const user = userEvent.setup();
    render(<Page />);
    await screen.findByTestId("canvas-table-card-pets");
    await user.click(screen.getByTestId("join-canvas-only-matches"));
    expect(canvasApi.edit).not.toHaveBeenCalled(); // no join to change yet
    fireEvent.drop(screen.getByTestId("join-canvas"), {
      dataTransfer: { getData: (key: string) => (key === "tableId" ? "2" : "") },
    });
    await waitFor(() =>
      expect(canvasApi.edit).toHaveBeenCalledWith(LOOSE, {
        op: "addTable",
        tableId: 2,
        type: "inner",
      }),
    );
  });
});

describe("a route on the Canvas", () => {
  it("is on it when each of its joins is, whichever way it is written", () => {
    const { joins } = DRAWN[LEFT];
    expect(isOnCanvas(ROUTE, ALL, joins)).toBe(true);
    const turned = joins.map((j) => ({
      ...j,
      fromAlias: j.toAlias,
      fromColumn: j.toColumn,
      toAlias: j.fromAlias,
      toColumn: j.fromColumn,
    }));
    expect(isOnCanvas(ROUTE, ALL, turned)).toBe(true);
    expect(isOnCanvas(ROUTE, ALL, joins.slice(1))).toBe(false);
    expect(isOnCanvas(ROUTE, ["pets", null, null, "employees"], joins)).toBe(false);
  });

  it("puts a new card in the nearest free spot, with room for the join type menu", () => {
    const taken = [
      { x: 20, y: 20, w: 200, h: 300 },
      { x: 420, y: 20, w: 200, h: 300 },
    ];
    const at = freeSpot({ x: 220, y: 20 }, { w: 200, h: 100 }, taken, 20);
    // The join type menu at the middle of a line is 102 wide and 28 high: it covers neither card.
    for (const b of taken)
      expect(
        at.x + 200 + 102 <= b.x ||
          b.x + b.w + 102 <= at.x ||
          at.y + 100 + 28 <= b.y ||
          b.y + b.h + 28 <= at.y,
      ).toBe(true);
  });
});
