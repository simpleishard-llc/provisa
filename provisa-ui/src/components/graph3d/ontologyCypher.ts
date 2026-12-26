// Copyright (c) 2026 Kenneth Stott
// Canary: 7c3e9b52-4d18-4a6f-a2e0-61b8f5d9c473
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-11-26, A CONNECTED ONTOLOGY GRAPH IS ONE QUERY): All hops, which no fixed
// GraphQL nesting can express, opens as one Cypher variable-length query over the same model, from
// the terms the view's root read. REQ-2376: every label and type it writes is named, and every
// walk is bounded, so the filter's selection never changes what it answers.

import { dataGraphql, metaReader, rootQuery } from "../../api/metaGraph";
import { INTERNAL_DOMAIN_IDS } from "../../lib/internalDomains";
import { centredOn, EVERY_TABLE, PARAMETERIZED, type Included } from "./included";
import { PASSES_THROUGH } from "./tableViews";

/** A single hop the graph serves from a term (or a table) to a meta element: its relationship
 * type, and the label of the element it reaches. */
export interface Hop {
  type: string;
  label: string;
}

/** The ontology's terms as ``role``'s Cypher graph serves them: their label, the relationship
 * types a term link is served under (each a type of the term edges junction, term to term), and
 * the single hops to the meta elements the view draws with them (REQ-2136): a term's columns, a
 * column's registered table (``columnTable``: its type is served from the table to the column,
 * its label the tables'), a class term's tables, a table's data products and a term's domains.
 * A hop the role's graph does not serve is null. All the server's own (/data/graph-schema, by the
 * registered tables), never derived here. */
export interface TermsGraph {
  label: string;
  links: string[];
  columns: Hop | null;
  columnTable: Hop | null;
  tables: Hop | null;
  products: Hop | null;
  domains: Hop | null;
  /** Each label's properties as the role's graph serves them, by label: a column is read by its
   * label's own property, which the deployment's naming convention spells (``domain_id``,
   * ``domainId``), never by the column's name. */
  properties: Record<string, string[]>;
}

const norm = (name: string) => name.replace(/_/g, "").toLowerCase();

/** The property ``label`` serves ``column`` under, as the role's graph names it. */
function propertyOf(graph: TermsGraph, label: string, column: string): string {
  const props = graph.properties[label];
  if (props === undefined) throw new Error(`the role's graph serves no label ${label}`);
  const found = props.filter((p) => norm(p) === norm(column));
  if (found.length !== 1)
    throw new Error(`${label} serves ${found.length} properties for ${column}, not one`);
  return found[0];
}

/** What the view draws besides its terms and their links (REQ-2136): under Ontology a class
 * term's tables, under Columns each column a term is and the column's table, under Data the data
 * products holding the tables drawn, under Domains the terms' domains; ``within``, the domains
 * the view keeps (every domain, when none), which the tables and domains drawn are in. */
export interface Drawn {
  tables: boolean;
  columns: boolean;
  products: boolean;
  domains: boolean;
  within: string[];
}

/** What the view draws, by its Include options too (REQ-2174): with one off, no parameterized
 * table, or no view passing base columns through and no such column, is drawn or answered. */
export interface Shown extends Drawn {
  include: Included;
}

/** Nothing but the terms and their links. */
export const TERMS_ONLY: Shown = {
  tables: false,
  columns: false,
  products: false,
  domains: false,
  within: [],
  include: EVERY_TABLE,
};

/** The tables the terms and their meta elements are rows of, by domain and registered name. */
const TERMS = { domain: "ontology", table: "_terms" };
const META = {
  columns: { domain: "meta", table: "table_columns" },
  tables: { domain: "meta", table: "registered_tables" },
  products: { domain: "meta", table: "data_products" },
  domains: { domain: "meta", table: "domains" },
};

/** The junctions a hop is a row of (the ontology's and meta's, as ontologyData reads them). */
const TERM_EDGES = "_term_edges";
const TERM_REFS = "_term_refs";
const PRODUCT_TABLES = "data_product_tables";
const TERM_DOMAINS = "_domains";

