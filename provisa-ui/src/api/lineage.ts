// Copyright (c) 2026 Kenneth Stott
// Canary: 6b3f0d9c-2a41-4e78-9c05-1d7e8a4f2b63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1160/REQ-1161: client for the column-level lineage graph endpoints.

import { serverMessage, requestFailed } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface LineageTransformOp {
  name: string;
  // REQ-2001: command_write names the statement command that writes the target; REQ-2116: rename
  // says how a source's raw field became the registered column (path, alias, naming); REQ-2378:
  // computed names the expression of a computed column, the hop from the columns it reads.
  kind:
    | "sql_function"
    | "operator"
    | "command"
    | "identity"
    | "constant"
    | "command_write"
    | "rename"
    | "computed";
  args?: string[]; // REQ-1160: literal arguments, so an edge reads as a formula — substring(1, 3)
}

export interface LineageNode {
  id: string;
  column: string;
  relation: string | null;
  // REQ-2116: native is the raw field a source reads, beneath a registered table's column.
  // REQ-2229: job is a job an OpenLineage event reported; external a dataset outside the model.
  kind: "source" | "derived" | "command" | "native" | "job" | "external";
  materialized: boolean;
  // REQ-2229: what a job or a dataset outside the model is called. Absent on every other kind.
  label?: string;
  // REQ-2116: a native node's source object -- its source, and the schema and table it is read
  // from where the source has them. Absent on every other kind.
  source_id?: string;
  source_schema?: string | null;
  source_table?: string | null;
}

/** REQ-2116: where a registered table is read from natively, and how it is served. Sent only to a
 *  user with source registration; it carries no credential. */
export interface LineageNative {
  relation: string; // the registered relation the hop lands in
  source: string;
  /** The box's title: the source, then the native thing it reads (provisa/lineage/native.py). */
  title: string;
  type: string;
  hints: Record<string, string>; // the brand keys sourceTypeLabel reads, nothing else
  address: { what: string; value: string }[];
  served:
    | { mode: "virtual" }
    | {
        mode: "replica";
        cache_ttl: number | null;
        last_load: string | null;
        next_load: string | null;
      };
}

export interface LineageEdge {
  source: string;
  target: string;
  transform: string;
  ops: LineageTransformOp[];
  /** REQ-2229: where the edge came from. Absent on one the client folded together. */
  origin?: "definition" | "openlineage";
  /** Set by the client when a view between an input and a member is folded into this edge: the
   *  relations the column passes through (lineage-layout foldViewsOntoEdges). Never sent. */
  via?: string[];
}

export interface LineageCycle {
  nodes: string[];
  has_materialization_boundary: boolean;
  classification: "feedback" | "error";
}

export interface LineageGraphData {
  nodes: LineageNode[];
  edges: LineageEdge[];
  outputs: string[];
  cycles?: LineageCycle[];
  natives?: Record<string, LineageNative>; // by native relation ("native:<relation>")
}

/** REQ-2126: one of a product's nearest physical inputs -- a source table or materialized view,
 *  or, for a member read straight from a source, that source ("source"). */
export interface ProductInput {
  relation: string;
  kind: "source_table" | "materialized_view" | "source";
  table_id: number;
  domain_id: string;
  table_name: string;
  alias: string | null;
  // Every product the input is a member of: a product is built from each of them.
  product_ids: string[];
  source_id: string | null;
  source_type: string | null;
  source_schema: string | null;
  source_table: string | null;
}

/** One check of a checker table's contract: its type as the checker names it, the column it
 *  applies to (empty when it applies to the table or its rows) and its arguments, parsed. */
export interface ProductDqRule {
  check_type: string;
  column_name: string;
  args: Record<string, unknown>;
}

/** REQ-2157: one checker table in one of a product's data-quality lists. */
export interface ProductDqEntry {
  checker_table_id: number;
  domain_id: string;
  table_name: string;
  alias: string | null;
  description: string | null;
  owner_product_ids: string[]; // the products owning the check, any number; none for none
  checked_table_id: number;
  checked_table: { id: number; domain_id: string; table_name: string; alias: string | null };
  rules: ProductDqRule[]; // its checks, in the order authored
  latest_outcome: "pass" | "fail" | null; // null when it has never run
  latest_run_at: string | null;
  /** The checks of its latest run that did not pass; none when it passed or never ran. */
  failing_checks: ProductFailingCheck[];
  /** REQ-2158: a checker table is no built-in check. */
  builtin?: null;
}

/** REQ-2158: a member's built-in Declared logical types promise: every offer contract on the
 *  member checked against its source's live column types. It has no checker table and no result
 *  relation; it is one check (one rule), each failing column one failing check. */
export interface ProductTypeCheckPromise {
  builtin: "contract_logical_type";
  name: string; // "Declared logical types"
  checker_table_id: null;
  domain_id: string;
  table_name: null;
  alias: null;
  description: null;
  owner_product_ids: string[];
  checked_table_id: number;
  checked_table: { id: number; domain_id: string; table_name: string; alias: string | null };
  rules: ProductDqRule[];
  latest_outcome: "pass" | "fail";
  latest_run_at: string;
  failing_checks: ProductFailingCheck[];
  failing_columns: ProductTypeMismatch[];
}

/** REQ-2158: a column whose live type no longer fits its declared logicalType (live null: gone). */
export interface ProductTypeMismatch {
  offer_id: number;
  column: string;
  declared: string;
  live: string | null;
}

