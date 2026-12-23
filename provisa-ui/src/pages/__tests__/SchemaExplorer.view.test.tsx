// Copyright (c) 2026 Kenneth Stott
// Canary: 8eaef501-2af6-46c2-abe0-735dc6519baa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1976 (amended 2026-12-22): the Schema Explorer opens on the ERD, and the viewer's last choice
// of SDL or ERD is remembered and restored when they return to the page.
// REQ-2187: a table or a line clicked in its ERD opens that item's detail panel, on the Tables or
// the Relationships page.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Routes, useLocation } from "react-router-dom";
import { fireEvent, render, screen } from "../../test-utils/render";

const auth = vi.hoisted(() => ({
  role: "steward",
  actingRoles: "steward",
  capabilities: ["query_development"] as string[],
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => auth,
}));
// One Set for every render, as the provider's state is (see SchemaExplorer.withdrawn.test.tsx).
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ domains: ["sales"], checkedDomains }),
}));
vi.mock("../../hooks/useAdminQueries", () => ({
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}));
vi.mock("../../components/erd/ErdPanel", () => ({
  ErdPanel: ({
    onTableClick,
    onRelationshipClick,
  }: {
    onTableClick: (id: number, name: string) => void;
    onRelationshipClick?: (id: string) => void;
  }) => (
    <div data-testid="erd">
      <button data-testid="click-table" onClick={() => onTableClick(7, "orders")} />
      <button
        data-testid="click-line"
        onClick={() => onRelationshipClick?.("orders to/customers")}
      />
    </div>
  ),
}));

import { SchemaExplorer } from "../SchemaExplorer";

describe("the Schema Explorer's SDL/ERD choice", () => {
  beforeEach(() => {
    // The SDL's introspection never answers: the SDL view shows its loader.
    vi.stubGlobal(
      "fetch",
      vi.fn(() => new Promise(() => {})),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("opens on the ERD on a first visit", () => {
    render(<SchemaExplorer />);
    expect(screen.getByTestId("erd")).toBeInTheDocument();
  });

  it("restores a choice of SDL when the viewer returns to the page", () => {
    const first = render(<SchemaExplorer />);
    fireEvent.click(screen.getByText("SDL"));
    expect(screen.queryByTestId("erd")).not.toBeInTheDocument();
    first.unmount();

    render(<SchemaExplorer />);
    expect(screen.queryByTestId("erd")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Loading schema...")).toBeInTheDocument();
  });

  it("restores a choice of ERD when the viewer returns to the page", () => {
    const first = render(<SchemaExplorer />);
    fireEvent.click(screen.getByText("SDL"));
    fireEvent.click(screen.getByText("ERD"));
    first.unmount();

    render(<SchemaExplorer />);
    expect(screen.getByTestId("erd")).toBeInTheDocument();
  });
});

describe("a click in the Schema Explorer's ERD", () => {
  function Where() {
    const { pathname, search } = useLocation();
    return <output data-testid="where">{pathname + search}</output>;
  }
  const open = (entry: string) =>
    render(
      <>
        <Routes>
          <Route path="/schema" element={<SchemaExplorer />} />
          <Route path="*" element={null} />
        </Routes>
        <Where />
      </>,
      { initialEntries: [entry] },
    );
  const where = () => new URL(screen.getByTestId("where").textContent as string, "http://x");

  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => new Promise(() => {})),
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  // The ERD view of the target page: its list's search and filters leave nothing out there. A
  // focus of this page is not carried, as there it hides every domain it does not name.
  it("on a relationship opens that relationship's panel on the Relationships page", () => {
    open("/schema?domains=hr");
    fireEvent.click(screen.getByTestId("click-line"));
    expect(where().pathname).toBe("/relationships");
    expect(Object.fromEntries(where().searchParams)).toEqual({
      view: "erd",
      relationship: "orders to/customers",
    });
  });

  it("on a table opens that table's panel on the Tables page, by its id", () => {
    open("/schema?domains=hr");
    fireEvent.click(screen.getByTestId("click-table"));
    expect(where().pathname).toBe("/tables");
    expect(Object.fromEntries(where().searchParams)).toEqual({ view: "erd", table: "7" });
  });
});
