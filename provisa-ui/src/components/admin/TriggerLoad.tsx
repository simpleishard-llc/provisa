// Copyright (c) 2026 Kenneth Stott
// Canary: 9d3f6b2e-1a84-4c57-b0e9-5c7a2f4d8e16
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2054 (amended 2026-12-16, TRIGGER LOAD): the load view on the Triggers page. Over a chosen
// window, the triggers and the owners that took the most time or CPU, and the runs that overlapped
// another run of their trigger, were skipped because the last run was still going, or waited to
// start. A trigger's row opens its panel above.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Badge, Group, Stack, Table, Text, Title } from "@mantine/core";
import { Select } from "../Select";
import { useTriggerLoad } from "../../hooks/useAdminOpsQueries";
import type { TriggerLoadRun, TriggerLoadTotal } from "../../api/admin";
import { ListEmpty, ListHead, ListItems, ListPager, ListRow, ListTable } from "../list/ListTable";
import { useListSortGroup, type ListColumn } from "../list/useListSortGroup";
import { spanText } from "../../lib/spanText";

/** The windows the server offers (trigger_load.WINDOW_HOURS). */
const WINDOWS = [1, 24, 168, 720] as const;

type RankBy = "time" | "cpu";
type Why = "overlapped" | "skipped" | "waited";

interface NotableRun extends TriggerLoadRun {
  why: Why;
}

const WHY_COLOR: Record<Why, string> = { overlapped: "orange", skipped: "gray", waited: "yellow" };

/** ``nameOf``: a trigger's name, by id, as the list above holds it (null for one it no longer
 * holds). ``onOpen``: open a trigger's panel. */
