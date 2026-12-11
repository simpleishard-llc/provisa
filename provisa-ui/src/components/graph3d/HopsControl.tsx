// Copyright (c) 2026 Kenneth Stott
// Canary: 0760d2d4-17ba-4010-9d0c-0e807582b382
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-11-07, WHAT THE GRAPH DRAWS): a focus or a search draws a neighbourhood,
// to the depth chosen: "Hops from <focus>", each hop a step between terms, then All.

import { Group, SegmentedControl, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { DEPTHS, depthOf, depthValue } from "./hops";

export function HopsControl({
  testId,
  label,
  depth,
  onChange,
}: {
  testId: string;
  label: string;
  depth: number;
  onChange: (depth: number) => void;
}) {
  const { t } = useTranslation();
  return (
    <Group gap={4} wrap="nowrap">
      <Text size="xs" c="dimmed" data-testid={`${testId}-depth-label`}>
        {label}
      </Text>
      <SegmentedControl
        size="xs"
        value={depthValue(depth)}
        onChange={(v) => onChange(depthOf(v))}
        data={DEPTHS.map((d) => ({
          value: depthValue(d),
          label: d === Infinity ? t("graph3d.hopsAll") : String(d),
        }))}
        aria-label={label}
        data-testid={`${testId}-depth`}
      />
    </Group>
  );
}
