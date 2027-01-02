// Copyright (c) 2026 Kenneth Stott
// Canary: 09f3eb66-bc3f-4357-8d9a-6179301c50c2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136, REQ-2174: the query a graph opens as answers what the graph draws, its two Include
// options in it. Maintainer 2026-12-23: the graph of the term department, Include parameterized
// tables off, drew shelter.employees alone, and its Open as query answered the parameterized table
// employee too. The Cypher's own answer, and its SPARQL's, are judged beside the drawn nodes by
// ontologyWalks.json (ontologyCypher.test.ts, tests/unit/test_sparql_export_walks.py); here the
// GraphQL's is, and what the button opens as the options change.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import "../../../i18n";
import { ran, reader, server, sorted, world, type World } from "./termServer";
import WALKS from "./ontologyWalks.json";

vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor() {
      for (const m of [
        "setTheme",
        "setRotate",
        "setGrid",
        "dispose",
        "resetView",
        "setHover",
        "setData",
        "setSelected",
        "focus",
        "setFlat",
        "setArcs",
        "watchView",
        "readerView",
        "showView",
      ])
        (this as Record<string, unknown>)[m] = vi.fn();
    }
  },
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
const nav = vi.hoisted(() => ({ went: [] as { to: string; state: unknown }[] }));
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => (to: string, opts?: { state?: unknown }) =>
    nav.went.push({ to, state: opts?.state }),
}));
const wire = vi.hoisted(() => ({ read: null as null | ((q: string) => Promise<unknown>) }));
vi.mock("../../../api/metaGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/metaGraph")>()),
  metaReader: async () => reader(),
  dataGraphql: async (q: string) => wire.read!(q),
}));
const sparqls = vi.hoisted(() => ({ calls: [] as string[] }));
vi.mock("../ontologyCypher", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../ontologyCypher")>()),
  termsCypherGraph: async () => WALKS.graph,
  cypherAsSparql: async (_role: string, cypher: string) => {
    sparqls.calls.push(cypher);
    return { sparql: `# SPARQL of: ${cypher}`, error: null };
  },
}));

import { withoutParameterized, withoutViews, type LayerId, type QueryScope } from "../graphModel";
import { ontologyQuery } from "../ontologyData";
import type { Included } from "../included";
import { loadOntology } from "../useOntology";
import { OntologyModal } from "../OntologyGraph";
import { termGraph, termPreset, WHOLE } from "../ontologyPresets";
import { tableColumnsField } from "../tableColumns";

// department is a column of employees, of employee (parameterized, the single-record lookup), of
// roster (a view passing every column through) and of staffing (a view computing headcount);
// employee is the class of the first three. The product staff holds employees and roster.
const WORLD: World = world({
  products: [{ id: "staff", name: "staff" }],
  tables: [
    { id: 1, name: "employees", product: "staff", columns: ["department", "id"] },
    { id: 2, name: "employee", columns: ["department", "id"], parameter: "_nf_id" },
    { id: 3, name: "roster", product: "staff", columns: ["department"], passes: ["department"] },
    { id: 4, name: "staffing", columns: ["department", "headcount"], passes: ["department"] },
  ],
  terms: [
    {
      id: 9,
      name: "department",
      columns: [
        [1, "department"],
        [2, "department"],
        [3, "department"],
        [4, "department"],
      ],
    },
    { id: 10, name: "headcount", columns: [[4, "headcount"]] },
    { id: 11, name: "employee", columns: [], grounds: [1, 2, 3] },
  ],
  links: [
    [11, 9, "RELATED_TO"],
    [10, 9, "RELATED_TO"],
  ],
});

beforeEach(() => {
  nav.went.length = 0;
  sparqls.calls.length = 0;
  window.localStorage.clear();
  wire.read = server(WORLD).read;
});

const scope = (layers: LayerId[], over: Partial<QueryScope> = {}): QueryScope => ({
  layers: new Set(layers),
  domains: [],
  edgeTypes: [],
  hiddenStatuses: [],
  orphans: true,
  tags: [],
  sensitivities: [],
  search: [],
  focus: "term:9",
  depth: 1,
  ...over,
});

const OPTIONS: [string, Included][] = [
  ["without parameterized tables", { parameterized: false, views: true, centres: [] }],
  ["without pass-through views", { parameterized: true, views: false, centres: [] }],
  ["without either", { parameterized: false, views: false, centres: [] }],
  ["with both", { parameterized: true, views: true, centres: [] }],
  [
    "without either, centred on both",
    { parameterized: false, views: false, centres: ["t:2", "t:3"] },
  ],
];
const BRANCHES: [string, QueryScope][] = [
  ["the columns", scope(["columns"])],
  ["the class tables", scope(["ontology"])],
  ["the columns and their tables' products", scope(["columns", "data"])],
  ["the class tables and their products", scope(["ontology", "data"])],
  ["every layer", scope(["ontology", "domains", "columns", "data"])],
  [
    "a product's graph, its member tables and their columns",
    scope(["ontology", "columns", "data"], { focus: "p:staff", products: true }),
  ],
];

