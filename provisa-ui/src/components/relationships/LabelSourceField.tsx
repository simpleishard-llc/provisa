// Copyright (c) 2026 Kenneth Stott
// Canary: 15d8b8ab-a5fe-4b8e-b5dd-d51d877eef60
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { FormField } from "../form/FormLayout";
import { Select } from "../Select";
import type { RelForm } from "./relationship-types";

/** REQ-1586: what a relationship made through a junction is named from. */
export function LabelSourceField({
  form,
  setForm,
  testIdPrefix,
}: {
  form: RelForm;
  setForm: (f: RelForm) => void;
  testIdPrefix: string;
}) {
  const { t } = useTranslation();
  return (
    <FormField size="medium">
      <Select
        label={t("addRelationshipForm.viaLabelSourceLabel")}
        placeholder={t("addRelationshipForm.selectPlaceholder")}
        data={[
          { value: "column", label: t("addRelationshipForm.viaLabelSourceColumn") },
          { value: "table", label: t("addRelationshipForm.viaLabelSourceTable") },
          { value: "fixed", label: t("addRelationshipForm.viaLabelSourceFixed") },
        ]}
        disabled={!form.viaTable}
        value={form.viaLabelSource || null}
        onChange={(v) => setForm({ ...form, viaLabelSource: v ?? "" })}
        data-testid={`${testIdPrefix}-via-label-source`}
      />
    </FormField>
  );
}
