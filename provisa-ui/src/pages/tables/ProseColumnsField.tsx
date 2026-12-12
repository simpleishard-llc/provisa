// Copyright (c) 2026 Kenneth Stott
// Canary: 2c9f6a17-8e4d-4b53-a1d0-5f7b3e9c6248
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { FormField } from "../../components/form/FormLayout";
import { MultiSelect, type MultiSelectOption } from "../../components/MultiSelect";

/** REQ-1923 (amended 2026-12-12): the columns the registration tags natural_language, as their
 * source supplies them; one removed here is registered without the tag. */
export function ProseColumnsField({
  options,
  value,
  onChange,
}: {
  options: MultiSelectOption[];
  value: string[];
  onChange: (columns: string[]) => void;
}) {
  const { t } = useTranslation();
  if (options.length === 0) return null; // the sources of these tables supply none
  return (
    <FormField
      size="long"
      hint={t("proseColumns.hint")}
      docs="ontology/#text-scanning"
      data-testid="register-prose-columns"
    >
      <MultiSelect
        label={t("proseColumns.label")}
        options={options}
        value={value}
        onChange={onChange}
        placeholder={value.length === 0 ? t("proseColumns.none") : undefined}
      />
    </FormField>
  );
}
