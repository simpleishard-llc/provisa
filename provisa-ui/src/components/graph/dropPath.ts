// Copyright (c) 2026 Kenneth Stott
// Canary: 7c2e9a41-d38b-4f06-a5e1-9b4d0c7f2e83
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2135: the one path finder a drop onto a result uses, in the Cypher and the SPARQL view alike;
// each view writes the path in its own language. The path keeps to the selected domains: it never
// passes through, starts at or ends on a label of a domain the Domains picker leaves out, nor one of
// a system domain (meta, ontology, ops) unless the query or the drop is of that domain. Where the
// nearest is one hop, every relationship joining the dropped label to a label of the result is
// taken (REQ-1586, amended 2026-12-26): one start for each label it joins. Further than that a
// SPARQL drop takes one path, from one label, and a Cypher drop its routes (dropRoutes,
// amended 2026-12-30): the shortest through each table next to either end.

import type { DropNotice } from "./graph-model";
import type { SchemaNodeLabel } from "./graph-schema-types";
import {
  MAX_SCHEMA_HOPS,
  shortestSchemaPaths,
  type SchemaEdge,
  type SchemaStep,
} from "./schemaPath";

/** What /data/graph-schema says of a label that a path's way through depends on. */
export type ScopedLabel = Pick<
  SchemaNodeLabel,
  "domainLabel" | "domainId" | "tableLabel" | "systemDomain"
> & {
  /** What tells a Class from a table (``labelsRead``). A SPARQL vocabulary's label has none: its
   * query names a class by its IRI, never by a bare label. */
  tableId?: number;
};

/**
 * Where a path may go: the role's labels, and the domains the Domains picker selects (none selected
 * reads as every domain, as the sidebar reads it).
 */
export interface PathScope {
  nodeLabels: readonly ScopedLabel[];
  checkedDomains: ReadonlySet<string>;
}

/** A label as a query writes it: ``Domain:Table``, or the table's alone where it has no domain. */
export function compoundLabelOf(n: Pick<ScopedLabel, "domainLabel" | "tableLabel">): string {
  return n.domainLabel ? `${n.domainLabel}:${n.tableLabel}` : n.tableLabel;
}

/** The ids of ontology Classes lie between this and 0 (ontology_classes.py, CLASS_TABLE_ID_FLOOR). */
const CLASS_TABLE_ID_FLOOR = -(2 ** 40);
const isClass = (n: ScopedLabel): boolean =>
  n.tableId !== undefined && n.tableId < 0 && n.tableId > CLASS_TABLE_ID_FLOOR;

/**
 * The labels (``Domain:Table``) the server reads ``written`` as, in the schema's order
 * (translator.py, _resolve_node_type): a domain's and a table's together, in either order, are that
 * one table's; a table's alone is every domain's that has it, a Class giving way to a table
 * (REQ-2163); a domain's alone is every table of it. A label the schema does not list stays as
 * written: no relationship of the schema joins it, and it is named so.
 */
export function labelsRead(written: string, nodeLabels: readonly ScopedLabel[]): string[] {
  const parts = written.split(":");
  const domain = parts.find((p) => nodeLabels.some((n) => n.domainLabel === p));
  const table = parts.find((p) => nodeLabels.some((n) => n.tableLabel === p));
  if (parts.some((p) => !nodeLabels.some((n) => n.domainLabel === p || n.tableLabel === p)))
    return [written];
  let read = nodeLabels.filter(
    (n) =>
      (domain === undefined || n.domainLabel === domain) &&
      (table === undefined || n.tableLabel === table),
  );
  if (domain === undefined && !read.every(isClass)) read = read.filter((n) => !isClass(n));
  return read.length === 0 ? [written] : [...new Set(read.map(compoundLabelOf))];
}

/** The labels of the selected domains: the sidebar's list. */
export function inSelectedDomains<L extends ScopedLabel>(
  nodeLabels: readonly L[],
  checkedDomains: ReadonlySet<string>,
): L[] {
  return checkedDomains.size === 0
    ? [...nodeLabels]
    : nodeLabels.filter((n) => !n.domainId || checkedDomains.has(n.domainId));
}

/**
 * The labels a path between ``ends`` may use: those of the selected domains, less a system domain's
 * unless one of ``ends`` is of that domain. The model's own metadata joins every table to every
 * other (HAS_TABLE through its registration), and is no relationship of the data the reader asked
 * about.
 */
export function pathThrough(scope: PathScope, ends: readonly string[]): Set<string> {
  const endDomains = new Set(
    scope.nodeLabels.filter((n) => ends.includes(compoundLabelOf(n))).map((n) => n.domainId),
  );
  return new Set(
    inSelectedDomains(scope.nodeLabels, scope.checkedDomains)
      .filter((n) => !n.systemDomain || endDomains.has(n.domainId))
      .map(compoundLabelOf),
  );
}

/** What a drop adds from ``start``, one label of the result: one path, or, at one hop, each
 * relationship joining it to the dropped label. */
export interface DropPath<E extends SchemaEdge> {
  start: string;
  paths: SchemaStep<E>[][];
}

/** What a drop adds from each label it starts at: one, further than one hop. */
export interface DropPaths<E extends SchemaEdge> {
  starts: DropPath<E>[];
}

/** No path within the selected domains, and the hops of the nearest at any distance (null: none). */
export interface NoDropPath {
  hops: number | null;
}

/**
 * The paths from the labels of ``held`` (the result's, in the query's order) to a label of ``targets``
 * along ``edges``, within ``scope`` and never through a label of ``parameterized``.
 */
