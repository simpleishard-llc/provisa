// Copyright (c) 2026 Kenneth Stott
// Canary: 54cacfc8-11b1-4d9d-991e-ed7b9b2bd588
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-874: the incremental-reload (delta) declaration for a replicated table. A delta refreshes
// the whole-copy replica by applying only the rows past the stored watermark, instead of re-pulling
// the whole table. The cursor field IS the table's watermark column (set in Live Delivery); a delta
// is defined only for a SQL source (the server refuses it by name otherwise).

import { Alert, Checkbox, Fieldset, NumberInput, Text, Textarea, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { Info } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { DeltaConfig, RegisteredTable } from "../../types/admin";
import { FormChecks, FormField, FormLayout } from "../../components/form/FormLayout";

interface DeltaFieldsetProps {
  /** "tick": only the enabling tick; "settings": only the section it opens. */
  part?: "tick" | "settings";
  editingTable: RegisteredTable;
  setEditingTable: React.Dispatch<React.SetStateAction<RegisteredTable | null>>;
}

const DEFAULT_DELTA: DeltaConfig = {
  query: null,
  apply: "upsert",
  deletes: "none",
  tombstoneColumn: null,
  rebuildEvery: null,
};

export function DeltaFieldset({ editingTable, setEditingTable, part }: DeltaFieldsetProps) {
  const { t } = useTranslation();
  const delta = editingTable.delta ?? null;
  const setDelta = (next: DeltaConfig | null) => setEditingTable({ ...editingTable, delta: next });
  const patch = (p: Partial<DeltaConfig>) => delta && setDelta({ ...delta, ...p });

  // The tick sits with the form's other ticks; its settings are a section that shows once it is
  // ticked. `part` lets a form place the two; without it both render together.
  const tick = (
    <FormField
      size="short"
      docs="configuration/#materialized-views"
      help={t("tableEditForm.delta.enableHelp")}
    >
      <Checkbox
        label={t("tableEditForm.delta.enable")}
        checked={delta !== null}
        onChange={(e) => setDelta(e.currentTarget.checked ? { ...DEFAULT_DELTA } : null)}
        data-testid="delta-enable"
      />
    </FormField>
  );
  if (part === "tick") return tick;
  const settings =
    delta === null ? null : (
      <FormField size="full">
        <Fieldset legend={t("tableEditForm.delta.legend")} data-testid="delta-fieldset">
          <FormLayout>
            {!editingTable.watermarkColumn && (
              <FormField size="full">
                <Alert icon={<Info size={16} />} color="yellow" data-testid="delta-no-watermark">
                  {t("tableEditForm.delta.needsWatermark")}
                </Alert>
              </FormField>
            )}
            <FormField size="full">
              <Text size="xs" c="dimmed">
                {t("tableEditForm.delta.cursorNote", {
                  watermark: editingTable.watermarkColumn ?? "—",
                })}
              </Text>
            </FormField>
            <FormField hint={t("tableEditForm.delta.applyHelp")} size="medium">
              <Select
                label={t("tableEditForm.delta.apply")}
                value={delta.apply}
                onChange={(v) => v && patch({ apply: v as DeltaConfig["apply"] })}
                data={[
                  { value: "upsert", label: t("tableEditForm.delta.applyUpsert") },
                  { value: "append", label: t("tableEditForm.delta.applyAppend") },
                ]}
                data-testid="delta-apply"
              />
            </FormField>
            <FormField hint={t("tableEditForm.delta.deletesHelp")} size="medium">
              <Select
                label={t("tableEditForm.delta.deletes")}
                value={delta.deletes}
                onChange={(v) => v && patch({ deletes: v as DeltaConfig["deletes"] })}
                data={[
                  { value: "none", label: t("tableEditForm.delta.deletesNone") },
                  { value: "tombstone", label: t("tableEditForm.delta.deletesTombstone") },
                ]}
                data-testid="delta-deletes"
              />
            </FormField>
            {delta.deletes === "tombstone" && (
              <FormField size="medium">
                <TextInput
                  label={t("tableEditForm.delta.tombstoneColumn")}
                  value={delta.tombstoneColumn ?? ""}
                  onChange={(e) => patch({ tombstoneColumn: e.target.value || null })}
                  data-testid="delta-tombstone-column"
                />
              </FormField>
            )}
            <FormField
              docs="configuration/#materialized-views"
              help={t("tableEditForm.delta.rebuildEveryHelp")}
              size="short"
            >
              <NumberInput
                label={t("tableEditForm.delta.rebuildEvery")}
                value={delta.rebuildEvery ?? undefined}
                min={1}
                onChange={(v) => patch({ rebuildEvery: typeof v === "number" ? v : null })}
                data-testid="delta-rebuild-every"
              />
            </FormField>
            <FormField
              docs="configuration/#materialized-views"
              help={t("tableEditForm.delta.queryHelp")}
              size="full"
            >
              <Textarea
                label={t("tableEditForm.delta.query")}
                value={delta.query ?? ""}
                autosize
                minRows={2}
                onChange={(e) => patch({ query: e.target.value || null })}
                data-testid="delta-query"
              />
            </FormField>
          </FormLayout>
        </Fieldset>
      </FormField>
    );
  if (part === "settings") return settings;
  return (
    <>
      <FormChecks>{tick}</FormChecks>
      {settings}
    </>
  );
}
