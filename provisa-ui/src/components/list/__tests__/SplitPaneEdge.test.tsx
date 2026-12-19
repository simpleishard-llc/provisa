// Copyright (c) 2026 Kenneth Stott
// Canary: 320a2a3c-0ced-43d7-9639-0877b3fe0470
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 11: a list-and-detail page's detail panel collapses to a thin edge bar instead of
// closing. The bar names what is selected; hovering it peeks the panel over the list, clicking it
// pins the panel back, and a keyboard shortcut does both. The selection and whatever the panel
// holds (a form being typed in) are kept while it is collapsed. Rule 9 is unchanged: when the
// page's list leaves the selected item out, the page gives no content and the panel closes.

import { useState } from "react";
import { describe, it, expect, beforeEach, vi } from "vitest";
import { Table } from "@mantine/core";
import { act, fireEvent, render, screen } from "../../../test-utils/render";
import { ListRow } from "../ListTable";
import { SplitPane } from "../SplitPane";

const KEY = "provisa.test.edgePanel";
const LABELS = {
  panel: "Report details",
  resize: "Resize the detail panel",
  expand: "Enlarge the panel",
  restore: "Restore the panel",
  backToList: "Back to the list",
};

function Page({
  closeOnEscape,
  onDeleted = () => undefined,
  initial = null,
}: {
  closeOnEscape?: boolean;
  onDeleted?: () => void;
  initial?: string | null;
}) {
  const [open, setOpen] = useState<string | null>(initial);
  const [listed, setListed] = useState(true);
  const shown = listed ? open : null;
  return (
    <>
      <button onClick={() => setListed(false)}>filter it out</button>
      <SplitPane
        testId="split"
        storageKey={KEY}
        labels={LABELS}
        title={shown ?? ""}
        onDeleted={onDeleted}
        closeOnEscape={closeOnEscape}
        list={
          <Table>
            <Table.Tbody>
              {["orders", "customers"].map((name) => (
                <ListRow
                  key={name}
                  testId={`row-${name}`}
                  selected={name === open}
                  onClick={() => setOpen(name)}
                >
                  <Table.Td>{name}</Table.Td>
                </ListRow>
              ))}
            </Table.Tbody>
          </Table>
        }
      >
        {shown === null ? null : (
          <div>
            detail of {shown}
            <input aria-label="note" />
          </div>
        )}
      </SplitPane>
    </>
  );
}

const panel = () => screen.getByTestId("split-panel");
const bar = () => screen.queryByTestId("split-edge");
const collapse = () => fireEvent.click(screen.getByTestId("split-collapse"));
/** jsdom's navigator is not a Mac's: the shortcut's modifier is Ctrl. */
const shortcut = () => fireEvent.keyDown(window, { key: "\\", code: "Backslash", ctrlKey: true });

beforeEach(() => {
  localStorage.clear();
  Object.defineProperty(window, "innerWidth", { configurable: true, value: 1500 });
});

