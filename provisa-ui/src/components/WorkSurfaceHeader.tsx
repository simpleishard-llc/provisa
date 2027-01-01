// Copyright (c) 2026 Kenneth Stott
// Canary: 5b9cbead-3445-4d74-96f2-c8bbbf0f068c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: the one header of every work surface (lib/workSurfaces.ts). It is the header of
// every other page (div.page-header): the surface's status chip in the middle, where a list page has
// its filter and pills, and its primary action at the right. No page title (amended 2026-12-24): the
// page's (?) help is at the foot of the section's list. No breadcrumb: the navbar already shows the
// section. workSurfaceHeaderGuard.test.ts fails a work surface that heads itself another way.

import type { ReactNode } from "react";
import { Badge, Group } from "@mantine/core";
import type { MantineColor } from "@mantine/core";

export interface WorkSurfaceStatus {
  label: string;
  color: MantineColor;
}

export function WorkSurfaceHeader({
  open,
  status,
  action,
}: {
  /** What is open on the surface, at the left of the row, where it opens one of many. */
  open?: ReactNode;
  /** The surface's state, shown as a chip in the middle of the row. */
  status: WorkSurfaceStatus;
  /** The primary action, at the right of the row. Several wider than its share of the row go on to
   *  a second line. */
  action: ReactNode;
}) {
  return (
    <div className="page-header" data-testid="work-surface-header">
      {open !== undefined && <div style={{ gridColumn: 1, minWidth: 0 }}>{open}</div>}
      <Badge
        variant="light"
        color={status.color}
        style={{ gridColumn: 2, justifySelf: "center" }}
        data-testid="work-surface-status"
      >
        {status.label}
      </Badge>
      <Group
        className="page-actions"
        gap="xs"
        justify="flex-end"
        style={{ gridColumn: 3 }}
        data-testid="work-surface-action"
      >
        {action}
      </Group>
    </div>
  );
}
