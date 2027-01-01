// Copyright (c) 2026 Kenneth Stott
// Canary: 75048b41-0aa0-43e3-bddf-3f4d39ed7a5d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2189: Explore's schema ERD carries the Layout menu the Tables and Relationships ERDs carry:
// a saved layout is chosen, saved and named there the same way, and the link names the one shown.
// SchemaExplorer is real; the panel (the canvas) and the layout store are stood in for.

import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../../test-utils/render";
import type { LayoutArrangement, SavedLayout } from "../../api/erdLayouts";

const OPTIONS = {
  view: "tables",
  columnDetail: "all",
  edgeRouting: "taxi",
  gridSnap: 10,
  showOrphans: true,
} as const;

const store = vi.hoisted(() => ({ layouts: new Map<string, unknown>(), puts: [] as string[] }));
const canvas = vi.hoisted(() => ({ x: 10 }));

vi.mock("../../api/erdLayouts", () => {
  const stamp = (name: string, a: LayoutArrangement) => ({
    ...a,
    name,
    updatedBy: "ada",
    updatedAt: "2026-11-04T10:00:00Z",
    entities: [],
  });
  return {
    fetchErdLayouts: async () => ({
      layouts: [...store.layouts.keys()].sort().map((name) => ({
        name,
        updatedBy: "ada",
        updatedAt: "2026-11-04T10:00:00Z",
        entities: [],
      })),
    }),
    fetchErdLayout: async (name: string) => structuredClone(store.layouts.get(name)),
    saveErdLayout: async (name: string, a: LayoutArrangement) => {
      store.puts.push(name);
      const saved = stamp(name, structuredClone(a));
      store.layouts.set(name, saved);
      return structuredClone(saved);
    },
    deleteErdLayout: async (name: string) => {
      store.layouts.delete(name);
      return { deleted: name };
    },
  };
});

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({ role: "steward", actingRoles: "steward", capabilities: [] }),
}));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
const selectDomains = vi.hoisted(() => vi.fn());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ domains: ["sales"], checkedDomains, selectDomains }),
}));
const kept = vi.hoisted(() => ({ create: vi.fn(), fetch: vi.fn() }));
vi.mock("../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/favorites")>()),
  createFavorite: kept.create,
  fetchFavorites: async () => ({ favorites: [] }),
  fetchFavorite: kept.fetch,
}));
const TABLES = {
  tables: [{ id: 1, tableName: "orders", domainId: "sales", columns: [] }],
  loading: false,
  refetch: vi.fn(),
};
vi.mock("../../hooks/useAdminQueries", () => ({
  useTables: () => TABLES,
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({
    domains: [{ id: "sales", description: "" }],
    loading: false,
    refetch: vi.fn(),
  }),
}));

// The canvas: its menu slot, the layout it was handed, and the places it reports when saved.
vi.mock("../../components/erd/ErdPanel", () => ({
  ErdPanel: ({
    layoutMenu,
    savedLayout,
    placesRef,
    onArrange,
  }: {
    layoutMenu?: React.ReactNode;
    savedLayout?: SavedLayout | null;
    placesRef?: { current: (() => unknown) | null };
    onArrange?: () => void;
  }) => {
    if (placesRef) {
      placesRef.current = () => ({
        options: OPTIONS,
        collapsed: new Set<string>(),
        tables: new Map([[1, { x: canvas.x, y: 20 }]]),
        entities: new Map(),
        domains: new Map([["sales", { x: 0, y: 0, w: 300, h: 200 }]]),
      });
    }
    return (
      <div>
        {layoutMenu}
        <button data-testid="arrange" onClick={onArrange} />
        <output data-testid="panel-layout">{savedLayout?.name ?? ""}</output>
      </div>
    );
  },
}));

import { SchemaExplorer } from "../SchemaExplorer";

const place = (x: number): SavedLayout => ({
  name: "Sales overview",
  updatedBy: "ada",
  updatedAt: "2026-11-04T10:00:00Z",
  entities: [],
  options: OPTIONS,
  domains: [{ domainId: "sales", selected: false, collapsed: false, x: 0, y: 0, w: 300, h: 200 }],
  tables: [{ tableId: 1, selected: false, x, y: 20 }],
});

function Where() {
  const { search } = useLocation();
  return <output data-testid="where">{search}</output>;
}
const layoutParam = () =>
  new URLSearchParams(screen.getByTestId("where").textContent ?? "").get("layout");
const tableX = (name: string) =>
  (store.layouts.get(name) as SavedLayout).tables.find((t) => t.tableId === 1)?.x;

function openErd(entry = "/schema") {
  render(
    <>
      <Routes>
        <Route path="/schema" element={<SchemaExplorer />} />
      </Routes>
      <Where />
    </>,
    { initialEntries: [entry] },
  );
  fireEvent.click(screen.getByText("ERD"));
}

