// Copyright (c) 2026 Kenneth Stott
// Canary: 7f15386d-632f-4388-9a84-80e57439df56
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import type { JoinEnds } from "./joinEnds";

/** REQ-2366: the join in one line, from the source column, through the junction where there is one,
 *  to the target. A part not named is the empty mark. */
export function JoinLine({ join }: { join: JoinEnds }) {
  const { t } = useTranslation();
  const or = (v: string) => (v === "" ? t("relationshipRow.none") : v);
  const { target } = join;
  const parts = [
    `${or(join.sourceTable)}.${or(join.sourceColumn)}`,
    ...(join.through === null ? [] : [or(join.through)]),
    "fn" in target ? `${or(target.fn)}(${target.arg})` : `${or(target.table)}.${or(target.column)}`,
  ];
  // Names and arrows read left to right in every language.
  return <code dir="ltr">{parts.join(" → ")}</code>;
}
