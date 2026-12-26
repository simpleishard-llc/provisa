// Copyright (c) 2026 Kenneth Stott
// Canary: 76700681-50aa-4a71-a438-bf2c3d3e423e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { Alert, Badge, Stack, Switch, Table, Text, Textarea, TextInput } from "@mantine/core";
import { Select } from "../components/Select";
import {
  FormChecks,
  FormField,
  FormFooter,
  FormIdentifiers,
  FormLayout,
} from "../components/form/FormLayout";
import { PeopleMultiPicker } from "../components/entitlements/PeoplePicker";
import {
  useMetrics,
  useTables,
  useUpsertMetric,
  useDeleteMetric,
  useDeleteMetrics,
} from "../hooks/useAdminQueries";
import { useListSelection } from "../components/list/listSelection";
import { ListBulkBar } from "../components/list/ListBulkBar";

import type { Metric, ListedTable } from "../types/admin";
import { OssieInterchangePanel } from "./metrics/OssieInterchangePanel";
import { MetricDetailPanel } from "./metrics/MetricDetailPanel";
import { SplitPane } from "../components/list/SplitPane";
import { useRememberedDetail } from "../components/list/useDetailParam";
import {
  detailListOf,
  domainNarrowing,
  searchNarrowing,
  shownBy,
} from "../components/list/leftOut";
import { useViewDomains } from "../lib/viewDomains";
import { useDomainFilter } from "../context/DomainFilterContext";
import { domainsOutOfReach, listingDomains } from "./metrics/metricDomains";
import { useUrlFilter } from "../components/list/useUrlFilter";
import { FilterInput } from "../components/admin/FilterInput";
import { useDependentsDialog } from "../hooks/useDependentsDialog";
import { useAuth } from "../context/AuthContext";
import {
  ListTable,
  ListHead,
  ListRow,
  ListEmpty,
  ListItems,
  ListPager,
} from "../components/list/ListTable";
import { CountStrip } from "../components/list/CountStrip";
import { FilterLine } from "../components/list/FilterLine";
import { useListSortGroup, type ListColumn } from "../components/list/useListSortGroup";
import { PageLoading } from "../components/PageLoading";
import { listGlossaryTerms } from "../api/glossary";
import { PageActions } from "../components/PageActions";
import { PageCommand } from "../components/PageCommand";
import { EmptyState } from "../components/list/EmptyState";
import { undoNarrowingAction } from "../components/list/emptyStateAction";
import { hasCapability } from "../lib/capabilities";
import { CreateButton } from "../components/CreateButton";

/** The list's wrapped text narrows further than another list's, so beside an open panel at 1280 the
 * description wraps inside the list. */
const NARROW_DESCRIPTION = { "--list-wrap-min": "16ch" } as React.CSSProperties;

interface MetricForm {
  name: string;
  expression: string;
  datatype: string;
  description: string;
  aiContext: string;
  /** REQ-2243: the glossary term the metric names. */
  term: string | null;
  /** REQ-2342: the people its Owner field names. */
  owners: string[];
  /** REQ-2319: listed in every domain. */
  public: boolean;
}

const EMPTY_FORM: MetricForm = {
  name: "",
  expression: "",
  datatype: "",
  description: "",
  aiContext: "",
  term: null,
  owners: [],
  public: false,
};

// The expression-builder shape: AGG(fact.column). A hand-edited expression that
// matches prefills the pickers on edit; anything else leaves them blank.
const AGGREGATES = ["SUM", "AVG", "COUNT", "MIN", "MAX"] as const;
const BUILDER_EXPR_RE =
  /^\s*(SUM|AVG|COUNT|MIN|MAX)\s*\(\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*\)\s*$/i;

interface BuilderState {
  fact: string | null;
  column: string | null;
  agg: string | null;
}

const EMPTY_BUILDER: BuilderState = { fact: null, column: null, agg: null };

