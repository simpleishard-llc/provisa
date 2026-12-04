// Copyright (c) 2026 Kenneth Stott
// Canary: 59b4ba25-2299-4520-b805-8af36512b12c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ListedTable } from "../../types/admin";

export type SampleMode = "first" | "last" | "random";

/** Wrap a user's SQL for the SQL/Modeling preview's "sample size" cap (REQ-1730).
 *
 * "first" means "run my query, capped at N rows" — this must NOT wrap in a subquery:
 * `SELECT * FROM (<inner with its own ORDER BY>) _sample LIMIT n` gives standard SQL no ordering
 * guarantee at all once the derived table's ORDER BY is consumed by an enclosing query with none
 * of its own. Verified directly against Trino (bypassing this app) that it sorts correctly when
 * ORDER BY isn't trapped inside an unordered derived table — the redis connector's plan shape was
 * simply the first one observed NOT to coincidentally preserve the inner order, returning rows in
 * scan order instead of what the user's query asked for. Appending LIMIT straight onto the query
 * keeps whatever ordering (or lack of one) it already specifies — exactly what "first N rows"
 * means. "last"/"random" genuinely override the row order (DESC by column 1 / random) and still
 * need the wrap for that. */
/** A statement's own trailing LIMIT, a literal or a bound parameter (`$1`, `?`, `:name`), with an
 * optional OFFSET and trailing semicolon. A parameterized LIMIT is the statement's own as much as a
 * literal one, so appending a second LIMIT to it is invalid SQL. */
export const TRAILING_LIMIT =
  /\bLIMIT\s+(?:\d+|\$\d+|\?|:\w+)(?:\s+OFFSET\s+(?:\d+|\$\d+|\?|:\w+))?\s*;?\s*$/i;

/** Whether the statement ends in its own LIMIT, so the sample-size controls do not apply to it. */
export function statementHasOwnLimit(sql: string): boolean {
  return TRAILING_LIMIT.test(sql.trim());
}

export function wrapSampledSql(inner: string, sampleMode: SampleMode, sampleSize: number): string {
  // A statement with its own LIMIT is run as written, whatever the sample mode: its LIMIT is the
  // row count the user chose, and the sample controls are hidden for it (statementHasOwnLimit).
  // The server's governed ceiling (REQ-005/263) still bounds it if it's larger than allowed.
  if (statementHasOwnLimit(inner)) return inner;
  if (sampleMode === "first") return `${inner}\nLIMIT ${sampleSize}`;
  return sampleMode === "last"
    ? `SELECT * FROM (\n${inner}\n) _sample ORDER BY 1 DESC LIMIT ${sampleSize}`
    : `SELECT * FROM (\n${inner}\n) _sample ORDER BY random() LIMIT ${sampleSize}`;
}

/** Add `table_col` aliases to any SELECT column whose bare name conflicts with another. */
export function autoAliasConflicts(sql: string): string {
  // Isolate SELECT item list (between SELECT and the first FROM not inside parens)
  const selectRe = /\bSELECT\s+([\s\S]+?)\s+FROM\b/i;
  const m = sql.match(selectRe);
  if (!m) return sql;
  const colList = m[1];

  // Split items by top-level commas
  const items: string[] = [];
  let depth = 0,
    cur = "";
  for (const ch of colList) {
    if (ch === "(") depth++;
    else if (ch === ")") depth--;
    else if (ch === "," && depth === 0) {
      items.push(cur.trim());
      cur = "";
      continue;
    }
    cur += ch;
  }
  if (cur.trim()) items.push(cur.trim());

  // Extract bare column name from patterns like: tbl."col", tbl.col, "tbl"."col", "tbl".col
  // Ignore items that already have an alias (contain AS or a second word after the ref).
  const colRef = /^"?(\w+)"?\."?(\w+)"?\s*$/i;
  const parsed = items.map((item) => {
    const alreadyAliased = /\bas\s+\w+/i.test(item) || /^"?\w+"?\."?\w+"?\s+\w+\s*$/i.test(item);
    const match = item.trim().match(colRef);
    if (!match || alreadyAliased)
      return { item, colLower: null as string | null, tableAlias: null as string | null };
    return { item, colLower: match[2].toLowerCase(), tableAlias: match[1] };
  });

  // Count each bare column name
  const freq = new Map<string, number>();
  parsed.forEach(({ colLower }) => {
    if (colLower) freq.set(colLower, (freq.get(colLower) ?? 0) + 1);
  });

  // Rebuild, appending alias where needed
  const newItems = parsed.map(({ item, colLower, tableAlias }) => {
    if (!colLower || !tableAlias || (freq.get(colLower) ?? 0) <= 1) return item;
    const origCol = item.trim().match(/"?(\w+)"?\s*$/i)?.[1] ?? colLower;
    return `${item} ${tableAlias}_${origCol}`;
  });

  return sql.replace(selectRe, `SELECT ${newItems.join(", ")} FROM`);
}

