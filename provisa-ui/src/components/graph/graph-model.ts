// Copyright (c) 2026 Kenneth Stott
// Canary: a6523b19-3f2a-4392-87b3-86416b1ff2db
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Pure graph-model helpers and wire types extracted from GraphFrame.tsx.
// No React/Apollo dependencies — independently testable. Imported by
// GraphFrame (the component) and GraphPage. See react-graphql SKILL.md
// (Module Size — Subdivide Past 1000 Lines).

import type { SelectPairing, Triple } from "./sparql";
import type { ResultRedirect } from "../../types/resultRedirect";
import type { Relationship } from "../../types/admin";

// ── Palette ───────────────────────────────────────────────────────────────────
export const PALETTE = [
  "#4C8EDA",
  "#6DCE9E",
  "#FFC454",
  "#DA7194",
  "#57C7E3",
  "#F16667",
  "#9575CD",
  "#569480",
  "#BDB76B",
  "#77A6D8",
  "#FF8C69",
  "#82C9B0",
  "#C9A85C",
  "#B07CC6",
  "#5BAED6",
  "#D4876A",
  "#6BAD8C",
  "#E8B84B",
  "#A87FC0",
  "#5CA5C9",
  "#D98B7A",
  "#72B89E",
  "#DFB95A",
  "#9B85BE",
  "#67A8CF",
  "#CF8C74",
  "#63A88C",
  "#D4AA53",
  "#9480B7",
  "#5BA3C5",
  "#CA8E7E",
  "#6BA88D",
  "#D4A94E",
  "#8E7AAD",
  "#609DC1",
  "#C58E80",
  "#68A47F",
  "#CBA349",
  "#8A73A4",
  "#5A99BC",
  "#C28B83",
  "#66A078",
  "#C49E44",
  "#856C9A",
  "#5895B7",
  "#BC8886",
  "#64A073",
  "#BF9840",
  "#806591",
  "#5691B3",
  "#B98589",
  "#629C6F",
  "#BA933C",
  "#7B5E88",
  "#548DAF",
  "#B6828C",
  "#60986B",
  "#B58E38",
  "#ff8787",
  "#63e6be",
];

export function labelColor(label: string): string {
  let h = 0;
  for (let i = 0; i < label.length; i++) h = (h * 31 + label.charCodeAt(i)) & 0xffff;
  return PALETTE[h % PALETTE.length];
}

