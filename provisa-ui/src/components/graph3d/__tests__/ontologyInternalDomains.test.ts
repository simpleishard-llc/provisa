// Copyright (c) 2026 Kenneth Stott
// Canary: 3e8f1a62-9c47-4d05-b2e1-6a7d0c94f318
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2143 (amended 2026-12-07, NO INTERNAL DOMAINS): the Ontology View never draws the internal
// domains (meta, ops, ontology, entities) or their tables, columns and products, at any layer or
// preset and with the rest of the model shown; and the domain filter holds for everything drawn,
// the rest of the model included. The view's read is answered by a server holding terms bound to
// columns of business tables and of internal ones (the maintainer's vet graph drew meta.dq_rules
// and ops.tag_usage), and what it draws is judged.

import { describe, expect, it, vi } from "vitest";
import { allHopsCypher, type TermsGraph } from "../ontologyCypher";
import { EVERY_TABLE } from "../included";
import { overviewGraph } from "../ontologyData";
import type { GraphData, LayerId, QueryScope } from "../graphModel";
import { INTERNAL_DOMAIN_IDS } from "../../../lib/internalDomains";
import { searchItems } from "../../../lib/searchItems";
import { server, world, type World } from "./termServer";

const wire = vi.hoisted(() => ({
  read: null as null | ((q: string) => Promise<unknown>),
}));
vi.mock("../../../api/metaGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/metaGraph")>()),
  metaReader: async () => (await import("./termServer")).reader(),
  dataGraphql: async (q: string) => wire.read!(q),
}));
const GRAPH: TermsGraph = {
  label: "Ontology:Terms",
  links: ["KIND_OF", "PART_OF", "RELATED_TO"],
  columns: { type: "REFERENCED_BY", label: "Meta:TableColumns" },
  columnTable: { type: "TABLE_COLUMNS", label: "Meta:RegisteredTables" },
  tables: { type: "GROUNDS", label: "Meta:RegisteredTables" },
  products: { type: "PRODUCT", label: "Meta:DataProducts" },
  domains: { type: "IN_DOMAIN", label: "Meta:Domains" },
  // Each label's properties as the server serves them (snake_case here).
  properties: {
    "Ontology:Terms": ["id", "name", "term_domains"],
    "Meta:TableColumns": ["column_key", "domain_id"],
    "Meta:RegisteredTables": ["id", "domain_id", "table_name"],
    "Meta:DataProducts": ["id", "domain_id", "name"],
    "Meta:Domains": ["id"],
  },
};
vi.mock("../ontologyCypher", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../ontologyCypher")>()),
  termsCypherGraph: async () => GRAPH,
}));

import { loadOntology } from "../useOntology";

// 1 vet (the focus), its columns in sales and in hr; 2 rule, bound to meta.dq_rules and the class
// of ops.tag_usage; 3 tag, bound to ops.tag_usage; 4 visit, bound to an entities hub and a column
// of a sales table a meta product holds; 5 owner, of hr. Every term is linked to vet.
const WORLD: World = world({
  products: [
    { id: "ps", name: "Clinic", domain: "sales" },
    { id: "ph", name: "People", domain: "hr" },
    { id: "pm", name: "Catalog", domain: "meta" },
    { id: "po", name: "Activity", domain: "ops" },
  ],
  tables: [
    { id: 11, name: "visits", product: "ps", columns: ["vet_id", "pet"], domain: "sales" },
    { id: 12, name: "staff", product: "ph", columns: ["vet_id", "owner"], domain: "hr" },
    { id: 13, name: "dq_rules", product: "pm", columns: ["rule", "vet"], domain: "meta" },
    { id: 14, name: "tag_usage", product: "po", columns: ["tag", "vet"], domain: "ops" },
    { id: 15, name: "visit_hub", product: "ps", columns: ["visit"], domain: "entities" },
    { id: 16, name: "billing", product: "pm", columns: ["visit"], domain: "sales" },
  ],
  terms: [
    {
      id: 1,
      name: "vet",
      columns: [
        [11, "vet_id"],
        [12, "vet_id"],
        [13, "vet"],
        [14, "vet"],
      ],
      grounds: [12],
    },
    { id: 2, name: "rule", columns: [[13, "rule"]], grounds: [14] },
    { id: 3, name: "tag", columns: [[14, "tag"]] },
    {
      id: 4,
      name: "visit",
      columns: [
        [15, "visit"],
        [16, "visit"],
        [11, "pet"],
      ],
      grounds: [11, 15],
    },
    { id: 5, name: "owner", columns: [[12, "owner"]] },
  ],
  links: [
    [2, 1, "RELATED_TO"],
    [3, 1, "RELATED_TO"],
    [4, 1, "RELATED_TO"],
    [5, 1, "PART_OF"],
  ],
});

const LAYERS: LayerId[] = ["ontology", "domains", "columns", "data"];
const subsets = <T>(items: T[]): T[][] =>
  items.reduce<T[][]>((all, x) => [...all, ...all.map((s) => [...s, x])], [[]]);

