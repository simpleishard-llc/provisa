// Copyright (c) 2026 Kenneth Stott
// Canary: 7e3a1b5c-2d9f-4e6a-8c01-5b7d4f2e9a3c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without ethical written
// permission from the copyright holder.

// REQ-2365 (editor): the access tab's Read access editor shows chips for explicitly chosen roles
// only, with an "Also admits N roles through inheritance" line beneath when inherited roles exist.

import { useState } from "react";
import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import "../../../i18n";
import { ColumnsTable } from "../ColumnsTable";
import type { ColumnForm } from "../types";

// The expanded inherited roles are drawn as role links (EntityLink, REQ-2259), which read the
// viewer's capabilities.
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["access_config"] }),
}));

const ROLES = [
  { id: "analyst", parents: [] as string[] },
  { id: "finance_analyst", parents: ["analyst"] },
  { id: "emea_analyst", parents: ["analyst"] },
  { id: "steward", parents: [] as string[] },
];

function Editor({
  initial,
}: {
  initial: ColumnForm[];
}) {
  const [columns, setColumns] = useState(initial);
  return (
    <ColumnsTable
      columns={columns}
      updateCol={(i, key, value) =>
        setColumns((cols) => cols.map((c, n) => (n === i ? { ...c, [key]: value } : c)))
      }
      roles={ROLES}
      irTypes={["integer", "text"]}
      sourceType="postgresql"
    />
  );
}

function col(name: string, over: Partial<ColumnForm> = {}): ColumnForm {
  return {
    name,
    selected: true,
    dataType: "integer",
    isPrimaryKey: false,
    visibleTo: [],
    masks: [],
    alias: "",
    description: "",
    scope: "domain",
    nativeFilterType: null,
    ...over,
  };
}

function switchToAccess() {
  fireEvent.click(screen.getByTestId("column-tab-access"));
}

describe("ColumnsTable access tab editor (REQ-2365)", () => {
  it("shows no inherited-roles line when the named role has no descendants", () => {
    render(<Editor initial={[col("salary", { visibleTo: ["steward"] })]} />);
    switchToAccess();
    // No inherited-roles summary
    expect(screen.queryByText(/Also admits/i)).toBeNull();
  });

  it("shows the inherited-roles count when the named role has descendants", () => {
    render(<Editor initial={[col("salary", { visibleTo: ["analyst"] })]} />);
    switchToAccess();
    expect(screen.getByText(/Also admits 2 roles through inheritance/i)).toBeInTheDocument();
  });

  it("expands to list the inherited roles on click", () => {
    render(<Editor initial={[col("salary", { visibleTo: ["analyst"] })]} />);
    switchToAccess();
    const toggle = screen.getByTestId("col-inherited-salary-toggle");
    expect(screen.queryByTestId("col-inherited-salary-list")).toBeNull();
    fireEvent.click(toggle);
    const list = screen.getByTestId("col-inherited-salary-list");
    expect(list).toHaveTextContent("finance_analyst");
    expect(list).toHaveTextContent("emea_analyst");
  });

  it("shows no inherited-roles line when visibleTo is empty", () => {
    render(<Editor initial={[col("salary", { visibleTo: [] })]} />);
    switchToAccess();
    expect(screen.queryByText(/Also admits/i)).toBeNull();
  });
});
