// Copyright (c) 2026 Kenneth Stott
// Canary: 27c8c429-5c4a-4965-84c3-85845a8cd092
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The save of a new relationship, as + Relationship and Convert to API make it: the sizes given for
// its key columns first (REQ-826), then the relationship, and what became of it.

import { useCallback } from "react";
import type { ColumnTagChange, TagLossResolution } from "../../api/glossary";
import { useUpsertRelationship } from "../../hooks/useAdminQueries";
import { serverMessage } from "../../i18n/serverMessage";
import type { ListedTable } from "../../types/admin";
import { givenSizes, useSaveKeySizes } from "./keySizes";
import { relationshipInput } from "./relationshipInput";
import type { RelForm } from "./relationship-types";
import { tagLossInput, tagLossOf } from "./tagLoss";

export type AddOutcome =
  | { kind: "saved" }
  /** REQ-434: the person may not create it, so it was sent as a request, which `said` says. */
  | { kind: "requested"; said: string }
  | { kind: "refused"; said: string }
  /** REQ-2145: refused over the tags its columns would lose; saved again once resolved. */
  | { kind: "loses"; columns: ColumnTagChange[] };

const REQUESTED = "schema.relationship_request_queued";

export function useAddRelationship() {
  const { upsertRelationship } = useUpsertRelationship();
  const saveKeySizes = useSaveKeySizes();
  return useCallback(
    async (
      form: RelForm,
      tables: ListedTable[],
      resolve?: TagLossResolution,
    ): Promise<AddOutcome> => {
      try {
        const unsaved = await saveKeySizes(givenSizes(form, tables));
        if (unsaved !== null) return { kind: "refused", said: unsaved };
        const result = await upsertRelationship(
          { ...relationshipInput(form), ...tagLossInput(resolve) },
          true,
        );
        const columns = tagLossOf(result);
        if (columns) return { kind: "loses", columns };
        const said = serverMessage(result, result.message);
        if (!result.success) return { kind: "refused", said };
        return result.code === REQUESTED ? { kind: "requested", said } : { kind: "saved" };
      } catch (err) {
        // A save that errors rather than answering a refusal still ends: the form says why.
        return { kind: "refused", said: err instanceof Error ? err.message : String(err) };
      }
    },
    [saveKeySizes, upsertRelationship],
  );
}