type RelType = {
  type: string;
  source: string;
  target: string;
  junction_table_name: string | null;
  /** REQ-2135: a link from a constant (HAS_TABLE: every row of a table to its one registration),
   * read only as a hop of its own -- no meta element the view draws. */
  constant_source: boolean;
};

/** The one relationship type served from ``source`` to ``target`` through ``junction`` (none:
 * a key), as a hop to ``target``; null when either end is not served or no type joins them. A
 * link from a constant is no such hop: a term's HAS_TABLE reaches the terms table's own
 * registration, not a class term's tables. */
function hopOf(
  rels: RelType[],
  source: string | undefined,
  target: string | undefined,
  junction: string | null,
  what: string,
): Hop | null {
  if (source === undefined || target === undefined) return null;
  const types = [
    ...new Set(
      rels
        .filter(
          (r) =>
            r.source === source &&
            r.target === target &&
            r.junction_table_name === junction &&
            !r.constant_source,
        )
        .map((r) => r.type),
    ),
  ];
  if (types.length > 1)
    throw new Error(`${what} is served under ${types.length} types, not one: ${types.join(", ")}`);
  return types.length === 0 ? null : { type: types[0], label: target };
}

export async function termsCypherGraph(role: string): Promise<TermsGraph> {
  const m = await metaReader(role);
  const wanted = [TERMS, ...Object.values(META)];
  const q = rootQuery(
    m,
    "OntologyTermsTable",
    "registered_tables",
    { fields: ["id", "domain_id", "table_name"] },
    {
      _or: wanted.map((w) => ({ domain_id: { eq: w.domain }, table_name: { eq: w.table } })),
    },
  );
  if (q === null) throw new Error("the role cannot read the ontology's terms table");
  const tables = (
    await dataGraphql<{
      registered_tables: { id: number; domainId: string; tableName: string }[];
    }>(q, {}, role)
  ).registered_tables;
  const idOf = (w: { domain: string; table: string }): number | undefined => {
    const found = tables.filter((t) => t.domainId === w.domain && t.tableName === w.table);
    if (found.length > 1)
      throw new Error(`${w.domain}.${w.table} is registered ${found.length} times, not once`);
    return found[0]?.id;
  };
  const termsId = idOf(TERMS);
  if (termsId === undefined) throw new Error("the ontology's terms table is not registered");
  const resp = await fetch("/data/graph-schema", { headers: { "X-Provisa-Role": role } });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
  const body = (await resp.json()) as {
    node_labels: { label: string; table_id: number; properties: string[] }[];
    relationship_types: RelType[];
  };
  const labelOf = (id: number | undefined) =>
    id === undefined ? undefined : body.node_labels.find((n) => n.table_id === id)?.label;
  const label = labelOf(termsId);
  if (label === undefined)
    throw new Error("the ontology's terms have no Cypher label for the role");
  const rels = body.relationship_types;
  const links = rels
    .filter((r) => r.source === label && r.target === label && r.junction_table_name === TERM_EDGES)
    .map((r) => r.type);
  const columns = labelOf(idOf(META.columns));
  const tablesLabel = labelOf(idOf(META.tables));
  const columnTable = hopOf(rels, tablesLabel, columns, null, "a column's table");
  const productsLabel = labelOf(idOf(META.products));
  const domainsLabel = labelOf(idOf(META.domains));
  // The properties of each label the view writes a condition on: the terms, and the meta elements
  // it draws.
  const drawn = new Set([label, columns, tablesLabel, productsLabel, domainsLabel]);
  const properties = Object.fromEntries(
    body.node_labels.filter((n) => drawn.has(n.label)).map((n) => [n.label, n.properties]),
  );
  return {
    label,
    links: [...new Set(links)].sort(),
    columns: hopOf(rels, label, columns, TERM_REFS, "a term's columns"),
    // Served from the table to its columns: the hop reaches the table, against its direction.
    columnTable:
      columnTable === null || tablesLabel === undefined
        ? null
        : { type: columnTable.type, label: tablesLabel },
    tables: hopOf(rels, label, tablesLabel, null, "a class term's tables"),
    products: hopOf(rels, tablesLabel, productsLabel, PRODUCT_TABLES, "a table's data products"),
    domains: hopOf(rels, label, domainsLabel, TERM_DOMAINS, "a term's domains"),
    properties,
  };
}

