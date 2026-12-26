// Copyright (c) 2026 Kenneth Stott
// Canary: 5e2d8b71-3a4f-4c96-b0e8-9d1f6a2c7b43
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2429: the Canvas and the SQL never disagree. The Canvas shows what the server reads of the
// statement, and each Canvas edit is an edit of the statement the server writes back.

import { useState } from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, createEvent } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { JoinCanvas } from "../JoinCanvas";
import type { SqlCanvasModel } from "../../../api/admin";
import type { ListedTable } from "../../../types/admin";
import { CARD_HEADER_H, CARD_W } from "../../../components/canvas/geometry";

const canvasApi = vi.hoisted(() => ({ read: vi.fn(), edit: vi.fn() }));
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchSqlCanvas: canvasApi.read,
  editSqlCanvas: canvasApi.edit,
}));

function table(id: number, tableName: string, columns: string[]): ListedTable {
  // The Canvas reads a table's id, name and column names.
  return {
    id,
    tableName,
    columns: columns.map((columnName) => ({ columnName })),
  } as unknown as ListedTable;
}

const inquiries = table(2, "inquiries", ["id", "pet_id", "status"]);
const pets = table(1, "pets", ["id", "price", "breed_name"]);

const SCENARIO =
  "SELECT i.status, p.price FROM pet_store.inquiries i JOIN pet_store.pets p ON p.id = i.pet_id WHERE p.price > 1000";
const TICKED =
  "SELECT i.status, p.price, p.breed_name FROM pet_store.inquiries i JOIN pet_store.pets p ON p.id = i.pet_id WHERE p.price > 1000";

function drawn(
  columns: { alias: string; column: string }[],
  approved = true,
  type: SqlCanvasModel["joins"][number]["type"] = "inner",
): SqlCanvasModel {
  return {
    tables: [
      { alias: "i", tableId: 2 },
      { alias: "p", tableId: 1 },
    ],
    joins: [
      {
        fromAlias: "p",
        fromColumn: "id",
        toAlias: "i",
        toColumn: "pet_id",
        approved,
        joined: "p",
        type,
      },
    ],
    columns,
    star: [],
    metric: null,
    also: [{ kind: "where", sql: "WHERE p.price > 1000" }],
    editable: true,
    error: null,
  };
}

const SCENARIO_DRAWN = drawn([
  { alias: "i", column: "status" },
  { alias: "p", column: "price" },
]);
const TICKED_DRAWN = drawn([
  { alias: "i", column: "status" },
  { alias: "p", column: "price" },
  { alias: "p", column: "breed_name" },
]);

/** The SQL page's hold of the statement, with a way to type into it as the reader would. */
function Page({ initial }: { initial: string }) {
  const [sql, setSql] = useState(initial);
  return (
    <>
      <JoinCanvas tables={[inquiries, pets]} metrics={[]} sql={sql} onSqlChange={setSql} active />
      <textarea data-testid="editor" value={sql} onChange={(e) => setSql(e.target.value)} />
    </>
  );
}

const col = (alias: string, column: string) =>
  screen
    .getByTestId(`canvas-table-card-${alias}`)
    .querySelector(`[data-col="${column}"]`) as HTMLElement;

beforeEach(() => {
  canvasApi.read.mockReset();
  canvasApi.edit.mockReset();
});

