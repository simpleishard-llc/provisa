// Copyright (c) 2026 Kenneth Stott
// Canary: dbfd5836-7d0e-461b-9f95-6a24c9373134
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427: what the Ask your data page makes of a question's branches: the answer it shows first,
// whether that answer is a chart, and each language's state on its tab.

import type { NlHowAnswered } from "../../api/admin";
import { toPascal } from "../../naming";

export const TARGETS = ["sql", "graphql", "cypher", "grpc", "jsonapi", "openapi"] as const;
export type Target = (typeof TARGETS)[number];

/** Each language's name, as its tab and its commands say it. */
export const TARGET_LABELS: Record<Target, string> = {
  sql: "SQL",
  graphql: "GraphQL",
  cypher: "Cypher",
  grpc: "gRPC",
  jsonapi: "JSON:API",
  openapi: "OpenAPI",
};

export type BranchState = {
  query: string | null;
  result: unknown | null;
  error: string | null;
  loading: boolean;
  /** How long the query ran, the route it was answered by and how it was reached; absent on an answer kept from before
   *  they were recorded, null where the query did not run. */
  elapsed_ms?: number | null;
  route?: string | null;
  how?: NlHowAnswered | null;
};

export const EMPTY_BRANCH: BranchState = { query: null, result: null, error: null, loading: false };

/** The server's word for a language the question has no form in. */
export const NOT_APPLICABLE = "NOT_APPLICABLE";

export function everyBranch(state: BranchState): Record<Target, BranchState> {
  return {
    sql: state,
    graphql: state,
    cypher: state,
    grpc: state,
    jsonapi: state,
    openapi: state,
  };
}

export type TabState = "working" | "ready" | "unavailable";

export function tabState(branch: BranchState): TabState {
  if (branch.loading) return "working";
  return branch.query ? "ready" : "unavailable";
}

export interface Rows {
  columns: string[];
  rows: Record<string, unknown>[];
}

export interface RedirectHandle {
  redirect_url: string;
  row_count: number;
  expires_in?: number | null;
  content_type?: string | null;
}

export function rowsOf(result: unknown): Rows | null {
  const r = result as Partial<Rows> | null;
  return typeof r === "object" && r !== null && Array.isArray(r.rows) && Array.isArray(r.columns)
    ? (r as Rows)
    : null;
}

export function redirectOf(result: unknown): RedirectHandle | null {
  const r = result as { redirect?: RedirectHandle } | null;
  return typeof r === "object" && r !== null && r.redirect ? r.redirect : null;
}

export type Answer =
  | { state: "working" }
  | {
      state: "answered";
      /** The language that answered, whose editor the answer's query opens in. */
      target: Target;
      branch: BranchState;
      rows: Rows | null;
      redirect: RedirectHandle | null;
    }
  | { state: "none"; reason: string | null };

/** The languages whose result is a table of rows, in the order the answer is taken from them. */
const ANSWERING: readonly Target[] = ["sql", "cypher"];

/** The answer: SQL's result, or Cypher's once SQL has none. While the one to be asked first is
 *  still working there is no answer yet, so an answer shown is never replaced by another. */
export function answerOf(branches: Record<Target, BranchState>): Answer {
  for (const target of ANSWERING) {
    const branch = branches[target];
    if (branch.loading) return { state: "working" };
    const rows = rowsOf(branch.result);
    const redirect = redirectOf(branch.result);
    if (rows || redirect) return { state: "answered", target, branch, rows, redirect };
  }
  const reasons = ANSWERING.map((target) => branches[target].error);
  return { state: "none", reason: reasons.find((r) => r !== null && r !== NOT_APPLICABLE) ?? null };
}

export interface ChartShape {
  category: string;
  measure: string;
}

/** An exact decimal arrives as text ("5.60"), so a number is read from either form. */
const DECIMAL = /^-?\d+(\.\d+)?([eE][+-]?\d+)?$/;
const isNumber = (v: unknown) =>
  typeof v === "number" ? Number.isFinite(v) : typeof v === "string" && DECIMAL.test(v);

