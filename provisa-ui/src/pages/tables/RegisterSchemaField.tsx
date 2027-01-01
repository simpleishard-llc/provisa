// Copyright (c) 2026 Kenneth Stott
// Canary: b60f4c1e-7d39-4e85-a2c7-05e9d83a6f14
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Schema field of Register Table: the schema of the source the tables are listed from.

import { useTranslation } from "react-i18next";
import { Input } from "@mantine/core";
import { FormField, RequiredMark } from "../../components/form/FormLayout";
import type { RequiredFields } from "../../components/form/useRequiredFields";

export function RegisterSchemaField({
  schemas,
  loading,
  value,
  onChange,
  required,
}: {
  schemas: string[];
  loading: boolean;
  value: string;
  onChange: (schema: string) => void;
  required: Pick<RequiredFields<"schema">, "native" | "errorOf">;
}) {
  const { t } = useTranslation();
  return (
    <FormField size="medium">
      <label>
        {t("registerTableForm.schemaLabel")}
        <RequiredMark />
        <select
          className="form-select"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          {...required.native("schema")}
          disabled={loading}
          data-testid="register-table-schema-select"
        >
          <option value="">
            {loading
              ? t("registerTableForm.schemaLoading")
              : t("registerTableForm.schemaPlaceholder")}
          </option>
          {schemas.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        <Input.Error>{required.errorOf("schema")}</Input.Error>
      </label>
    </FormField>
  );
}
