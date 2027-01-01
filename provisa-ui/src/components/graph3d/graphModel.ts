// Copyright (c) 2026 Kenneth Stott
// Canary: 3c1f6a2b-8d47-4e95-a0b3-7f2e9c5d1a84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2128: the data product graph's model. Its contents are layers, each a set of edge kinds the
// user turns on and off; a node is drawn when its own layer is on or a drawn edge reaches it.
// Filters by domain, tag, sensitivity and a focus node apply to every layer; a preset is a named
// set of layers with a layout. Pure data: the scene only draws what this decides.

import type { EntityKind } from "../../api/entities";
import type { GroundingEdge, TermGrounding, TermRole } from "../../api/glossary";
import { NEIGHBOURHOOD, type Neighbourhood } from "./neighbourhood";
import type { SearchGroups } from "../../lib/searchItems";
import { forceLayout } from "../../pages/tables/profile3d/forceLayout";
import { layeredFit, layeredLayout } from "./layeredLayout";

export { edgeClass, layeredFit } from "./layeredLayout";

export type NodeType =
  | "product"
  | "domain"
  | "table"
  | "column"
  | "command"
  | "checker"
  | "profile"
  | "tag"
  | "term"
  | "relation";

export type EdgeKind =
  | "in_domain"
  | "product_link"
  | "member"
  | "has_column"
  | "command"
  | "checks"
  | "profiled"
  | "tagged"
  | "term_edge"
  | "term_binding"
  | "relationship"
  | "relationship_outside"
  | "lineage"
  | "column_lineage"
  | "owns";

export type LayerId =
  | "products"
  | "tables"
  | "commands"
  | "quality"
  | "tags"
  | "ontology"
  | "relationships"
  | "outside"
  | "lineage"
  // REQ-2130: the glossary's own layers.
  | "domains"
  | "data"
  | "columns"
  // The tables of the columns drawn, with the relationships between them (with Columns).
  | "ownerTables"
  // REQ-2174 (THE ONE GRAPH'S PRESETS AND LAYERS): a product's links to other products.
  | "productLinks"
  // REQ-2174 (amended 2026-11-07, WHAT THE GRAPH DRAWS): the tables directly related to the
  // tables drawn, and the products those belong to, one step.
  | "related";

/** Force, or layers where edges have direction (REQ-2174; REQ-2130's Taxonomy). */
export type LayoutKind = "force" | "layered";

/** REQ-2130: a glossary term's standing (REQ-1387's admission rule decides draft). */
export type { TermStatus } from "../../api/glossary";
import type { TermStatus } from "../../api/glossary";

/** Every standing a term can have, in the order a reader picks them. */
export const TERM_STATUSES: TermStatus[] = ["approved", "draft", "deprecated", "retired"];

export interface GraphNode {
  id: string;
  type: NodeType;
  label: string;
  /** The domains the node is in; a node with none (a tag, a checker's run) is not filtered by it. */
  domains?: string[];
  tags?: string[];
  /** The sensitive tags on the node (or on any of a table's columns). */
  sensitivities?: string[];
  /** The table a column or a profile belongs to: a column is drawn inside it until the table is
   * expanded; a profile is reached on its page. */
  parent?: string;
  /** REQ-2130: a term's standing; deprecated is drawn dimmed. */
  status?: TermStatus;
  /** REQ-1387: whether a term reaches data (the ground symbol before its name); absent for any
   * other node, and for a term the graph does not read it of. */
  grounding?: TermGrounding;
  /** REQ-2130: a term's role -- Class (tables), Property (columns), Concept (neither) -- coloured
   * apart (nodeLook); absent where the graph does not read it. */
  role?: TermRole;
  /** REQ-2130/2141: a class grounded in tables not all joined as the same entity (a curation
   * gap): its tables, marked on its name and named in the side panel. */
  unlinkedTables?: string[];
  /** REQ-2281 (amended 2026-12-03): the kind of a term's entity block, drawn as its entity badge;
   * absent for a term that is no entity, and for any other node. */
  entity?: EntityKind;
  /** A column a data product holds (coloured apart from one it does not, nodeLook). */
  inProduct?: boolean;
  /** A term's definition: read in the side panel, never drawn on the graph. */
  definition?: string;
  /** A table drawn as a stored table, a cylinder (the Ontology View's), not as a product's
   * member, a box (nodeLook). */
  stored?: boolean;
  /** The layers that draw this node, where its type's own layer is not the whole answer: in the
   * Ontology View a data product's column is the Data layer's as well as Columns'. Empty: drawn
   * only as the end of an edge drawn (a table reached through its displayed columns). */
  layers?: LayerId[];
  /** REQ-2174 (amended 2026-10-28, EVERY LANE NODE INFORMS AND LINKS): what helps a reader of
   * the node, as its hover card and the detail panel say it (nodeFacts). Never drawn. */
  info?: NodeInfo;
  /** How many columns a table has that the role reads, where the graph read them apart from the
   * columns it draws (a term's graph reads only those its terms reach): its columns are offered
   * on asking when there are more than are drawn. */
  columns?: number;
  /** REQ-2174 (amended 2026-11-07): a table's columns tied to no term drawn, folded into this one
   * node (foldUnbound): their ids. */
  folded?: string[];
  /** REQ-2174 (amended 2026-12-05): a table with parameters (REQ-1986), left out unless asked. */
  parameterized?: boolean;
  /** A table's registered name under its domain (naming.ts catalogTableName), which the ERD's focus
   * finds it by; its label is the name SQL serves it by. */
  registered?: string;
  /** REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): a table that is a view (a __derived__ table):
   * its name as SQL reads it, which its Lineage action opens (REQ-1160). */
  view?: string;
  /** REQ-2174 (amended 2026-12-17): a view's column that passes a base column through unchanged,
   * or a view every column of which does, by the server's column lineage: left out unless views
   * are asked for. */
  passesThrough?: true;
  /** A data product the graph reads as itself, or by another product's link to it, not through a
   * table (the Product map's): drawn whatever tables the Include options leave out. */
  ownRead?: true;
}

