// Copyright (c) 2026 Kenneth Stott
// Canary: f2a8c1d7-3e9b-4f5a-8c2d-1b6e7a4f9c3d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ListedTable, Relationship, Domain, ListedColumn } from "../../types/admin";
import type { Standing } from "../provisa-graph/model";

export type ColumnDetail = "all" | "key" | "none";

export interface ErdNodeDomain {
  type: "domain";
  id: string;
  domainId: string;
  label: string;
  description: string;
}

/** REQ-2459: an entity's box, one for the tables whose rows are it: a node while collapsed, the
 * group its tables are drawn in while expanded. */
export interface ErdNodeEntity {
  type: "entity";
  id: string;
  name: string;
  description: string;
  expanded: boolean;
  /** The tables in it the reader has, as the catalog names them, in name order; and their ids. */
  tables: string[];
  tableIds: number[];
}

export interface ErdNodeTable {
  type: "table";
  id: string;
  parent: string;
  displayLabel: string;
  lineCount: number;
  domainId: string;
  tableId: number;
  tableName: string;
  description: string;
  columns: ListedColumn[];
  // REQ-1588: this table is declared as the junction of at least one relationship, so it is drawn
  // as an edge waypoint (diamond) rather than an entity.
  junction: boolean;
  // REQ-1921: out of production, by itself or through its source (listed only on Show withdrawn).
  withdrawn: boolean;
  // REQ-2459: what it is to an entity drawn: in its box, or only referring to it. Entities only.
  standing?: Standing;
}

export interface ErdEdge {
  type: "rel";
  id: string;
  // The relationship the line draws: what a click on it opens (REQ-2187).
  relationshipId: string;
  // REQ-2459 (Entities only): every relationship the line draws, each once, `relationshipId` first.
  relationshipIds?: string[];
  // REQ-2459: it joins an entity to a table that only refers to it.
  refers?: boolean;
  // REQ-2281: the generated relationship that is this one's other direction, drawn by this line.
  inverseId?: string;
  source: string;
  target: string;
  cardinality: string;
  label: string;
  // REQ-1588: a junction-backed relationship draws two legs through the junction table's node
  // instead of one direct line. Each leg's `label` carries the relationship type and the
  // cardinality, so either leg reads as the whole relationship on its own. `pathType` identifies
  // the path so the several relationships sharing one junction stay distinct edges rather than
  // deduplicating into a single pair of legs.
  pathType: string;
  // Which of the parallel edges between this node pair this one is. Several relationships through
  // one junction run between the same two nodes, and their labels are placed at a fixed offset from
  // the endpoint — without a per-edge step they land on the same spot, and the opaque label
  // backgrounds leave only the last one legible.
  pathIndex: number;
  // Two rows that mirror each other — same name, same cardinality, same junction, endpoints
  // swapped — are one relationship read from both sides, and draw as one edge with arrows at
  // both ends instead of two overlapping lines.
  bidirectional: boolean;
  via: boolean;
  proxy: boolean;
  // REQ-1921: an end of it, or its junction, is withdrawn.
  withdrawn: boolean;
}

export interface ErdElements {
  nodes: Array<{ data: ErdNodeDomain | ErdNodeEntity | ErdNodeTable; classes: string }>;
  edges: Array<{ data: ErdEdge; classes: string }>;
}

const SEPARATOR = "─".repeat(18);

function colPrefix(col: ListedColumn): string {
  if (col.isPrimaryKey) return "🔑 ";
  if (col.isForeignKey) return "⇝ ";
  return "  ";
}

/** A column as a table's node lists it: its key mark, then its name. */
export const columnLine = (col: ListedColumn): string =>
  `${colPrefix(col)}${col.computedSqlAlias || col.columnName}`;

export function buildTableLabel(
  name: string,
  columns: ListedColumn[],
  columnDetail: ColumnDetail,
): { label: string; lineCount: number } {
  if (columnDetail === "none") return { label: name, lineCount: 1 };

  const cols =
    columnDetail === "key" ? columns.filter((c) => c.isPrimaryKey || c.isForeignKey) : columns;

  if (cols.length === 0) return { label: name, lineCount: 1 };

  const colLines = cols.map(columnLine);
  const lines = [name, SEPARATOR, ...colLines];
  return { label: lines.join("\n"), lineCount: lines.length };
}

