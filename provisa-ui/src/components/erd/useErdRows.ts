// Copyright (c) 2026 Kenneth Stott
// Canary: 2b7e94c1-5d03-4f8a-a6e2-91c4d7f03b58
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459, REQ-1921: the tables and relationships an ERD draws. Show withdrawn off, it draws no
// withdrawn table or relationship, but the one its page's panel is open on: a withdrawn table or
// relationship clicked in a diagram opens on Tables or Relationships, and the diagram there draws it
// (with a relationship's ends, and the lines between what is drawn) without turning Show withdrawn on.
// Only the opened item that is not among the live rows has the withdrawn rows read.

import { useMemo, useState } from "react";
import { useAllRelationships, useTables } from "../../hooks/useAdminQueries";
import type { ListedTable, Relationship } from "../../types/admin";

/** REQ-1921: out of production, by itself or through its source. */
const isWithdrawn = (table: ListedTable) => table.withdrawn || table.sourceWithdrawn;

/** The tables a relationship's line needs drawn: its ends and its junction. */
const endsOf = (r: Relationship) =>
  [r.sourceTableId, r.targetTableId, r.viaTableId].filter((id): id is number => id !== null);

export function useErdRows({
  page,
  selected,
  allowed,
  shown,
}: {
  page: "tables" | "relationships" | "schema" | "entities";
  /** The page's own item whose panel is open: a table's id on Tables, a relationship's on
   * Relationships. */
  selected: string | null;
  /** The reader may preview withdrawn objects (useShowWithdrawn). */
  allowed: boolean;
  /** Show withdrawn is on (and allowed). */
  shown: boolean;
}) {
  const opened = allowed && (page === "tables" || page === "relationships") ? selected : null;
  // The opened item that is not among the live rows: the withdrawn rows are read for it.
  const [reach, setReach] = useState<string | null>(null);
  const reading = shown || (opened !== null && reach === opened);
  const { tables, loading: tablesLoading } = useTables({ includeWithdrawn: reading });
  const { relationships, loading: relationshipsLoading } = useAllRelationships({
    includeWithdrawn: reading,
  });
  // Once reached, an item stays reached while it is open: the two reads are cached apart, and one
  // may still say live what the other no longer lists.
  if (opened !== null && reach !== opened && !tablesLoading && !relationshipsLoading) {
    const live =
      page === "tables"
        ? tables.some((tb) => String(tb.id) === opened && !isWithdrawn(tb))
        : relationships.some((r) => String(r.id) === opened && !r.withdrawn);
    if (!live) setReach(opened);
  }
  const narrowed = useMemo(() => {
    if (shown || !reading || opened === null) return { tables, relationships };
    const kept = new Set<number>();
    if (page === "tables") kept.add(Number(opened));
    else {
      const rel = relationships.find((r) => String(r.id) === opened);
      if (rel !== undefined) for (const id of endsOf(rel)) kept.add(id);
    }
    const drawn = tables.filter((tb) => !isWithdrawn(tb) || kept.has(tb.id));
    const drawnIds = new Set(drawn.map((tb) => tb.id));
    return {
      tables: drawn,
      relationships: relationships.filter(
        (r) => !r.withdrawn || endsOf(r).every((id) => drawnIds.has(id)),
      ),
    };
  }, [shown, reading, opened, page, tables, relationships]);
  return { ...narrowed, tablesLoading, relationshipsLoading };
}
