// Copyright (c) 2026 Kenneth Stott
// Canary: 5b9cbead-3445-4d74-96f2-c8bbbf0f068c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: the one header of every work surface (lib/workSurfaces.ts). At the left a
// breadcrumb, read from the navigation by the route (section > page, then the object the surface
// shows), the surface's status chip and the page help (?) (rule 8, placement "own"); at the right
// its primary action. workSurfaceHeaderGuard.test.ts fails a work surface that heads itself
// another way.

import type { ReactNode } from "react";
import { Anchor, Badge, Breadcrumbs, Group, Text, Title } from "@mantine/core";
import type { MantineColor } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router-dom";
import { RoutePageHelp } from "./RoutePageHelp";
import { surfaceTrail } from "./surfaceTrail";

export interface WorkSurfaceStatus {
  label: string;
  color: MantineColor;
}

export function WorkSurfaceHeader({
  object,
  status,
  action,
}: {
  /** The object the surface shows, named last in the breadcrumb. */
  object?: string;
  /** The surface's state, shown as a chip beside the breadcrumb. */
  status: WorkSurfaceStatus;
  /** The primary action, at the top right. */
  action: ReactNode;
}) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const { section, page } = surfaceTrail(pathname);
  const heading = (text: string) => (
    <Title order={2} mb={0} lh={1} fz="h3">
      {text}
    </Title>
  );
  return (
    <Group
      justify="space-between"
      align="center"
      wrap="nowrap"
      gap="md"
      mb="sm"
      data-testid="work-surface-header"
    >
      <Group gap="sm" align="center" wrap="nowrap" style={{ minWidth: 0 }}>
        <nav aria-label={t("workSurfaceHeader.breadcrumb")}>
          <Breadcrumbs separatorMargin={6} styles={{ root: { flexWrap: "nowrap" } }}>
            {section !== null && (
              <Text size="sm" c="dimmed">
                {t(section)}
              </Text>
            )}
            {object === undefined ? (
              heading(t(page.labelKey))
            ) : (
              <Anchor component={Link} to={page.to} size="sm">
                {t(page.labelKey)}
              </Anchor>
            )}
            {object !== undefined && heading(object)}
          </Breadcrumbs>
        </nav>
        <Badge variant="light" color={status.color} data-testid="work-surface-status">
          {status.label}
        </Badge>
        <RoutePageHelp placement="own" />
      </Group>
      <Group gap="xs" wrap="nowrap" data-testid="work-surface-action">
        {action}
      </Group>
    </Group>
  );
}