export function dropPath<E extends SchemaEdge>(
  edges: readonly E[],
  held: readonly string[],
  targets: readonly string[],
  parameterized: ReadonlySet<string>,
  scope: PathScope,
): DropPaths<E> | NoDropPath {
  const through = pathThrough(scope, [...held, ...targets]);
  const { paths, hops } = shortestSchemaPaths(
    edges,
    held.filter((l) => through.has(l)),
    targets.filter((l) => through.has(l)),
    parameterized,
    through,
  );
  if (paths.length === 0) return { hops };
  const [first] = paths;
  if (hops !== 1) return { starts: [{ start: first[0].from, paths: [first] }] };
  const end = first[0].to;
  const found = paths.filter(([step]) => step.to === end);
  return {
    starts: [...new Set(found.map(([step]) => step.from))].map((start) => ({
      start,
      paths: found.filter(([step]) => step.from === start),
    })),
  };
}

/** What names ``route`` whichever end it is walked from. */
function routeKey(route: readonly SchemaStep<SchemaEdge>[]): string {
  const walked = [route[0].from, ...route.flatMap((s) => [s.edge.join, s.to])];
  const [there, back] = [walked, [...walked].reverse()].map((w) => JSON.stringify(w));
  return there < back ? there : back;
}

/**
 * ``dropPath`` for a drop that adds each path as rows of its own (REQ-1586, amended 2026-12-30).
 * Where the nearest is further than one hop: the shortest path through each label next to either
 * end, ties kept, within MAX_SCHEMA_HOPS. Both ends are asked alike, so two labels are joined the
 * same way whichever of them is dropped. One start for each path, best first: those that share no
 * neighbour of an end with one before them, then the shortest. The view adds as many as it takes.
 */
export function dropRoutes<E extends SchemaEdge>(
  edges: readonly E[],
  held: readonly string[],
  targets: readonly string[],
  parameterized: ReadonlySet<string>,
  scope: PathScope,
): DropPaths<E> | NoDropPath {
  const nearest = dropPath(edges, held, targets, parameterized, scope);
  if ("hops" in nearest) return nearest;
  const first = nearest.starts[0].paths[0];
  if (first.length === 1) return nearest;

  const through = pathThrough(scope, [...held, ...targets]);
  const starts = held.filter((l) => through.has(l));
  const end = first[first.length - 1].to;
  const without = (labels: readonly string[]) =>
    new Set([...through].filter((l) => !labels.includes(l)));
  const between = (from: readonly string[], to: string, by: ReadonlySet<string>) =>
    shortestSchemaPaths(edges, from, [to], parameterized, by).paths;
  const inner = without([...starts, end]);
  const nextTo = (ends: readonly string[]) =>
    [...inner].filter(
      (l) =>
        !parameterized.has(l) &&
        edges.some(
          (e) =>
            (e.source === l && ends.includes(e.target)) ||
            (e.target === l && ends.includes(e.source)),
        ),
    );
  // The dropped label may be one the query holds (pets of one owner): a path then ends where it began.
  const others = starts.filter((l) => l !== end);
  const reach = (label: string) =>
    between(starts, label, without(starts.includes(end) ? [] : [end]));
  const leave = (label: string) => between([label], end, without(others));
  /** Whether ``route`` passes each label on its way once, and neither of its ends. */
  const straight = (route: SchemaStep<E>[]) => {
    const way = route.slice(0, -1).map((s) => s.to);
    return (
      new Set([...way, route[0].from, end]).size === way.length + (route[0].from === end ? 1 : 2)
    );
  };
  const direct = (paths: SchemaStep<E>[][]) => paths.filter((p) => p.length === 1);
  const joined = (before: SchemaStep<E>[][], after: SchemaStep<E>[][]) =>
    before.flatMap((b) => after.map((a) => [...b, ...a]));

  const found = new Map<string, SchemaStep<E>[]>();
  for (const route of [
    ...nextTo(starts).flatMap((l) => joined(direct(reach(l)), leave(l))),
    ...nextTo([end]).flatMap((l) => joined(reach(l), direct(leave(l)))),
  ])
    if (route.length <= MAX_SCHEMA_HOPS && straight(route)) found.set(routeKey(route), route);
  const ordered = [...found]
    .sort(([a, p], [b, q]) => p.length - q.length || (a < b ? -1 : 1))
    .map(([, route]) => route);

  const seen = { start: new Set<string>(), end: new Set<string>() };
  const taken: SchemaStep<E>[][] = [];
  for (const wanted of [2, 1, 0])
    for (const route of ordered) {
      const [nearStart, nearEnd] = [route[0].to, route[route.length - 1].from];
      const fresh = Number(!seen.start.has(nearStart)) + Number(!seen.end.has(nearEnd));
      if (taken.includes(route) || fresh < wanted) continue;
      taken.push(route);
      seen.start.add(nearStart);
      seen.end.add(nearEnd);
    }
  return { starts: taken.map((route) => ({ start: route[0].from, paths: [route] })) };
}

/** The refusal of a drop no path within the selected domains joins, by name. */
export function noDropPath(name: string, classes: string, hops: number | null): DropNotice {
  return hops === null
    ? { key: "graphFrame.sparqlDropNoPath", values: { name, classes } }
    : {
        key: "graphFrame.sparqlDropTooFar",
        values: { name, classes, hops, most: MAX_SCHEMA_HOPS },
      };
}
