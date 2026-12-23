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
// called as the acting role over SQL's HTTP transport and answered source by source as each
// finishes (SEARCH STREAMS BY DATABASE), so its rows are the command's own; the statement the page
// shows is the same call. What the page is told before it searches (a vector model set, anything
// tagged, the columns it may search) is the scope.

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
  /** A column the reader reads is tagged natural_language, the library's sections aside. */
  tagged: boolean;
  /** The reader reads a library document: a domain's sections table (REQ-2282, amended
   *  2026-12-17). */
  documents: boolean;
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
  /** search_text's score, which ranks the results of every source in one list. */
  score: number;
  byMeaning: boolean;
  mentions: SearchMention[];
  /** A library document's result: its document's title and its section's heading and page, as the
   *  reader reads them (REQ-2282, amended 2026-12-17); absent for any other result. */
  document?: HitDocument;
}

export interface HitDocument {
  title: string | null;
  heading: string | null;
  page: number | null;
}

export interface NotSearched {
  domain: string;
  table: string;
  column: string;
  reason: string;
}

/** A word of the question close to a name the reader may see (an entity's name or alias, a
 *  glossary term), which was searched for as that name too (REQ-2282, KEYWORD SEARCH). */
export interface Correction {
  typed: string;
  name: string;
}

export interface SearchAnswer {
  hits: SearchHit[];
  notSearched: NotSearched[];
  corrected: Correction[];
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

/** search_text's rows (provisa/vector/text_runtime.py ROW_COLUMNS) as results, in their order,
 *  the columns not searched, and the words corrected. */
export function answerOf(rows: readonly Record<string, unknown>[]): SearchAnswer {
  const answer: SearchAnswer = { hits: [], notSearched: [], corrected: [] };
  for (const r of rows) {
    if (r.typed !== null) {
      answer.corrected.push({ typed: String(r.typed), name: String(r.searched_as) });
      continue;
    }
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
      score: Number(r.score),
      byMeaning: String(r.ranked_by).split("+").includes("meaning"),
      mentions: JSON.parse(String(r.mentions)) as SearchMention[],
      // Only the streamed answer names a document hit's document (text_search_stream.py).
      ...(r.document === undefined ? {} : { document: r.document as HitDocument }),
    });
  }
  return answer;
}

/** A source of a streamed search by its name; null is the document library. */
export type SearchSource = string | null;

/** What a streamed search tells as it is known (provisa/api/data/text_search_stream.py). */
export type SearchMessage =
  | { type: "start"; sources: SearchSource[]; answer: SearchAnswer }
  | { type: "source"; source: SearchSource; answer: SearchAnswer; remaining: SearchSource[] }
  | { type: "done" }
  | { type: "error"; message: string };

type WireMessage =
  | { type: "start"; sources: SearchSource[]; rows: Record<string, unknown>[] }
  | {
      type: "source";
      source: SearchSource;
      rows: Record<string, unknown>[];
      remaining: SearchSource[];
    }
  | { type: "done" }
  | {
      type: "error";
      detail: string;
      code: string | null;
      params: Record<string, unknown>;
    };

function messageOf(wire: WireMessage): SearchMessage {
  switch (wire.type) {
    case "start":
      return { type: "start", sources: wire.sources, answer: answerOf(wire.rows) };
    case "source":
      return {
        type: "source",
        source: wire.source,
        answer: answerOf(wire.rows),
        remaining: wire.remaining,
      };
    case "done":
      return wire;
    case "error":
      return { type: "error", message: serverMessage(wire, wire.detail) };
  }
}

/** The search's arguments: `domains` and `tables` (`domain.table`) by SQL name, none being every. */
export interface SearchAsk {
  question: string;
  domains: readonly string[];
  tables: readonly string[];
}

/**
 * The same call as {@link searchTextSql}'s statement, answered source by source as each finishes
 * (REQ-2282, SEARCH STREAMS BY DATABASE): `onMessage` is told each message in order. Resolves after
 * the last; aborting `signal` closes the request, which stops the statements still running. Throws
 * the server's refusal of the call, and a stream that ends without its last message.
 */
export async function streamSearch(
  ask: SearchAsk,
  role: string,
  signal: AbortSignal,
  onMessage: (message: SearchMessage) => void,
): Promise<void> {
  const resp = await fetch(`${API_BASE}/data/sql/search_text`, {
    method: "POST",
    signal,
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      [ROLE_HEADER]: role,
    },
    body: JSON.stringify({
      question: ask.question,
      k: SEARCH_RESULTS,
      domains: ask.domains.join(","),
      tables: ask.tables.join(","),
    }),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("streamSearch", resp.status)));
  }
  if (resp.body === null) throw new Error(requestFailed("streamSearch", resp.status));
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffered += decoder.decode(value, { stream: true });
    // One message is one `data:` line and a blank line.
    let end = buffered.indexOf("\n\n");
    while (end !== -1) {
      const event = buffered.slice(0, end);
      buffered = buffered.slice(end + 2);
      const data = event
        .split("\n")
        .filter((line) => line.startsWith("data: "))
        .map((line) => line.slice("data: ".length))
        .join("\n");
      const message = messageOf(JSON.parse(data) as WireMessage);
      onMessage(message);
      if (message.type === "done" || message.type === "error") return;
      end = buffered.indexOf("\n\n");
    }
  }
  throw new SearchCut();
}

/** A streamed search whose answer ended before its last message: the server or the network
 *  dropped it. */
export class SearchCut extends Error {
  constructor() {
    super("the search's answer ended before its last message");
    this.name = "SearchCut";
  }
}

/** `incoming` ranked into `current` by score, best first, the first `k` kept: of equal scores,
 *  those already listed first, and each source's own order. */
export function ranked(
  current: readonly SearchHit[],
  incoming: readonly SearchHit[],
  k: number = SEARCH_RESULTS,
): SearchHit[] {
  return [...current, ...incoming].sort((a, b) => b.score - a.score).slice(0, k);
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
 *  provisa/vector/text_search.py reads them, and the names `corrected` searched for as well. */
export function keywordsOf(question: string, corrected: readonly Correction[]): string[] {
  const words = question.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? [];
  // A name a word was corrected to is looked for as that word (REQ-2282, KEYWORD SEARCH).
  const names = corrected.map((c) => c.name);
  return [...new Set([...words.filter((w) => [...w].length >= 3), ...names])];
}

/** The server's reasons a column is not searched (provisa/vector/text_runtime.py), as the page's
 *  own words. test_mcp_search_text.py fails a reason missing here. */
export const NOT_SEARCHED_REASONS: Readonly<Record<string, string>> = {
  "the table declares no key, so its rows cannot be read back by key": "searchPage.reason.keyless",
  "your role does not read the table's key plainly, so its rows cannot be read back":
    "searchPage.reason.keyUnreadable",
  "your role reads this column masked: it is not ranked by meaning and takes no condition":
    "searchPage.reason.masked",
  // provisa/vector/text_search.py FAILED, TOO_SLOW and NOT_READY.
  "its database answered with an error": "searchPage.reason.failed",
  "its database did not answer within the search's time limit": "searchPage.reason.tooSlow",
  "its text is not ready to search yet: its embeddings have not been set up":
    "searchPage.reason.notReady",
};
