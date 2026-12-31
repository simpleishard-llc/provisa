// Copyright (c) 2026 Kenneth Stott
// Canary: 587a45d5-9bba-4d93-9c28-758bbc2b8f4f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: the ERD in its Entities view, by the requirement's own scenario: customer tables in a
// CRM, a billing and a web source; pets and vets joined by TREATED_BY through pet_visits; inquiries
// with a customer key. Drawn by the real cytoscape; the clicks are taps on the diagram's elements.

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation, useSearchParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ErdDiagramState, LayoutArrangement } from "../api/erdLayouts";
import { render } from "../test-utils/render";
import {
  ENTITY_TABLES,
  IDS,
  entityDomains,
  entityRelationships,
} from "../test-utils/erdEntityFixture";

interface Cy {
  getElementById(id: string): {
    length: number;
    emit(event: string): void;
    position(): { x: number; y: number };
    position(to: { x: number; y: number }): void;
  };
  nodes(selector?: string): { map<T>(f: (n: { id(): string }) => T): T[] };
  edges(): {
    map<T>(f: (e: { id(): string; data(k: string): unknown; style(k: string): string }) => T): T[];
  };
}
const drawn = vi.hoisted(() => ({ cy: null as unknown }));
vi.mock("cytoscape", async (importOriginal) => {
  const real = (await importOriginal<{ default: (...a: unknown[]) => unknown }>()).default;
  const keeping = Object.assign((...args: unknown[]) => {
    const made = real(...args);
    if (typeof args[0] !== "string") drawn.cy = made;
    return made;
  }, real);
  return { default: keeping };
});

// jsdom has no canvas: the real cytoscape draws on a context that accepts every call.
HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement) {
  const state: Record<string, unknown> = {};
  return new Proxy(state, {
    get: (t, k: string) =>
      k in t
        ? t[k]
        : k === "measureText"
          ? () => ({ width: 10 })
          : k === "canvas"
            ? this
            : () => undefined,
    set: (t, k: string, v) => {
      t[k] = v;
      return true;
    },
  });
} as unknown as typeof HTMLCanvasElement.prototype.getContext;

const saved = vi.hoisted(() => ({ blobs: [] as Blob[] }));
vi.mock("../components/graph/graph-export", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph/graph-export")>()),
  downloadBlob: (blob: Blob) => saved.blobs.push(blob),
}));

const store = vi.hoisted(() => ({ layouts: new Map<string, unknown>() }));
vi.mock("../api/erdLayouts", () => ({
  fetchErdLayouts: async () => ({
    layouts: [...store.layouts.keys()].map((name) => ({
      name,
      updatedBy: "ada",
      updatedAt: "2026-12-25T10:00:00Z",
    })),
  }),
  fetchErdLayout: async (name: string) => structuredClone(store.layouts.get(name)),
  saveErdLayout: async (name: string, a: LayoutArrangement) => {
    store.layouts.set(name, {
      ...structuredClone(a),
      name,
      updatedBy: "ada",
      updatedAt: "2026-12-25T10:00:00Z",
    });
    return structuredClone(store.layouts.get(name));
  },
}));

// REQ-2425: the favorites, as the server keeps them.
const favorites = vi.hoisted(() => ({ states: [] as unknown[] }));
vi.mock("../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/favorites")>()),
  createFavorite: async (label: string, target: { state: unknown }) => {
    favorites.states.push(structuredClone(target.state));
    return { id: favorites.states.length, kind: "diagram", label };
  },
  fetchFavorites: async () => ({ favorites: [] }),
  fetchFavorite: async (id: number) => ({
    id,
    kind: "diagram",
    state: structuredClone(favorites.states[id - 1]),
  }),
}));

