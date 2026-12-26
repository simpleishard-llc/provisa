// Copyright (c) 2026 Kenneth Stott
// Canary: 8c4a2e71-5b9d-4f36-a0e8-3d7f1b6c9e24
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (amended 2026-12-12, ESTIMATE): what embedding the columns of a table being registered
// would take.

import { useCallback } from "react";
import { useLazyQuery } from "@apollo/client/react";
import type { EmbeddingEstimate } from "../api/admin";
import { EmbeddingEstimate as EmbeddingEstimateQuery } from "./admin.graphql";

/** Reads one table's estimate; a read that fails throws what the server said. */
export function useReadEmbeddingEstimate() {
  const [run] = useLazyQuery<{ embeddingEstimate: EmbeddingEstimate }>(EmbeddingEstimateQuery, {
    fetchPolicy: "network-only",
  });
  return useCallback(
    async (
      sourceId: string,
      schemaName: string,
      tableName: string,
      columns: string[],
    ): Promise<EmbeddingEstimate> => {
      const { data, error } = await run({
        variables: { sourceId, schemaName, tableName, columns },
      });
      if (error) throw error;
      if (!data?.embeddingEstimate)
        throw new Error(`no embedding estimate answered for ${tableName}`);
      return data.embeddingEstimate;
    },
    [run],
  );
}
