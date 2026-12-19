// Copyright (c) 2026 Kenneth Stott
// Canary: 0a38d7a0-e953-4d9d-ac8f-ddda3769efcd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 16: an empty list or panel says what to do next with the one button that does it;
// to a viewer who cannot act, one line naming who can, in place of the button.

import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import type { TFunction } from "i18next";
import { render, screen } from "../../../test-utils/render";
import { EmptyState } from "../EmptyState";
import { undoNarrowingAction } from "../emptyStateAction";
import { searchNarrowing, filterNarrowing } from "../leftOut";
import i18n from "../../../i18n";

const t = i18n.t.bind(i18n) as TFunction;

describe("EmptyState", () => {
  it("says what to do next and offers the one button that does it", async () => {
    const add = vi.fn();
    render(
      <EmptyState
        message="No sources yet. Add one to query its tables."
        action={{ label: "Add a source", onClick: add }}
        testId="sample-empty"
      />,
    );
    const box = screen.getByTestId("sample-empty");
    expect(box).toHaveTextContent("No sources yet. Add one to query its tables.");
    const buttons = screen.getAllByRole("button");
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveTextContent("Add a source");
    expect(buttons[0]).toHaveAttribute("data-testid", "sample-empty-action");
    await userEvent.click(buttons[0]);
    expect(add).toHaveBeenCalledTimes(1);
  });

  it("names who can act, with no button, for a viewer who cannot", () => {
    render(
      <EmptyState
        message="No sources yet."
        readOnlyReason="A role with the source_management right adds sources."
        testId="sample-empty"
      />,
    );
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByTestId("sample-empty-reason")).toHaveTextContent(
      "A role with the source_management right adds sources.",
    );
  });
});

describe("undoNarrowingAction: a list a filter emptied offers to undo it", () => {
  type Item = { name: string; kind: string };
  const items: Item[] = [
    { name: "a", kind: "x" },
    { name: "b", kind: "y" },
  ];

  it("one narrowing: its own action and label", () => {
    const clear = vi.fn();
    const action = undoNarrowingAction(t, items, [
      searchNarrowing<Item>(t, "zzz", clear, (i) => [i.name]),
      null,
    ]);
    expect(action.label).toBe("Clear the search");
    action.onClick();
    expect(clear).toHaveBeenCalledTimes(1);
  });

  it("several narrowings: one button undoing each that hides the items", () => {
    const clearSearch = vi.fn();
    const clearKind = vi.fn();
    const action = undoNarrowingAction(t, items, [
      searchNarrowing<Item>(t, "zzz", clearSearch, (i) => [i.name]),
      filterNarrowing<Item>(t, true, "Kind", (i) => i.kind === "none", clearKind),
    ]);
    expect(action.label).toBe("Clear the search and filters");
    action.onClick();
    expect(clearSearch).toHaveBeenCalledTimes(1);
    expect(clearKind).toHaveBeenCalledTimes(1);
  });

  it("refuses a list no narrowing emptied: the page held nothing to bring back", () => {
    expect(() => undoNarrowingAction(t, [], [])).toThrow();
    expect(() => undoNarrowingAction(t, items, [null])).toThrow();
  });
});