// What the reader is answered: the tables and the entities, each cut to those they may read.
const reader = vi.hoisted(() => ({ hidden: [] as number[], problem: null as string | null }));
vi.mock("../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/entities")>()),
  fetchEntityTables: async () => {
    if (reader.problem !== null) throw new Error(reader.problem);
    const reads = (ids: number[]) => ids.filter((id) => !reader.hidden.includes(id));
    return {
      views: ENTITY_TABLES.entities.views,
      entities: ENTITY_TABLES.entities.entities.map((e) => ({
        ...e,
        tables: reads(e.tables),
        references: reads(e.references),
      })),
    };
  },
}));
const answers = vi.hoisted(() => ({ tables: { tables: [] as unknown[], loading: false } }));
const RELS = { relationships: entityRelationships, loading: false };
const DOMAINS = { domains: entityDomains, loading: false };
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTables: () => answers.tables,
  useAllRelationships: () => RELS,
  useDomains: () => DOMAINS,
}));
const TAGS = vi.hoisted(() => ({ tagAssignments: [] }));
vi.mock("../hooks/useTagQueries", () => ({ useTagAssignments: () => TAGS }));
const FILTER = vi.hoisted(() => ({
  checkedDomains: new Set<string>(),
  domains: ["crm", "billing", "web", "store", "entities"],
  domainsEnabled: true,
  setDomainMenuOpen: () => undefined,
  selectDomains: vi.fn(),
}));
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => FILTER }));
const READER = vi.hoisted(() => ({
  capabilities: ["admin", "glossary_read", "table_registration", "create_relationship"],
  selectedRoles: ["admin"],
  role: "admin",
  domainAccess: ["*"],
}));
vi.mock("../context/AuthContext", () => ({ useAuth: () => READER }));

import { ErdView } from "../components/erd/ErdView";
import { ErdToggle } from "../components/erd/ErdToggle";
import { RelationshipRead } from "../components/relationships/RelationshipRead";
import { getStored, setStored } from "../lib/browserStorage";
import { readScreen } from "../mcp/screenState";

const opened = vi.fn();
/** The Relationships page as a line's choice reaches it: its ERD, and the relationship's detail. */
function Relationships() {
  const id = useSearchParams()[0].get("relationship");
  const rel = entityRelationships.find((r) => String(r.id) === id);
  return (
    <>
      <ErdView page="relationships" selected={id} onOpen={opened} />
      {rel && (
        <RelationshipRead
          rel={rel}
          section="join"
          junction={ENTITY_TABLES.tables.find((t) => t.id === rel.viaTableId)}
          tableDomainById={{}}
          domainsEnabled={false}
        />
      )}
    </>
  );
}
/** The Entities page as its panel's entity reaches the ERD. */
function Entities() {
  return (
    <>
      <ErdToggle page="entities" label="ERD" />
      <ErdView page="entities" selected={useSearchParams()[0].get("entity")} onOpen={opened} />
    </>
  );
}
function Where() {
  const { pathname, search } = useLocation();
  return <output data-testid="where">{`${pathname}${search}`}</output>;
}
const open = (url: string | { pathname: string; search: string; state: unknown }) =>
  render(
    <>
      <Routes>
        <Route path="/tables" element={<ErdView page="tables" onOpen={opened} />} />
        <Route path="/schema" element={<ErdView page="schema" />} />
        <Route path="/relationships" element={<Relationships />} />
        <Route path="/context/entities" element={<Entities />} />
      </Routes>
      <Where />
    </>,
    { initialEntries: [url] },
  );
const where = () => new URL(screen.getByTestId("where").textContent as string, "http://x");

const cy = () => drawn.cy as Cy;
const nodes = () =>
  drawn.cy === null
    ? []
    : cy()
        .nodes()
        .map((n) => n.id())
        .sort();
const t = (...names: (keyof typeof IDS)[]) => names.map((n) => `t:${IDS[n]}`);
const has = (ids: string[]) => ids.filter((id) => nodes().includes(id));
/** The lines drawn, each by its ends, with its label and whether it is dashed. */
const lines = () =>
  cy()
    .edges()
    .map((e) => ({
      id: e.id(),
      ends: [e.data("source"), e.data("target")].sort().join(" "),
      label: e.data("label") as string,
      style: e.style("line-style"),
    }));
