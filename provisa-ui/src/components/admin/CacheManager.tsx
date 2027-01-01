// Copyright (c) 2026 Kenneth Stott
// Canary: a8e46a16-e119-41fb-96ab-bdbd3e691995
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Group,
  SimpleGrid,
  Stack,
  Table,
  Tabs,
  Text,
} from "@mantine/core";
import { entityName } from "../entityName";
import { PageLoading } from "../PageLoading";
import { usePurgeCache, useTables } from "../../hooks/useAdminQueries";
import { useAuth } from "../../context/AuthContext";
import { cacheTabsFor, type CacheTabKey } from "./cacheTabs";
import { VersionLogSettings } from "./VersionLogSettings";
import {
  useCacheStats,
  useCacheTableStats,
  useHotTables,
  useMaterializeStoreInfo,
  useMVList,
  usePurgeCacheByTable,
  useRefreshMV,
  useToggleMV,
} from "../../hooks/useAdminOpsQueries";
import { HotTablesSettingsPanel, ResponseCacheSettingsPanel } from "./CacheStorageTab";
import { RedirectSettingsCard } from "./settingsCards";
import { FilterInput } from "./FilterInput";
import { useRegionChoices } from "../../hooks/useRegionQueries";
import { useRegionSelection } from "../../hooks/useRegionSelection";
import { filterByRegion } from "../../hooks/regionFilter";
import { RegionSelector } from "../RegionSelector";
import { displayMvName } from "./mvDisplay";
import { ListActions, ListActionsHead, ListRow } from "../list/ListTable";
import { SortGroupTable } from "../list/SortGroupTable";
import { FormFooter } from "../form/FormLayout";
import { Tip } from "../Tip";
import { Power, PowerOff, RefreshCw } from "lucide-react";
import { matchesQuery } from "../../lib/searchItems";

