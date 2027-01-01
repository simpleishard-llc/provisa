// Copyright (c) 2026 Kenneth Stott
// Canary: eb99bc5f-5aa1-444d-80e9-9e7884759b50
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The answer the tour shows on Ask your data's page (REQ-2465), and the visitor's own put back.

import type { ChatMsg, ResultsVersion } from "../hooks/useMcpChat";
import { getStored, getStoredJson, removeStored, setStored } from "../lib/browserStorage";
import { readBulk, removeBulk, writeBulk } from "../lib/bulkStorage";
import {
  conversationKey,
  keepConversation,
  pageKey,
  rememberView,
  viewKey,
} from "../pages/agents/agentPage";
import { PET_STORE_DEMO_SQL } from "./tourSteps";

// What Ask your data keeps in this browser (pages/agents/agentPage.ts), so the tour can show a
// canned answer: a live one needs an external LLM key, which a demo visitor lacks.
const ASK_AGENT = "ask_your_data";
// The visitor's own conversation, page and view while the tour's canned answer is shown; restored
// verbatim on finish so the tour never clobbers real work.
const ASK_BACKUP_KEY = "provisa_tour_ask_backup";
/** Where the visitor's own conversation is set aside: per viewer, so read once one is bound. */
const conversationBackupKey = () => `${conversationKey(ASK_AGENT)}.tour`;

/**
 * Canned "how many pets per species" result — the six compiled query forms its
 * page shows. Matches the demo dataset so the answer and tabs look live without an
 * LLM call. `null` result = query-only branch (no inline table).
 */
const NL_DEMO_QUESTION = "how many pets per species";
export const NL_DEMO_BRANCHES = {
  sql: {
    query: PET_STORE_DEMO_SQL,
    result: {
      columns: ["species", "pet_count"],
      rows: [
        { species: "rabbit", pet_count: 1 },
        { species: "cat", pet_count: 2 },
        { species: "dog", pet_count: 1 },
        { species: "lion", pet_count: 3 },
      ],
    },
    error: null,
  },
  graphql: {
    query:
      "query PetsCountPerSpecies {\n" +
      "  ps__petsGroupBy(by: [species]) {\n" +
      "    groupKey\n" +
      "    aggregate {\n" +
      "      count\n" +
      "    }\n" +
      "  }\n" +
      "}",
    result: {
      data: {
        ps__petsGroupBy: [
          { groupKey: { species: "rabbit" }, aggregate: { count: 1 } },
          { groupKey: { species: "cat" }, aggregate: { count: 2 } },
          { groupKey: { species: "dog" }, aggregate: { count: 1 } },
          { groupKey: { species: "lion" }, aggregate: { count: 3 } },
        ],
      },
    },
    error: null,
  },
  cypher: {
    query:
      "MATCH (p:Pets)\n" +
      "WITH p.species AS species, count(p) AS petCount\n" +
      "RETURN species, petCount\n" +
      "ORDER BY petCount DESC",
    result: {
      columns: ["species", "petCount"],
      rows: [
        { species: "lion", petCount: 3 },
        { species: "cat", petCount: 2 },
        { species: "dog", petCount: 1 },
        { species: "rabbit", petCount: 1 },
      ],
    },
    error: null,
  },
  grpc: {
    query: "QueryPsPetsGroupBy(by=[species], funcs=[count])",
    result: null,
    error: null,
  },
  jsonapi: {
    query: "/data/jsonapi/pet-store/pets?groupBy=species&aggregate=count",
    result: null,
    error: null,
  },
  openapi: {
    query: "GET /data/rest/pet-store/pets?groupBy=species&aggregate=count",
    result: null,
    error: null,
  },
};

/** The canned answer as the agent would have made it. */
function askDemo(): ChatMsg[] {
  const { columns, rows } = NL_DEMO_BRANCHES.sql.result;
  const version: ResultsVersion = {
    shows: NL_DEMO_QUESTION,
    changed: "",
    at: new Date().toISOString(),
    results: {
      answer: {
        type: "rows",
        columns,
        value: rows,
        made_by: {
          call: "tour",
          tool: "generate_explore_queries",
          statement: NL_DEMO_BRANCHES.sql.query,
          command: null,
          total_rows: rows.length,
          truncated: false,
          detail: { queries: NL_DEMO_BRANCHES, how: null, elapsed_ms: null, route: null },
        },
      },
      summary: { type: "text", value: "There are 3 lions, 2 cats, 1 dog and 1 rabbit." },
    },
    now: null,
  };
  return [
    { role: "user", text: NL_DEMO_QUESTION },
    { role: "assistant", text: "", version },
  ];
}

/** Shows the canned answer in place of the visitor's own, which is set aside. */
export function showDemoAnswer(): void {
  // Snapshot the visitor's own once (guard against re-entry via Back).
  if (getStored(ASK_BACKUP_KEY) === null) {
    setStored(
      ASK_BACKUP_KEY,
      JSON.stringify({ view: getStored(viewKey(ASK_AGENT)), page: getStored(pageKey(ASK_AGENT)) }),
    );
    // Queued ahead of the seed below, so it reads what the visitor had.
    void readBulk(conversationKey(ASK_AGENT)).then((held) =>
      held === null ? undefined : writeBulk(conversationBackupKey(), held),
    );
  }
  rememberView(ASK_AGENT, "results");
  removeStored(pageKey(ASK_AGENT)); // the page opens on the canned answer
  keepConversation(ASK_AGENT, askDemo());
}

/** Puts back what {@link showDemoAnswer} set aside. No-op if it was not called. Ends once
 *  the conversation is back, which a page opened before then does not show. */
export async function restoreOwnAnswer(): Promise<void> {
  const backup = getStoredJson<{ view: string | null; page: string | null }>(ASK_BACKUP_KEY);
  if (backup === null) return;
  const putBack = (key: string, value: string | null) =>
    value === null ? removeStored(key) : setStored(key, value);
  putBack(viewKey(ASK_AGENT), backup.view);
  putBack(pageKey(ASK_AGENT), backup.page);
  removeStored(ASK_BACKUP_KEY);
  const [own, setAside] = [conversationKey(ASK_AGENT), conversationBackupKey()];
  const held = await readBulk(setAside);
  await (held === null ? removeBulk(own) : writeBulk(own, held));
  await removeBulk(setAside);
}
