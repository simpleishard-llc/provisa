// Copyright (c) 2026 Kenneth Stott
// Canary: 8d41e6b2-0a7f-4c39-91d5-e2b6f3a8c057
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465 (A FILTER IS A PAGE VALUE): the values a page's filters set, as the server reads them
// (provisa/agents/contract.py, page_values; provisa/agents/widgets.py, opening_values).

import type {
  AgentBlock,
  AgentValue,
  AgentWidget,
  WidgetParameter,
  WidgetRows,
  WidgetSource,
} from "../../api/agents";
import type { ChatMsg, ResultsVersion } from "../../hooks/useMcpChat";
import type { ChartShape } from "../../pages/nl/answer";
import type { GridSort } from "../../pages/sql/sortGroup";

export type PageValues = Record<string, AgentValue>;

/** How a reader ordered a table of the columns `of`. */
export interface TableChoice {
  of: string;
  sorts: GridSort[];
  groupBy: string[];
}

/** How a reader looks at a chart: the view chosen for its columns, what the bars are of, and the
 *  order of its table, absent until they sort or group it. */
export interface ChartChoice {
  view: { of: string; as: "chart" | "table" } | null;
  shape: ChartShape | null;
  table?: TableChoice;
}

/** The reader's choices of a page's charts, by place in its layout; a page that keeps none of them
 *  has null. */
export interface ChartChoices {
  held: Record<string, ChartChoice>;
  choose: (at: string, choice: ChartChoice) => void;
}

/** What a chart drawn by `block` opens as, and who is told of a choice. */
export function chartKept(
  of: { page: { layout: AgentBlock[] }; charts: ChartChoices | null },
  block: AgentBlock,
): { kept?: ChartChoice; onChoose?: (choice: ChartChoice) => void } {
  const { charts } = of;
  if (charts === null) return {};
  const at = String(of.page.layout.indexOf(block));
  return { kept: charts.held[at], onChoose: (choice) => charts.choose(at, choice) };
}

/** The same for a table drawn by `block`. */
export function tableKept(
  of: { page: { layout: AgentBlock[] }; charts: ChartChoices | null },
  block: AgentBlock,
): { kept?: TableChoice; onChoose?: (table: TableChoice) => void } {
  const { kept, onChoose } = chartKept(of, block);
  return {
    kept: kept?.table,
    onChoose: onChoose && ((table) => onChoose({ view: null, shape: null, table })),
  };
}

export interface PageFilter {
  name: string;
  label: string;
  type: "text" | "number" | "date" | "choice";
  options: string[];
  default: AgentValue;
}

/** The filters of a page as the server writes them: every parameter of the widget is there. */
export function filtersOf(layout: AgentBlock[]): PageFilter[] {
  return layout
    .filter((b) => b.widget === "filter")
    .map((b) => b.parameters as unknown as PageFilter);
}

/** The page values a page opens with: each filter's default, null for one with none. */
export function openingValues(layout: AgentBlock[]): PageValues {
  return Object.fromEntries(filtersOf(layout).map((f) => [f.name, f.default]));
}

export function sameValues(a: PageValues, b: PageValues): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** The source a block draws, or opens on where it draws a result too; null for one with none. */
export function sourceOf(block: AgentBlock): WidgetSource | null {
  return (block.parameters.source as WidgetSource | null | undefined) ?? null;
}

/** The source `block` draws now: what it opens on, until the results shown hold the result it is.
 *  Null for one that draws a result. */
export function sourceDrawn(
  block: AgentBlock,
  version: ResultsVersion | null,
): WidgetSource | null {
  const { result } = block.parameters;
  return typeof result === "string" && version !== null && result in version.results
    ? null
    : sourceOf(block);
}

/** Whether a page opens drawn from its own data: it holds a widget with a source of its own, or a
 *  filter that sets what such a widget reads. Reset returns such a page to how it opened. */
export const opensDrawn = (layout: AgentBlock[]): boolean =>
  layout.some((b) => sourceOf(b) !== null || b.widget === "filter");

/** `given` page values over the page's opening ones, keeping only those the page still sets: results
 *  kept from before a filter was taken out or renamed name a value the page no longer has. */
export function keptValues(opening: PageValues, given: PageValues | undefined): PageValues {
  if (given === undefined) return opening;
  const kept = Object.entries(given).filter(([name]) => name in opening);
  return { ...opening, ...Object.fromEntries(kept) };
}

/** The page values a query kept in a block binds (provisa/agents/widgets.py, bound_values): each
 *  always has one. */
export function boundValues(layout: AgentBlock[]): Set<string> {
  return new Set(
    layout.flatMap((b) => {
      const source = sourceOf(b);
      return source !== null && source.kind === "query" ? source.values : [];
    }),
  );
}

/** A query an answer of the conversation read: of a result of the agent's contract it made, or,
 *  for SQL it ran that made none, null. */
export interface AnswerQuery {
  result: string | null;
  sql: string;
}

/** The queries an answer read, each once. Only SQL is offered: a data widget keeps a query that
 *  reads. */
export function answerQueries(message: ChatMsg): AnswerQuery[] {
  const results = message.version === undefined ? [] : Object.entries(message.version.results);
  const made = results.flatMap(([result, r]) =>
    r.type === "rows" && r.made_by?.statement ? [{ result, sql: r.made_by.statement }] : [],
  );
  const shown = new Set(made.map((q) => q.sql));
  const ran = (message.tools === undefined ? [] : message.tools).flatMap((tool) => {
    const sql = (tool.input as { sql?: unknown } | undefined)?.sql;
    return tool.name === "run_sql" && !tool.error && typeof sql === "string" && !shown.has(sql)
      ? [sql]
      : [];
  });
  return [...made, ...[...new Set(ran)].map((sql) => ({ result: null, sql }))];
}

/** The types of parameter the data widgets brought (REQ-2465), which their own fields draw. */
export const DATA_PARAMETERS: ReadonlySet<WidgetParameter["type"]> = new Set([
  "source",
  "filters",
  "list",
  "typed",
  "value",
]);

/** `block` with its parameter `name` set to `value`. A data widget draws a result or a source of
 *  its own: choosing one leaves the other. */
export function withParameter(
  block: AgentBlock,
  widget: AgentWidget,
  name: string,
  value: unknown,
): AgentBlock {
  const others = widget.drawn_from.filter((n) => n !== name && value !== null);
  const kept = Object.entries(block.parameters).filter(([n]) => !others.includes(n));
  return { ...block, parameters: { ...Object.fromEntries(kept), [name]: value } };
}

/** What a page that is only shown (the live view beside the agent's form) gives its data widgets:
 *  its opening values, and no read, so that each says what it reads and reads nothing. */
export function shownOnly(layout: AgentBlock[]): {
  values: PageValues;
  onValue: (name: string, value: AgentValue) => void;
  readRows: ((at: number, values: PageValues) => Promise<WidgetRows>) | null;
} {
  return { values: openingValues(layout), onValue: () => {}, readRows: null };
}
