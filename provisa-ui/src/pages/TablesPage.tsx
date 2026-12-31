// Copyright (c) 2026 Kenneth Stott
// Canary: e1499f85-6ff4-44b7-aad6-327499acea72
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { DestructiveConfirmButton } from "../components/form/DestructiveConfirmButton";
import type { MaskEntry } from "../lib/masks";
import { NEVER_EXPIRES, ttlText } from "../components/form/cacheTtl";
import { resultRedirectText } from "../components/resultRedirectText";
import { Tip } from "../components/Tip";
import { useRegionChoices } from "../hooks/useRegionQueries";
import { useRegionSelection } from "../hooks/useRegionSelection";
import { filterByRegion } from "../hooks/regionFilter";
import { RegionSelector } from "../components/RegionSelector";
import { useState, useEffect, Fragment, useCallback, useRef, useMemo } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ArrowLeft, ChevronDown, FileSpreadsheet } from "lucide-react";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Group,
  Menu,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { ModalLayout } from "../components/modal/ModalLayout";
import { ErdFocusActions } from "../components/erd/ErdFocusActions";
import { ErdToggle } from "../components/erd/ErdToggle";
import { ErdView } from "../components/erd/ErdView";
import { useErdView } from "../components/erd/useErdView";
import { useScreenInputs } from "../mcp/screenState";
import { fetchSettings, profileTable, runSql } from "../api/admin";
import { downloadModelReport } from "../api/modelReport";
import type { PlatformSettings } from "../api/admin";
import {
  useTableDetails,
  useSources,
  useDomains,
  useRoles,
  useAvailableColumnsMetadataLazy,
  useGenerateTableDescription,
  useGenerateColumnDescription,
  useColumnDependents,
  useUpdateTable,
  useDeleteTable,
  useDeleteTables,
  useDeployViewToDb,
  useSuggestTableAlias,
  useForceRegen,
  useAllRelationships,
  useDataProducts, // REQ-1634
  useListedNames, // REQ-2153
} from "../hooks/useAdminQueries";
import { usePurgeCacheByTable, useReplicaBuilds } from "../hooks/useAdminOpsQueries";
import { usePutBackRegions, useTableWithdrawal } from "../hooks/useWithdrawal";
import { advisoryOnly, consequencesOf } from "../lib/saveConsequences";
import type { RegisteredTable, ColumnDependentsResult } from "../types/admin";
import { DERIVED_SOURCE_ID } from "../types/admin";
import { FilterInput } from "../components/admin/FilterInput";
import { rememberFilter } from "../components/admin/rememberedFilter";
import { useDomainFilter } from "../context/DomainFilterContext";
import { useAuth } from "../context/AuthContext";
import { diffEditedColumns } from "./tables/columnDiff";
import { namingConventionLabel } from "../hooks/useNamingConventions";
import { buildTableUpdateInput, refusedAsStale, refusedColumnOf } from "./tables/helpers";
import { RegisterTableForm } from "./tables/RegisterTableForm";
import { ListedNamesBlock } from "./tables/ListedNamesBlock";
import { SuggestionsBadge, TableSuggestionsModal } from "./tables/TableSuggestions";
import { useDialogParam } from "../components/modal/useDialogParam";
import { ParameterizedBadge } from "./tables/ParameterizedBadge";
import { DerivedTagFilter } from "./tables/DerivedTagFilter";
import {
  generatedTagsOf,
  PARAMETERIZED_TAG,
  requiresParameters,
  tagReader,
  tagText,
} from "./tables/derivedTags";
import { useTagAssignments, useTechnicalScope } from "../hooks/useTagQueries";
import {
  countOf,
  SUGGESTIONS_PARAM,
  useSuggestionCounts,
  type SuggestedTable,
} from "./tables/suggestionCounts";
import { ViewDefinitionForm } from "./tables/ViewDefinitionForm";
import { profileDialogInputs } from "./tables/useProfileRunsParam";
import { ModelingForm } from "./tables/ModelingForm";
import { StarSchemaWizard } from "./tables/modeling/StarSchemaWizard";
import { DataVaultWizard } from "./tables/modeling/DataVaultWizard";
import { TableReadView } from "./tables/TableReadView";
import { TABLE_SECTIONS, type TableSection } from "./tables/tableSections";
import { COLUMN_TABS, type ColumnTab } from "./tables/columnTopics";
import { EndpointErrorMark } from "./tables/EndpointErrorMark";
import { ReplicatingMark } from "./tables/ReplicatingMark";
import { buildOf } from "./tables/replicaBuild";
import { ReplicaBuildsContext } from "./tables/replicaBuildsContext";
import { TablePreviewPane } from "./tables/TablePreviewPane";
import { usePanelLeave } from "../components/list/panelLeave";
import { FormField, FormFooter, FormLayout } from "../components/form/FormLayout";
import { NativeParamsModal } from "../components/NativeParamsModal";
import { previewSql, requiredParamColumns } from "../components/nativeParams";
import { TagControl } from "../components/TagControl";
import { TableEditForm } from "./tables/TableEditForm";
import { draftFromRegistration, duplicateOfTable, type Registration } from "./tables/draftTable";
import { notifySuccess } from "../lib/notifySuccess";
import { REQUEST_QUEUED } from "../hooks/useMaterializeBecomesRequest";
import { useCreateTable } from "./tables/useCreateTable";
import { registeredOf, type Registered } from "./tables/useManyTables";
import { YourDataStep } from "./tables/YourDataStep";
import { PanelWorking } from "./sources/PanelWorking";
import { useNavPayload } from "../hooks/useNavPayload";
import { useDependentsDialog } from "../hooks/useDependentsDialog";
import { roleTtlValid, tableTtlSignalError } from "./tables/roleTtl";
import { rootFieldsValid } from "./tables/rootFields";
import { declaredPaging, pagingChanged, pagingInput, pagingProblem } from "./tables/paging";
import { refusalError, serverMessage } from "../i18n/serverMessage";
import {
  replicateContradictsLoadProtection,
  resolvedReplicate,
} from "../components/admin/replicate";
import {
  ListTable,
  ListHead,
  ListGroupRow,
  ListPager,
  ListRow,
  ListEmpty,
} from "../components/list/ListTable";
import { useListSortGroup, type ListColumn } from "../components/list/useListSortGroup";
import { PageLoading } from "../components/PageLoading";
import { useCapability } from "../hooks/useCapability";
import { hidingDomains } from "../lib/capabilities";
import { domainToSqlName } from "../naming";
import { SplitPane } from "../components/list/SplitPane";
import { useRememberedDetail } from "../components/list/useDetailParam";
import {
  detailListOf,
  domainNarrowing,
  searchNarrowing,
  shownBy,
} from "../components/list/leftOut";
import { useListSelection } from "../components/list/listSelection";
import { CountStrip } from "../components/list/CountStrip";
import { FilterLine } from "../components/list/FilterLine";
import { statusNarrowing, useStatusFilter } from "../components/list/statusFilter";
import { ListBulkBar } from "../components/list/ListBulkBar";
import { isPlatformSource } from "../lib/platformSources";
import { assignableDomainIds } from "../lib/internalDomains";
import { PageActions } from "../components/PageActions";
import { PageCommand } from "../components/PageCommand";
import { CreateButton } from "../components/CreateButton";

/** REQ-1921: a table is withdrawn by itself or through its source, as its row's badge says. */
const tableStatusOf = (t: RegisteredTable) =>
  t.withdrawn || t.sourceWithdrawn ? "withdrawn" : "active";

const columnTypes = (cols: { name: string; dataType: string }[]): Record<string, string> =>
  Object.fromEntries(cols.map((c) => [c.name, c.dataType]));