function luminance(hex: string): number {
  const c = hex.replace("#", "");
  const full = c.length === 3 ? [...c].map((x) => x + x).join("") : c;
  const lin = [0, 2, 4].map((i) => {
    const v = parseInt(full.slice(i, i + 2), 16) / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}

/** WCAG contrast ratio of two hex colours. */
export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/**
 * The text colour a label-coloured pill draws: white or black, whichever contrasts more with the
 * ground. One rule for every label colour, the same in either theme.
 */
export function labelTextColor(background: string): "#fff" | "#000" {
  return contrastRatio(background, "#fff") >= contrastRatio(background, "#000") ? "#fff" : "#000";
}

export function darkenColor(hex: string, factor = 0.5): string {
  const c = hex.replace("#", "");
  const r = parseInt(c.slice(0, 2), 16);
  const g = parseInt(c.slice(2, 4), 16);
  const b = parseInt(c.slice(4, 6), 16);
  const d = (v: number) =>
    Math.min(255, Math.round(v * factor))
      .toString(16)
      .padStart(2, "0");
  return `#${d(r)}${d(g)}${d(b)}`;
}

const CLUSTER_COLORS = [
  "#6366f1",
  "#8b5cf6",
  "#ec4899",
  "#f97316",
  "#eab308",
  "#22c55e",
  "#06b6d4",
  "#3b82f6",
  "#ef4444",
  "#14b8a6",
  "#a855f7",
  "#f43f5e",
  "#84cc16",
  "#0ea5e9",
  "#d946ef",
];
export function clusterColor(id: string): string {
  // Hash the string id to a stable index
  let h = 0;
  for (let i = 0; i < id.length; i++) h = (Math.imul(31, h) + id.charCodeAt(i)) | 0;
  return CLUSTER_COLORS[
    ((h % CLUSTER_COLORS.length) + CLUSTER_COLORS.length) % CLUSTER_COLORS.length
  ];
}

// ── Relationship line override type ──────────────────────────────────────────
export interface RelLineOverride {
  width: number;
  style: "solid" | "dashed" | "dotted";
}

// ── Wire types ────────────────────────────────────────────────────────────────
export interface GNode {
  id: number;
  label: string;
  tableLabel: string;
  properties: Record<string, unknown>;
  /** A SPARQL node's property names (compacted predicates) with the full IRI each stands for. */
  propertyIris?: Record<string, string>;
  /** A SPARQL node's literals under the same names, as their values: ``properties`` holds each as
   * a result cell shows it, and a caption or a size reads the value. */
  propertyValues?: Record<string, unknown>;
  /** A SPARQL node's literals' datatypes under the same names, which a value's hover says. */
  propertyDatatypes?: Record<string, string>;
  /** REQ-2168: made by the statement (apoc.create.vNode), in its answer alone. */
  virtual?: boolean;
}

/** What a caption or a size reads of a node's property. */
export const propertyValue = (n: GNode, prop: string): unknown =>
  n.propertyValues && prop in n.propertyValues ? n.propertyValues[prop] : n.properties[prop];

/** A property's name where it is a column of the node's own class (``pets:breedName`` of a
 * ``sales:pets`` node is ``breedName``, from the full predicate); null for any other property. */
export function ownColumnName(n: GNode, key: string): string | null {
  const iri = n.propertyIris?.[key];
  const hash = iri?.lastIndexOf("#") ?? -1;
  if (iri === undefined || hash < 0) return null;
  const owner = n.label.slice(n.label.indexOf(":") + 1);
  return iri.slice(0, hash).endsWith(`/${owner}`) ? iri.slice(hash + 1) : null;
}

export interface GEdge {
  identity: string;
  start: number;
  end: number;
  type: string;
  properties: Record<string, unknown>;
  startNode: GNode;
  endNode: GNode;
  // REQ-1586: the junction table this edge traversed; absent on an FK/PK-backed edge.
  junctionTable?: string;
  /** REQ-2168: made by the statement (apoc.create.vRelationship), in its answer alone. */
  virtual?: boolean;
}

export function isNode(v: unknown): v is GNode {
  if (typeof v !== "object" || v === null) return false;
  const o = v as Record<string, unknown>;
  return "label" in o && "properties" in o && !("startNode" in o);
}
export function isEdge(v: unknown): v is GEdge {
  if (typeof v !== "object" || v === null) return false;
  const o = v as Record<string, unknown>;
  return "type" in o && "startNode" in o && "endNode" in o && ("identity" in o || "id" in o);
}

export function extractElements(rows: unknown[]): {
  nodes: Map<string, GNode>;
  edges: Map<string, GEdge>;
} {
  const nodes = new Map<string, GNode>();
  const edges = new Map<string, GEdge>();
  function walk(v: unknown) {
    if (v === null || v === undefined) return;
    if (isEdge(v)) {
      walk(v.startNode);
      walk(v.endNode);
      edges.set(v.identity, v);
    } else if (isNode(v)) {
      nodes.set(`${v.label}:${v.id}`, v);
    } else if (Array.isArray(v)) {
      v.forEach(walk);
    } else if (typeof v === "object") {
      Object.values(v as Record<string, unknown>).forEach(walk);
    }
  }
  rows.forEach(walk);
  return { nodes, edges };
}

// ── Remaining relationships query builder ────────────────────────────────────

// ── Query exclusion injection ─────────────────────────────────────────────────
// Excludes a node from the query: a WHERE NOT on the MATCH clause binding the variable matching
// `label` in the query (see placeExclusion). Uses `n.<pkCol> IN [<pkValue>]` when a PK is available,
// falling back to `id(n) IN [<nodeId>]` otherwise.
// Returns null if the label/variable can't be found.
export function injectExclusion(
  query: string,
  tableLabel: string,
  nodeId: string,
  pkCol: string | null,
  pkValue: unknown,
  relationships?: Relationship[],
): string | null {
  const escapedLabel = tableLabel.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  // Try named variable first: (varName:...Label...)
  const namedRe = new RegExp(`\\(([a-zA-Z_][a-zA-Z0-9_]*):[^)]*${escapedLabel}[^)]*\\)`, "i");
  let varName: string;
  let workingQuery = query;

  const namedMatch = workingQuery.match(namedRe);
  if (namedMatch) {
    varName = namedMatch[1];
  } else {
    // Anonymous node: (:...Label...) — inject a variable
    const anonRe = new RegExp(`\\(:[^)]*${escapedLabel}[^)]*\\)`, "i");
    const anonMatch = workingQuery.match(anonRe);
    if (anonMatch) {
      varName = "_excl";
      workingQuery = workingQuery.replace(anonMatch[0], anonMatch[0].replace("(:", `(${varName}:`));
    } else {
      // Untyped variable (e.g. `(a)` with no label). Use relationship type mapping to infer.
      if (!relationships?.length) return null;
      // Build relType → {sourceTable, targetTable} map from registered relationships
      const relMap = new Map<string, { src: string; tgt: string }>();
      for (const rel of relationships) {
        const key = rel.computedCypherAlias ?? rel.alias;
        if (key)
          relMap.set(key.toUpperCase(), { src: rel.sourceTableName, tgt: rel.targetTableName });
      }
      // Parse all (src)-[r:TYPE]->(tgt) and (src)<-[r:TYPE]-(tgt) patterns
      const relPatternRe =
        /\((\w*)\)\s*(?:<-\[(?:\w*):(\w+)\]-|-\[(?:\w*):(\w+)\]-?>)\s*\((\w*)\)/gi;
      let found: { varN: string; newQuery: string } | null = null;
      let m: RegExpExecArray | null;
      while ((m = relPatternRe.exec(workingQuery)) !== null) {
        const [, srcVar, revType, fwdType, tgtVar] = m;
        const relType = (revType ?? fwdType).toUpperCase();
        const mapping = relMap.get(relType);
        if (!mapping) continue;
        // Check if tableLabel matches source or target table name
        const srcMatches = mapping.src.toLowerCase() === tableLabel.toLowerCase();
        const tgtMatches = mapping.tgt.toLowerCase() === tableLabel.toLowerCase();
        if (!srcMatches && !tgtMatches) continue;
        const chosenVar = srcMatches ? srcVar : tgtVar;
        // chosenVar may be "" (anonymous `()`) — generate a fresh variable name in that case
        const assignedVar = chosenVar || "_excl";
        // Build the replacement token: `(assignedVar:Label)` replacing `(chosenVar)` in the full match
        const fullText = m[0];
        const oldToken = `(${chosenVar})`; // e.g. "(a)" or "()"
        const newToken = `(${assignedVar}:${tableLabel})`;
        // Replace only the correct occurrence: src = first, tgt = last
        let patchedFull: string;
        if (srcMatches) {
          patchedFull = fullText.replace(oldToken, newToken);
        } else {
          const lastIdx = fullText.lastIndexOf(oldToken);
          if (lastIdx === -1) continue;
          patchedFull =
            fullText.slice(0, lastIdx) + newToken + fullText.slice(lastIdx + oldToken.length);
        }
        if (patchedFull === fullText) continue;
        const patched =
          workingQuery.slice(0, m.index) +
          patchedFull +
          workingQuery.slice(m.index! + fullText.length);
        found = { varN: assignedVar, newQuery: patched };
        break;
      }
      if (!found) {
        // Last resort: bare variable in MATCH with no label — use id() predicate.
        // Matches patterns like `(n)` or `(a)` that have no colon/type annotation.
        const bareRe = /\(([a-zA-Z_][a-zA-Z0-9_]*)\s*\)/g;
        const matchSection = workingQuery.slice(0, workingQuery.search(/\bRETURN\b/i));
        let bareVar: string | null = null;
        let bm: RegExpExecArray | null;
        while ((bm = bareRe.exec(matchSection)) !== null) {
          const candidate = bm[1];
          if (
            ![
              "WHERE",
              "WITH",
              "MATCH",
              "OPTIONAL",
              "RETURN",
              "ORDER",
              "LIMIT",
              "SKIP",
              "NOT",
              "AND",
              "OR",
            ].includes(candidate.toUpperCase())
          ) {
            bareVar = candidate;
            break;
          }
        }
        if (!bareVar) return null;
        varName = bareVar;
        // Force id() usage — bare variable has no label so pk-based filter could match wrong table
        pkCol = null;
      } else {
        varName = found.varN;
        workingQuery = found.newQuery;
      }
    }
  }

  const usePk = pkCol !== null && pkValue !== undefined && pkValue !== null;
  const valLit = usePk
    ? isNaN(Number(pkValue))
      ? `'${String(pkValue).replace(/'/g, "\\'")}'`
      : String(pkValue)
    : isNaN(Number(nodeId))
      ? `'${nodeId.replace(/'/g, "\\'")}'`
      : nodeId;
  return placeExclusion(
    workingQuery,
    varName,
    usePk ? `${varName}.${pkCol}` : `id(${varName})`,
    valLit,
  );
}

// Clause keywords that end a MATCH clause (and its WHERE) at the top nesting level.
const CLAUSE_START_RE =
  /\b(OPTIONAL\s+MATCH|MATCH|WITH|RETURN|UNWIND|CALL|UNION|CREATE|MERGE|SET|DELETE|DETACH|REMOVE|FOREACH|ORDER\s+BY|SKIP|LIMIT)\b/iy;

/** The start offsets and keywords of the query's top-level clauses, skipping string literals and
 *  anything nested in (), [] or {} (an EXISTS { MATCH ... } subquery is not a clause of its own). */
function topLevelClauses(query: string): { start: number; keyword: string }[] {
  const out: { start: number; keyword: string }[] = [];
  let depth = 0;
  for (let i = 0; i < query.length; i++) {
    const ch = query[i];
    if (ch === "'" || ch === '"' || ch === "`") {
      i++;
      while (i < query.length && query[i] !== ch) {
        if (query[i] === "\\") i++;
        i++;
      }
      continue;
    }
    if (ch === "(" || ch === "[" || ch === "{") depth++;
    else if (ch === ")" || ch === "]" || ch === "}") depth--;
    else if (depth === 0 && /[A-Za-z]/.test(ch) && (i === 0 || !/\w/.test(query[i - 1]))) {
      CLAUSE_START_RE.lastIndex = i;
      const m = CLAUSE_START_RE.exec(query);
      if (m) {
        out.push({ start: i, keyword: m[1].replace(/\s+/g, " ").toUpperCase() });
        i += m[0].length - 1;
      }
    }
  }
  return out;
}

/** The items of a Cypher list literal's body (numbers and single-quoted strings), as written. */
function listItems(body: string): string[] {
  const items: string[] = [];
  const itemRe = /\s*('(?:[^'\\]|\\.)*'|[^,'\s]+)\s*(?:,|$)/gy;
  let m: RegExpExecArray | null;
  while (itemRe.lastIndex < body.length && (m = itemRe.exec(body)) !== null) items.push(m[1]);
  return items;
}

