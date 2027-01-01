// Copyright (c) 2026 Kenneth Stott
// Canary: 9e737bb8-78e2-4466-b29b-75250708e476
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import { FormField } from "../../components/form/FormLayout";
import type { Source } from "../../types/admin";
import { freshnessGuaranteeText } from "./freshnessGuarantee";

/** REQ-860: whether a read of the table past its freshness waits for the refresh. */
export function FreshnessGuaranteeField({
  value,
  source,
  onChange,
}: {
  value: boolean | null;
  source: Source | undefined;
  onChange: (value: boolean | null) => void;
}) {
  const { t } = useTranslation();
  return (
    <FormField
      size="medium"
      docs="configuration/#freshness-and-load-who-decides"
      help={t("landingScope.guaranteeHelp")}
    >
      <Select
        label={t("sourceFormFieldsExtended.freshnessGate")}
        data={[
          { value: "source", label: freshnessGuaranteeText(t, null, source) },
          { value: "on", label: t("landingScope.guaranteeOn") },
          { value: "off", label: t("landingScope.guaranteeOff") },
        ]}
        value={value === null ? "source" : value ? "on" : "off"}
        onChange={(next) => onChange(next === "source" ? null : next === "on")}
        allowDeselect={false}
        data-testid="table-freshness-guarantee-select"
      />
    </FormField>
  );
}
