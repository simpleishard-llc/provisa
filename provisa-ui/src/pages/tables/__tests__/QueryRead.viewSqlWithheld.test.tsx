// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 3a6f0d82-c51e-4b97-8e24-7d9b1c05fa63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2426 (amended 2026-12-20): a view's SQL the caller is not shown reads, on the Query section,
// as why it is withheld -- never as the SQL, and never as no definition at all.

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";
import "../../../i18n";
import type { RegisteredTable } from "../../../types/admin";
import { QueryRead } from "../TableSectionsRead";

// REQ-2469: a person whose rights open every page the links lead to.
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"] }),
}));

const REASON = "This view reads data outside your access, so its definition is not shown to you.";

function view(overrides: Partial<RegisteredTable>): RegisteredTable {
  return {
    id: 3,
    sourceId: "__derived__",
    schemaName: "sales",
    tableName: "big_orders",
    domainId: "sales",
    alias: null,
    enableAggregates: false,
    enableGroupBy: false,
    writeOps: [],
    watermarkColumn: null,
    viewSql: null,
    viewSqlWithheld: null,
    columns: [],
    ...overrides,
  } as unknown as RegisteredTable;
}

describe("QueryRead of a view whose definition is withheld (REQ-2426)", () => {
  it("shows why the definition is withheld, and no SQL", () => {
    render(<QueryRead table={view({ viewSqlWithheld: REASON })} />);
    expect(screen.getByTestId("view-sql-withheld")).toHaveTextContent(REASON);
  });

  it("shows the SQL to a caller who reads everything it references", () => {
    render(<QueryRead table={view({ viewSql: "SELECT amount FROM sales.orders" })} />);
    expect(screen.getByText("SELECT amount FROM sales.orders")).toBeInTheDocument();
    expect(screen.queryByTestId("view-sql-withheld")).not.toBeInTheDocument();
  });
});
