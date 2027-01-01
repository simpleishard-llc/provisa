// Copyright (c) 2027 Kenneth Stott
// Canary: 1a5119a4-b303-4d1f-9de0-a461e5550530
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { requestFailed } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** REQ-603: what an answer's queries may use: what the API languages can express; all of SQL and
 *  Cypher along approved relationships; or the same with any join. */
export type QueryChoice = "api" | "sql_cypher" | "any_join";

/** The choices everyone has. Any join is the server's to offer. */
export const EVERYONES_CHOICES: QueryChoice[] = ["api", "sql_cypher"];

/** The choices ``role`` has: any join only where it may bypass approved relationships. */
export async function fetchQueryChoices(role: string): Promise<QueryChoice[]> {
  const resp = await fetch(`${API_BASE}/query/nl/mode`, { headers: { "X-Provisa-Role": role } });
  if (!resp.ok) throw new Error(requestFailed("query choices", resp.status));
  return ((await resp.json()) as { choices: QueryChoice[] }).choices;
}
