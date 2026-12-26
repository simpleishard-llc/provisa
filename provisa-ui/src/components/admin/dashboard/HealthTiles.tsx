// Copyright (c) 2026 Kenneth Stott
// Canary: 9a3d6f20-7e1b-4c58-b2a9-5d0e8f4c1a67
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428 (2): one tile per component of the System health table (the federation engine, the
// metadata DB, the cache, the materialized-view refresh loop, and the protocols as one tile naming
// any that are stopped), each with its status dot, a one-line detail and a link to its detail. The
// full table stays reachable below the tiles; the protocols tile opens it.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import { Anchor, Card, Group, SimpleGrid, Stack, Text, Title, UnstyledButton } from "@mantine/core";
import { Link } from "react-router-dom";
import { useSystemHealth } from "../../../hooks/useAdminOpsQueries";
import { SystemHealth, StatusDot } from "../SystemHealth";
import { CollapsibleItem, Collapsibles } from "../../collapsible/Collapsible";
import type { SystemHealth as Health } from "../../../api/admin";

const CYPHER_OVER_HTTP = "Cypher over HTTP";
const FULL_TABLE = "table";

interface Tile {
  key: string;
  name: string;
  ok: boolean | null;
  status: string;
  detail: string;
  /** Where its detail is: a page, or the full table below the tiles. */
  to: string | typeof FULL_TABLE;
}

function tiles(health: Health, t: (key: string, opts?: Record<string, unknown>) => string): Tile[] {
  const pooled = health.metadataPoolSize >= 0;
  const cacheOff = health.cacheMode === "disabled";
  // A disabled protocol is not stopped: only one that should run and cannot be reached is named.
  const enabled = health.protocols.filter((p) => p.status !== "disabled");
  const stopped = enabled.filter((p) => p.status !== "running");
  const protocolName = (name: string) =>
    name === CYPHER_OVER_HTTP ? t("systemHealth.cypherOverHttp") : name;
  return [
    {
      key: "engine",
      name: t("systemHealth.federationEngine"),
      ok: health.engineConnected,
      status: health.engineConnected ? t("systemHealth.connected") : t("systemHealth.disconnected"),
      detail: health.engineConnected
        ? t("systemHealth.workerCount", {
            count: health.engineWorkerCount,
            active: health.engineActiveWorkers,
          })
        : t("adminDashboard.engineDetailDown"),
      to: "/admin/federation-engine",
    },
    {
      key: "metadata",
      name: health.metadataDialect
        ? `${t("systemHealth.metadataDb")} (${health.metadataDialect})`
        : t("systemHealth.metadataDb"),
      ok: pooled ? health.metadataPoolSize > 0 : null,
      status: !pooled
        ? t("systemHealth.unpooled")
        : health.metadataPoolSize > 0
          ? t("systemHealth.active")
          : t("systemHealth.noPool"),
      detail: pooled
        ? t("systemHealth.poolConnections", {
            count: health.metadataPoolSize,
            idle: health.metadataPoolFree,
          })
        : t("systemHealth.poolNotTracked"),
      to: "/admin/regions",
    },
    {
      key: "cache",
      name: t("systemHealth.cache"),
      ok: cacheOff ? null : health.cacheConnected,
      status: cacheOff
        ? t("systemHealth.disabled")
        : health.cacheMode === "embedded"
          ? t("systemHealth.embeddedMemory")
          : health.cacheConnected
            ? t("systemHealth.serverConnected")
            : t("systemHealth.serverUnreachable"),
      detail:
        health.cacheMode === "server"
          ? t("systemHealth.redisServer")
          : health.cacheMode === "embedded"
            ? t("systemHealth.fakeredis")
            : t("adminDashboard.cacheDetailOff"),
      to: "/admin/cache",
    },
    {
      key: "mv",
      name: t("systemHealth.mvRefreshLoop"),
      ok: health.mvRefreshLoopRunning,
      status: health.mvRefreshLoopRunning ? t("systemHealth.running") : t("systemHealth.stopped"),
      detail: t("adminDashboard.mvDetail"),
      to: "/admin/scheduled-tasks",
    },
    {
      key: "protocols",
      name: t("adminDashboard.protocols"),
      ok: enabled.length === 0 ? null : stopped.length === 0,
      status:
        enabled.length === 0
          ? t("systemHealth.disabled")
          : stopped.length === 0
            ? t("systemHealth.running")
            : t("adminDashboard.protocolsStopped", { count: stopped.length }),
      detail:
        stopped.length > 0
          ? stopped.map((p) => protocolName(p.name)).join(", ")
          : t("adminDashboard.protocolsRunning", { count: enabled.length }),
      to: FULL_TABLE,
    },
  ];
}

export function HealthTiles() {
  const { t } = useTranslation();
  const location = useLocation();
  const { systemHealth: health, refetch } = useSystemHealth();
  // /admin/system-health is the table's deep link: it opens the table.
  const [reveal, setReveal] = useState<string | null>(
    location.pathname === "/admin/system-health" ? FULL_TABLE : null,
  );

  useEffect(() => {
    const interval = setInterval(() => refetch(), 10000);
    return () => clearInterval(interval);
  }, [refetch]);

  return (
    <Stack gap="sm" data-testid="dashboard-health">
      <Title order={3}>{t("systemHealth.title")}</Title>
      {health === null ? (
        <Text>{t("systemHealth.loading")}</Text>
      ) : (
        <SimpleGrid cols={{ base: 1, xs: 2, md: 5 }} spacing="md">
          {tiles(health, t).map((tile) => (
            <Card key={tile.key} withBorder padding="md" data-testid={`health-tile-${tile.key}`}>
              <Stack gap={4}>
                <Text fz="sm" fw={600} c="dimmed" style={{ fontVariantCaps: "all-small-caps" }}>
                  {tile.name}
                </Text>
                <Group gap={0} wrap="nowrap" data-testid={`health-tile-${tile.key}-status`}>
                  <StatusDot ok={tile.ok} />
                  <Text fw={600}>{tile.status}</Text>
                </Group>
                <Text fz="sm" c="dimmed" lineClamp={1} title={tile.detail}>
                  {tile.detail}
                </Text>
                {tile.to === FULL_TABLE ? (
                  <UnstyledButton
                    onClick={() => {
                      // Asked again after it was closed: a reveal opens it only when it changes.
                      setReveal(null);
                      requestAnimationFrame(() => setReveal(FULL_TABLE));
                    }}
                    data-testid={`health-tile-${tile.key}-link`}
                  >
                    <Anchor component="span" fz="sm">
                      {t("adminDashboard.details")}
                    </Anchor>
                  </UnstyledButton>
                ) : (
                  <Anchor
                    component={Link}
                    to={tile.to}
                    fz="sm"
                    data-testid={`health-tile-${tile.key}-link`}
                  >
                    {t("adminDashboard.details")}
                  </Anchor>
                )}
              </Stack>
            </Card>
          ))}
        </SimpleGrid>
      )}
      <Collapsibles id="admin.dashboard.health" reveal={reveal} testId="health-table-panel">
        <CollapsibleItem
          value={FULL_TABLE}
          defaultOpen={false}
          title={t("adminDashboard.allComponents")}
        >
          <SystemHealth />
        </CollapsibleItem>
      </Collapsibles>
    </Stack>
  );
}
