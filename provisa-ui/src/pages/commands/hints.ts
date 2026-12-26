// Copyright (c) 2026 Kenneth Stott
// Canary: 8ab1c19b-d4bd-4629-a358-82110ce465c0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { TFunction } from "i18next";
import type { CommandHints, KnownHints } from "../../api/actions";
import type { DetailField } from "../../components/detail/DetailFields";

/** The hints the author of a command declares (REQ-2478), in the order they are shown. */
export const HINTS = ["deterministic", "idempotent", "reversible", "reachesOutside"] as const;

/** None of them declared. */
export const NO_HINTS: CommandHints = {
  deterministic: null,
  idempotent: null,
  reversible: null,
  reachesOutside: null,
};

const answer = (t: TFunction, value: boolean | null | undefined) =>
  value == null
    ? t("commandHints.notDeclared")
    : value
      ? t("commandsPage.yes")
      : t("commandsPage.no");

/** What its calls have shown: null where it has answered none. */
export function knownFields(t: TFunction, known: KnownHints): DetailField[] {
  const usual = (value: number | null, unit: Intl.NumberFormatOptions) =>
    value === null
      ? t("commandHints.notKnown")
      : new Intl.NumberFormat(undefined, { maximumSignificantDigits: 3, ...unit }).format(value);
  return [
    { label: t("commandHints.usesModel"), value: answer(t, known.usesModel) },
    {
      label: t("commandHints.usualTime"),
      value: usual(known.usualSeconds, { style: "unit", unit: "second" }),
    },
    {
      label: t("commandHints.usualCost"),
      value: usual(known.usualCostUsd, { style: "currency", currency: "USD" }),
    },
  ];
}

/** The hints as the read view lists them. */
export function hintFields(
  t: TFunction,
  { hints, known }: { hints?: CommandHints; known?: KnownHints },
): DetailField[] {
  return [
    ...HINTS.map((hint) => ({
      label: t(`commandHints.${hint}`),
      value: answer(t, hints?.[hint]),
    })),
    ...(known === undefined ? [] : knownFields(t, known)),
  ];
}