const line = (a: string, b: string) => lines().find((l) => l.ends === [a, b].sort().join(" "));
const shows = (id: string) => waitFor(() => expect(nodes()).toContain(id));
const tap = (id: string) => act(() => cy().getElementById(id).emit("tap"));
/** A box's own control. jsdom gives the canvas no size, so it is placed nowhere. */
const toggleOf = (id: string) => screen.findByTestId(`graph-box-toggle-${id}`);
const choose = (view: "Tables" | "Entities") =>
  fireEvent.click(within(screen.getByTestId("erd-view-switch")).getByLabelText(view));
const chosen = () =>
  (
    within(screen.getByTestId("erd-view-switch")).getByRole("radio", {
      checked: true,
    }) as HTMLInputElement
  ).value;

const SOURCES = t("customers", "accounts", "visitors");

beforeEach(() => {
  window.localStorage.clear();
  drawn.cy = null;
  saved.blobs = [];
  store.layouts.clear();
  favorites.states = [];
  reader.hidden = [];
  reader.problem = null;
  answers.tables = { tables: ENTITY_TABLES.tables, loading: false };
  FILTER.checkedDomains = new Set();
  opened.mockClear();
});

describe("the requirement's scenario", () => {
  it("draws one Customer box for its three tables, Pet and Vet joined by TREATED_BY, and inquiries a table linked to Customer", async () => {
    open("/tables?view=erd");
    await shows(SOURCES[0]);
    expect(has(SOURCES)).toEqual(SOURCES);
    expect(chosen()).toBe("tables");

    choose("Entities");
    await shows("e:customer");
    expect(has(SOURCES)).toEqual([]);
    expect(has(["e:pet", "e:vet"])).toEqual(["e:pet", "e:vet"]);
    expect(has(t("petVisits"))).toEqual([]);
    expect(line("e:pet", "e:vet")?.label).toContain("TREATED_BY");
    expect(line("e:pet", "e:vet")?.style).toBe("solid");
    const [inquiries] = t("inquiries");
    expect(has([inquiries])).toEqual([inquiries]);
    expect(line(inquiries, "e:customer")?.style).toBe("dashed");
  });

  it("expands Customer to its three tables by the box's own control, and collapses it again", async () => {
    open("/context/entities?view=erd");
    await shows("e:customer");
    fireEvent.click(await toggleOf("e:customer"));
    await shows(SOURCES[0]);
    expect(has(SOURCES)).toEqual(SOURCES);
    expect(has(["e:pet"])).toEqual(["e:pet"]);
    // Never the click that opens the entity.
    expect(opened).not.toHaveBeenCalled();
    fireEvent.click(await toggleOf("e:customer"));
    await waitFor(() => expect(has(SOURCES)).toEqual([]));
    tap("e:customer");
    expect(opened).toHaveBeenCalledExactlyOnceWith("customer");
  });

  it("shows pet_visits and its columns when the TREATED_BY line is chosen", async () => {
    open("/tables?view=erd&erdView=entities");
    await shows("e:pet");
    tap(line("e:pet", "e:vet")!.id);
    const junction = await screen.findByTestId("relationship-read-junction");
    expect(where().pathname).toBe("/relationships");
    expect(where().searchParams.get("erdView")).toBe("entities");
    expect(junction).toHaveTextContent("pet_visits");
    const columns = screen.getByTestId("relationship-read-junction-columns");
    for (const c of ["visit_id", "pet_id", "vet_id"]) expect(columns).toHaveTextContent(c);
  });

  it("holds two tables for a reader who may not read billing, and says nothing of a third", async () => {
    reader.hidden = [IDS.accounts];
    answers.tables = {
      tables: ENTITY_TABLES.tables.filter((tb) => tb.id !== IDS.accounts),
      loading: false,
    };
    const { container } = open("/context/entities?view=erd");
    await shows("e:customer");
    fireEvent.click(await toggleOf("e:customer"));
    await shows(SOURCES[0]);
    // The box is there, round the two it may read.
    expect(has(["e:customer"])).toEqual(["e:customer"]);
    expect(has(SOURCES)).toEqual(t("customers", "visitors"));
    expect(container).not.toHaveTextContent(/accounts|billing/);
    await exported();
    expect(JSON.stringify(await exported())).not.toMatch(/accounts|billing/);
  });

  it("draws no box for an entity none of whose tables, its hub included, the reader may read", async () => {
    const hidden: number[] = [IDS.customers, IDS.accounts, IDS.visitors, IDS.customerHub];
    reader.hidden = hidden;
    answers.tables = {
      tables: ENTITY_TABLES.tables.filter((tb) => !hidden.includes(tb.id)),
      loading: false,
    };
    open("/context/entities?view=erd");
    await shows("e:pet");
    expect(nodes().filter((id) => id.includes("customer"))).toEqual([]);
    expect(JSON.stringify(await exported())).not.toMatch(/"customer"|visitors|accounts/);
  });

  it("opens in Entities from the Entities page", async () => {
    open("/context/entities?view=erd");
    await shows("e:customer");
    expect(chosen()).toBe("entities");
  });
});