/** ``text`` as a Cypher string literal. */
const quoted = (text: string) => `'${text.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;

/** REQ-1593: a term in every domain, the org's shared vocabulary (ontologyData's
 * ENTERPRISE_DOMAIN). */
const ENTERPRISE = "*";

/** The terms ``v`` the view keeps by their domains (``within``; every term, when none), as its
 * read keeps them (ontologyData's termKept): a term's domains are its ``term_domains``,
 * ``|a|b|``, and an enterprise-wide term is in every domain. Null when it keeps every term. */
function inDomains(graph: TermsGraph, v: string, within: readonly string[]): string | null {
  if (within.length === 0) return null;
  const domains = [...new Set(within)].sort();
  const held = propertyOf(graph, graph.label, "term_domains");
  return `(${[...domains, ENTERPRISE]
    .map((d) => `${v}.${held} CONTAINS ${quoted(`|${d}|`)}`)
    .join(" OR ")})`;
}

/** A hop the view draws, or why it cannot be written: the role's graph does not serve it. */
function served(hop: Hop | null, what: string): Hop {
  if (hop === null) throw new Error(`the role's graph serves no hop to ${what}`);
  return hop;
}

/** The view's meta elements as single hops from each term ``a`` reached (REQ-2136, maintainer
 * 2026-11-29: multiple hops to terms, individual hops to the meta elements): each its own OPTIONAL
 * MATCH from ``a`` alone, typed, so a term with none keeps its row; and the variables each
 * returns. */
function groundingOf(graph: TermsGraph, shown: Shown): { matches: string[]; vars: string[] } {
  const matches: string[] = [];
  const vars: string[] = [];
  // REQ-2143 (amended 2026-12-07, NO INTERNAL DOMAINS): each element drawn is never of an internal
  // domain, and is in the domains the view keeps (every one, when none).
  const domainOf = (endLabel: string) => propertyOf(graph, endLabel, "domain_id");
  const listed = (ids: readonly string[]) => `[${[...ids].sort().map(quoted).join(", ")}]`;
  // Each end is a variable and the property its domain is read by; ``drawn``, the Include options'
  // conditions on what the hop passes through.
  const within = (ends: [string, string][], drawn: string[] = []) =>
    " WHERE " +
    [
      ...ends.flatMap(([v, key]) => [
        `NOT ${v}.${key} IN ${listed(INTERNAL_DOMAIN_IDS)}`,
        ...(shown.within.length === 0 ? [] : [`${v}.${key} IN ${listed(shown.within)}`]),
      ]),
      ...drawn,
    ].join(" AND ");
  // REQ-2174: what an Include option off leaves out, by the property meta serves for it, which is
  // never null; a table or a column the graph is centred on is always kept.
  const { include } = shown;
  const centred = centredOn(include.centres);
  const unless = (flag: string, kept: string[]) =>
    kept.length === 0
      ? `${flag} = false`
      : `NOT (${flag} = true AND ${kept.map((k) => `NOT ${k}`).join(" AND ")})`;
  const isCentre = (v: string, label: string, key: string) =>
    centred.tables.length === 0
      ? []
      : [`${v}.${propertyOf(graph, label, key)} IN [${centred.tables.join(", ")}]`];
  const tableDrawn = (v: string, label: string): string[] =>
    [
      ...(include.parameterized ? [] : [PARAMETERIZED]),
      ...(include.views ? [] : [PASSES_THROUGH]),
    ].map((p) => unless(`${v}.${propertyOf(graph, label, p)}`, isCentre(v, label, "id")));
  const columnDrawn = (c: string, label: string): string[] =>
    include.views
      ? []
      : [
          unless(`${c}.${propertyOf(graph, label, PASSES_THROUGH)}`, [
            ...isCentre(c, label, "table_id"),
            ...(centred.columns.length === 0
              ? []
              : [`${c}.${propertyOf(graph, label, "column_key")} IN ${listed(centred.columns)}`]),
          ]),
        ];
  if (shown.columns) {
    const col = served(graph.columns, "a term's columns");
    const tab = served(graph.columnTable, "a column's table");
    matches.push(
      `OPTIONAL MATCH (a)-[rc:${col.type}]->(c:${col.label})<-[rt:${tab.type}]-(ct:${tab.label})` +
        within(
          [["ct", domainOf(tab.label)]],
          [...columnDrawn("c", col.label), ...tableDrawn("ct", tab.label)],
        ),
    );
    vars.push("rc", "c", "rt", "ct");
    if (shown.products) {
      const prod = served(graph.products, "a table's data products");
      matches.push(
        `OPTIONAL MATCH (a)-[:${col.type}]->(pc:${col.label})<-[:${tab.type}]-(pt:${tab.label})` +
          `-[rp:${prod.type}]->(p:${prod.label})` +
          within(
            [
              ["pt", domainOf(tab.label)],
              ["p", domainOf(prod.label)],
            ],
            [...columnDrawn("pc", col.label), ...tableDrawn("pt", tab.label)],
          ),
      );
      vars.push("pt", "rp", "p");
    }
  }
  if (shown.tables) {
    const tab = served(graph.tables, "a class term's tables");
    matches.push(
      `OPTIONAL MATCH (a)-[rg:${tab.type}]->(g:${tab.label})` +
        within([["g", domainOf(tab.label)]], tableDrawn("g", tab.label)),
    );
    vars.push("rg", "g");
    if (shown.products) {
      const prod = served(graph.products, "a table's data products");
      matches.push(
        `OPTIONAL MATCH (a)-[:${tab.type}]->(gt:${tab.label})-[rgp:${prod.type}]->(gp:${prod.label})` +
          within(
            [
              ["gt", domainOf(tab.label)],
              ["gp", domainOf(prod.label)],
            ],
            tableDrawn("gt", tab.label),
          ),
      );
      vars.push("gt", "rgp", "gp");
    }
  }
  if (shown.domains) {
    const dom = served(graph.domains, "a term's domains");
    matches.push(`OPTIONAL MATCH (a)-[rd:${dom.type}]->(d:${dom.label})` + within([["d", "id"]]));
    vars.push("rd", "d");
  }
  return { matches, vars };
}