// ── REQ-1322: semantic metric helpers ────────────────────────────────────────

/** Split registered tables into star-schema modeling groups for the schema browser. */
export function groupModelingTables(tables: ListedTable[]): {
  facts: ListedTable[];
  dimensions: ListedTable[];
} {
  return {
    facts: tables.filter((t) => t.modelingRole === "fact"),
    dimensions: tables.filter((t) => t.modelingRole === "dimension"),
  };
}

/**
 * Semantic-only SQL for a metric (REQ-1321: the server compiler is the single
 * generator — the UI never emits joins or aggregation for metrics).
 * Dimensions are `table.column` refs.
 */
export function buildSemanticMetricSql(metricName: string, dims: string[]): string {
  if (dims.length === 0) return `SELECT value FROM metrics.${metricName}`;
  const dimList = dims.join(", ");
  return `SELECT ${dimList}, value\nFROM metrics.${metricName}\nGROUP BY ${dimList}`;
}

/**
 * REQ-1318: recognize a pure semantic metric query (single SELECT over
 * `metrics.<name>`, no other FROM sources). Returns the metric name and the
 * selected dimensions, or null when the SQL is not a pure metric query.
 */
export function parseSemanticMetricQuery(
  sql: string,
): { metric: string; dimensions: string[] } | null {
  const trimmed = sql.trim().replace(/;+$/, "");
  const m = trimmed.match(
    /^SELECT\s+([\s\S]+?)\s+FROM\s+metrics\.(\w+)\s*(?:GROUP\s+BY\s+[\s\S]+)?$/i,
  );
  if (!m) return null;
  const dimensions = m[1]
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s && s.toLowerCase() !== "value");
  return { metric: m[2], dimensions };
}

/** The row count a statement's own trailing LIMIT cuts the result to, or null when it has none.
    A result holding exactly that many rows is probably cut, and its filters apply to those rows
    (REQ-1937). */
export function statementLimit(sql: string): number | null {
  const m = /\blimit\s+(\d+)(\s+offset\s+\d+)?\s*;?\s*$/i.exec(sql);
  return m ? Number(m[1]) : null;
}

/** The server's own words for "this answer was cut at a row limit" (compiler/row_limit.py):
    cut for certain, or filled to the limit with no way to check for more. */
const ROWS_CUT_CODES: ReadonlySet<string> = new Set([
  "statement.rows_cut",
  "statement.rows_cut_unchecked",
]);

/**
 * REQ-1937: whether the rows a grid holds are part of a longer answer, so a filter over them is
 * not a filter over the whole result. Two things say so: the server, when its row limit cut the
 * answer (it says it in the response); and the statement as SENT, when it carried a LIMIT — the
 * explorer's own sample size, or one the reader wrote — and the answer filled it.
 */
export function resultIsPartial(
  sentSql: string,
  rowCount: number,
  warnings: readonly { code: string }[] | undefined,
): boolean {
  if ((warnings ?? []).some((w) => ROWS_CUT_CODES.has(w.code))) return true;
  const limit = statementLimit(sentSql);
  return limit !== null && limit > 0 && rowCount >= limit;
}

/**
 * REQ-1519: how a statement is named in the Analyze picker: its first line that is not a comment
 * (the `-- provisa-params` lines and other leading comments belong to the statement but do not
 * name it). A statement is never comments alone: the split drops those.
 */
export function statementLabel(statement: string): string {
  let rest = statement;
  for (;;) {
    rest = rest.trimStart();
    if (rest.startsWith("--")) {
      const end = rest.indexOf("\n");
      rest = end < 0 ? "" : rest.slice(end + 1);
    } else if (rest.startsWith("/*")) {
      const end = rest.indexOf("*/");
      rest = end < 0 ? "" : rest.slice(end + 2);
    } else {
      break;
    }
  }
  const nl = rest.indexOf("\n");
  return (nl < 0 ? rest : rest.slice(0, nl)).trim();
}
