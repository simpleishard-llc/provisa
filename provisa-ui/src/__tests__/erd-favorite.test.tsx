// Copyright (c) 2026 Kenneth Stott
// Canary: 7e040ab4-2b69-4a5e-bf8f-038bbf5c9661
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425 (amended 2026-12-25, DIAGRAMS ARE FAVORITES): the star by the ERD's Layout menu keeps the
// page as it stands at the press, and a favorite opened puts it back through the restore a saved
// layout takes: the places, the focus, the filter, the panel, the ticked domains, Show withdrawn
// and the parameterized tables. ErdView is real; the canvas and the stores are stood in for.

import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { notifications } from "@mantine/notifications";
import { render } from "../test-utils/render";
import { useNavPayload } from "../hooks/useNavPayload";
import type { ErdDiagramState, LayoutArrangement } from "../api/erdLayouts";
import type { OpenedFavorite } from "../api/favorites";
import * as favoritesApi from "../api/favorites";

const OPTIONS = {
  view: "tables",
  columnDetail: "all",
  edgeRouting: "taxi",
  gridSnap: 10,
  showOrphans: false,
} as const;

vi.mock("../api/erdLayouts", () => ({
  fetchErdLayouts: async () => ({ layouts: [] }),
  fetchErdLayout: vi.fn(),
  saveErdLayout: vi.fn(),
  deleteErdLayout: vi.fn(),
}));
vi.mock("../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/favorites")>()),
  createFavorite: vi.fn(),
  fetchFavorites: vi.fn(async () => ({ favorites: [] as unknown[] })),
  fetchFavorite: vi.fn(),
  deleteFavorite: vi.fn(async (id: number) => ({ deleted: id })),
}));
const createFavorite = vi.mocked(favoritesApi.createFavorite);
const deleteFavorite = vi.mocked(favoritesApi.deleteFavorite);
const fetchFavorite = vi.mocked(favoritesApi.fetchFavorite);
/** The star, once the favorites are read. */
const star = async () => {
  const button = await screen.findByTestId("erd-favorite");
  await waitFor(() => expect(button).toBeEnabled());
  return button;
};

const model = vi.hoisted(() => ({
  tables: [] as { id: number; tableName: string; domainId: string; columns: unknown[] }[],
  asked: [] as boolean[],
}));
vi.mock("../hooks/useAdminQueries", () => ({
  useTables: ({ includeWithdrawn }: { includeWithdrawn: boolean }) => {
    model.asked.push(includeWithdrawn);
    return { tables: model.tables, loading: false, refetch: vi.fn() };
  },
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({
    domains: [
      { id: "sales", description: "" },
      { id: "hr", description: "" },
    ],
    loading: false,
    refetch: vi.fn(),
  }),
}));
const NO_TAGS = vi.hoisted(() => ({ tagAssignments: [] }));
vi.mock("../hooks/useTagQueries", () => ({ useTagAssignments: () => NO_TAGS }));
// One Set for every render, as the provider's state is.
const checkedDomains = vi.hoisted(() => new Set<string>(["sales", "hr"]));
const selectDomains = vi.hoisted(() => vi.fn());
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ checkedDomains, domains: ["sales", "hr"], selectDomains }),
}));
vi.mock("../mcp/screenState", () => ({ useScreenInputs: () => undefined }));
const READER = vi.hoisted(() => ({ capabilities: [], selectedRoles: [] }));
vi.mock("../context/AuthContext", () => ({ useAuth: () => READER }));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => true }));
vi.mock("../components/list/panelLeave", () => ({
  useLeaveGuard: () => (go: () => void) => go(),
}));

