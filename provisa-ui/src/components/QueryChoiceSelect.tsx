// Copyright (c) 2027 Kenneth Stott
// Canary: 435de623-671e-4c38-9936-4a392b1b4b3f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Group } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { QueryChoice } from "../api/queryChoices";
import { HelpBubble } from "./HelpBubble";
import { Select } from "./Select";

/** REQ-603: what an answer's queries may use, with its (?) saying what each choice allows. */
export function QueryChoiceSelect({
  value,
  options,
  onChange,
  size,
  saves,
  disabled = false,
  testId,
}: {
  value: QueryChoice;
  /** Those offered: any join only to a role that may bypass approved relationships. */
  options: QueryChoice[];
  onChange: (choice: QueryChoice) => void;
  size: "xs" | "sm";
  /** Whether a choice is saved as it is made, which Polly asks before. */
  saves: boolean;
  disabled?: boolean;
  testId: string;
}) {
  const { t } = useTranslation();
  const label = t("queryChoice.label");
  return (
    <Group gap={4} wrap="nowrap" style={{ minWidth: 0 }}>
      <Select
        aria-label={label}
        size={size}
        w={190}
        // Beside Polly the bar that holds it may be narrower than it is.
        style={{ flexShrink: 1, minWidth: 0 }}
        data={options.map((o) => ({ value: o, label: t(`queryChoice.${o}`) }))}
        value={value}
        allowDeselect={false}
        disabled={disabled}
        onChange={(v) => onChange(v as QueryChoice)}
        data-testid={testId}
        data-changes={saves ? "true" : "false"}
      />
      <HelpBubble
        title={label}
        paragraphs={options.map((o) => t(`queryChoice.${o}_help`))}
        ariaLabel={t("queryChoice.help")}
        testId={`${testId}-help`}
        docs="features/#natural-language-query"
      />
    </Group>
  );
}