export function TablesPage({ viewsOnly = false }: { viewsOnly?: boolean } = {}) {
  // REQ-1918: a delete is refused while anything depends on the object; this lists them.
  const refusal = useDependentsDialog();
  const { t: translate, i18n } = useTranslation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const {
    tables,
    loading: tablesLoading,
    error: tablesError,
    refetch: refetchTables,
    // REQ-1921: the withdrawn tables are listed too, marked, so they can be put back.
  } = useTableDetails({ includeWithdrawn: true });
  const { withdrawTable, putBackTable } = useTableWithdrawal();
  const putBackRegions = usePutBackRegions();
  const { sources, refetch: refetchSources } = useSources();
  const { domains, refetch: refetchDomains } = useDomains();
  const { dataProducts } = useDataProducts(); // REQ-1634
  const listedNames = useListedNames(); // REQ-2153
  const { relationships } = useAllRelationships();
  // REQ-2187: the ERD in the list's place, its state in the URL.
  const erd = useErdView();
  // `?source=` seeds the filter box, and seeds it again whenever it changes while the page stays
  // mounted (the tour moves /tables?source=dq-checker -> /tables?source=pet-store-sqlite in place).
  const sourceParam = searchParams.get("source");
  const [tableSearch, setTableSearch] = useState(sourceParam ?? "");
  const [seededSource, setSeededSource] = useState(sourceParam);
  if (sourceParam !== seededSource) {
    setSeededSource(sourceParam);
    setTableSearch(sourceParam ?? "");
  }
  const { checkedDomains, domainsEnabled, ensureDomainChecked } = useDomainFilter();
  // REQ-1944: without table_registration the page is a governance surface -- the tables of the
  // domains the caller's hiding rights reach, editable only in how their columns are hidden.
  // REQ-1327: the views surface asks create_view, never table_registration.
  const tableEditor = useCapability(viewsOnly ? "create_view" : "table_registration");
  const hidingOnly = !tableEditor;
  const { selectedRoles, actingRoles } = useAuth();
  const governedDomains = useMemo(
    () => (hidingOnly ? hidingDomains(selectedRoles) : null),
    [hidingOnly, selectedRoles],
  );
  // REQ-2241: the open table and its section are the URL (`?table=<id>&section=<section>`): a link
  // from elsewhere (its checkers, its source, a graph's column link) lands on the table itself, and
  // Back returns to the panel and section before. The section is the same in the read view and the
  // edit form, so opening the editor keeps the tab that was being read.
  // REQ-2260: and the one left open is open again on coming back.
  // The tables the list holds: not the platform sources' (the ERD in its place draws those too, and
  // a click on one opens its panel, read only: REQ-2187), on Views only views, and for a
  // governance surface only its domains'.
  const listableTables = useMemo(
    () =>
      tables.filter(
        (t) =>
          (erd.on || !isPlatformSource(t.sourceId)) &&
          (!viewsOnly || t.viewSql) &&
          (governedDomains === null || governedDomains.has(t.domainId ?? "")),
      ),
    [tables, viewsOnly, governedDomains, erd.on],
  );
  // REQ-1922: the region selector filters the list; a name search crosses regions (filter off).
  const { regions, connected, error: regionError } = useRegionChoices();
  const [regionSel, setRegionSel] = useRegionSelection(regions, connected);
  const hasRegions = regions.length > 0;
  const [settings, setSettings] = useState<PlatformSettings | null>(null);
  const [settingsFailure, setSettingsFailure] = useState<{ error: unknown } | null>(null);
  // Whether a table's panel is open, as the last render found it: replica builds are asked for
  // often while one is, and a table's TTL text, which the search reads, is told by its build.
  const [panelOpen, setPanelOpen] = useState(false);
  // One request for every row; asked for often only while a build runs or a detail is open.
  const { replicaBuilds } = useReplicaBuilds({ watching: panelOpen });
  // REQ-1443: every tag a row carries, derived and assigned, each found by tag:NAME.
  const { tagAssignments } = useTagAssignments();
  const { technicalScope } = useTechnicalScope();
  const tagsOf = useMemo(
    () => tagReader(tagAssignments, technicalScope),
    [tagAssignments, technicalScope],
  );
  // Every text a table's row shows, which the filter searches; the row below draws the same.
  const tableRowTexts = (t: RegisteredTable) => {
    const checker = sources.find((s) => s.id === t.sourceId)?.type;
    return [
      t.sourceId === DERIVED_SOURCE_ID ? translate("tablesPage.derived") : t.sourceId,
      domainsEnabled && t.domainId ? domainToSqlName(t.domainId) : "",
      t.alias || t.tableName,
      t.tableName,
      t.withdrawn || t.sourceWithdrawn ? translate("tablesPage.withdrawn") : "",
      t.modelingRole ? translate(`tablesPage.modelingRole.${t.modelingRole}`) : "",
      ...generatedTagsOf(t).map((tag) => translate(`tablesPage.tagName.${tag}`)),
      requiresParameters(t) ? translate(`tablesPage.tagName.${PARAMETERIZED_TAG}`) : "",
      ...tagsOf(t).map(tagText),
      t.businessKey.length > 0 ? translate("tablesPage.history.badge") : "",
      checker === "soda" || checker === "great_expectations"
        ? translate(`tablesPage.checker.${checker}`)
        : "",
      ...t.productIds.map((id) => dataProducts.find((p) => p.id === id)?.name ?? id),
      t.gqlNamingConvention
        ? namingConventionLabel(translate, t.gqlNamingConvention)
        : translate("tablesPage.inheritSource"),
      t.cacheTtl != null ? ttlText(t.cacheTtl, translate) : translate("tablesPage.inherit"),
      getEffectiveTableTtl(t),
      hasRegions ? (t.region ?? translate("regionSelector.noRegion")) : "",
      String(t.columns.length),
    ];
  };
  // REQ-2277 rule 9: a table is open only while the list -- the domains in view, the search --
  // shows its row. The ERD in the list's place shows every table the list holds.
  const tableNarrowings = [
    domainNarrowing<RegisteredTable>(
      translate,
      checkedDomains.size > 0 ? checkedDomains : null,
      ensureDomainChecked,
      (t) => (t.domainId ? [t.domainId] : []),
    ),
    searchNarrowing<RegisteredTable>(
      translate,
      tableSearch,
      () => setTableSearch(""),
      tableRowTexts,
    ),
  ];
  // REQ-2277 (amended 2026-12-20): the count strip's status chip narrows the list, named in the URL.
  const [tableStatus, setTableStatus] = useStatusFilter();
  const statusNarrowed = statusNarrowing<RegisteredTable>(
    translate,
    tableStatus,
    tableStatusOf,
    () => setTableStatus(""),
  );
  const detail = useRememberedDetail(
    viewsOnly ? "views" : "tables",
    detailListOf(
      translate,
      tablesLoading ? null : listableTables,
      (t) => String(t.id),
      (t) => `${t.sourceId}.${t.tableName}`,
      erd.on ? [] : [...tableNarrowings, statusNarrowed],
    ),
    // REQ-2425: a favorite opens with its own panel, or none.
    { reopen: erd.favorite === null },
  );
  const section: TableSection =
    detail.tab !== null && (TABLE_SECTIONS as string[]).includes(detail.tab)
      ? (detail.tab as TableSection)
      : "identity";
  const setSection = detail.setTab;
  const { roles, refetch: refetchRoles } = useRoles();
  const domainHints = domains.map((d) => d.id);
  const { fetchColumns: getAvailableColumnsMetadata, late: lateColumns } =
    useAvailableColumnsMetadataLazy();
  const { generateTableDescription } = useGenerateTableDescription();
  const { generateColumnDescription } = useGenerateColumnDescription();
  const getColumnDependents = useColumnDependents();
  const { updateTable } = useUpdateTable();
  const { deleteTable } = useDeleteTable();
  const { purgeCacheByTable } = usePurgeCacheByTable();
  const { forceRegen } = useForceRegen();
  const { deployViewToDb } = useDeployViewToDb();
  const { suggestTableAlias } = useSuggestTableAlias();
  const [loading, setLoading] = useState(true);
  // `?open=<source>.<table>` names the table to open by its name instead -- a demo tour's step names
  // a table so, whatever id the org gave it -- on `section` and, in Columns, `tab`.
  const openParam = searchParams.get("open");
  const opened = openParam
    ? tables.find(
        (t) =>
          `${t.sourceId}.${t.tableName}` === openParam || `${t.sourceId}.${t.alias}` === openParam,
      )
    : undefined;
  const expanded: number | null = detail.id !== null ? Number(detail.id) : null;
  // REQ-2277 rule 4: the table `?open=` resolved to is named by `?table=<id>` -- the open table's
  // deep link -- in place of `?open=`, replacing the entry; `section`, `tab` and `column` stay.
  // A table the list leaves out is named by `?table=` already: the page says why it is not shown.
  const openedId =
    detail.id === null && detail.outOfList === null && opened ? String(opened.id) : null;
  const resolveOpened = detail.resolve;
  useEffect(() => {
    if (openedId !== null) resolveOpened(openedId);
  }, [openedId, resolveOpened]);
  const setExpanded = (id: number | null) =>
    id === null ? detail.close() : detail.open(String(id));
  if ((expanded !== null) !== panelOpen) setPanelOpen(expanded !== null);
  // REQ-1386: table whose governed SELECT * preview modal is open.
  const [previewTable, setPreviewTable] = useState<RegisteredTable | null>(null);
  // Table awaiting native-param entry before its profile sample can run.
  const [profileParamsTable, setProfileParamsTable] = useState<RegisteredTable | null>(null);
  const [showForm, setShowForm] = useState(false);
  // REQ-2234: several tables just registered: the panel shows their data, the first in view.
  const [registeredMany, setRegisteredMany] = useState<Registered | null>(null);
  // REQ-1164: entity/fact modeling; REQ-2199: + Model's drop down also opens a method's wizard,
  // in the panel too (amended 2026-11-27: its step choices are the panel's command bar).
  const [showModeling, setShowModeling] = useState<false | "entityFact" | "star" | "vault">(false);
  // REQ-2115: Polly's read_screen reads the page's view from here, and the modeling form or wizard
  // open (a wizard's step is published by the step itself). A table is named only once the list
  // holds it, so a link to one that does not exist reads as none.
  useScreenInputs(viewsOnly ? "/views" : "/tables", {
    view: erd.on ? "erd" : "list",
    table: tables.find((tb) => tb.id === expanded)?.id ?? null,
    domains: erd.focus.domains,
    objects: erd.focus.objects,
    modeling: showModeling || null,
    // REQ-2277: the profile runs dialog, as the URL names it, once a table is open.
    ...profileDialogInputs(expanded !== null ? searchParams : null),
  });
  // REQ-1318: Views-page definition-mode flow (SQL editor vs metric/dimension picker).
  const [showViewForm, setShowViewForm] = useState(false);
  const [editingViewDef, setEditingViewDef] = useState<RegisteredTable | null>(null);
  const [error, setError] = useState<string | null>(null);
  // REQ-2367: the column the last Save was refused over; its page of the columns opens.
  const [refusedColumn, setRefusedColumn] = useState<{ column: string } | null>(null);
  // REQ-2180 (amended 2026-11-24): each table's suggestion count, seen by its domain's stewards
  // and owners, and the table whose suggestions are open.
  const suggestionCounts = useSuggestionCounts(setError);
  // REQ-2277 rule 4: the open suggestions are the URL's, `?suggestions=<table id>`.
  const suggestionsParam = useDialogParam(SUGGESTIONS_PARAM);
  const suggestionsOf: SuggestedTable | null =
    suggestionsParam.value === null
      ? null
      : (tables.find((tb) => tb.id === Number(suggestionsParam.value)) ?? null);
  // `?column=<name>` with `?table=`: that column's row is marked and brought into view.
  const columnParam = searchParams.get("column");
  // `?tab=<tab>`: the Columns section's tab.
  const tabParam = searchParams.get("tab");
  const linkedColumnTab =
    tabParam && (COLUMN_TABS as string[]).includes(tabParam) ? (tabParam as ColumnTab) : undefined;
  // REQ-1940: sort and group are the shared list mechanism.
  const filteredTables = shownBy(listableTables, tableNarrowings);
  const listColumns = useMemo<ListColumn<RegisteredTable>[]>(
    () => [
      {
        key: "source",
        label: translate("tablesPage.colSource"),
        sortValue: (t) => t.sourceId,
        groupValue: (t) => t.sourceId,
      },
      {
        key: "domain",
        label: translate("tablesPage.colDomain"),
        sortValue: (t) => t.domainId ?? "",
        groupValue: (t) => (t.domainId ? domainToSqlName(t.domainId) : "(none)"),
      },
      {
        key: "table",
        label: translate("tablesPage.colTable"),
        sortValue: (t) => t.alias || t.tableName,
      },
      { key: "cols", label: translate("tablesPage.colCols"), sortValue: (t) => t.columns.length },
    ],
    [translate],
  );
  const nameSearchActive = tableSearch.trim().length > 0;
  // The tables the count strip counts: every narrowing but its own status chip.
  const { visible: countedTables, hidden: regionHidden } = nameSearchActive
    ? { visible: filteredTables, hidden: 0 }
    : filterByRegion(filteredTables, regionSel, connected, (t) => t.region ?? null);
  const regionTables = shownBy(countedTables, [statusNarrowed]);
  const sortGroup = useListSortGroup(regionTables, listColumns, "tables");
  // REQ-2240: tables selected and deleted together; the header's box takes every table shown.
  const shownTableIds = useMemo(() => regionTables.map((tbl) => tbl.id), [regionTables]);
  const selection = useListSelection(shownTableIds);
  const deleteTables = useDeleteTables();
  const groupBy = sortGroup.groupBy;
  const { domainAccess } = useAuth();
  // REQ-1531: the domains a table may be moved to -- those the member may change, as the
  // register form offers them.
  const movableDomains = assignableDomainIds(domainHints).filter(
    (d) => domainAccess.includes("*") || domainAccess.includes(d),
  );
  // REQ-1620: the rows are read as the roles the user acts as -- one role, or under "Role: All"
  // the set, which the server serves as its meta-role -- as every other page reads them.
  const actingRole = actingRoles;
  // REQ-1592: the model-report download. Busy while the server builds the workbook.
  const [reportBusy, setReportBusy] = useState(false);

  // Per-table profile state: tableId → profile result or "loading"
  const [tableProfiles, setTableProfiles] = useState<
    Record<
      number,
      { columns: string[]; rows: Record<string, unknown>[]; rowCount: number } | "loading" | string
    >
  >({});

  // Inline edit state for expanded table
  const [editingTable, setEditingTable] = useState<RegisteredTable | null>(null);
  // #98: the row copied into the edit form can come from a stale cache snapshot (the
  // localStorage-restored Apollo cache, before the post-navigation refetch lands). The
  // JSON of the row as copied; while the form still matches it (user hasn't typed),
  // a fresher tables result replaces the form state. First keystroke ends the follow.
  const pristineEdit = useRef<string | null>(null);
  // The same, where rendering needs it: what the open edit is compared with to say "changed".
  const [pristine, setPristine] = useState<string | null>(null);
  // Leaving a form in the panel with unsaved changes asks first; the page's own openers of
  // other forms go through the same guard as the panel's close and the list's rows.
  const leave = usePanelLeave();
  const [editingColumnTypes, setEditingColumnTypes] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  // REQ-2109 (settled): a table or view being created -- what its create step chose. Its settings
  // are edited in the same sections as an editor's (editingTable holds them) until Save registers it.
  const [newRegistration, setNewRegistration] = useState<Registration | null>(null);
  const createTable = useCreateTable();

  // Cache state
  const [cacheTtlEdits, setCacheTtlEdits] = useState<
    Record<number, { value: string; dirty: boolean; saving: boolean }>
  >({});
  const [purging, setPurging] = useState<Record<number, boolean>>({});
  // REQ-968 forced run: the table the operator is rebuilding, and the reason the server records on
  // the event. The reason is asked for rather than defaulted — a forced rebuild with no why is the
  // one the estate's history cannot explain later.
  const [regenTable, setRegenTable] = useState<RegisteredTable | null>(null);
  const [regenReason, setRegenReason] = useState("");
  const [regenning, setRegenning] = useState(false);
  const [regenQueued, setRegenQueued] = useState<string | null>(null);
  const [deploying, setDeploying] = useState<Record<number, boolean>>({});
  const [deployMsg, setDeployMsg] = useState<Record<number, { success: boolean; message: string }>>(
    {},
  );

  const readSettings = useCallback(
    () =>
      fetchSettings()
        .then(setSettings, (error: unknown) => setSettingsFailure({ error }))
        .finally(() => setLoading(false)),
    [],
  );

  const reload = useCallback(() => {
    setLoading(true);
    // tables/sources/domains/roles come from useQuery subscribers; refetch revalidates
    // their caches. Settings is still an imperative REST read (fetch(), not GraphQL).
    // These refetches outlive this callback (a subsequent navigation can abort them in
    // flight), so an unhandled rejection here becomes an uncaught error in the page —
    // Apollo's own error state already reflects the failure, so just swallow it.
    // Returned so a caller that must not act on pre-reload data (handleSaveEdit) can await it.
    // Callers that only want a background revalidation ignore the promise, as before.
    return Promise.all([
      refetchTables().catch(() => {}),
      refetchSources().catch(() => {}),
      refetchDomains().catch(() => {}),
      refetchRoles().catch(() => {}),
      readSettings(),
    ]);
  }, [refetchTables, refetchSources, refetchDomains, refetchRoles, readSettings]);

  // Seed/refresh per-table TTL edits whenever the tables list changes. Preserve any
  // in-progress dirty edit so a background cache-and-network refetch can't clobber it.
  useEffect(() => {
    setCacheTtlEdits((prev) => {
      const next: Record<number, { value: string; dirty: boolean; saving: boolean }> = {};
      // A table being created is not in the list yet: what was typed for it is kept.
      for (const [id, edit] of Object.entries(prev)) {
        if (edit.dirty && !tables.some((tbl) => tbl.id === Number(id))) next[Number(id)] = edit;
      }
      for (const tbl of tables) {
        const existing = prev[tbl.id];
        next[tbl.id] =
          existing && existing.dirty
            ? existing
            : {
                value: tbl.cacheTtl != null ? String(tbl.cacheTtl) : "",
                dirty: false,
                saving: false,
              };
      }
      return next;
    });
  }, [tables]);

  // #98: while the edit form is pristine (form state still equals the row as copied),
  // follow the tables query — a fresher result for the same table replaces the copy.
  // The first user edit diverges the form from the pristine JSON and ends the follow,
  // so an in-progress edit is never clobbered (same contract as cacheTtlEdits above).
  useEffect(() => {
    setEditingTable((current) => {
      if (current === null || pristineEdit.current === null) return current;
      if (JSON.stringify(current) !== pristineEdit.current) return current;
      const fresh = tables.find((tbl) => tbl.id === current.id);
      if (!fresh) return current;
      const freshJson = JSON.stringify(fresh);
      if (freshJson === pristineEdit.current) return current;
      pristineEdit.current = freshJson;
      setPristine(freshJson);
      return JSON.parse(freshJson);
    });
  }, [tables]);

  function getEffectiveTableTtl(t: RegisteredTable): string {
    const source = sources.find((s) => s.id === t.sourceId);
    const ttl = t.cacheTtl ?? source?.cacheTtl;
    if (ttl === NEVER_EXPIRES) {
      // REQ-2031: a replica that never goes stale says when it landed, where its TTL would.
      const landed = buildOf(replicaBuilds?.builds, t)?.completedAt;
      const said = ttlText(ttl, translate);
      return landed
        ? translate("cacheTtl.asOf", {
            ttl: said,
            when: new Date(landed).toLocaleString(i18n.language),
          })
        : said;
    }
    if (t.cacheTtl != null) return `${t.cacheTtl}s (custom)`;
    if (source?.cacheTtl != null) return `${source.cacheTtl}s (from source)`;
    if (settings) return `${settings.cache.default_ttl}s (global)`;
    return "default";
  }

  // A table whose source caches its results (a remote API's) has a cache to drop; the panel's
  // head offers that for it alone.
  const hasCacheable = (table: RegisteredTable) => {
    const srcType = sources.find((s) => s.id === table.sourceId)?.type;
    return srcType === "graphql_remote" || srcType === "openapi" || srcType === "grpc_remote";
  };

  const handlePurgeTableCache = async (tableId: number) => {
    setPurging((prev) => ({ ...prev, [tableId]: true }));
    setError(null);
    try {
      const result = await purgeCacheByTable(tableId);
      if (!result.success) throw refusalError(result);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setPurging((prev) => ({ ...prev, [tableId]: false }));
    }
  };

  const handleForceRegen = async () => {
    if (regenTable === null) return;
    const table = regenTable;
    setRegenning(true);
    setError(null);
    try {
      const result = await forceRegen(table.id, regenReason);
      if (!result.success) throw refusalError(result);
      setRegenQueued(
        translate("tablesPage.runNowQueued", {
          table: `${table.schemaName}.${table.tableName}`,
        }),
      );
      setRegenTable(null);
      setRegenReason("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setRegenning(false);
    }
  };

  useEffect(() => {
    // useQuery hooks (tables/sources/domains/roles) fetch on mount automatically.
    // Only the imperative REST call (fetchSettings) needs explicit initialization.
    void readSettings();
  }, [readSettings]);

  // Reset pagination when filters change
  const resetPage = sortGroup.setPage;
  useEffect(() => {
    resetPage(0);
  }, [tableSearch, checkedDomains, groupBy, resetPage]);

  // REQ-1592: send the page's domain filter along, so the workbook covers what the page shows. A
  // selection of every domain is no selection at all — omitting the parameter then leaves the
  // caller's own authority to decide, which is what the server does with an absent `domains`.
  const downloadReport = async () => {
    const narrowed = checkedDomains.size > 0 && checkedDomains.size < domains.length;
    setReportBusy(true);
    setError(null);
    try {
      await downloadModelReport(narrowed ? [...checkedDomains] : undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setReportBusy(false);
    }
  };

  // REQ-2198: the panel's Delete (PanelDelete) shows the delete's progress and says why one
  // failed; it resolves once the list is read again without the table.
  const handleDelete = async (id: number) => {
    const result = await deleteTable(id);
    const name = tables.find((tbl) => tbl.id === id)?.tableName ?? String(id);
    if (refusal.refused(result, name)) return false;
    if (!result.success) throw new Error(serverMessage(result, result.message));
    await reload();
  };

  const handleProfile = async (tableId: number, paramValues?: Record<string, string>) => {
    const existing = tableProfiles[tableId];
    if (existing !== undefined && existing !== "loading") {
      setTableProfiles((prev) => {
        const next = { ...prev };
        delete next[tableId];
        return next;
      });
      return;
    }
    if (!actingRole) {
      setTableProfiles((prev) => ({ ...prev, [tableId]: "No active role" }));
      return;
    }
    // A table with required native params (isRequiredParam) cannot be sampled bare:
    // collect the params first, then profile through the governed SQL pipeline
    // with the params as WHERE predicates.
    const table = tables.find((tbl) => tbl.id === tableId);
    if (table && requiredParamColumns(table).length > 0 && paramValues === undefined) {
      setProfileParamsTable(table);
      return;
    }
    setTableProfiles((prev) => ({ ...prev, [tableId]: "loading" }));
    try {
      if (table && paramValues !== undefined) {
        const result = await runSql(previewSql(table, paramValues), actingRole);
        if (result.error) throw new Error(result.error);
        // A sample landed in the results store is there, not here: said, not profiled as empty.
        if (result.redirect)
          throw new Error(resultRedirectText(translate, i18n.language, result.redirect));
        setTableProfiles((prev) => ({
          ...prev,
          [tableId]: { columns: result.columns, rows: result.rows, rowCount: result.rows.length },
        }));
      } else {
        const result = await profileTable(tableId, actingRole);
        setTableProfiles((prev) => ({ ...prev, [tableId]: result }));
      }
    } catch (e) {
      setTableProfiles((prev) => ({
        ...prev,
        [tableId]: e instanceof Error ? e.message : String(e),
      }));
    }
  };

  const startEditing = (t: RegisteredTable) => {
    setEditingTable(JSON.parse(JSON.stringify(t)));
    pristineEdit.current = JSON.stringify(t);
    setPristine(pristineEdit.current);
    setEditingColumnTypes({});
    getAvailableColumnsMetadata(t.sourceId, t.schemaName, t.tableName)
      .then((meta) => {
        if (meta) setEditingColumnTypes(columnTypes(meta));
      })
      .catch(() => {});
  };

  // The types of a source that was still starting arrive once its server answers.
  useEffect(() => {
    if (
      lateColumns &&
      lateColumns.sourceId === editingTable?.sourceId &&
      lateColumns.schemaName === editingTable.schemaName &&
      lateColumns.tableName === editingTable.tableName
    ) {
      setEditingColumnTypes(columnTypes(lateColumns.columns));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- applied once per answer
  }, [lateColumns]);

  // A problem the edit met leaves with it: the next form opened is not about that table.
  const cancelEditing = () => {
    setEditingTable(null);
    setNewRegistration(null);
    setError(null);
  };

  // REQ-2109 (settled): the create step chose what is registered; its settings follow in the same
  // sections as the editor's, on the table as it will be registered.
  const startCreating = (
    registration: Registration,
    draft = draftFromRegistration(registration),
  ) => {
    setShowForm(false);
    setShowViewForm(false);
    setExpanded(null);
    setSection("identity");
    startEditing(draft);
    setNewRegistration(registration);
  };
  // Duplicate, from a table's panel head: the same create form as a registration's, filled from
  // the table's settings and columns under a new name.
  const handleDuplicate = (table: RegisteredTable) => {
    const { registration, draft } = duplicateOfTable(table);
    setError(null);
    startCreating(registration, draft);
  };
  // A view handed over from the SQL editor's + View is created here, with every setting.
  // REQ-2234: one table picked on a source's Register tables step is created here, with every
  // setting, as one picked on this page is.
  useNavPayload<{ createView?: Registration; createTable?: Registration }>((payload) => {
    if (payload.createView) startCreating(payload.createView);
    if (payload.createTable) startCreating(payload.createTable);
  });

  // One Save registers the table with every setting its form holds, then shows it.
  const handleCreate = async () => {
    if (!editingTable || !newRegistration) return;
    setError(null);
    const problem = saveProblem(editingTable);
    if (problem !== null) {
      setError(problem);
      return;
    }
    const staged = cacheTtlEdits[editingTable.id]?.value;
    const cacheTtl =
      staged === undefined ? editingTable.cacheTtl : staged === "" ? null : Number(staged);
    setSaving(true);
    try {
      const outcome = await createTable(editingTable, newRegistration, cacheTtl);
      if (outcome.refused) {
        setError(serverMessage(outcome.refused, outcome.refused.message));
        setRefusedColumn(refusedColumnOf(outcome.refused));
        return;
      }
      if (outcome.requested)
        notifySuccess(serverMessage(outcome.requested, outcome.requested.message));
      // A table registered into a domain the filter has not seen (one with no tables until now)
      // would otherwise stay hidden from the list until a reload.
      ensureDomainChecked(editingTable.domainId);
      setEditingTable(null);
      setNewRegistration(null);
      await reload();
      // The table just registered is selected and its detail shown.
      if (outcome.registered) setExpanded(outcome.registered.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const updateEditCol = (
    i: number,
    key: string,
    value: string | string[] | boolean | MaskEntry[],
  ) => {
    if (!editingTable) return;
    const next = { ...editingTable };
    next.columns = [...next.columns];
    // REQ-2171: a subtype describes the type it came with; a new type has none.
    next.columns[i] = {
      ...next.columns[i],
      [key]: value,
      ...(key === "dataType" ? { subtype: null } : {}),
    };
    setEditingTable(next);
  };

  // REQ-1484: the pending edit's dependent artifacts, held while the administrator decides. Null =
  // nothing to confirm.
  const [pendingDependents, setPendingDependents] = useState<ColumnDependentsResult[] | null>(null);
  // REQ-1969: the confirmation the listed consequences were answered with; null when the list is
  // the advisory check's, which the save does not wait on.
  const [pendingConfirmation, setPendingConfirmation] = useState<string | null>(null);

  // REQ-1484: warn before a save that renames a column's SQL alias or drops a column, because both
  // break artifacts authored against it. The check runs BEFORE the save — a renamed column is
  // located by the exposed name it still carries in the registry.
  const handleSaveEdit = async () => {
    if (!editingTable) return;
    const stored = tables.find((t) => t.id === editingTable.id);
    if (!stored) {
      await performSaveEdit();
      return;
    }
    const { renamed, removed } = diffEditedColumns(stored.columns, editingTable.columns);
    if (renamed.length === 0 && removed.length === 0) {
      await performSaveEdit();
      return;
    }
    setError(null);
    setSaving(true);
    try {
      const found = advisoryOnly(await getColumnDependents(editingTable.id, renamed, removed));
      if (found.length > 0) {
        setPendingConfirmation(null);
        setPendingDependents(found);
        return;
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return;
    } finally {
      setSaving(false);
    }
    await performSaveEdit();
  };

  // What Save refuses of the table in the form before any mutation runs, the same when it is
  // created and when it is edited; null when nothing.
  const saveProblem = (editingTable: RegisteredTable): string | null => {
    // REQ-1907: an invalid role TTL row blocks the whole save before any mutation runs.
    if (!roleTtlValid(editingTable.roleTtl)) {
      return translate("tableEditForm.roleTtlFixErrors");
    }
    // REQ-627: a custom root field that is not a GraphQL name, or one name for both, blocks it.
    if (!rootFieldsValid(editingTable.rootFields)) {
      return translate("tableEditForm.rootFieldsFixErrors");
    }
    // REQ-318: paging the table cannot take blocks the save too (the server refuses it by name).
    if (
      editingTable.pagingKind !== null &&
      pagingProblem(
        editingTable.pagingKind,
        editingTable.pagination,
        editingTable.pagingCeilingRows,
      ) !== null
    ) {
      return translate("tableEditForm.pagingFixErrors");
    }
    const source = sources.find((s) => s.id === editingTable.sourceId);
    const effectiveLoadProtected = editingTable.loadProtected ?? source?.loadProtected ?? false;
    // REQ-930: a ttl/ttl_probe signal needs a landing Cache TTL (table, else source) as its clock.
    if (editingTable.viewSql == null) {
      const staged = cacheTtlEdits[editingTable.id]?.value;
      const tableTtl =
        staged === undefined ? editingTable.cacheTtl : staged === "" ? null : Number(staged);
      if (tableTtlSignalError(editingTable, source, tableTtl ?? source?.cacheTtl ?? null)) {
        return translate("tableEditForm.loadManagementFixErrors");
      }
      // REQ-826: load protection with Replicate = Never is contradictory.
      if (
        replicateContradictsLoadProtection(
          resolvedReplicate(editingTable.replicate, source?.replicate),
          effectiveLoadProtected,
        )
      ) {
        return translate("replicateSelect.neverWithLoadProtection");
      }
    }
    return null;
  };

  const performSaveEdit = async (confirmed: string | null = null) => {
    if (!editingTable) return;
    setError(null);
    const problem = saveProblem(editingTable);
    if (problem !== null) {
      setError(problem);
      return;
    }
    const saved = tables.find((tbl) => tbl.id === editingTable.id);
    // The Cache TTL as typed (staged apart from the table), carried only when it was changed.
    const ttlEdit = cacheTtlEdits[editingTable.id];
    const typedTtl =
      ttlEdit?.dirty !== true
        ? undefined
        : ttlEdit.value.trim() === ""
          ? null
          : parseInt(ttlEdit.value, 10);
    if (typedTtl !== undefined && typedTtl !== null && isNaN(typedTtl)) {
      setError(translate("tableEditForm.loadManagementFixErrors"));
      return;
    }
    const paging = declaredPaging(editingTable.pagination);
    setSaving(true);
    try {
      // REQ-2109 (settled): the table and every setting of it -- naming convention, role TTLs,
      // replicate, load protection, draft, region, Cache TTL and paging -- in one save, applied
      // in one transaction: a refusal of any one saves nothing. A caller who may change only how
      // columns are hidden (REQ-1944) sends the table's other settings as they are stored.
      const result = await updateTable({
        ...buildTableUpdateInput(editingTable),
        ...(confirmed === null ? {} : { confirmed }),
        ...(hidingOnly
          ? {}
          : {
              region: editingTable.region,
              ...(typedTtl === undefined ? {} : { cacheTtl: typedTtl }),
              ...(pagingChanged(saved?.pagination ?? null, editingTable.pagination)
                ? { pagination: paging === null ? null : pagingInput(paging) }
                : {}),
            }),
      });
      const consequences = consequencesOf(result);
      if (consequences !== null) {
        setPendingConfirmation(consequences.confirmation);
        setPendingDependents(consequences.affected);
        return;
      }
      if (!result.success) {
        setError(serverMessage(result, result.message));
        setRefusedColumn(refusedColumnOf(result));
        if (refusedAsStale(result)) {
          // REQ-2307: the form shows the table as it is now, under what changed, for the edit to be
          // made again on top of it.
          const { data } = await refetchTables();
          const current = data?.tables.find((tbl) => tbl.id === editingTable.id);
          if (current === undefined) throw new Error(`table ${editingTable.id} is not listed`);
          setCacheTtlEdits((prev) => ({
            ...prev,
            [current.id]: { ...prev[current.id], dirty: false, saving: false },
          }));
          startEditing(current);
        }
        return;
      }
      if (typedTtl !== undefined) {
        setCacheTtlEdits((prev) => ({
          ...prev,
          [editingTable.id]: { ...prev[editingTable.id], dirty: false, saving: false },
        }));
      }
      if (result.code === REQUEST_QUEUED) notifySuccess(serverMessage(result, result.message));
      // Await the reload before clearing the form. The refetches are otherwise fire-and-forget, so
      // the read view (and any editor re-opened from it) would render off the pre-save cache entry
      // and show the values as they were before this save until the refetch happens to land.
      await reload();
      setEditingTable(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  // One rule for the preview: it is a mode of the panel body, left as soon as what the body shows
  // changes -- another table, its section or column (a head action's or a link's), the edit form,
  // the view-definition editor, or a profile starting. The eye toggles it and "Back to details"
  // closes it; neither is a change of this kind, so neither is handled here.
  const profileInView = expanded === null ? undefined : tableProfiles[expanded];
  useEffect(() => {
    setPreviewTable(null);
  }, [
    expanded,
    section,
    linkedColumnTab,
    columnParam,
    editingTable?.id,
    editingViewDef,
    profileInView,
  ]);
  // A failed settings read goes to the page's error boundary, never taken for the defaults.
  if (settingsFailure !== null) throw settingsFailure.error;

  // Only full-page block on the INITIAL load (no cached tables yet). Background refetches
  // (refetchQueries after mutations, reload()) serve stale-then-fresh from Apollo's cache —
  // blocking the whole page on those hides cached rows unnecessarily and causes test timeouts
  // under concurrent load where backend schema rebuilds extend refetch latency to >10s.
  if (loading || (tablesLoading && tables.length === 0))
    return <PageLoading message={translate("tablesPage.loading")} />;

  // The right-hand panel: a create form while one is open, otherwise the selected table -- its
  // read view, or its edit form once editing has begun. Nothing selected: no panel, and the list
  // has the page.
  const closePanel = () => {
    setRegisteredMany(null);
    setShowForm(false);
    setShowViewForm(false);
    setShowModeling(false);
    setExpanded(null);
    setPreviewTable(null);
    setEditingViewDef(null);
    cancelEditing();
  };
  // REQ-2187: a table clicked in the ERD: its panel, in place of whatever the panel held.
  const openFromErd = (id: string) => {
    setShowForm(false);
    setShowViewForm(false);
    setShowModeling(false);
    setPreviewTable(null);
    setEditingViewDef(null);
    cancelEditing();
    setExpanded(Number(id));
  };
  const selectedTable =
    expanded === null ? null : (tables.find((tb) => tb.id === expanded) ?? null);
  // The table's form: its editor, or -- with no saved table -- the same sections as its create form.
  const editForm = (editing: RegisteredTable, saved: RegisteredTable | null) => (
    <ReplicaBuildsContext.Provider value={replicaBuilds}>
      <TableEditForm
        hidingOnly={hidingOnly}
        domainChoices={movableDomains}
        editingTable={editing}
        setEditingTable={setEditingTable}
        savedTable={saved}
        savedProfilerId={saved?.profilerSourceId ?? null}
        editingColumnTypes={editingColumnTypes}
        cacheTtlEdits={cacheTtlEdits}
        setCacheTtlEdits={setCacheTtlEdits}
        sources={sources}
        roles={roles}
        dataProducts={dataProducts}
        settings={settings}
        saving={saving}
        generateTableDescription={generateTableDescription}
        generateColumnDescription={generateColumnDescription}
        cancelEditing={cancelEditing}
        handleSaveEdit={saved === null ? handleCreate : handleSaveEdit}
        problem={error}
        refusedColumn={refusedColumn}
        // What the create step chose is lost on leaving, so a form creating a table is changed.
        dirty={
          saved === null ||
          JSON.stringify(editing) !== pristine ||
          cacheTtlEdits[editing.id]?.dirty === true
        }
        updateEditCol={updateEditCol}
        relationships={relationships}
        section={section}
        onSectionChange={setSection}
        // REQ-1924: a table registered on its own whose columns its source does not describe.
        declaresColumns={saved === null && newRegistration?.declaresColumns === true}
        textProposal={saved === null ? newRegistration?.textProposal : null}
      />
    </ReplicaBuildsContext.Provider>
  );
  const panelBody =
    registeredMany !== null ? (
      <PanelWorking
        back={translate("yourData.close")}
        onBack={() => {
          setRegisteredMany(null);
          setExpanded(registeredMany.tableIds[0] ?? null);
        }}
        testId="your-data-back"
      >
        <YourDataStep
          registered={registeredMany}
          role={actingRole}
          onOpenQuery={(graphql) => navigate("/query", { state: { query: graphql } })}
        />
      </PanelWorking>
    ) : newRegistration !== null && editingTable !== null ? (
      editForm(editingTable, null)
    ) : editingViewDef ? (
      // REQ-1318: a view's definition is edited in the panel, with a way back to its detail: a
      // working surface is never a dialog over the page. A metric view opens in Metrics mode
      // prefilled; a free-hand view opens in SQL mode.
      <div className="split-pane__fill" data-testid="view-definition-modal">
        <div className="split-pane__bar">
          <Button
            variant="subtle"
            size="compact-sm"
            leftSection={<ArrowLeft size={14} />}
            onClick={() => setEditingViewDef(null)}
            data-testid="view-definition-back"
          >
            {translate("tablesPage.backToDetail")}
          </Button>
          <Text fw={600}>{translate("tablesPage.editViewDefinitionTitle")}</Text>
        </div>
        <ViewDefinitionForm
          editing={editingViewDef}
          domainHints={domainHints}
          updateTable={updateTable}
          onContinue={startCreating}
          onSuccess={() => {
            setEditingViewDef(null);
            reload();
          }}
          onCancel={() => setEditingViewDef(null)}
        />
      </div>
    ) : showForm && !viewsOnly ? (
      <RegisterTableForm
        sources={sources}
        domainHints={domainHints}
        domainAccess={domainAccess}
        checkedDomains={checkedDomains}
        domainsEnabled={domainsEnabled}
        tables={tables}
        roles={roles}
        suggestTableAlias={suggestTableAlias}
        onContinue={startCreating}
        onCancel={() => setShowForm(false)}
        onRegisteredMany={(outcomes) => {
          setShowForm(false);
          setRegisteredMany(registeredOf(outcomes));
        }}
        // REQ-2228: the drafts a bulk dbt registration created are reviewed on Data Products.
        onProductsRegistered={() => {
          setShowForm(false);
          navigate("/data-products");
        }}
        setError={setError}
        problem={error}
      />
    ) : showViewForm && viewsOnly ? (
      <ViewDefinitionForm
        editing={null}
        domainHints={domainHints}
        updateTable={updateTable}
        onContinue={startCreating}
        onSuccess={() => setShowViewForm(false)}
        onCancel={() => setShowViewForm(false)}
      />
    ) : showModeling === "star" ? (
      <StarSchemaWizard
        domains={domains}
        onSuccess={() => {
          setShowModeling(false);
          reload();
        }}
        onClose={() => setShowModeling(false)}
      />
    ) : showModeling === "vault" ? (
      <DataVaultWizard
        domains={domains}
        onSuccess={() => {
          setShowModeling(false);
          reload();
        }}
        onClose={() => setShowModeling(false)}
      />
    ) : showModeling ? (
      <ModelingForm
        domains={domains}
        onSuccess={() => {
          setShowModeling(false);
          reload();
        }}
        onCancel={() => setShowModeling(false)}
      />
    ) : selectedTable ? (
      ((t: RegisteredTable) => {
        const readView = (extra: { actionsOnly?: boolean }) => (
          <TableReadView
            t={t}
            build={buildOf(replicaBuilds?.builds, t)}
            hidingOnly={hidingOnly}
            dataProducts={dataProducts}
            navigate={navigate}
            viewsOnly={viewsOnly}
            onEditDefinition={viewsOnly ? setEditingViewDef : undefined}
            deploying={deploying}
            setDeploying={setDeploying}
            deployMsg={deployMsg}
            setDeployMsg={setDeployMsg}
            tableProfiles={tableProfiles}
            deployViewToDb={deployViewToDb}
            reload={reload}
            startEditing={startEditing}
            onDuplicate={handleDuplicate}
            handleDelete={handleDelete}
            onWithdraw={withdrawTable}
            onPutBack={putBackTable}
            putBackRegions={putBackRegions}
            handleProfile={handleProfile}
            onPreview={(tb) => setPreviewTable((open) => (open?.id === tb.id ? null : tb))}
            source={sources.find((s) => s.id === t.sourceId)}
            relationships={relationships}
            actingRole={actingRole}
            roles={roles}
            onInvalidateCache={!hidingOnly && hasCacheable(t) ? handlePurgeTableCache : undefined}
            invalidating={purging[t.id] === true}
            section={section}
            onSectionChange={setSection}
            columnTab={linkedColumnTab}
            column={
              detail.id !== null && Number(detail.id) === t.id
                ? (columnParam ?? undefined)
                : undefined
            }
            profileColumnsTable={
              // REQ-1934: this table's profile, if its columns table is registered.
              tables.find(
                (tb) =>
                  tb.tableName === `${t.tableName}_profile_columns` &&
                  sources.find((s) => s.id === tb.sourceId)?.type === "data_profiler",
              ) ?? null
            }
            {...extra}
          />
        );
        // Preview is a view of the table inside the panel, with a way back to its detail: a
        // working surface is never a dialog over the page.
        if (previewTable?.id === t.id) {
          return (
            <div className="split-pane__fill" data-testid="table-preview-modal">
              {/* The table's actions stay in the panel's head while its rows are looked at. */}
              {readView({ actionsOnly: true })}
              <ErdFocusActions table={t} />
              <TablePreviewPane table={t} role={actingRole} onBack={() => setPreviewTable(null)} />
            </div>
          );
        }
        if (editingTable?.id !== t.id) {
          return (
            <ReplicaBuildsContext.Provider value={replicaBuilds}>
              {readView({})}
              <ErdFocusActions table={t} />
            </ReplicaBuildsContext.Provider>
          );
        }
        return (
          <>
            {/* While it is edited the panel's head holds the form's Save and Cancel in place
                of the table's actions: none of those can be used from inside a form. */}
            {editForm(editingTable, t)}
          </>
        );
      })(selectedTable)
    ) : null;
  // A form whose Save reports through the page's error: it shows that with its own actions.
  const panelFormOpen = (showForm && !viewsOnly) || editingTable !== null;
  const panelIsReadOnly =
    !showForm &&
    !showViewForm &&
    !showModeling &&
    editingTable === null &&
    previewTable === null &&
    editingViewDef === null;
  const panelTitle =
    // The step says it is Your data itself; the panel stays the registration's.
    registeredMany !== null
      ? translate("tablesPage.panelRegisterTable")
      : newRegistration !== null
        ? translate(viewsOnly ? "tablesPage.panelNewView" : "tablesPage.panelRegisterTable")
        : showForm && !viewsOnly
          ? translate("tablesPage.panelRegisterTable")
          : showViewForm && viewsOnly
            ? translate("tablesPage.panelNewView")
            : showModeling
              ? translate(
                  showModeling === "star"
                    ? "tablesPage.panelStarSchema"
                    : showModeling === "vault"
                      ? "tablesPage.panelDataVault"
                      : "tablesPage.panelNewModel",
                )
              : selectedTable
                ? (selectedTable.alias ?? selectedTable.tableName)
                : "";

  return (
    <div className="page page-sticky-head">
      {/* Anchor the tour waits on before highlighting a step whose element lives in the shell —
          tables-add is absent in viewsOnly, so the header is the one marker both modes render. */}
      <div className="page-header" data-tour="tables-header">
        {/* REQ-2277 (amended 2026-12-22): the status pills on the filter's line; none over the ERD. */}
        <FilterLine
          filter={
            <FilterInput
              value={tableSearch}
              onChange={setTableSearch}
              placeholder={
                viewsOnly
                  ? translate("tablesPage.filterPlaceholderViews")
                  : translate("tablesPage.filterPlaceholderTables")
              }
            />
          }
          counts={
            !erd.on && (
              <>
                <CountStrip
                  items={countedTables}
                  status={{
                    of: tableStatusOf,
                    values: [
                      { value: "active", label: translate("tablesPage.active") },
                      {
                        value: "withdrawn",
                        label: translate("tablesPage.withdrawn"),
                        color: "gray",
                      },
                    ],
                    active: tableStatus,
                    onSelect: setTableStatus,
                  }}
                  testId="tables-counts"
                />
                <DerivedTagFilter
                  tags={listableTables.map(tagsOf)}
                  search={tableSearch}
                  onSearch={(search) => {
                    setTableSearch(search);
                    rememberFilter(search);
                  }}
                />
              </>
            )
          }
        />
        <RegionSelector
          regions={regions}
          connected={connected}
          value={regionSel}
          onChange={setRegionSel}
          hidden={regionHidden}
          error={regionError}
        />
        <PageActions>
          {!viewsOnly && !hidingOnly && (
            <PageCommand
              description={translate("pageCommands.addTable")}
              docs="configuration/#tables"
            >
              <CreateButton
                label={translate("tablesPage.addTable")}
                open={showForm}
                closeLabel={translate("tablesPage.closeForm")}
                data-tour="tables-add"
                data-testid="tables-add-toggle"
                onClick={() =>
                  leave.guard(() => {
                    // The form opens with no problem of its own yet.
                    setError(null);
                    setShowForm(!showForm);
                  })
                }
              />
            </PageCommand>
          )}
          {!hidingOnly && !(viewsOnly && showViewForm) && (
            <PageCommand
              // REQ-1318: on the Views page, Add View opens the definition-mode form
              // (SQL | Metrics toggle); elsewhere it keeps routing to the SQL editor.
              description={translate(
                viewsOnly ? "pageCommands.addView" : "tablesPage.addViewTitle",
              )}
              docs="configuration/#views-governed-computed-datasets"
            >
              <CreateButton
                label={translate("tablesPage.addView")}
                // On the Views page "+ View" is the page's own add, so the filled primary as
                // "+ Table" is on the Tables page; beside "+ Table" it is a secondary.
                variant={viewsOnly ? "filled" : "default"}
                data-testid="views-add-toggle"
                onClick={() =>
                  leave.guard(() => (viewsOnly ? setShowViewForm(true) : navigate("/sql")))
                }
              />
            </PageCommand>
          )}
          {!viewsOnly && !hidingOnly && (
            // REQ-2199: a split button. + Model opens the entity/fact form; its drop down picks
            // the method: Entity/Fact, or the Star Schema or Data Vault wizard.
            <PageCommand description={translate("tablesPage.modelTitle")} docs="modeling/">
              <Button.Group>
                <CreateButton
                  label={translate("tablesPage.model")}
                  variant="default"
                  data-testid="tables-model-toggle"
                  onClick={() => leave.guard(() => setShowModeling("entityFact"))}
                />
                <Menu position="bottom-end" withinPortal transitionProps={{ duration: 0 }}>
                  <Menu.Target>
                    <Button
                      variant="default"
                      px={6}
                      aria-label={translate("tablesPage.modelMenu")}
                      data-testid="tables-model-menu"
                    >
                      <ChevronDown size={14} aria-hidden />
                    </Button>
                  </Menu.Target>
                  <Menu.Dropdown>
                    <Menu.Item
                      onClick={() => leave.guard(() => setShowModeling("entityFact"))}
                      data-testid="tables-model-entity-fact"
                    >
                      {translate("tablesPage.modelEntityFact")}
                    </Menu.Item>
                    <Menu.Item
                      onClick={() => leave.guard(() => setShowModeling("star"))}
                      data-testid="tables-model-star"
                    >
                      {translate("tablesPage.modelStarSchema")}
                    </Menu.Item>
                    <Menu.Item
                      onClick={() => leave.guard(() => setShowModeling("vault"))}
                      data-testid="tables-model-vault"
                    >
                      {translate("tablesPage.modelDataVault")}
                    </Menu.Item>
                  </Menu.Dropdown>
                </Menu>
              </Button.Group>
            </PageCommand>
          )}
          {!viewsOnly && (
            // An ancillary action, reached rarely: a borderless icon keeps it out of the
            // decision the bordered buttons beside it present.
            <PageCommand
              description={translate("tablesPage.reportXlsxTitle")}
              docs="configuration/#tables"
            >
              <ActionIcon
                variant="subtle"
                size="lg"
                data-testid="tables-report-xlsx"
                loading={reportBusy}
                // REQ-1592: the whole model as one reviewable workbook, narrowed by the same domain
                // filter the table below is narrowed by. Download only — never an edit path back in.
                onClick={downloadReport}
                aria-label={translate("tablesPage.reportXlsx")}
              >
                <FileSpreadsheet size={18} />
              </ActionIcon>
            </PageCommand>
          )}
          <PageCommand
            description={translate("tablesPage.erdHelpBody")}
            docs="configuration/#relationships"
          >
            <ErdToggle page="tables" label={translate("tablesPage.viewErd")} />
          </PageCommand>
        </PageActions>
      </div>

      {/* A form open in the panel says its own problem under the panel's head. */}
      {error && !panelFormOpen && (
        <Alert color="red" mb="md" data-testid="tables-error">
          {error}
        </Alert>
      )}
      {regenQueued && (
        <Alert
          color="blue"
          mb="md"
          withCloseButton
          onClose={() => setRegenQueued(null)}
          data-testid="tables-regen-queued"
        >
          {regenQueued}
        </Alert>
      )}

      {/* REQ-1293: a failed `tables` query previously rendered as an empty grid, which reads as
          "this org has no registered tables" — a statement about the org's data that the failed
          request never established. Report the failure instead of impersonating an answer. */}
      {tablesError && (
        <Alert color="red" mb="md" data-testid="tables-load-error">
          {translate("tablesPage.loadFailed", { message: tablesError.message })}
        </Alert>
      )}

      <SplitPane
        outOfList={detail.outOfList}
        testId="tables-split"
        storageKey="provisa.tables.detailWidth"
        title={panelTitle}
        onClose={closePanel}
        leave={leave}
        // Discard: the open edit or create form is dropped before the reader goes where they
        // were going.
        onDiscard={() => {
          cancelEditing();
          setShowForm(false);
          setShowViewForm(false);
          setShowModeling(false);
          setEditingViewDef(null);
        }}
        // Escape closes a table that is only being looked at; it never drops what is being typed.
        closeOnEscape={panelIsReadOnly}
        labels={{
          panel: translate("tablesPage.detailPanel"),
          resize: translate("tablesPage.resizeDetail"),
          expand: translate("tablesPage.expandDetail"),
          restore: translate("tablesPage.restoreDetail"),
          close: translate("tablesPage.closeDetail"),
          backToList: translate("tablesPage.backToList"),
        }}
        list={
          erd.on ? (
            <ErdView
              page="tables"
              viewsOnly={viewsOnly}
              search={tableSearch}
              selected={expanded === null ? null : String(expanded)}
              onOpen={openFromErd}
            />
          ) : (
            <>
              {/* REQ-1327: the bulk bar and the row checkboxes are for the page's editor. */}
              {tableEditor && (
                <ListBulkBar
                  selection={selection}
                  nameOf={(key) => {
                    const found = tables.find((tbl) => String(tbl.id) === key);
                    if (!found) throw new Error(`table ${key} is not listed`);
                    return found.tableName;
                  }}
                  // The tables shown are read again by the call itself: a reload() would show the
                  // page loading and take the refusals the bar names with it.
                  onDelete={(keys) => deleteTables(keys.map(Number))}
                  testId="tables-bulk"
                />
              )}
              <ListTable testId="tables-list" selection={tableEditor ? selection : undefined}>
                <ListHead
                  sortGroup={sortGroup}
                  columns={[
                    { col: "source" },
                    ...(domainsEnabled ? [{ col: "domain" }] : []),
                    { col: "table" },
                    // The columns of settings give way, first to last, when the detail panel
                    // leaves the list too little room: the source, domain and table never do.
                    { label: translate("tablesPage.colNaming"), hide: 1 },
                    { label: translate("tablesPage.colCacheTtl"), hide: 2 },
                    { label: translate("tablesPage.colEffectiveTtl"), hide: 5 },
                    ...(hasRegions
                      ? [{ label: translate("regionSelector.columnHeader"), hide: 4 }]
                      : []),
                    { col: "cols", hide: 3 },
                    "",
                  ]}
                />
                <Table.Tbody>
                  {(() => {
                    const items = sortGroup.paged;

                    if (items.length === 0) {
                      return (
                        <ListEmpty
                          colSpan={(domainsEnabled ? 12 : 11) + (hasRegions ? 1 : 0)}
                          testId="tables-empty"
                        >
                          {/* A list a filter emptied says so, never that nothing is registered. */}
                          {tables.every(
                            (t) => isPlatformSource(t.sourceId) || (viewsOnly && !t.viewSql),
                          )
                            ? translate("tablesPage.empty")
                            : translate("tablesPage.noMatch")}
                        </ListEmpty>
                      );
                    }

                    return items.map((item) => {
                      if (item.type === "header") {
                        return (
                          <ListGroupRow
                            key={`grp-${item.key}`}
                            colSpan={(domainsEnabled ? 9 : 8) + (hasRegions ? 1 : 0)}
                            level={item.level}
                            label={item.label}
                            count={item.count}
                            collapsed={sortGroup.collapsed.has(item.key)}
                            onToggle={() => sortGroup.toggleCollapsed(item.key)}
                          />
                        );
                      }
                      const t = item.row;
                      const row = (
                        <Fragment key={t.id}>
                          <ListRow
                            itemKey={t.id}
                            // A stable per-table anchor (source.table) for tour steps that open one row.
                            data-table-row={`${t.sourceId}.${t.tableName}`}
                            // The row whose detail the right-hand panel is showing.
                            selected={expanded === t.id}
                            aria-selected={expanded === t.id}
                            onClick={() => {
                              setExpanded(expanded === t.id ? null : t.id);
                              // Another table, or none: the panel shows that table's detail.
                              setPreviewTable(null);
                              if (expanded === t.id) cancelEditing();
                            }}
                          >
                            <Table.Td>
                              {t.sourceId === DERIVED_SOURCE_ID ? (
                                // A derived relation has no external source — its provenance is the
                                // lineage of its definition, so never print the storage sentinel.
                                <Badge
                                  size="xs"
                                  variant="light"
                                  color="gray"
                                  data-testid={`tables-derived-${t.tableName}`}
                                >
                                  {translate("tablesPage.derived")}
                                </Badge>
                              ) : (
                                t.sourceId
                              )}
                            </Table.Td>
                            {domainsEnabled && (
                              <Table.Td>{t.domainId ? domainToSqlName(t.domainId) : ""}</Table.Td>
                            )}
                            <Table.Td
                              style={{ fontFamily: "monospace", fontSize: "0.9rem" }}
                              title={t.description || undefined}
                            >
                              <Group gap="0.35rem">
                                {t.alias || t.tableName}
                                {/* REQ-1986, REQ-1443: a table with parameters, by its derived tag
                                where a read must give any of them. */}
                                <ParameterizedBadge table={t} />
                                <SuggestionsBadge
                                  count={countOf(suggestionCounts, t)}
                                  table={t}
                                  onOpen={() => suggestionsParam.open(String(t.id))}
                                />
                                {/* REQ-1921: out of production, by itself or through its source. */}
                                {(t.withdrawn || t.sourceWithdrawn) && (
                                  <Badge
                                    size="xs"
                                    variant="outline"
                                    color="gray"
                                    title={
                                      t.withdrawn
                                        ? translate("tablesPage.withdrawnTitle")
                                        : translate("tablesPage.sourceWithdrawnTitle", {
                                            source: t.sourceId,
                                          })
                                    }
                                    data-testid={`tables-withdrawn-${t.tableName}`}
                                  >
                                    {translate("tablesPage.withdrawn")}
                                  </Badge>
                                )}
                                <ReplicatingMark build={buildOf(replicaBuilds?.builds, t)} />
                                <EndpointErrorMark
                                  error={t.apiEndpointError}
                                  testId={`tables-endpoint-error-${t.tableName}`}
                                />
                                {/* REQ-1320: star-schema role is metadata on the registration itself —
                                the badge derives live from it, so it can never drift from the def.
                                REQ-1361: only the recorded role; no other setting implies one. */}
                                {t.modelingRole && (
                                  <Badge
                                    size="xs"
                                    variant="light"
                                    color={t.modelingRole === "fact" ? "grape" : "teal"}
                                    data-testid={`tables-modeling-role-${t.tableName}`}
                                  >
                                    {translate(`tablesPage.modelingRole.${t.modelingRole}`)}
                                  </Badge>
                                )}
                                {/* REQ-1443: a view Provisa generated for its domain. */}
                                {generatedTagsOf(t).map((tag) => (
                                  <Badge
                                    key={tag}
                                    size="xs"
                                    variant="light"
                                    color="gray"
                                    title={translate(`tablesPage.generatedTitle.${tag}`)}
                                    data-testid={`tables-derived-tag-${t.tableName}`}
                                  >
                                    {translate(`tablesPage.tagName.${tag}`)}
                                  </Badge>
                                ))}
                                {/* REQ-2109: a table or view that keeps its versions. */}
                                {t.businessKey.length > 0 && (
                                  <Badge
                                    size="xs"
                                    variant="light"
                                    color="orange"
                                    title={translate("tablesPage.history.title")}
                                    data-testid={`tables-history-${t.tableName}`}
                                  >
                                    {translate("tablesPage.history.badge")}
                                  </Badge>
                                )}
                                {/* REQ-1443: a checker table names the checker its contract runs under —
                                the source's type is the one authority for that, never a table field. */}
                                {(() => {
                                  const checker = sources.find((s) => s.id === t.sourceId)?.type;
                                  return checker === "soda" || checker === "great_expectations" ? (
                                    <Badge
                                      size="xs"
                                      variant="light"
                                      color="cyan"
                                      title={translate("tablesPage.checker.title")}
                                      data-testid={`tables-checker-${t.tableName}`}
                                    >
                                      {translate(`tablesPage.checker.${checker}`)}
                                    </Badge>
                                  ) : null;
                                })()}
                                {t.productIds.map((productId) => (
                                  <Badge
                                    key={productId}
                                    size="xs"
                                    variant="light"
                                    color="indigo"
                                    title={translate("tablesPage.dataProductTitle")}
                                    data-testid={`tables-data-product-${t.tableName}-${productId}`}
                                  >
                                    {dataProducts.find((p) => p.id === productId)?.name ??
                                      productId}
                                  </Badge>
                                ))}
                                <TagControl
                                  objectType="table"
                                  tableId={t.id}
                                  domainId={t.domainId}
                                />
                              </Group>
                            </Table.Td>
                            <Table.Td style={{ color: "var(--text-muted)", fontSize: "0.85rem" }}>
                              {t.gqlNamingConvention
                                ? namingConventionLabel(translate, t.gqlNamingConvention)
                                : translate("tablesPage.inheritSource")}
                            </Table.Td>
                            <Table.Td style={{ color: "var(--text-muted)", fontSize: "0.85rem" }}>
                              {t.cacheTtl != null
                                ? ttlText(t.cacheTtl, translate)
                                : translate("tablesPage.inherit")}
                            </Table.Td>
                            <Table.Td style={{ color: "var(--text-muted)", fontSize: "0.85rem" }}>
                              {getEffectiveTableTtl(t)}
                            </Table.Td>
                            {hasRegions && (
                              <Table.Td style={{ color: "var(--text-muted)", fontSize: "0.85rem" }}>
                                {t.region ?? translate("regionSelector.noRegion")}
                              </Table.Td>
                            )}
                            <Table.Td>{t.columns.length}</Table.Td>
                            <Table.Td onClick={(e) => e.stopPropagation()}>
                              <Group gap="xs" wrap="nowrap">
                                {!hidingOnly &&
                                  (() => {
                                    // REQ-968: only a table whose rows are LANDED can be rebuilt on demand.
                                    // The server derives that from the same policy resolution (REQ-1143) this
                                    // reads, so the button appears exactly where the mutation would accept it.
                                    const serving = t.refreshPolicySummary?.serving;
                                    const isLanded =
                                      serving === "scheduled" || serving === "frozen";
                                    return (
                                      <>
                                        {isLanded && (
                                          <Tip text={translate("tablesPage.runNowTitle")}>
                                            <Button
                                              size="compact-xs"
                                              variant="default"
                                              onClick={() => {
                                                setRegenReason("");
                                                setRegenTable(t);
                                              }}
                                              data-changes="false"
                                              data-testid={`tables-run-now-${t.tableName}`}
                                            >
                                              {translate("tablesPage.runNow")}
                                            </Button>
                                          </Tip>
                                        )}
                                      </>
                                    );
                                  })()}
                              </Group>
                            </Table.Td>
                          </ListRow>
                        </Fragment>
                      );
                      return row;
                    });
                  })()}
                </Table.Tbody>
              </ListTable>

              <ListPager state={sortGroup} />

              {/* REQ-2153: what other domains list -- names only, nothing more about them. */}
              {!viewsOnly && <ListedNamesBlock listed={listedNames} />}
              <TableSuggestionsModal
                table={suggestionsOf}
                onClose={() => suggestionsParam.close()}
              />
            </>
          )
        }
      >
        {panelBody}
      </SplitPane>
      <ModalLayout
        opened={regenTable !== null}
        onClose={() => setRegenTable(null)}
        title={translate("tablesPage.runNowModalTitle", {
          table: regenTable ? `${regenTable.schemaName}.${regenTable.tableName}` : "",
        })}
        data-testid="run-now-modal"
      >
        <FormLayout>
          <FormField
            size="long"
            docs="replicas/#freshness"
            help={translate("tablesPage.runNowReasonHelp")}
          >
            <TextInput
              label={translate("tablesPage.runNowReasonLabel")}
              placeholder={translate("tablesPage.runNowReasonPlaceholder")}
              value={regenReason}
              onChange={(e) => setRegenReason(e.currentTarget.value)}
              data-testid="run-now-reason"
            />
          </FormField>
          {/* Queuing the run is not a save: the button keeps its word, first; Cancel follows. */}
          <FormFooter
            onCancel={() => setRegenTable(null)}
            action={
              <Button
                onClick={handleForceRegen}
                disabled={regenReason.trim() === "" || regenning}
                data-changes="true"
                data-testid="run-now-submit"
              >
                {regenning
                  ? translate("tablesPage.runNowQueuing")
                  : translate("tablesPage.runNowSubmit")}
              </Button>
            }
          />
        </FormLayout>
      </ModalLayout>
      {/* REQ-1484: advisory — the estate's dependents are listed, the administrator decides.
          REQ-1969: or what the save itself would do, saved only once confirmed. */}
      <ModalLayout
        opened={pendingDependents !== null}
        onClose={() => setPendingDependents(null)}
        title={translate("tablesPage.dependentsTitle")}
        size="lg"
        data-testid="column-dependents-modal"
      >
        <Text size="sm" mb="md">
          {translate("tablesPage.dependentsIntro")}
        </Text>
        {(pendingDependents ?? []).map((entry) => (
          <div key={entry.columnName} style={{ marginBottom: "1rem" }}>
            <Text fw={600} style={{ fontFamily: "monospace" }}>
              {entry.columnName}
            </Text>
            <Table>
              <Table.Tbody>
                {entry.dependents.map((d) => (
                  <Table.Tr key={`${d.kind}:${d.name}:${d.detail}`}>
                    <Table.Td>
                      <Badge variant="light">{d.kind}</Badge>
                    </Table.Td>
                    <Table.Td style={{ fontFamily: "monospace" }}>{d.name}</Table.Td>
                    <Table.Td>{d.detail}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </div>
        ))}
        {/* The action first, at the start of the row; the way back to the form follows. */}
        <FormFooter
          action={
            <DestructiveConfirmButton
              testId="column-dependents-confirm"
              onClick={() => {
                setPendingDependents(null);
                void performSaveEdit(pendingConfirmation);
              }}
            >
              {translate("tablesPage.dependentsConfirm")}
            </DestructiveConfirmButton>
          }
        >
          <Button
            variant="default"
            onClick={() => setPendingDependents(null)}
            data-testid="column-dependents-back"
          >
            {translate("tablesPage.dependentsCancel")}
          </Button>
        </FormFooter>
      </ModalLayout>
      <NativeParamsModal
        key={profileParamsTable?.id ?? "none"}
        table={profileParamsTable}
        onClose={() => setProfileParamsTable(null)}
        onSubmit={(values) => {
          const tbl = profileParamsTable;
          setProfileParamsTable(null);
          if (tbl) void handleProfile(tbl.id, values);
        }}
      />
      {refusal.dialog}
    </div>
  );
}
