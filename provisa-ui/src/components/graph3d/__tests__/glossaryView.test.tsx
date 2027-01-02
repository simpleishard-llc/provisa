// Copyright (c) 2026 Kenneth Stott
// Canary: 7a4c1e93-2d58-4f06-9b37-c8e5a2f1d649
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2130: the Glossary page's Ontology View. It reads the glossary from the meta domain and draws
// it once opened, with the status filters' defaults, the Taxonomy preset and the expand button.
// jsdom has no WebGL, so the three.js scene is replaced by a recorder.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import type { GraphData } from "../graphModel";

type Calls = Record<string, ReturnType<typeof vi.fn>>;
const made = vi.hoisted(() => ({ scenes: [] as Calls[] }));
vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor() {
      const calls: Calls = {};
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
        calls[m] = vi.fn();
      Object.assign(this, calls);
      made.scenes.push(calls);
    }
  },
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
// REQ-1723: the navbar's domain filter; every test but the navbar's own leaves it unnarrowed.
const nav = vi.hoisted(() => ({
  value: { domains: [] as string[], checkedDomains: new Set<string>(), domainsEnabled: true },
}));
vi.mock("../../../context/DomainFilterContext", () => ({ useDomainFilter: () => nav.value }));
const reads = vi.hoisted(() => ({ roles: [] as string[] }));
// The view's one query (REQ-2136) stands for its scope here; the server below answers it as the
// query's where would (ontologyQuery.test.ts holds the query text itself).
const asked = vi.hoisted(() => ({ scopes: [] as Record<string, unknown>[] }));
vi.mock("../ontologyData", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../ontologyData")>()),
  ontologyQuery: (_m: unknown, s: { layers: Set<string> }) =>
    JSON.stringify({ ...s, layers: [...s.layers] }),
  // The count read before it (REQ-2143): the same scope, answered with the terms' ids.
  ontologyCountQuery: (_m: unknown, s: { layers: Set<string> }) =>
    JSON.stringify({ ...s, layers: [...s.layers], count: true }),
}));
const term = (id: number, name: string, over: object = {}) => ({
  id,
  name,
  definition: `${name}.`,
  isAbstract: false,
  deprecated: false,
  retired: false,
  status: "approved",
  grounding: "grounded",
  domains: [{ domainId: "sales" }],
  refs: [] as { domainId: string }[],
  ...over,
});
const TERMS = [
  term(1, "Customer"),
  term(2, "Party", { isAbstract: true }),
  term(3, "Old customer", { deprecated: true, status: "deprecated", grounding: "not_grounded" }),
  term(4, "Ancient", { retired: true, status: "retired", grounding: "not_grounded" }),
  // No edge of any type: an orphan.
  term(5, "Lonely", { domains: [{ domainId: "finance" }] }),
  term(7, "shift coverage"),
  term(8, "shift start"),
  term(9, "clinic"),
  term(10, "referral"),
  // No term edge, but a column it IS.
  term(6, "Email address", {
    refs: [
      {
        columnKey: "10:email",
        columnName: "email",
        tableId: 10,
        tableName: "customers",
        domainId: "sales",
        registeredTable: { id: 10, product: null },
      },
    ],
  }),
];
const EDGES = [
  { id: 1, fromTermId: 1, toTermId: 2, relType: "KIND_OF" },
  { id: 2, fromTermId: 3, toTermId: 1, relType: "REPLACES" },
  { id: 3, fromTermId: 10, toTermId: 9, relType: "RELATED_TO" },
];
type Term = ReturnType<typeof term>;
const standing = (t: Term) => t.status;
vi.mock("../../../api/metaGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/metaGraph")>()),
  metaReader: async (role: string) => {
    reads.roles.push(role);
    return { schema: null, roots: new Map() };
  },
  dataGraphql: async (query: string) => {
    const s = JSON.parse(query) as {
      layers: string[];
      domains: string[];
      edgeTypes: string[];
      hiddenStatuses: string[];
      orphans: boolean;
      count?: boolean;
    };
    if (!s.count) asked.scopes.push(s);
    const inDomains = (ds: string[]) =>
      s.domains.length === 0 || ds.some((d) => d === "*" || s.domains.includes(d));
    const kept = TERMS.filter(
      (t) => !s.hiddenStatuses.includes(standing(t)) && inDomains(t.domains.map((d) => d.domainId)),
    );
    const keptIds = new Set(kept.map((t) => t.id));
    const edges = EDGES.filter((e) => s.edgeTypes.length === 0 || s.edgeTypes.includes(e.relType));
    const refsOf = (t: Term) => t.refs.filter((r) => inDomains([r.domainId]));
    // Orphans off: a term with an edge kept to a term kept, or a column it IS under Columns.
    const related = (t: Term) =>
      (s.layers.includes("ontology") &&
        edges.some(
          (e) =>
            (e.fromTermId === t.id && keptIds.has(e.toTermId)) ||
            (e.toTermId === t.id && keptIds.has(e.fromTermId)),
        )) ||
      (s.layers.includes("columns") && refsOf(t).length > 0);
    const terms = kept
      .filter((t) => s.orphans || related(t))
      .map((t) => ({
        ...t,
        domains: s.layers.includes("domains")
          ? t.domains.filter((d) => inDomains([d.domainId]))
          : undefined,
        refs: s.layers.includes("columns") ? refsOf(t) : undefined,
        // Under Ontology, each term is read with the edges leaving it.
        edgesOut: s.layers.includes("ontology")
          ? edges.filter((e) => e.fromTermId === t.id)
          : undefined,
      }));
    if (s.count) return { _terms: terms.map((t) => ({ id: t.id, domains: t.domains })) };
    return { _terms: terms };
  },
}));

