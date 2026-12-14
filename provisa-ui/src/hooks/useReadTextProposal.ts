// Copyright (c) 2026 Kenneth Stott
// Canary: 9bd1bc37-54e5-4dae-b23a-f6a602344b37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (amended 2026-12-12, A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION): what a
// sample of a table being registered proposes for its text.

import { useCallback } from "react";
import { useLazyQuery } from "@apollo/client/react";
import type { TextProposal } from "../api/admin";
import { TextProposal as TextProposalQuery } from "./admin.graphql";

/** Reads one table's proposal at a time: a read asked while one is under way ends that one. A read
 * that fails is answered as a failed sample with what the server said: registering goes on without
 * one, and the form says so (REQ-2282). */
export function useReadTextProposal() {
  const [run] = useLazyQuery<{ textProposal: TextProposal }>(TextProposalQuery, {
    fetchPolicy: "network-only",
  });
  return useCallback(
    async (sourceId: string, schemaName: string, tableName: string): Promise<TextProposal> => {
      try {
        const { data, error } = await run({ variables: { sourceId, schemaName, tableName } });
        if (error) throw error;
        if (!data?.textProposal) throw new Error(`no text proposal answered for ${tableName}`);
        return data.textProposal;
      } catch (e) {
        return {
          status: "failed",
          error: e instanceof Error ? e.message : String(e),
          columns: [],
          key: [],
          suggestedKey: null,
          updatesFollowed: false,
          suggestedTimestamp: null,
        };
      }
    },
    [run],
  );
}
