// Copyright (c) 2026 Kenneth Stott
// Canary: 2c81f6ae-90d3-47b5-b4ea-7e15d8c3096f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2450 (amended 2026-12-23): a record's lineage as the one graph component draws it -- each
// source row, its line to the hub row labelled with what matched it, and from the hub row a line to
// each column of the golden record of each domain that adopted the entity.

import type { EntityRecord, SourceRow } from "../../api/entityRecord";
import { servedTable } from "../../lib/servedNames";
import type { GraphSpec } from "../provisa-graph/model";

const HUB = "hub";
const viewId = (tableId: number) => `view|${tableId}`;

export interface RecordLineageWords {
  /** What matched a source row, with its score. */
  match: (row: SourceRow) => string;
  /** What a source row is called where the reader cannot tell it by its key. */
  unkeyed: string;
}

/** A source row's key as text, ``name`` for each of its columns. */
export const keyText = (row: SourceRow): string | null =>
  row.key === null ? null : row.key.map((k) => k.value ?? "").join(", ");

export function recordLineage(record: EntityRecord, words: RecordLineageWords): GraphSpec {
  const { views } = record.golden;
  return {
    groups: views.map((v) => ({ id: viewId(v.table_id), label: `${v.domain_id}.${v.table_name}` })),
    nodes: [
      ...record.sources.map((r) => ({
        id: `row|${r.row}`,
        type: "source" as const,
        name: servedTable(r),
        lines: [{ text: keyText(r) ?? words.unkeyed, key: true }],
      })),
      {
        id: HUB,
        type: "record" as const,
        name: record.display_name ?? record.hub_key,
        lines: [{ text: record.entity, key: true }],
      },
      ...views.flatMap((v) =>
        v.columns.map((c) => ({
          id: `column|${c.lineage}`,
          type: "output" as const,
          name: c.name,
          parent: viewId(v.table_id),
          data: { lineage: c.lineage },
        })),
      ),
    ],
    edges: [
      ...record.sources.map((r) => ({
        id: `match|${r.row}`,
        source: `row|${r.row}`,
        target: HUB,
        label: words.match(r),
        arrow: "target" as const,
      })),
      ...views.flatMap((v) =>
        v.columns.map((c) => ({
          id: `kept|${c.lineage}`,
          source: HUB,
          target: `column|${c.lineage}`,
          arrow: "target" as const,
        })),
      ),
    ],
  };
}