import { OntologyToggle, OntologyView } from "../OntologyGraph";
import { GraphExplorer } from "../GraphExplorer";
import { ONTOLOGY_SCOPE } from "../graphModel";

const drawn = () => made.scenes[made.scenes.length - 1].setData.mock.calls.at(-1)?.[0] as GraphData;
const ids = (g: GraphData) => g.nodes.map((n) => n.id).sort();
const node = (g: GraphData, id: string) => g.nodes.find((n) => n.id === id);

function Page() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <OntologyToggle open={open} onChange={setOpen} />
      {open && <OntologyView search="" onSearch={() => {}} />}
    </>
  );
}

beforeEach(() => {
  nav.value = { domains: [], checkedDomains: new Set(), domainsEnabled: true };
  made.scenes.length = 0;
  reads.roles.length = 0;
  asked.scopes.length = 0;
});

/** The Ontology View's Layers or Terms dropdown, opened, and the option asked for in it. */
async function option(menu: "layers" | "terms", value: string): Promise<HTMLElement> {
  const id = `ontology-${menu}-menu-option-${value}`;
  if (!screen.queryByTestId(id)) fireEvent.click(screen.getByTestId(`ontology-${menu}-menu`));
  return screen.findByTestId(id);
}
/** Ticks or unticks a choice in one of the dropdowns. */
const choose = async (menu: "layers" | "terms", value: string) =>
  fireEvent.click(await option(menu, value));
/** Whether a choice is ticked. */
const ticked = async (menu: "layers" | "terms", value: string) =>
  (await option(menu, value)).hasAttribute("data-combobox-active");

