// Copyright (c) 2026 Kenneth Stott
// Canary: 38295f0d-fd9a-40c3-aba0-27d3a27ce193
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { Box, Group, Table } from "@mantine/core";
import { PageLoading } from "../PageLoading";
import { useSystemHealth } from "../../hooks/useAdminOpsQueries";
import { CopyButton } from "../CopyButton";
import { ListTable, ListRow } from "../list/ListTable";

// The one protocol name with words to translate; the others are product names.
const CYPHER_OVER_HTTP = "Cypher over HTTP";

// null = neutral/disabled, true = ok, false = down. REQ-2428: the three differ in lightness as well
// as colour (a dark green, a light red ringed in dark red, a pale grey), so they read apart without
// colour vision.
const DOT_LOOK: Record<"ok" | "down" | "off", { background: string; border: string }> = {
  ok: { background: "var(--mantine-color-green-8)", border: "var(--mantine-color-green-9)" },
  down: { background: "var(--mantine-color-red-3)", border: "var(--mantine-color-red-9)" },
  off: { background: "var(--mantine-color-gray-3)", border: "var(--mantine-color-gray-5)" },
};

export function StatusDot({ ok }: { ok: boolean | null }) {
  const state = ok === null ? "off" : ok ? "ok" : "down";
  const look = DOT_LOOK[state];
  return (
    <Box
      component="span"
      aria-hidden="true"
      data-status={state}
      style={{
        display: "inline-block",
        flexShrink: 0,
        width: 10,
        height: 10,
        borderRadius: "50%",
        background: look.background,
        boxShadow: `0 0 0 ${state === "down" ? 2 : 1}px ${look.border}`,
        marginInlineEnd: "0.5rem",
      }}
    />
  );
}

export function SystemHealth() {
  const { t } = useTranslation();
  const { systemHealth: health, refetch } = useSystemHealth();

  useEffect(() => {
    const interval = setInterval(() => refetch(), 10000);
    return () => clearInterval(interval);
  }, [refetch]);

  if (!health) return <PageLoading message={t("systemHealth.loading")} />;

  return (
    <ListTable minWidth={640}>
      <Table.Thead>
        <Table.Tr>
          <Table.Th>{t("systemHealth.colComponent")}</Table.Th>
          <Table.Th>{t("systemHealth.colStatus")}</Table.Th>
          <Table.Th>{t("systemHealth.colDetails")}</Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        <ListRow>
          <Table.Td>{t("systemHealth.federationEngine")}</Table.Td>
          <Table.Td>
            <Group gap={0} wrap="nowrap">
              <StatusDot ok={health.engineConnected} />
              {health.engineConnected
                ? t("systemHealth.connected")
                : t("systemHealth.disconnected")}
            </Group>
          </Table.Td>
          <Table.Td>
            {health.engineConnected
              ? t("systemHealth.workerCount", {
                  count: health.engineWorkerCount,
                  active: health.engineActiveWorkers,
                })
              : ""}
          </Table.Td>
        </ListRow>
        <ListRow>
          <Table.Td>
            {t("systemHealth.metadataDb")}
            {health.metadataDialect ? ` (${health.metadataDialect})` : ""}
          </Table.Td>
          <Table.Td>
            <Group gap={0} wrap="nowrap">
              <StatusDot ok={health.metadataPoolSize < 0 ? null : health.metadataPoolSize > 0} />
              {health.metadataPoolSize < 0
                ? t("systemHealth.unpooled")
                : health.metadataPoolSize > 0
                  ? t("systemHealth.active")
                  : t("systemHealth.noPool")}
            </Group>
          </Table.Td>
          <Table.Td>
            {health.metadataPoolSize < 0
              ? t("systemHealth.poolNotTracked")
              : t("systemHealth.poolConnections", {
                  count: health.metadataPoolSize,
                  idle: health.metadataPoolFree,
                })}
          </Table.Td>
        </ListRow>
        <ListRow>
          <Table.Td>{t("systemHealth.cache")}</Table.Td>
          <Table.Td>
            <Group gap={0} wrap="nowrap">
              <StatusDot ok={health.cacheMode === "disabled" ? null : health.cacheConnected} />
              {health.cacheMode === "disabled"
                ? t("systemHealth.disabled")
                : health.cacheMode === "embedded"
                  ? t("systemHealth.embeddedMemory")
                  : health.cacheConnected
                    ? t("systemHealth.serverConnected")
                    : t("systemHealth.serverUnreachable")}
            </Group>
          </Table.Td>
          <Table.Td>
            {health.cacheMode === "server"
              ? t("systemHealth.redisServer")
              : health.cacheMode === "embedded"
                ? t("systemHealth.fakeredis")
                : ""}
          </Table.Td>
        </ListRow>
        {health.protocols.map((p) => (
          <ListRow key={p.name}>
            <Table.Td>
              {p.name === CYPHER_OVER_HTTP ? t("systemHealth.cypherOverHttp") : p.name}
            </Table.Td>
            <Table.Td>
              <Group gap={0} wrap="nowrap">
                <StatusDot ok={p.status === "disabled" ? null : p.status === "running"} />
                {p.status === "disabled"
                  ? t("systemHealth.disabled")
                  : p.status === "running"
                    ? t("systemHealth.running")
                    : t("systemHealth.unreachable")}
              </Group>
            </Table.Td>
            <Table.Td>
              {p.path != null ? (
                <Group gap={4} wrap="nowrap" my={-6}>
                  {p.path}
                  <CopyButton
                    text={`${window.location.origin}${p.path}`}
                    hint={t("systemHealth.copyUrl")}
                  />
                </Group>
              ) : p.port != null ? (
                t("systemHealth.port", { port: p.port })
              ) : (
                ""
              )}
            </Table.Td>
          </ListRow>
        ))}
        <ListRow>
          <Table.Td>{t("systemHealth.mvRefreshLoop")}</Table.Td>
          <Table.Td>
            <Group gap={0} wrap="nowrap">
              <StatusDot ok={health.mvRefreshLoopRunning} />
              {health.mvRefreshLoopRunning ? t("systemHealth.running") : t("systemHealth.stopped")}
            </Group>
          </Table.Td>
          <Table.Td></Table.Td>
        </ListRow>
      </Table.Tbody>
    </ListTable>
  );
}
