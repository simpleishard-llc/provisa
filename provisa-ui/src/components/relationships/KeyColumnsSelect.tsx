// Copyright (c) 2026 Kenneth Stott
// Canary: afe6bb80-227e-4c52-a939-bb5cb4578be9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { DataMultiSelect as MultiSelect } from "../Select";
import { FormField } from "../form/FormLayout";
import { keyColumns, type UnpairedKeys } from "./relationship-types";

/** The columns one table joins by, in the order they pair with the other table's: several for a
 * composite key (REQ-1586). The list closes on each pick, as a single select's does. */
export function KeyColumnsSelect({
  label,
  columns,
  value,
  onChange,
  unpaired = null,
  missing = false,
  testId,
}: {
  label: string;
  columns: { value: string; label: string }[];
  /** The columns as the form declares them, separated by commas. */
  value: string;
  onChange: (value: string) => void;
  /** The two ends' lengths when they differ, which the target end says (unpairedKeys). */
  unpaired?: UnpairedKeys | null;
  /** No column is picked, and a save would be refused for it. */
  missing?: boolean;
  testId: string;
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  const selected = keyColumns(value);
  return (
    <FormField size="medium">
      <MultiSelect
        label={label}
        placeholder={selected.length === 0 ? t("addRelationshipForm.selectPlaceholder") : undefined}
        data={columns}
        value={selected}
        onChange={(v) => onChange(v.join(","))}
        dropdownOpened={opened}
        onDropdownOpen={() => setOpened(true)}
        onDropdownClose={() => setOpened(false)}
        onOptionSubmit={() => setOpened(false)}
        searchable
        error={
          unpaired !== null
            ? t("addRelationshipForm.columnsUnpaired", { ...unpaired })
            : missing
              ? t("relationshipSections.chooseColumn")
              : undefined
        }
        data-testid={testId}
      />
    </FormField>
  );
}
