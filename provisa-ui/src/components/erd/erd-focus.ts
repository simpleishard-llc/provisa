// Copyright (c) 2026 Kenneth Stott
// Canary: 5d0f7c1e-2b3a-4c8e-9a41-7e6d2f0b8c13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2187: a focus of the ERD, and it is a link: `domains` the only domains shown, `objects` the
// tables highlighted and fitted into view. The one domain list and the one table list both pages
// read, so a focus crosses between them. A table is named as the catalog names it, `domain.table`.
// REQ-2459: `entities` narrows it to entities, each with what its lines reach.

import { catalogTableName } from "../../naming";
import type { EntityTables } from "../../api/entities";
import type { ListedTable } from "../../types/admin";
import type { ErdElements } from "./erd-model";
import type { GraphFilter } from "../provisa-graph/marks";
import type { GraphSpec } from "../provisa-graph/model";
import { SYSTEM_DOMAIN_IDS } from "../../lib/internalDomains";
import { matchesSearch, searchItems } from "../../lib/searchItems";

export interface ErdFocus {
  domains: string[];
  objects: string[];
  entities: string[];
}

export const NO_FOCUS: ErdFocus = { domains: [], objects: [], entities: [] };

/** REQ-2459: what a focus naming entities keeps of the diagram: each entity with everything its
 * lines reach, and besides them the tables it names itself. */
export interface ErdNarrowing {
  entities: string[];
  /** Each of those entities' tables, its hub with them. */
  entityTables: Set<number>;
  /** The tables named, and those of the domains named. */
  tables: Set<number>;
}

/** What a focus comes to against the tables and domains that exist. */
export interface ResolvedErdFocus {
  /** The only domains shown; null with no focus, when the page's filter decides. */
  shownDomains: Set<string> | null;
  /** The domains and the tables it names that exist, as the bar names them. */
  domains: string[];
  tables: string[];
  entities: string[];
  /** Null for a focus naming no entity. */
  narrowing: ErdNarrowing | null;
  /** The ids of the tables to highlight: those named, in a domain shown. */
  highlighted: number[];
  /** What it names that does not exist. */
  missing: string[];
}

const named = (list: string | null): string[] => [
  ...new Set((list ?? "").split(",").filter((name) => name !== "")),
];

export function readErdFocus(params: URLSearchParams): ErdFocus {
  return {
    domains: named(params.get("domains")),
    objects: named(params.get("objects")),
    entities: named(params.get("entities")),
  };
}

/** The lists named in `params`; a list with nothing in it is not in the link. */
export function writeErdFocus(params: URLSearchParams, focus: ErdFocus): void {
  for (const key of ["domains", "objects", "entities"] as const) {
    if (focus[key].length > 0) params.set(key, focus[key].join(","));
    else params.delete(key);
  }
}

/** `params` as a link's query, its lists comma-separated as they are written by hand. */
export function erdSearch(params: URLSearchParams): string {
  return `?${params.toString().replace(/%2C/g, ",")}`;
}

export const focusIsOn = (focus: ErdFocus): boolean =>
  focus.domains.length > 0 || focus.objects.length > 0 || focus.entities.length > 0;

