// Copyright (c) 2026 Kenneth Stott
// Canary: d7a6b22e-2158-473b-86d2-4578f4afa71f
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: a list row's actions are one overflow menu, its pinned last cell.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { Table } from "@mantine/core";
import { render } from "../../../test-utils/render";
import { ListActionsHead, ListHead, ListRow, ListTable } from "../ListTable";
import { RowMenu, type RowAction } from "../RowMenu";

function renderRow(actions: readonly RowAction[], onRow = vi.fn()) {
  render(
    <ListTable testId="t">
      <ListHead columns={["Name", <ListActionsHead key="actions" />]} />
      <Table.Tbody>
        <ListRow testId="row" onClick={onRow}>
          <Table.Td>orders</Table.Td>
          <RowMenu name="orders" actions={actions} testId="row-menu" />
        </ListRow>
      </Table.Tbody>
    </ListTable>,
  );
  return onRow;
}

describe("RowMenu", () => {
  it("is the row's pinned actions cell, one button named for the row's object", () => {
    renderRow([{ id: "edit", label: "Edit", onSelect: () => {} }]);
    const button = screen.getByTestId("row-menu");
    expect(button).toHaveAccessibleName("Actions for orders");
    expect(button.closest("td")).toHaveClass("list-actions");
    expect(screen.queryByTestId("row-menu-edit")).toBeNull();
  });

  it("runs the chosen action, and the row's own click does not fire", async () => {
    const edit = vi.fn();
    const onRow = renderRow(
      [
        { id: "edit", label: "Edit", onSelect: edit },
        { id: "run", label: "Run now", onSelect: () => {} },
      ],
      vi.fn(),
    );
    fireEvent.click(screen.getByTestId("row-menu"));
    expect(await screen.findByTestId("row-menu-run")).toHaveTextContent("Run now");
    fireEvent.click(screen.getByTestId("row-menu-edit"));
    expect(edit).toHaveBeenCalledTimes(1);
    expect(onRow).not.toHaveBeenCalled();
  });

  it("says why an action cannot be taken now, and does not run it", async () => {
    const withdraw = vi.fn();
    renderRow([
      { id: "withdraw", label: "Withdraw", onSelect: withdraw, disabledReason: "Views use it" },
    ]);
    fireEvent.click(screen.getByTestId("row-menu"));
    const item = await screen.findByTestId("row-menu-withdraw");
    expect(item).toHaveTextContent("Views use it");
    expect(item).toBeDisabled();
    fireEvent.click(item);
    expect(withdraw).not.toHaveBeenCalled();
  });

  it("asks first for an action that confirms, and runs it only once confirmed", async () => {
    const remove = vi.fn();
    const onRow = renderRow(
      [
        {
          id: "delete",
          label: "Delete",
          danger: true,
          onSelect: remove,
          confirm: { title: "Delete orders?", consequence: "Its views stop working." },
        },
      ],
      vi.fn(),
    );
    fireEvent.click(screen.getByTestId("row-menu"));
    fireEvent.click(await screen.findByTestId("row-menu-delete"));
    expect(await screen.findByText("Its views stop working.")).toBeInTheDocument();
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("row-menu-delete-confirm"));
    await waitFor(() => expect(remove).toHaveBeenCalledTimes(1));
    expect(onRow).not.toHaveBeenCalled();
  });

  it("a row with no actions keeps its empty cell, with no menu", () => {
    renderRow([]);
    expect(screen.queryByTestId("row-menu")).toBeNull();
    expect(screen.getByTestId("row").querySelector("td.list-actions")).not.toBeNull();
  });
});