const exported = async () => {
  fireEvent.click(screen.getByTestId("erd-download"));
  const menu = await screen.findByTestId("erd-download-menu");
  const before = saved.blobs.length;
  fireEvent.click(within(menu).getByTestId("erd-export-json"));
  await waitFor(() => expect(saved.blobs.length).toBe(before + 1));
  const text = await new Promise<string>((done) => {
    const r = new FileReader();
    r.onload = () => done(r.result as string);
    r.readAsText(saved.blobs[before]);
  });
  return JSON.parse(text) as {
    entities?: { name: string; tables: string[] }[];
    tables: { id: number }[];
  };
};

describe("one ERD shown in many places", () => {
  it("keeps the view chosen in one place for that place only", async () => {
    const tables = open("/tables?view=erd");
    await shows(SOURCES[0]);
    choose("Entities");
    await shows("e:customer");
    tables.unmount();

    drawn.cy = null;
    const schema = open("/schema");
    await shows(SOURCES[0]);
    expect(chosen()).toBe("tables");
    schema.unmount();

    drawn.cy = null;
    open("/tables?view=erd");
    await shows("e:customer");
    expect(chosen()).toBe("entities");
  });

  it("opens a link in the view it names, and the place keeps its own", async () => {
    const link = open("/tables?view=erd&erdView=entities");
    await shows("e:customer");
    link.unmount();
    drawn.cy = null;
    open("/tables?view=erd");
    await shows(SOURCES[0]);
    expect(chosen()).toBe("tables");
  });

  it("opens an entity chosen on Tables on the Entities page, with what is drawn", async () => {
    open("/tables?view=erd&erdView=entities&erdFilter=customer");
    await shows("e:customer");
    tap("e:customer");
    await waitFor(() => expect(where().pathname).toBe("/context/entities"));
    expect(where().searchParams.get("entity")).toBe("customer");
    expect(where().searchParams.get("erdFilter")).toBe("customer");
  });

  it("narrows to an entity: its box and what its lines reach, in either view", async () => {
    open("/context/entities?view=erd&entities=customer");
    await shows("e:customer");
    expect(has(["e:pet", "e:vet"])).toEqual([]);
    expect(has(t("inquiries"))).toEqual(t("inquiries"));
    expect(screen.getByTestId("erd-focus-bar")).toHaveTextContent("customer");
    choose("Tables");
    await shows(SOURCES[0]);
    expect(has([...SOURCES, ...t("inquiries")])).toEqual([...SOURCES, ...t("inquiries")]);
    expect(has(t("pets", "vets"))).toEqual([]);
    fireEvent.click(screen.getByTestId("erd-show-all"));
    await shows(t("pets")[0]);
  });

  it("narrows to an entity whose tables' domains the page's filter leaves unticked, and Show all leaves the filter standing", async () => {
    FILTER.checkedDomains = new Set(["store"]);
    open("/context/entities?view=erd&entities=customer");
    await shows("e:customer");
    fireEvent.click(await toggleOf("e:customer"));
    await shows(SOURCES[0]);
    expect(has(SOURCES)).toEqual(SOURCES);
    fireEvent.click(screen.getByTestId("erd-show-all"));
    await shows("e:pet");
    expect(has(["e:customer", ...SOURCES])).toEqual([]);
  });

  // REQ-2459: every table has a line to meta's list of tables, which is nothing of an entity's.
  describe("the system domains on the Entities page", () => {
    const REGISTERED = 900;
    beforeEach(() => {
      const [of] = ENTITY_TABLES.tables;
      const listing = { ...of, id: REGISTERED, tableName: "registered_tables", domainId: "meta" };
      answers.tables = { tables: [...ENTITY_TABLES.tables, listing], loading: false };
      const [rel] = entityRelationships;
      const hasTable = {
        ...rel,
        id: 9001,
        sourceTableId: IDS.inquiries,
        targetTableId: REGISTERED,
        viaTableId: null,
      };
      const customers = { ...hasTable, id: 9002, sourceTableId: IDS.customers };
      RELS.relationships = [...entityRelationships, hasTable, customers];
      DOMAINS.domains = [...entityDomains, { ...entityDomains[0], id: "meta" }];
    });
    afterEach(() => {
      RELS.relationships = entityRelationships;
      DOMAINS.domains = entityDomains;
    });
    const META = ["d:meta", `t:${REGISTERED}`];

    it("are not drawn for an entity, nor once all are shown", async () => {
      open("/context/entities?view=erd&entities=customer");
      await shows("e:customer");
      expect(has(t("inquiries"))).toEqual(t("inquiries"));
      expect(has(META)).toEqual([]);
      fireEvent.click(screen.getByTestId("erd-show-all"));
      await shows("e:pet");
      expect(has(META)).toEqual([]);
    });

    it("are drawn where the link names one", async () => {
      open("/context/entities?view=erd&entities=customer&objects=meta.registered_tables");
      await shows("e:customer");
      await shows(META[1]);
    });

    it("are drawn while the reader has one ticked", async () => {
      FILTER.checkedDomains = new Set(["crm", "billing", "web", "store", "meta"]);
      open("/context/entities?view=erd");
      await shows(META[1]);
    });
  });

  it("filters by an entity's name or a table's, the box kept whole", async () => {
    open("/context/entities?view=erd&erdFilter=visitors");
    await shows("e:customer");
    expect(has(["e:pet", ...t("inquiries")])).toEqual([]);
    fireEvent.click(await toggleOf("e:customer"));
    await shows(SOURCES[0]);
    expect(has(SOURCES)).toEqual(SOURCES);
  });

  it("says why when the entities cannot be read, and still offers Tables", async () => {
    reader.problem = "the entities could not be resolved";
    open("/context/entities?view=erd");
    expect(await screen.findByTestId("erd-entities-problem")).toHaveTextContent(reader.problem);
    choose("Tables");
    await shows(SOURCES[0]);
  });

  // The pointer over what a click opens: an expanded entity is a group, and opens its panel.
  it("shows the pointer over an expanded entity, and not over a domain", async () => {
    open("/context/entities?view=erd&expanded=customer");
    await shows("e:customer");
    const container = (cy() as unknown as { container(): HTMLElement }).container();
    const over = (id: string) =>
      act(() =>
        (cy().getElementById(id) as unknown as { emit(e: unknown): void }).emit({
          type: "mouseover",
          renderedPosition: { x: 10, y: 10 },
        }),
      );
    over("e:customer");
    expect(container.style.cursor).toBe("pointer");
    const domain = nodes().find((id) => id.startsWith("d:"));
    expect(domain).toBeDefined();
    over(domain as string);
    expect(container.style.cursor).toBe("");
  });

  it("tells Polly the view on and the entities expanded", async () => {
    open("/context/entities?view=erd&expanded=customer");
    await shows(SOURCES[0]);
    HTMLElement.prototype.checkVisibility = () => true;
    window.history.pushState({}, "", "/context/entities");
    const read = await readScreen(1000);
    expect(read).toMatchObject({ inputs: { erdView: "entities", expanded: ["customer"] } });
  });
});