/** Whether a column's name ends in one of the words: `id`, `pet_id`, `p.id`, `Pet ID` and `petId`, never `paid`. */
const endsInWord = (...words: string[]) => {
  const either = (of: string[]) => of.join("|");
  const apart = new RegExp(`(^|[^a-z])(${either(words)})$`, "i");
  const camel = new RegExp(
    `[a-z](${either(words.flatMap((w) => [toPascal(w), w.toUpperCase()]))})$`,
  );
  return (column: string) => apart.test(column) || camel.test(column);
};
const isKeyName = endsInWord("id", "key");
const isNameName = endsInWord("name", "title");

/** The columns a chart of the answer can be drawn from, each list in the order it is offered. */
export interface ChartColumns {
  measures: string[];
  categories: string[];
}

/** The answer's columns a chart can use, or null where it has no numeric column but keys, or no
 *  other column to draw one against. Every measure is also a category. */
export function chartColumns({ columns, rows }: Rows): ChartColumns | null {
  const measureRank = new Map<string, number>();
  const categoryRank = new Map<string, number>();
  for (const c of columns) {
    const values = rows.map((r) => r[c]).filter((v) => v !== null && v !== undefined);
    if (values.some((v) => typeof v === "object")) continue;
    const key = isKeyName(c);
    const numeric = values.length > 0 && values.every(isNumber);
    // A yes/no flag can arrive as 0 and 1. So can a small count, so it comes after the other
    // numbers but is still offered.
    if (numeric)
      measureRank.set(c, key ? 2 : values.every((v) => [0, 1].includes(Number(v))) ? 1 : 0);
    const text = !numeric && values.length > 0 && values.every((v) => typeof v === "string");
    categoryRank.set(c, key ? 3 : !text ? 2 : isNameName(c) ? 0 : 1);
  }
  const ranked = (ranks: Map<string, number>) =>
    [...ranks].sort(([, a], [, b]) => a - b).map(([c]) => c);
  const drawable = [...measureRank.values()].some((rank) => rank < 2) && categoryRank.size > 1;
  return drawable ? { measures: ranked(measureRank), categories: ranked(categoryRank) } : null;
}

/** The chart shown until the reader changes it: the first measure by the first other column. */
export function chartShape({ measures: [measure], categories }: ChartColumns): ChartShape {
  return { measure, category: categories.find((c) => c !== measure) as string };
}

/** Whether the answer opens as its chart: one category column and one numeric column. */
export function opensAsChart(answer: Rows, { measures }: ChartColumns): boolean {
  return answer.columns.length === 2 && measures.length === 1;
}

/** The chart with another measure. Choosing the category's column swaps the two. */
export function withMeasure(shape: ChartShape, measure: string): ChartShape {
  return { measure, category: measure === shape.category ? shape.measure : shape.category };
}

/** The columns the category can be: each that leaves a measure to draw. */
export function categoryChoices({ measures, categories }: ChartColumns): string[] {
  return categories.filter((c) => measures.some((m) => m !== c));
}

/** The chart by another category. Choosing the measure's column swaps the two, or draws the first
 *  other measure where the category was not a number. */
export function withCategory(
  shape: ChartShape,
  category: string,
  { measures }: ChartColumns,
): ChartShape {
  if (category !== shape.measure) return { ...shape, category };
  const measure = measures.includes(shape.category)
    ? shape.category
    : (measures.find((m) => m !== category) as string);
  return { measure, category };
}

export interface Bar {
  /** Where the bar starts along the track and how long it is, in percent of it. */
  start: number;
  length: number;
}

/** Each value's bar on one scale that always holds zero; a missing value has none. */
export function barsOf(values: readonly unknown[]): (Bar | null)[] {
  const numbers = values.map((v) => (v === null || v === undefined ? null : Number(v)));
  const known = numbers.filter((n): n is number => n !== null);
  const low = Math.min(0, ...known);
  const span = Math.max(0, ...known) - low;
  return numbers.map((n) =>
    n === null
      ? null
      : span === 0
        ? { start: 0, length: 0 }
        : { start: ((Math.min(n, 0) - low) / span) * 100, length: (Math.abs(n) / span) * 100 },
  );
}

/** The rows shown from the start of a long result. */
export const TOP_LIMIT = 100;

/** Cypher/GraphQL group-by rows carry nested maps and lists (a `nodes` collection, a related
 *  entity map); String() renders those as "[object Object]", so they are serialized instead. */
export function formatCell(v: unknown): string {
  if (v === null || v === undefined) return "";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}