export function cardinalityLabel(cardinality: string): string {
  // Cardinality is stored hyphenated (provisa/core/models.py:135 Cardinality.one_to_many =
  // "one-to-many") and reaches the client that way.
  switch (cardinality) {
    case "one-to-many":
      return "1:N";
    case "many-to-one":
      return "N:1";
    case "many-to-many":
      return "N:M";
    case "one-to-one":
      return "1:1";
    default:
      return cardinality;
  }
}

// Resolve which Cytoscape node id an endpoint maps to, given the collapsed/hidden state.
// Returns null if the table's domain is hidden (not rendered at all).
function resolveEndpoint(
  tableId: number,
  tableMap: Map<number, ListedTable>,
  visibleTableIds: Set<number>,
  collapsedDomains: Set<string>,
  hiddenDomains: Set<string>,
): string | null {
  if (visibleTableIds.has(tableId)) return `t:${tableId}`;
  const table = tableMap.get(tableId);
  if (!table) return null;
  if (hiddenDomains.has(table.domainId)) return null;
  if (collapsedDomains.has(table.domainId)) return `d:${table.domainId}`;
  return null;
}

/** The join of a relationship, read from its source end or (`turned`) from its target end. */
export function joinKey(r: Relationship, turned: boolean): string {
  const source = [r.sourceTableId, r.sourceColumn, r.viaSourceColumn];
  const target = [r.targetTableId, r.targetColumn, r.viaTargetColumn];
  const ends = turned ? [target, source] : [source, target];
  return JSON.stringify([...ends, r.viaTableId, r.viaTypeColumn, r.viaTypeValue]);
}

/** REQ-2281: an entity's hub and each of its source tables are joined by two generated
 * relationships, one per direction, each under its own name. The pair is one line, the
 * many-to-one's: by that one's id, the id of the other. */
export function generatedInverses(relationships: Relationship[]): Map<string, string> {
  const generated = relationships.filter((r) => r.generated);
  const back = new Map(
    generated
      .filter((r) => r.cardinality === "one-to-many")
      .map((r) => [joinKey(r, true), String(r.id)]),
  );
  const pairs = new Map<string, string>();
  for (const r of generated) {
    const inverse = r.cardinality === "many-to-one" ? back.get(joinKey(r, false)) : undefined;
    if (inverse !== undefined) pairs.set(String(r.id), inverse);
  }
  return pairs;
}

/** A domain's node: the group its tables are drawn in, or the box standing for them collapsed. */
export function domainNode(domainId: string, domain: Domain | undefined) {
  const data: ErdNodeDomain = {
    type: "domain",
    id: `d:${domainId}`,
    domainId,
    label: domainId,
    description: domain?.description ?? "",
  };
  return { data, classes: "erd-domain" };
}

/** A table's node, in its domain. */
export function tableNode(table: ListedTable, junction: boolean, columnDetail: ColumnDetail) {
  const name = table.alias || table.tableName;
  const { label, lineCount } = junction
    ? { label: name, lineCount: 1 }
    : buildTableLabel(name, table.columns, columnDetail);
  const data: ErdNodeTable = {
    type: "table",
    id: `t:${table.id}`,
    parent: `d:${table.domainId}`,
    displayLabel: label,
    lineCount,
    domainId: table.domainId,
    tableId: table.id,
    tableName: name,
    description: table.description ?? "",
    columns: table.columns,
    junction,
    withdrawn: table.withdrawn || table.sourceWithdrawn,
  };
  return { data, classes: junction ? "erd-table erd-junction" : "erd-table" };
}

