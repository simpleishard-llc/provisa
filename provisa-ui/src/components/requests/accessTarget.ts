// Copyright (c) 2026 Kenneth Stott
// Canary: 3f00e5b2-db5a-49a9-aa9e-253bf5fc3c5b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ColumnRef, NarrowerRole } from "../../api/accessRequests";
import type { ListedNames } from "../../types/admin";

/** What the form opens on. */
export interface AccessTarget {
  /** The columns it may name. */
  options: ColumnRef[];
  /** The columns it names to begin with. */
  columns: ColumnRef[];
  /** Prefilled after a request was declined because its role is too broad. */
  narrower?: NarrowerRole;
  /** The declined bid it was prefilled from. */
  fromBid?: number;
}

/** The form a too-broad decline offers: its draft, naming any of the columns first asked for. */
export const narrowerTarget = (narrower: NarrowerRole, fromBid?: number): AccessTarget => ({
  options: narrower.columns,
  columns: narrower.columns,
  narrower,
  fromBid,
});

/** Every column other domains list to the reader. */
export const listedColumns = (listed: ListedNames[]): ColumnRef[] =>
  listed.flatMap((n) =>
    n.columnNames.map((c) => ({
      domain_id: n.domainId,
      table_name: n.tableName,
      column_name: c,
    })),
  );