function fmtBytes(n: number | null, unknown: string): string {
  if (n == null) return unknown;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

// REQ-1349: "redirect" sits here because a redirected result IS a cached result handed back as a
// URL — the org setting that governs it belongs beside the response cache it is cut from, not on
// the Admin overview. REQ-1327: the deployment's store settings are on the Platform page; which
// tabs a caller is offered is cacheTabsFor's.

const MV_STATUS_COLOR: Record<string, string> = {
  fresh: "green",
  stale: "yellow",
  refreshing: "blue",
  disabled: "gray",
};

function StatCard({ value, label }: { value: string | number; label: string }) {
  return (
    <Card withBorder padding="sm" radius="md" data-testid="stat-card">
      <Text fw={700} size="lg">
        {value}
      </Text>
      <Text size="xs" c="dimmed">
        {label}
      </Text>
    </Card>
  );
}

export function CacheManager() {
  const { t } = useTranslation();
  const { capabilities, demonstrated } = useAuth();
  const tabs = cacheTabsFor(capabilities, demonstrated);
  const [chosen, setChosen] = useState<CacheTabKey | null>(null);
  // A role switch can take the chosen tab away.
  const tab = chosen !== null && tabs.includes(chosen) ? chosen : tabs[0];
  return (
    <div>
      <Tabs value={tab} onChange={(v) => setChosen(v as CacheTabKey)} mb="md">
        <Tabs.List>
          {tabs.map((k) => (
            <Tabs.Tab key={k} value={k} data-testid={`cache-tab-${k}`}>
              {t(`cacheManager.tabs.${k}`)}
            </Tabs.Tab>
          ))}
        </Tabs.List>
      </Tabs>
      {tab === "response" && <ResponseCacheTab />}
      {tab === "hot" && <HotTablesTab />}
      {tab === "materialized" && <MaterializedStoreTab />}
      {tab === "redirect" && <RedirectSettingsCard />}
    </div>
  );
}

function ResponseCacheTab() {
  const { t } = useTranslation();
  const unknown = t("cacheManager.response.unknown");
  const { cacheStats: stats, refetch: refetchStats } = useCacheStats();
  const { cacheTableStats, refetch: refetchTableStats } = useCacheTableStats();
  const { tables } = useTables({ inPage: true, columns: false });
  const entriesByTable = new Map(cacheTableStats.map((s) => [s.tableId, s.cachedEntries]));
  const { purgeCache } = usePurgeCache();
  const { purgeCacheByTable } = usePurgeCacheByTable();
  const [purging, setPurging] = useState(false);
  const [msg, setMsg] = useState("");
  const [tableSearch, setTableSearch] = useState("");
  const handlePurgeAll = async () => {
    setPurging(true);
    setMsg("");
    try {
      const result = await purgeCache();
      setMsg(result.message);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
      return;
    } finally {
      setPurging(false);
    }
    await refetchStats();
    await refetchTableStats();
  };

  const handlePurgeTable = async (tableId: number, tableName: string) => {
    setMsg("");
    const result = await purgeCacheByTable(tableId);
    setMsg(`${tableName}: ${result.message}`);
    await refetchStats();
    await refetchTableStats();
  };

  if (!stats) return <PageLoading message={t("cacheManager.response.loading")} />;

  const hitRate =
    stats.hitCount + stats.missCount > 0
      ? ((stats.hitCount / (stats.hitCount + stats.missCount)) * 100).toFixed(1)
      : unknown;

  // Logical cached-result count. stats.totalKeys is a raw Redis DBSIZE (data + :meta
  // per entry + one table-index set per referenced table), so it overcounts entries by
  // a non-constant factor. The per-table index sums to the real entry total.
  const totalEntries = cacheTableStats.reduce((n, s) => n + s.cachedEntries, 0);

  const isRedis = stats.storeType === "redis";
  // "memory" = embedded fakeredis: an enabled store, just without Redis INFO metrics.
  const isEnabled = stats.storeType !== "noop";
  const memUsed = fmtBytes(stats.usedMemoryBytes, unknown);
  const memPct =
    stats.usedMemoryBytes != null && stats.maxMemoryBytes
      ? ` / ${((stats.usedMemoryBytes / stats.maxMemoryBytes) * 100).toFixed(0)}%`
      : "";

  // Hide Provisa's own internal catalog (meta/ops system views) — matches TablesPage.
  const userTables = tables.filter(
    (tbl) => tbl.sourceId !== "provisa-admin" && tbl.sourceId !== "provisa-otel",
  );
  const filtered = userTables.filter((tbl) =>
    // Every text a table's row shows.
    matchesQuery(
      [tbl.alias || tbl.tableName, tbl.domainId, String(entriesByTable.get(tbl.id) ?? 0)],
      tableSearch,
    ),
  );

  return (
    <Stack gap="md">
      {!isEnabled && (
        <Alert color="yellow" data-testid="response-cache-disabled-banner">
          {t("cacheManager.response.disabledBanner", { storeType: stats.storeType })}
        </Alert>
      )}
      {/* Redis's twelve cards in full rows of four: in six columns the memory card's value and the
          longer translated labels wrap at 1280. */}
      <SimpleGrid cols={{ base: 2, sm: 3, md: isRedis ? 4 : 5 }}>
        <StatCard value={totalEntries} label={t("cacheManager.response.cachedEntries")} />
        <StatCard value={`${hitRate}%`} label={t("cacheManager.response.hitRate")} />
        <StatCard value={stats.hitCount} label={t("cacheManager.response.hits")} />
        <StatCard value={stats.missCount} label={t("cacheManager.response.misses")} />
        <StatCard value={stats.storeType} label={t("cacheManager.response.store")} />
        {isRedis && (
          <>
            <StatCard value={stats.totalKeys} label={t("cacheManager.response.redisKeysRaw")} />
            <StatCard value={`${memUsed}${memPct}`} label={t("cacheManager.response.memory")} />
            <StatCard
              value={stats.evictedKeys ?? unknown}
              label={t("cacheManager.response.evicted")}
            />
            <StatCard
              value={stats.skippedWrites ?? unknown}
              label={t("cacheManager.response.skippedWrites")}
            />
            <StatCard
              value={stats.expiredKeys ?? unknown}
              label={t("cacheManager.response.expired")}
            />
            <StatCard
              value={stats.connectedClients ?? unknown}
              label={t("cacheManager.response.clients")}
            />
            <StatCard
              value={stats.opsPerSec ?? unknown}
              label={t("cacheManager.response.opsPerSec")}
            />
          </>
        )}
      </SimpleGrid>

      <ResponseCacheSettingsPanel />

      {tables.length > 0 && (
        <Stack gap="sm">
          <Group gap="sm" align="center">
            <FilterInput
              value={tableSearch}
              onChange={(v) => {
                setTableSearch(v);
              }}
              placeholder={t("cacheManager.response.filterPlaceholder")}
            />
            {msg && (
              <Text size="sm" c="dimmed" data-testid="response-cache-msg">
                {msg}
              </Text>
            )}
            <Button
              data-changes="true"
              color="red"
              variant="light"
              onClick={handlePurgeAll}
              disabled={purging}
              data-testid="purge-all-cache-btn"
            >
              {purging ? t("cacheManager.response.purging") : t("cacheManager.response.purgeAll")}
            </Button>
          </Group>
          <SortGroupTable
            testPrefix="cache-tables"
            testId="cache-tables-list"
            emptyTestId="cache-tables-empty"
            // The list shows only once there are tables: an empty one is the filter's.
            empty={t("cacheManager.response.noMatch")}
            rows={filtered}
            columns={[
              {
                key: "table",
                label: t("cacheManager.response.table"),
                sortValue: (x) => x.alias || x.tableName,
              },
              {
                key: "domain",
                label: t("cacheManager.response.domain"),
                sortValue: (x) => x.domainId ?? "",
                groupValue: (x) => x.domainId ?? "",
              },
              {
                key: "entries",
                label: t("cacheManager.response.cachedEntries"),
                sortValue: (x) => entriesByTable.get(x.id) ?? 0,
              },
            ]}
            headers={[{ col: "table" }, { col: "domain" }, { col: "entries" }, ""]}
            colSpan={4}
            rowKey={(tbl) => tbl.id}
            render={(tbl) => (
              <ListRow key={tbl.id}>
                <Table.Td>{tbl.alias || tbl.tableName}</Table.Td>
                <Table.Td>{entityName("domain", tbl.domainId)}</Table.Td>
                <Table.Td>{entriesByTable.get(tbl.id) ?? 0}</Table.Td>
                <Table.Td>
                  <Button
                    data-changes="true"
                    size="xs"
                    variant="subtle"
                    onClick={() => handlePurgeTable(tbl.id, tbl.tableName)}
                    data-testid={`purge-table-btn-${tbl.id}`}
                  >
                    {t("cacheManager.response.purgeTable")}
                  </Button>
                </Table.Td>
              </ListRow>
            )}
          />
        </Stack>
      )}
    </Stack>
  );
}

/** Exported for its component test. */
export function HotTablesTab() {
  const { t } = useTranslation();
  const unknown = t("cacheManager.hot.unknown");
  const { hotTables } = useHotTables();
  const loaded = hotTables.filter((h) => h.kind === "hot");
  // REQ-826: past their Hot threshold — served from a replica, or read live while it is built.
  const busy = hotTables.filter((h) => h.kind === "replica" || h.kind === "replica_building");
  const candidates = hotTables.filter((h) => h.kind === "hot_candidate");
  const totalRows = [...loaded, ...busy].reduce((n, h) => n + h.rowCount, 0);
  // REQ-1922: the shared region selector filters the list (the stat totals stay whole-estate).
  const { regions, connected, error: regionError } = useRegionChoices();
  const [regionSel, setRegionSel] = useRegionSelection(regions, connected);
  const hasRegions = regions.length > 0;
  const { visible: shownHot, hidden: hotHidden } = filterByRegion(
    hotTables,
    regionSel,
    connected,
    (h) => h.region ?? null,
  );
  type HotRow = (typeof hotTables)[number];
  return (
    <Stack gap="md">
      <Text size="sm" c="dimmed">
        {t("cacheManager.hot.description")}
      </Text>
      <Text size="sm" c="dimmed">
        {t("cacheManager.hot.busyDescription")}
      </Text>
      <SimpleGrid cols={{ base: 2, sm: 4 }}>
        <StatCard value={loaded.length} label={t("cacheManager.hot.hotTables")} />
        <StatCard value={busy.length} label={t("cacheManager.hot.busyReplicas")} />
        <StatCard value={candidates.length} label={t("cacheManager.hot.hotCandidates")} />
        <StatCard value={totalRows} label={t("cacheManager.hot.cachedRows")} />
      </SimpleGrid>
      <RegionSelector
        regions={regions}
        connected={connected}
        value={regionSel}
        onChange={setRegionSel}
        hidden={hotHidden}
        error={regionError}
      />
      {hotTables.length === 0 ? (
        <Text c="dimmed">{t("cacheManager.hot.empty")}</Text>
      ) : (
        <SortGroupTable
          testPrefix="cache-hot"
          rows={shownHot}
          columns={[
            { key: "table", label: t("cacheManager.hot.table"), sortValue: (h) => h.tableName },
            {
              key: "catalog",
              label: t("cacheManager.hot.catalog"),
              sortValue: (h) => h.catalog,
              groupValue: (h) => h.catalog,
            },
            {
              key: "schema",
              label: t("cacheManager.hot.schema"),
              sortValue: (h) => h.schemaName,
              groupValue: (h) => h.schemaName,
            },
            // REQ-1922: the table's region, when the platform declares regions.
            ...(hasRegions
              ? [
                  {
                    key: "region",
                    label: t("regionSelector.columnHeader"),
                    sortValue: (h: HotRow) => h.region ?? "",
                    groupValue: (h: HotRow) => h.region ?? t("regionSelector.noRegion"),
                  },
                ]
              : []),
            { key: "rows", label: t("cacheManager.hot.rows"), sortValue: (h) => h.rowCount },
            {
              key: "kind",
              label: t("cacheManager.hot.kind"),
              sortValue: (h) => t(`cacheManager.hot.kind_${h.kind}`),
              groupValue: (h) => t(`cacheManager.hot.kind_${h.kind}`),
            },
          ]}
          headers={[
            { col: "table" },
            { col: "catalog" },
            { col: "schema" },
            ...(hasRegions ? [{ col: "region" }] : []),
            { col: "rows" },
            { col: "kind" },
          ]}
          colSpan={hasRegions ? 6 : 5}
          rowKey={(h) => `${h.kind}:${h.catalog}.${h.schemaName}.${h.tableName}`}
          render={(h) => (
            <ListRow key={`${h.kind}:${h.catalog}.${h.schemaName}.${h.tableName}`}>
              <Table.Td>{h.tableName}</Table.Td>
              <Table.Td>{h.catalog}</Table.Td>
              <Table.Td>{h.schemaName}</Table.Td>
              {hasRegions && <Table.Td>{h.region ?? t("regionSelector.noRegion")}</Table.Td>}
              {/* A candidate has nothing mirrored yet, and a replica still being built has
                    nothing to read yet: neither has a row count to report. */}
              <Table.Td>
                {h.kind === "hot_candidate" || h.kind === "replica_building" ? unknown : h.rowCount}
              </Table.Td>
              <Table.Td>{t(`cacheManager.hot.kind_${h.kind}`)}</Table.Td>
            </ListRow>
          )}
        />
      )}
      <HotTablesSettingsPanel />
    </Stack>
  );
}

export function MaterializedStoreTab() {
  const { t } = useTranslation();
  const unknown = t("cacheManager.materialized.unknown");
  const navigate = useNavigate();
  const { materializeStoreInfo: info } = useMaterializeStoreInfo();
  const { mvList } = useMVList();
  const { refreshMV } = useRefreshMV();
  const { toggleMV } = useToggleMV();
  const [refreshing, setRefreshing] = useState<string | null>(null);

  // Why the last refresh did not start: the server's refusal, or the error it raised.
  const [refreshMsg, setRefreshMsg] = useState("");
  const handleRefresh = async (id: string, full = false) => {
    setRefreshing(id);
    setRefreshMsg("");
    try {
      const result = await refreshMV(id, full);
      if (!result.success) setRefreshMsg(result.message);
    } catch (e) {
      setRefreshMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setRefreshing(null);
    }
  };

  return (
    <Stack gap="md">
      <Text size="sm" c="dimmed">
        {t("cacheManager.materialized.description")}
      </Text>
      {refreshMsg && (
        <Alert color="red" data-testid="mv-refresh-error">
          {refreshMsg}
        </Alert>
      )}
      <SimpleGrid cols={{ base: 2, sm: 2 }}>
        <StatCard
          value={info?.engineName ?? unknown}
          label={t("cacheManager.materialized.federationEngine")}
        />
        <StatCard
          value={info?.mvCount ?? unknown}
          label={t("cacheManager.materialized.materializedViews")}
        />
      </SimpleGrid>
      {info?.storeRef && (
        <Text size="sm" c="dimmed">
          {t("cacheManager.materialized.storeLabel")} <code>{info.storeRef}</code>
        </Text>
      )}
      <FormFooter>
        <Button variant="light" onClick={() => navigate("/sql")} data-testid="mv-view-btn">
          {t("cacheManager.materialized.viewButton")}
        </Button>
      </FormFooter>
      {mvList.length === 0 ? (
        <Text c="dimmed">{t("cacheManager.materialized.empty")}</Text>
      ) : (
        <div className="card-table-scroll">
          <SortGroupTable
            testPrefix="cache-mv"
            rows={mvList}
            columns={[
              {
                key: "view",
                label: t("cacheManager.materialized.view"),
                sortValue: (mv) => displayMvName(mv.id),
              },
              {
                key: "sourceTables",
                label: t("cacheManager.materialized.sourceTables"),
                sortValue: (mv) => mv.sourceTables.join(", "),
              },
              {
                key: "target",
                label: t("cacheManager.materialized.target"),
                sortValue: (mv) => mv.targetTable,
              },
              {
                key: "status",
                label: t("cacheManager.materialized.status"),
                sortValue: (mv) => mv.status,
                groupValue: (mv) => mv.status,
              },
              {
                key: "rows",
                label: t("cacheManager.materialized.rows"),
                sortValue: (mv) => mv.rowCount ?? 0,
              },
              {
                key: "lastRefresh",
                label: t("cacheManager.materialized.lastRefresh"),
                sortValue: (mv) => mv.lastRefreshAt ?? 0,
              },
              {
                key: "interval",
                label: t("cacheManager.materialized.interval"),
                sortValue: (mv) => mv.refreshInterval,
              },
            ]}
            headers={[
              { col: "view" },
              { col: "sourceTables" },
              { col: "target" },
              { col: "status" },
              { col: "rows" },
              { col: "lastRefresh" },
              { col: "interval" },
              t("cacheManager.materialized.error"),
              <ListActionsHead key="actions" />,
            ]}
            colSpan={9}
            rowKey={(mv) => mv.id}
            render={(mv) => (
              <ListRow key={mv.id}>
                <Table.Td>
                  {/* Show the user's alias; mv.id stays the action key below. A table's version
                      log is named for its table. */}
                  {mv.versionLogOf ? (
                    t("cacheManager.materialized.versionLog", { table: mv.versionLogOf })
                  ) : (
                    <code>{displayMvName(mv.id)}</code>
                  )}
                </Table.Td>
                <Table.Td>{mv.sourceTables.join(", ")}</Table.Td>
                <Table.Td>
                  <code>{mv.targetTable}</code>
                </Table.Td>
                <Table.Td>
                  <Badge color={MV_STATUS_COLOR[mv.status] ?? "gray"} variant="light">
                    {mv.status}
                  </Badge>
                </Table.Td>
                <Table.Td>{mv.rowCount ?? unknown}</Table.Td>
                <Table.Td>
                  {mv.lastRefreshAt
                    ? new Date(mv.lastRefreshAt * 1000).toLocaleTimeString()
                    : t("cacheManager.materialized.never")}
                </Table.Td>
                <Table.Td>{mv.refreshInterval}s</Table.Td>
                {/* One line, cut: the whole error is in the cell's tip. */}
                <Table.Td c="red" data-list-one-line="">
                  {mv.lastError || ""}
                </Table.Td>
                <ListActions>
                  <Group gap={4} wrap="nowrap">
                    <Tip
                      text={
                        refreshing === mv.id
                          ? t("cacheManager.materialized.refreshing")
                          : t("cacheManager.materialized.refresh")
                      }
                      named
                    >
                      <ActionIcon
                        data-changes="true"
                        variant="subtle"
                        onClick={() => handleRefresh(mv.id)}
                        disabled={refreshing === mv.id}
                        data-testid={`mv-refresh-btn-${mv.id}`}
                      >
                        <RefreshCw size={16} />
                      </ActionIcon>
                    </Tip>
                    {mv.versionLogOf ? (
                      // A version log is kept as its table declares: here only its capture
                      // settings, and a full capture, which records what the table deleted.
                      <VersionLogSettings
                        log={mv}
                        capturing={refreshing === mv.id}
                        onFullCapture={() => handleRefresh(mv.id, true)}
                      />
                    ) : (
                      <Tip
                        text={
                          mv.enabled
                            ? t("cacheManager.materialized.disable")
                            : t("cacheManager.materialized.enable")
                        }
                        named
                      >
                        <ActionIcon
                          data-changes="true"
                          variant="subtle"
                          onClick={() => toggleMV(mv.id, !mv.enabled)}
                          data-testid={`mv-toggle-btn-${mv.id}`}
                        >
                          {mv.enabled ? <PowerOff size={16} /> : <Power size={16} />}
                        </ActionIcon>
                      </Tip>
                    )}
                  </Group>
                </ListActions>
              </ListRow>
            )}
          />
        </div>
      )}
    </Stack>
  );
}
