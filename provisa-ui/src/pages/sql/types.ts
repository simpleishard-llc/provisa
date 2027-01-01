// Copyright (c) 2026 Kenneth Stott
// Canary: 8afe94eb-e9ec-42fe-bfc1-99ac778fb06b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Metric, ListedTable } from "../../types/admin";

import type { MaskEntry } from "../../lib/masks";
import type { StatementResult } from "./statementResults";
import type { ResultRedirect } from "../../types/resultRedirect";
import type { ScreenSample } from "../../mcp/screenState";

export type ResultTab = "results" | "profile" | "errors" | "history" | "stats" | "analyze";
export type TopTab = "sql" | "canvas";

export interface HistoryEntry {
  sql: string;
  role: string;
  executedAt: number;
  durationMs: number;
  rowCount: number;
  error: string;
}

// REQ-1322: a metric dropped on the canvas.
export interface CanvasMetric {
  name: string;
  x: number;
  y: number;
}
export interface JoinCanvasProps {
  tables: ListedTable[];
  metrics: Metric[];
  /** REQ-2429: the statement the Canvas shows; each Canvas edit writes it back. */
  sql: string;
  onSqlChange: (sql: string) => void;
  /** REQ-2506: the domains selected in the navbar, or null when they narrow nothing. */
  domains: ReadonlySet<string> | null;
  /** Whether the Canvas is on screen: it reads the statement only then. */
  active: boolean;
}
export const HISTORY_KEY = "sql_modeling_history";
export const HISTORY_MAX = 50;
export const SQL_QUERY_KEY = "provisa.sql.query"; // legacy single-doc key (migration source)
export const NL_PROMPT_KEY = "provisa.sql.nl_prompt"; // legacy single-doc key (migration source)
export const TABS_KEY = "provisa.sql.tabs";
export const tabSqlKey = (id: string) => `provisa.sql.tab.${id}`;
export const tabNlKey = (id: string) => `provisa.sql.tab.${id}.nl`;
export const tabResultsKey = (id: string) => `provisa.sql.tab.${id}.results`;

export const PAGE_SIZE = 100;
/** REQ-1438: the page sizes offered in the grid pager. */
export const PAGE_SIZES = [25, 50, 100, 250, 500, 1000];
export const COL_MAX = 280;
export const COL_MIN = 60;
export const CHAR_PX = 7.5;
export const DOMAIN_PAGE_SIZE = 30;

export interface SqlResults {
  columns: string[];
  rows: Record<string, unknown>[];
  error: string;
  /** REQ-1937: the rows are part of a longer answer (cut at a row limit). */
  partial?: boolean;
  /** REQ-2430: the rows are the run's sample of a longer answer. */
  sample?: ScreenSample | null;
  /** A batch's results, one per statement; the fields above are the one shown. */
  statements?: StatementResult[];
  statementIndex?: number;
}

export interface SqlTab {
  id: string;
  title: string;
  sqlText: string;
  nlText: string;
  resultColumns: string[];
  resultRows: Record<string, unknown>[];
  /** REQ-1937: the rows held are part of a longer answer; absent on a tab that has not run. */
  resultPartial?: boolean;
  /** REQ-2430: the rows held are the run's sample; absent on a tab that has not run. */
  resultSample?: ScreenSample | null;
  resultError: string;
  /** REQ-1937: the columns' SQL types from the tab's last run; absent on a tab restored from storage. */
  resultColumnTypes?: Record<string, string | null>;
  /** The tab's last run's result landed in the results store (not kept: a run tells it). */
  resultRedirect?: ResultRedirect | null;
  execMs: number | null;
  /** A batch's results, one per statement; the result* fields are the one shown. */
  statements?: StatementResult[];
  statementIndex?: number;
  detached?: boolean; // REQ-1322: one-way detach from metric semantics → free-hand SQL
}

export interface ViewColumnConfig {
  name: string;
  alias: string;
  description: string;
  scope: "own-domain" | "domain" | "listed" | "public";
  visibleTo: string[];
  masks: MaskEntry[];
}

export interface ColumnProfile {
  col: string;
  nullCount: number;
  blankCount: number;
  distinctCount: number;
  constantValue: unknown | undefined;
  min: number | string | null;
  max: number | string | null;
  mean: number | null;
  topValues: { value: string; count: number }[];
}
