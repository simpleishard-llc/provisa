// Copyright (c) 2026 Kenneth Stott
// Canary: e99f76bd-794d-4bc8-9452-7d27d20bca2a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): a graph's one Include
// parameterized tables checkbox, beside its hop control, and how many tables it left out, so
// nothing is silently missing.

import { Checkbox, Group, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";

export function ParameterizedToggle({
  testId,
  include,
  onChange,
  hidden,
}: {
  testId: string;
  include: boolean;
  onChange: (include: boolean) => void;
  /** How many parameterized tables the graph left out. */
  hidden: number;
}) {
  const { t } = useTranslation();
  return (
    <Group gap="xs" h={30} align="center" wrap="nowrap">
      <Checkbox
        size="xs"
        label={t("provisaGraph.includeParameterized")}
        checked={include}
        onChange={(e) => onChange(e.currentTarget.checked)}
        data-testid={`${testId}-include-parameterized`}
      />
      {!include && hidden > 0 && (
        <Text size="xs" c="dimmed" data-testid={`${testId}-parameterized-hidden`}>
          {t("provisaGraph.parameterizedHidden", { n: hidden })}
        </Text>
      )}
    </Group>
  );
}
