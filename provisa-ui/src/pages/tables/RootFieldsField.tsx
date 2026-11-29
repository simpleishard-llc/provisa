// Copyright (c) 2026 Kenneth Stott
// Canary: f35f31d1-828c-4c7e-9f4a-ad94c8cfd7d9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { TextInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { RootFields } from "../../types/admin";
import { FormField } from "../../components/form/FormLayout";
import { ROOT_FIELD_KINDS, rootFieldError, type RootFieldKind } from "./rootFields";

const LABEL: Record<RootFieldKind, string> = {
  selectByPk: "tableEditForm.rootFieldSelectByPkLabel",
  selectAggregate: "tableEditForm.rootFieldSelectAggregateLabel",
};
const TEST_ID: Record<RootFieldKind, string> = {
  selectByPk: "table-edit-root-field-select-by-pk",
  selectAggregate: "table-edit-root-field-select-aggregate",
};

/** REQ-194, REQ-627: a table's custom root fields, the names a Hasura import kept, edited here. */
export function RootFieldsField({
  value,
  onChange,
}: {
  value: RootFields;
  onChange: (value: RootFields) => void;
}) {
  const { t } = useTranslation();
  return (
    <>
      {ROOT_FIELD_KINDS.map((kind) => {
        const error = rootFieldError(value, kind);
        return (
          <FormField
            key={kind}
            docs="configuration/#naming-convention"
            help={t("tableEditForm.rootFieldHelp")}
            size="medium"
          >
            <TextInput
              label={t(LABEL[kind])}
              value={value[kind] ?? ""}
              onChange={(e) => onChange({ ...value, [kind]: e.target.value || null })}
              placeholder={t("tableEditForm.rootFieldPlaceholder")}
              error={error ? t(error) : undefined}
              data-testid={TEST_ID[kind]}
            />
          </FormField>
        );
      })}
    </>
  );
}
