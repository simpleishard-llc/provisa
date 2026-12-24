// Copyright (c) 2026 Kenneth Stott
// Canary: 23a5aabb-3866-4105-a64d-56a1b8fb7f01
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { ActionIcon } from "@mantine/core";
import { ChevronDown, ChevronRight } from "lucide-react";

/**
 * The chevron that opens a row of a list to the rows under it. For a list whose rows are not each a
 * panel (`Collapsibles`): one that draws only the rows in view, or whose row holds links of its own
 * beside the chevron, so the whole row can't be the button.
 */
export function RowToggle({
  open,
  label,
  onToggle,
  testId,
}: {
  open: boolean;
  /** What a press does, naming the row. */
  label: string;
  onToggle: () => void;
  testId: string;
}) {
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <ActionIcon
      variant="subtle"
      color="gray"
      size="xs"
      aria-label={label}
      aria-expanded={open}
      onClick={onToggle}
      data-testid={testId}
    >
      <Chevron size={14} aria-hidden />
    </ActionIcon>
  );
}
