// Copyright (c) 2026 Kenneth Stott
// Canary: bae6fae4-e6ae-4993-9a9e-0dd75db8252b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: the ERD's Entities view, as the same elements its Tables view draws (erd-model). The
// tables whose rows are an entity are one box, its hub with them; every other table, domain and line
// is drawn as in Tables. Which tables an entity's are is the server's answer (api/entities
// EntityTables), never read off a name here.

import { catalogTableName } from "../../naming";
import type { EntityTables, EntityTableSet } from "../../api/entities";
import type { Domain, ListedTable, Relationship } from "../../types/admin";
import {
  cardinalityLabel,
  domainNode,
  generatedInverses,
  joinKey,
  tableNode,
  type ColumnDetail,
  type ErdEdge,
  type ErdElements,
} from "./erd-model";

/** The graph's id of an entity's box. */
export const entityNodeId = (name: string): string => `e:${name}`;
/** The entity a graph id is the box of; null for any other. */
export const entityOfNode = (id: string): string | null =>
  id.startsWith("e:") ? id.slice(2) : null;

/** The entity each table is drawn in: a table whose rows are it, or its hub, which is the box. */
export function entityByTable(entities: EntityTables): Map<number, string> {
  const out = new Map<number, string>();
  for (const e of entities.entities) {
    for (const id of e.tables) out.set(id, e.name);
    if (e.hub_table_id !== null) out.set(e.hub_table_id, e.name);
  }
  return out;
}

const FLIPPED: Record<string, string> = {
  "one-to-many": "many-to-one",
  "many-to-one": "one-to-many",
};

/** What a relationship's line is called: by its junction's type, else its own name; "" for one with
 * no name, whose line shows its cardinality. */
const nameOf = (r: Relationship): string =>
  (r.viaTableId === null ? null : r.cypherType) ?? (r.alias || r.computedCypherAlias || "");

/** One line being gathered: the relationships it draws, read from its first one's side. */
interface Line {
  source: string;
  target: string;
  name: string;
  leg: "" | "in" | "out";
  relationships: Relationship[];
  joins: Set<string>;
  cardinality: string;
  bidirectional: boolean;
  refers: boolean;
}

