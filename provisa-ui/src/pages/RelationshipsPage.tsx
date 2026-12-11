// Copyright (c) 2026 Kenneth Stott
// Canary: b2e1f836-e23f-41ef-9df2-88110c6b9f1d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { PageTitle } from "../components/PageTitle";
import { listableRelationships, relName, relationshipNarrowings } from "./relationshipNarrowings";
import { useState, useEffect, useCallback, useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ArrowLeft, Code2, X, Link2 } from "lucide-react";
import { ActionIcon, Alert, Button, Table, Text } from "@mantine/core";
import { ModalLayout } from "../components/modal/ModalLayout";
import type { ColumnTagChange, TagLossResolution } from "../api/glossary";
import { TagLossSummary } from "../components/admin/TagLossSummary";
import { tagLossTitle } from "../components/admin/tagLoss";
import { ErdToggle } from "../components/erd/ErdToggle";
import { ErdView } from "../components/erd/ErdView";
import { useErdView } from "../components/erd/useErdView";
import { useScreenInputs } from "../mcp/screenState";
import { FilterInput } from "../components/admin/FilterInput";
import { useDomainFilter } from "../context/DomainFilterContext";
import { useAuth } from "../context/AuthContext";
import { SqlModelingModal } from "../components/SqlModelingModal";
import { useDialogParam } from "../components/modal/useDialogParam";
import { DiscoverDialog } from "../components/relationships/DiscoverDialog";
import { DiscoverButton, DiscoverRunLine } from "../components/relationships/DiscoverControls";
import { useDiscoveryRun } from "../components/relationships/useDiscoveryRun";
import { NEW_RUN, useDiscoverParam } from "../components/relationships/useDiscoverParam";
import { fetchRejectedCount, clearRejectedCandidates } from "../api/admin";
import {
  useSuggestReverseRelAlias,
  type ReverseAliasSuggestion,
} from "../hooks/useNameSuggestions";
import {
  useRelationships,
  useAllRelationships,
  useTables,
  useUpsertRelationship,
  useDeleteRelationship,
  useDeleteRelationships,
} from "../hooks/useAdminQueries";
import { useCodeResolverForm } from "../components/relationships/useCodeResolverForm";
import { tagLossInput, tagLossOf } from "../components/relationships/tagLoss";
import { fetchActions } from "../api/actions";
import type { TrackedFunction } from "../api/actions";
import { RELATION_KINDS, type MutationResult, type Relationship } from "../types/admin";
import {
  EMPTY_FORM,
  kindLabel,
  relationshipRowTexts,
  SHAPE_CODE,
  tableRef,
  type RelForm,
} from "../components/relationships/relationship-types";
import { AddRelationshipForm } from "../components/relationships/AddRelationshipForm";
import { useRelationshipLinkActions } from "../components/relationships/useRelationshipLinkActions";
import { RelationshipRow } from "../components/relationships/RelationshipRow";
import { RelationshipDetail } from "../components/relationships/RelationshipDetail";
import { SplitPane } from "../components/list/SplitPane";
import { useRememberedDetail } from "../components/list/useDetailParam";
import { detailListOf, shownBy } from "../components/list/leftOut";
import { ListTable, ListHead, ListEmpty, ListItems, ListPager } from "../components/list/ListTable";
import { useListSortGroup, type ListColumn } from "../components/list/useListSortGroup";
import {
  ConflictModal,
  ReverseRelationshipForm,
} from "../components/relationships/RelationshipModals";
import { PageLoading } from "../components/PageLoading";
import { useDependentsDialog } from "../hooks/useDependentsDialog";
import { domainToSqlName } from "../naming";
import { serverMessage } from "../i18n/serverMessage";

