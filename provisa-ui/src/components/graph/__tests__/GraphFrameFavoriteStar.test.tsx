// Copyright (c) 2026 Kenneth Stott
// Canary: d02f50bc-ac6e-4b0b-a97f-cef857298537
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1968, REQ-2277 rule 2: a frame's star is not disabled by an emptied query. Its press checks
// it: the query is marked required and its editor opens, and nothing is kept.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import { GraphFrame } from "../GraphFrame";

// The canvas draws into a 2D context jsdom does not have; what is asked of here is the header.
vi.mock("../GraphCanvas", () => ({ GraphCanvas: () => null, GraphCutNote: () => null }));

function show(query: string, favoriteReady = true) {
  const starred = vi.fn();
  const { container } = render(
    <GraphFrame
      frame={{
        id: "f1",
        query,
        status: "done",
        nodes: new Map(),
        edges: new Map(),
        rows: [],
        columns: [],
      }}
      onAddFavorite={starred}
      favoriteReady={favoriteReady}
      onClose={() => {}}
      onRerun={() => {}}
      schemaRels={[]}
      parameterized={new Set()}
      pathScope={{ nodeLabels: [], checkedDomains: new Set() }}
      colorOverrides={{}}
      sizeOverrides={{}}
      labelProperty={{}}
      sizeByProperty={{}}
      sizeMultiplier={{}}
      relLineOverrides={{}}
      onColorChange={() => {}}
      pkMap={{}}
      labelToTableLabel={{}}
      labelToTableId={{}}
    />,
  );
  return { starred, container };
}

describe("a frame's star", () => {
  it("checks an empty query on the press: marks it, opens its editor and keeps nothing", () => {
    const { starred, container } = show("  ");
    const star = screen.getByTestId("graph-frame-favorite-btn");
    expect(star).toBeEnabled();
    expect(screen.queryByText("Required")).toBeNull();
    expect(container.querySelector(".gf-header-query-input")).toBeNull();
    fireEvent.click(star);
    expect(starred).not.toHaveBeenCalled();
    expect(screen.getByText("Required")).toBeInTheDocument();
    expect(container.querySelector(".gf-header-query-input")).not.toBeNull();
  });

  it("does the same from the enlarged frame, whose editor is already open", () => {
    const { starred } = show("");
    fireEvent.click(screen.getByRole("button", { name: "Enlarge" }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.click(dialog.getByTestId("graph-frame-favorite-btn"));
    expect(starred).not.toHaveBeenCalled();
    expect(dialog.getByText("Required")).toBeInTheDocument();
    expect(dialog.getByRole("textbox")).toHaveFocus();
  });

  it("keeps a typed query, trimmed", () => {
    const { starred } = show(" MATCH (n) RETURN n ");
    fireEvent.click(screen.getByTestId("graph-frame-favorite-btn"));
    expect(starred).toHaveBeenCalledWith("MATCH (n) RETURN n");
    expect(screen.queryByText("Required")).toBeNull();
  });

  it("waits while the favorites are not ready", () => {
    show("MATCH (n) RETURN n", false);
    expect(screen.getByTestId("graph-frame-favorite-btn")).toBeDisabled();
  });
});
