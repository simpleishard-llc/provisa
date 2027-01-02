// Copyright (c) 2026 Kenneth Stott
// Canary: d7839676-fc60-4616-a7fc-5fd3f2cabebb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1375: whether a column derived from a tagged one is given the tag. Only a tag that goes on
// columns can be copied to a derived one, so its form alone shows this.

import { useTranslation } from "react-i18next";
import { Select } from "../Select";
import type { TagCopyRule } from "../../types/admin";
import { FormField } from "../form/FormLayout";

const COPY_RULES: TagCopyRule[] = ["never", "same_values", "any_use"];

export function TagCopyRuleField({
  value,
  onChange,
}: {
  value: TagCopyRule;
  onChange: (rule: TagCopyRule) => void;
}) {
  const { t } = useTranslation();
  return (
    <FormField
      docs="admin/#copying-a-tag-to-derived-columns"
      help={t("tagsTab.copyToDerivedDesc")}
      size="medium"
    >
      <Select
        label={t("tagsTab.copyToDerivedLabel")}
        data={COPY_RULES.map((r) => ({ label: t(`tagsTab.copyToDerived_${r}`), value: r }))}
        value={value}
        allowDeselect={false}
        onChange={(v) => onChange(v as TagCopyRule)}
        data-testid="tags-copy-to-derived"
      />
    </FormField>
  );
}
