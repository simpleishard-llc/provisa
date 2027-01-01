// Copyright (c) 2026 Kenneth Stott
// Canary: c27d5a90-6e1b-4f84-93ac-b85f0d4e7162
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Watermark field of Register Table: the column a table's new rows are found by.

import { useTranslation } from "react-i18next";
import { FormField } from "../../components/form/FormLayout";
import { Select } from "../../components/Select";
import { isWatermarkEligible } from "./helpers";
import type { ColumnForm } from "./types";

export function RegisterWatermarkField({
  columns,
  isCdcSource,
  value,
  onChange,
}: {
  columns: ColumnForm[];
  /** The source tells its changes itself, so the table needs no watermark. */
  isCdcSource: boolean;
  value: string;
  onChange: (column: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <FormField
      size="medium"
      hint={
        isCdcSource
          ? t("registerTableForm.watermarkHintOptional")
          : t("registerTableForm.watermarkHintRequired")
      }
    >
      <Select
        label={t("registerTableForm.watermarkLabel")}
        placeholder={
          isCdcSource
            ? t("registerTableForm.watermarkNoneTriggers")
            : t("registerTableForm.watermarkNoneSubscriptions")
        }
        data={columns
          .filter((c) => c.selected && isWatermarkEligible(c.dataType))
          .map((c) => ({ value: c.name, label: `${c.name} (${c.dataType})` }))}
        value={value || null}
        onChange={(v) => onChange(v ?? "")}
        disabled={columns.length === 0}
        clearable
        data-testid="register-table-watermark-select"
      />
    </FormField>
  );
}
