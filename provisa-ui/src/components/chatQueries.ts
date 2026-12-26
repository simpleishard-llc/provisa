// Copyright (c) 2026 Kenneth Stott
// Canary: 4d7a2c19-8e35-4b61-a0f2-9c3e5b7d1a68
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2433: the queries a Polly answer holds, and the editor each opens in. A query is a closed code
// fence tagged with its language (Polly is told to tag every query she shows, chat.py); an untagged
// fence (the admin change a confirmation shows) is not one.

/** The query languages an answer's query can be written in, each with an editor page. */
export type AnswerQueryLanguage = "sql" | "graphql" | "cypher" | "sparql";

export interface AnswerQuery {
  language: AnswerQueryLanguage;
  text: string;
}

/** Each language's editor: its page, and the router-state key it is handed a query by. */
export const QUERY_EDITORS: Record<AnswerQueryLanguage, { route: string; stateKey: string }> = {
  sql: { route: "/sql", stateKey: "sql" },
  graphql: { route: "/query", stateKey: "query" },
  cypher: { route: "/graph", stateKey: "query" },
  sparql: { route: "/sparql", stateKey: "query" },
};

/** Each language's name, as its editor's page is titled. */
export const QUERY_LANGUAGE_NAMES: Record<AnswerQueryLanguage, string> = {
  sql: "SQL",
  graphql: "GraphQL",
  cypher: "Cypher",
  sparql: "SPARQL",
};

const LANGUAGES = new Set<string>(Object.keys(QUERY_EDITORS));

// A fence opens with three or more backticks or tildes and a language tag, and closes with the same
// mark at least as long, on a line of its own (CommonMark).
const FENCE = /^( {0,3})(`{3,}|~{3,})[ \t]*([A-Za-z]+)[^\n]*\n([\s\S]*?)\n {0,3}\2[`~]*[ \t]*$/gm;

/** The queries `text` holds, in the order written: each closed fence tagged with a query language,
 *  its body exactly as written. */
export function queriesIn(text: string): AnswerQuery[] {
  const found: AnswerQuery[] = [];
  for (const match of text.matchAll(FENCE)) {
    const language = match[3].toLowerCase();
    const body = match[4];
    if (!LANGUAGES.has(language) || body.trim() === "") continue;
    found.push({ language: language as AnswerQueryLanguage, text: body });
  }
  return found;
}