const laidOut = () =>
  waitFor(() => expect(screen.queryByTestId("erd-laying-out")).not.toBeInTheDocument());

describe("a diagram favorite (REQ-2425) in the Entities view", () => {
  const keep = async (n = 1): Promise<ErdDiagramState> => {
    await laidOut();
    const star = screen.getByTestId("erd-favorite");
    await waitFor(() => expect(star).toBeEnabled());
    fireEvent.click(star);
    await waitFor(() => expect(favorites.states).toHaveLength(n));
    return favorites.states[n - 1] as ErdDiagramState;
  };
  /** The favorite pressed in Favorites, on the page it was kept on. */
  const press = (pathname: string, id = 1) =>
    open({ pathname, search: `?view=erd&favorite=${id}`, state: { favoriteOpened: 1 } });
  const option = (place: string, name: string) => getStored(`erd.${place}.${name}`);
  const keptIn = (state: ErdDiagramState) =>
    state.tables.map((tb) => tb.tableId).sort((a, b) => a - b);

  it("puts the Entities view back with its options, its boxes, its focus and its panel", async () => {
    setStored("erd.entities.columnDetail", "all");
    setStored("erd.entities.edgeRouting", "taxi");
    setStored("erd.entities.gridSnap", "10");
    setStored("erd.entities.showOrphans", "false");
    const page = open(
      "/context/entities?view=erd&entities=customer&expanded=customer&erdFilter=customer&entity=customer",
    );
    await shows(SOURCES[0]);
    const state = await keep();
    expect(state.options).toEqual({
      view: "entities",
      columnDetail: "all",
      edgeRouting: "taxi",
      gridSnap: 10,
      showOrphans: false,
    });
    expect(state.entities).toEqual([
      expect.objectContaining({ name: "customer", selected: true, expanded: true }),
    ]);
    expect(state.panel).toEqual({ kind: "entity", id: "customer" });
    page.unmount();

    // The page has been left otherwise since.
    localStorage.clear();
    setStored("erd.entities.view", "tables");
    drawn.cy = null;
    press("/context/entities");
    await shows("e:customer");
    await shows(SOURCES[0]);
    expect(chosen()).toBe("entities");
    await waitFor(() => expect(where().searchParams.get("entities")).toBe("customer"));
    expect(where().searchParams.get("erdFilter")).toBe("customer");
    expect(where().searchParams.get("entity")).toBe("customer");
    await waitFor(() =>
      expect(
        ["view", "columnDetail", "edgeRouting", "gridSnap", "showOrphans"].map((o) =>
          option("entities", o),
        ),
      ).toEqual(["entities", "all", "taxi", "10", "false"]),
    );
    // No other place's.
    expect(option("tables", "view")).toBeNull();
  });

  it("stands each entity's box where it was left", async () => {
    const page = open("/tables?view=erd&erdView=entities");
    await shows("e:pet");
    await laidOut();
    act(() => cy().getElementById("e:pet").position({ x: 1234, y: 567 }));
    const state = await keep();
    expect(state.entities.find((e) => e.name === "pet")).toMatchObject({ x: 1234, y: 567 });
    page.unmount();

    drawn.cy = null;
    press("/tables");
    await shows("e:pet");
    await waitFor(() =>
      expect(cy().getElementById("e:pet").position()).toMatchObject({ x: 1234, y: 567 }),
    );
    expect(chosen()).toBe("entities");
  });

  it("holds the tables of the collapsed boxes drawn, and of no other", async () => {
    open("/context/entities?view=erd&entities=customer&erdFilter=customer");
    await shows("e:customer");
    expect(has(SOURCES)).toEqual([]);
    const state = await keep();
    const held: number[] = [IDS.customers, IDS.accounts, IDS.visitors, IDS.customerHub];
    expect(keptIn(state).filter((id) => held.includes(id))).toEqual(
      [...held].sort((a, b) => a - b),
    );
    expect(keptIn(state)).not.toContain(IDS.pets);
  });

  it("adds no domain to a focus on an entity and a table", async () => {
    open("/tables?view=erd&erdView=entities&entities=customer&objects=store.vets");
    await shows("e:customer");
    const state = await keep();
    expect(state.domains.filter((d) => d.selected)).toEqual([]);
  });

  it("puts the Tables view back on the Entities page", async () => {
    setStored("erd.entities.view", "tables");
    const page = open("/context/entities?view=erd");
    await shows(SOURCES[0]);
    expect((await keep()).options.view).toBe("tables");
    page.unmount();

    localStorage.clear();
    drawn.cy = null;
    press("/context/entities");
    await shows(SOURCES[0]);
    expect(chosen()).toBe("tables");
    expect(has(["e:customer"])).toEqual([]);
  });
});

