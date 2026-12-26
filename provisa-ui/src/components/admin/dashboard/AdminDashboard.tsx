// Copyright (c) 2026 Kenneth Stott
// Canary: 3b9f0c64-8d2e-4a71-b6c5-e1d4a7f2c938
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428: the Admin Dashboard at a glance. Titled with a one-line description of what it shows,
// with a 24 h | 7 d | 30 d period switch that sets the period of every card that reports change
// or use. Top to bottom: Needs attention (absent when nothing does), System health, Model, Use,
// then the MCP server panel, collapsed.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Settings } from "lucide-react";
import { Group, SegmentedControl, Stack, Text } from "@mantine/core";
import { PageTitle } from "../../PageTitle";
import { CollapsibleItem, Collapsibles } from "../../collapsible/Collapsible";
import { McpServerTab } from "../McpServerTab";
import { DASHBOARD_PERIODS, type DashboardPeriod } from "../../../api/admin";
import { NeedsAttention } from "./NeedsAttention";
import { HealthTiles } from "./HealthTiles";
import { ModelCards, type ModelCounts } from "./ModelCards";
import { UseCards } from "./UseCards";

export function AdminDashboard({ title, counts }: { title: string; counts: ModelCounts }) {
  const { t } = useTranslation();
  const [period, setPeriod] = useState<DashboardPeriod>("24h");
  return (
    <>
      <div className="page-header">
        <PageTitle icon={Settings}>{title}</PageTitle>
        <Group
          className="page-actions"
          gap="xs"
          wrap="nowrap"
          justify="flex-end"
          style={{ gridColumn: 3 }}
        >
          <SegmentedControl
            size="xs"
            value={period}
            onChange={(value) => setPeriod(value as DashboardPeriod)}
            data={DASHBOARD_PERIODS.map((p) => ({
              value: p,
              label: t(`adminDashboard.period.${p}`),
            }))}
            aria-label={t("adminDashboard.periodLabel")}
            data-testid="dashboard-period"
          />
        </Group>
      </div>
      <Stack gap="lg" data-testid="admin-dashboard">
        <Text c="dimmed" data-testid="dashboard-description">
          {t("adminDashboard.description")}
        </Text>
        <NeedsAttention />
        <HealthTiles />
        <ModelCards counts={counts} />
        <UseCards period={period} />
        <Collapsibles id="admin.dashboard.mcp-server" testId="mcp-server-panel">
          <CollapsibleItem value="mcp" defaultOpen={false} title={t("navBar.itemMcpServer")}>
            <McpServerTab />
          </CollapsibleItem>
        </Collapsibles>
      </Stack>
    </>
  );
}
