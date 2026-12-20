// Copyright (c) 2026 Kenneth Stott
// Canary: 5b9cbead-3445-4d74-96f2-c8bbbf0f068c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: the one header of every work surface (lib/workSurfaces.ts). It starts with the
// same head as every other page, its icon, its name and the (?) help (PageTitle, in div.page-header,
// styled the same); the surface's status chip follows on that row and its primary action stands at
// the right. No breadcrumb: the navbar already shows the section. workSurfaceHeaderGuard.test.ts
// fails a work surface that heads itself another way.

import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { Badge, Group } from "@mantine/core";
import type { MantineColor } from "@mantine/core";
import { PageTitle } from "./PageTitle";

export interface WorkSurfaceStatus {
  label: string;
  color: MantineColor;
}

/** The page head's three tracks: the title, then the chip beside it, then the action at the right.
 *  A work surface has no list filter, so the chip takes the place the filter takes elsewhere. */
const TRACKS = { gridTemplateColumns: "auto auto 1fr" } as const;

export function WorkSurfaceHeader({
  icon,
  title,
  status,
  action,
}: {
  /** The page's icon, the one the page drew in its title. */
  icon: LucideIcon;
  /** The page's name. */
  title: string;
  /** The surface's state, shown as a chip after the title. */
  status: WorkSurfaceStatus;
  /** The primary action, at the right of the row. */
  action: ReactNode;
}) {
  return (
    <div className="page-header" style={TRACKS} data-testid="work-surface-header">
      <PageTitle icon={icon}>{title}</PageTitle>
      <Badge variant="light" color={status.color} data-testid="work-surface-status">
        {status.label}
      </Badge>
      <Group
        className="page-actions"
        gap="xs"
        wrap="nowrap"
        justify="flex-end"
        data-testid="work-surface-action"
      >
        {action}
      </Group>
    </div>
  );
}