const canvas = vi.hoisted(() => ({
  x: 10,
  drawn: true,
  stood: null as unknown,
  /** Says the places changed, as the canvas does when a box stops. */
  moved: () => {},
}));
vi.mock("../components/erd/ErdPanel", () => ({
  ErdPanel: ({
    layoutMenu,
    overlay,
    savedLayout,
    placesRef,
    onPlaces,
    tables,
  }: {
    layoutMenu: React.ReactNode;
    overlay: React.ReactNode;
    savedLayout: LayoutArrangement | null;
    placesRef: { current: (() => unknown) | null };
    onPlaces: () => void;
    tables: { id: number }[];
  }) => {
    canvas.stood = savedLayout;
    canvas.moved = onPlaces;
    placesRef.current = () =>
      canvas.drawn
        ? {
            options: OPTIONS,
            collapsed: new Set<string>(["hr"]),
            tables: new Map(
              tables.filter((t) => t.id !== 2).map((t) => [t.id, { x: canvas.x, y: 20 }]),
            ),
            entities: new Map(),
            domains: new Map([["sales", { x: 0, y: 0, w: 300, h: 200 }]]),
          }
        : null;
    return (
      <div>
        {layoutMenu}
        {overlay}
        <output data-testid="drawn">{tables.map((t) => t.id).join(",")}</output>
      </div>
    );
  },
}));

import { ErdView } from "../components/erd/ErdView";
import { getStored } from "../lib/browserStorage";

const table = (id: number, tableName: string, domainId: string) => ({
  id,
  tableName,
  domainId,
  columns: [],
});
const STATE: ErdDiagramState = {
  options: OPTIONS,
  domains: [{ domainId: "sales", selected: true, collapsed: false, x: 0, y: 0, w: 300, h: 200 }],
  tables: [{ tableId: 1, selected: true, x: 70, y: 80 }],
  entities: [],
  notDrawn: [{ tableId: 2, selected: false }],
  filter: "orders",
  panel: { kind: "table", id: "1" },
  showWithdrawn: true,
  includeParameterized: true,
  tickedDomains: ["sales"],
};
const favorite = (state: ErdDiagramState | null): OpenedFavorite => ({
  id: 7,
  kind: "diagram",
  label: "orders",
  language: null,
  text: null,
  objectId: "tables",
  createdAt: "2026-12-25T00:00:00Z",
  available: state !== null,
  target: null,
  state,
});

function Where() {
  const { search } = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <output data-testid="where">{search}</output>
      <button
        data-testid="open-again"
        onClick={() => navigate("/tables?view=erd&favorite=7", { state: { favoriteOpened: 2 } })}
      />
    </>
  );
}
const link = () => new URLSearchParams(screen.getByTestId("where").textContent ?? "");

/** The favorite pressed in Favorites: its link, marked as the press marks it. */
const PRESSED = {
  pathname: "/tables",
  search: "?view=erd&favorite=7",
  state: { favoriteOpened: 1 },
};

function openErd(entry: string | typeof PRESSED, selected: string | null = null) {
  render(
    <>
      <Routes>
        <Route
          path="/tables"
          element={<ErdView page="tables" selected={selected} onOpen={() => undefined} />}
        />
      </Routes>
      <Where />
    </>,
    { initialEntries: [entry] },
  );
}

beforeEach(() => {
  localStorage.clear();
  model.tables = [
    table(1, "orders", "sales"),
    table(2, "customers", "sales"),
    table(3, "pay", "hr"),
  ];
  model.asked = [];
  canvas.x = 10;
  canvas.drawn = true;
  canvas.stood = null;
  selectDomains.mockReset();
  createFavorite.mockReset();
  createFavorite.mockResolvedValue(favorite(STATE));
  fetchFavorite.mockReset();
  fetchFavorite.mockImplementation(async () => favorite(structuredClone(STATE)));
});