/** A node's facts as its graph read them; a fact not read (or not the role's to read) is absent. */
export interface NodeInfo {
  /** A term's or a product's status, as read: on a term the graph does not filter by it. */
  status?: string;
  /** A term's experts (its stewards), by user. */
  stewards?: string[];
  /** A product's owner role. */
  owner?: string;
  /** A column's type. */
  dataType?: string;
  /** A column's or a table's description. */
  description?: string;
  /** A column's sensitive tags, where the graph reads them as a fact and not as a filter (the
   * glossary's: GraphNode.sensitivities is the product graph's filter). */
  sensitive?: string[];
  /** Whether a column is masked for some reader (its mask list holds a mask). */
  masked?: boolean;
  /** A table's source. */
  source?: string;
  /** A table's quality: its checkers' latest outcome, worst first ("fail", then "pass"); "none"
   * when it has checkers that have never run. Absent when no checker scans it. */
  quality?: "pass" | "fail" | "none";
  /** When its checkers last ran, the latest. */
  checkedAt?: string;
}

export interface GraphEdge {
  id: string;
  /** For a directed kind (lineage, member, checks), ``a`` is the source. */
  a: string;
  b: string;
  kind: EdgeKind;
  label?: string;
  /** REQ-2141 (NAMED GROUNDING EDGES): a term_binding's name, class, own or ref, derived by the
   * server; absent where the graph did not read it. */
  grounding?: GroundingEdge;
  /** How many paths the edge stands for (REQ-2126's path count). */
  paths?: number;
  /** The layers that draw this edge, where its kind's own layer is not the whole answer (see
   * GraphNode.layers). */
  layers?: LayerId[];
}