export function resolveErdFocus(
  focus: ErdFocus,
  tables: ListedTable[],
  domainIds: string[],
  /** Read by the caller before a focus naming entities is resolved. */
  sets: EntityTables | null,
): ResolvedErdFocus {
  if (!focusIsOn(focus)) {
    return {
      shownDomains: null,
      domains: [],
      tables: [],
      entities: [],
      narrowing: null,
      highlighted: [],
      missing: [],
    };
  }
  const byName = new Map(tables.map((t) => [catalogTableName(t), t]));
  const existing = new Set([...domainIds, ...tables.map((t) => t.domainId)]);
  const objects = focus.objects.flatMap((name) => byName.get(name) ?? []);
  // Only objects given: their own domains are shown.
  const shown = focus.domains.length > 0 ? focus.domains : objects.map((t) => t.domainId);
  const domains = [...new Set(shown)].filter((d) => existing.has(d));
  if (focus.entities.length > 0) {
    const held = (sets?.entities ?? []).filter((e) => focus.entities.includes(e.name));
    const names = held.map((e) => e.name);
    const inDomains = new Set(focus.domains);
    return {
      // An entity's tables are in any domain: the narrowing, not the page's domain filter, says what
      // is drawn. Every table has a line to meta's list of tables, which is nothing of the entity's:
      // a system domain is drawn only where the link names it.
      shownDomains: new Set(
        [...existing].filter((d) => !SYSTEM_DOMAIN_IDS.includes(d) || shown.includes(d)),
      ),
      domains: focus.domains.filter((d) => existing.has(d)),
      tables: objects.map(catalogTableName),
      entities: names,
      narrowing: {
        entities: names,
        entityTables: new Set(
          held.flatMap((e) => (e.hub_table_id === null ? e.tables : [...e.tables, e.hub_table_id])),
        ),
        tables: new Set([
          ...objects.map((t) => t.id),
          ...tables.filter((t) => inDomains.has(t.domainId)).map((t) => t.id),
        ]),
      },
      highlighted: objects.map((t) => t.id),
      missing: [
        ...focus.domains.filter((d) => !existing.has(d)),
        ...focus.objects.filter((name) => !byName.has(name)),
        ...focus.entities.filter((name) => !names.includes(name)),
      ],
    };
  }
  const shownDomains = new Set(domains);
  return {
    shownDomains,
    domains,
    tables: objects.map(catalogTableName),
    entities: [],
    narrowing: null,
    highlighted: objects.filter((t) => shownDomains.has(t.domainId)).map((t) => t.id),
    missing: [
      ...focus.domains.filter((d) => !existing.has(d)),
      ...focus.objects.filter((name) => !byName.has(name)),
    ],
  };
}

/** The diagram narrowed to `narrowing`: its entities (in Tables, their tables), everything one of
 * their lines ends on, and the tables it names besides; with the lines between what is kept. */
export function narrowErd(
  elements: ErdElements,
  narrowing: ErdNarrowing,
  tables: ListedTable[],
): ErdElements {
  const names = new Set(narrowing.entities);
  const domainsOf = (ids: Set<number>) =>
    new Set(tables.filter((t) => ids.has(t.id)).map((t) => t.domainId));
  const entityDomains = domainsOf(narrowing.entityTables);
  const namedDomains = domainsOf(narrowing.tables);
  const parentOf = new Map<string, string>();
  for (const { data: d } of elements.nodes) if (d.type === "table") parentOf.set(d.id, d.parent);
  const open = new Set(parentOf.values());
  const roots = new Set<string>();
  const kept = new Set<string>();
  for (const { data: d } of elements.nodes) {
    if (d.type === "entity") {
      if (names.has(d.name)) roots.add(d.id);
      if (d.tableIds.some((id) => narrowing.tables.has(id))) kept.add(d.id);
    } else if (d.type === "table") {
      if (narrowing.entityTables.has(d.tableId)) roots.add(d.id);
      if (narrowing.tables.has(d.tableId)) kept.add(d.id);
    } else if (!open.has(d.id)) {
      // A collapsed domain stands for its tables.
      if (entityDomains.has(d.domainId)) roots.add(d.id);
      if (namedDomains.has(d.domainId)) kept.add(d.id);
    }
  }
  for (const id of roots) kept.add(id);
  for (const { data: e } of elements.edges) {
    if (roots.has(e.source)) kept.add(e.target);
    if (roots.has(e.target)) kept.add(e.source);
  }
  // An entity expanded is drawn whole; a domain only with what is kept of it.
  for (const [id, parent] of parentOf) if (kept.has(id)) kept.add(parent);
  for (const [id, parent] of parentOf)
    if (parent.startsWith("e:") && kept.has(parent)) kept.add(id);
  return {
    nodes: elements.nodes.filter((n) => kept.has(n.data.id)),
    edges: elements.edges.filter((e) => kept.has(e.data.source) && kept.has(e.data.target)),
  };
}

type FocusTable = Pick<ListedTable, "domainId" | "tableName">;

/** The panel's Focus: the table's domain, and the table. */
export function focusOnTable(table: FocusTable): ErdFocus {
  return { domains: [table.domainId], objects: [catalogTableName(table)], entities: [] };
}