describe("the star keeps the ERD as it stands", () => {
  it("reads the places at the press, under Automatic, and names it by the filter", async () => {
    openErd("/tables?view=erd&objects=sales.orders&erdFilter=orders", "1");
    const button = await star();
    canvas.x = 99; // moved after the page was drawn
    fireEvent.click(button);
    await waitFor(() => expect(createFavorite).toHaveBeenCalledTimes(1));
    const [label, target] = createFavorite.mock.calls[0];
    expect(label).toBe("orders");
    expect(target).toEqual({
      kind: "diagram",
      objectId: "tables",
      state: {
        options: OPTIONS,
        domains: [
          // Objects alone show their own domains: the state names them.
          { domainId: "sales", selected: true, collapsed: false, x: 0, y: 0, w: 300, h: 200 },
          { domainId: "hr", selected: false, collapsed: true, x: null, y: null, w: null, h: null },
        ],
        tables: [{ tableId: 1, selected: true, x: 99, y: 20 }],
        entities: [],
        notDrawn: [
          { tableId: 2, selected: false },
          { tableId: 3, selected: false },
        ],
        filter: "orders",
        panel: { kind: "table", id: "1" },
        showWithdrawn: false,
        includeParameterized: false,
        tickedDomains: ["sales", "hr"],
      },
    });
  });

  it("is named by its page with no filter, and keeps no panel when none is open", async () => {
    openErd("/tables?view=erd");
    fireEvent.click(await star());
    await waitFor(() => expect(createFavorite).toHaveBeenCalledTimes(1));
    const [label, target] = createFavorite.mock.calls[0];
    expect(label).toBe("Tables");
    expect((target as { state: ErdDiagramState }).state.panel).toBeNull();
  });

  it("keeps nothing while the diagram is not drawn, and says so", async () => {
    canvas.drawn = false;
    const said = vi.spyOn(notifications, "show");
    openErd("/tables?view=erd");
    fireEvent.click(await star());
    await waitFor(() =>
      expect(said).toHaveBeenCalledWith({ color: "red", message: "The diagram is not drawn yet" }),
    );
    expect(createFavorite).not.toHaveBeenCalled();
  });

  it("is idle when the filter leaves no table", async () => {
    openErd("/tables?view=erd&erdFilter=nothing-of-that-name");
    expect(await screen.findByTestId("erd-favorite")).toBeDisabled();
  });
});

describe("the star of a diagram in Favorites", () => {
  it("is filled in while the diagram stands as it was kept, and a press takes it out", async () => {
    openErd("/tables?view=erd");
    fireEvent.click(await star());
    await waitFor(() => expect(createFavorite).toHaveBeenCalledTimes(1));
    const button = await star();
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "true"));
    expect(button).toHaveAccessibleName("Remove from favorites");
    // A box moved: another diagram, not kept.
    canvas.x = 50;
    act(() => canvas.moved());
    expect(button).toHaveAttribute("data-filled", "false");
    // Within a pixel of where it stood, it is the one kept.
    canvas.x = 10.6;
    act(() => canvas.moved());
    expect(button).toHaveAttribute("data-filled", "true");
    fireEvent.click(button);
    await waitFor(() => expect(deleteFavorite).toHaveBeenCalledWith(7));
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "false"));
    expect(createFavorite).toHaveBeenCalledTimes(1);
  });

  it("is filled in on a visit whose diagram is one kept before", async () => {
    openErd("/tables?view=erd");
    fireEvent.click(await star());
    await waitFor(() => expect(createFavorite).toHaveBeenCalledTimes(1));
    const kept = createFavorite.mock.calls[0][1] as { state: ErdDiagramState };
    cleanup();
    const { state: _state, ...listed } = favorite(kept.state);
    vi.mocked(favoritesApi.fetchFavorites).mockResolvedValueOnce({
      favorites: [listed, { ...listed, id: 8, objectId: "views" }],
    });
    fetchFavorite.mockResolvedValue(favorite(kept.state));
    openErd("/tables?view=erd");
    await waitFor(async () => expect(await star()).toHaveAttribute("data-filled", "true"));
    // Another page's diagram is not read for it.
    expect(fetchFavorite.mock.calls).toEqual([[7]]);
  });
});

