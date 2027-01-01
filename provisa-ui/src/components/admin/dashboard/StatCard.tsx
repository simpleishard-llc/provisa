// Copyright (c) 2026 Kenneth Stott
// Canary: 4c8e1a73-2b5f-4d90-a6e7-91f3c0d2b584
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428: one card of the Admin Dashboard. Its label is small capitals over a large figure, then
// what changed over the chosen period in a colour that says whether that is good or bad, then any
// further lines; the whole card leads to where to act on what it counts.

import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Card, Stack, Text } from "@mantine/core";
import type { Change } from "./change";

/** The colour of a change: green when good, red when bad, dimmed when neither. */
function changeColor(good: boolean | null): string {
  if (good === null) return "dimmed";
  return good ? "green.8" : "red.8";
}

export function StatCard({
  label,
  figure,
  to,
  change,
  testId,
  children,
}: {
  label: string;
  figure: ReactNode;
  to: string;
  change?: Change;
  testId: string;
  children?: ReactNode;
}) {
  return (
    <Card
      withBorder
      padding="md"
      component={Link}
      to={to}
      data-testid={testId}
      style={{ textDecoration: "none", color: "inherit" }}
    >
      <Stack gap={4}>
        <Text fz="sm" fw={600} c="dimmed" style={{ fontVariantCaps: "all-small-caps" }}>
          {label}
        </Text>
        <Text fz={28} fw={700} lh={1.1} data-testid={`${testId}-figure`}>
          {figure}
        </Text>
        {change && (
          <Text fz="sm" c={changeColor(change.good)} data-testid={`${testId}-change`}>
            {change.text}
          </Text>
        )}
        {children}
      </Stack>
    </Card>
  );
}