describe("SplitPane — the detail panel collapses to an edge bar (REQ-2277 rule 11)", () => {
  it("collapses to a bar naming the selection instead of closing, and keeps the selection", () => {
    const onDeleted = vi.fn();
    render(<Page onDeleted={onDeleted} />);
    fireEvent.click(screen.getByTestId("row-orders"));
    fireEvent.change(screen.getByLabelText("note"), { target: { value: "half typed" } });
    collapse();
    expect(panel()).not.toBeVisible();
    expect(bar()).toBeInTheDocument();
    expect(bar()).toHaveTextContent("orders");
    expect(bar()).toHaveAttribute("aria-expanded", "false");
    // Dismissing is not deleting, and the page's selection is untouched.
    expect(onDeleted).not.toHaveBeenCalled();
    expect(screen.getByTestId("row-orders")).toHaveClass("row-selected");
    // The panel is not resized while it is a bar.
    expect(screen.queryByRole("separator")).toBeNull();
    // What was being typed is still there when the panel comes back.
    fireEvent.click(bar()!);
    expect(panel()).toBeVisible();
    expect(screen.getByLabelText("note")).toHaveValue("half typed");
  });

  it("peeks the panel over the list on hover, and puts it away when the pointer leaves", () => {
    render(<Page initial="orders" />);
    collapse();
    fireEvent.mouseEnter(bar()!);
    expect(panel()).toBeVisible();
    expect(panel()).toHaveAttribute("data-peek", "true");
    // Still a bar: peeking pins nothing.
    expect(bar()).toBeInTheDocument();
    fireEvent.mouseLeave(screen.getByTestId("split-dock"));
    expect(panel()).not.toBeVisible();
  });

  it("pins the panel back on a click of the bar, with the focus in it", () => {
    render(<Page initial="orders" />);
    collapse();
    expect(bar()).toHaveFocus();
    fireEvent.click(bar()!);
    expect(bar()).toBeNull();
    expect(panel()).toBeVisible();
    expect(panel()).not.toHaveAttribute("data-peek");
    expect(panel()).toHaveFocus();
    expect(screen.getByRole("separator")).toBeInTheDocument();
  });

  it("pins the peeked panel from its own head button", () => {
    render(<Page initial="orders" />);
    collapse();
    fireEvent.mouseEnter(bar()!);
    expect(screen.getByTestId("split-collapse")).toHaveAccessibleName("Show the panel");
    collapse();
    expect(bar()).toBeNull();
    expect(panel()).toBeVisible();
    expect(screen.getByTestId("split-collapse")).toHaveAccessibleName("Hide the panel");
  });

  it("collapses and pins with its keyboard shortcut, which its button shows", () => {
    render(<Page initial="orders" />);
    expect(screen.getByTestId("split-collapse")).toHaveAttribute("aria-keyshortcuts", "Control+\\");
    shortcut();
    expect(bar()).toBeInTheDocument();
    expect(panel()).not.toBeVisible();
    expect(bar()).toHaveAttribute("aria-keyshortcuts", "Control+\\");
    shortcut();
    expect(bar()).toBeNull();
    expect(panel()).toBeVisible();
  });

  it("collapses on Escape rather than closing, unless the page holds Escape", () => {
    render(<Page initial="orders" />);
    fireEvent.keyDown(panel(), { key: "Escape" });
    expect(bar()).toBeInTheDocument();
    expect(panel()).toHaveTextContent("detail of orders");
  });

  it("leaves Escape alone while the page says it would drop what is typed", () => {
    render(<Page initial="orders" closeOnEscape={false} />);
    fireEvent.keyDown(panel(), { key: "Escape" });
    expect(bar()).toBeNull();
    expect(panel()).toBeVisible();
  });

  it("pins the panel again when a row is chosen in the list", () => {
    render(<Page initial="orders" />);
    collapse();
    fireEvent.click(screen.getByTestId("row-customers"));
    expect(bar()).toBeNull();
    expect(panel()).toBeVisible();
    expect(panel()).toHaveTextContent("detail of customers");
  });

  it("opens collapsed again, with its selection, where it was left collapsed", () => {
    const { unmount } = render(<Page initial="orders" />);
    collapse();
    unmount();
    render(<Page initial="orders" />);
    expect(bar()).toHaveTextContent("orders");
    expect(panel()).not.toBeVisible();
  });

  it("still closes when the list leaves the selection out (rule 9)", () => {
    render(<Page initial="orders" />);
    collapse();
    fireEvent.click(screen.getByText("filter it out"));
    expect(bar()).toBeNull();
    expect(screen.queryByTestId("split-panel")).toBeNull();
  });

  it("gives the list back with the bar beside it where both do not fit", () => {
    const observed: (() => void)[] = [];
    const original = globalThis.ResizeObserver;
    globalThis.ResizeObserver = class {
      constructor(cb: () => void) {
        observed.push(cb);
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
    try {
      render(<Page />);
      Object.defineProperty(screen.getByTestId("split"), "clientWidth", {
        configurable: true,
        value: 872,
      });
      fireEvent.click(screen.getByTestId("row-orders"));
      act(() => observed.forEach((cb) => cb()));
      expect(screen.getByTestId("row-customers")).not.toBeVisible();
      fireEvent.click(screen.getByRole("button", { name: "Back to the list" }));
      expect(screen.getByTestId("row-customers")).toBeVisible();
      expect(bar()).toHaveTextContent("orders");
    } finally {
      globalThis.ResizeObserver = original;
    }
  });
});
