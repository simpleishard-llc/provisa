// Copyright (c) 2026 Kenneth Stott
// Canary: 05da3d26-b253-478a-b721-a274af6f03b0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { TFunction } from "i18next";
import type { FreshnessContract } from "../../api/actions";
import type { DetailField } from "../../components/detail/DetailFields";
import type { FormState } from "./types";

/** What the contract starts as when it is declared; its role is for the author to name. */
export const NEW_CONTRACT: FreshnessContract = { minInterval: 60, timeLimit: 10, role: "" };

/** Whether the command only reads, so may declare the contract (REQ-858). A statement's kind is
 *  what its statement declares, which the server judges. */
export function mayDeclareContract(form: FormState): boolean {
  return (
    form.kind === "query" ||
    (form.actionType === "function" && ["statement", "sql_expression"].includes(form.implKind))
  );
}

/** The contract a save sends: none for a command that may not declare one. */
export function contractOf(form: FormState): FreshnessContract | null {
  return mayDeclareContract(form) ? form.freshnessContract : null;
}

/** The contract as the read view lists it: nothing for a command that declares none. */
export function contractFields(
  t: TFunction,
  contract: FreshnessContract | null | undefined,
): DetailField[] {
  if (contract == null) return [];
  return [
    { label: t("freshnessCommand.declares"), value: t("commandsPage.yes") },
    { label: t("freshnessCommand.minInterval"), value: contract.minInterval },
    { label: t("freshnessCommand.timeLimit"), value: contract.timeLimit },
    { label: t("freshnessCommand.role"), value: contract.role },
  ];
}