beforeEach(() => {
  store.layouts = new Map([["Sales overview", place(10)]]);
  store.puts = [];
  canvas.x = 10;
  kept.create.mockReset().mockResolvedValue({ id: 7, label: "Schema" });
  vi.stubGlobal(
    "fetch",
    vi.fn(() => new Promise(() => {})),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Explore's schema ERD and diagram favorites (REQ-2425)", () => {
  it("keeps the diagram as Schema's, and opens it on the ERD whatever tab was left open", async () => {
    openErd();
    const star = await screen.findByTestId("erd-favorite");
    await waitFor(() => expect(star).toBeEnabled());
    fireEvent.click(star);
    await waitFor(() => expect(kept.create).toHaveBeenCalledTimes(1));
    const [label, target] = kept.create.mock.calls[0];
    expect([label, target.objectId, target.state.tables[0].x]).toEqual(["Schema", "schema", 10]);

    cleanup();
    localStorage.setItem("graph.schema-explorer.view", "sdl");
    kept.fetch.mockResolvedValue({ id: 7, kind: "diagram", state: target.state });
    render(
      <Routes>
        <Route path="/schema" element={<SchemaExplorer />} />
      </Routes>,
      {
        initialEntries: [
          { pathname: "/schema", search: "?favorite=7", state: { favoriteOpened: 1 } },
        ],
      },
    );
    expect(await screen.findByTestId("erd-layout-unsaved")).toBeInTheDocument();
    expect(selectDomains).toHaveBeenCalledWith([]);
  });

  it("turns to the ERD again when the same favorite is opened again from SDL", async () => {
    kept.fetch.mockResolvedValue({
      id: 7,
      kind: "diagram",
      state: {
        ...place(10),
        notDrawn: [],
        filter: "",
        panel: null,
        showWithdrawn: false,
        includeParameterized: false,
        tickedDomains: [],
      },
    });
    function Again() {
      const navigate = useNavigate();
      return (
        <button
          data-testid="open-again"
          onClick={() => navigate("/schema?favorite=7", { state: { favoriteOpened: 2 } })}
        />
      );
    }
    render(
      <>
        <Routes>
          <Route path="/schema" element={<SchemaExplorer />} />
        </Routes>
        <Again />
      </>,
      {
        initialEntries: [
          { pathname: "/schema", search: "?favorite=7", state: { favoriteOpened: 1 } },
        ],
      },
    );
    expect(await screen.findByTestId("erd-favorite")).toBeInTheDocument();
    fireEvent.click(screen.getByText("SDL"));
    await waitFor(() => expect(screen.queryByTestId("erd-favorite")).toBeNull());
    fireEvent.click(screen.getByTestId("open-again"));
    expect(await screen.findByTestId("erd-favorite")).toBeInTheDocument();
  });
});

describe("Explore's schema ERD and saved layouts", () => {
  it("offers the Layout menu, and a layout chosen is the one drawn and named in the link", async () => {
    openErd();
    expect(screen.getByTestId("erd-layout-menu").textContent).toContain("Automatic");
    fireEvent.click(screen.getByTestId("erd-layout-menu"));
    fireEvent.click(await screen.findByTestId("erd-layout-choose-Sales overview"));
    await waitFor(() =>
      expect(screen.getByTestId("panel-layout").textContent).toBe("Sales overview"),
    );
    expect(layoutParam()).toBe("Sales overview");
    expect(screen.getByTestId("erd-layout-menu").textContent).toContain("Sales overview");
  });

  it("saves the arrangement as a named layout, then saves to it", async () => {
    openErd("/schema?layout=Sales%20overview");
    await waitFor(() =>
      expect(screen.getByTestId("panel-layout").textContent).toBe("Sales overview"),
    );

    canvas.x = 99;
    fireEvent.click(screen.getByTestId("erd-layout-menu"));
    fireEvent.click(await screen.findByTestId("erd-layout-save-as"));
    fireEvent.change(await screen.findByTestId("erd-layout-name"), {
      target: { value: "Schema review" },
    });
    fireEvent.click(screen.getByTestId("erd-layout-save-as-ok"));

    await waitFor(() =>
      expect(screen.getByTestId("erd-layout-menu").textContent).toContain("Schema review"),
    );
    expect(layoutParam()).toBe("Schema review");
    await waitFor(() =>
      expect(screen.getByTestId("panel-layout").textContent).toBe("Schema review"),
    );
    expect(tableX("Schema review")).toBe(99);
    expect(tableX("Sales overview")).toBe(10);

    canvas.x = 150;
    fireEvent.click(screen.getByTestId("arrange"));
    expect(await screen.findByTestId("erd-layout-unsaved")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("erd-layout-menu"));
    fireEvent.click(await screen.findByTestId("erd-layout-save"));
    await waitFor(() => expect(store.puts).toEqual(["Schema review", "Schema review"]));
    expect(tableX("Schema review")).toBe(150);
  });
});