// The aggregate determines the metric datatype: COUNT is always a row count,
// AVG always fractional; SUM/MIN/MAX carry the measure column's own type.
function deriveDatatype(agg: string, columnDataType: string | null): string {
  if (agg === "COUNT") return "bigint";
  if (agg === "AVG") return "numeric";
  return columnDataType ?? "numeric";
}

interface MetricFormCardProps {
  editingName: string | null;
  form: MetricForm;
  setForm: React.Dispatch<React.SetStateAction<MetricForm>>;
  builder: BuilderState;
  applyBuilder: (next: BuilderState) => void;
  factTables: ListedTable[];
  /** REQ-2243: the glossary terms a metric may name. */
  termNames: string[];
  saving: boolean;
  msg: string;
  /** The Owner field's people search failed: said where the form says what went wrong. */
  onPeopleError: (e: unknown) => void;
  onSave: () => void;
  onCancel: () => void;
}

// Inline create/edit form — the app-wide pattern: no modal, the form renders in
// place (creation card above the table, edit inside the expanded detail row).
function MetricFormCard({
  editingName,
  form,
  setForm,
  builder,
  applyBuilder,
  factTables,
  termNames,
  saving,
  msg,
  onPeopleError,
  onSave,
  onCancel,
}: MetricFormCardProps) {
  const { t } = useTranslation();
  return (
    <FormLayout data-testid="metric-form">
      <FormIdentifiers>
        <FormField size="medium">
          <TextInput
            label={t("metricsPage.fieldName")}
            required
            value={form.name}
            disabled={editingName !== null}
            onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
            placeholder={t("metricsPage.fieldNamePlaceholder")}
            data-testid="metric-name-input"
          />
        </FormField>
      </FormIdentifiers>
      {/* REQ-1320/1324: facts are the metric sources — pick fact + measure + aggregate
          to compose the expression; the textarea below stays the escape hatch. Always
          visible so the fact-sourced path is discoverable even before any fact exists. */}
      <FormField
        size="medium"
        hint={factTables.length === 0 ? t("metricsPage.builderNoFacts") : undefined}
      >
        <Select
          label={t("metricsPage.builderFact")}
          value={builder.fact}
          onChange={(v) => applyBuilder({ ...builder, fact: v, column: null })}
          data={factTables.map((tbl) => tbl.tableName)}
          disabled={factTables.length === 0}
          clearable
          searchable
          data-testid="metric-builder-fact"
        />
      </FormField>
      <FormField size="medium">
        <Select
          label={t("metricsPage.builderMeasure")}
          value={builder.column}
          onChange={(v) => applyBuilder({ ...builder, column: v })}
          data={
            factTables
              .find((tbl) => tbl.tableName === builder.fact)
              ?.columns.map((c) => c.columnName) ?? []
          }
          disabled={!builder.fact}
          clearable
          searchable
          data-testid="metric-builder-measure"
        />
      </FormField>
      <FormField size="short">
        <Select
          label={t("metricsPage.builderAgg")}
          value={builder.agg}
          onChange={(v) => applyBuilder({ ...builder, agg: v })}
          data={[...AGGREGATES]}
          disabled={factTables.length === 0}
          clearable
          data-testid="metric-builder-agg"
        />
      </FormField>
      <FormField size="full">
        <Textarea
          label={t("metricsPage.fieldExpression")}
          required
          value={form.expression}
          onChange={(e) => setForm((f) => ({ ...f, expression: e.target.value }))}
          placeholder={t("metricsPage.fieldExpressionPlaceholder")}
          rows={3}
          styles={{ input: { fontFamily: "monospace" } }}
          data-testid="metric-expression-input"
        />
      </FormField>
      <FormField size="medium" hint={t("metricsPage.fieldDatatypeDerived")}>
        <TextInput
          label={t("metricsPage.fieldDatatype")}
          value={form.datatype}
          onChange={(e) => setForm((f) => ({ ...f, datatype: e.target.value }))}
          placeholder={t("metricsPage.fieldDatatypePlaceholder")}
          data-testid="metric-datatype-input"
        />
      </FormField>
      {/* What a metric does not need in order to exist is edited once it does. (Its datatype
          stays in the first step: the builder derives it from the aggregate, in sight.) */}
      {editingName !== null && (
        <>
          <FormField size="full">
            <Textarea
              label={t("metricsPage.fieldDescription")}
              value={form.description}
              onChange={(e) => setForm((f) => ({ ...f, description: e.target.value }))}
              rows={2}
              data-testid="metric-description-input"
            />
          </FormField>
          <FormField size="full">
            <Textarea
              label={t("metricsPage.fieldAiContext")}
              value={form.aiContext}
              onChange={(e) => setForm((f) => ({ ...f, aiContext: e.target.value }))}
              placeholder={t("metricsPage.fieldAiContextPlaceholder")}
              rows={2}
              data-testid="metric-ai-context-input"
            />
          </FormField>
          {/* REQ-2243: the term whose definition and calculation method the metric carries. */}
          <FormField size="medium" hint={t("metricsPage.fieldTermHint")}>
            <Select
              label={t("metricsPage.fieldTerm")}
              value={form.term}
              onChange={(term) => setForm((f) => ({ ...f, term }))}
              data={termNames}
              clearable
              searchable
              data-testid="metric-term-input"
            />
          </FormField>
          {/* REQ-2342: the Owner field names people (metric_owner rows, REQ-2219). Only an org
              admin or a current owner changes it. */}
          <FormField size="medium" hint={t("metricsPage.fieldOwnerHint")}>
            <PeopleMultiPicker
              label={t("metricsPage.fieldOwner")}
              value={form.owners}
              onChange={(owners) => setForm((f) => ({ ...f, owners }))}
              onError={onPeopleError}
              testId="metric-owner-input"
            />
          </FormField>
          {/* REQ-2319: where it is listed, never who reads it. */}
          <FormChecks>
            <FormField
              size="long"
              docs="modeling/#the-metric-object"
              help={t("metricsPage.fieldPublicHelp")}
            >
              <Switch
                label={t("metricsPage.fieldPublic")}
                checked={form.public}
                onChange={(e) => {
                  const checked = e.currentTarget.checked;
                  setForm((f) => ({ ...f, public: checked }));
                }}
                data-testid="metric-public-input"
              />
            </FormField>
          </FormChecks>
        </>
      )}
      <FormFooter
        panel
        problem={msg || undefined}
        onSave={onSave}
        saving={saving}
        onCancel={onCancel}
        saveProps={{
          "data-testid": "metric-save-button",
          disabled: !form.name.trim() || !form.expression.trim(),
        }}
        cancelProps={{ "data-testid": "metric-cancel-button" }}
      />
    </FormLayout>
  );
}