/** A product's promise: a checker table on a member, or a member's built-in type check. */
export type ProductPromise = ProductDqEntry | ProductTypeCheckPromise;

/** Whether a promise is a checker table's (the built-in type check is not). */
export function isCheckerEntry(p: ProductPromise): p is ProductDqEntry {
  return p.builtin == null;
}

/** One check of a checker's latest run that did not pass: its name, column and outcome. */
export interface ProductFailingCheck {
  name: string;
  column: string | null;
  outcome: string;
}

/** REQ-2157: a product's data quality. Expectations and promises are its own checks on its inputs
 *  and on its members; related, other owners' (or no owner's) checks on either; unattached, its
 *  own checks on neither -- a curation gap its owner sees. Each cut to the reader's rights. */
export interface ProductDq {
  expectations: ProductDqEntry[];
  promises: ProductPromise[];
  related: ProductDqEntry[];
  unattached: ProductDqEntry[];
}

/** REQ-2160: a registered relation reading a member directly, one hop downstream. */
export interface ProductConsumer {
  relation: string;
  kind: "table" | "view" | "materialized_view";
  table_id: number;
  domain_id: string;
  table_name: string;
  alias: string | null;
  // The products the consumer belongs to, any number, when it is other products' member.
  product_ids: string[];
  // REQ-2158: the member relations it reads, so each contract names its own port's consumers.
  reads: string[];
}

/** REQ-2156: a data product's lineage, cut to what its reader may read. */
export interface ProductLineage extends LineageGraphData {
  members: string[]; // the member relations, a checker's left out
  inputs: ProductInput[];
  consumers: ProductConsumer[];
  dq: ProductDq;
}

/**
 * Analyses started ahead of the page that will consume them, keyed by `dialect\nsql`.
 *
 * /admin/lineage/graph reads the view registry and parses the statement on every call — there is
 * no server-side cache — so a cold analysis is seconds of work that LineagePage only starts once
 * it has mounted. The guided tour knows one step early which statement is coming and calls
 * {@link prefetchLineageGraph}; by the time the page mounts the request is in flight or done, and
 * its own fetchLineageGraph call adopts that promise instead of starting a second analysis.
 *
 * An entry is consumed exactly once and only by an identical (sql, dialect) pair, so a later
 * Analyze click on the same statement re-queries the server and cannot be served something stale.
 */
const prefetched = new Map<string, Promise<LineageGraphData>>();

const lineageKey = (sql: string, dialect: string) => `${dialect}\n${sql}`;

/**
 * Start the analysis for `sql` now so a later {@link fetchLineageGraph} for the same statement
 * resolves without waiting. A rejection is held in the map and surfaces when the real caller
 * adopts the promise — the error is delivered to the page that asked for the graph, never dropped.
 */
export function prefetchLineageGraph(sql: string, dialect = "postgres"): void {
  const key = lineageKey(sql, dialect);
  if (prefetched.has(key)) return;
  const inflight = fetchLineageGraph(sql, dialect);
  prefetched.set(key, inflight);
  // An unadopted rejection would surface as an unhandled promise rejection; attaching a no-op
  // handler marks it handled without discarding it — the stored promise still rejects for whoever
  // adopts it below.
  inflight.catch(() => undefined);
}

// REQ-1160: full column-level DAG for a single SQL statement.
export async function fetchLineageGraph(
  sql: string,
  dialect = "postgres",
): Promise<LineageGraphData> {
  const key = lineageKey(sql, dialect);
  const warm = prefetched.get(key);
  if (warm) {
    prefetched.delete(key);
    return warm;
  }
  const resp = await fetch(`${API_BASE}/admin/lineage/graph`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sql, dialect }),
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Lineage graph", resp.status)));
  }
  return resp.json();
}

// REQ-1161: federation-wide merged provenance graph, optionally scoped to a focus node.
export async function fetchFederationGraph(opts?: {
  focus?: string;
  direction?: "upstream" | "downstream" | "both";
  depth?: number;
  domains?: string[]; // REQ-1161: restrict to these domain ids (empty/undefined = all)
  // REQ-1625: read the federation from these roles' vantage point — the columns they can query seed
  // the graph and everything those columns derive from is returned, ancestors in full. Empty = the
  // "All roles" selection, which seeds from every registered column.
  roles?: string[];
}): Promise<LineageGraphData> {
  const params = new URLSearchParams();
  if (opts?.focus) params.set("focus", opts.focus);
  if (opts?.direction) params.set("direction", opts.direction);
  if (opts?.depth != null) params.set("depth", String(opts.depth));
  if (opts?.domains?.length) params.set("domains", opts.domains.join(","));
  if (opts?.roles?.length) params.set("roles", opts.roles.join(","));
  const qs = params.toString();
  const resp = await fetch(`${API_BASE}/admin/lineage/federation${qs ? `?${qs}` : ""}`);
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Federation graph", resp.status)));
  }
  return resp.json();
}

// REQ-2156: a data product's lineage -- its members, their ancestry and one hop downstream, and its
// nearest physical inputs -- for any reader of the product, cut to that reader's rights.
export async function fetchProductLineage(productId: string): Promise<ProductLineage> {
  const resp = await fetch(`${API_BASE}/data-products/${encodeURIComponent(productId)}/lineage`);
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Product lineage", resp.status)));
  }
  return resp.json();
}