describe("the Glossary page's Ontology View", () => {
  it("reads and draws nothing until it is opened", async () => {
    render(<Page />);
    expect(reads.roles).toEqual([]);
    expect(made.scenes).toHaveLength(0);
    fireEvent.click(screen.getByTestId("glossary-ontology-toggle"));
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    // As the user's role: what the controls choose from, then what they keep.
    expect(new Set(reads.roles)).toEqual(new Set(["analyst"]));
    expect(asked.scopes.length).toBeGreaterThanOrEqual(2);
  });

  it("runs its layers, domains, edge types and statuses in its query, not after it", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    // Every layer of the Ontology preset's rules and no filter, for the controls' choices; then the
    // defaults: retired hidden.
    expect(asked.scopes[0]).toEqual({
      layers: ["ontology", "domains", "data", "columns"],
      domains: [],
      edgeTypes: [],
      hiddenStatuses: [],
      // Drawn in 3D here: the scope always states it (REQ-2174).
      lanes: false,
      orphans: true,
      tags: [],
      sensitivities: [],
      search: [],
      // The whole ontology: no focus.
      focus: null,
      depth: 2,
      // Only what a shown term reaches (REQ-2174, ONE GRAPH, RULES PER PRESET).
      products: false,
    });
    await waitFor(() =>
      expect(asked.scopes.at(-1)).toEqual({
        layers: ["columns", "domains", "ontology"],
        domains: [],
        edgeTypes: [],
        hiddenStatuses: ["retired"],
        orphans: true,
        tags: [],
        sensitivities: [],
        search: [],
        // Drawn in 3D: no lane diagram's products to name.
        lanes: false,
        focus: null,
        depth: 2,
        products: false,
      }),
    );
    // The Taxonomy preset's edge types and layers are the query's.
    fireEvent.click(screen.getByRole("radio", { name: "Taxonomy" }));
    await waitFor(() =>
      expect(asked.scopes.at(-1)).toMatchObject({
        layers: ["ontology"],
        edgeTypes: ["KIND_OF", "PART_OF"],
      }),
    );
    // A domain left out is left out of the query's where.
    fireEvent.click(screen.getByRole("radio", { name: "Ontology" }));
    fireEvent.click(screen.getByTestId("ontology-filter-domain"));
    fireEvent.click(await screen.findByTestId("ontology-filter-domain-option-finance"));
    await waitFor(() => expect(asked.scopes.at(-1)).toMatchObject({ domains: ["sales"] }));
    await waitFor(() => expect(ids(drawn())).not.toContain("term:5"));
  });

  it("shows draft and deprecated terms and hides retired ones, until asked", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(ids(made.scenes[0].setData.mock.calls[0][0])).toEqual([
      "c:10:email",
      "d:finance",
      "d:sales",
      "t:10",
      "term:1",
      "term:10",
      "term:2",
      "term:3",
      "term:5",
      "term:6",
      "term:7",
      "term:8",
      "term:9",
    ]);
    expect(screen.getByTestId("ontology-terms-menu")).toHaveTextContent("Terms: 4 of 5");
    expect(await ticked("terms", "retired")).toBe(false);
    expect(await ticked("terms", "deprecated")).toBe(true);
    await choose("terms", "retired");
    await waitFor(() => expect(ids(drawn())).toContain("term:4"));
  });

  it("first draws the whole graph: every edge type and every domain chosen", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes.length).toBeGreaterThan(0));
    await waitFor(() => expect(drawn()).toBeDefined());
    // Both of the graph's edge types (KIND_OF, REPLACES) and both of its domains (sales, finance).
    expect(screen.getByTestId("ontology-filter-edge-type")).toHaveTextContent(
      "All term relationships",
    );
    expect(screen.getByTestId("ontology-filter-domain")).toHaveTextContent("All domains");
    expect(ids(drawn())).toEqual(expect.arrayContaining(["term:1", "term:2", "term:3", "term:5"]));
  });

  it("hides the terms left with no edge when Unconnected is unticked, and shows them again", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(await ticked("terms", "unconnected")).toBe(true);
    expect(ids(drawn())).toContain("term:5");
    await choose("terms", "unconnected");
    await waitFor(() => expect(ids(drawn())).not.toContain("term:5"));
    expect(ids(drawn())).toEqual(expect.arrayContaining(["term:1", "term:2", "term:3"]));
    await choose("terms", "unconnected");
    await waitFor(() => expect(ids(drawn())).toContain("term:5"));
  });

  it("draws the columns a term IS, and takes them away with Columns", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    const isEdges = () =>
      drawn()
        .edges.filter((e) => e.kind === "term_binding")
        .map((e) => [e.a, e.label, e.b]);
    // Domains and Columns: the layers this graph has, both on.
    expect(screen.getByTestId("ontology-layers-menu")).toHaveTextContent("Layers: all");
    expect(isEdges()).toEqual([["term:6", "IS", "c:10:email"]]);
    expect(node(drawn(), "c:10:email")).toMatchObject({ type: "column", label: "customers.email" });
    await choose("layers", "columns");
    await waitFor(() => expect(isEdges()).toEqual([]));
    expect(ids(drawn())).not.toContain("c:10:email");
    expect(ids(drawn())).not.toContain("t:10");
    await choose("layers", "columns");
    await waitFor(() => expect(isEdges()).toEqual([["term:6", "IS", "c:10:email"]]));
  });

  it("does not count a term joined only by IS as unconnected while Columns is on", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    await choose("terms", "unconnected");
    await waitFor(() => expect(ids(drawn())).not.toContain("term:5"));
    expect(ids(drawn())).toContain("term:6");
    await choose("layers", "columns");
    await waitFor(() => expect(ids(drawn())).not.toContain("term:6"));
  });

  it("focuses on what the page's search matches, every item or either side of or, with their neighbourhoods", async () => {
    const { rerender } = render(<OntologyView search="shift or clinic" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    // Both shift terms and the clinic, each with what it reaches; nothing else.
    await waitFor(() =>
      expect(ids(drawn()).filter((id) => id.startsWith("term:"))).toEqual([
        "term:10",
        "term:7",
        "term:8",
        "term:9",
      ]),
    );
    expect(screen.queryByTestId("ontology-filter-focus")).toBeNull();
    // A quoted phrase is one item beside a bare word.
    rerender(<OntologyView search={'"shift coverage" or clinic'} onSearch={() => {}} />);
    await waitFor(() =>
      expect(ids(drawn()).filter((id) => id.startsWith("term:"))).toEqual([
        "term:10",
        "term:7",
        "term:9",
      ]),
    );
    // Every item is required, and an item with a leading - must not be found.
    rerender(<OntologyView search="shift -start" onSearch={() => {}} />);
    await waitFor(() =>
      expect(ids(drawn()).filter((id) => id.startsWith("term:"))).toEqual(["term:7"]),
    );
    // An empty search is the whole graph.
    rerender(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(ids(drawn())).toContain("term:1"));
  });

  it("says a picked term's definition under its title, clamped, and nothing when it has none", () => {
    const g: GraphData = {
      nodes: [
        { id: "term:1", type: "term", label: "Customer", definition: "A person who buys." },
        { id: "term:2", type: "term", label: "Draft" },
      ],
      edges: [],
    };
    const { unmount } = render(
      <GraphExplorer
        data={g}
        scope={ONTOLOGY_SCOPE}
        preset="ontology"
        depth={2}
        focus="term:1"
        settingsKey={{ kind: "test", subject: "term:1" }}
        exportName="test"
        testId="x"
      />,
    );
    expect(screen.getByTestId("x-definition-text")).toHaveTextContent("A person who buys.");
    unmount();
    render(
      <GraphExplorer
        data={g}
        scope={ONTOLOGY_SCOPE}
        preset="ontology"
        depth={2}
        focus="term:2"
        settingsKey={{ kind: "test", subject: "term:1" }}
        exportName="test"
        testId="x"
      />,
    );
    expect(screen.queryByTestId("x-definition-text")).toBeNull();
  });

  it("the Taxonomy preset redraws the KIND_OF and PART_OF edges alone", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByRole("radio", { name: "Taxonomy" }));
    await waitFor(() => expect(drawn().edges.map((e) => e.label)).toEqual(["KIND_OF"]));
  });

  it("opens Taxonomy layered, with its lateral edges as arcs, and Force on the reader's choice", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByRole("radio", { name: "Taxonomy" }));
    await waitFor(() => expect(made.scenes[0].setArcs).toHaveBeenLastCalledWith(true));
    fireEvent.click(screen.getByRole("radio", { name: "Force" }));
    await waitFor(() => expect(made.scenes[0].setArcs).toHaveBeenLastCalledWith(false));
  });

  it("expands to 95% of the viewport with a scene of its own", async () => {
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByTestId("ontology-expand"));
    await waitFor(() => expect(made.scenes).toHaveLength(2));
    expect(await screen.findByTestId("graph3d-modal")).toBeInTheDocument();
  });
});

