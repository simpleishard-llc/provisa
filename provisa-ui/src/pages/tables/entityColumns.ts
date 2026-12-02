// Copyright (c) 2026 Kenneth Stott
// Canary: 5a421ca1-e171-45d1-968f-d033818a1fa4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281: which entity each tagged column feeds, by table id and column name -- read once per
// page load for every column cell that shows it.

import { useEffect, useState } from "react";
import { fetchEntityColumns } from "../../api/entities";

type EntityColumns = Record<string, Record<string, string[]>>;

let pending: Promise<EntityColumns> | null = null;

function load(): Promise<EntityColumns> {
  pending ??= fetchEntityColumns();
  return pending;
}

// Test seam: each case reads the server afresh.
export function clearEntityColumnsCache(): void {
  pending = null;
}

/** The entities column ``columnName`` of table ``tableId`` grounds; empty when none. */
export function useColumnEntity(tableId: number, columnName: string): string[] {
  const [entities, setEntities] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    load()
      .then((columns) => {
        if (live) setEntities(columns[String(tableId)]?.[columnName] ?? []);
      })
      .catch((e: unknown) => {
        // The badge is an annotation: the column cell stands without it, and the failure is
        // reported where a developer reads it.
        console.error("entity columns unavailable", e);
      });
    return () => {
      live = false;
    };
  }, [tableId, columnName]);
  return entities;
}