// REQ-1317: registered-metrics management page (list / create / edit / delete).
// REQ-1323: detail-then-edit — row click expands the detail panel; Edit/Delete
// live inside it and edit swaps the panel for the inline form (no modals).
/** REQ-2259: ``readOnly`` is the Context group's Metrics page -- the metrics as this page shows
 * them, with no control that writes; editing stays here under Derived. */
export function MetricsPage({ readOnly = false }: { readOnly?: boolean }) {
  // REQ-1918: a delete is refused while anything depends on the object; this lists them.
  const refusal = useDependentsDialog();
  const { t } = useTranslation();
  const { actingRoles, domainAccess, capabilities } = useAuth();
  const navigate = useNavigate();
  const { metrics, loading, error, refetch: refetchMetrics } = useMetrics();
  const { tables } = useTables();
  const { upsertMetric, loading: saving } = useUpsertMetric();
  const { deleteMetric } = useDeleteMetric();
  const [creating, setCreating] = useState(false);
  const [editingName, setEditingName] = useState<string | null>(null);
  const [form, setForm] = useState<MetricForm>({ ...EMPTY_FORM });
  const [builder, setBuilder] = useState<BuilderState>({ ...EMPTY_BUILDER });
  // REQ-2241: `?metric=<name>` is the open metric's panel.
  // REQ-2260: and the one left open is open again on coming back.
  // REQ-2277: the list's filter, in the URL. REQ-2277 rule 9: a metric is open only while the
  // list, under it, shows its row.
  const [search, setSearch] = useUrlFilter();
  const searchNarrowed = useMemo(
    () =>
      searchNarrowing<Metric>(
        t,
        search,
        () => setSearch(""),
        // Every text a metric's row shows, and the glossary term it names.
        (m) => [
          m.name,
          m.fromFact ? t("metricsPage.fromFact") : "",
          m.expression,
          m.datatype,
          m.description,
          m.aiContext,
          m.term,
        ],
      ),
    [t, search, setSearch],
  );
  // REQ-1319 (amended 2026-12-04): the navbar's Domains filter shows a metric when any of its
  // domains, derived from the tables it reads, is selected; a public one always (REQ-2319).
  const viewDomains = useViewDomains();
  const { ensureDomainChecked } = useDomainFilter();
  const domainNarrowed = useMemo(
    () => domainNarrowing<Metric>(t, viewDomains, ensureDomainChecked, listingDomains),
    [t, viewDomains, ensureDomainChecked],
  );
  const detail = useRememberedDetail(
    "metrics",
    detailListOf(
      t,
      loading ? null : metrics,
      (m) => m.name,
      (m) => m.name,
      [domainNarrowed, searchNarrowed],
    ),
  );
  const expanded = detail.id;
  const setExpanded = (name: string | null) => (name === null ? detail.close() : detail.open(name));
  const [msg, setMsg] = useState("");
  // REQ-2342: the Owner field's people search failed: said where the form says what went wrong.
  const onPeopleError = useCallback(
    (e: unknown) => setMsg(e instanceof Error ? e.message : String(e)),
    [],
  );
  // REQ-2243: the glossary terms a metric may name, for the editor's term picker.
  const [termNames, setTermNames] = useState<string[]>([]);
  useEffect(() => {
    // The terms are the editor's picker; the read-only page has no editor.
    if (readOnly) return;
    let live = true;
    listGlossaryTerms("", false).then(
      // REQ-1591: a metric names its term by name; same-named terms of other domains are one
      // option here, and the server refuses a name several terms share.
      (terms) => live && setTermNames([...new Set(terms.map((term) => term.name))]),
      (e: Error) => live && setMsg(e.message),
    );
    return () => {
      live = false;
    };
  }, [readOnly]);

  // REQ-1320: facts are the metric sources — the builder's source picker.
  const factTables = tables.filter((tbl) => tbl.modelingRole === "fact");

  const openCreate = () => {
    // One thing in the panel at a time: the form replaces whatever metric was open.
    setExpanded(null);
    setEditingName(null);
    setForm({ ...EMPTY_FORM });
    setBuilder({ ...EMPTY_BUILDER });
    setMsg("");
    setCreating(true);
  };

  const formOf = (m: Metric): MetricForm => ({
    name: m.name,
    expression: m.expression,
    datatype: m.datatype ?? "",
    description: m.description ?? "",
    aiContext: m.aiContext ?? "",
    term: m.term,
    owners: m.owners,
    public: m.public,
  });
  const builderOf = (m: Metric): BuilderState => {
    const match = BUILDER_EXPR_RE.exec(m.expression);
    return match
      ? { agg: match[1].toUpperCase(), fact: match[2], column: match[3] }
      : { ...EMPTY_BUILDER };
  };

  const openEdit = (m: Metric) => {
    setCreating(false);
    setEditingName(m.name);
    setExpanded(m.name);
    setForm(formOf(m));
    setBuilder(builderOf(m));
    setMsg("");
  };

  // Duplicate: the create form, filled with the metric's definition under a new name. An
  // existing name is refused by the create on save.
  const openDuplicate = (m: Metric) => {
    openCreate();
    setForm({ ...formOf(m), name: `${m.name}_copy` });
    setBuilder(builderOf(m));
  };

  const closeForm = () => {
    setCreating(false);
    setEditingName(null);
    setMsg("");
  };

  const applyBuilder = (next: BuilderState) => {
    setBuilder(next);
    if (next.fact && next.column && next.agg) {
      const columnType =
        factTables
          .find((tbl) => tbl.tableName === next.fact)
          ?.columns.find((c) => c.columnName === next.column)?.dataType ?? null;
      setForm((f) => ({
        ...f,
        expression: `${next.agg}(${next.fact}.${next.column})`,
        datatype: deriveDatatype(next.agg!, columnType),
      }));
    }
  };

  const handleSave = async () => {
    setMsg("");
    const result = await upsertMetric(
      {
        name: form.name.trim(),
        expression: form.expression.trim(),
        datatype: form.datatype.trim() || null,
        description: form.description.trim() || null,
        aiContext: form.aiContext.trim() || null,
        term: form.term,
        // REQ-2342, REQ-2319: Owner and Public are edited once the metric exists; a create (a
        // duplicate included) names no one and is not public.
        ...(creating ? {} : { owners: form.owners, public: form.public }),
      },
      // The new-metric form creates; a metric's own detail updates it.
      creating,
    );
    if (result.success && creating) {
      // The metric exists now, with everything else at its defaults: it is selected in the list
      // and its detail opens in edit, where its description and AI context are filled in.
      setCreating(false);
      setExpanded(form.name.trim());
      setEditingName(form.name.trim());
    } else if (result.success) {
      closeForm();
    } else {
      setMsg(result.message || t("metricsPage.saveFailed"));
    }
  };

  // REQ-2198: the panel's Delete (PanelDelete) shows the delete's progress and says why one
  // failed; it resolves once the list is read again without the metric.
  const handleDelete = async (name: string) => {
    const result = await deleteMetric(name);
    if (refusal.refused(result, name)) return false;
    if (!result.success) throw new Error(result.message || t("metricsPage.deleteFailed"));
    await refetchMetrics();
  };

  const formCard = (
    <MetricFormCard
      editingName={editingName}
      form={form}
      setForm={setForm}
      builder={builder}
      applyBuilder={applyBuilder}
      factTables={factTables}
      termNames={termNames}
      saving={saving}
      msg={msg}
      onPeopleError={onPeopleError}
      onSave={handleSave}
      onCancel={closeForm}
    />
  );

  // REQ-1940: sort and group are the shared list mechanism.
  const metricColumns = useMemo<ListColumn<Metric>[]>(
    () => [
      { key: "name", label: t("metricsPage.colName"), sortValue: (m) => m.name },
      { key: "expression", label: t("metricsPage.colExpression"), sortValue: (m) => m.expression },
      {
        key: "datatype",
        label: t("metricsPage.colDatatype"),
        sortValue: (m) => m.datatype ?? "",
        groupValue: (m) => m.datatype ?? "",
      },
      {
        key: "description",
        label: t("metricsPage.colDescription"),
        sortValue: (m) => m.description ?? "",
      },
      {
        key: "aiContext",
        label: t("metricsPage.colAiContext"),
        sortValue: (m) => m.aiContext ?? "",
      },
    ],
    [t],
  );
  const shownMetrics = useMemo(
    () => shownBy(metrics, [domainNarrowed, searchNarrowed]),
    [metrics, domainNarrowed, searchNarrowed],
  );
  const sortGroup = useListSortGroup(shownMetrics, metricColumns, "metrics");
  // REQ-2240: metrics selected and deleted together.
  const shownMetricNames = useMemo(() => shownMetrics.map((m) => m.name), [shownMetrics]);
  const selection = useListSelection(shownMetricNames);
  const deleteMetrics = useDeleteMetrics();

  // The right-hand panel: the form that creates a metric while it is open, otherwise the selected
  // metric -- its detail, or the form that edits it. Nothing selected: no panel.
  const closePanel = () => {
    closeForm();
    setExpanded(null);
  };
  const selectedMetric =
    expanded === null ? null : (metrics.find((m) => m.name === expanded) ?? null);
  const panelTitle = creating
    ? t("metricsPage.createTitle")
    : selectedMetric
      ? selectedMetric.name
      : "";
  const panelBody = creating ? (
    <div data-testid="metric-create-card">{formCard}</div>
  ) : selectedMetric ? (
    editingName === selectedMetric.name ? (
      // While the form is open the panel's head is the form's: its Save and Cancel.
      formCard
    ) : (
      <MetricDetailPanel
        readOnly={readOnly}
        m={selectedMetric}
        actingRole={actingRoles}
        outOfReach={domainsOutOfReach(domainAccess, selectedMetric.domains)}
        onEdit={() => openEdit(selectedMetric)}
        onDuplicate={() => openDuplicate(selectedMetric)}
        onDelete={() => handleDelete(selectedMetric.name)}
      />
    )
  ) : null;

  return (
    // The list and its panel share the height the heading leaves; each scrolls by itself.
    <div className="page page-sticky-head">
      <div className="page-header">
        {/* REQ-2277 (amended 2026-12-22): the count on the filter's line. Rule 12: the total alone.
            The list holds only metrics in service (a retired metric is not listed, REQ-2248), so
            it has no status to count. */}
        <FilterLine
          filter={
            <FilterInput
              value={search}
              onChange={setSearch}
              placeholder={t("metricsPage.filterPlaceholder")}
              testId="metrics-filter"
            />
          }
          counts={
            !(loading && metrics.length === 0) && (
              <CountStrip items={shownMetrics} testId="metrics-counts" />
            )
          }
        />
        <PageActions>
          {/* The opener is hidden while a metric form is open (the form ends in Save, Cancel). */}
          {!readOnly && !creating && editingName === null && (
            <PageCommand description={t("pageCommands.addMetric")} docs="modeling/#metrics">
              <CreateButton
                label={t("metricsPage.addLabel")}
                onClick={openCreate}
                data-testid="metrics-new-button"
              />
            </PageCommand>
          )}
        </PageActions>
      </div>

      {/* REQ-1316: semantic interchange (Ossie) — export endpoint/download + import review. */}
      {/* An import under review can be long: it scrolls in its own box, the list keeps its place. */}
      {!readOnly && (
        <div style={{ maxHeight: "50vh", overflow: "auto" }}>
          <OssieInterchangePanel />
        </div>
      )}

      {error && (
        <Alert color="red" mb="sm">
          {error.message}
        </Alert>
      )}
      {msg && !creating && editingName === null && (
        <Alert color="red" mb="sm" withCloseButton onClose={() => setMsg("")}>
          {msg}
        </Alert>
      )}

      {loading && metrics.length === 0 ? (
        <PageLoading message={t("metricsPage.loading")} />
      ) : (
        <SplitPane
          outOfList={detail.outOfList}
          testId="metrics-split"
          storageKey="provisa.metrics.detailWidth"
          title={panelTitle}
          onClose={closePanel}
          // Escape closes a metric that is only being looked at; it never drops what is typed.
          closeOnEscape={!creating && editingName === null}
          labels={{
            panel: t("metricsPage.detailPanel"),
            resize: t("tablesPage.resizeDetail"),
            expand: t("tablesPage.expandDetail"),
            restore: t("tablesPage.restoreDetail"),
            close: t("tablesPage.closeDetail"),
            backToList: t("tablesPage.backToList"),
          }}
          list={
            <>
              {!readOnly && (
                <ListBulkBar
                  selection={selection}
                  nameOf={(name) => name}
                  onDelete={deleteMetrics}
                  testId="metrics-bulk"
                />
              )}
              <ListTable
                testId="metrics-table"
                selection={readOnly ? undefined : selection}
                style={NARROW_DESCRIPTION}
              >
                <ListHead
                  sortGroup={sortGroup}
                  columns={[
                    { col: "name" },
                    // Beside an open panel these give way, so the description is read whole.
                    { col: "expression", hide: 3 },
                    { col: "datatype", hide: 2 },
                    { col: "description" },
                    { col: "aiContext", hide: 1 },
                  ]}
                />
                <Table.Tbody>
                  {/* Not while the form adding the first metric is open beside it: its button
                      would start that form over. */}
                  {shownMetrics.length === 0 && !(creating && metrics.length === 0) && (
                    <ListEmpty colSpan={5} testId="metrics-empty">
                      {/* A list a filter emptied says so and undoes it, never that nothing is
                          registered. REQ-2277 rule 16: the read-only page sends a viewer who may
                          add metrics to the page that adds them, and names the right to one who
                          may not. */}
                      {metrics.length > 0 ? (
                        <EmptyState
                          message={t("metricsPage.noMatch")}
                          action={undoNarrowingAction(t, metrics, [domainNarrowed, searchNarrowed])}
                          testId="metrics-empty-state"
                        />
                      ) : !readOnly ? (
                        <EmptyState
                          message={t("metricsPage.empty")}
                          action={{ label: t("metricsPage.newMetric"), onClick: openCreate }}
                          testId="metrics-empty-state"
                        />
                      ) : hasCapability(capabilities, "create_view") ? (
                        <EmptyState
                          message={t("metricsPage.empty")}
                          action={{
                            label: t("metricsPage.newMetric"),
                            onClick: () => navigate("/metrics"),
                          }}
                          testId="metrics-empty-state"
                        />
                      ) : (
                        <EmptyState
                          message={t("metricsPage.empty")}
                          readOnlyReason={t("metricsPage.emptyReadOnly")}
                          testId="metrics-empty-state"
                        />
                      )}
                    </ListEmpty>
                  )}
                  <ListItems
                    state={sortGroup}
                    colSpan={5}
                    rowKey={(m) => m.name}
                    render={(m) => {
                      const isExpanded = expanded === m.name;
                      return (
                        <React.Fragment key={m.name}>
                          <ListRow
                            testId={`metrics-row-${m.name}`}
                            // The row whose detail the right-hand panel is showing.
                            selected={isExpanded}
                            onClick={() => {
                              // The row opens its detail in the panel, swaps it, or closes it.
                              setExpanded(isExpanded ? null : m.name);
                              closeForm();
                            }}
                          >
                            <Table.Td>
                              <Stack gap={2} align="flex-start">
                                <Text size="sm" fw={600} ff="monospace">
                                  {m.name}
                                </Text>
                                {m.fromFact && (
                                  <Badge
                                    size="xs"
                                    variant="light"
                                    data-testid={`metrics-from-fact-${m.name}`}
                                  >
                                    {t("metricsPage.fromFact")}
                                  </Badge>
                                )}
                              </Stack>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace" style={{ whiteSpace: "pre-wrap" }}>
                                {m.expression}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {m.datatype ?? ""}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs">{m.description ?? ""}</Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" c="var(--text-muted)">
                                {m.aiContext ?? ""}
                              </Text>
                            </Table.Td>
                          </ListRow>
                        </React.Fragment>
                      );
                    }}
                  />
                </Table.Tbody>
              </ListTable>
              <ListPager state={sortGroup} />
            </>
          }
        >
          {panelBody}
        </SplitPane>
      )}

      {refusal.dialog}
    </div>
  );
}
