// Copyright (c) 2026 Kenneth Stott
// Canary: 7766124b-0602-4da4-82e4-d11cc1ae488a
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: a row's menu carries the same actions as its panel head. The page builds one
// RowAction[] per object; PanelRowActions draws it in the panel's head, RowMenu in the row. A
// delete among them keeps REQ-2198 in the head: the panel locks and the row is marked until it
// settles.

import { useState } from "react";
import { describe, it, expect, vi } from "vitest";
import { Table } from "@mantine/core";
import { Archive, Pencil, Share2 } from "lucide-react";
import userEvent from "@testing-library/user-event";
import { act, render, screen, waitFor, within } from "../../../test-utils/render";
import { ListRow, ListTable } from "../ListTable";
import { PanelRowActions } from "../PanelRowActions";
import { RowMenu, type RowAction } from "../RowMenu";
import { SplitPane } from "../SplitPane";

const LABELS = {
  panel: "Item details",
  resize: "Resize",
  expand: "Expand",
  restore: "Restore",
  close: "Close",
  backToList: "Back",
};

interface Spies {
  edit: (name: string) => void;
  archive: (name: string) => void;
  remove: (name: string) => Promise<boolean | void>;
}

function Page({ spies }: { spies: Spies }) {
  const [items, setItems] = useState(["orders", "customers"]);
  const [open, setOpen] = useState<string | null>(null);
  const actionsOf = (name: string): RowAction[] => [
    {
      id: "edit",
      label: `Edit ${name}`,
      icon: <Pencil size={14} />,
      onSelect: () => spies.edit(name),
    },
    {
      id: "archive",
      label: "Archive",
      icon: <Archive size={14} />,
      onSelect: () => spies.archive(name),
      confirm: { title: `Archive ${name}?`, consequence: "It is hidden." },
    },
    {
      id: "share",
      label: "Share",
      icon: <Share2 size={14} />,
      onSelect: () => {},
      disabledReason: "Nobody to share with",
    },
    {
      id: "delete",
      label: "Delete",
      danger: true,
      deletes: true,
      confirm: { title: `Delete ${name}?`, consequence: "It is deleted." },
      onSelect: async () => {
        const outcome = await spies.remove(name);
        if (outcome !== false) setItems((prev) => prev.filter((x) => x !== name));
        return outcome;
      },
    },
  ];
  return (
    <SplitPane
      testId="split"
      storageKey="provisa.test.panelRowActions"
      labels={LABELS}
      title={open}
      onClose={() => setOpen(null)}
      list={
        <ListTable testId="items">
          <Table.Tbody>
            {items.map((name) => (
              <ListRow
                key={name}
                itemKey={name}
                testId={`row-${name}`}
                onClick={() => setOpen(name)}
              >
                <Table.Td>{name}</Table.Td>
                <RowMenu name={name} actions={actionsOf(name)} testId={`menu-${name}`} />
              </ListRow>
            ))}
          </Table.Tbody>
        </ListTable>
      }
    >
      {open === null ? null : (
        <PanelRowActions itemKey={open} actions={actionsOf(open)} testId={`head-${open}`}>
          <p data-testid={`body-${open}`}>{open}</p>
        </PanelRowActions>
      )}
    </SplitPane>
  );
}

const spiesOf = (remove: Spies["remove"] = vi.fn(async () => undefined)): Spies => ({
  edit: vi.fn(),
  archive: vi.fn(),
  remove,
});

/** A delete that settles when the test says. */
function slowDelete() {
  let settle: (v?: boolean) => void = () => {};
  const run = vi.fn(
    () =>
      new Promise<boolean | void>((resolve) => {
        settle = resolve;
      }),
  );
  return { run, settle: () => settle };
}

