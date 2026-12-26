// Copyright (c) 2026 Kenneth Stott
// Canary: 0b1ef98f-6266-47e5-a7ba-65d971c54efb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-250, REQ-2234: what a table defined on a Redis, Elasticsearch or Prometheus source reads, as
// its entry in the source's mapping says it: the keys of a pattern, the indices of a pattern, a
// metric over a range. Fields of Register tables; its columns are SchemaDiscovery's.

import { useTranslation } from "react-i18next";
import { TextInput } from "@mantine/core";
import type { DefinitionField, TableDefinition } from "../pages/tables/definedTables";
import { FormField } from "./form/FormLayout";
import type { RequiredFieldProps } from "./form/useRequiredFields";
import { Select } from "./Select";

export function TableMappingBuilder({
  sourceType,
  definition,
  setDefinition,
  required,
}: {
  sourceType: string;
  definition: TableDefinition;
  setDefinition: (definition: TableDefinition) => void;
  required: (field: DefinitionField) => RequiredFieldProps;
}) {
  const { t } = useTranslation();
  const field = (name: DefinitionField, label: string, placeholder?: string) => (
    <FormField size="medium" key={name}>
      <TextInput
        label={label}
        value={definition[name]}
        onChange={(e) => setDefinition({ ...definition, [name]: e.currentTarget.value })}
        placeholder={placeholder}
        {...required(name)}
        data-testid={`define-${name}`}
      />
    </FormField>
  );
  if (sourceType === "redis") {
    return (
      <>
        {field(
          "keyPattern",
          t("tableMappingBuilder.keyPattern"),
          t("tableMappingBuilder.keyPatternPlaceholder"),
        )}
        {field(
          "keyColumn",
          t("tableMappingBuilder.keyColumn"),
          t("tableMappingBuilder.keyColumnPlaceholder"),
        )}
        <FormField size="medium">
          <Select
            label={t("tableMappingBuilder.valueType")}
            data={[
              { value: "hash", label: t("tableMappingBuilder.valueTypeHash") },
              { value: "string", label: t("tableMappingBuilder.valueTypeString") },
              { value: "zset", label: t("tableMappingBuilder.valueTypeZset") },
              { value: "list", label: t("tableMappingBuilder.valueTypeList") },
            ]}
            value={definition.valueType}
            onChange={(v) => v && setDefinition({ ...definition, valueType: v })}
            allowDeselect={false}
          />
        </FormField>
      </>
    );
  }
  if (sourceType === "elasticsearch") {
    return field(
      "indexPattern",
      t("tableMappingBuilder.indexPattern"),
      t("tableMappingBuilder.indexPatternPlaceholder"),
    );
  }
  return (
    <>
      {field(
        "metric",
        t("tableMappingBuilder.metricName"),
        t("tableMappingBuilder.metricNamePlaceholder"),
      )}
      {field("valueColumn", t("tableMappingBuilder.valueColumnName"))}
      {field(
        "defaultRange",
        t("tableMappingBuilder.defaultTimeRange"),
        t("tableMappingBuilder.defaultTimeRangePlaceholder"),
      )}
    </>
  );
}