/** The panel's Add to focus: the table, and its domain if new. A link of objects alone lists no
 * domains and stays that way: its objects' own domains are the ones shown. */
export function addTableToFocus(focus: ErdFocus, table: FocusTable): ErdFocus {
  return {
    ...focus,
    domains:
      focus.domains.length > 0 ? [...new Set([...focus.domains, table.domainId])] : focus.domains,
    objects: [...new Set([...focus.objects, catalogTableName(table)])],
  };
}

/** REQ-2459: an entity's Focus: the entity alone. */
export const focusOnEntity = (name: string): ErdFocus => ({ ...NO_FOCUS, entities: [name] });

/** An entity's Add to focus. */
export const addEntityToFocus = (focus: ErdFocus, name: string): ErdFocus => ({
  ...focus,
  entities: [...new Set([...focus.entities, name])],
});

/** The elements a focus marks on the graph: its tables' nodes, and the lines of its relationships
 * (a relationship drawn as two legs through its junction is both; one drawn by its inverse's line
 * is that line, as is one of several a line stands for). REQ-2459: a table in an entity's box is
 * that box, and an entity its box. */
export function erdFocusIds(
  graph: GraphSpec,
  tableIds: number[],
  relationshipIds: string[] = [],
  entities: string[] = [],
): string[] {
  const named = new Set(relationshipIds);
  const boxOf = new Map(
    graph.nodes.flatMap((n) =>
      ((n.data?.tableIds as number[] | undefined) ?? []).map((id): [number, string] => [id, n.id]),
    ),
  );
  return [
    ...new Set([
      ...tableIds.map((id) => boxOf.get(id) ?? `t:${id}`),
      ...entities.map((name) => `e:${name}`),
    ]),
    ...graph.edges
      .filter(
        (e) =>
          named.has(String(e.data?.relationshipId)) ||
          named.has(String(e.data?.inverseId)) ||
          ((e.data?.relationshipIds as string[] | undefined) ?? []).some((id) => named.has(id)),
      )
      .map((e) => e.id),
  ];
}

/** The tables a focus marked: the table ids among the ids the graph held. */
export const heldTables = (held: string[]): number[] =>
  held.filter((id) => id.startsWith("t:")).map((id) => Number(id.slice(2)));

/** The page's filter box on the diagram, as a search focuses the Ontology graph (searchItems' rule):
 * what matches is marked and the rest dimmed -- nothing moved, nothing rebuilt. On Tables a table
 * matches by name or domain, and its lines and domain stay lit; on Relationships a line matches by
 * its source or its target, and its two tables and their domains stay lit. REQ-2459: an entity's box
 * matches by its name and its tables' too. An empty search is no filter. */
export function erdSearchMarks(
  graph: GraphSpec,
  search: string,
  page: "tables" | "relationships",
): GraphFilter | null {
  const items = searchItems(search);
  if (items.length === 0) return null;
  const marked = new Set<string>();
  const lit = new Set<string>();
  const nodes = new Map(graph.nodes.map((n) => [n.id, n]));
  /** What a node is found by, its domain apart: its name, and an entity's tables. */
  const texts = (id: string): string[] => {
    const n = nodes.get(id);
    if (n === undefined) return [];
    return [n.name, ...(n.type === "entity" ? (n.lines ?? []).map((l) => l.text) : [])];
  };
  if (page === "tables") {
    for (const n of graph.nodes)
      if (matchesSearch([...texts(n.id), String(n.data?.domainId ?? "")], items)) marked.add(n.id);
    marked.forEach((id) => lit.add(id));
    for (const e of graph.edges) if (marked.has(e.source) || marked.has(e.target)) lit.add(e.id);
  } else {
    for (const e of graph.edges) {
      const ends = [e.source, e.target];
      if (!matchesSearch(ends.flatMap(texts), items)) continue;
      marked.add(e.id);
      lit.add(e.id);
      ends.forEach((id) => lit.add(id));
    }
  }
  for (const n of graph.nodes) if (lit.has(n.id) && n.parent !== undefined) lit.add(n.parent);
  return { marked: [...marked], lit: [...lit] };
}
