// Copyright (c) 2026 Kenneth Stott
// Canary: d3b97787-354f-4b5b-9a29-89d21358fd5e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import type { ProfilerRowRule } from "../../api/profiler";
import { Group, TextInput } from "@mantine/core";
import { FormField } from "../../components/form/FormLayout";

/** REQ-1934: the row rule each role gets on a profiler's result table, set as it is registered. */
export function ProfilerRowRulesField({
  rules,
  onChange,
}: {
  rules: ProfilerRowRule[];
  onChange: (rules: ProfilerRowRule[]) => void;
}) {
  const { t } = useTranslation();
  return (
    <FormField size="full">
      <fieldset data-testid="register-table-profiler-row-rules">
        <legend>{t("registerTableForm.profilerRowRulesLabel")}</legend>
        {rules.length === 0 && <span>{t("registerTableForm.profilerRowRulesNone")}</span>}
        {rules.map((rule, i) => (
          <Group key={rule.roleId} gap="xs" align="flex-end" wrap="nowrap">
            <TextInput
              label={rule.roleId}
              value={rule.filter}
              onChange={(e) => {
                const filter = e.currentTarget.value;
                onChange(rules.map((r, j) => (j === i ? { ...r, filter } : r)));
              }}
              style={{ flex: 1 }}
              data-testid={`register-table-profiler-row-rule-${rule.roleId}`}
            />
            {/* REQ-2081: what the rule is for; saved with it. */}
            <TextInput
              aria-label={t("securityPage.ruleDescription")}
              value={rule.description}
              onChange={(e) => {
                const description = e.currentTarget.value;
                onChange(rules.map((r, j) => (j === i ? { ...r, description } : r)));
              }}
              style={{ flex: 1 }}
              data-testid={`register-table-profiler-row-rule-description-${rule.roleId}`}
            />
          </Group>
        ))}
      </fieldset>
    </FormField>
  );
}