describe("saved layouts and export, in both views", () => {
  const saveAs = async (name: string) => {
    fireEvent.click(screen.getByTestId("erd-layout-menu"));
    fireEvent.click(await screen.findByTestId("erd-layout-save-as"));
    fireEvent.change(await screen.findByTestId("erd-layout-name"), { target: { value: name } });
    fireEvent.click(screen.getByTestId("erd-layout-save-as-ok"));
    await waitFor(() => expect(store.layouts.has(name)).toBe(true));
  };

  it("saves an Entities arrangement and opens it in Entities from another place", async () => {
    const page = open("/context/entities?view=erd&expanded=customer");
    await shows(SOURCES[0]);
    await laidOut();
    await saveAs("People");
    const layout = store.layouts.get("People") as LayoutArrangement;
    expect(layout.options.view).toBe("entities");
    expect(layout.entities.map((e) => [e.name, e.expanded, e.x !== null])).toEqual([
      ["customer", true, true],
      ["pet", false, true],
      ["vet", false, true],
    ]);
    page.unmount();

    drawn.cy = null;
    open("/tables?view=erd&layout=People");
    await shows("e:pet");
    await shows(SOURCES[0]);
    expect(chosen()).toBe("entities");
  });

  it("saves a Tables arrangement and opens it in Tables on the Entities page", async () => {
    const page = open("/tables?view=erd");
    await shows(SOURCES[0]);
    await laidOut();
    await saveAs("Every table");
    const layout = store.layouts.get("Every table") as LayoutArrangement;
    expect([layout.options.view, layout.entities]).toEqual(["tables", []]);
    page.unmount();

    drawn.cy = null;
    open("/context/entities?view=erd&layout=Every%20table");
    await shows(SOURCES[0]);
    expect(chosen()).toBe("tables");
    expect(has(["e:customer"])).toEqual([]);
  });

  it("exports what each view draws", async () => {
    open("/tables?view=erd");
    await shows(SOURCES[0]);
    await laidOut();
    const asTables = await exported();
    expect(asTables.entities).toBeUndefined();
    expect(asTables.tables.map((tb) => tb.id)).toContain(IDS.accounts);
    choose("Entities");
    await shows("e:customer");
    await laidOut();
    const asEntities = await exported();
    expect(asEntities.entities?.map((e) => e.name).sort()).toEqual(["customer", "pet", "vet"]);
    expect(asEntities.tables.map((tb) => tb.id)).toEqual([IDS.inquiries]);
  });
});
