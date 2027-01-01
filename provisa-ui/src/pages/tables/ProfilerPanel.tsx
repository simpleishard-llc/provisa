// Copyright (c) 2026 Kenneth Stott
// Canary: e4b71c08-29d5-4a3f-b6e8-0c5d1f9a7b23
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Group, Text } from "@mantine/core";
import { Select } from "../../components/Select";
import type { RegisteredTable } from "../../types/admin";
import { fetchProfilers, runProfileNow, type Profiler } from "../../api/profiler";
import { CollapsibleSection } from "./CollapsibleSection";
import { ProfileRunsModal } from "./ProfileRunsModal";
import { useProfileRunsParam } from "./useProfileRunsParam";
import { useProfileReviewParam } from "./useProfileReviewParam";
import { requiredParamColumns } from "../../components/nativeParams";
import { ProfileClassificationsModal } from "./ProfileClassificationsModal";
import { ProfileConstraintsModal } from "./ProfileConstraintsModal";
import { notifySuccess } from "../../lib/notifySuccess";

// REQ-1934: a table's Data Profiler membership. Joining or leaving is a field of the table, saved
// with it; Run Profile Now and View Profile Runs act on the saved member. The editor is shown only to
// those who may edit the table, which is who may see its runs.
export function ProfilerPanel({
  editingTable,
  savedProfilerId,
  setEditingTable,
}: {
  editingTable: RegisteredTable;
  /** The membership as last saved — Run Now and the runs act on what the server holds. */
  savedProfilerId: string | null;
  setEditingTable: React.Dispatch<React.SetStateAction<RegisteredTable | null>>;
}) {
  const { t } = useTranslation();
  // A table whose rows need a value for a required parameter (isRequiredParam) has no whole
  // table to profile, so it cannot join a profiler.
  const needsFilter = requiredParamColumns(editingTable).length > 0;
  const [profilers, setProfilers] = useState<Profiler[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  // A failed run stays in place; a finished one is a toast (REQ-2386).
  const [runProblem, setRunProblem] = useState<string | null>(null);
  // REQ-2277: the runs dialog is open while the URL has `?profile=`.
  const runs = useProfileRunsParam();
  // REQ-2277: a review of the latest run is open while the URL has `?review=`.
  const reviews = useProfileReviewParam();

  const memberOf = editingTable.profilerSourceId ?? null;
  // Loaded when needed — to show a member's schedule, or when the picker opens — so an editor of a
  // table that never looks at profiling asks nothing of the server.
  const [wanted, setWanted] = useState(memberOf != null);
  useEffect(() => {
    if (!wanted || profilers != null) return;
    fetchProfilers()
      .then(setProfilers)
      .catch((e: unknown) => setLoadError(e instanceof Error ? e.message : String(e)));
  }, [wanted, profilers]);

  const profiler = profilers?.find((p) => p.id === memberOf) ?? null;
  const unsaved = memberOf !== savedProfilerId;
  const schedule = (p: Profiler) =>
    p.sampleAboveCells == null
      ? t("profilerPanel.scheduleWhole", { cron: p.cron })
      : t("profilerPanel.scheduleSample", { cron: p.cron, cells: p.sampleAboveCells });

  const runNow = async () => {
    setRunning(true);
    setRunProblem(null);
    try {
      const run = await runProfileNow(editingTable.id);
      notifySuccess(t("profilerPanel.runDone", { rows: run.profiledRows ?? 0 }));
    } catch (e: unknown) {
      setRunProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setRunning(false);
    }
  };

  if (needsFilter) return null;
  return (
    <div>
      {/* On the table's Quality tab, open: the tab is its section. */}
      <CollapsibleSection
        title={t("profilerPanel.title")}
        testId="profiler-panel"
        tourId="profiler-panel"
        badge={memberOf ?? undefined}
        flat
      >
        {loadError && (
          <Alert color="red" data-testid="profiler-load-error">
            {loadError}
          </Alert>
        )}
        {memberOf == null ? (
          <Select
            label={t("profilerPanel.addLabel")}
            placeholder={t("profilerPanel.addPlaceholder")}
            description={t("profilerPanel.addDescription")}
            data-testid="profiler-add"
            data={(profilers ?? []).map((p) => ({
              value: p.id,
              label: `${p.id} — ${schedule(p)}`,
            }))}
            value={null}
            onDropdownOpen={() => setWanted(true)}
            nothingFoundMessage={t("profilerPanel.none")}
            onChange={(v) => v && setEditingTable({ ...editingTable, profilerSourceId: v })}
          />
        ) : (
          <>
            <Text size="sm" data-testid="profiler-member">
              {t("profilerPanel.memberOf", { profiler: memberOf })}
              {profiler ? ` — ${schedule(profiler)}` : ""}
            </Text>
            {unsaved && (
              <Text size="xs" c="dimmed" data-testid="profiler-unsaved">
                {t("profilerPanel.unsaved")}
              </Text>
            )}
            <Group gap="xs" mt="xs">
              <Button
                size="xs"
                variant="default"
                data-testid="profiler-remove"
                onClick={() => setEditingTable({ ...editingTable, profilerSourceId: null })}
              >
                {t("profilerPanel.remove")}
              </Button>
              <Button
                size="xs"
                data-changes="true"
                data-testid="profiler-run-now"
                loading={running}
                disabled={unsaved}
                onClick={runNow}
              >
                {t("profilerPanel.runNow")}
              </Button>
              <Button
                size="xs"
                variant="light"
                data-testid="profiler-view-runs"
                disabled={unsaved}
                onClick={() => runs.open()}
              >
                {t("profilerPanel.viewRuns")}
              </Button>
              <Button
                size="xs"
                variant="light"
                data-testid="profiler-constraints"
                disabled={unsaved}
                onClick={() => reviews.open("constraints")}
              >
                {t("profilerPanel.constraints")}
              </Button>
              <Button
                size="xs"
                variant="light"
                data-testid="profiler-classifications"
                disabled={unsaved}
                onClick={() => reviews.open("classifications")}
              >
                {t("profilerPanel.classifications")}
              </Button>
            </Group>
          </>
        )}
        {memberOf == null && unsaved && (
          <Text size="xs" c="dimmed" data-testid="profiler-unsaved">
            {t("profilerPanel.unsaved")}
          </Text>
        )}
        {runProblem && (
          <Alert color="red" mt="xs" data-testid="profiler-run-message">
            {runProblem}
          </Alert>
        )}
      </CollapsibleSection>
      {runs.profile !== null && (
        <ProfileRunsModal tableId={editingTable.id} tableName={editingTable.tableName} />
      )}
      {reviews.review === "constraints" && (
        <ProfileConstraintsModal
          tableId={editingTable.id}
          tableName={editingTable.tableName}
          onClose={reviews.close}
        />
      )}
      {reviews.review === "classifications" && (
        <ProfileClassificationsModal
          tableId={editingTable.id}
          tableName={editingTable.tableName}
          onClose={reviews.close}
        />
      )}
    </div>
  );
}
