// Copyright (c) 2026 Kenneth Stott
// Canary: 5d219fde-b685-41ba-aeaa-6688858c09ce
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The graph page's Favorites tab: a row is the name, whole in its tooltip, and one hover bar with
// run, rename and, last behind a divider, remove.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { GraphFavorites } from "../GraphFavorites";
import type { Favorite } from "../../../api/favorites";

const NAME = "A long name a person gave to a query they come back to every morning";
const favorite = {
  id: 7,
  kind: "query",
  label: NAME,
  language: "cypher",
  text: "MATCH (c:Customers) RETURN c",
  available: true,
} as Favorite;

function row() {
  const on = { onSelect: vi.fn(), onRun: vi.fn(), onRename: vi.fn(), onDelete: vi.fn() };
  render(<GraphFavorites favorites={[favorite]} error="" {...on} />);
  return on;
}

describe("a favorite's row", () => {
  it("orders its bar run, rename, divider, remove", () => {
    row();
    const bar = document.querySelector(".graph-fav-item > .hover-bar") as HTMLElement;
    expect(Array.from(bar.children).map((c) => c.getAttribute("aria-label"))).toEqual([
      "Run",
      "Rename",
      null,
      "Remove",
    ]);
    expect(bar.children[2]).toHaveClass("hover-bar__divider");
  });

  it("shows the whole name in its tooltip, and the query under it", async () => {
    row();
    fireEvent.mouseOver(screen.getByRole("button", { name: NAME }));
    const tip = await screen.findByRole("tooltip");
    expect(tip).toHaveTextContent(NAME);
    expect(tip).toHaveTextContent("MATCH (c:Customers) RETURN c");
  });

  it("runs, renames, removes and loads", () => {
    const on = row();
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(on.onRun).toHaveBeenCalledWith(favorite.text);
    fireEvent.click(screen.getByRole("button", { name: NAME }));
    expect(on.onSelect).toHaveBeenCalledWith(favorite.text);
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(on.onDelete).toHaveBeenCalledWith(7);
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "Mornings" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(on.onRename).toHaveBeenCalledWith(7, "Mornings");
  });
});