describe("PanelRowActions (REQ-2277 rule 13)", () => {
  it("draws in the panel's head the actions the row's menu carries, in the same order", async () => {
    const user = userEvent.setup();
    render(<Page spies={spiesOf()} />);
    await user.click(screen.getByTestId("row-orders"));

    const head = screen.getByTestId("split-actions");
    const inHead = within(head)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label"));
    expect(inHead).toEqual(["Edit orders", "Archive", "Share", "Delete"]);

    await user.click(screen.getByTestId("menu-orders"));
    const menu = await screen.findByTestId("menu-orders-menu");
    const inMenu = [...menu.querySelectorAll(".mantine-Menu-itemLabel")].map(
      (label) => label.firstChild?.textContent,
    );
    expect(inMenu).toEqual(["Edit orders", "Archive", "Share", "Delete"]);
  });

  it("lays the panel's body out with PanelBody, apart from the head (REQ-2277 rule 7)", async () => {
    const user = userEvent.setup();
    render(<Page spies={spiesOf()} />);
    await user.click(screen.getByTestId("row-orders"));

    const part = await screen.findByTestId("body-orders");
    const body = part.parentElement;
    expect(body?.classList.contains("panel-body")).toBe(true);
    expect(within(screen.getByTestId("split-actions")).queryByTestId("body-orders")).toBeNull();
  });

  it("runs an action from the head, asks first where it confirms, and disables a blocked one", async () => {
    const user = userEvent.setup();
    const spies = spiesOf();
    render(<Page spies={spies} />);
    await user.click(screen.getByTestId("row-orders"));

    await user.click(screen.getByTestId("head-orders-edit"));
    expect(spies.edit).toHaveBeenCalledWith("orders");

    await user.click(screen.getByTestId("head-orders-archive"));
    expect(spies.archive).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Archive orders?");
    await user.click(within(dialog).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(spies.archive).toHaveBeenCalledWith("orders"));

    expect(screen.getByTestId("head-orders-share")).toBeDisabled();
  });

  it("a delete in the head locks the panel and marks the row until it settles", async () => {
    const user = userEvent.setup();
    const del = slowDelete();
    render(<Page spies={spiesOf(del.run)} />);
    await user.click(screen.getByTestId("row-orders"));
    await user.click(screen.getByTestId("head-orders-delete"));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Delete orders?");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(del.run).toHaveBeenCalledWith("orders"));
    expect(screen.getByTestId("head-orders-delete")).toHaveAttribute("data-deleting", "true");
    expect(screen.getByTestId("split-body")).toHaveAttribute("aria-busy", "true");
    expect(screen.getByTestId("head-orders-edit")).toBeDisabled();
    expect(screen.getByTestId("row-orders")).toHaveAttribute("data-deleting", "true");
    expect(screen.getByTestId("row-customers")).not.toHaveAttribute("data-deleting");

    await act(async () => del.settle()());
    await waitFor(() => expect(screen.queryByTestId("split-panel")).not.toBeInTheDocument());
    expect(screen.queryByTestId("row-orders")).not.toBeInTheDocument();
  });

  it("a failed delete in the head unlocks the panel and names the reason", async () => {
    const user = userEvent.setup();
    const remove = vi.fn(async () => {
      throw new Error("a view reads it");
    });
    render(<Page spies={spiesOf(remove)} />);
    await user.click(screen.getByTestId("row-orders"));
    await user.click(screen.getByTestId("head-orders-delete"));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    expect(await screen.findByTestId("head-orders-delete-problem")).toHaveTextContent(
      "a view reads it",
    );
    expect(screen.getByTestId("split-body")).not.toHaveAttribute("aria-busy");
    expect(screen.getByTestId("row-orders")).not.toHaveAttribute("data-deleting");
  });

  it("the row's menu runs the same delete, after asking, without opening the row", async () => {
    const user = userEvent.setup();
    const spies = spiesOf();
    render(<Page spies={spies} />);
    await user.click(screen.getByTestId("menu-customers"));
    await user.click(await screen.findByTestId("menu-customers-delete"));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Delete customers?");
    await user.click(within(dialog).getByRole("button", { name: "Confirm" }));

    await waitFor(() => expect(spies.remove).toHaveBeenCalledWith("customers"));
    await waitFor(() => expect(screen.queryByTestId("row-customers")).not.toBeInTheDocument());
    expect(screen.queryByTestId("split-panel")).not.toBeInTheDocument();
  });
});
