// Copyright (c) 2026 Kenneth Stott
// Canary: 7c2a9e41-5b3d-4f86-a1e0-3d9b6f2c8e57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useMemo, useRef } from "react";
import type { EmbeddingEstimate } from "../../api/admin";
import { useReadEmbeddingEstimate } from "../../hooks/useReadEmbeddingEstimate";

/** Where the table being registered is read from. */
export interface EstimateWhere {
  sourceId: string;
  schemaName: string;
}

/** A table's estimate, asked for its columns, and the release of the asking when it is no longer
 * shown. */
export type EstimateRead = (
  table: string,
  candidates: string[],
) => { answer: Promise<EmbeddingEstimate>; release: () => void };

/** A read let go before its turn: nobody shows it any more. */
class Unwanted extends Error {}

/** REQ-2282 (ESTIMATE): the tables' estimates, read one after another as the samples are, each kept:
 * a table's columns are counted once however often its ticks change, and a table let go before
 * its turn is not counted. None without `where`. */
export function useEstimateReads(where: EstimateWhere | undefined): EstimateRead | undefined {
  const readEstimate = useReadEmbeddingEstimate();
  const reads = useRef({
    last: Promise.resolve() as Promise<unknown>,
    held: new Map<string, Promise<EmbeddingEstimate>>(),
    wanted: new Map<string, number>(),
  });
  const sourceId = where?.sourceId;
  const schemaName = where?.schemaName;
  return useMemo(() => {
    if (sourceId === undefined || schemaName === undefined) return undefined;
    return (table: string, candidates: string[]) => {
      const r = reads.current;
      const key = JSON.stringify([sourceId, schemaName, table, candidates]);
      const shown = (by: number) => r.wanted.set(key, (r.wanted.get(key) ?? 0) + by);
      shown(1);
      let answer = r.held.get(key);
      if (answer === undefined) {
        const asked = r.last.then(() => {
          if (!r.wanted.get(key)) throw new Unwanted(key);
          return readEstimate(sourceId, schemaName, table, candidates);
        });
        r.held.set(key, asked);
        r.last = asked.catch(() => undefined);
        // A read that failed, or was let go before its turn, is asked again when next shown.
        asked.catch(() => r.held.get(key) === asked && r.held.delete(key));
        answer = asked;
      }
      return { answer, release: () => shown(-1) };
    };
  }, [readEstimate, sourceId, schemaName]);
}
