// Copyright (c) 2026 Kenneth Stott
// Canary: a90c2ccb-8c74-4be7-9ff7-46920dbebe34
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: the embedding of each natural_language column as a job, read for the Scheduled Tasks
// page and for a table's own page, and run, paused and resumed from the former.

import { useEffect } from "react";
import { useMutation, useQuery } from "@apollo/client/react";
import type { MutationResult } from "../types/admin";
import {
  TextEmbeddings as TEXT_EMBEDDINGS_QUERY,
  RunTextEmbedding,
  PauseTextEmbedding,
  ResumeTextEmbedding,
} from "./admin.graphql";

/** Where a column's embedding stands: what each state means is the server's
 * (`TextEmbeddingType`). */
export type TextEmbeddingState =
  "no_key" | "waiting" | "requested" | "running" | "paused" | "failed" | "finished";

export interface TextEmbedding {
  tableId: number;
  domainId: string;
  tableName: string;
  columnName: string;
  state: TextEmbeddingState;
  /** Its texts as its last refresh counted them; null before its first. */
  texts: number | null;
  embedded: number | null;
  refused: number | null;
  perSecond: number | null;
  secondsLeft: number | null;
  finishedAt: string | null;
  added: number | null;
  changed: number | null;
  removed: number | null;
  model: string | null;
  service: string | null;
  /** The service's address, where it is the org's own; told to who manages the column. */
  serviceHost: string | null;
  error: string | null;
  canManage: boolean;
}

/** How often the columns are asked for while one is being embedded or about to be, and how often
 * otherwise, so a run that starts while the page sits open still shows. */
export const EMBEDDINGS_BUSY_MS = 5000;
export const EMBEDDINGS_QUIET_MS = 30000;

/** Every embedded column the caller is served, or those of table `tableId`. */
export function useTextEmbeddings(tableId: number | null) {
  const { data, loading, error, startPolling, stopPolling } = useQuery<{
    textEmbeddings: TextEmbedding[];
  }>(TEXT_EMBEDDINGS_QUERY, { variables: { tableId }, fetchPolicy: "cache-and-network" });
  const busy = (data?.textEmbeddings ?? []).some(
    (e) => e.state === "running" || e.state === "requested",
  );
  useEffect(() => {
    startPolling(busy ? EMBEDDINGS_BUSY_MS : EMBEDDINGS_QUIET_MS);
    return stopPolling;
  }, [busy, startPolling, stopPolling]);
  return { embeddings: data?.textEmbeddings ?? null, loading, error };
}

type Column = { tableId: number; columnName: string };

function answered(result: MutationResult | undefined, asked: string): MutationResult {
  if (result === undefined) throw new Error(`${asked} gave no answer`);
  return result;
}

/** Run a column's embedding now, pause it, or resume it; the list is read again after each. */
export function useManageTextEmbedding() {
  const refetchQueries = ["TextEmbeddings"];
  const [run] = useMutation<{ runTextEmbedding: MutationResult }, Column>(RunTextEmbedding, {
    refetchQueries,
  });
  const [pause] = useMutation<{ pauseTextEmbedding: MutationResult }, Column>(PauseTextEmbedding, {
    refetchQueries,
  });
  const [resume] = useMutation<{ resumeTextEmbedding: MutationResult }, Column>(
    ResumeTextEmbedding,
    { refetchQueries },
  );
  return {
    runNow: async ({ tableId, columnName }: Column) =>
      answered(
        (await run({ variables: { tableId, columnName } })).data?.runTextEmbedding,
        "runTextEmbedding",
      ),
    setPaused: async ({ tableId, columnName }: Column, paused: boolean) =>
      paused
        ? answered(
            (await pause({ variables: { tableId, columnName } })).data?.pauseTextEmbedding,
            "pauseTextEmbedding",
          )
        : answered(
            (await resume({ variables: { tableId, columnName } })).data?.resumeTextEmbedding,
            "resumeTextEmbedding",
          ),
  };
}
