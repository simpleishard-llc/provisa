// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 0f46e04c-fee5-448e-a0dd-f682e4a2bbca
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05 and 2026-12-17): a graph's Include checkbox -- parameterized
// tables, views -- its label ending in how many it left out, "(2)", so nothing is silently missing.
// (Amended 2026-12-24, AN OPTION WITH NOTHING TO SHOW IS NOT DRAWN:) with none of its kind in the
// graph, no checkbox.

import { Checkbox, Group } from "@mantine/core";
import { useTranslation } from "react-i18next";

export function IncludeToggle({
  testId,
  what,
  label,
  held,
  include,
  onChange,
  hidden,
}: {
  testId: string;
  /** What it includes, in its test id: ``<testId>-include-<what>``. */
  what: string;
  /** The checkbox's label key. */
  label: string;
  /** Whether the graph has any of them, drawn or left out: the same with the box on or off. */
  held: boolean;
  include: boolean;
  onChange: (include: boolean) => void;
  /** How many the graph left out. */
  hidden: number;
}) {
  const { t } = useTranslation();
  if (!held) return null;
  return (
    <Group h={30} wrap="nowrap">
      <Checkbox
        size="xs"
        label={!include && hidden > 0 ? `${t(label)} (${hidden})` : t(label)}
        checked={include}
        onChange={(e) => onChange(e.currentTarget.checked)}
        data-testid={`${testId}-include-${what}`}
      />
    </Group>
  );
}