/** ``start`` (the terms, bound to ``a``), the view's meta elements from each, and the links
 * leaving each term (``links``: the OPTIONAL MATCH binding ``r`` and ``b``, null when the view
 * keeps no link type), answered once each. With neither, the terms alone. */
function statement(
  start: string,
  graph: TermsGraph,
  shown: Shown,
  links: string | null,
  distinct: boolean,
): string {
  const { matches, vars } = groundingOf(graph, shown);
  const steps = [start, ...matches, ...(links === null ? [] : [links])];
  const returned = ["a", ...(links === null ? [] : ["r", "b"]), ...vars];
  if (returned.length === 1) return `${start} RETURN a`;
  // A term's meta elements multiply its rows: each once.
  const once = distinct || vars.length > 0 ? "DISTINCT " : "";
  return `${steps.join(" ")} RETURN ${once}${returned.join(", ")}`;
}

/** The view's terms read as one Cypher query: from ``roots`` (the terms the view's root reads -- a
 * search's matches, a focus's terms, or with neither every term its filters keep), each walked
 * ``depth`` steps over the term links (a fixed Hops value, or All's: as far as the view's walk went
 * to reach the end of the connected part), the terms reached each once and the links between them
 * -- a link only to a term the walk reached too, never one a step past its depth -- each term in the
 * domains the view keeps (``shown.within``, as its read keeps them), and from each term reached
 * single hops to the meta elements the view draws (``shown``). Typed,
 * its ends labelled and bounded as the view is, it runs as it is opened, never every path through
 * the whole graph (REQ-2174, amended 2026-11-26). With no root, it answers no term, as the view
 * draws none. */