export function buildEntityElements({
  tables,
  relationships,
  domains,
  collapsedDomains,
  hiddenDomains,
  columnDetail,
  entities,
  expanded,
}: {
  tables: ListedTable[];
  relationships: Relationship[];
  domains: Domain[];
  collapsedDomains: Set<string>;
  hiddenDomains: Set<string>;
  columnDetail: ColumnDetail;
  entities: EntityTables;
  /** The entities whose tables are drawn. */
  expanded: ReadonlySet<string>;
}): ErdElements {
  const shown = new Map(tables.filter((t) => !hiddenDomains.has(t.domainId)).map((t) => [t.id, t]));
  const entityOf = entityByTable(entities);
  const views = new Set(entities.views);

  // The boxes: an entity with a table shown, or its hub.
  const boxes = new Map<string, { set: EntityTableSet; members: ListedTable[]; open: boolean }>();
  for (const set of entities.entities) {
    const members = set.tables
      .flatMap((id) => shown.get(id) ?? [])
      .sort((a, b) => catalogTableName(a).localeCompare(catalogTableName(b)));
    const hub = set.hub_table_id !== null && shown.has(set.hub_table_id);
    if (members.length === 0 && !hub) continue;
    boxes.set(set.name, { set, members, open: expanded.has(set.name) && members.length > 0 });
  }

  /** The node a table is drawn as: its entity's box, or itself; null where it is not drawn. */
  const endOf = (tableId: number): string | null => {
    const table = shown.get(tableId);
    if (table === undefined) return null;
    const entity = entityOf.get(tableId);
    if (entity !== undefined)
      return boxes.get(entity)?.open && !views.has(tableId) ? `t:${tableId}` : entityNodeId(entity);
    if (views.has(tableId)) return null;
    return collapsedDomains.has(table.domainId) ? `d:${table.domainId}` : `t:${tableId}`;
  };

  // A junction behind a line drawn is folded into it; one that is itself an entity's table is not,
  // and one none of whose lines is drawn stays a table.
  const folded = new Set<number>();
  for (const r of relationships) {
    if (r.viaTableId === null || r.targetTableId == null || entityOf.has(r.viaTableId)) continue;
    if (endOf(r.sourceTableId) !== null && endOf(r.targetTableId) !== null)
      folded.add(r.viaTableId);
  }
  const plain = [...shown.values()].filter(
    (t) => !entityOf.has(t.id) && !views.has(t.id) && !folded.has(t.id),
  );

  const refersTo = new Map<number, Set<string>>();
  for (const [name, { set }] of boxes)
    for (const id of set.references) refersTo.set(id, (refersTo.get(id) ?? new Set()).add(name));

  const domainOf = new Map(domains.map((d) => [d.id, d]));
  const nodes: ErdElements["nodes"] = [
    ...[...new Set(plain.map((t) => t.domainId))].map((id) => domainNode(id, domainOf.get(id))),
    ...[...boxes].map(([name, { set, members, open }]) => ({
      data: {
        type: "entity" as const,
        id: entityNodeId(name),
        name,
        description: set.definition ?? "",
        expanded: open,
        tables: members.map(catalogTableName),
        tableIds: members.map((t) => t.id),
      },
      classes: "erd-entity",
    })),
    ...plain
      .filter((t) => !collapsedDomains.has(t.domainId))
      .map((t) => {
        const node = tableNode(t, false, columnDetail);
        if (refersTo.has(t.id)) node.data.standing = "reference";
        return node;
      }),
    ...[...boxes].flatMap(([name, { members, open }]) =>
      open
        ? members.map((t) => {
            const node = tableNode(t, false, columnDetail);
            node.data.parent = entityNodeId(name);
            node.data.standing = "source";
            return node;
          })
        : [],
    ),
  ];

  // -- the lines ----------------------------------------------------------------------------------
  const lines = new Map<string, Line>();
  /** The entities' names each line's name is stated between, so that a relationship generated from
   * those is not a second line. */
  const stated = new Set<string>();
  const betweenEntities = (r: Relationship): string | null => {
    const a = entityOf.get(r.sourceTableId);
    const b = entityOf.get(r.targetTableId as number);
    return a === undefined || b === undefined ? null : JSON.stringify([[a, b].sort(), nameOf(r)]);
  };
  const draw = (r: Relationship, source: string, target: string, leg: Line["leg"]) => {
    if (source === target) return;
    const [low, high] = source < target ? [source, target] : [target, source];
    // A relationship with no name is told by its cardinality, read from one end.
    const name = nameOf(r);
    const facing = source === low ? r.cardinality : (FLIPPED[r.cardinality] ?? r.cardinality);
    // A junction's two legs are lines of their own, each to its own end.
    const key = JSON.stringify([low, high, name === "" ? facing : name, leg !== ""]);
    const refers = [r.sourceTableId, r.targetTableId as number].some((id, i, ends) =>
      refersTo.get(id)?.has(entityOf.get(ends[1 - i]) ?? ""),
    );
    const line = lines.get(key);
    if (line === undefined) {
      lines.set(key, {
        source,
        target,
        name,
        leg,
        relationships: [r],
        joins: new Set([joinKey(r, false), joinKey(r, true)]),
        cardinality: r.cardinality,
        bidirectional: false,
        refers,
      });
      return;
    }
    const turned = line.source !== source;
    if (turned) line.bidirectional = true;
    const read = turned ? (FLIPPED[r.cardinality] ?? r.cardinality) : r.cardinality;
    if (read !== line.cardinality) line.cardinality = "many-to-many";
    line.refers = line.refers && refers;
    // The same join read from its other side is the same relationship.
    if (line.joins.has(joinKey(r, false))) return;
    line.relationships.push(r);
    line.joins.add(joinKey(r, false)).add(joinKey(r, true));
  };

  const inverses = generatedInverses(relationships);
  const drawnByInverse = new Set(inverses.values());
  // The stated ones first: a generated one between the same entities repeats them.
  const ordered = [
    ...relationships.filter((r) => !r.generated),
    ...relationships.filter((r) => r.generated),
  ];
  for (const r of ordered) {
    if (r.targetTableId == null || drawnByInverse.has(String(r.id))) continue;
    const source = endOf(r.sourceTableId);
    const target = endOf(r.targetTableId);
    if (source === null || target === null) continue;
    const between = betweenEntities(r);
    if (between !== null) {
      const same = entityOf.get(r.sourceTableId) === entityOf.get(r.targetTableId);
      // Its hub is the box: a table is joined to no box it is drawn in.
      if (same && (views.has(r.sourceTableId) || views.has(r.targetTableId))) continue;
      if (r.generated && stated.has(between)) continue;
      if (!r.generated) stated.add(between);
    }
    if (folded.has(r.sourceTableId) || folded.has(r.targetTableId)) continue;
    const via = r.viaTableId === null || !entityOf.has(r.viaTableId) ? null : endOf(r.viaTableId);
    if (via !== null && via !== source && via !== target) {
      draw(r, source, via, "in");
      draw(r, via, target, "out");
    } else draw(r, source, target, "");
  }

  const pairs = new Map<string, number>();
  const edges: ErdElements["edges"] = [...lines].map(([key, line]) => {
    const [first] = line.relationships;
    const count = line.relationships.length;
    const cardinality = cardinalityLabel(line.cardinality);
    const named =
      line.name === "" ? cardinality : line.leg === "" ? line.name : `${line.name} ${cardinality}`;
    const pair = [line.source, line.target].sort().join("|");
    const pathIndex = pairs.get(pair) ?? 0;
    pairs.set(pair, pathIndex + 1);
    const proxy = line.source.startsWith("d:") || line.target.startsWith("d:");
    const data: ErdEdge = {
      type: "rel",
      id: proxy ? `rp:${key}` : `r:${first.id}${line.leg ? `:${line.leg}` : ""}`,
      relationshipId: String(first.id),
      relationshipIds: line.relationships.map((r) => String(r.id)),
      inverseId: inverses.get(String(first.id)),
      source: line.source,
      target: line.target,
      cardinality: line.cardinality,
      label: count === 1 ? named : `${named} ×${count}`,
      pathType: line.name,
      pathIndex,
      bidirectional: line.bidirectional,
      via: line.leg !== "",
      proxy,
      withdrawn: line.relationships.every((r) => r.withdrawn),
      refers: line.refers,
    };
    const classes = [
      "erd-rel",
      ...(proxy ? ["erd-rel--proxy"] : []),
      ...(line.leg ? ["erd-rel--via"] : []),
    ];
    return { data, classes: classes.join(" ") };
  });
  return { nodes, edges };
}
