// Copyright (c) 2026 Kenneth Stott
// Canary: 3a829532-d022-4d81-8510-a9e816581ab7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (maintainer 2026-12-20): a report's SQL is written in the app's SQL editor with the
// shared SQL Explorer button beside it (components/SqlExplorerButton.tsx), and a custom report's
// SQL is edited in the Explorer, whose Update view saves it back.

import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "../../../test-utils/render";

const navigate = vi.fn();
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

const auth = vi.hoisted(() => ({ capabilities: ["table_registration"] }));
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    actingRoles: "analyst",
    loading: false,
    capabilities: auth.capabilities,
    demonstrated: [],
  }),
}));

const row = (id: number, tableName: string, sourceId: string, viewSql: string | null) => ({
  id,
  tableName,
  alias: null,
  description: null,
  domainId: "ops",
  sourceId,
  schemaName: "views",
  viewSql,
  columns: [],
});
const TABLES = [
  row(1, "my_report", "__derived__", "select 1 as n"),
  row(2, "built_in", "pg", "select 2 as n"),
];
// The full row the Explorer's Update view writes back, read on the press.
const FULL = { ...TABLES[0], version: 7, watermarkColumn: null, columns: [] };
const readTableDetails = vi.fn(async () => [FULL]);

vi.mock("../../../hooks/useAdminQueries", () => ({
  useTables: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useRegisterTable: () => ({ registerTable: vi.fn() }),
  useDeleteTable: () => ({ deleteTable: vi.fn() }),
  useReadTableDetails: () => readTableDetails,
}));
vi.mock("../../GovernedTableViewer", () => ({
  GovernedTableViewer: ({ table }: { table: { tableName: string } }) => (
    <div data-testid="viewer">{table.tableName}</div>
  ),
}));

const keepFavorite = vi.hoisted(() => vi.fn(async (label: string) => ({ label })));
vi.mock("../../../hooks/useFavorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useFavorites")>()),
  keepFavorite,
  useFavorites: () => ({ favorites: [], error: "" }),
}));

import { ReportsTab } from "../ReportsTab";

beforeEach(() => {
  auth.capabilities = ["table_registration"];
  window.localStorage.clear();
  navigate.mockClear();
  readTableDetails.mockClear();
});
afterEach(() => vi.restoreAllMocks());

describe("ReportsTab SQL field", () => {
  it("adds a report's SQL in the SQL editor, not a bare textarea", () => {
    render(<ReportsTab title="Admin — Reports" />);
    fireEvent.click(screen.getByTestId("add-report-btn"));
    const field = screen.getByTestId("report-sql-input");
    expect(field.tagName).not.toBe("TEXTAREA");
    expect(field.querySelector(".cm-content")).not.toBeNull();
  });

  it("opens the SQL Explorer from the Add form (empty: as it is)", () => {
    render(<ReportsTab title="Admin — Reports" />);
    fireEvent.click(screen.getByTestId("add-report-btn"));
    fireEvent.click(screen.getByTestId("report-sql-explorer"));
    expect(navigate).toHaveBeenCalledWith("/sql");
  });

  it("edits a custom report's SQL in the Explorer, handing it the report's full row", async () => {
    render(<ReportsTab title="Admin — Reports" />);
    fireEvent.click(screen.getByTestId("report-item-my_report"));
    fireEvent.click(screen.getByTestId("report-edit-sql"));
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith("/sql", {
        state: { sql: "select 1 as n", viewTable: FULL },
      }),
    );
    expect(readTableDetails).toHaveBeenCalledTimes(1);
  });

  it("offers no SQL edit on a built-in report", () => {
    render(<ReportsTab title="Admin — Reports" />);
    fireEvent.click(screen.getByTestId("report-item-built_in"));
    expect(screen.getByTestId("report-pane")).toHaveAttribute("data-report", "built_in");
    expect(screen.queryByTestId("report-edit-sql")).toBeNull();
  });
});

describe("a report's star (REQ-2425)", () => {
  it.each([
    ["built_in", "2"],
    ["my_report", "1"],
  ])("keeps %s, for a reader who may not register reports too", (name, objectId) => {
    auth.capabilities = [];
    render(<ReportsTab title="Admin — Reports" />);
    fireEvent.click(screen.getByTestId(`report-item-${name}`));
    fireEvent.click(screen.getByTestId("report-favorite"));
    expect(keepFavorite).toHaveBeenCalledWith(name, { kind: "report", objectId });
    expect(screen.queryByTestId("report-edit-sql")).toBeNull();
    expect(screen.queryByTestId(`report-delete-${name}`)).toBeNull();
  });
});