export interface GraphData {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface LayerDef {
  nodes: NodeType[];
  edges: EdgeKind[];
}

export type PresetId = "ontology" | "taxonomy";

export interface Preset {
  layers: LayerId[];
  /** The term edge types it draws; every type when absent. */
  edgeTypes?: string[];
  /** The layout it opens in; force when absent. */
  layout?: LayoutKind;
}

/** What a graph is scoped to: its layers and presets. */
export interface GraphScope {
  layers: Partial<Record<LayerId, LayerDef>>;
  layerOrder: LayerId[];
  presets: Partial<Record<PresetId, Preset>>;
  presetOrder: PresetId[];
  /** The statuses hidden until the user shows them. */
  hiddenStatuses: TermStatus[];
  /** Whether terms left with no relationship can be hidden (the Ontology View's Orphans). */
  orphans: boolean;
  /** Whether a column folds into its table while the table is drawn and not expanded. */
  foldColumns: boolean;
  /** The edge kinds the edge-type filter chooses among, by their labels. */
  typedKinds: EdgeKind[];
  /** Layers always drawn and offered by no control: the graph itself (the Ontology View's terms
   * and their edges). A remembered setting without one is read with it. */
  implicitLayers: LayerId[];
  /** The layers, and the terms by status with the unconnected ones, are chosen in dropdowns
   * beside the other filters, not in rows of chips. */
  menus: boolean;
  /** What a focus draws around each match (neighbourhood.ts). */
  neighbourhood: Neighbourhood;
  /** Layers read only once they are on (each costs a read of its own): offered whenever a node
   * of the given type is drawn, since the read of every layer the controls choose from leaves
   * them out. */
  readWhenOn: Partial<Record<LayerId, NodeType>>;
  /** Layers off on opening and read -- in what is drawn and in what the controls choose from --
   * only once the reader turns them on: offered whenever a node of the given type is drawn. */
  readOnAsking?: Partial<Record<LayerId, NodeType>>;
}

/** REQ-2130: the Ontology View, an ontology with its grounding (amended 2026-10-29): only what a
 * shown term reaches is drawn. Terms and their edges, with the tables a class term grounds; the
 * domains each term is in (an enterprise-wide term in every one, so it sits at the centre); the
 * columns a concrete term IS (its physical refs, as the viewer may read them), each with its
 * table, shown by default; off by default, the data product of each table drawn (Data). No
 * relationship, join or lineage edge between tables: those are the ERD's. A column is drawn as
 * itself, never folded into its table. REQ-2174 (ONE GRAPH, RULES PER PRESET): the Ontology
 * page's rules, and a term's page's snippet's; it offers no owner-tables layer. */
export const ONTOLOGY_SCOPE: GraphScope = {
  layers: {
    ontology: { nodes: ["term"], edges: ["term_edge"] },
    domains: { nodes: ["domain"], edges: ["in_domain"] },
    data: { nodes: ["product"], edges: ["member"] },
    // Toggled beside the filters, not in the Layers row.
    columns: { nodes: ["column"], edges: ["term_binding", "has_column"] },
  },
  layerOrder: ["ontology", "domains", "data", "columns"],
  presets: {
    // Every edge type, in a force layout, with the columns each term is.
    ontology: { layers: ["ontology", "domains", "columns"] },
    // The is-a and part-of hierarchy alone, as a tree from the top down.
    taxonomy: { layers: ["ontology"], edgeTypes: ["KIND_OF", "PART_OF"], layout: "layered" },
  },
  presetOrder: ["ontology", "taxonomy"],
  hiddenStatuses: ["retired"],
  orphans: true,
  foldColumns: false,
  typedKinds: ["term_edge"],
  implicitLayers: ["ontology"],
  menus: true,
  neighbourhood: NEIGHBOURHOOD,
  readWhenOn: {},
};

/** REQ-2174 (ONE GRAPH, RULES PER PRESET): the Product map's rules, and a product's panel's
 * snippet's -- the ontology with what the product graph showed, so nothing it showed is lost: the
 * products' member tables and their columns (Data), the tables of the columns drawn with the
 * relationships declared between them (Tables, with Columns), and, off by default, a product's
 * commands, its quality checks (its checkers and its tables' profiles), its links to other
 * products and its lineage. */
export const PRODUCT_MAP_SCOPE: GraphScope = {
  ...ONTOLOGY_SCOPE,
  layers: {
    ontology: { nodes: ["term"], edges: ["term_edge"] },
    domains: { nodes: ["domain"], edges: ["in_domain"] },
    data: { nodes: ["table", "product"], edges: ["has_column", "member"] },
    // Toggled beside the filters (Columns, and Tables with it), not in the Layers row.
    columns: { nodes: ["column"], edges: ["term_binding"] },
    // The tables of the columns drawn: their edges say so (ontologyData).
    ownerTables: { nodes: [], edges: [] },
    related: { nodes: [], edges: ["relationship"] },
    commands: { nodes: ["command"], edges: ["command"] },
    quality: { nodes: ["checker", "profile"], edges: ["checks", "profiled"] },
    productLinks: { nodes: [], edges: ["product_link"] },
    lineage: { nodes: [], edges: ["lineage", "column_lineage"] },
  },
  layerOrder: [
    "ontology",
    "domains",
    "data",
    "columns",
    "ownerTables",
    "related",
    "commands",
    "quality",
    "productLinks",
    "lineage",
  ],
  // A product's lineage is the product lineage endpoint's, one read per product; the relationships
  // of the tables drawn are read once Related tables is on.
  readWhenOn: { lineage: "product", related: "table" },
};

/** REQ-2174 (amended 2026-11-12, THE PRODUCT MAP OPENS ON PRODUCTS): the whole Product map's
 * rules -- PRODUCT_MAP_SCOPE's, opened on every product, its member tables and the links between
 * products. Its terms (Ontology, Domains) and its columns are layers like any other, chosen in
 * the Layers menu, and read only once on: no whole-ontology read on opening. */
export const PRODUCT_MAP_WHOLE_SCOPE: GraphScope = {
  ...PRODUCT_MAP_SCOPE,
  implicitLayers: [],
  readOnAsking: { ontology: "product", domains: "product", columns: "table" },
};

export interface GraphFilters {
  domains: string[];
  tags: string[];
  sensitivities: string[];
  /** Products and terms: only what is reached from one of them is drawn; none, the whole graph. */
  focus: string[];
  /** REQ-2130: the term edge types drawn; every type when empty. */
  edgeTypes: string[];
  /** REQ-2130: the term statuses not drawn. */
  hiddenStatuses: TermStatus[];
}

/** REQ-2136: a view whose layers and filters run in its query, not after it: what the query reads.
 * No domains, or no edge types, is every one. */
export interface QueryScope {
  layers: ReadonlySet<LayerId>;
  domains: string[];
  edgeTypes: string[];
  hiddenStatuses: TermStatus[];
  /** The product graph's tag and sensitivity filters. */
  tags: string[];
  sensitivities: string[];
  /** Whether a term with no relationship drawn (no edge of the types kept to a term kept, and no
   * column it IS under Columns) is drawn: the Ontology View's Orphans. */
  orphans: boolean;
  /** The page's search, as searchItems reads it: the terms it matches and their neighbourhood
   * (neighbourhood.ts) are read; none, the whole graph. */
  search: SearchGroups;
  /** REQ-2174: drawn as the 2D lane diagram, whose product lane names the product each table
   * drawn belongs to, whatever the layers. Absent: drawn in 3D. */
  lanes?: boolean;
  /** REQ-2174 (ONE ONTOLOGY GRAPH): the term or product (its node id) a snippet is read around,
   * with its neighbourhood to ``depth`` hops; null, the whole ontology. (Amended 2026-11-26, A
   * DRAWN GRAPH OPENS AS THE QUERY THAT DREW IT:) several focused at once are each read around,
   * so the query states every focus the view draws (never an empty list: none is null). */
  focus: string | readonly string[] | null;
  /** Hops from a search's matches or the focus that are read. */
  depth: number;
  /** REQ-2174 (ONE GRAPH, RULES PER PRESET): read by the Product map's rules -- the data products
   * with their member tables, the relationships between the tables drawn and the product layers
   * (PRODUCT_MAP_SCOPE). Absent: the Ontology preset's, only what a shown term reaches
   * (ONTOLOGY_SCOPE). */
  products?: boolean;
}

export const NO_FILTERS: GraphFilters = {
  domains: [],
  tags: [],
  sensitivities: [],
  focus: [],
  edgeTypes: [],
  hiddenStatuses: [],
};

function layerOfEdge(scope: GraphScope, kind: EdgeKind): LayerId | undefined {
  return scope.layerOrder.find((l) => scope.layers[l]?.edges.includes(kind));
}

function layerOfNode(scope: GraphScope, type: NodeType): LayerId | undefined {
  return scope.layerOrder.find((l) => scope.layers[l]?.nodes.includes(type));
}

/** The layers that draw ``e``: its own, else its kind's. */
function edgeLayers(scope: GraphScope, e: GraphEdge): LayerId[] {
  if (e.layers) return e.layers;
  const l = layerOfEdge(scope, e.kind);
  return l ? [l] : [];
}

function nodeLayers(scope: GraphScope, n: GraphNode): LayerId[] {
  if (n.layers) return n.layers;
  const l = layerOfNode(scope, n.type);
  return l ? [l] : [];
}

/** The layers ``data`` has anything in; a layer the user's role cannot read has nothing. */
export function availableLayers(data: GraphData, scope: GraphScope): Set<LayerId> {
  const out = new Set<LayerId>();
  for (const e of data.edges) for (const l of edgeLayers(scope, e)) out.add(l);
  for (const n of data.nodes) for (const l of nodeLayers(scope, n)) out.add(l);
  for (const [l, type] of Object.entries({ ...scope.readWhenOn, ...scope.readOnAsking }) as [
    LayerId,
    NodeType,
  ][])
    if (data.nodes.some((n) => n.type === type)) out.add(l);
  return out;
}

/** What the filters can choose from: every domain, tag and sensitivity on a node. */
export function filterChoices(data: GraphData) {
  const domains = new Set<string>();
  const tags = new Set<string>();
  const sensitivities = new Set<string>();
  for (const n of data.nodes) {
    n.domains?.forEach((d) => domains.add(d));
    n.tags?.forEach((t) => tags.add(t));
    n.sensitivities?.forEach((x) => sensitivities.add(x));
  }
  const sorted = (s: Set<string>) => [...s].sort();
  return { domains: sorted(domains), tags: sorted(tags), sensitivities: sorted(sensitivities) };
}

function passes(n: GraphNode, f: GraphFilters): boolean {
  if (f.domains.length > 0 && n.domains && n.domains.length > 0) {
    if (!n.domains.some((d) => f.domains.includes(d))) return false;
  }
  if (n.type === "domain" && f.domains.length > 0 && !f.domains.includes(n.label)) return false;
  if (f.tags.length > 0) {
    if (n.type === "tag") return f.tags.includes(n.label);
    if (n.tags !== undefined && !n.tags.some((t) => f.tags.includes(t))) return false;
  }
  if (f.sensitivities.length > 0 && n.sensitivities !== undefined) {
    if (!n.sensitivities.some((x) => f.sensitivities.includes(x))) return false;
  }
  if (n.status !== undefined && f.hiddenStatuses.includes(n.status)) return false;
  return true;
}

/** The graph as drawn: layers on, columns of unexpanded tables folded into their table, filters
 * applied. */
export function visibleGraph(
  data: GraphData,
  layers: ReadonlySet<LayerId>,
  filters: GraphFilters,
  expanded: ReadonlySet<string>,
  scope: GraphScope,
): GraphData {
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  const isOn = (type: NodeType) => {
    const l = layerOfNode(scope, type);
    return l !== undefined && layers.has(l);
  };
  const tablesOn = isOn("table");
  // A column folds into its table while the table is drawn and not expanded.
  const fold = (id: string): string => {
    const n = byId.get(id);
    if (
      scope.foldColumns &&
      n?.type === "column" &&
      n.parent &&
      tablesOn &&
      !expanded.has(n.parent)
    )
      return n.parent;
    return id;
  };
  // Who owns each table, for a bound column drawn without its table (the Ontology preset).
  const owners = new Map<string, string[]>();
  for (const e of data.edges) {
    if (e.kind === "member") owners.set(e.b, [...(owners.get(e.b) ?? []), e.a]);
  }

  const edges = new Map<string, GraphEdge>();
  const add = (e: GraphEdge) => {
    const a = fold(e.a);
    const b = fold(e.b);
    if (a === b) return;
    // REQ-2174: a term edge of each type is its own edge, so a lateral edge between two terms
    // never hides a rank edge between them.
    const id = `${e.kind}:${a}>${b}${e.kind === "term_edge" && e.label ? `:${e.label}` : ""}`;
    const seen = edges.get(id);
    if (seen) seen.paths = (seen.paths ?? 1) + (e.paths ?? 1);
    else edges.set(id, { ...e, id, a, b });
  };
  for (const e of data.edges) {
    if (!edgeLayers(scope, e).some((l) => layers.has(l))) continue;
    if (scope.typedKinds.includes(e.kind) && filters.edgeTypes.length > 0) {
      if (!filters.edgeTypes.includes(e.label ?? "")) continue;
    }
    // REQ-2129: a column's upstream columns are drawn once its table is expanded to its columns;
    // until then the inputs' links to the tables stand for them (REQ-2174, amended 2026-11-07).
    if (e.kind === "column_lineage") {
      const parent = byId.get(e.b)?.parent;
      if (!parent || !expanded.has(parent)) continue;
    }
    add(e);
  }
  const touched = new Set<string>();
  for (const e of edges.values()) touched.add(e.a).add(e.b);
  if (!tablesOn && isOn("product")) {
    for (const id of touched) {
      const n = byId.get(id);
      // A column drawn with its table (the Ontology View's) is reached through it.
      if (n?.type !== "column" || !n.parent || touched.has(n.parent)) continue;
      for (const p of owners.get(n.parent) ?? []) add({ id: "", a: p, b: id, kind: "owns" });
    }
  }

  const drawn = new Set<string>();
  for (const n of data.nodes) {
    if (fold(n.id) !== n.id) continue;
    if (nodeLayers(scope, n).some((l) => layers.has(l))) drawn.add(n.id);
  }
  for (const e of edges.values()) drawn.add(e.a).add(e.b);
  for (const id of [...drawn]) {
    const n = byId.get(id);
    if (!n || !passes(n, filters)) drawn.delete(id);
  }
  let kept = [...edges.values()].filter((e) => drawn.has(e.a) && drawn.has(e.b));
  const anyFilter = filters.domains.length + filters.tags.length + filters.sensitivities.length > 0;
  if (anyFilter) {
    // A node the filters do not judge (a tag, a check) stays only while it is joined to one kept.
    const linked = new Set<string>();
    for (const e of kept) linked.add(e.a).add(e.b);
    for (const id of [...drawn]) {
      const n = byId.get(id) as GraphNode;
      if (!linked.has(id) && !judged(n)) drawn.delete(id);
    }
  }
  const anchors = filters.focus.filter((f) => drawn.has(f));
  if (anchors.length > 0) {
    // REQ-2174 (amended 2026-11-07; 2026-11-12, A HOP IS A STEP BETWEEN TERMS): one
    // neighbourhood, counted from every focus at once and from the focus alone, each hop a step
    // between terms, each term drawn with its grounding (reach). What is drawn beside the tables
    // reached (a related table, an input, an upstream column) is no hop.
    const reached = reach(
      anchors,
      kept.filter((e) => !BESIDE.has(e.kind)),
      byId,
      scope.neighbourhood,
    );
    for (const id of besideReached(reached, kept, byId)) reached.add(id);
    for (const id of [...drawn]) if (!reached.has(id)) drawn.delete(id);
    kept = kept.filter((e) => drawn.has(e.a) && drawn.has(e.b));
  }
  return {
    nodes: data.nodes.filter((n) => drawn.has(n.id)),
    edges: kept,
  };
}

/** The edges no hop crosses: what one reaches from a node drawn is drawn beside it, one step. */
const BESIDE: ReadonlySet<EdgeKind> = new Set(["relationship", "lineage", "column_lineage"]);

/** What is drawn beside ``reached``, one step and no further: each table directly related to a
 * table reached (with the products it belongs to), each input feeding a table reached, each
 * upstream column of a column reached. */
function besideReached(
  reached: ReadonlySet<string>,
  edges: GraphEdge[],
  byId: Map<string, GraphNode>,
): Set<string> {
  const out = new Set<string>();
  for (const e of edges) {
    if (!BESIDE.has(e.kind)) continue;
    if (reached.has(e.a) && !reached.has(e.b)) out.add(e.b);
    else if (reached.has(e.b) && !reached.has(e.a)) out.add(e.a);
  }
  const related = new Set<string>();
  for (const e of edges)
    if (e.kind === "relationship")
      for (const id of [e.a, e.b])
        if (out.has(id) && byId.get(id)?.type === "table") related.add(id);
  for (const e of edges) if (e.kind === "member" && related.has(e.b)) out.add(e.a);
  return out;
}

/** ``g`` without the nodes ``out``, every edge reaching one, and each data product left with none
 * of its tables: a product is reached through a table drawn, as the query the graph opens as
 * reaches it. One in ``keep`` (the graph's centre), one read as itself (GraphNode.ownRead) and one
 * that had no table drawn to lose stay. */
function leftOut(g: GraphData, out: ReadonlySet<string>, keep: ReadonlySet<string>): GraphData {
  const members = g.edges.filter((e) => e.kind === "member");
  const holding = new Set(members.filter((e) => !out.has(e.b)).map((e) => e.a));
  const lost = new Set(members.filter((e) => out.has(e.b)).map((e) => e.a));
  const gone = new Set(out);
  for (const n of g.nodes)
    if (
      n.type === "product" &&
      lost.has(n.id) &&
      !holding.has(n.id) &&
      !keep.has(n.id) &&
      !n.ownRead
    )
      gone.add(n.id);
  return {
    nodes: g.nodes.filter((n) => !gone.has(n.id)),
    edges: g.edges.filter((e) => !gone.has(e.a) && !gone.has(e.b)),
  };
}

/** REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): ``g`` without its parameterized
 * tables, their columns, every edge reaching either and the products holding no other table drawn
 * (leftOut) -- except a table in ``keep`` (the node the graph is centred on), which is always drawn
 * -- and how many tables it left out. */
export function withoutParameterized(
  g: GraphData,
  keep: ReadonlySet<string>,
): { graph: GraphData; hidden: number } {
  const out = new Set(
    g.nodes
      .filter((n) => n.type === "table" && n.parameterized && !keep.has(n.id))
      .map((n) => n.id),
  );
  if (out.size === 0) return { graph: g, hidden: 0 };
  for (const n of g.nodes) if (n.parent !== undefined && out.has(n.parent)) out.add(n.id);
  const hidden = g.nodes.filter((n) => n.type === "table" && out.has(n.id)).length;
  return {
    graph: leftOut(g, out, keep),
    hidden,
  };
}

/** REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): ``g`` with its groundings drawn through base
 * tables only: a view's column that passes a base column through is left out, and a view with it
 * where the view computes none of its values (every column passes through) or was drawn through
 * those columns alone -- a data product holding it is no reason to keep it, and a product left with
 * none of its tables goes too (leftOut); a view that computes a value it draws stays. A node in
 * ``keep`` (the graph's centre) stays, with its columns. ``hidden``: how many views lost something. */
export function withoutViews(
  g: GraphData,
  keep: ReadonlySet<string>,
): { graph: GraphData; hidden: number } {
  const byId = new Map(g.nodes.map((n) => [n.id, n]));
  const isView = (id: string | undefined) =>
    id !== undefined && byId.get(id)?.type === "table" && byId.get(id)?.view !== undefined;
  const out = new Set<string>();
  for (const n of g.nodes) {
    if (keep.has(n.id) || !n.passesThrough) continue;
    if (n.type === "table" && n.view !== undefined) out.add(n.id);
    else if (n.type === "column" && isView(n.parent) && !keep.has(n.parent as string))
      out.add(n.id);
  }
  if (out.size === 0) return { graph: g, hidden: 0 };
  // A view drawn through its pass-through columns alone: every column drawn under it and every
  // edge it has are left out with them. A product holding it does not keep it: the product is drawn
  // through its tables, never a table through its product.
  for (const n of g.nodes) {
    if (!isView(n.id) || out.has(n.id) || keep.has(n.id)) continue;
    const cols = g.nodes.filter((c) => c.parent === n.id);
    const ends = g.edges
      .filter((e) => e.a === n.id || e.b === n.id)
      .map((e) => (e.a === n.id ? e.b : e.a))
      .filter((x) => byId.get(x)?.type !== "product");
    if (cols.length > 0 && cols.every((c) => out.has(c.id)) && ends.every((x) => out.has(x)))
      out.add(n.id);
  }
  for (const n of g.nodes) if (n.parent !== undefined && out.has(n.parent)) out.add(n.id);
  const lost = new Set<string>();
  for (const id of out) {
    const n = byId.get(id) as GraphNode;
    if (isView(id)) lost.add(id);
    else if (isView(n.parent)) lost.add(n.parent as string);
  }
  return {
    graph: leftOut(g, out, keep),
    hidden: lost.size,
  };
}

/** REQ-2174 (amended 2026-12-24, AN OPTION WITH NOTHING TO SHOW IS NOT DRAWN): whether ``drawn``,
 * what a graph draws of ``data`` with nothing left out, has a parameterized table and a view, as
 * itself or as a column drawn without its table. */
export function kindsHeld(
  data: GraphData,
  drawn: GraphData,
): { parameterized: boolean; views: boolean } {
  const ids = new Set(drawn.nodes.map((n) => (n.type === "column" ? n.parent : n.id)));
  const tables = data.nodes.filter((n) => n.type === "table" && ids.has(n.id));
  return {
    parameterized: tables.some((n) => n.parameterized),
    views: tables.some((n) => n.view !== undefined),
  };
}

/** The id of the node a table's unbound columns fold into. */
export const foldId = (table: string) => `fold:${table}`;

/** REQ-2174 (amended 2026-11-07): ``g`` with each table's columns tied to no term drawn folded
 * into one node, named by ``label`` with their count, until the table is ``expanded``. A column
 * tied to a term drawn stays itself; a column with no table drawn is left as it is. */
export function foldUnbound(
  g: GraphData,
  expanded: ReadonlySet<string>,
  label: (count: number) => string,
): GraphData {
  const byId = new Map(g.nodes.map((n) => [n.id, n]));
  const bound = new Set<string>();
  for (const e of g.edges)
    if (e.kind === "term_binding" && byId.get(e.a)?.type === "term") bound.add(e.b);
  const into = new Map<string, GraphNode[]>();
  for (const n of g.nodes) {
    if (n.type !== "column" || !n.parent || bound.has(n.id) || expanded.has(n.parent)) continue;
    if (byId.get(n.parent)?.type !== "table") continue;
    into.set(n.parent, [...(into.get(n.parent) ?? []), n]);
  }
  if (into.size === 0) return g;
  const gone = new Set([...into.values()].flat().map((n) => n.id));
  const folds: GraphNode[] = [...into].map(([table, cols]) => ({
    id: foldId(table),
    type: "column",
    label: label(cols.length),
    parent: table,
    domains: byId.get(table)?.domains,
    inProduct: cols.some((c) => c.inProduct),
    folded: cols.map((c) => c.id),
  }));
  return {
    nodes: [...g.nodes.filter((n) => !gone.has(n.id)), ...folds],
    edges: [
      ...g.edges.filter((e) => !gone.has(e.a) && !gone.has(e.b)),
      ...folds.map((f) => ({
        id: `has_column:${f.parent}>${f.id}`,
        a: f.parent as string,
        b: f.id,
        kind: "has_column" as const,
      })),
    ],
  };
}

const judged = (n: GraphNode) =>
  (n.domains !== undefined && n.domains.length > 0) ||
  n.tags !== undefined ||
  n.sensitivities !== undefined;

/** REQ-2174 (amended 2026-11-12, A HOP IS A STEP BETWEEN TERMS): what is reached from ``starts``
 * within ``rule.depth`` hops, each hop a step along a term link (``rule.depth`` Infinity: to the
 * end of the connected part).
 * - A start brings its own at no hop: a term itself; a product its tables and commands, their
 *   columns and the terms tied to them (a table's class terms too), and its domain; a table its
 *   columns and their terms; a column its table and its terms. A product or domain is drawn where reached and never
 *   passed through (``rule.stopAt``), nor a table entered by anything but a product's member edge
 *   (``rule.tableEnteredBy``).
 * - Every term reached brings its grounding at no hop: the columns it IS, those columns' tables,
 *   the tables it grounds, the products holding those tables, and its domains. Grounding extends no
 *   walk: a table reached so brings neither its other columns nor their terms. */
export function reach(
  starts: readonly string[],
  edges: GraphEdge[],
  byId: Map<string, GraphNode>,
  rule: Neighbourhood,
): Set<string> {
  const next = new Map<string, [string, EdgeKind][]>();
  for (const e of edges) {
    next.set(e.a, [...(next.get(e.a) ?? []), [e.b, e.kind]]);
    next.set(e.b, [...(next.get(e.b) ?? []), [e.a, e.kind]]);
  }
  const type = (id: string) => byId.get(id)?.type;
  const seen = new Set(starts);
  const terms = new Set<string>();
  // Each start's own: its parts, to the terms tied to them; its term links are hops.
  const own: [string, EdgeKind | null][] = starts.map((s) => [s, null]);
  while (own.length > 0) {
    const [id, via] = own.pop() as [string, EdgeKind | null];
    const t = type(id);
    if (t === "term") {
      terms.add(id);
      continue;
    }
    if (via !== null) {
      if (t !== undefined && rule.stopAt.includes(t)) continue;
      if (t === "table" && via !== rule.tableEnteredBy) continue;
    }
    for (const [m, kind] of next.get(id) ?? []) {
      if (kind === "term_edge" || seen.has(m)) continue;
      seen.add(m);
      own.push([m, kind]);
    }
  }
  // The steps along the term links, breadth first, so each term is met at its fewest.
  let frontier = [...terms];
  for (let hop = 0; hop < rule.depth && frontier.length > 0; hop++) {
    const out: string[] = [];
    for (const id of frontier)
      for (const [m, kind] of next.get(id) ?? [])
        if (kind === "term_edge" && !terms.has(m) && type(m) === "term") {
          terms.add(m);
          out.push(m);
        }
    frontier = out;
  }
  // Each term's grounding: term to column or table, column to table, table to product.
  const table = (id: string) => {
    seen.add(id);
    for (const [m, kind] of next.get(id) ?? [])
      if (kind === "member" && type(m) === "product") seen.add(m);
  };
  for (const term of terms) {
    seen.add(term);
    for (const [m, kind] of next.get(term) ?? []) {
      if (kind === "in_domain") seen.add(m);
      if (kind !== "term_binding") continue;
      if (type(m) === "table") table(m);
      if (type(m) !== "column") continue;
      seen.add(m);
      for (const [x, k] of next.get(m) ?? []) {
        if (k === "has_column" && type(x) === "table") table(x);
        // A column whose table is not drawn: the product owning it.
        if (k === "owns") seen.add(x);
      }
    }
  }
  return seen;
}

/** Spring strength by edge kind: a product holds its parts closer than a lineage hop. */
const PULL: Record<EdgeKind, number> = {
  in_domain: 0.9,
  product_link: 0.3,
  member: 0.8,
  has_column: 1,
  command: 0.7,
  checks: 0.7,
  profiled: 0.7,
  tagged: 0.4,
  term_edge: 0.6,
  term_binding: 0.5,
  owns: 0.6,
  relationship: 0.5,
  relationship_outside: 0.3,
  lineage: 0.4,
  column_lineage: 0.4,
};

/** Each drawn node's place. */
export function layoutGraph(
  g: GraphData,
  layout: LayoutKind,
  /** How close a force layout draws the nodes (1 the usual spacing); a layered one is fixed. */
  attraction = 1,
  /** Every node in the z = 0 plane: the graph's 2D view (REQ-2174). A layered layout is flat already. */
  flat = false,
): Map<string, [number, number, number]> {
  if (layout === "layered") return layeredLayout(g);
  const ids = g.nodes.map((n) => n.id);
  const radius = Math.max(6, Math.cbrt(ids.length) * 3);
  return forceLayout(
    ids,
    g.edges.map((e) => ({ a: e.a, b: e.b, strength: PULL[e.kind] })),
    radius,
    attraction,
    flat,
  );
}

/** A node's drawn edges. */
export function edgesOf(g: GraphData, id: string): GraphEdge[] {
  return g.edges.filter((e) => e.a === id || e.b === id);
}

/** REQ-2174: the layout a view opens in, force whatever its edges fit, and whether the reader may
 * pick Layered. */
export function openingLayout(g: GraphData): { layout: LayoutKind; layeredPossible: boolean } {
  return { layout: "force", layeredPossible: layeredFit(g).possible };
}

/** The layout drawn: the one asked for (the reader's choice, or a preset's own) where there is
 * one, else the opening layout. Layered is impossible where a cycle closes (the control disables
 * it), so it is never drawn there. */
export function chosenLayout(g: GraphData, asked: LayoutKind | null): LayoutKind {
  const open = openingLayout(g);
  if (asked === null) return open.layout;
  return asked === "layered" && !open.layeredPossible ? "force" : asked;
}

/** A remembered layout setting: "force" or "layered" is the reader's choice, "auto" (the default)
 * is none: a preset's own layout, else force. */
export function savedLayout(v: string): LayoutKind | null {
  return v === "force" || v === "layered" ? v : null;
}
