// Copyright (c) 2026 Kenneth Stott
// Canary: 57317830-a930-465d-bdac-2691c9644e61
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { TFunction } from "i18next";
import type { DetailField } from "../../components/detail/DetailFields";
import { EntityLink, EntityPageLink } from "../../components/EntityLink";
import type { RegisteredTable } from "../../types/admin";

// REQ-2281: a generated view's SQL is not edited: it is changed at what generated it.

/** Whether a view's definition is edited on the view: one of someone's own is, and one composed of
 * metrics is by its choice of them (REQ-1318). */
export function definitionEdited(table: Pick<RegisteredTable, "generatedFrom">): boolean {
  return !table.generatedFrom || table.generatedFrom.kind === "metrics";
}

/** What a generated view's SQL comes from, linked to where it is changed. None for any other. */
export function generatedFromFields(
  t: TFunction,
  table: Pick<RegisteredTable, "generatedFrom">,
): DetailField[] {
  const by = table.generatedFrom;
  if (!by) return [];
  return [
    {
      label: t("tableReadView.generatedFrom"),
      testId: "table-read-generated-from",
      value:
        by.kind === "entity" && by.entity !== null ? (
          <EntityLink kind="entity" id={by.entity}>
            {by.entity}
          </EntityLink>
        ) : by.kind === "library" ? (
          <EntityPageLink href="/context/documents" inherit>
            {t("tableReadView.generatedFromLibrary")}
          </EntityPageLink>
        ) : by.kind === "metrics" ? (
          t("tableReadView.generatedFromMetrics")
        ) : (
          <EntityPageLink href="/context/entities" inherit>
            {t("tableReadView.generatedFromEntities")}
          </EntityPageLink>
        ),
    },
  ];
}