describe("the GraphQL a graph opens as answers what it draws", () => {
  for (const [branch, s] of BRANCHES)
    it.each(OPTIONS)(`${branch}, %s`, async (_name, include) => {
      const loaded = await loadOntology("analyst", s);
      if (loaded === null || loaded.over !== undefined) throw new Error("not read");
      const keep = new Set(include.centres);
      const params = include.parameterized
        ? loaded.data
        : withoutParameterized(loaded.data, keep).graph;
      const drawn = include.views ? params : withoutViews(params, keep).graph;
      expect(await ran(WORLD, loaded.openAs(include), s)).toEqual(sorted(drawn));
      // The four tables tell the options apart.
      const tables = drawn.nodes.filter((n) => n.type === "table").map((n) => n.id);
      expect(tables).toContain("t:1");
      expect(tables.includes("t:3")).toBe(include.views || keep.has("t:3"));
    });

  it("is the read itself with both options on", async () => {
    for (const [, s] of BRANCHES) {
      const loaded = await loadOntology("analyst", s);
      expect(loaded?.openAs(OPTIONS[3][1])).toBe(loaded?.query);
      expect(loaded?.query).toBe(ontologyQuery(reader(), s));
    }
  });

  it("states the options on a table related to one drawn, and on a table expanded", () => {
    const include = OPTIONS[2][1];
    const asked = { ...scope(["columns", "related"], { products: true }), include };
    expect(ontologyQuery(reader(), asked)).toContain(
      "(where: { _and: [{ targetTable: { parameterized: { eq: false } } }, " +
        "{ targetTable: { passesThrough: { eq: false } } }] })",
    );
    expect(tableColumnsField(reader(), ["t:1"], include)).toContain(
      "(where: { _and: [{ id: { eq: 1 } }, { parameterized: { eq: false } }, " +
        "{ passesThrough: { eq: false } }] })",
    );
    expect(tableColumnsField(reader(), ["t:1"])).toContain("(where: { id: { eq: 1 } })");
  });
});

// Four products of one table each, each table with a column shift is: a view that computes another
// column (mixed), one passing its only column through (copy), a parameterized table (lookup) and a
// stored table (plain); and one of no table (new).
const ONE_TABLE_EACH: World = world({
  products: ["mixed", "copy", "lookup", "plain", "new"].map((id) => ({ id, name: id })),
  tables: [
    { id: 1, name: "mixed", product: "mixed", columns: ["shift", "hours"], passes: ["shift"] },
    { id: 2, name: "copy", product: "copy", columns: ["shift"], passes: ["shift"] },
    { id: 3, name: "lookup", product: "lookup", columns: ["shift"], parameter: "_nf_id" },
    { id: 4, name: "plain", product: "plain", columns: ["shift"] },
  ],
  terms: [
    {
      id: 9,
      name: "shift",
      columns: [
        [1, "shift"],
        [2, "shift"],
        [3, "shift"],
        [4, "shift"],
      ],
    },
    { id: 10, name: "rota", columns: [], grounds: [2, 3, 4] },
  ],
  links: [[10, 9, "RELATED_TO"]],
});

describe("a data product keeps no view, and is not drawn with none of its tables", () => {
  /** What the graph ``s`` reads draws by ``include``, and what its GraphQL answers. */
  const both = async (s: QueryScope, include: Included) => {
    wire.read = server(ONE_TABLE_EACH).read;
    const loaded = await loadOntology("analyst", s);
    if (loaded === null || loaded.over !== undefined) throw new Error("not read");
    const keep = new Set(include.centres);
    const params = include.parameterized
      ? loaded.data
      : withoutParameterized(loaded.data, keep).graph;
    const drawn = include.views ? params : withoutViews(params, keep).graph;
    return { drawn: sorted(drawn), answered: await ran(ONE_TABLE_EACH, loaded.openAs(include), s) };
  };
  const products = (g: { nodes: string[] }) => g.nodes.filter((n) => n.startsWith("p:"));
  const [PARAMS_OFF, VIEWS_OFF, NEITHER, BOTH] = OPTIONS.map(([, include]) => include);

  const REACHED: [string, QueryScope, string[]][] = [
    ["a column", scope(["columns", "data"]), ["p:mixed"]],
    ["a class term", scope(["ontology", "data"], { focus: "term:10" }), []],
    [
      "a column, by the Product map's rules",
      scope(["columns", "data"], { products: true }),
      ["p:mixed"],
    ],
  ];
  it.each(REACHED)("reached by %s", async (_name, s, mixed) => {
    for (const [include, expected] of [
      [PARAMS_OFF, ["p:copy", ...mixed, "p:plain"]],
      [VIEWS_OFF, ["p:lookup", "p:plain"]],
      [NEITHER, ["p:plain"]],
      [BOTH, ["p:copy", "p:lookup", ...mixed, "p:plain"]],
    ] as [Included, string[]][]) {
      const { drawn, answered } = await both(s, include);
      expect(products(drawn)).toEqual(expected);
      expect(drawn).toEqual(answered);
    }
  });

  // The Product map reads every product itself, so its query answers each whatever its tables.
  it.each([
    ["its products", scope(["data", "productLinks"], { focus: null, products: true })],
    ["every layer", scope(["ontology", "columns", "data"], { focus: null, products: true })],
  ])("the Product map, %s, draws every product", async (_name, s) => {
    for (const [, include] of OPTIONS) {
      const { drawn, answered } = await both(s, include);
      expect(products(drawn)).toEqual(["p:copy", "p:lookup", "p:mixed", "p:new", "p:plain"]);
      expect(products(answered)).toEqual(products(drawn));
    }
  });

  it("the product a graph is centred on stays, without its tables", async () => {
    const s = scope(["columns", "data"]);
    for (const [id, table] of [
      ["p:mixed", "t:1"],
      ["p:copy", "t:2"],
      ["p:lookup", "t:3"],
    ]) {
      const { drawn, answered } = await both(s, { ...NEITHER, centres: [id] });
      expect(drawn.nodes).not.toContain(table);
      // The terms' query reaches a product by its tables alone: the centre is the one node over.
      expect(drawn.nodes.filter((n) => !answered.nodes.includes(n))).toEqual([id]);
      expect(answered.nodes.filter((n) => !drawn.nodes.includes(n))).toEqual([]);
    }
  });

  it("counts the tables and views left out, never a product", async () => {
    wire.read = server(ONE_TABLE_EACH).read;
    const loaded = await loadOntology("analyst", scope(["columns", "data"]));
    if (loaded === null || loaded.over !== undefined) throw new Error("not read");
    expect(withoutParameterized(loaded.data, new Set()).hidden).toBe(1);
    expect(withoutViews(loaded.data, new Set()).hidden).toBe(2);
  });
});