describe("a diagram favorite opened", () => {
  it("puts the page back as it was kept", async () => {
    openErd(PRESSED);
    await waitFor(() => expect(link().get("erdFilter")).toBe("orders"));
    expect(fetchFavorite).toHaveBeenCalledWith(7);
    expect(link().get("domains")).toBe("sales");
    expect(link().get("objects")).toBe("sales.orders");
    expect(link().get("table")).toBe("1");
    expect(canvas.stood).toEqual(STATE);
    expect(selectDomains).toHaveBeenCalledWith(["sales"]);
    expect(model.asked.at(-1)).toBe(true); // Show withdrawn
    expect(getStored("graph.erd.tables.includeParameterized")).toBe("true");
    // It makes no shared layout: the menu says Automatic, unsaved.
    expect(screen.getByTestId("erd-layout-menu").textContent).toContain("Automatic");
    expect(screen.getByTestId("erd-layout-unsaved")).toBeInTheDocument();
  });

  it("is put back on a page that draws its diagram only once its list is read", async () => {
    function LoadingPage() {
      useNavPayload(() => undefined);
      const [loaded, setLoaded] = useState(false);
      return loaded ? (
        <ErdView page="tables" onOpen={() => undefined} />
      ) : (
        <button data-testid="loaded" onClick={() => setLoaded(true)} />
      );
    }
    render(
      <>
        <LoadingPage />
        <Where />
      </>,
      { initialEntries: [PRESSED] },
    );
    fireEvent.click(screen.getByTestId("loaded"));
    await waitFor(() => expect(link().get("erdFilter")).toBe("orders"));
    expect(selectDomains).toHaveBeenCalledWith(["sales"]);
  });

  it("offers a table new since the save that matches in the tray, and no other", async () => {
    model.tables = [
      ...model.tables,
      table(4, "orders_2027", "sales"),
      table(5, "suppliers", "sales"),
    ];
    openErd(PRESSED);
    expect(await screen.findByTestId("erd-new-place-4")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("erd-new-place-5")).toBeNull());
    expect(screen.getByTestId("drawn").textContent).toBe("1");
    // With the filter cleared, the table the page already held is drawn: it is not new.
    fireEvent.change(screen.getByTestId("erd-filter"), { target: { value: "" } });
    await waitFor(() => expect(screen.getByTestId("drawn").textContent).toBe("1,2,3"));
    expect(screen.queryByTestId("erd-new-place-2")).toBeNull();
  });

  it("names nothing the role lost since the save", async () => {
    // The server leaves payroll's table and domain out; the model the page reads holds neither.
    model.tables = [table(1, "orders", "sales")];
    openErd(PRESSED);
    await waitFor(() => expect(link().get("objects")).toBe("sales.orders"));
    expect(screen.queryByTestId("erd-focus-missing")).toBeNull();
    expect(document.body.textContent).not.toContain("customers");
  });

  it("says when it is no longer available, and changes nothing", async () => {
    fetchFavorite.mockResolvedValue(favorite(null));
    openErd(PRESSED);
    expect((await screen.findByTestId("erd-layout-error")).textContent).toContain(
      "You can no longer open this",
    );
    expect(selectDomains).not.toHaveBeenCalled();
    expect(canvas.stood).toBeNull();
  });

  it("is put back again when it is opened again on its own page", async () => {
    openErd(PRESSED);
    await waitFor(() => expect(link().get("erdFilter")).toBe("orders"));
    fireEvent.change(screen.getByTestId("erd-filter"), { target: { value: "customers" } });
    await waitFor(() => expect(link().get("erdFilter")).toBe("customers"));
    expect(fetchFavorite).toHaveBeenCalledTimes(1);
    act(() => screen.getByTestId("open-again").click());
    await waitFor(() => expect(link().get("erdFilter")).toBe("orders"));
    expect(fetchFavorite).toHaveBeenCalledTimes(2);
  });

  it("leaves what the reader changed since on a reload or Back, and stands the places", async () => {
    openErd("/tables?view=erd&favorite=7&erdFilter=customers");
    await waitFor(() => expect(canvas.stood).toEqual(STATE));
    expect(link().get("erdFilter")).toBe("customers");
    expect(link().get("objects")).toBeNull();
    expect(link().get("table")).toBeNull();
    expect(selectDomains).not.toHaveBeenCalled();
    expect(model.asked).not.toContain(true);
    expect(getStored("graph.erd.tables.includeParameterized")).toBeNull();
  });

  it("is let go when a layout is chosen", async () => {
    openErd(PRESSED);
    await waitFor(() => expect(canvas.stood).toEqual(STATE));
    fireEvent.click(screen.getByTestId("erd-layout-menu"));
    fireEvent.click(await screen.findByTestId("erd-layout-automatic"));
    await waitFor(() => expect(link().get("favorite")).toBeNull());
    expect(canvas.stood).toBeNull();
    expect(screen.queryByTestId("erd-layout-unsaved")).toBeNull();
  });
});
