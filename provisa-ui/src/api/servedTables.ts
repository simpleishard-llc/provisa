// Copyright (c) 2026 Kenneth Stott
// Canary: b7e2f4a6-1c39-4d58-8a70-93d6c1e5f0b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252 (amended 2026-11-22): a table's query links appear as soon as it is registered, without
// a reload. Every write that registers, changes or removes a served table ends in the one refresh
// (forgetTables, apolloClient.ts): a mutation through useShownTableQueries
// (hooks/useTableQueries.ts), a write over REST through changesTables here.
// servedTables.guard.test.ts fails a write that does neither.

import { tablesChanged } from "../apolloClient";

/** `write`, a REST request that registers, changes or removes served tables: once it has ended,
 * answered or not (one that failed may have changed some of them), the tables are read again. */
export async function changesTables<T>(write: Promise<T>): Promise<T> {
  try {
    return await write;
  } finally {
    tablesChanged();
  }
}