/** Puts `NOT <target> IN [<valLit>]` on the MATCH clause that first binds `varName`, so it filters
 *  what Cypher binds there: a MATCH-bound node's rows are dropped, and an OPTIONAL MATCH-bound node
 *  is unbound (its row kept with the variable null). A WHERE before RETURN would belong to the last
 *  OPTIONAL MATCH and constrain only that one. An exclusion of the same target already on that
 *  clause has the value added to its IN list once. Returns null when no MATCH clause binds it. */
function placeExclusion(
  query: string,
  varName: string,
  target: string,
  valLit: string,
): string | null {
  const clauses = topLevelClauses(query);
  const bindsRe = new RegExp(`\\(\\s*${varName}\\s*[:){\\s]`);
  const idx = clauses.findIndex((c, k) => {
    if (c.keyword !== "MATCH" && c.keyword !== "OPTIONAL MATCH") return false;
    const end = k + 1 < clauses.length ? clauses[k + 1].start : query.length;
    return bindsRe.test(query.slice(c.start, end));
  });
  if (idx === -1) return null;
  const start = clauses[idx].start;
  const end = idx + 1 < clauses.length ? clauses[idx + 1].start : query.length;
  const clause = query.slice(start, end).trimEnd();
  const tail = query.slice(start + clause.length);

  const escTarget = target.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const existingRe = new RegExp(`(\\bNOT\\s+${escTarget}\\s+IN\\s+\\[)([^\\]]*)\\]`, "i");
  const existing = clause.match(existingRe);
  let newClause: string;
  if (existing) {
    const items = [...new Set([...listItems(existing[2]), valLit])];
    newClause = clause.replace(existingRe, (_m, head: string) => `${head}${items.join(", ")}]`);
  } else {
    const exclusion = `NOT ${target} IN [${valLit}]`;
    const whereAt = clause.search(/\bWHERE\b/i);
    if (whereAt === -1) {
      newClause = `${clause}\nWHERE ${exclusion}`;
    } else {
      const cond = clause.slice(whereAt + "WHERE".length).trim();
      // AND binds tighter than OR/XOR: a condition with either is parenthesised so the
      // exclusion applies to all of it.
      const kept = /\b(OR|XOR)\b/i.test(cond) ? `(${cond})` : cond;
      newClause = `${clause.slice(0, whereAt)}WHERE ${kept}\nAND ${exclusion}`;
    }
  }
  return query.slice(0, start) + newClause + tail;
}

