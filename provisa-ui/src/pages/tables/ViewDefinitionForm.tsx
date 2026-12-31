// Copyright (c) 2026 Kenneth Stott
// Canary: 9d4b2e6a-1c7f-4a3d-b8e5-0f2a6c9d3e71
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1318: the Views page definition-mode toggle — SQL editor vs metric/dimension
// picker. SQL mode routes to the existing SQL editor unchanged; Metrics mode is a
// declarative picker that registers through the real viewMetrics input (the server
// generates the view SQL — the UI never emits joins or aggregation, REQ-1321).
// Editing a metric view opens in Metrics mode prefilled; a free-hand view opens in
// SQL mode. Switching modes happens only through this control — never silently.

import { useMemo, useState } from "react";
import { PanelBody } from "../../components/list/PanelBody";
import { SqlExplorerButton } from "../../components/SqlExplorerButton";
import { usePanelDirty } from "../../components/list/panelLeave";
import { useTranslation } from "react-i18next";
import { Alert, Button, SegmentedControl, Text, Textarea, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { MultiSelect } from "../../components/MultiSelect";
import { useMetrics } from "../../hooks/useAdminQueries";
import type { MutationResult, RegisteredTable } from "../../types/admin";
import { DERIVED_SOURCE_ID } from "../../types/admin";
import { MaterializeRequestNotice } from "../../components/requests/MaterializeRequestNotice";
import { REQUEST_QUEUED } from "../../hooks/useMaterializeBecomesRequest";
import { notifySuccess } from "../../lib/notifySuccess";
import { serverMessage } from "../../i18n/serverMessage";
import { buildTableUpdateInput } from "./helpers";
import {
  FormField,
  FormFooter,
  FormIdentifiers,
  FormLayout,
} from "../../components/form/FormLayout";
import type { Registration } from "./draftTable";
import { assignableDomainIds } from "../../lib/internalDomains";

type DefinitionMode = "sql" | "metrics";

interface ViewDefinitionFormProps {
  /** Non-null = editing this registered view's definition; null = creating a view. */
  editing: RegisteredTable | null;
  domainHints: string[];
  updateTable: (input: Record<string, unknown>) => Promise<MutationResult>;
  /**
   * REQ-2109 (settled): a new view's definition is chosen here; every setting of it follows in
   * the same sections as its editor, and Save there registers it.
   */
  onContinue: (registration: Registration) => void;
  /** An edited definition was saved. */
  onSuccess: () => void;
  onCancel: () => void;
}

export function ViewDefinitionForm({
  editing,
  domainHints,
  updateTable,
  onContinue,
  onSuccess,
  onCancel,
}: ViewDefinitionFormProps) {
  const { t } = useTranslation();
  const { metrics } = useMetrics();

  // A metric view opens in Metrics mode prefilled; a free-hand view opens in SQL mode.
  const [mode, setMode] = useState<DefinitionMode>(editing?.viewMetrics ? "metrics" : "sql");
  const [name, setName] = useState(editing ? editing.alias || editing.tableName : "");
  const [domainId, setDomainId] = useState(editing?.domainId ?? "");
  const [selectedMetrics, setSelectedMetrics] = useState<string[]>(
    editing?.viewMetrics?.metrics ?? [],
  );
  const [selectedDims, setSelectedDims] = useState<string[]>(
    editing?.viewMetrics?.dimensions ?? [],
  );
  const [filtersText, setFiltersText] = useState((editing?.viewMetrics?.filters ?? []).join("\n"));
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState("");
  // Leaving the panel with something changed asks first (the panel's one mechanism).
  const state = JSON.stringify([mode, name, domainId, selectedMetrics, selectedDims, filtersText]);
  const [openedWith] = useState(state);
  const [openedAs] = useState(name);
  usePanelDirty(state !== openedWith, openedAs || name);

  // Valid dimensions: each chosen metric's dimensions as the server states them (REQ-1319), a
  // spec naming each by its bare column name, as the view's output column.
  const dimensionOptions = useMemo(() => {
    const seen = new Map<string, string>(); // bare column name → "table.column" label
    for (const metricName of selectedMetrics) {
      const metric = metrics.find((m) => m.name === metricName);
      if (!metric) continue;
      for (const dim of metric.dimensions) {
        const column = dim.slice(dim.indexOf(".") + 1);
        if (!seen.has(column)) seen.set(column, dim);
      }
    }
    // Keep already-selected dimensions selectable when editing an existing spec.
    for (const dim of selectedDims) if (!seen.has(dim)) seen.set(dim, dim);
    return [...seen.entries()].map(([id, label]) => ({ id, label }));
  }, [selectedMetrics, selectedDims, metrics]);

  const spec = {
    metrics: selectedMetrics,
    dimensions: selectedDims,
    filters: filtersText
      .split("\n")
      .map((f) => f.trim())
      .filter(Boolean),
  };

  const handleSaveMetrics = async () => {
    setMsg("");
    setSaving(true);
    try {
      if (!editing) {
        onContinue({
          input: {
            sourceId: DERIVED_SOURCE_ID,
            domainId: domainId.trim(),
            schemaName: "views",
            tableName: name.trim(),
            alias: name.trim(),
            viewMetrics: spec,
            // View output columns = the spec dimensions plus one column per metric.
            columns: [...selectedDims, ...selectedMetrics].map((n) => ({
              name: n,
              // Registration grants read to the registrant and Viewer (REQ-2154).
              visibleTo: [],
            })),
          },
          pagination: null,
          pagingKind: null,
          pagingCeilingRows: null,
          rowRules: [],
        });
        return;
      }
      // Explicit user action: the definition becomes metric-composed. viewSql is
      // omitted — the server compiles it from the spec (mutually exclusive inputs).
      const result = await updateTable({
        ...buildTableUpdateInput(editing),
        viewSql: undefined,
        viewMetrics: spec,
      });
      if (result.success) {
        if (result.code === REQUEST_QUEUED) notifySuccess(serverMessage(result, result.message));
        onSuccess();
      } else setMsg(serverMessage(result, result.message) || t("viewDefinitionForm.saveFailed"));
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const metricsSaveDisabled =
    selectedMetrics.length === 0 || (!editing && (!name.trim() || !domainId.trim()));

  return (
    <PanelBody data-testid="view-definition-form">
      {/* REQ-2281: a metric view's SQL is generated from its metrics, so it is never given SQL. */}
      {!editing?.viewMetrics && (
        <SegmentedControl
          value={mode}
          onChange={(v) => setMode(v as DefinitionMode)}
          data={[
            { label: t("viewDefinitionForm.modeSql"), value: "sql" },
            { label: t("viewDefinitionForm.modeMetrics"), value: "metrics" },
          ]}
          data-testid="view-definition-mode"
        />
      )}

      {mode === "sql" ? (
        <FormLayout data-testid="view-definition-sql-panel">
          <FormField size="full">
            <Text size="sm" c="dimmed">
              {editing
                ? t("viewDefinitionForm.sqlEditHint")
                : t("viewDefinitionForm.sqlCreateHint")}
            </Text>
          </FormField>
          {/* Opening the editor is not a save: it keeps its word, first, and Cancel follows. */}
          <FormFooter
            panel
            onCancel={onCancel}
            cancelProps={{ "data-testid": "view-definition-cancel" }}
            action={
              <SqlExplorerButton
                sql={editing ? editing.viewSql : null}
                viewTable={editing ?? undefined}
                data-testid="view-definition-open-sql"
              >
                {editing
                  ? t("viewDefinitionForm.editInSqlEditor")
                  : t("viewDefinitionForm.openSqlEditor")}
              </SqlExplorerButton>
            }
          />
        </FormLayout>
      ) : (
        <FormLayout data-testid="view-definition-metrics-panel">
          {!editing && (
            <FormIdentifiers>
              <FormField size="medium">
                <TextInput
                  label={t("viewDefinitionForm.fieldName")}
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={t("viewDefinitionForm.fieldNamePlaceholder")}
                  data-testid="view-definition-name"
                />
              </FormField>
              <FormField size="medium">
                <Select
                  label={t("viewDefinitionForm.fieldDomain")}
                  required
                  searchable
                  data={assignableDomainIds(domainHints)}
                  value={domainId || null}
                  onChange={(v) => setDomainId(v ?? "")}
                  data-testid="view-definition-domain"
                />
              </FormField>
            </FormIdentifiers>
          )}
          {/* Creating asks only what a view needs in order to exist: its name, where it
              belongs and its definition. Its description is set in the edit it opens in. */}
          <FormField size="long">
            <MultiSelect
              label={t("viewDefinitionForm.fieldMetrics")}
              options={metrics.map((m) => ({ id: m.name, label: m.name }))}
              value={selectedMetrics}
              onChange={setSelectedMetrics}
              placeholder={t("viewDefinitionForm.fieldMetricsPlaceholder")}
            />
          </FormField>
          <FormField size="long">
            <MultiSelect
              label={t("viewDefinitionForm.fieldDimensions")}
              options={dimensionOptions}
              value={selectedDims}
              onChange={setSelectedDims}
              placeholder={t("viewDefinitionForm.fieldDimensionsPlaceholder")}
            />
          </FormField>
          <FormField size="full" hint={t("viewDefinitionForm.fieldFiltersHelp")}>
            <Textarea
              label={t("viewDefinitionForm.fieldFilters")}
              value={filtersText}
              onChange={(e) => setFiltersText(e.target.value)}
              rows={2}
              styles={{ input: { fontFamily: "monospace" } }}
              data-testid="view-definition-filters"
            />
          </FormField>
          {/* REQ-2516: the metrics a materialized view is made of are its query. */}
          <MaterializeRequestNotice
            view={
              editing?.materialize && selectedMetrics.length > 0
                ? { domainId: editing.domainId, viewMetrics: spec, tableId: editing.id }
                : null
            }
          />
          {msg && (
            <FormField size="full">
              <Alert color="red" data-testid="view-definition-error">
                {msg}
              </Alert>
            </FormField>
          )}
          <FormFooter
            panel
            onCancel={onCancel}
            cancelProps={{ "data-testid": "view-definition-cancel" }}
            {...(editing
              ? {
                  onSave: handleSaveMetrics,
                  saving,
                  saveProps: {
                    "data-testid": "view-definition-save",
                    disabled: metricsSaveDisabled,
                  },
                }
              : {
                  // Choosing the definition is not a save: every setting of the view follows.
                  action: (
                    <Button
                      onClick={handleSaveMetrics}
                      disabled={metricsSaveDisabled}
                      data-testid="view-definition-save"
                    >
                      {t("registerTableForm.continue")}
                    </Button>
                  ),
                })}
          />
        </FormLayout>
      )}
    </PanelBody>
  );
}