describe("the Ontology View under the navbar's domains (REQ-1723)", () => {
  const navbar = (all: string[], checked: string[]) => {
    nav.value = { domains: all, checkedDomains: new Set(checked), domainsEnabled: true };
  };

  it("holds only what is in the domains the navbar checks", async () => {
    navbar(["sales", "finance", "hr"], ["finance"]);
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    await waitFor(() => expect(asked.scopes.at(-1)).toMatchObject({ domains: ["finance"] }));
    await waitFor(() => expect(ids(drawn())).toContain("term:5"));
    // Nothing of sales: its terms, its column and its domain.
    for (const id of ["term:1", "term:6", "c:10:email", "d:sales"])
      expect(ids(drawn())).not.toContain(id);
    // The view's own filter offers the navbar's domains alone.
    fireEvent.click(screen.getByTestId("ontology-filter-domain"));
    expect(await screen.findByTestId("ontology-filter-domain-option-finance")).toBeInTheDocument();
    expect(screen.queryByTestId("ontology-filter-domain-option-sales")).not.toBeInTheDocument();
  });

  it("narrows further inside the navbar's domains with its own filter, never past them", async () => {
    navbar(["sales", "finance", "hr"], ["sales", "finance"]);
    render(<OntologyView search="" onSearch={() => {}} />);
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    await waitFor(() =>
      expect(asked.scopes.at(-1)).toMatchObject({ domains: ["finance", "sales"] }),
    );
    fireEvent.click(screen.getByTestId("ontology-filter-domain"));
    fireEvent.click(await screen.findByTestId("ontology-filter-domain-option-finance"));
    await waitFor(() => expect(asked.scopes.at(-1)).toMatchObject({ domains: ["sales"] }));
    await waitFor(() => expect(ids(drawn())).not.toContain("term:5"));
  });

  it("is no narrowing with every domain checked, or none", async () => {
    for (const checked of [["sales", "finance"], []]) {
      navbar(["sales", "finance"], checked);
      const { unmount } = render(<OntologyView search="" onSearch={() => {}} />);
      await waitFor(() => expect(asked.scopes.length).toBeGreaterThanOrEqual(2));
      await waitFor(() => expect(asked.scopes.at(-1)).toMatchObject({ domains: [] }));
      unmount();
      asked.scopes.length = 0;
      made.scenes.length = 0;
    }
  });
});
