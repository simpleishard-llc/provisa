// Copyright (c) 2026 Kenneth Stott
// Canary: d73a847c-c057-4303-8e42-04d1d2fa398d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427: a row's lists open under it as subtables, a list inside a list the same way.

import { expect, it } from "vitest";
import userEvent from "@testing-library/user-event";
import { nestedTable, type NestedRow } from "../../../lib/nestedValues";
import { render, screen, within } from "../../../test-utils/render";
import { NestedHead, NestedRowOf } from "../NestedRows";

function Table({ columns, rows }: { columns: string[]; rows: NestedRow[] }) {
  const table = nestedTable(columns, rows);
  return (
    <table>
      <thead>
        <tr>
          <NestedHead lists={table.lists} />
          {table.columns.map((c) => (
            <th key={c}>{c}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {table.rows.map((row, i) => (
          <NestedRowOf
            key={i}
            row={row}
            columns={table.columns}
            lists={table.lists}
            draw={(v) => (v == null ? "" : String(v))}
          />
        ))}
      </tbody>
    </table>
  );
}
const USERS = [
  { name: "David Kim", roles: ["owner", "vet"] },
  { name: "Frank Lee", roles: [] },
];

it("counts a list, opens it as a table, and opens a list inside it", async () => {
  render(<Table columns={["id", "pet"]} rows={[{ id: 5, pet: { users: USERS } }]} />);
  expect(screen.getByRole("columnheader", { name: "pet.users" })).toBeInTheDocument();
  expect(screen.getByText("2 rows")).toBeInTheDocument();
  expect(screen.queryByText("David Kim")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Expand" }));
  const users = within(screen.getByTestId("nested-pet.users"));
  expect(users.getByRole("columnheader", { name: "name" })).toBeInTheDocument();
  expect(users.getByRole("cell", { name: "David Kim" })).toBeInTheDocument();
  // Frank's list is empty: only David's opens.
  await userEvent.click(users.getByRole("button", { name: "Expand" }));
  const roles = within(screen.getByTestId("nested-pet.users.roles"));
  expect(roles.getAllByRole("cell").map((c) => c.textContent)).toEqual(["owner", "vet"]);
  await userEvent.click(screen.getAllByRole("button", { name: "Collapse" })[0]);
  expect(screen.queryByText("David Kim")).not.toBeInTheDocument();
});

it("adds nothing to a table without lists", () => {
  render(<Table columns={["id", "pet"]} rows={[{ id: 5, pet: { name: "Rex" } }]} />);
  expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["id", "pet.name"]);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
