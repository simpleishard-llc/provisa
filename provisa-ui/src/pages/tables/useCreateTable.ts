// Copyright (c) 2026 Kenneth Stott
// Canary: 30e428d9-1d7a-4dba-ada7-76fd27258ef6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2109 (settled): one Save registers a table or view with every setting its create form
// holds, in one registerTable: the server applies all of them in one transaction, and a refusal
// of any one registers nothing -- a profiler result table's row rules among them.

import { REQUEST_QUEUED } from "../../hooks/useMaterializeBecomesRequest";
import { vectorOf } from "./useVectorModels";
import { useRegisterTable } from "../../hooks/useAdminQueries";
import { writeGrantInputs } from "../../hooks/useWriteGrants";
import type { MutationResult, RegisteredTable } from "../../types/admin";
import { buildTableUpdateInput } from "./helpers";
import { declaredPaging, pagingInput } from "./paging";
import { registeredText } from "./proseColumns";
import { registeredTable } from "./registeredTable";
import type { Registration } from "./draftTable";

/** What a create came to: the table it registered, or the answer that refused a step. */
export type CreateOutcome =
  | { registered: { id: number } | null; refused?: undefined; requested?: MutationResult }
  | { refused: MutationResult; registered?: undefined; requested?: undefined };

/** The registration input for `draft`: the create step's input with every setting of the form. */
export function registrationInput(
  draft: RegisteredTable,
  registration: Registration,
  cacheTtl: number | null,
): Record<string, unknown> {
  const paging = declaredPaging(draft.pagination);
  const rowRules = registration.rowRules.filter((rule) => rule.filter.trim());
  return {
    ...registration.input,
    // REQ-2000: a vector whose model was not named is not registered, as it was offered.
    ...buildTableUpdateInput({
      ...draft,
      columns: registeredText(
        draft.columns.filter((c) => vectorOf(c.path) === null || Boolean(c.embeddingModel)),
        registration.textProposal ?? null,
      ),
    }),
    // REQ-2307: a version says what an update read; a new table has none.
    version: undefined,
    // A view's name is chosen in its form (a duplicate's is a new one); a table's is the source's.
    tableName: draft.tableName,
    // A region is sent only where regions exist: the create step put one in its input then.
    ...("region" in registration.input ? { region: draft.region } : {}),
    cacheTtl: cacheTtl ?? undefined,
    pagination: paging === null ? undefined : pagingInput(paging),
    // REQ-1934: a profiler result table's row rules, saved with it.
    ...(rowRules.length > 0
      ? {
          rowRules: rowRules.map((rule) => ({
            roleId: rule.roleId,
            filterExpr: rule.filter.trim(),
            description: rule.description.trim(),
          })),
        }
      : {}),
    // REQ-2074: write grants are governance (masking_config); sent only when the form set some.
    ...(draft.writeGrants && draft.writeGrants.length > 0
      ? { writeGrants: writeGrantInputs(draft.writeGrants) }
      : {}),
  };
}

export function useCreateTable() {
  const { registerTable } = useRegisterTable();

  return async (
    draft: RegisteredTable,
    registration: Registration,
    cacheTtl: number | null,
  ): Promise<CreateOutcome> => {
    const result = await registerTable(registrationInput(draft, registration, cacheTtl));
    if (!result.success) return { refused: result };
    // A request queued for approval registers nothing yet.
    if (result.code === REQUEST_QUEUED) return { registered: null, requested: result };
    return { registered: registeredTable(result) };
  };
}