/** The term department's graph, expanded in 3D, opened as ``language`` with its options now. */
async function openedAs(language: "graphql" | "cypher" | "sparql"): Promise<string> {
  const open = screen.getByTestId("graph3d-open-as-query");
  await waitFor(() => expect(open).not.toBeDisabled());
  fireEvent.click(open);
  // Read afresh each time: an item written meanwhile is mounted again, out of its tooltip.
  const item = () => screen.getByTestId(`graph3d-open-as-${language}`);
  await waitFor(() => expect(item()).not.toHaveAttribute("data-disabled"));
  fireEvent.click(item());
  return (nav.went.at(-1)?.state as { query: string }).query;
}

describe("department's graph opens by its Include options as they are now", () => {
  const PARAMETERIZED = "ct.parameterized = false";
  const VIEWS = "ct.passes_through = false";
  /** The graph open and drawn from ``hops``'s own read, not the read before it. */
  const open = async (hops: string) => {
    const answered: string[] = [];
    const read = server(WORLD).read;
    wire.read = async (q: string) => {
      const answer = await read(q);
      answered.push(q);
      return answer;
    };
    render(
      <OntologyModal
        opened
        onClose={() => {}}
        title="department"
        selected="term:9"
        preset={WHOLE}
        home={{ ...termGraph(termPreset(9)), flat: false }}
        layers={["ontology", "columns", "data"]}
      />,
    );
    const depth = within(await screen.findByTestId("graph3d-depth"));
    await waitFor(() => expect(screen.getByTestId("graph3d-open-as-query")).not.toBeDisabled());
    if ((depth.getByLabelText(hops) as HTMLInputElement).checked) return;
    const before = answered.length;
    fireEvent.click(depth.getByText(hops));
    await waitFor(() => expect(answered.length).toBeGreaterThan(before));
    await act(async () => {
      await new Promise((done) => setTimeout(done, 0));
    });
  };

  it.each([
    ["All", "cypher"],
    ["All", "sparql"],
    ["1", "cypher"],
    ["1", "sparql"],
  ] as const)("at Hops %s as %s", async (hops, language) => {
    await open(hops);
    const neither = await openedAs(language);
    expect(neither).toContain(PARAMETERIZED);
    expect(neither).toContain(VIEWS);
    fireEvent.click(screen.getByTestId("graph3d-include-parameterized"));
    const params = await openedAs(language);
    expect(params).not.toContain(PARAMETERIZED);
    expect(params).toContain(VIEWS);
    fireEvent.click(screen.getByTestId("graph3d-include-views"));
    const both = await openedAs(language);
    expect(both).not.toContain(PARAMETERIZED);
    expect(both).not.toContain(VIEWS);
  });

  it("at Hops 1 as graphql", async () => {
    await open("1");
    const neither = await openedAs("graphql");
    expect(neither).toContain("registeredTable: { parameterized: { eq: false } }");
    expect(neither).toContain("column: { passesThrough: { eq: false } }");
    fireEvent.click(screen.getByTestId("graph3d-include-parameterized"));
    fireEvent.click(screen.getByTestId("graph3d-include-views"));
    const both = await openedAs("graphql");
    expect(both).not.toContain("eq: false");
  });
});
