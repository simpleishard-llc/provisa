// Copyright (c) 2026 Kenneth Stott
// Canary: a0b5127c-32cf-4cd3-b482-bf031b495311
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (A SEARCH PAGE): the Search page's calls. A search is the command provisa.search_text,
// called in SQL through the one pipeline as the acting role, so its rows and their order are the
// command's own; the statement run is the one the page shows. What the page is told before it
// searches (a vector model set, anything tagged, the columns it may search) is the scope.

import { sqlString } from "../components/commands/commandQueries";
import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { ROLE_HEADER } from "../lib/actingRole";
import { quoteIdent } from "../naming";
import { runSql } from "./admin";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A column search_text searches for the reader, by the names its rows show it by. */
export interface SearchColumn {
  tableId: number;
  domainId: string;
  domain: string;
  table: string;
  column: string;
  physicalColumn: string;
  /** The key columns a result's rowKey is made of, in order. */
  key: string[];
  /** For a library sections table, the columns naming a result's section; null for any other
   *  table, and where the reader does not read the document's id. */
  section: { document: string; heading: string | null; page: string | null } | null;
}

export interface SearchScope {
  vectorModel: boolean;
  tagged: boolean;
  columns: SearchColumn[];
}

/** The scope of `role`, the acting roles' header value. */
export async function fetchSearchScope(role: string): Promise<SearchScope> {
  const resp = await fetch(`${API_BASE}/admin/context/search`, {
    headers: { [ROLE_HEADER]: role },
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("fetchSearchScope", resp.status)));
  }
  return resp.json() as Promise<SearchScope>;
}

/** What a text mentions: an entity's row (`text:entity:<name>`, keyed by its hub key), a glossary
 *  term (`text:term`, by its id) or a registered name (`text:schema`). */
export interface SearchMention {
  entity: string;
  key: string;
  name: string;
}

export interface SearchHit {
  /** The result's identity, as the address names it. */
  id: string;
  domain: string;
  table: string;
  column: string;
  rowKey: string;
  snippet: string;
  byMeaning: boolean;
  mentions: SearchMention[];
}

export interface NotSearched {
  domain: string;
  table: string;
  column: string;
  reason: string;
}

export interface SearchAnswer {
  hits: SearchHit[];
  notSearched: NotSearched[];
}

/** The results a search asks for. */
export const SEARCH_RESULTS = 20;

/** The search's statement: `domains` and `tables` (`domain.table`) by SQL name, none being every. */
export function searchTextSql(
  question: string,
  domains: readonly string[],
  tables: readonly string[],
): string {
  const args = [
    sqlString(question),
    String(SEARCH_RESULTS),
    sqlString(domains.join(",")),
    sqlString(tables.join(",")),
  ];
  return `select * from provisa.search_text(${args.join(", ")})`;
}

/** The rows of a search statement: its results in the command's order, and what it could not
 *  search. Throws the server's refusal. */
export async function runSearch(sql: string, role: string): Promise<SearchAnswer> {
  const { rows, error } = await runSql(sql, role);
  if (error !== undefined) throw new Error(error);
  const answer: SearchAnswer = { hits: [], notSearched: [] };
  for (const r of rows) {
    const place = { domain: String(r.domain), table: String(r.table), column: String(r.column) };
    if (r.not_searched !== null) {
      answer.notSearched.push({ ...place, reason: String(r.not_searched) });
      continue;
    }
    const rowKey = String(r.row_key);
    answer.hits.push({
      ...place,
      id: JSON.stringify([place.domain, place.table, place.column, rowKey]),
      rowKey,
      snippet: String(r.snippet),
      byMeaning: String(r.ranked_by).split("+").includes("meaning"),
      mentions: JSON.parse(String(r.mentions)) as SearchMention[],
    });
  }
  return answer;
}

/** The statement reading `columns` (all of them for none) of the row a result is of, by its key. */
function rowSql(column: SearchColumn, rowKey: string, columns: readonly string[]): string {
  // The server's row_key: one key column's text, or several columns' texts as a JSON array.
  const values = column.key.length === 1 ? [rowKey] : (JSON.parse(rowKey) as string[]);
  const where = column.key.map(
    (name, i) => `cast(${quoteIdent(name)} as text) = ${sqlString(values[i])}`,
  );
  const read = columns.length === 0 ? "*" : columns.map(quoteIdent).join(", ");
  return `select ${read} from ${quoteIdent(column.domain)}.${quoteIdent(column.table)} where ${where.join(" and ")}`;
}

async function oneRow(sql: string, role: string): Promise<Record<string, unknown> | null> {
  const { rows, error } = await runSql(sql, role);
  if (error !== undefined) throw new Error(error);
  return rows.length === 0 ? null : rows[0];
}

/** A result's row as the acting role reads it; null where it reads it no longer. */
export const readHitRow = (column: SearchColumn, rowKey: string, role: string) =>
  oneRow(rowSql(column, rowKey, []), role);

/** The library section a result is of; null where the role reads it no longer. */
export async function readHitSection(
  column: SearchColumn,
  section: NonNullable<SearchColumn["section"]>,
  rowKey: string,
  role: string,
): Promise<{ document: string; heading: string | null; page: number | null } | null> {
  const names = [section.document, section.heading, section.page].filter((n) => n !== null);
  const row = await oneRow(rowSql(column, rowKey, names), role);
  if (row === null) return null;
  const value = (name: string | null) => (name === null ? null : row[name]);
  const heading = value(section.heading);
  const page = value(section.page);
  return {
    document: String(row[section.document]),
    heading: heading === null ? null : String(heading),
    page: page === null ? null : Number(page),
  };
}

/** The words of `question` a keyword search looks for: those of three letters and more, as
 *  provisa/vector/text_search.py reads them. */
export function keywordsOf(question: string): string[] {
  const words = question.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? [];
  return [...new Set(words.filter((w) => [...w].length >= 3))];
}

/** The server's reasons a column is not searched (provisa/vector/text_runtime.py), as the page's
 *  own words. test_mcp_search_text.py fails a reason missing here. */
export const NOT_SEARCHED_REASONS: Readonly<Record<string, string>> = {
  "the table declares no key, so its rows cannot be read back by key": "searchPage.reason.keyless",
  "your role does not read the table's key plainly, so its rows cannot be read back":
    "searchPage.reason.keyUnreadable",
  "your role reads this column masked: it is not ranked by meaning and takes no condition":
    "searchPage.reason.masked",
};