describe("REQ-2429 the Canvas shows the SQL", () => {
  it("draws the statement's tables joined on the approved relationship, its columns ticked, and lists WHERE", async () => {
    canvasApi.read.mockResolvedValue(SCENARIO_DRAWN);
    render(<Page initial={SCENARIO} />);
    await screen.findByTestId("canvas-table-card-i");
    expect(canvasApi.read).toHaveBeenCalledWith(SCENARIO, expect.anything());
    expect(screen.getByTestId("canvas-table-card-p")).toHaveTextContent("pets p");
    const line = screen.getByTestId("canvas-join-line-p__id__i__pet_id");
    expect(line).toHaveAttribute("data-approved", "true");
    expect(col("i", "status")).toHaveAttribute("aria-checked", "true");
    expect(col("p", "price")).toHaveAttribute("aria-checked", "true");
    expect(col("p", "breed_name")).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("join-canvas-also-where")).toHaveTextContent("WHERE p.price > 1000");
  });

  it("ticking pets.breed_name is an edit of the statement: the select list gains it, WHERE unchanged", async () => {
    const user = userEvent.setup();
    canvasApi.read.mockImplementation(async (sql: string) =>
      sql === TICKED ? TICKED_DRAWN : SCENARIO_DRAWN,
    );
    canvasApi.edit.mockResolvedValue({ sql: TICKED, canvas: TICKED_DRAWN });
    render(<Page initial={SCENARIO} />);
    await screen.findByTestId("canvas-table-card-p");
    await user.click(col("p", "breed_name"));
    expect(canvasApi.edit).toHaveBeenCalledWith(SCENARIO, {
      op: "toggleColumn",
      alias: "p",
      column: "breed_name",
    });
    await waitFor(() => expect(screen.getByTestId("editor")).toHaveValue(TICKED));
    expect(col("p", "breed_name")).toHaveAttribute("aria-checked", "true");
  });

  it("draws a join no relationship approves dashed and says so", async () => {
    canvasApi.read.mockResolvedValue(drawn([], false));
    render(<Page initial={SCENARIO} />);
    const line = await screen.findByTestId("canvas-join-line-p__id__i__pet_id");
    expect(line).toHaveAttribute("data-approved", "false");
    expect(line).toHaveAttribute("stroke-dasharray", "6,4");
    expect(screen.getByTestId("canvas-join-unapproved-p__id__i__pet_id")).toHaveTextContent(
      "Not an approved relationship",
    );
  });

  it("a join says its type, and choosing another is an edit of the statement", async () => {
    const user = userEvent.setup();
    const left = SCENARIO.replace("JOIN", "LEFT JOIN");
    canvasApi.read.mockImplementation(async (sql: string) =>
      sql === left ? drawn([], true, "left") : drawn([]),
    );
    canvasApi.edit.mockResolvedValue({ sql: left, canvas: drawn([], true, "left") });
    render(<Page initial={SCENARIO} />);
    const type = await screen.findByTestId("canvas-join-type-p__id__i__pet_id");
    expect(type).toHaveTextContent("INNER");
    await user.click(type);
    expect(
      await screen.findByRole("menuitem", { name: /INNER JOIN/, hidden: true }),
    ).toHaveAttribute("aria-current", "true");
    await user.click(screen.getByRole("menuitem", { name: /LEFT JOIN/, hidden: true }));
    expect(canvasApi.edit).toHaveBeenCalledWith(SCENARIO, {
      op: "setJoinType",
      alias: "p",
      type: "left",
    });
    await waitFor(() => expect(screen.getByTestId("editor")).toHaveValue(left));
    expect(screen.getByTestId("canvas-join-type-p__id__i__pet_id")).toHaveTextContent("LEFT");
  });

  it("a join type cannot be chosen while the SQL has an error", async () => {
    const broken = `${SCENARIO} AND`;
    canvasApi.read.mockImplementation(async (sql: string) =>
      sql === broken
        ? { ...drawn([]), error: { message: "Required keyword missing", line: 1, col: 120 } }
        : drawn([]),
    );
    render(<Page initial={SCENARIO} />);
    const type = await screen.findByTestId("canvas-join-type-p__id__i__pet_id");
    expect(type).toBeEnabled();
    fireEvent.change(screen.getByTestId("editor"), { target: { value: broken } });
    await waitFor(() => expect(type).toBeDisabled());
  });

  it("a statement that does not parse leaves the Canvas as it was, with the parser's position, until it parses", async () => {
    const broken = `${SCENARIO} AND`;
    canvasApi.read.mockImplementation(async (sql: string) =>
      sql === broken
        ? {
            ...SCENARIO_DRAWN,
            tables: [],
            error: { message: "Required keyword missing", line: 1, col: 120 },
          }
        : SCENARIO_DRAWN,
    );
    render(<Page initial={SCENARIO} />);
    await screen.findByTestId("canvas-table-card-p");
    fireEvent.change(screen.getByTestId("editor"), { target: { value: broken } });
    expect(await screen.findByTestId("join-canvas-sql-error")).toHaveTextContent(
      "line 1, column 120",
    );
    expect(screen.getByTestId("canvas-table-card-p")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("editor"), { target: { value: SCENARIO } });
    await waitFor(() => expect(screen.queryByTestId("join-canvas-sql-error")).toBeNull());
  });

  it("drawing a join, dropping a table and removing a card are edits of the statement", async () => {
    canvasApi.read.mockResolvedValue(SCENARIO_DRAWN);
    canvasApi.edit.mockResolvedValue({ sql: SCENARIO, canvas: SCENARIO_DRAWN });
    render(<Page initial={SCENARIO} />);
    await screen.findByTestId("canvas-table-card-i");
    fireEvent.click(
      screen
        .getByTestId("canvas-table-card-i")
        .querySelector("[data-testid='canvas-table-card-remove']")!,
    );
    await waitFor(() =>
      expect(canvasApi.edit).toHaveBeenLastCalledWith(SCENARIO, { op: "removeTable", alias: "i" }),
    );
    fireEvent.drop(screen.getByTestId("join-canvas"), {
      dataTransfer: { getData: (key: string) => (key === "tableId" ? "1" : "") },
      clientX: 100,
      clientY: 100,
    });
    await waitFor(() =>
      expect(canvasApi.edit).toHaveBeenLastCalledWith(SCENARIO, { op: "addTable", tableId: 1 }),
    );
  });

  it("a table dropped on a scrolled canvas sits where it was dropped", async () => {
    const onlyI: SqlCanvasModel = {
      ...SCENARIO_DRAWN,
      tables: [{ alias: "i", tableId: 2 }],
      joins: [],
    };
    canvasApi.read.mockImplementation(async (sql: string) =>
      sql === SCENARIO ? SCENARIO_DRAWN : onlyI,
    );
    canvasApi.edit.mockResolvedValue({ sql: SCENARIO, canvas: SCENARIO_DRAWN });
    render(<Page initial="SELECT i.status FROM pet_store.inquiries i" />);
    await screen.findByTestId("canvas-table-card-i");
    const canvas = screen.getByTestId("join-canvas");
    canvas.scrollTop = 300;
    canvas.scrollLeft = 50;
    const drop = createEvent.drop(canvas, {
      dataTransfer: { getData: (key: string) => (key === "tableId" ? "1" : "") },
    });
    // jsdom's drag events carry no pointer position: it is set as a browser sets it.
    Object.defineProperties(drop, { clientX: { value: 400 }, clientY: { value: 200 } });
    fireEvent(canvas, drop);
    const card = await screen.findByTestId("canvas-table-card-p");
    // jsdom places the canvas at the page's origin: the drop is its content's (450, 500).
    expect(card.style.left).toBe(`${450 - CARD_W / 2}px`);
    expect(card.style.top).toBe(`${500 - CARD_HEADER_H / 2}px`);
  });

  it("an answer for a statement no longer in the editor is not drawn", async () => {
    let release: (m: SqlCanvasModel) => void = () => {};
    canvasApi.read.mockImplementation(
      (sql: string) =>
        new Promise<SqlCanvasModel>((resolve) => {
          if (sql === SCENARIO) release = resolve;
          else resolve({ ...SCENARIO_DRAWN, tables: [{ alias: "p", tableId: 1 }], joins: [] });
        }),
    );
    render(<Page initial={SCENARIO} />);
    await waitFor(() => expect(canvasApi.read).toHaveBeenCalledTimes(1));
    fireEvent.change(screen.getByTestId("editor"), {
      target: { value: "SELECT p.price FROM pet_store.pets p" },
    });
    await screen.findByTestId("canvas-table-card-p");
    release(SCENARIO_DRAWN);
    await Promise.resolve();
    expect(screen.queryByTestId("canvas-table-card-i")).toBeNull();
  });

  it("two quick ticks are two edits, the second made on the statement the first wrote", async () => {
    const user = userEvent.setup();
    const both =
      "SELECT i.status, p.price, p.breed_name, p.id FROM pet_store.inquiries i JOIN pet_store.pets p ON p.id = i.pet_id WHERE p.price > 1000";
    canvasApi.read.mockResolvedValue(SCENARIO_DRAWN);
    let release: () => void = () => {};
    canvasApi.edit.mockImplementation(async (sql: string) => {
      if (sql === SCENARIO) {
        await new Promise<void>((resolve) => (release = resolve));
        return { sql: TICKED, canvas: TICKED_DRAWN };
      }
      return { sql: both, canvas: TICKED_DRAWN };
    });
    render(<Page initial={SCENARIO} />);
    await screen.findByTestId("canvas-table-card-p");
    await user.click(col("p", "breed_name"));
    await user.click(col("p", "id"));
    expect(canvasApi.edit).toHaveBeenCalledTimes(1);
    release();
    await waitFor(() => expect(screen.getByTestId("editor")).toHaveValue(both));
    expect(canvasApi.edit.mock.calls.map((c) => c[0])).toEqual([SCENARIO, TICKED]);
  });
});
