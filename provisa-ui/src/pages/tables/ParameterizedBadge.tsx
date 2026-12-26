// Copyright (c) 2026 Kenneth Stott
// Canary: 5b72b0d7-ebe9-46fd-8971-2a43a15386cb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1986, REQ-1443 (amended 2026-12-24): a table with parameters is marked in the Tables list after
// its name: by its derived tag, parameterized, in the warning colour when a read must give any of
// them, else as one whose parameters are optional. The server decides the tag, by the rule that
// refuses a read; its tooltip names the parameters, the required ones first.

import { Badge } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { RegisteredTable, TableColumn } from "../../types/admin";
import { PARAMETERIZED_TAG, requiresParameters } from "./derivedTags";
import { isRequired, parameterName } from "./parameters";

type ParameterColumn = Pick<
  TableColumn,
  "columnName" | "nativeFilterType" | "nativeFilterRequired" | "requiredBySteward"
>;

export function ParameterizedBadge({
  table,
}: {
  table: Pick<RegisteredTable, "tableName" | "derivedTags"> & { columns: ParameterColumn[] };
}) {
  const { t } = useTranslation();
  const parameters = table.columns.filter((c) => c.nativeFilterType);
  if (parameters.length === 0) return null;
  // A parameter held both as a column and as its `_nf_` column is one parameter.
  const names = (columns: ParameterColumn[]) => [
    ...new Set(columns.map((c) => parameterName(c.columnName))),
  ];
  if (!requiresParameters(table))
    return (
      <Badge
        size="xs"
        variant="light"
        color="blue"
        title={t("parametersPanel.badgeTitle", { parameters: names(parameters).join(", ") })}
        data-testid={`tables-parameterized-${table.tableName}`}
      >
        {t("parametersPanel.badge")}
      </Badge>
    );
  const required = names(parameters.filter(isRequired));
  const optional = names(parameters).filter((name) => !required.includes(name));
  const given = { parameters: required.join(", "), optional: optional.join(", ") };
  return (
    <Badge
      size="xs"
      variant="light"
      color="yellow"
      title={
        optional.length > 0
          ? t("parametersPanel.needsBadgeTitleOptional", given)
          : t("parametersPanel.needsBadgeTitle", given)
      }
      data-testid={`tables-needs-params-${table.tableName}`}
    >
      {t(`tablesPage.tagName.${PARAMETERIZED_TAG}`)}
    </Badge>
  );
}