// ── Graph stats ───────────────────────────────────────────────────────────────
export interface GraphStats {
  inDegree: number;
  outDegree: number;
  degree: number;
  degreeCentrality: number;
  /** The connected component the node is in; none for one the frame did not return. */
  componentNo?: number;
  schema_L1?: string;
  schema_L2?: string;
  schema_L3?: string;
}

// ── Frame data ────────────────────────────────────────────────────────────────
/** The Graph page's view controls a navigation may set alongside its query (Polly's navigate,
 *  an in-app link): the attribute nodes are grouped by (null: none), whether every group starts
 *  collapsed, the layout, and the most nodes a frame draws. */
export interface GraphView {
  groupBy?: string | null;
  collapseGroups?: boolean;
  layout?: "force" | "hierarchy";
  maxNodes?: number;
}

/** A frame's part of a requested view, applied once per ``seq``. */
export type FrameView = Omit<GraphView, "maxNodes"> & { seq: number };

/** The form a SPARQL answer came in, which its export is written as: a graph is RDF, rows and a
 * boolean SPARQL results. */
export type SparqlForm = "graph" | "rows" | "boolean";

export interface FrameData {
  id: string;
  query: string;
  /** "stopped": the viewer stopped its request before an answer came; nothing it held is shown. */
  status: "loading" | "done" | "error" | "stopped";
  nodes: Map<string, GNode>;
  edges: Map<string, GEdge>;
  rows: Record<string, unknown>[];
  columns: string[];
  error?: string;
  /** Each access violation the server named for a refused statement, listed under ``error``. */
  violations?: string[];
  /** The result was over the large-result threshold and was delivered to a file instead of
   *  rows (REQ-1224): the frame says so, with the row count and the link, never zero rows. */
  redirect?: ResultRedirect;
  /** The result has more nodes than the max-nodes setting (or the row limit) let the frame draw:
   *  the first ones are drawn, and the canvas says there are more. */
  truncated?: boolean;
  elapsed?: number;
  queryStats?: unknown;
  pinned?: boolean;
  /** A query holding several statements: each one's result, in order. The frame's own result
   *  fields are the one chosen (statementIndex); its query is the whole text. */
  statements?: FrameStatement[];
  statementIndex?: number;
  /** A SPARQL answer's form (REQ-2135), which its export is written as. */
  sparqlForm?: SparqlForm;
  /** A CONSTRUCT's triples, which the frame draws with its literals as properties or as nodes. */
  sparqlTriples?: Triple[];
  /** A SELECT whose rows hold triples, and can be drawn as a graph. */
  sparqlPairing?: SelectPairing;
  /** What expanding or dragging a node merged into the frame, by the resource each was asked of.
   *  Kept apart from the answer, so an expansion can be taken back. */
  sparqlExpansions?: Record<string, Triple[]>;
  /** What was asked of a resource by selecting its node, or by captioning or sizing its class by a
   *  property (a DESCRIBE), by the resource: its literal triples, which the drawn node holds as
   *  properties, or the error the request was refused with. Never a node or an edge of its own. */
  sparqlDescribed?: Record<string, SparqlDescribed>;
  /** What the last merge said: why it was refused, or the resource it found nothing more of. */
  sparqlMerge?: { error?: string; nothingMore?: string };
  /** The query on screen is a drop's edit of the one before (REQ-2135): a drawing stays a drawing. */
  dropped?: boolean;
  /** What the last drop said: why it changed nothing, or what it left out. */
  dropNotices?: DropNotice[];
  /** The LIMIT the last drop gave a SPARQL query, which a result that reaches it was cut at. */
  dropLimit?: number;
}

/** What a drop says on its frame: a message of the catalog and its values. */
export interface DropNotice {
  key: string;
  values?: Record<string, string | number>;
}

/** What a DESCRIBE of a selected node answered: the triples whose object is a literal, or why not. */
export type SparqlDescribed = { literals: Triple[] } | { error: string };

/** One statement's result, of a frame whose query holds several. */
export type FrameStatement = Pick<
  FrameData,
  | "query"
  | "nodes"
  | "edges"
  | "rows"
  | "columns"
  | "error"
  | "violations"
  | "redirect"
  | "truncated"
  | "queryStats"
  | "sparqlForm"
  | "sparqlTriples"
  | "sparqlPairing"
> & { status: "done" | "error" };

// The injected degree metrics and component number are surfaced in the GRAPH STATS section — hide them from PROPERTIES so
// they don't appear twice (degreeCentrality was the visible duplicate).
export const INJECTED_PROPS = new Set([
  "l1Cluster",
  "l2Cluster",
  "l3Cluster",
  "scl1",
  "scl2",
  "scl3",
  "degIn",
  "degOut",
  "degTotal",
  "degreeCentrality",
  "componentNo",
]);