export function TriggerLoad({
  nameOf,
  onOpen,
}: {
  nameOf: (triggerId: string) => string | null;
  onOpen: (triggerId: string) => void;
}) {
  const { t } = useTranslation();
  const [windowHours, setWindowHours] = useState<number>(24);
  const [rankBy, setRankBy] = useState<RankBy>("time");
  const { load, error } = useTriggerLoad(windowHours, rankBy);

  const ownerText = (kind: string, id: string | null) =>
    kind === "mv"
      ? t("triggerLoad.ownerMv", { id })
      : kind === "bot"
        ? t("triggerLoad.ownerBot", { id })
        : t("triggerLoad.ownerHand");
  const triggerText = (id: string) => nameOf(id) ?? id;
  const windowText = (hours: (typeof WINDOWS)[number]) =>
    hours === 1
      ? t("triggerLoad.windowHour")
      : hours === 24
        ? t("triggerLoad.windowDay")
        : hours === 168
          ? t("triggerLoad.windowWeek")
          : t("triggerLoad.windowMonth");
  const when = (iso: string) => new Date(iso).toLocaleString();
  const whyText = (why: Why) =>
    why === "overlapped"
      ? t("triggerLoad.whyOverlapped")
      : why === "skipped"
        ? t("triggerLoad.whySkipped")
        : t("triggerLoad.whyWaited");

  const triggerColumns: ListColumn<TriggerLoadTotal>[] = [
    {
      key: "trigger",
      label: t("triggerLoad.colTrigger"),
      sortValue: (r) => triggerText(r.triggerId ?? ""),
    },
    {
      key: "owner",
      label: t("triggerLoad.colOwner"),
      sortValue: (r) => ownerText(r.ownerKind, r.ownerId),
      groupValue: (r) => ownerText(r.ownerKind, r.ownerId),
    },
    { key: "runs", label: t("triggerLoad.colRuns"), sortValue: (r) => r.runs },
    { key: "total", label: t("triggerLoad.colTotal"), sortValue: (r) => r.totalMs },
    { key: "cpu", label: t("triggerLoad.colCpu"), sortValue: (r) => r.cpuMs },
    { key: "engine", label: t("triggerLoad.colEngine"), sortValue: (r) => r.engineMs },
    { key: "wait", label: t("triggerLoad.colWait"), sortValue: (r) => r.maxWaitMs },
  ];
  const ownerColumns: ListColumn<TriggerLoadTotal>[] = [
    {
      key: "owner",
      label: t("triggerLoad.colOwner"),
      sortValue: (r) => ownerText(r.ownerKind, r.ownerId),
    },
    { key: "runs", label: t("triggerLoad.colRuns"), sortValue: (r) => r.runs },
    { key: "total", label: t("triggerLoad.colTotal"), sortValue: (r) => r.totalMs },
    { key: "cpu", label: t("triggerLoad.colCpu"), sortValue: (r) => r.cpuMs },
  ];
  const runColumns: ListColumn<NotableRun>[] = [
    {
      key: "trigger",
      label: t("triggerLoad.colTrigger"),
      sortValue: (r) => triggerText(r.triggerId),
    },
    {
      key: "why",
      label: t("triggerLoad.colWhy"),
      sortValue: (r) => whyText(r.why),
      groupValue: (r) => whyText(r.why),
    },
    { key: "started", label: t("triggerLoad.colStarted"), sortValue: (r) => r.startedAt },
    { key: "wait", label: t("triggerLoad.colWaited"), sortValue: (r) => r.waitMs },
    { key: "duration", label: t("triggerLoad.colDuration"), sortValue: (r) => r.durationMs },
  ];
  const notable: NotableRun[] = load
    ? [
        ...load.overlapped.map((r) => ({ ...r, why: "overlapped" as const })),
        ...load.skipped.map((r) => ({ ...r, why: "skipped" as const })),
        ...load.waited.map((r) => ({ ...r, why: "waited" as const })),
      ]
    : [];
  const triggerRows = useListSortGroup(
    load?.topTriggers ?? [],
    triggerColumns,
    "trigger-load-triggers",
  );
  const ownerRows = useListSortGroup(load?.topOwners ?? [], ownerColumns, "trigger-load-owners");
  const runRows = useListSortGroup(notable, runColumns, "trigger-load-runs");

  const runsCell = (r: TriggerLoadTotal) => (
    <Stack gap={2}>
      <Text fz="sm">{r.runs}</Text>
      {(r.skipped > 0 || r.failed > 0) && (
        <Text fz="xs" c="dimmed">
          {t("triggerLoad.runsDetail", { skipped: r.skipped, failed: r.failed })}
        </Text>
      )}
    </Stack>
  );

  return (
    <section data-testid="trigger-load">
      <Title order={3}>{t("triggerLoad.title")}</Title>
      <Text size="sm" c="dimmed" mb="sm">
        {t("triggerLoad.help")}
      </Text>
      <Stack gap="md">
        <Group gap="sm" align="end">
          <Select
            label={t("triggerLoad.windowLabel")}
            data={WINDOWS.map((h) => ({ value: String(h), label: windowText(h) }))}
            value={String(windowHours)}
            onChange={(v) => v !== null && setWindowHours(Number(v))}
            allowDeselect={false}
            w={180}
            data-testid="trigger-load-window"
          />
          <Select
            label={t("triggerLoad.rankLabel")}
            data={[
              { value: "time", label: t("triggerLoad.rankTime") },
              { value: "cpu", label: t("triggerLoad.rankCpu") },
            ]}
            value={rankBy}
            onChange={(v) => v !== null && setRankBy(v as RankBy)}
            allowDeselect={false}
            w={180}
            data-testid="trigger-load-rank"
          />
        </Group>
        {error && (
          <Alert color="red" data-testid="trigger-load-error">
            {t("triggerLoad.loadFailed", { error: error.message })}
          </Alert>
        )}
        {load !== null && (
          <>
            <Title order={4}>{t("triggerLoad.topTriggers")}</Title>
            <ListTable minWidth={720} testId="trigger-load-triggers">
              <ListHead
                sortGroup={triggerRows}
                columns={[
                  { col: "trigger" },
                  { col: "owner" },
                  { col: "runs" },
                  { col: "total" },
                  { col: "cpu" },
                  { col: "engine" },
                  { col: "wait" },
                ]}
              />
              <Table.Tbody>
                {load.topTriggers.length === 0 && (
                  <ListEmpty colSpan={7} testId="trigger-load-triggers-empty">
                    {t("triggerLoad.noRuns")}
                  </ListEmpty>
                )}
                <ListItems
                  state={triggerRows}
                  colSpan={7}
                  rowKey={(r) => r.triggerId ?? ""}
                  render={(r) => {
                    const id = r.triggerId ?? "";
                    return (
                      <ListRow
                        key={id}
                        testId={`trigger-load-trigger-${id}`}
                        onClick={nameOf(id) === null ? undefined : () => onOpen(id)}
                      >
                        <Table.Td>{triggerText(id)}</Table.Td>
                        <Table.Td>{ownerText(r.ownerKind, r.ownerId)}</Table.Td>
                        <Table.Td>{runsCell(r)}</Table.Td>
                        <Table.Td>{spanText(r.totalMs)}</Table.Td>
                        <Table.Td>{spanText(r.cpuMs)}</Table.Td>
                        <Table.Td>{spanText(r.engineMs)}</Table.Td>
                        <Table.Td>{spanText(r.maxWaitMs)}</Table.Td>
                      </ListRow>
                    );
                  }}
                />
              </Table.Tbody>
            </ListTable>
            <ListPager state={triggerRows} />
            <Title order={4}>{t("triggerLoad.topOwners")}</Title>
            <ListTable minWidth={480} testId="trigger-load-owners">
              <ListHead
                sortGroup={ownerRows}
                columns={[{ col: "owner" }, { col: "runs" }, { col: "total" }, { col: "cpu" }]}
              />
              <Table.Tbody>
                {load.topOwners.length === 0 && (
                  <ListEmpty colSpan={4} testId="trigger-load-owners-empty">
                    {t("triggerLoad.noRuns")}
                  </ListEmpty>
                )}
                <ListItems
                  state={ownerRows}
                  colSpan={4}
                  rowKey={(r) => `${r.ownerKind}:${r.ownerId ?? ""}`}
                  render={(r) => (
                    <ListRow
                      key={`${r.ownerKind}:${r.ownerId ?? ""}`}
                      testId={`trigger-load-owner-${r.ownerKind}-${r.ownerId ?? ""}`}
                    >
                      <Table.Td>{ownerText(r.ownerKind, r.ownerId)}</Table.Td>
                      <Table.Td>{runsCell(r)}</Table.Td>
                      <Table.Td>{spanText(r.totalMs)}</Table.Td>
                      <Table.Td>{spanText(r.cpuMs)}</Table.Td>
                    </ListRow>
                  )}
                />
              </Table.Tbody>
            </ListTable>
            <ListPager state={ownerRows} />
            <Title order={4}>{t("triggerLoad.notableRuns")}</Title>
            <ListTable minWidth={640} testId="trigger-load-runs">
              <ListHead
                sortGroup={runRows}
                columns={[
                  { col: "trigger" },
                  { col: "why" },
                  { col: "started" },
                  { col: "wait" },
                  { col: "duration" },
                ]}
              />
              <Table.Tbody>
                {notable.length === 0 && (
                  <ListEmpty colSpan={5} testId="trigger-load-runs-empty">
                    {t("triggerLoad.noNotableRuns")}
                  </ListEmpty>
                )}
                <ListItems
                  state={runRows}
                  colSpan={5}
                  rowKey={(r) => `${r.why}:${r.triggerId}:${r.startedAt}`}
                  render={(r) => (
                    <ListRow
                      key={`${r.why}:${r.triggerId}:${r.startedAt}`}
                      testId={`trigger-load-run-${r.why}-${r.triggerId}`}
                      onClick={nameOf(r.triggerId) === null ? undefined : () => onOpen(r.triggerId)}
                    >
                      <Table.Td>{triggerText(r.triggerId)}</Table.Td>
                      <Table.Td>
                        <Badge variant="light" color={WHY_COLOR[r.why]}>
                          {whyText(r.why)}
                        </Badge>
                      </Table.Td>
                      <Table.Td>{when(r.startedAt)}</Table.Td>
                      <Table.Td>{spanText(r.waitMs)}</Table.Td>
                      <Table.Td>
                        {r.why === "skipped" ? t("triggerLoad.notRun") : spanText(r.durationMs)}
                      </Table.Td>
                    </ListRow>
                  )}
                />
              </Table.Tbody>
            </ListTable>
            <ListPager state={runRows} />
          </>
        )}
      </Stack>
    </section>
  );
}