export function allHopsCypher(
  graph: TermsGraph,
  roots: readonly number[],
  depth: number,
  edgeTypes: readonly string[],
  shown: Shown,
): string {
  if (!Number.isInteger(depth) || depth < 0)
    throw new Error(`a walk is a whole number of hops, not ${depth}`);
  const ids = [...new Set(roots)].sort((a, b) => a - b);
  const { label } = graph;
  const types = keptLinks(graph, edgeTypes);
  const one = ids.length === 1;
  const among = `[${ids.join(", ")}]`;
  const atRoots = one
    ? `MATCH (a:${label} {id: ${ids[0]}})`
    : `MATCH (a:${label}) WHERE a.id IN ${among}`;
  // No root: no term, as the view draws none.
  if (ids.length === 0) return `${atRoots} RETURN a`;
  // No link the view keeps: the roots alone, as the view drew them, with their meta elements.
  if (types === null) return statement(atRoots, graph, shown, null, true);
  // At no hop a link is drawn to another root alone (REQ-2136).
  if (depth === 0)
    return statement(atRoots, graph, shown, linkHop(graph, edgeTypes, `b.id IN ${among}`), true);
  // The terms the walk reaches, ``end``, from the roots (bound to ``from``), in the domains the
  // view keeps.
  const walked = (from: string, end: string) => {
    const kept = [...(one ? [] : [`${from}.id IN ${among}`]), inDomains(graph, end, shown.within)];
    const conds = kept.filter((c): c is string => c !== null);
    const root = one ? `(${from}:${label} {id: ${ids[0]}})` : `(${from}:${label})`;
    return (
      `MATCH ${root}-[:${types}*0..${depth}]-(${end}:${label})` +
      (conds.length === 0 ? "" : ` WHERE ${conds.join(" AND ")}`)
    );
  };
  // A link to a term the walk reached too, never one a step past its depth.
  return statement(
    walked("t", "a"),
    graph,
    shown,
    linkHop(graph, edgeTypes, `EXISTS { ${walked("u", "b")} }`),
    true,
  );
}

/** The terms a view draws, ``terms``, as one Cypher query: each term once, the links between
 * them of the types the view keeps, and the meta elements the view draws with them (``shown``).
 * What a focus draws within the view's read -- a neighbourhood no reach filter states -- is still
 * these terms and links (REQ-2136). */
export function drawnCypher(
  graph: TermsGraph,
  terms: readonly number[],
  edgeTypes: readonly string[],
  shown: Shown,
): string {
  const ids = [...new Set(terms)].sort((a, b) => a - b);
  const { label } = graph;
  const among = `[${ids.join(", ")}]`;
  const types = keptLinks(graph, edgeTypes);
  const start = `MATCH (a:${label}) WHERE a.id IN ${among}`;
  if (ids.length === 0) return `${start} RETURN a`;
  const links = types === null ? null : linkHop(graph, edgeTypes, `b.id IN ${among}`);
  return statement(start, graph, shown, links, false);
}

/** The single hop ``a`` to a term ``b`` over the links the view keeps, binding ``r``, where ``cond``
 * holds of ``b``. Every type is named (REQ-2376: a query the product writes has no wildcard -- a hop
 * of no type reaches only the domains the navbar filter selects, whatever the view drew). */
function linkHop(graph: TermsGraph, edgeTypes: readonly string[], cond: string): string {
  const types = keptLinks(graph, edgeTypes);
  if (types === null) throw new Error("a hop over no link type the view keeps");
  return `OPTIONAL MATCH (a)-[r:${types}]->(b:${graph.label}) WHERE ${cond}`;
}

/** The term link types the view keeps, as a Cypher type alternation; null when it keeps none. */
function keptLinks(graph: TermsGraph, edgeTypes: readonly string[]): string | null {
  const types = graph.links.filter((t) => edgeTypes.length === 0 || edgeTypes.includes(t));
  return types.length === 0 ? null : types.join("|");
}

/** A Cypher read written as SPARQL over ``role``'s vocabulary, by the server's own export (the
 * one a GraphQL read's SPARQL is written by, REQ-2136): the SPARQL, or why the read has none. */
export async function cypherAsSparql(
  role: string,
  cypher: string,
): Promise<{ sparql: string | null; error: string | null }> {
  const resp = await fetch("/data/sparql/of-cypher", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Provisa-Role": role },
    body: JSON.stringify({ cypher }),
  });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
  const body = (await resp.json()) as { sparql: string | null; sparql_error: string | null };
  if (body.sparql === null && body.sparql_error === null)
    throw new Error("the server wrote no SPARQL and said no reason");
  return { sparql: body.sparql, error: body.sparql_error };
}