export function buildErdElements(
  tables: ListedTable[],
  relationships: Relationship[],
  domains: Domain[],
  collapsedDomains: Set<string>,
  hiddenDomains: Set<string>,
  columnDetail: ColumnDetail,
): ErdElements {
  const domainMap = new Map(domains.map((d) => [d.id, d]));
  const tableMap = new Map(tables.map((t) => [t.id, t]));

  const filteredTables = tables.filter((t) => !hiddenDomains.has(t.domainId));

  const usedDomainIds = new Set(filteredTables.map((t) => t.domainId));

  const domainNodes: ErdElements["nodes"] = [...usedDomainIds].map((domainId) =>
    domainNode(domainId, domainMap.get(domainId)),
  );

  // REQ-1588: tables declared as a junction are waypoints on an edge, not entities. They carry the
  // relationship's attributes, but the ERD shows only the table's name — the path types that run
  // through it are written on the legs, and one node cannot hold several of them.
  const junctionTableIds = new Set(
    relationships.map((r) => r.viaTableId).filter((id): id is number => id != null),
  );

  const tableNodes: ErdElements["nodes"] = filteredTables
    .filter((t) => !collapsedDomains.has(t.domainId))
    .map((table) => tableNode(table, junctionTableIds.has(table.id), columnDetail));

  const visibleTableIds = new Set(tableNodes.map((n) => (n.data as ErdNodeTable).tableId));

  // Build edges, routing through domain proxy nodes when a table is collapsed.
  const seenEdges = new Set<string>();
  // Drawn edges by direction + label, so a later edge can find the one it mirrors.
  const drawn = new Map<string, ErdEdge>();
  const pairCounts = new Map<string, number>();
  const edges: ErdElements["edges"] = [];
  const inverses = generatedInverses(relationships);
  const drawnByInverse = new Set(inverses.values());

  const pushEdge = (
    r: Relationship,
    src: string,
    tgt: string,
    opts: { label: string; pathType: string; leg: "" | "in" | "out" },
  ) => {
    if (src === tgt) return;
    const isProxy = src.startsWith("d:") || tgt.startsWith("d:");
    // Deduplicate by pair + label — allows multiple distinct relationships between the same
    // collapsed-domain proxy pair to show as separate dashed edges. The path identity is part of
    // the key so the legs of two relationships through one junction do not merge.
    const key = `${src}→${tgt}:${opts.label}:${opts.pathType}:${opts.leg}`;
    if (seenEdges.has(key)) return;
    seenEdges.add(key);
    // An edge whose mirror image is already drawn — same label and cardinality, endpoints swapped —
    // is the same relationship read from the other side: a complementary row, or the two legs of a
    // self-join through a junction. It folds into the drawn edge, which then points both ways.
    const mirror = drawn.get(`${tgt}→${src}:${opts.label}:${opts.pathType}:${r.cardinality}`);
    if (mirror && !mirror.bidirectional) {
      mirror.bidirectional = true;
      // One-to-many read from both sides is many-to-many.
      if (r.cardinality === "one-to-many" || r.cardinality === "many-to-one") {
        mirror.cardinality = "many-to-many";
        mirror.label = mirror.label.replace(/(1:N|N:1)$/, cardinalityLabel("many-to-many"));
      }
      return;
    }
    // Count by unordered pair: the two directions between one pair are drawn in the same band, so
    // an inbound and an outbound leg that shared an index would still overlap.
    const pairKey = src < tgt ? `${src}|${tgt}` : `${tgt}|${src}`;
    const pathIndex = pairCounts.get(pairKey) ?? 0;
    pairCounts.set(pairKey, pathIndex + 1);
    const classes = ["erd-rel"];
    if (isProxy) classes.push("erd-rel--proxy");
    if (opts.leg) classes.push("erd-rel--via");
    const data = {
      type: "rel",
      id: isProxy ? `rp:${key}` : `r:${r.id}${opts.leg ? `:${opts.leg}` : ""}`,
      relationshipId: String(r.id),
      inverseId: inverses.get(String(r.id)),
      source: src,
      target: tgt,
      cardinality: r.cardinality,
      label: opts.label,
      pathType: opts.pathType,
      pathIndex,
      bidirectional: false,
      via: opts.leg !== "",
      proxy: isProxy,
      withdrawn: r.withdrawn,
    } as ErdEdge;
    drawn.set(`${src}→${tgt}:${opts.label}:${opts.pathType}:${r.cardinality}`, data);
    edges.push({ data, classes: classes.join(" ") });
  };

  for (const r of relationships) {
    if (r.targetTableId == null || drawnByInverse.has(String(r.id))) continue;

    const src = resolveEndpoint(
      r.sourceTableId,
      tableMap,
      visibleTableIds,
      collapsedDomains,
      hiddenDomains,
    );
    const tgt = resolveEndpoint(
      r.targetTableId,
      tableMap,
      visibleTableIds,
      collapsedDomains,
      hiddenDomains,
    );

    if (!src || !tgt) continue;

    // REQ-1588: a declared junction is drawn, so the two entities connect through its node rather
    // than by a line that hides it. Only its own node will do: routing the path through a domain
    // proxy would claim a hop that the collapsed domain does not describe, so a junction that is
    // not rendered as a table collapses back to the direct A→B edge instead.
    const junctionNode =
      r.viaTableId == null ? null : visibleTableIds.has(r.viaTableId) ? `t:${r.viaTableId}` : null;

    if (junctionNode) {
      // Both legs name the type and the cardinality. A row whose nomination names no type is a
      // defective row (REQ-1586), and its legs show cardinality alone rather than a substituted
      // type.
      const pathType = r.cypherType ?? "";
      const card = cardinalityLabel(r.cardinality);
      const leg = pathType ? `${pathType} ${card}` : card;
      pushEdge(r, src, junctionNode, { label: leg, pathType, leg: "in" });
      pushEdge(r, junctionNode, tgt, { label: leg, pathType, leg: "out" });
      continue;
    }

    if (src === tgt) continue;

    // A junction that is not on the canvas still names the edge it backs, so the collapsed form
    // carries the same relationship type the two legs would have shown.
    const junctionLabel = r.viaTableId == null ? null : r.cypherType;
    const label =
      junctionLabel ?? (r.alias || r.computedCypherAlias || cardinalityLabel(r.cardinality));
    pushEdge(r, src, tgt, { label, pathType: "", leg: "" });
  }

  return { nodes: [...domainNodes, ...tableNodes], edges };
}