import { useListSelection } from "../components/list/listSelection";
import { ListBulkBar } from "../components/list/ListBulkBar";
import { JoinThroughAction } from "../components/relationships/JoinThroughAction";
import { ColumnFilterMenu } from "./sql/ColumnFilterMenu";
import type { FilterSpec } from "./sql/columnFilter";
import { PageActions } from "../components/PageActions";
import { PageCommand } from "../components/PageCommand";
export function RelationshipsPage() {
  // REQ-1918: a delete is refused while anything depends on the object; this lists them.
  const refusal = useDependentsDialog();
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const { relationships: rels, loading: relsLoading, refetch: refetchRels } = useRelationships();
  // What the ERD draws, the system's own relationships too (REQ-2187: a line opens its panel here).
  const { relationships: allRels } = useAllRelationships();
  const { tables, loading: tablesLoading, refetch: refetchTables } = useTables();
  // REQ-2187: the ERD in the list's place, its state in the URL.
  const erd = useErdView();
  const { upsertRelationship } = useUpsertRelationship();
  const { deleteRelationship } = useDeleteRelationship();
  const [functions, setFunctions] = useState<TrackedFunction[]>([]);
  const [saving, setSaving] = useState<string | null>(null);
  // What the open form has to say of a save that did not go through.
  const [saveProblem, setSaveProblem] = useState("");
  // REQ-1586: the Rel type column's filter (fk / jct / dim), as the list's column filters are.
  const [relTypeFilter, setRelTypeFilter] = useState<FilterSpec | null>(null);
  // REQ-2371 (amended 2026-12-05): the Kind column's filter, as the Rel type column's is.
  const [kindFilter, setKindFilter] = useState<FilterSpec | null>(null);
  const [discoverError, setDiscoverError] = useState("");
  const [discoverMsg, setDiscoverMsg] = useState("");
  // REQ-2277: the dialog is open while the URL names it (`?discover=`).
  const discoverLink = useDiscoverParam();
  const discoverAsk = discoverLink.discover !== null;
  const [rejectedCount, setRejectedCount] = useState(0);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState<RelForm>(EMPTY_FORM);
  const [editingRel, setEditingRel] = useState<RelForm | null>(null);
  // REQ-2145: a save or a delete that re-homes key refs off a tagged term, refused over the tags
  // those columns would lose: what each loses and gains, and what to do again once resolved.
  const [tagLoss, setTagLoss] = useState<{
    columns: ColumnTagChange[];
    retry: { kind: "add" } | { kind: "save" } | { kind: "delete"; id: string };
  } | null>(null);
  const [reverseForm, setReverseForm] = useState<RelForm | null>(null);
  // REQ-2361, REQ-194: the aliases a reverse is offered are the naming authority's suggestion.
  const suggestReverseRelAlias = useSuggestReverseRelAlias();
  const [relSearch, setRelSearch] = useState(() => searchParams.get("search") ?? "");
  // The link names the filter, also on a page already open: a tour step moving on within the page
  // searches for its own relationship's alias.
  const linkedSearch = searchParams.get("search") ?? "";
  const [seededSearch, setSeededSearch] = useState(linkedSearch);
  if (linkedSearch !== seededSearch) {
    setSeededSearch(linkedSearch);
    setRelSearch(linkedSearch);
  }
  // REQ-2277 rule 4: the SQL modeling workbench holds a multi-step task, so it has a deep link,
  // `?sqlModeling=open`.
  const sqlModeling = useDialogParam("sqlModeling");
  const showModelingModal = sqlModeling.value !== null;
  const [conflictRel, setConflictRel] = useState<Relationship | null>(null);

  const {
    domainsEnabled,
    domains: filterDomains,
    checkedDomains,
    ensureDomainChecked,
  } = useDomainFilter();
  const erdCheckedDomains =
    checkedDomains.size > 0 && checkedDomains.size < filterDomains.length ? checkedDomains : null;
  const { capabilities, actingRoles } = useAuth();
  const canManage = capabilities.includes("create_relationship");

  const updateSearch = (v: string) => {
    setRelSearch(v);
    // REQ-2187: on the ERD the filter box is not part of the link (a focus is what is shared).
    if (erd.on) return;
    setSearchParams(
      (p) => {
        const n = new URLSearchParams(p);
        if (v) n.set("search", v);
        else n.delete("search");
        return n;
      },
      { replace: true },
    );
  };

  const load = useCallback(async () => {
    const [actions, rc] = await Promise.all([
      fetchActions().catch(() => ({ functions: [], webhooks: [] })),
      fetchRejectedCount().catch(() => 0),
    ]);
    setFunctions(actions.functions);
    setRejectedCount(rc);
  }, []);

  /* eslint-disable react-hooks/set-state-in-effect -- mount data-fetch: load() stores its results in state by design */
  useEffect(() => {
    load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  // The page's own content is the relationships table, so only its two queries can withhold it.
  // The three REST reads back secondary regions that render themselves once they arrive — the
  // discovered-candidates table, the action list behind the add-form's function picker, and the
  // rejected-suggestion count — and blanking the whole page for them meant the guided tour
  // (REQ-1362) landed here on a "Loading…" screen with none of its anchors present.
  const loading = relsLoading || tablesLoading;

  const tableNameById = Object.fromEntries(tables.map((t) => [t.id, t.tableName]));
  // REQ-2192: the columns a discovery proposal naming none is completed from.
  const tableColumnsById = Object.fromEntries(
    tables.map((t) => [t.id, t.columns.map((c) => c.columnName)]),
  );
  // The name a relationship's save takes for each table (relationship-types.tableRef).
  const tableRefById: Record<number, string> = Object.fromEntries(
    tables.map((t) => [t.id, tableRef(t)]),
  );
  const tableDomainById = useMemo(
    () => Object.fromEntries(tables.map((t) => [t.id, domainToSqlName(t.domainId)])),
    [tables],
  );
  const listableRels = listableRelationships(rels, tables);
  // REQ-2277 rule 9: a relationship is open only while the list shows its row; the ERD in the
  // list's place shows every relationship.
  const { listNarrowings, relTypeNarrowing, kindNarrowing } = relationshipNarrowings(t, {
    checkedDomains: erdCheckedDomains,
    tables,
    addDomain: ensureDomainChecked,
    search: relSearch,
    clearSearch: () => updateSearch(""),
    rowTexts: (r) => relationshipRowTexts(r, t, tableDomainById, domainsEnabled),
    relTypeFilter,
    clearRelTypeFilter: () => setRelTypeFilter(null),
    kindFilter,
    clearKindFilter: () => setKindFilter(null),
  });
  // REQ-2241: `?relationship=<id>` (a graph's link, lib/entityHref) is the open relationship's panel.
  // REQ-2260: and the one left open is open again on coming back.
  const detail = useRememberedDetail(
    "relationships",
    erd.on
      ? detailListOf(t, relsLoading ? null : allRels, (r) => String(r.id), relName, [])
      : detailListOf(t, relsLoading ? null : listableRels, (r) => String(r.id), relName, [
          ...listNarrowings,
          relTypeNarrowing,
          kindNarrowing,
        ]),
  );
  const expanded = detail.id;
  const setExpanded = (id: string | null) => (id === null ? detail.close() : detail.open(id));
  const { open: openDetail, close: closeDetail } = detail;

  const handleDelete = useCallback(
    async (id: string, resolve?: TagLossResolution) => {
      const result = await deleteRelationship(id, resolve);
      const lost = tagLossOf(result);
      if (lost) {
        setTagLoss({ columns: lost, retry: { kind: "delete", id } });
        return false;
      }
      if (refusal.refused(result, id)) return false;
      // REQ-2198: a failed delete is said by the panel's Delete (PanelDelete), which it unlocks.
      if (!result.success) throw new Error(serverMessage(result, result.message));
      // The list read again without it before the panel closes.
      await refetchRels();
      closeDetail({ only: id });
      setEditingRel(null);
    },
    [deleteRelationship, refusal, refetchRels, closeDetail],
  );

  const rs = useCodeResolverForm({ form, setForm, setShowForm, setSaveProblem, detail, refusal });

  const handleAdd = useCallback(
    async (resolve?: TagLossResolution) => {
      if (!form.id || !form.sourceTableId) return;
      if (form.targetType === "table" && !form.targetTableId) return;
      if (form.targetType === "function" && !form.targetFunctionName) return;
      setSaving("new");
      setSaveProblem("");
      let result: MutationResult;
      try {
        result = await upsertRelationship(
          {
            id: form.id,
            sourceTableId: form.sourceTableId,
            targetTableId: form.targetType === "table" ? form.targetTableId : "",
            sourceColumn: form.sourceColumn,
            targetColumn: form.targetType === "table" ? form.targetColumn : "",
            cardinality: form.targetType === "function" ? "one-to-many" : form.cardinality,
            materialize: form.materialize,
            refreshInterval: parseInt(form.refreshInterval) || 300,
            targetFunctionName: form.targetType === "function" ? form.targetFunctionName : null,
            functionArg: form.targetType === "function" ? form.functionArg : null,
            alias: form.alias || null,
            graphqlAlias: form.graphqlAlias || null,
            disableCypher: form.disableCypher,
            sameEntity: form.sameEntity,
            // REQ-2371: a picked kind confirms it; none picked takes the suggested kind.
            relationKind: form.relationKind || null,
            // REQ-1586: the junction declaration saves with the edge.
            viaTable: form.viaTable,
            viaSourceColumn: form.viaSourceColumn,
            viaTargetColumn: form.viaTargetColumn,
            viaTypeColumn: form.viaTypeColumn || null,
            viaTypeValue: form.viaTypeValue || null,
            viaLabelSource: form.viaLabelSource,
            parameters: form.parameters,
            ...tagLossInput(resolve),
          },
          true,
        );
      } catch (err) {
        // A save that errors rather than answering a refusal still ends: the form says why.
        setSaveProblem(err instanceof Error ? err.message : String(err));
        return;
      } finally {
        setSaving(null);
      }
      const lost = tagLossOf(result);
      if (lost) {
        setTagLoss({ columns: lost, retry: { kind: "add" } });
        return;
      }
      if (!result.success) {
        // Refused: the form stays open and says why.
        setSaveProblem(serverMessage(result, result.message));
        return;
      }
      // The relationship exists now, with everything else at its defaults: it is selected in the
      // list and its detail opens in edit, where the rest is filled in.
      openDetail(form.id);
      setEditingRel({ ...form, originalId: form.id });
      setForm(EMPTY_FORM);
      setShowForm(false);
    },
    [form, upsertRelationship, openDetail],
  );

  const handleEditSave = useCallback(
    async (resolve?: TagLossResolution) => {
      if (!editingRel?.id) return;
      setSaving(editingRel.originalId || editingRel.id);
      setSaveProblem("");
      try {
        const result = await upsertRelationship(
          {
            id: editingRel.id,
            sourceTableId: editingRel.sourceTableId,
            targetTableId: editingRel.targetType === "table" ? editingRel.targetTableId : "",
            sourceColumn: editingRel.sourceColumn,
            targetColumn: editingRel.targetType === "table" ? editingRel.targetColumn : "",
            cardinality:
              editingRel.targetType === "function" ? "one-to-many" : editingRel.cardinality,
            materialize: editingRel.materialize,
            refreshInterval: parseInt(editingRel.refreshInterval) || 300,
            targetFunctionName:
              editingRel.targetType === "function" ? editingRel.targetFunctionName : null,
            functionArg: editingRel.targetType === "function" ? editingRel.functionArg : null,
            alias: editingRel.alias || null,
            graphqlAlias: editingRel.graphqlAlias || null,
            disableCypher: editingRel.disableCypher,
            sameEntity: editingRel.sameEntity,
            // REQ-2371: a picked kind confirms it; none picked keeps the stored kind.
            relationKind: editingRel.relationKind || null,
            // REQ-1586: the junction declaration saves with the edge.
            viaTable: editingRel.viaTable,
            viaSourceColumn: editingRel.viaSourceColumn,
            viaTargetColumn: editingRel.viaTargetColumn,
            viaTypeColumn: editingRel.viaTypeColumn || null,
            viaTypeValue: editingRel.viaTypeValue || null,
            viaLabelSource: editingRel.viaLabelSource,
            // REQ-2099: the parameters the edge feeds save with it.
            parameters: editingRel.parameters,
            ...tagLossInput(resolve),
          },
          editingRel.id !== editingRel.originalId, // renamed: made anew, the old one deleted
        );
        const lost = tagLossOf(result);
        if (lost) {
          setTagLoss({ columns: lost, retry: { kind: "save" } });
          return;
        }
        if (!result.success) {
          setSaveProblem(serverMessage(result, result.message));
          return;
        }
        if (editingRel.originalId && editingRel.originalId !== editingRel.id) {
          await deleteRelationship(editingRel.originalId);
        }
        setEditingRel(null);
      } catch (err) {
        // A save that errors rather than answering a refusal still ends: the form says why.
        setSaveProblem(err instanceof Error ? err.message : String(err));
      } finally {
        setSaving(null);
      }
    },
    [editingRel, upsertRelationship, deleteRelationship],
  );

  // The refused save or delete again, as the reader resolved its tags.
  const retryTagLoss = (resolve: TagLossResolution) => {
    const retry = (tagLoss as NonNullable<typeof tagLoss>).retry;
    setTagLoss(null);
    if (retry.kind === "delete") void handleDelete(retry.id, resolve).catch(() => {});
    else if (retry.kind === "save") void handleEditSave(resolve);
    else void handleAdd(resolve);
  };

  const handleClearRejections = useCallback(async () => {
    setDiscoverError("");
    setDiscoverMsg("");
    try {
      const result = await clearRejectedCandidates();
      setDiscoverMsg(t("relationshipsPage.clearedRejections", { count: result.deleted }));
      setRejectedCount(0);
    } catch (e) {
      setDiscoverError(e instanceof Error ? e.message : String(e));
    }
  }, [t]);

  // REQ-413 (amended 2026-11-16): the discovery run is the server's. The page lists no
  // suggestions: they are decided only in the run's result, so a run storing more changes
  // nothing here.
  const nothingListed = useCallback(() => {}, []);
  const discovery = useDiscoveryRun(nothingListed);
  const openDiscover = () => {
    discoverLink.open();
    void discovery.refresh();
  };
  // REQ-413 (amended 2026-11-16): the page's line about the latest run opens it in the dialog.
  const openLatestRun = () => {
    discovery.openLatest();
    discoverLink.open();
  };
  // REQ-2277: a link naming a run shows that run once it is read. Until then the URL keeps the
  // run it names; after, it follows what the open dialog shows: the form or the run.
  const [linkedRun] = useState(() => discoverLink.runId);
  const [linking, setLinking] = useState(linkedRun !== null);
  // The run the link names could not be read: said in the dialog, over the form.
  const [linkError, setLinkError] = useState("");
  const showRun = discovery.show;
  useEffect(() => {
    if (linkedRun === null) return;
    showRun(linkedRun)
      .catch((e: unknown) => setLinkError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLinking(false));
  }, [linkedRun, showRun]);
  const shownInDialog = discovery.run === null ? NEW_RUN : String(discovery.run.id);
  const { discover: linkedValue, replace: replaceLink } = discoverLink;
  useEffect(() => {
    if (linking || linkedValue === null || linkedValue === shownInDialog) return;
    replaceLink(shownInDialog);
  }, [linking, linkedValue, shownInDialog, replaceLink]);

  // REQ-413: a run's proposals were decided in the dialog: relationships and suggestions changed,
  // and the page's line counts again how many of the run's suggestions wait.
  const refreshDiscovery = discovery.refresh;
  const handleApplied = useCallback(() => {
    void refetchRels();
    // An accepted proposal can register tables and always adds relationships over them.
    void refetchTables();
    load();
    void refreshDiscovery();
  }, [load, refetchRels, refetchTables, refreshDiscovery]);

  // The form's values for a relationship, as its edit form holds them.
  const formOf = useCallback(
    (rel: Relationship): RelForm => {
      const isComputed = !!rel.targetFunctionName;
      return {
        ...EMPTY_FORM,
        id: String(rel.id),
        originalId: String(rel.id),
        sourceDomain: rel.sourceDomainId ? domainToSqlName(rel.sourceDomainId) : "",
        sourceTableId: tableRefById[rel.sourceTableId],
        sourceColumn: rel.sourceColumn,
        targetType: isComputed ? "function" : "table",
        targetDomain: rel.targetTableId ? (tableDomainById[rel.targetTableId] ?? "") : "",
        targetTableId: rel.targetTableId != null ? tableRefById[rel.targetTableId] : "",
        targetColumn: rel.targetColumn ?? "",
        targetFunctionName: rel.targetFunctionName ?? "",
        functionArg: rel.functionArg ?? "",
        cardinality: rel.cardinality,
        materialize: rel.materialize,
        refreshInterval: String(rel.refreshInterval ?? 300),
        alias: rel.alias ?? "",
        graphqlAlias: rel.graphqlAlias ?? "",
        disableCypher: rel.disableCypher ?? false,
        sameEntity: rel.sameEntity,
        // REQ-2371: a suggested kind is not the steward's pick; the form shows it until one is.
        relationKind: rel.relationKindConfirmed ? rel.relationKind : "",
        viaTable: rel.viaTableId != null ? tableRefById[rel.viaTableId] : "",
        viaSourceColumn: rel.viaSourceColumn ?? "",
        viaTargetColumn: rel.viaTargetColumn ?? "",
        viaTypeColumn: rel.viaTypeColumn ?? "",
        viaTypeValue: rel.viaTypeValue ?? "",
        viaLabelSource: rel.viaLabelSource ?? "",
        parameters: rel.parameters.map(({ parameter, sourceColumn }) => ({
          parameter,
          sourceColumn,
        })),
        // The panel opens for a row that already declares a junction; the checkbox only has to
        // hold it open for a row that does not yet name a table.
        junctionDeclared: Boolean(rel.viaTableName),
      };
    },
    [tableDomainById, tableRefById],
  );

  const startEditing = useCallback((rel: Relationship) => setEditingRel(formOf(rel)), [formOf]);

  // REQ-2141: a term's Unlinked tables finding opens a relationship in edit, or + Relationship
  // filled to declare two tables the same entity.
  const openFilledAdd = useCallback((filled: RelForm) => {
    setSaveProblem("");
    setEditingRel(null);
    setReverseForm(null);
    setForm(filled);
    setShowForm(true);
  }, []);
  const startLinkedEdit = useCallback(
    (rel: Relationship) => {
      if (!canManage) return;
      setSaveProblem("");
      startEditing(rel);
    },
    [canManage, startEditing],
  );
  useRelationshipLinkActions({
    ready: !loading,
    tables,
    relationships: rels,
    openId: expanded,
    openAdd: openFilledAdd,
    startEdit: startLinkedEdit,
  });

  // The create form's values for a duplicate: the relationship's endpoints and columns under a
  // new id. Nothing else of it is copied (not its aliases, junction or parameters). An id that
  // exists is refused by the create on save.
  const duplicateOf = useCallback(
    (rel: Relationship): RelForm => {
      const f = formOf(rel);
      return {
        ...EMPTY_FORM,
        id: `${rel.id}-copy`,
        sourceDomain: f.sourceDomain,
        sourceTableId: f.sourceTableId,
        sourceColumn: f.sourceColumn,
        targetType: f.targetType,
        targetDomain: f.targetDomain,
        targetTableId: f.targetTableId,
        targetColumn: f.targetColumn,
        targetFunctionName: f.targetFunctionName,
        functionArg: f.functionArg,
        cardinality: f.cardinality,
      };
    },
    [formOf],
  );

  const buildReverse = useCallback(
    (r: Relationship, suggestion: ReverseAliasSuggestion): RelForm => {
      // One-to-one reads the same both ways.
      const flipCardinality = (c: string) =>
        c === "one-to-one" ? c : c === "many-to-one" ? "one-to-many" : "many-to-one";
      return {
        ...EMPTY_FORM,
        id: `${r.targetTableName}-to-${r.sourceTableName}`,
        sourceTableId: r.targetTableId != null ? tableRefById[r.targetTableId] : "",
        sourceDomain: r.targetTableId ? (tableDomainById[r.targetTableId] ?? "") : "",
        sourceColumn: r.targetColumn ?? "",
        targetType: "table",
        targetTableId: tableRefById[r.sourceTableId],
        targetDomain: r.sourceDomainId ?? "",
        targetColumn: r.sourceColumn,
        cardinality: flipCardinality(r.cardinality),
        alias: suggestion.cypherAlias,
        graphqlAlias: suggestion.graphqlAlias,
        materialize: r.materialize,
        refreshInterval: String(r.refreshInterval ?? 300),
      };
    },
    [tableDomainById, tableRefById],
  );

  const handleReverseAdd = useCallback(async () => {
    if (!reverseForm || !reverseForm.id || !reverseForm.sourceTableId || !reverseForm.targetTableId)
      return;
    setSaving("reverse");
    setSaveProblem("");
    let result: MutationResult;
    try {
      result = await upsertRelationship(
        {
          id: reverseForm.id,
          sourceTableId: reverseForm.sourceTableId,
          targetTableId: reverseForm.targetTableId,
          sourceColumn: reverseForm.sourceColumn,
          targetColumn: reverseForm.targetColumn,
          cardinality: reverseForm.cardinality,
          materialize: reverseForm.materialize,
          refreshInterval: parseInt(reverseForm.refreshInterval) || 300,
          targetFunctionName: null,
          functionArg: null,
          alias: reverseForm.alias || null,
          graphqlAlias: reverseForm.graphqlAlias || null,
        },
        true, // the reverse is a new relationship
      );
    } catch (err) {
      // A save that errors rather than answering a refusal still ends: the form says why.
      setSaveProblem(err instanceof Error ? err.message : String(err));
      return;
    } finally {
      setSaving(null);
    }
    if (!result.success) {
      setSaveProblem(serverMessage(result, result.message));
      return;
    }
    setReverseForm(null);
  }, [reverseForm, upsertRelationship]);

  // REQ-1940: sort and group are the shared list mechanism.
  const listedRels = shownBy(listableRels, listNarrowings);
  const filteredRels = shownBy(listedRels, [relTypeNarrowing, kindNarrowing]);
  const relTypeValues = (["fk", "jct", "dim"] as const)
    .map((value) => ({
      value,
      count: listedRels.filter((r) => SHAPE_CODE[r.shape] === value).length,
    }))
    .filter((v) => v.count > 0);
  const kindValues = RELATION_KINDS.map((kind) => ({
    value: kindLabel(t, kind),
    count: listedRels.filter((r) => r.relationKind === kind).length,
  })).filter((v) => v.count > 0);
  const relDomain = (r: Relationship) =>
    r.sourceDomainId ? domainToSqlName(r.sourceDomainId) : t("relationshipsPage.none");
  const relColumns: ListColumn<Relationship>[] = [
    {
      key: "domain",
      label: t("relationshipsPage.domain"),
      sortValue: (r) => r.sourceDomainId ?? "",
      groupValue: relDomain,
    },
    { key: "source", label: t("relationshipsPage.source"), sortValue: (r) => r.sourceTableName },
    {
      key: "target",
      label: t("relationshipsPage.target"),
      sortValue: (r) => r.targetTableName ?? "",
    },
    {
      key: "rel_type",
      label: t("relShape.label"),
      sortValue: (r) => SHAPE_CODE[r.shape],
      groupValue: (r) => SHAPE_CODE[r.shape],
    },
    {
      key: "kind",
      label: t("relationshipRow.relationKind"),
      sortValue: (r) => kindLabel(t, r.relationKind),
      groupValue: (r) => kindLabel(t, r.relationKind),
    },
    {
      key: "cardinality",
      label: t("relationshipsPage.cardinality"),
      sortValue: (r) => r.cardinality,
      groupValue: (r) => r.cardinality,
    },
    {
      key: "materialize",
      label: t("relationshipsPage.materialize"),
      sortValue: (r) => (r.materialize ? 1 : 0),
      groupValue: (r) =>
        r.materialize
          ? t("relationshipsPage.materialized")
          : t("relationshipsPage.notMaterialized"),
    },
  ];
  const sortGroup = useListSortGroup(filteredRels, relColumns, "relationships", "source");
  // REQ-2240: relationships selected and deleted together; a relationship is named by its tables.
  const shownRelIds = useMemo(() => filteredRels.map((r) => String(r.id)), [filteredRels]);
  const selection = useListSelection(shownRelIds);
  const deleteRelationships = useDeleteRelationships();

  // REQ-2115: Polly's read_screen reads the page's view from here. A relationship is named only
  // once the list holds it, so a link to one that does not exist reads as none.
  useScreenInputs("/relationships", {
    view: erd.on ? "erd" : "list",
    relationship: allRels.some((r) => String(r.id) === expanded) ? expanded : null,
    domains: erd.focus.domains,
    objects: erd.focus.objects,
    // REQ-2277: the Discover relationships dialog: `new` (setting up a run) or the run it shows.
    discover: discoverAsk ? shownInDialog : null,
  });

  if (loading) return <PageLoading message={t("relationshipsPage.loading")} />;

  // The right-hand panel: the form that adds a relationship while it is open, otherwise the
  // selected relationship -- its detail, the form that edits it, or the form that creates its
  // reverse. Nothing selected: no panel, and the list has the page.
  const closePanel = () => {
    setSaveProblem("");
    setShowForm(false);
    setReverseForm(null);
    setEditingRel(null);
    setExpanded(null);
  };
  // REQ-2187: a line clicked in the ERD: its panel, in place of whatever the panel held.
  const openFromErd = (id: string) => {
    setSaveProblem("");
    setShowForm(false);
    setReverseForm(null);
    setEditingRel(null);
    setExpanded(id);
  };
  const selectedRel =
    expanded === null
      ? null
      : ((erd.on ? allRels : rels).find((r) => String(r.id) === expanded) ?? null);
  const panelBody = showForm ? (
    <div data-tour="rels-form">
      <AddRelationshipForm
        form={form}
        setForm={setForm}
        tables={tables}
        functions={functions}
        saving={rs.saving ? "new" : saving}
        problem={saveProblem}
        changingResolver={rs.changing}
        onSave={() => (form.targetType === "resolver" ? rs.save() : handleAdd())}
        onCancel={() => {
          setForm(EMPTY_FORM);
          setShowForm(false);
        }}
      />
    </div>
  ) : selectedRel && reverseForm ? (
    <>
      <div className="split-pane__bar">
        <Button
          variant="subtle"
          size="compact-sm"
          leftSection={<ArrowLeft size={14} />}
          onClick={() => setReverseForm(null)}
          data-testid="reverse-rel-back"
        >
          {t("relationshipsPage.backToRelationship", { id: selectedRel.id })}
        </Button>
      </div>
      <ReverseRelationshipForm
        reverseForm={reverseForm}
        setReverseForm={setReverseForm}
        saving={saving}
        problem={saveProblem}
        onSave={handleReverseAdd}
      />
    </>
  ) : selectedRel ? (
    <RelationshipDetail
      rel={selectedRel}
      editingRel={editingRel}
      setEditingRel={setEditingRel}
      // A line of the system's own (the ERD draws them) is read here, never edited.
      canManage={canManage && rels.some((r) => r.id === selectedRel.id)}
      onStartEdit={() => {
        setSaveProblem("");
        startEditing(selectedRel);
      }}
      onDuplicate={() => {
        // The same as "+": the create form replaces whatever the panel held, here filled.
        setSaveProblem("");
        setExpanded(null);
        setEditingRel(null);
        setReverseForm(null);
        setForm(duplicateOf(selectedRel));
        setShowForm(true);
      }}
      onReverse={async () => {
        setSaveProblem("");
        try {
          const suggestion = await suggestReverseRelAlias(
            selectedRel.graphqlAlias,
            selectedRel.alias ?? selectedRel.computedCypherAlias ?? null,
          );
          setReverseForm(buildReverse(selectedRel, suggestion));
        } catch (err) {
          setSaveProblem(err instanceof Error ? err.message : String(err));
        }
      }}
      onDelete={() => handleDelete(String(selectedRel.id))}
      onChangeResolver={rs.change}
      onRetireResolver={rs.retire}
      onEditSave={() => handleEditSave()}
      saving={saving}
      problem={saveProblem}
      tables={tables}
      refetchTables={refetchTables}
      functions={functions}
      actingRole={actingRoles}
      tableDomainById={tableDomainById}
      domainsEnabled={domainsEnabled}
    />
  ) : null;
  const panelIsReadOnly = !showForm && reverseForm === null && editingRel === null;
  // A code resolver set being changed is named, as a relationship being edited is.
  const panelTitle = showForm
    ? rs.changing
      ? form.originalId
      : t("relationshipsPage.panelNewRelationship")
    : selectedRel && reverseForm
      ? t("relationshipModals.reverseTitle")
      : selectedRel
        ? String(selectedRel.id)
        : "";

  return (
    <div className="page page-sticky-head">
      <div className="page-header">
        <PageTitle icon={Link2}>{t("relationshipsPage.title")}</PageTitle>
        <FilterInput
          value={relSearch}
          onChange={updateSearch}
          placeholder={t("relationshipsPage.filterPlaceholder")}
        />
        <PageActions>
          {canManage && (
            <PageCommand
              description={t("pageCommands.addRelationship")}
              docs="configuration/#relationships"
            >
              <Button
                data-tour="rels-add"
                data-testid="rels-add-toggle"
                variant={showForm ? "outline" : "filled"}
                aria-label={showForm ? t("relationshipsPage.closeForm") : undefined}
                onClick={() => {
                  // One thing in the panel at a time: the form replaces whatever row was open.
                  setSaveProblem("");
                  setExpanded(null);
                  setEditingRel(null);
                  setReverseForm(null);
                  // The form opens empty, and what was typed in it does not outlive it.
                  setForm(EMPTY_FORM);
                  setShowForm(!showForm);
                }}
              >
                {showForm ? <X size={14} /> : t("relationshipsPage.addRelationship")}
              </Button>
            </PageCommand>
          )}
          {canManage && rejectedCount > 0 && (
            <PageCommand
              description={t("pageCommands.clearRejections")}
              docs="admin/#relationship-discovery"
            >
              <Button variant="default" onClick={handleClearRejections}>
                {t("relationshipsPage.clearRejections")}
              </Button>
            </PageCommand>
          )}
          {/* Each icon is its own hover target: its command card says what it opens. */}
          <PageCommand
            description={t("relationshipsPage.modelingHelpBody")}
            docs="configuration/#relationships"
          >
            <ActionIcon
              variant="subtle"
              aria-label={t("relationshipsPage.sqlModelingTool")}
              data-testid="rels-modeling-open"
              onClick={() => sqlModeling.open()}
            >
              <Code2 size={14} />
            </ActionIcon>
          </PageCommand>
          <PageCommand
            description={t("relationshipsPage.erdHelpBody")}
            docs="configuration/#relationships"
          >
            <ErdToggle page="relationships" label={t("relationshipsPage.viewErd")} />
          </PageCommand>
          {canManage && (
            <PageCommand
              description={t("relationshipsPage.suggestHelpBody")}
              docs="admin/#relationship-discovery"
            >
              <DiscoverButton running={discovery.running} onOpen={openDiscover} />
            </PageCommand>
          )}
        </PageActions>
      </div>

      {discoverError && (
        <Alert color="red" mb="md" data-testid="rels-discover-error">
          {discoverError}
        </Alert>
      )}
      <DiscoverRunLine
        latest={discovery.latest}
        waiting={discovery.waiting}
        onOpen={openLatestRun}
      />
      <DiscoverDialog
        opened={discoverAsk}
        onClose={() => {
          setLinkError("");
          discoverLink.close();
        }}
        linkError={linkError}
        discovery={discovery}
        tables={tables}
        defaultDomains={domainsEnabled ? [...checkedDomains] : []}
        suggestions={{ tableDomainById, tableNameById, tableColumnsById, onApplied: handleApplied }}
      />
      {discoverMsg && (
        <Text c="var(--approve)" mb="md" fz="0.875rem" data-testid="rels-discover-msg">
          {discoverMsg}
        </Text>
      )}

      <SplitPane
        outOfList={detail.outOfList}
        testId="relationships-split"
        storageKey="provisa.relationships.detailWidth"
        title={panelTitle}
        onClose={closePanel}
        // Escape closes a relationship that is only being looked at; it never drops what is typed.
        closeOnEscape={panelIsReadOnly}
        labels={{
          panel: t("relationshipsPage.detailPanel"),
          resize: t("tablesPage.resizeDetail"),
          expand: t("tablesPage.expandDetail"),
          restore: t("tablesPage.restoreDetail"),
          close: t("tablesPage.closeDetail"),
          backToList: t("tablesPage.backToList"),
        }}
        list={
          erd.on ? (
            <ErdView
              page="relationships"
              search={relSearch}
              selected={expanded}
              onOpen={openFromErd}
            />
          ) : (
            <>
              {/* As on Tables: every column keeps its width and a name stays on one line; what the
                panel leaves too little room for scrolls sideways. */}
              <ListBulkBar
                selection={selection}
                nameOf={(key) => {
                  const found = rels.find((r) => String(r.id) === key);
                  if (!found) throw new Error(`relationship ${key} is not listed`);
                  return `${found.sourceTableName} -> ${found.targetTableName}`;
                }}
                onDelete={deleteRelationships}
                actions={
                  <JoinThroughAction
                    ids={shownRelIds.filter((k) => selection.selected.has(k))}
                    onJoined={(id) => {
                      // The joined relationship opens in the panel; the two stay ticked no more.
                      selection.clear();
                      setSaveProblem("");
                      setEditingRel(null);
                      setReverseForm(null);
                      setShowForm(false);
                      setExpanded(id);
                    }}
                  />
                }
                testId="relationships-bulk"
              />
              <ListTable testId="relationships-list" selection={selection}>
                <ListHead
                  sortGroup={sortGroup}
                  columns={[
                    ...(domainsEnabled ? [{ col: "domain" }] : []),
                    { col: "source" },
                    { col: "target" },
                    {
                      col: "rel_type",
                      width: "1%",
                      filter: (
                        <ColumnFilterMenu
                          col={t("relShape.label")}
                          kind="text"
                          current={relTypeFilter}
                          values={relTypeValues}
                          valuesFromPage={false}
                          rowsHeld={listedRels.length}
                          onApply={setRelTypeFilter}
                        />
                      ),
                    },
                    {
                      col: "kind",
                      width: "1%",
                      // Gives way last, after the columns of settings.
                      hide: 5,
                      filter: (
                        <ColumnFilterMenu
                          col={t("relationshipRow.relationKind")}
                          kind="text"
                          current={kindFilter}
                          values={kindValues}
                          valuesFromPage={false}
                          rowsHeld={listedRels.length}
                          onApply={setKindFilter}
                        />
                      ),
                    },
                    // The columns of settings give way, first to last, when the detail panel
                    // leaves the list too little room.
                    { label: t("relationshipsPage.gqlCqlAlias"), hide: 3 },
                    { col: "cardinality", hide: 4 },
                    { col: "materialize", hide: 2 },
                    { label: t("relationshipsPage.refreshSeconds"), hide: 1 },
                  ]}
                />
                <Table.Tbody>
                  {(() => {
                    // REQ-2367: a long list pages; it is never withheld behind the filter.
                    const filtered = filteredRels;

                    if (filtered.length === 0) {
                      return (
                        <ListEmpty colSpan={domainsEnabled ? 9 : 8} testId="relationships-empty">
                          {/* A list a filter emptied says so, never that nothing is registered. */}
                          {listableRels.length === 0
                            ? t("relationshipsPage.empty")
                            : t("relationshipsPage.noMatch")}
                        </ListEmpty>
                      );
                    }

                    return (
                      <ListItems
                        state={sortGroup}
                        colSpan={domainsEnabled ? 9 : 8}
                        rowKey={(r) => r.id}
                        render={(r) => {
                          const id = String(r.id);
                          return (
                            <RelationshipRow
                              rel={r}
                              selected={expanded === id}
                              onToggle={() => {
                                // The row opens its detail in the panel, swaps it, or closes it.
                                setSaveProblem("");
                                setExpanded(expanded === id ? null : id);
                                setEditingRel(null);
                                setReverseForm(null);
                                setShowForm(false);
                              }}
                              tableDomainById={tableDomainById}
                              domainsEnabled={domainsEnabled}
                            />
                          );
                        }}
                      />
                    );
                  })()}
                </Table.Tbody>
              </ListTable>
              <ListPager state={sortGroup} />
            </>
          )
        }
      >
        {panelBody}
      </SplitPane>

      {showModelingModal && (
        <SqlModelingModal
          tables={tables}
          existingRels={rels}
          onClose={() => sqlModeling.close()}
          onPromote={
            canManage
              ? async (c) => {
                  const existing = rels.find(
                    (r) =>
                      r.sourceTableName === c.sourceTable &&
                      r.sourceColumn === c.sourceCol &&
                      r.targetTableName === c.targetTable &&
                      r.targetColumn === c.targetCol,
                  );
                  if (existing) {
                    setConflictRel(existing);
                    return;
                  }
                  await upsertRelationship(
                    {
                      id: c.id,
                      sourceTableId: c.sourceTable,
                      targetTableId: c.targetTable,
                      sourceColumn: c.sourceCol,
                      targetColumn: c.targetCol,
                      cardinality: c.cardinality,
                      materialize: false,
                      refreshInterval: 300,
                      targetFunctionName: null,
                      functionArg: null,
                      alias: null,
                      graphqlAlias: null,
                      recordCandidate: true,
                    },
                    true, // a candidate accepted is a new relationship
                  );
                }
              : undefined
          }
        />
      )}

      {conflictRel && <ConflictModal rel={conflictRel} onClose={() => setConflictRel(null)} />}

      {refusal.dialog}
      {tagLoss && (
        <ModalLayout
          opened
          onClose={() => setTagLoss(null)}
          title={tagLossTitle(t, tagLoss.columns, null)}
        >
          <TagLossSummary
            columns={tagLoss.columns}
            into={null}
            saving={saving !== null}
            onMove={(confirm_tag_loss) => retryTagLoss({ confirm_tag_loss })}
            onCarry={() => retryTagLoss({ carry_tags: true })}
            onCancel={() => setTagLoss(null)}
          />
        </ModalLayout>
      )}
    </div>
  );
}