const scope = (layers: LayerId[], over: Partial<QueryScope>): QueryScope => ({
  layers: new Set(layers),
  domains: [],
  edgeTypes: [],
  hiddenStatuses: [],
  orphans: true,
  search: [],
  tags: [],
  sensitivities: [],
  focus: null,
  depth: 2,
  ...over,
});

/** The rest of the model (no focus, as "Show the rest of the model" reads it) and vet's own graph,
 * each drawn in 3D and in 2D, at every layer. */
const OPENINGS: [string, Partial<QueryScope>][] = [
  ["the rest of the model", { focus: null }],
  ["the rest of the model in 2D", { focus: null, lanes: true }],
  ["vet's graph", { focus: "term:1" }],
  ["vet's graph in 2D", { focus: "term:1", lanes: true }],
  ["a search", { search: searchItems("vet") }],
];
const CASES = OPENINGS.flatMap(([name, over]) =>
  subsets(LAYERS).map((l) => [`${name}, layers ${l.join("+") || "none"}`, l, over] as const),
);

async function drawn(s: QueryScope): Promise<GraphData> {
  wire.read = server(WORLD).read as (q: string) => Promise<unknown>;
  const loaded = await loadOntology("analyst", s);
  if (loaded === null) throw new Error("the role cannot read the glossary");
  if (loaded.over !== undefined) throw new Error("past the budget");
  return loaded.data;
}

const DRAWN_BESIDE_TERMS = new Set(["table", "column", "product", "domain", "checker", "command"]);

describe("the Ontology View draws no internal domain", () => {
  it.each(CASES)("%s", async (_name, layers, over) => {
    const g = await drawn(scope(layers, over));
    const internal = g.nodes.filter(
      (n) =>
        (n.domains ?? []).some((d) => INTERNAL_DOMAIN_IDS.includes(d)) ||
        (n.type === "domain" && INTERNAL_DOMAIN_IDS.includes(n.label)),
    );
    expect(internal.map((n) => n.id)).toEqual([]);
  });

  it("still draws the business tables, columns and products", async () => {
    const g = await drawn(scope(LAYERS, { focus: null }));
    const ids = g.nodes.map((n) => n.id);
    expect(ids).toEqual(expect.arrayContaining(["t:11", "t:12", "c:11:vet_id", "p:ps", "d:hr"]));
  });

  it("counts no term into an internal domain in the overview", async () => {
    const counted = await server(WORLD).read(
      (await import("../ontologyData")).ontologyCountQuery(
        (await import("./termServer")).reader(),
        scope(LAYERS, {}),
      )!,
    );
    const rows = (
      counted as unknown as { _terms: { id: number; domains: { domainId: string }[] }[] }
    )._terms;
    const g = overviewGraph(rows, (d, n) => `${d} (${n})`);
    expect(g.nodes.map((n) => n.id).sort()).toEqual(["d:hr", "d:sales"]);
  });
});

describe("the domain filter holds for everything drawn", () => {
  it.each(CASES)("%s, sales chosen", async (_name, layers, over) => {
    const g = await drawn(scope(layers, { ...over, domains: ["sales"] }));
    const outside = g.nodes.filter(
      (n) =>
        DRAWN_BESIDE_TERMS.has(n.type) &&
        (n.type === "domain" ? n.label !== "sales" : (n.domains ?? []).some((d) => d !== "sales")),
    );
    expect(outside.map((n) => n.id)).toEqual([]);
  });

  it("draws the chosen domain's tables, columns and products", async () => {
    const g = await drawn(scope(LAYERS, { focus: null, domains: ["sales"] }));
    const ids = g.nodes.map((n) => n.id);
    expect(ids).toEqual(expect.arrayContaining(["t:11", "c:11:vet_id", "p:ps"]));
    expect(ids).not.toContain("t:12");
  });
});

describe("Open as query states the same bound", () => {
  const EVERY = {
    tables: true,
    columns: true,
    products: true,
    domains: true,
    include: EVERY_TABLE,
  };
  const internal = `[${[...INTERNAL_DOMAIN_IDS]
    .sort()
    .map((d) => `'${d}'`)
    .join(", ")}]`;

  it("keeps every meta element it reads out of the internal domains", () => {
    const q = allHopsCypher(GRAPH, [1], 1, [], { ...EVERY, within: [] });
    const grounding = q.split("OPTIONAL MATCH").filter((m) => m.includes(":Meta:"));
    expect(grounding.length).toBeGreaterThan(0);
    for (const m of grounding) expect(m).toContain(`IN ${internal}`);
    expect(q).toContain(`NOT d.id IN ${internal}`);
    expect(q).toContain(`NOT p.domain_id IN ${internal}`);
  });

  it("keeps a product drawn in the domains chosen, beside its table", () => {
    const q = allHopsCypher(GRAPH, [1], 1, [], { ...EVERY, within: ["sales"] });
    expect(q).toContain("p.domain_id IN ['sales']");
    expect(q).toContain("gp.domain_id IN ['sales']");
  });
});