/** REQ-524: the diagram as data — the domains, tables (with their columns) and relationships the
 *  ERD draws, read from the same elements it renders, so the JSON says exactly what the picture
 *  shows. A junction table is listed as a table and marked; a relationship drawn as two legs
 *  through a junction is listed once per leg, as drawn. */
export interface ErdJson {
  /** REQ-2459: the entities drawn, in Entities only; the tables of a collapsed one are here and not
   * under `tables`. */
  entities?: { name: string; description: string; expanded: boolean; tables: string[] }[];
  domains: { id: string; label: string; description: string }[];
  tables: {
    id: number;
    domain: string;
    name: string;
    description: string;
    junction: boolean;
    columns: {
      name: string;
      dataType: string | null;
      primaryKey: boolean;
      foreignKey: boolean;
      description: string | null;
    }[];
  }[];
  relationships: {
    id: string;
    source: string;
    target: string;
    cardinality: string;
    label: string;
    bidirectional: boolean;
    /** REQ-2459: how many relationships the line draws, in Entities only. */
    count?: number;
  }[];
}

export function erdJson(elements: ErdElements): ErdJson {
  const nodes = elements.nodes.map((n) => n.data);
  const tables = nodes.filter((n): n is ErdNodeTable => n.type === "table");
  const entities = nodes.filter((n): n is ErdNodeEntity => n.type === "entity");
  // An edge ends at a table, or — when that table's domain is collapsed — at the domain's node.
  const endpoint = new Map<string, string>([
    ...tables.map((t): [string, string] => [t.id, t.tableName]),
    ...nodes
      .filter((n): n is ErdNodeDomain => n.type === "domain")
      .map((d): [string, string] => [d.id, `domain:${d.domainId}`]),
    ...entities.map((e): [string, string] => [e.id, `entity:${e.name}`]),
  ]);
  const named = (nodeId: string): string => {
    const name = endpoint.get(nodeId);
    if (name === undefined) throw new Error(`ERD edge ends at ${nodeId}, which is not drawn`);
    return name;
  };
  return {
    ...(entities.length > 0
      ? {
          entities: entities.map((e) => ({
            name: e.name,
            description: e.description,
            expanded: e.expanded,
            tables: e.tables,
          })),
        }
      : {}),
    domains: nodes
      .filter((n): n is ErdNodeDomain => n.type === "domain")
      .map((d) => ({ id: d.domainId, label: d.label, description: d.description })),
    tables: tables.map((t) => ({
      id: t.tableId,
      domain: t.domainId,
      name: t.tableName,
      description: t.description,
      junction: t.junction,
      columns: t.columns.map((c) => ({
        name: c.columnName,
        dataType: c.dataType,
        primaryKey: c.isPrimaryKey,
        foreignKey: c.isForeignKey,
        description: c.description,
      })),
    })),
    relationships: elements.edges.map(({ data: e }) => ({
      id: e.id,
      source: named(e.source),
      target: named(e.target),
      cardinality: e.cardinality,
      label: e.label,
      bidirectional: e.bidirectional,
      ...(e.relationshipIds === undefined ? {} : { count: e.relationshipIds.length }),
    })),
  };
}
