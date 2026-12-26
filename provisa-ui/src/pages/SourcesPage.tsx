// Copyright (c) 2026 Kenneth Stott
// Canary: 55ecea78-4131-4bb4-8a93-71e1bdacea84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { ttlText } from "../components/form/cacheTtl";
import { useSetSourceRegion, useRegionChoices } from "../hooks/useRegionQueries";
import { useRegionSelection } from "../hooks/useRegionSelection";
import { filterByRegion } from "../hooks/regionFilter";
import { RegionSelector } from "../components/RegionSelector";
import {
  FormField,
  FormFooter,
  FormIdentifiers,
  FormLayout,
  FormRead,
  FormSections,
} from "../components/form/FormLayout";
import React, { useCallback, useState, useEffect, useMemo, useRef, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Badge, Button, Group, Table, TextInput } from "@mantine/core";
import { Select } from "../components/Select";
import { FilterInput } from "../components/admin/FilterInput";
import { TipSurface } from "../components/Tip";
import { RefreshCw } from "lucide-react";
import { fetchSettings, fetchSourceReach } from "../api/admin";
import type { PlatformSettings, SourceReach } from "../api/admin";
import {
  useSources,
  useCreateSource,
  useUpdateSource,
  useRenameSource,
  useDeleteSource,
  useDeleteSources,
  useUpdateSourceCache,
  useUpdateSourceLoadProtection,
  useUpdateSourceAllowedDomains,
  useDomains,
  useTables,
} from "../hooks/useAdminQueries";
import { useGovdataSubjects } from "../hooks/useGovdataSubjects";
import { schemasForSubjects } from "./sources/govdataSubjects";
import { useAuth } from "../context/AuthContext";
import { SchemaDiscovery } from "../components/SchemaDiscovery";
import { TagControl } from "../components/TagControl";
import { refusalError, requestFailed, serverMessage } from "../i18n/serverMessage";
import { showLogNotes } from "./sources/logNotes";
import { TableMappingBuilder } from "../components/TableMappingBuilder";
import type { TableMapping } from "../components/TableMappingBuilder";
import type { Source } from "../types/admin";
import { DERIVED_SOURCE_ID } from "../types/admin";
import { cdcTransportApplicable, sourceChangeSignals } from "../liveCapability";
import {
  BRAND_CARRIER,
  brandSetupDefaults,
  CATEGORIES,
  DB_DESCRIPTION_TYPES,
  DISCOVERABLE_TYPES,
  FILE_SOURCES,
  MAPPING_TYPES,
  SOURCE_TYPES,
} from "./sources/constants";
import {
  backendType,
  getDefaultPort,
  pickerTypeLabel,
  reachInfoFor,
  reachSuffix,
  carrierOf,
  sourceTypeLabel,
} from "./sources/sourceHelpers";
import { schemaRegistryAuthPayload } from "./sources/schemaRegistryAuth";
import { brandCredentialTyped, openapiBrandRegistration } from "./sources/openapiBrand";
import type { CdcState, SourceFormFieldsProps, SourceFormState } from "./sources/SourceFormFields";
import { profilerMappingJson } from "./sources/profilerMapping";
import { hasSetupFlow } from "./sources/descriptor";
import { salesforceMappingJson } from "./sources/salesforce";
import { quickbooksMappingJson } from "./sources/quickbooks";
import { useDbtSourceForm, warehousesToCreate } from "./sources/dbt";
import { DbtWarehousesNotice, type DbtWarehousesCreated } from "./sources/DbtWarehousesNotice";
import { cloudopsMappingJson } from "./sources/cloudops";
import { sparqlCredentials, sparqlMappingJson } from "./sources/sparqlReasoner";
import { GOOGLE_WORKSPACE, gwMapping } from "./sources/googleWorkspace";
import { MICROSOFT_365, m365Mapping } from "./sources/microsoft365";
import { LOGS, logsMapping } from "./sources/logs";
import { HeldLogOffer } from "./sources/HeldLogOffer";
import { holdsLog, mappingWithHeldLog } from "./sources/heldLog";
import { COSMOSDB, cosmosHints } from "./sources/cosmosdb";
import { JDBC_SOURCE, jdbcSourceHints } from "./sources/jdbcSource";
import { ODATA_SOURCE, odataMappingJson } from "./sources/odataSource";
import { SAP, SAP_AUTH_TYPES, sapHints, sapMappingJson } from "./sources/sapSource";
import { excelHintsOf, filesMappingJson, repeatedNames } from "./sources/excelHints";
import { KAFKA, kafkaCredentials, kafkaHints } from "./sources/kafka";
import { QDRANT, qdrantHints } from "./sources/qdrant";
import { CODE_SOURCE_TYPES, codeMappingJson } from "./sources/codeSource";
import { SPARK, sparkHints } from "./sources/spark";
import { fetchConnectors, type Connector } from "../api/connectors";
import { changesTables } from "../api/servedTables";
import {
  connectorChose,
  connectorFields,
  connectorFormValues,
  connectorMappingJson,
  connectorPick,
  fixedFormValues,
  heldFields,
  missingConnectorFields,
  pickedConnector,
} from "./sources/connector";
import { NEW_SOURCE, keepFolderAs, resendHeldFolder } from "./sources/folderZip";
import { uploadCodeArchive } from "../api/codeUploads";
import { WIKIPEDIA, wikipediaHints } from "./sources/wikipedia";
import { WIKIDATA, wikidataHints, wikidataPreset } from "./sources/wikidata";
import { SNOWFLAKE, snowflakeHints } from "./sources/snowflake";
import { DATABRICKS, databricksHints } from "./sources/databricks";
import { BIGQUERY, bigqueryHints } from "./sources/bigquery";
import { EXASOL, exasolHints } from "./sources/exasol";
import { SQLSERVER, sqlserverHints } from "./sources/sqlserver";
import { MSSQL_WAREHOUSES, mssqlWarehouseHints } from "./sources/mssqlWarehouse";
import { HIVESERVER2, hiveserver2Hints } from "./sources/hiveserver2";
import { WEBSOCKET, websocketHints } from "./sources/websocket";
import { RSS, rssHints } from "./sources/rss";
import { sparqlHints } from "./sources/sparqlGraph";
import { SHAREPOINT, sharepointMapping } from "./sources/sharepoint";
import { SPLUNK, splunkMapping } from "./sources/splunk";
import { GOOGLE_SHEETS, googleSheetsMapping } from "./sources/googleSheets";
import { HIVE_TYPES, hiveMapping } from "./sources/hiveStorage";
import { sourceFormCacheTtl, sourceLoadFieldsValid } from "./sources/loadManagement";
import { useCacheTtlRequired } from "./sources/sourceKind";
import { SourceFormFields } from "./sources/SourceFormFields";
import { icebergCatalogHints } from "./sources/icebergCatalog";
import { CLOUD_FILE_TYPES, objectStoreHints, objectStoreOf } from "./sources/objectStoreHints";
import { draftTable, fileLocationOf } from "./sources/sourceUpload";
import { SourceDetailPanel } from "./sources/SourceDetailPanel";
import { usePutBackRegions, useSourceWithdrawal } from "../hooks/useWithdrawal";
import { SourceSectionTabs } from "./sources/SourceSectionTabs";
import { SourceTablesList } from "./sources/SourceTablesList";
import { SourceOperations } from "./sources/SourceOperations";
import { shownSourceSections, type SourceSection } from "./sources/sourceSections";
import {
  EMPTY_CDC,
  emptySourceForm,
  fetchRemoteSeed,
  hasRemoteSeed,
  remoteAuth,
  seedSource,
  type RemoteSeed,
  type SourceSeed,
} from "./sources/sourceSeed";
import { duplicateRemote, duplicateSeed } from "./sources/sourceDuplicate";
import { PanelWorking } from "./sources/PanelWorking";
import { SourceSetupStepper } from "./sources/SourceSetupStepper";
import { PanelBody, PanelStrip } from "../components/list/PanelBody";
import { PanelActions, SplitPane } from "../components/list/SplitPane";
import { usePanelLeave } from "../components/list/panelLeave";
import { useRememberedDetail } from "../components/list/useDetailParam";
import { detailListOf, searchNarrowing, shownBy } from "../components/list/leftOut";
import { CountStrip } from "../components/list/CountStrip";
import { FilterLine } from "../components/list/FilterLine";
import { statusNarrowing, useStatusFilter } from "../components/list/statusFilter";
import { PageLoading } from "../components/PageLoading";
import { useDependentsDialog } from "../hooks/useDependentsDialog";
import {
  ListTable,
  ListHead,
  ListRow,
  ListEmpty,
  ListItems,
  ListPager,
} from "../components/list/ListTable";
import { useListSortGroup, type ListColumn } from "../components/list/useListSortGroup";
import { KeptTablesNotice } from "../components/KeptTablesNotice";
import { keptTablesOf } from "../lib/keptTables";
import type { KeptTable } from "../lib/keptTables";
import { notifySuccess } from "../lib/notifySuccess";
import { SourceTypePicker, type PickerGroup } from "../components/SourceTypePicker";
import { athenaHints } from "./sources/athena";

import { useListSelection } from "../components/list/listSelection";
import { ListBulkBar } from "../components/list/ListBulkBar";
import { PageActions } from "../components/PageActions";
import { PageCommand } from "../components/PageCommand";
import { CreateButton } from "../components/CreateButton";

/** A source's status, as the count strip counts it. */
const sourceStatusOf = (s: Source) => (s.withdrawn ? "withdrawn" : "active");

export function SourcesPage() {
  // REQ-1918: a delete is refused while anything depends on the object; this lists them.
  const refusal = useDependentsDialog();
  const { t } = useTranslation();
  // REQ-1739: `billing` is true only where the commercial plugin is mounted (REQ-1469) — the same
  // hosted-vs-self-hosted signal provisa/api/admin/schema_mutation.py's
  // `_refuse_soda_on_hosted_plane` gates on server-side (commerce.enabled()). soda is Elastic
  // License 2.0 and must never be offered as a hosted/managed service; hiding it here is
  // defense-in-depth UX, not the enforcement boundary — the server refuses it regardless.
  const { billing: hostedPlane, activeOrgId } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { sources, loading: sourcesLoading, refetch: refetchSources } = useSources();
  // The tables registered from each source, for its panel's Tables section.
  // REQ-1921: a source's Tables section lists its withdrawn tables too, marked.
  const { tables: registeredTables } = useTables({ columns: false, includeWithdrawn: true });
  // REQ-2241: the open source and its panel's section are the URL (`?expanded=<id>&section=`).
  // The section is the same in its read view and its edit form.
  // REQ-2260: and the one left open is open again on coming back.
  const [sourceSearch, setSourceSearch] = useState(() => searchParams.get("search") ?? "");
  // The sources the list holds: not the derived, admin or telemetry ones. REQ-2277 rule 9: a source
  // is open only while the list, under the search, shows its row.
  const listableSources = useMemo(
    () =>
      sources.filter((s) => ![DERIVED_SOURCE_ID, "provisa-admin", "provisa-otel"].includes(s.id)),
    [sources],
  );
  const { regions, connected, error: regionError } = useRegionChoices();
  const [regionSel, setRegionSel] = useRegionSelection(regions, connected);
  const hasRegions = regions.length > 0;
  const [settings, setSettings] = useState<PlatformSettings | null>(null);
  const getEffectiveTtl = useCallback(
    (source: Source): string => {
      if (source.cacheTtl != null) return `${ttlText(source.cacheTtl, t)} (custom)`;
      if (settings) return `${settings.cache.default_ttl}s (global)`;
      return "default";
    },
    [t, settings],
  );
  // Every text a source's row shows, which the filter searches; the row below draws the same.
  const sourceRowTexts = useCallback(
    (s: Source) => [
      s.id,
      s.withdrawn ? t("sourcesPage.withdrawn") : "",
      s.type,
      sourceTypeLabel(s.type, s.federationHintsJson),
      s.host,
      s.port ? String(s.port) : "",
      s.database,
      hasRegions ? (s.region ?? t("regionSelector.noRegion")) : "",
      s.gqlNamingConvention || t("sourcesPage.naOrInherit"),
      s.cacheEnabled ? t("sourcesPage.cacheOn") : t("sourcesPage.cacheOff"),
      getEffectiveTtl(s),
      s.description,
    ],
    [t, hasRegions, getEffectiveTtl],
  );
  const searchNarrowed = useMemo(
    () => searchNarrowing<Source>(t, sourceSearch, () => updateSearch(""), sourceRowTexts),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- updateSearch is redefined each render and acts alike
    [t, sourceSearch, sourceRowTexts],
  );
  // REQ-2277 rule 12: the count strip's status chip narrows the list, named in the URL.
  const [sourceStatus, setSourceStatus] = useStatusFilter();
  const statusNarrowed = useMemo(
    () => statusNarrowing<Source>(t, sourceStatus, sourceStatusOf, () => setSourceStatus("")),
    [t, sourceStatus, setSourceStatus],
  );
  const detail = useRememberedDetail(
    "sources",
    detailListOf(
      t,
      sourcesLoading ? null : listableSources,
      (s) => s.id,
      (s) => s.id,
      [searchNarrowed, statusNarrowed],
    ),
  );
  const section = (detail.tab ?? "overview") as SourceSection;
  const setSection = detail.setTab;
  const setAddressParam = detail.setParam;
  const expanded = detail.id;
  // The form's sections that have fields for the source's kind (reported by the form as drawn).
  const [formSections, setFormSections] = useState<string[]>([]);
  const noteFormSections = (found: string[]) =>
    setFormSections((held) =>
      held.length === found.length && held.every((x) => found.includes(x)) ? held : found,
    );
  const { domains } = useDomains();
  const { createSource } = useCreateSource();
  const dbt = useDbtSourceForm(); // REQ-2228
  const { updateSource } = useUpdateSource();
  const { renameSource } = useRenameSource();
  const { deleteSource } = useDeleteSource();
  const { withdrawSource, putBackSource } = useSourceWithdrawal();
  const putBackRegions = usePutBackRegions();
  const { updateSourceCache } = useUpdateSourceCache();
  const setSourceRegion = useSetSourceRegion();
  const { updateSourceLoadProtection } = useUpdateSourceLoadProtection();
  const { updateSourceAllowedDomains } = useUpdateSourceAllowedDomains();
  const [settingsLoading, setSettingsLoading] = useState(true);
  // ?new=kaggle&kaggle=<owner>/<ref> (the assistant's link to a Kaggle dataset it found) opens a
  // new source's form on the Kaggle type, that dataset chosen: the user enters the token there.
  const opensKaggle = searchParams.get("new") === "kaggle";
  const [showForm, setShowForm] = useState(opensKaggle);
  // The registered source whose settings the form's state holds for its read view.
  const [readSeeded, setReadSeeded] = useState<string | null>(null);
  const [editingSourceId, setEditingSourceId] = useState<string | null>(null);
  const [typePickerOpen, setTypePickerOpen] = useState(false);
  const [connectors, setConnectors] = useState<Connector[]>([]);
  // The offered connector this source is being made from; null for every other way of adding one.
  const [connector, setConnector] = useState<Connector | null>(null);
  // "+ Source" opens the type picker first; the create form opens on a choice, with that type.
  const [addPickerOpen, setAddPickerOpen] = useState(false);
  // Only the type-specific branches below (snowflake/databricks/.../sparql) rebuild
  // federation_hints on submit -- any OTHER type's hints (e.g. kaggle_owner/kaggle_ref, stashed on
  // create by KaggleFormSection with no UI field of its own to reconstruct them from) fell through
  // to {} on every edit, silently wiping them. Stashed here on edit-open, merged back in on submit
  // only for a type with no dedicated branch -- never overrides a branch's own intentional {} (e.g.
  // hiveserver2 omitting the default PLAIN auth_mechanism on purpose).
  const [editingSourceHintsJson, setEditingSourceHintsJson] = useState<string | null>(null);
  // The edited source's mapping, so that a field the form shows is saved over it and the rest of
  // it is kept (a files source's Excel hints beside its crawl).
  const [editingSourceMappingJson, setEditingSourceMappingJson] = useState<string | null>(null);
  // The source the create form was opened from by Duplicate, and whether a credential of it was
  // left empty (the form then says it must be entered); null for an empty form.
  const [duplicateOf, setDuplicateOf] = useState<{
    source: string;
    credentialsLeft: boolean;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  // REQ-1940: sort and group are the shared list mechanism.
  const filteredSources = useMemo(
    () => shownBy(listableSources, [searchNarrowed]),
    [listableSources, searchNarrowed],
  );
  const listColumns = useMemo<ListColumn<Source>[]>(
    () => [
      { key: "id", label: t("sourcesPage.colId"), sortValue: (s) => s.id },
      {
        key: "type",
        label: t("sourcesPage.colType"),
        sortValue: (s) => sourceTypeLabel(s.type, s.federationHintsJson),
        groupValue: (s) => sourceTypeLabel(s.type, s.federationHintsJson),
      },
      { key: "host", label: t("sourcesPage.colHost"), sortValue: (s) => s.host ?? "" },
      { key: "port", label: t("sourcesPage.colPort"), sortValue: (s) => s.port ?? 0 },
      { key: "database", label: t("sourcesPage.colDatabase"), sortValue: (s) => s.database ?? "" },
      ...(hasRegions
        ? [
            {
              key: "region",
              label: t("regionSelector.columnHeader"),
              sortValue: (s: Source) => s.region ?? "",
              groupValue: (s: Source) => s.region ?? t("regionSelector.noRegion"),
            },
          ]
        : []),
      {
        key: "naming",
        label: t("sourcesPage.colNaming"),
        sortValue: (s) => s.gqlNamingConvention || t("sourcesPage.naOrInherit"),
        groupValue: (s) => s.gqlNamingConvention || t("sourcesPage.naOrInherit"),
      },
      {
        key: "cache",
        label: t("sourcesPage.colCache"),
        sortValue: (s) => (s.cacheEnabled ? 1 : 0),
        groupValue: (s) => (s.cacheEnabled ? t("sourcesPage.cacheOn") : t("sourcesPage.cacheOff")),
      },
    ],
    [t, hasRegions],
  );
  // REQ-1922: the region selector filters the list; a name search crosses regions (region
  // filter off).
  const searchActive = !!sourceSearch.trim();
  // The sources the count strip counts: every narrowing but its own status chip.
  const { visible: countedSources, hidden: regionHidden } = searchActive
    ? { visible: filteredSources, hidden: 0 }
    : filterByRegion(filteredSources, regionSel, connected, (s) => s.region ?? null);
  const regionSources = useMemo(
    () => shownBy(countedSources, [statusNarrowed]),
    [countedSources, statusNarrowed],
  );
  const sortGroup = useListSortGroup(regionSources, listColumns, "sources");
  // REQ-2240: sources selected and deleted together.
  const shownSourceIds = useMemo(() => regionSources.map((s) => s.id), [regionSources]);
  const selection = useListSelection(shownSourceIds);
  const deleteSources = useDeleteSources();
  const [form, setForm] = useState<SourceFormState>(() =>
    opensKaggle
      ? { ...emptySourceForm(), type: "kaggle", port: getDefaultPort("kaggle") }
      : emptySourceForm(),
  );
  // Whether the server says a source of this kind states its Cache TTL itself (REQ-1907).
  const cacheTtlRequired = useCacheTtlRequired(form.type);
  // REQ-824: source-level CDC transport (Debezium), entered once per source
  const [cdc, setCdc] = useState<CdcState>({ ...EMPTY_CDC });
  const [authType, setAuthType] = useState("none");
  const [authFields, setAuthFields] = useState<Record<string, string>>({});
  // A saved source's connector, once both are known: what it fixes is shown as the connector says
  // now, read-only, so a save never carries an older value.
  const heldBy = connector
    ? null
    : (connectors.find((c) => c.name === authFields.code_connector) ?? null);
  const heldForm = heldBy ? { ...form, ...fixedFormValues(heldBy) } : form;
  const [sourceReach, setSourceReach] = useState<SourceReach | null>(null);
  const domainsEnabled = settings?.naming.use_domains !== false;
  const [discoverSourceId, setDiscoverSourceId] = useState<string | null>(null);
  const [discoverSourceType, setDiscoverSourceType] = useState<string | null>(null);
  const [mappingSourceId, setMappingSourceId] = useState<string | null>(null);
  const [mappingSourceType, setMappingSourceType] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [spAuthType, setSpAuthType] = useState("CLIENT_CREDENTIALS");
  const [spCertPath, setSpCertPath] = useState("");
  const [spCertPassword, setSpCertPassword] = useState("");
  const [spUsername, setSpUsername] = useState("");
  const [spPassword, setSpPassword] = useState("");
  const [splunkDisableSsl, setSplunkDisableSsl] = useState(false);
  // Splunk authenticates with a bearer token (the connector's default, `use_token: true`) or a
  // username/password pair; both ride in the standard username/password fields, so a secret
  // reference (`${secret:...}`, `${env:...}`) works there like for every other source.
  const [splunkAuthMode, setSplunkAuthMode] = useState<"token" | "userpass">("token");
  const [filesTransport, setFilesTransport] = useState("file://");
  const [filesAuthMode, setFilesAuthMode] = useState<"userpass" | "certificate">("userpass");
  const [filesCertPath, setFilesCertPath] = useState("");
  const [filesCertPassword, setFilesCertPassword] = useState("");
  // REQ-1739: websocket/rss federation_hints extras (see federationHintsJson above).
  const [wsUseSsl, setWsUseSsl] = useState(false);
  const [wsSubscribePayload, setWsSubscribePayload] = useState("");
  const [wsEventPath, setWsEventPath] = useState("");
  const [wsReconnectInterval, setWsReconnectInterval] = useState("");
  const [rssFeedUrl, setRssFeedUrl] = useState("");
  const [rssPollInterval, setRssPollInterval] = useState("");
  const [rssUseSsl, setRssUseSsl] = useState(true);

  const updateSearch = (v: string) => {
    setSourceSearch(v);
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
  const leave = usePanelLeave();
  const updateExpanded = (v: string | null) => (v === null ? detail.close() : detail.open(v));

  // A new source's description is filled from what it is until one is typed; a registered source
  // (read or edited) shows the description it has.
  useEffect(() => {
    if (!showForm || editingSourceId) return;
    /* eslint-disable-next-line react-hooks/set-state-in-effect --
       autofills a default description from the chosen type/host/database
       when the user hasn't typed one; cannot be pure-derived because the
       field stays user-editable after the default is applied */
    setForm((prev) => {
      if (prev.description) return prev;
      const typeLabel = SOURCE_TYPES.find((s) => s.value === prev.type)?.label ?? prev.type;
      const parts = [typeLabel];
      if (prev.host) parts.push(`on ${prev.host}`);
      if (prev.database) parts.push(`/ ${prev.database}`);
      return { ...prev, description: parts.join(" ") };
    });
  }, [form.type, form.host, form.database, editingSourceId, showForm]);

  useEffect(() => {
    // A duplicate keeps the description of the source it was made from.
    if (!showForm || editingSourceId || duplicateOf) return;
    if (!DB_DESCRIPTION_TYPES.has(form.type)) return;
    if (!form.host || !form.database || !form.username || !form.password) return;
    fetch("/admin/source-meta/db-description", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        type: form.type,
        host: form.host,
        port: form.port,
        database: form.database,
        username: form.username,
        password: form.password,
      }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (data?.description) setForm((prev) => ({ ...prev, description: data.description }));
      })
      .catch(() => {});
  }, [
    form.type,
    form.host,
    form.port,
    form.database,
    form.username,
    form.password,
    editingSourceId,
    showForm,
    duplicateOf,
  ]);

  const load = () => {
    setSettingsLoading(true);
    setError(null);
    Promise.all([refetchSources(), fetchSettings()])
      .then(([, st]) => {
        setSettings(st);
      })
      .catch((e) => setError(e.message))
      .finally(() => setSettingsLoading(false));
  };
  useEffect(() => {
    fetchSettings()
      .then(setSettings)
      .catch((e) => setError(e.message))
      .finally(() => setSettingsLoading(false));
  }, []);

  // Reach faces of the engine serving this org — gates + annotates the type dropdown (REQ-947).
  // Read through the source kinds, which whoever registers sources may read; the engine settings
  // are the platform's.
  useEffect(() => {
    fetchSourceReach()
      .then(setSourceReach)
      .catch((e) => setError(String(e)));
  }, []);

  // The connectors the organization offers, listed beside the built-in types.
  useEffect(() => {
    if (!activeOrgId) return;
    fetchConnectors(activeOrgId)
      .then(setConnectors)
      .catch((e) => setError(String(e)));
  }, [activeOrgId]);

  // The page loader is for the first load only. A refetch (after a save, a registration, a
  // delete) keeps the page mounted, so an open Schema Discovery panel keeps what is typed and
  // discovered in it (REQ-150); the refetched rows replace the old ones in place.
  const loading = sourcesLoading || (settingsLoading && settings === null);

  // Type dropdown annotated + gated by the current engine's reach (REQ-947): each option shows
  // LIVE / REPLICA, and a type the engine cannot reach is disabled with the engine(s) that can.
  const typeSelectData = (): PickerGroup[] => [
    ...(connectors.length > 0
      ? [
          {
            group: "Connectors",
            items: connectors.map((c) => ({
              value: connectorPick(c.name),
              label: c.name,
              name: c.name,
              icon: c.icon || undefined,
              description: c.description || undefined,
            })),
          },
        ]
      : []),
    ...CATEGORIES.map((cat) => ({
      group: cat,
      items: SOURCE_TYPES.filter((s) => s.category === cat)
        .filter((s) => s.value !== "soda" || !hostedPlane)
        .map((s) => {
          const info = reachInfoFor(s.value, sourceReach);
          return {
            value: s.value,
            label: `${pickerTypeLabel(s)}${reachSuffix(info)}`,
            // REQ-1938: the picker shows the plain name with a reach icon instead of the suffix.
            name: pickerTypeLabel(s),
            reach: info,
            disabled: !info.selectable,
          };
        }),
    })),
  ];

  const resetSpFields = () => {
    setSpAuthType("CLIENT_CREDENTIALS");
    setSpCertPath("");
    setSpCertPassword("");
    setSpUsername("");
    setSpPassword("");
  };

  // The type picked, over the form's state `base`: the form's own, where its type is changed, or
  // the empty form, where "+ Source" opens it.
  const applyType = (picked: string, base: SourceFormState) => {
    // A connector the organization offers is made as a source of its own language.
    const offered = pickedConnector(picked, connectors);
    setConnector(offered);
    const type = offered ? offered.language : picked;
    // REQ-929: keep change_signal valid for the new type's capabilities.
    const signals = sourceChangeSignals(type);
    const changeSignal = signals.includes(base.changeSignal) ? base.changeSignal : signals[0];
    const pickedForm = {
      ...base,
      type,
      port: getDefaultPort(type),
      description: "",
      changeSignal,
      log: undefined, // REQ-2451: another type's log is read by other settings
      ...(offered ? connectorFormValues(offered) : {}),
    };
    // REQ-1923: Wikidata fills its endpoint and scheduled replication.
    setForm(type === WIKIDATA ? wikidataPreset(pickedForm) : pickedForm);
    // REQ-229: hive_s3 DECLARES S3 storage — the Storage Authentication select offers only "aws"
    // for this type (SourceFormFields.tsx), so default straight to it instead of "none".
    // REQ-1923: SAP takes no anonymous caller; its form starts at the first auth it takes.
    setAuthType(type === "hive_s3" ? "aws" : type === SAP ? SAP_AUTH_TYPES[0] : "none");
    setAuthFields(offered ? connectorFields(offered) : {});
    setBrandSetup(brandSetupDefaults(type));
    resetSpFields();
  };
  const handleTypeChange = (picked: string) => applyType(picked, form);

  // "+ Source": the create form opens EMPTY, with the picked type's defaults. Nothing is read from
  // the source selected in the list or the one last edited, whose settings the form's state held.
  const openEmptyForm = (picked: string) => {
    resetFormState();
    applyType(picked, emptySourceForm());
    setEditingSourceId(null);
    setShowForm(true);
  };

  // A source's stored settings into the form's state: the state its edit form opens with and its
  // read view shows. False when that state cannot be read whole (the error says why).
  // A seed whose remote part (a remote API source's registration) is read after the form was
  // reset or seeded again does not land in it: each reset and seed is a new generation.
  const seedGeneration = useRef(0);
  // While the seeded source's remote part is being read its form is not saved: a save would send
  // the empty values the form holds meanwhile (an OpenAPI source's spec path, refused by the
  // server). A read that fails leaves it unsaved, its error shown.
  const [seedPending, setSeedPending] = useState(false);
  const seedFrom = (s: Source): boolean => {
    const generation = ++seedGeneration.current;
    const held = applySeed(seedSource(s, govdataCatalog));
    setSeedPending(hasRemoteSeed(s.type));
    if (hasRemoteSeed(s.type)) {
      fetchRemoteSeed(s).then(
        (r) => {
          if (generation !== seedGeneration.current) return;
          applyRemoteSeed(r);
          setSeedPending(false);
        },
        (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
      );
    }
    return held;
  };

  const applySeed = (seed: SourceSeed): boolean => {
    setForm(seed.form);
    setFilesTransport(seed.filesTransport);
    setCdc(seed.cdc);
    setAuthType(seed.authType);
    setAuthFields(seed.authFields);
    setSpAuthType(seed.sharepoint.authType);
    setSpCertPath(seed.sharepoint.certPath);
    setSpCertPassword(seed.sharepoint.certPassword);
    setSpUsername(seed.sharepoint.username);
    setSpPassword(seed.sharepoint.password);
    setSplunkDisableSsl(seed.splunk.disableSsl);
    setSplunkAuthMode(seed.splunk.authMode);
    setWsUseSsl(seed.websocket.useSsl);
    setWsSubscribePayload(seed.websocket.subscribePayload);
    setWsEventPath(seed.websocket.eventPath);
    setWsReconnectInterval(seed.websocket.reconnectInterval);
    setRssFeedUrl(seed.rss.feedUrl);
    setRssPollInterval(seed.rss.pollInterval);
    setRssUseSsl(seed.rss.useSsl);
    if (seed.govdataSubjects === null) {
      setError(t("sourceFormFieldsExtended.govdataSubjectsUnavailable"));
      return false;
    }
    setGovdataSubjects(seed.govdataSubjects);
    return true;
  };

  const applyRemoteSeed = (r: RemoteSeed) => {
    if (r.kind === "graphql") {
      setGqlNamespace(r.namespace);
      setGqlCacheTtl(r.cacheTtl);
      setBrandSetup(r.setup);
    } else if (r.kind === "dbt") {
      dbt.seed(r);
      return; // its credential is never sent back, and it has no other auth
    } else if (r.kind === "openapi") {
      setOpenapiSpecMode(r.specMode);
      setOpenapiSpecPath(r.specPath);
      setOpenapiSpecInline("");
      setOpenapiBaseUrl(r.baseUrl);
      setOpenapiCacheTtl(r.cacheTtl);
      setBrandSetup(r.setup);
    } else {
      setGrpcProtoPath(r.protoPath);
      setGrpcServerAddress(r.serverAddress);
      setGrpcNamespace(r.namespace);
      setGrpcTls(r.tls);
      setGrpcImportPaths(r.importPaths);
      setGrpcCacheTtl(r.cacheTtl);
    }
    const auth = remoteAuth(r.auth);
    if (auth) {
      setAuthType(auth.authType);
      setAuthFields(auth.authFields);
    }
  };

  const handleEdit = (s: Source) => {
    if (!seedFrom(s)) return;
    setEditingSourceId(s.id);
    setEditingSourceHintsJson(s.federationHintsJson ?? null);
    setEditingSourceMappingJson(s.mappingJson ?? null);
    updateExpanded(s.id);
    setShowForm(false);
  };

  // The source the short create step just made is selected. It is saved, so its detail is the
  // read view, seeded from the list as it is now; its edit form opens on Edit alone.
  // REQ-2234 / REQ-2262: the source's setup flow, opened as the panel's working surface -- right
  // after the source is saved, or from the setup strip on its read view -- on a done step gone
  // back to, or (null) on the current one. Finish later leaves the source read.
  const [setup, setSetup] = useState<{ sourceId: string; step: number | null } | null>(null);
  // REQ-2262: the relationships the review after registration created, said on the source it
  // returns to.
  const openCreated = async (id: string) => {
    const fresh = await refetchSources();
    const made = fresh.data?.sources.find((x) => x.id === id);
    if (made) {
      updateExpanded(id);
      // REQ-2234: a source whose tables Provisa itself produces has no setup flow to open on.
      if (hasSetupFlow(made.type)) setSetup({ sourceId: id, step: null });
    }
  };

  // Every part of the form's state at its default: what no source and no type has set.
  const resetFormState = () => {
    seedGeneration.current += 1;
    setSeedPending(false);
    setDuplicateOf(null);
    setEditingSourceHintsJson(null);
    setEditingSourceMappingJson(null);
    setConnector(null);
    setForm(emptySourceForm());
    setFilesTransport("file://");
    setFilesAuthMode("userpass");
    setFilesCertPath("");
    setFilesCertPassword("");
    setCdc({ ...EMPTY_CDC });
    setAuthType("none");
    setAuthFields({});
    resetSpFields();
    setGovdataSubjects([]);
    setSplunkDisableSsl(false);
    setSplunkAuthMode("token");
    setWsUseSsl(false);
    setWsSubscribePayload("");
    setWsEventPath("");
    setWsReconnectInterval("");
    setRssFeedUrl("");
    setRssPollInterval("");
    setRssUseSsl(true);
    setGqlNamespace("");
    setGqlCacheTtl("300");
    setBrandSetup({});
    setOpenapiSpecMode("path");
    setOpenapiSpecPath("");
    setOpenapiSpecInline("");
    setOpenapiBaseUrl("");
    setOpenapiCacheTtl("300");
    setOpenapiPreview(null);
    setOpenapiPreviewError(null);
    setGrpcProtoPath("");
    setGrpcServerAddress("");
    setGrpcNamespace("");
    setGrpcTls(false);
    setGrpcImportPaths("");
    setGrpcCacheTtl("300");
    dbt.seed({
      spec: "location",
      location: "",
      commandLine: "",
      host: "",
      accountId: "",
      jobId: "",
    });
  };

  const handleCancelForm = () => {
    setShowForm(false);
    setEditingSourceId(null);
    resetFormState();
  };

  // Duplicate, from a source's panel head: the CREATE form, prefilled from the source under
  // "<id>-copy" (editable; an id that exists is refused on save by the create). A credential is
  // carried as the reference the source uses, or left empty with the form saying so; the
  // source's tables are not copied: once saved, Register tables follows as for any new source.
  const handleDuplicate = (s: Source) => {
    resetFormState();
    const generation = ++seedGeneration.current;
    const { seed, credentialsLeft } = duplicateSeed(seedSource(s, govdataCatalog));
    if (!applySeed(seed)) return;
    setDuplicateOf({ source: s.id, credentialsLeft });
    if (hasRemoteSeed(s.type)) {
      fetchRemoteSeed(s).then(
        (r) => {
          if (generation !== seedGeneration.current) return;
          const dropped = { any: false };
          applyRemoteSeed(duplicateRemote(r, dropped));
          if (dropped.any) setDuplicateOf({ source: s.id, credentialsLeft: true });
        },
        (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
      );
    }
    setSetup(null);
    setDiscoverSourceId(null);
    setDiscoverSourceType(null);
    setMappingSourceId(null);
    setMappingSourceType(null);
    setEditingSourceId(null);
    setShowForm(true);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    // The Load Management and Timeliness panel's inputs show their own errors; an invalid one
    // blocks the save before any mutation runs.
    if (!sourceLoadFieldsValid(form, cacheTtlRequired)) {
      setError(t("sourceFormFieldsExtended.loadManagementFixErrors"));
      return;
    }
    if (form.type === "files" && repeatedNames(excelHintsOf(authFields)).size > 0) {
      setError(t("excelHints.repeatedFix"));
      return;
    }
    if (connector && missingConnectorFields(authFields, connector).length > 0) {
      setError(t("connectorSetup.missing"));
      return;
    }
    setSubmitting(true);
    try {
      const {
        gqlNamingConvention: _nc,
        cacheTtl: _ct,
        cacheEnabled: _ce,
        replicate: _rep,
        region: _region, // REQ-1921: saved on its own (setSourceRegion)
        log: heldLog, // REQ-2451: saved in the source's mapping
        ...coreForm
      } = heldForm;
      // Warehouse-specific extras that host/port/database/username/password can't carry
      // (Source.federation_hints, provisa/core/models.py:232-235). authFields is per-type/per-auth-
      // mode scratch state that must be explicitly routed here — it is never in `coreForm`.
      const federationHints: Record<string, unknown> =
        form.type === COSMOSDB
          ? cosmosHints(authFields) // REQ-1982: how the Cosmos DB source signs in
          : form.type === JDBC_SOURCE
            ? jdbcSourceHints(authFields) // REQ-2191: its URL, dialect and capabilities
            : form.type === QDRANT
              ? qdrantHints(authFields) // REQ-1983: whether the Qdrant source reads over gRPC
              : form.type === KAFKA
                ? kafkaHints(authFields) // REQ-147: how the Kafka source reaches a secured cluster
                : form.type === WIKIPEDIA
                  ? wikipediaHints(authFields) // REQ-1960: the server makes these the files source's crawl
                  : form.type === WIKIDATA
                    ? wikidataHints() // REQ-1923: the server gives it the query service endpoint
                    : form.type === SAP
                      ? sapHints() // REQ-1923, REQ-2192: an OData source of the SAP brand
                      : form.type === "athena"
                        ? athenaHints(authFields) // REQ-1981
                        : form.type === SNOWFLAKE
                          ? snowflakeHints(authFields)
                          : form.type === DATABRICKS
                            ? databricksHints(authFields)
                            : form.type === BIGQUERY
                              ? bigqueryHints(authType, authFields)
                              : // REQ-990: a CSV/Parquet file in an object store carries that store's credentials,
                                // the store named by its path (S3, GCS HMAC keys, an Azure account key).
                                CLOUD_FILE_TYPES.has(form.type) &&
                                  objectStoreOf(fileLocationOf(form))
                                ? objectStoreHints(objectStoreOf(fileLocationOf(form))!, authFields)
                                : // delta_lake/iceberg: DuckDB's _s3_secret_ddl (connector_duckdb.py) reads S3 creds
                                  // from federation_hints, never from mapping — unlike hive, which keeps its
                                  // storage.aws creds in mapping (Trino's hive connector props). Only "aws" is wired
                                  // here: DuckDB's delta_scan/iceberg_scan have no azure/gcs SECRET support yet. The
                                  // region is saved with them (it was shown and then dropped). An iceberg source also
                                  // saves its catalog (REQ-990), whatever its storage authentication.
                                  form.type === "iceberg"
                                  ? {
                                      ...(authType === "aws"
                                        ? objectStoreHints("S3", authFields)
                                        : {}),
                                      ...icebergCatalogHints(authFields),
                                    }
                                  : form.type === "delta_lake" && authType === "aws"
                                    ? objectStoreHints("S3", authFields)
                                    : form.type === EXASOL
                                      ? exasolHints(authType, authFields)
                                      : form.type === SQLSERVER
                                        ? sqlserverHints(authType)
                                        : MSSQL_WAREHOUSES.has(form.type)
                                          ? mssqlWarehouseHints(form.type, authType, authFields)
                                          : form.type === HIVESERVER2
                                            ? hiveserver2Hints(authFields) // REQ-1731
                                            : form.type === SPARK
                                              ? sparkHints(authFields) // REQ-2272
                                              : form.type === WEBSOCKET
                                                ? websocketHints({
                                                    useSsl: wsUseSsl,
                                                    subscribePayload: wsSubscribePayload,
                                                    eventPath: wsEventPath,
                                                    reconnectInterval: wsReconnectInterval,
                                                  }) // REQ-1739
                                                : form.type === RSS
                                                  ? rssHints({
                                                      feedUrl: rssFeedUrl,
                                                      pollInterval: rssPollInterval,
                                                      useSsl: rssUseSsl,
                                                    }) // REQ-1739
                                                  : form.type === "sparql"
                                                    ? sparqlHints(authFields) // REQ-1740
                                                    : // A type with no dedicated branch above has no UI field this form could
                                                      // ever reconstruct its federation_hints from -- falling through to {}
                                                      // unconditionally wiped them on every edit (confirmed: kaggle_owner/
                                                      // kaggle_ref, stashed on create by KaggleFormSection, silently lost on
                                                      // the next edit of that same csv/parquet source). Preserve verbatim
                                                      // instead when editing such a type; a brand-new source has nothing yet.
                                                      editingSourceId && editingSourceHintsJson
                                                      ? (JSON.parse(
                                                          editingSourceHintsJson,
                                                        ) as Record<string, string>)
                                                      : {};
      // REQ-147: a Kafka source always says, so one moved back to a plain cluster holds no settings.
      const federationHintsJson =
        form.type === KAFKA || Object.keys(federationHints).length > 0
          ? JSON.stringify(federationHints)
          : undefined;
      // password auth (Snowflake) / personal-access-token auth (Databricks) collect into authFields,
      // never into `form.username`/`form.password` — SIMPLE_RDBMS is the only family that binds
      // those directly (SourceFormFields.tsx:136-172). key_pair/oauth auth modes have no backend
      // driver support yet (SnowflakeDriver/DatabricksDriver only implement plain password auth) —
      // deliberately left unwired rather than silently accepted and then failing at connect time.
      const authCredentials: { username?: string; password?: string } =
        form.type === "snowflake" && authType === "password"
          ? { username: authFields.username, password: authFields.password }
          : form.type === "databricks" && authType === "token"
            ? { password: authFields.access_token }
            : form.type === KAFKA
              ? kafkaCredentials(authFields) // REQ-147
              : form.type === "sparql"
                ? sparqlCredentials(authType, authFields) // REQ-2138: its service identity
                : {};
      // REQ-2121: a folder the browser keeps for this source's code is zipped and sent again.
      const codeFields =
        CODE_SOURCE_TYPES.has(form.type) && activeOrgId
          ? await resendHeldFolder(editingSourceId ?? NEW_SOURCE, authFields, (file) =>
              uploadCodeArchive(activeOrgId, file),
            )
          : authFields;
      const spMappingJson =
        form.type === "files"
          ? filesMappingJson(
              editingSourceId ? editingSourceMappingJson : null,
              authFields,
              filesTransport,
            )
          : form.type === "data_profiler"
            ? profilerMappingJson(authFields) // REQ-1934
            : connector && CODE_SOURCE_TYPES.has(form.type)
              ? connectorMappingJson(authFields, connector, connectorChose(form, connector))
              : CODE_SOURCE_TYPES.has(form.type)
                ? codeMappingJson(form.type, heldBy ? heldFields(codeFields, heldBy) : codeFields) // REQ-1984, REQ-1993
                : form.type === ODATA_SOURCE
                  ? odataMappingJson(authType, authFields) // REQ-2192
                  : form.type === SAP
                    ? sapMappingJson(authType, authFields) // REQ-1923, REQ-2192
                    : form.type === "cloudops"
                      ? cloudopsMappingJson(authFields) // REQ-1947
                      : form.type === "sparql"
                        ? sparqlMappingJson(authFields, authType) // REQ-2138
                        : form.type === GOOGLE_WORKSPACE
                          ? JSON.stringify(gwMapping(authFields)) // REQ-1923
                          : form.type === MICROSOFT_365
                            ? JSON.stringify(m365Mapping(authFields)) // REQ-1923
                            : form.type === LOGS
                              ? JSON.stringify(logsMapping(authFields)) // REQ-1996
                              : form.type === "salesforce"
                                ? salesforceMappingJson(authFields) // REQ-1946
                                : form.type === "quickbooks"
                                  ? quickbooksMappingJson(authFields) // REQ-2197
                                  : form.type === SHAREPOINT
                                    ? JSON.stringify(
                                        sharepointMapping({
                                          authType: spAuthType,
                                          certPath: spCertPath,
                                          certPassword: spCertPassword,
                                          username: spUsername,
                                          password: spPassword,
                                        }),
                                      )
                                    : form.type === SPLUNK
                                      ? JSON.stringify(
                                          splunkMapping({
                                            disableSsl: splunkDisableSsl,
                                            authMode: splunkAuthMode,
                                          }),
                                        )
                                      : form.type === GOOGLE_SHEETS
                                        ? JSON.stringify(googleSheetsMapping(authFields))
                                        : HIVE_TYPES.has(form.type)
                                          ? JSON.stringify(
                                              hiveMapping(form.type, authType, authFields),
                                            )
                                          : holdsLog(form.type) // REQ-2451
                                            ? mappingWithHeldLog(
                                                form.type,
                                                editingSourceId ? editingSourceMappingJson : null,
                                                heldLog,
                                              )
                                            : undefined;
      const sourcePayload = {
        ...coreForm,
        ...authCredentials,
        type: backendType(form.type),
        offPeakWindow: coreForm.offPeakWindow?.trim() || null,
        // SourceInput is a full upsert: every load/timeliness field is sent with its current value.
        // The Cache TTL goes with it: the server judges the source's change signal against the TTL
        // in THIS input, so a source whose tables always land (a mail source) was refused at the
        // save although its TTL was filled in — it used to travel only in the call that follows.
        cacheTtl: sourceFormCacheTtl(_ct),
        // The other settings that also have mutations of their own travel with the source too, so
        // a save is one createSource / updateSource and one schema rebuild (REQ-2109's rule for a
        // table): each of those mutations rebuilt the schema, seven rebuilds for one save.
        cacheEnabled: _ce,
        replicate: _rep,
        gqlNamingConvention: _nc === "" ? null : _nc,
        allowedDomains: coreForm.allowedDomains
          .split(",")
          .map((d) => d.trim())
          .filter(Boolean),
        sentinelPath: coreForm.sentinelPath.trim() || null,
        // REQ-2113: read in place, or downloaded into the organization's folder from here; a new
        // single-file source's table set up with it, as a draft.
        downloadFrom: coreForm.downloadFrom?.trim() || null,
        ...(editingSourceId
          ? { registerTableFromFile: false, tableDomainId: null }
          : draftTable(form, domains)),
        maxLiveConcurrency:
          coreForm.maxLiveConcurrency.trim() === "" ? null : Number(coreForm.maxLiveConcurrency),
        path:
          // REQ-1736: DuckDBFirebirdConnector.details() (connector_duckdb.py) builds its DSN from
          // source.path, not source.database — but firebird is SIMPLE_RDBMS, whose single shared
          // "Database" input binds to form.database (the .fdb file path the user actually types
          // there). Route it into `path` on submit rather than adding a firebird-only form branch.
          // duckdb-as-a-source has the identical split: DuckDBDriver's source_pools connection
          // (introspect.py's native_schemas/native_tables "duckdb" branch) reads source.database,
          // but DuckDBDuckdbConnector.details() (the ATTACH the query-time federation engine
          // issues) reads source.path — SourceFormFields' "File Path" input for form.type ===
          // "duckdb" binds to form.database, same shared-field shape as firebird, so it needs the
          // same routing here or the engine ATTACHes `None` at query time.
          form.type === "firebird" || form.type === "duckdb"
            ? form.database || null
            : form.type === ODATA_SOURCE || form.type === SAP
              ? form.path // REQ-2192: the URI the interpreter offers its tables from
              : form.type === WIKIPEDIA
                ? // REQ-1960: where the crawl's files land; empty lets the server give the source a
                  // directory of its own under the data directory.
                  authFields.wp_directory?.trim() || null
                : FILE_SOURCES.has(form.type) ||
                    form.type === "files" ||
                    form.type === "delta_lake" ||
                    form.type === "iceberg" ||
                    // REQ-1739: websocket/rss's path is optional (default "/") — the push_wiring.py /
                    // subscribe.py URL derivation reads Source.path the same way a file source does.
                    form.type === "websocket" ||
                    form.type === "rss"
                  ? form.type === "files" && form.path
                    ? filesTransport === "file://"
                      ? form.path
                      : filesTransport + form.path
                    : form.path || null
                  : null,
        database:
          form.type === "govdata"
            ? schemasForSubjects(requireGovdataCatalog(), govdataSubjects).join(",")
            : coreForm.database,
        ...(spMappingJson !== undefined ? { mappingJson: spMappingJson } : {}),
        ...(federationHintsJson !== undefined ? { federationHintsJson } : {}),
        // REQ-824: attach source-level CDC transport only for Debezium-captured RDBMS
        cdc:
          cdcTransportApplicable(form.type) && cdc.bootstrapServers && cdc.topicPrefix
            ? {
                bootstrapServers: cdc.bootstrapServers,
                topicPrefix: cdc.topicPrefix,
                schemaRegistryUrl: cdc.schemaRegistryUrl || null,
                ...schemaRegistryAuthPayload(cdc),
                consumerGroupId: cdc.consumerGroupId.trim() || null,
              }
            : null,
      };
      if (editingSourceId) {
        const effectiveId = form.id.trim() || editingSourceId;
        if (effectiveId !== editingSourceId) {
          const renameResult = await renameSource(editingSourceId, effectiveId);
          if (!renameResult.success) throw refusalError(renameResult);
        }
        const result = await updateSource({ ...sourcePayload, id: effectiveId });
        if (!result.success) throw refusalError(result);
        showLogNotes(result);
        // REQ-1921: the region its new tables start in, saved on its own when it changed.
        const savedRegion = sources.find((s) => s.id === effectiveId)?.region ?? null;
        if (form.region !== savedRegion) {
          const regionResult = await setSourceRegion(effectiveId, form.region);
          if (!regionResult.success) throw refusalError(regionResult);
        }
      } else {
        // REQ-1921: a new source's region is created with it.
        const createResult = await createSource({ ...sourcePayload, region: form.region });
        if (!createResult.success) throw refusalError(createResult);
        showLogNotes(createResult);
      }
      const created = editingSourceId ? null : form.id.trim();
      if (created) keepFolderAs(created); // REQ-2121
      handleCancelForm();
      load();
      if (created) await openCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const [gqlNamespace, setGqlNamespace] = useState("");
  // REQ-1923: what a brand reached at a per-customer address was set up with (BRAND_SETUP).
  const [brandSetup, setBrandSetup] = useState<Record<string, string>>({});
  const [gqlCacheTtl, setGqlCacheTtl] = useState("300");
  const [refreshingSourceId, setRefreshingSourceId] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [keptTables, setKeptTables] = useState<KeptTable[]>([]);
  // REQ-2234: the warehouse sources the last dbt source created beside itself, each set up in turn.
  const [dbtWarehouses, setDbtWarehouses] = useState<DbtWarehousesCreated | null>(null);

  // OpenAPI-specific state
  const [openapiSpecPath, setOpenapiSpecPath] = useState("");
  const [openapiSpecInline, setOpenapiSpecInline] = useState("");
  const [openapiSpecMode, setOpenapiSpecMode] = useState<"path" | "inline">("path");
  const [openapiBaseUrl, setOpenapiBaseUrl] = useState("");
  const [openapiCacheTtl, setOpenapiCacheTtl] = useState("300");
  const [openapiPreview, setOpenapiPreview] = useState<{
    queries: { operation_id: string }[];
    mutations: { operation_id: string }[];
    spec_description?: string;
  } | null>(null);
  const [openapiPreviewing, setOpenapiPreviewing] = useState(false);
  const [openapiPreviewError, setOpenapiPreviewError] = useState<string | null>(null);

  // REQ-540: the subjects ticked for an AskAmerica source. What each brings, and the linker
  // schemas every such source serves, are the server's (useGovdataSubjects).
  const [govdataSubjects, setGovdataSubjects] = useState<string[]>([]);
  const { catalog: govdataCatalog } = useGovdataSubjects();
  const requireGovdataCatalog = () => {
    if (!govdataCatalog) throw new Error(t("sourceFormFieldsExtended.govdataSubjectsUnavailable"));
    return govdataCatalog;
  };

  // gRPC Remote-specific state
  const [grpcProtoPath, setGrpcProtoPath] = useState("");
  const [grpcServerAddress, setGrpcServerAddress] = useState("");
  const [grpcNamespace, setGrpcNamespace] = useState("");
  const [grpcTls, setGrpcTls] = useState(false);
  const [grpcImportPaths, setGrpcImportPaths] = useState("");
  const [grpcCacheTtl, setGrpcCacheTtl] = useState("300");

  const handleRefreshSchema = async (sourceId: string, sourceType?: string) => {
    setRefreshingSourceId(sourceId);
    setRefreshError(null);
    try {
      const url =
        sourceType === "dbt"
          ? `/admin/dbt/refresh/${sourceId}`
          : sourceType === "openapi"
            ? `/admin/openapi/refresh/${sourceId}`
            : sourceType === "grpc"
              ? `/admin/grpc-remote/refresh/${sourceId}`
              : `/admin/sources/graphql-remote/${sourceId}/refresh`;
      const resp = await changesTables(fetch(url, { method: "POST" }));
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(serverMessage(body, requestFailed("Schema refresh", resp.status)));
      }
      // REQ-1918: tables the remote no longer has that something still refers to were kept.
      setKeptTables(keptTablesOf(await resp.json().catch(() => null)));
    } catch (err) {
      setRefreshError(err instanceof Error ? err.message : String(err));
    } finally {
      setRefreshingSourceId(null);
    }
  };

  const handleOpenapiPreview = async () => {
    setOpenapiPreviewing(true);
    setOpenapiPreviewError(null);
    setOpenapiPreview(null);
    try {
      const resp = await fetch("/admin/openapi/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(
          openapiSpecMode === "inline"
            ? { spec_content: openapiSpecInline }
            : {
                spec_path: openapiSpecPath,
                // REQ-2265: a spec behind the source's auth is read with it
                auth_config: authType !== "none" ? { type: authType, ...authFields } : null,
              },
        ),
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(serverMessage(body, requestFailed("OpenAPI preview", resp.status)));
      }
      const data = await resp.json();
      setOpenapiPreview(data);
      if (data.spec_description) {
        setForm((prev) => ({ ...prev, description: prev.description || data.spec_description }));
      }
    } catch (err) {
      setOpenapiPreviewError(err instanceof Error ? err.message : String(err));
    } finally {
      setOpenapiPreviewing(false);
    }
  };

  // The kinds saved by a register route of their own send it nothing of the form's governance: its
  // allowed domains and its approval flag (REQ-204) are saved after it.
  const saveGovernance = async () => {
    const parsedDomains = form.allowedDomains
      .split(",")
      .map((d) => d.trim())
      .filter(Boolean);
    const result = await updateSourceAllowedDomains(form.id, parsedDomains, form.approvalHook);
    if (!result.success) throw refusalError(result);
  };

  // REQ-2228: a warehouse the manifest names and no source reads is created first, as any source
  // is, so the dbt source finds it; adding the dbt source registers nothing.
  const handleDbtRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const warehouses = warehousesToCreate(dbt.preview, dbt.fills);
      for (const warehouse of warehouses) {
        const created = await createSource(warehouse);
        if (!created.success) throw refusalError(created);
      }
      const resp = await changesTables(
        fetch("/admin/dbt/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ...dbt.specBody(),
            source_id: form.id,
            description: form.description,
            command_line: dbt.commandLine,
          }),
        }),
      );
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(serverMessage(body, requestFailed("dbt register", resp.status)));
      }
      await saveGovernance();
      const created = editingSourceId ? null : form.id.trim();
      handleCancelForm();
      load();
      if (warehouses.length > 0) {
        setDbtWarehouses({ dbtSource: form.id.trim(), warehouses: warehouses.map((w) => w.id) });
      }
      if (created) await openCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleOpenapiRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      // A branded source's edit with no token typed keeps the credential stored with it (REQ-320:
      // never read back): re-registering would ask for one, so only its settings are saved.
      const keepsStored =
        editingSourceId !== null &&
        form.type in BRAND_CARRIER &&
        !brandCredentialTyped(form.type, authFields);
      if (!keepsStored) {
        const resp = await changesTables(
          fetch("/admin/openapi/register", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(
              form.type in BRAND_CARRIER
                ? // REQ-1923: a branded source sends its brand, its setup and a credential; the
                  // spec and the address are the brand's, and no tables are registered by adding it.
                  openapiBrandRegistration(form.id, form.type, brandSetup, authFields)
                : {
                    ...(openapiSpecMode === "inline"
                      ? { spec_content: openapiSpecInline }
                      : { spec_path: openapiSpecPath }),
                    base_url: openapiBaseUrl || undefined,
                    source_id: form.id,
                    domain_id: "",
                    auth_config: authType !== "none" ? { type: authType, ...authFields } : null,
                    cache_ttl: parseInt(openapiCacheTtl, 10) || 300,
                  },
            ),
          }),
        );
        if (!resp.ok) {
          const body = await resp.json().catch(() => ({ detail: resp.statusText }));
          throw new Error(serverMessage(body, requestFailed("OpenAPI register", resp.status)));
        }
      }
      // REQ-1907: the cache TTL offered at create, as the GraphQL and generic paths apply it.
      const ttlValue = form.cacheTtl.trim() === "" ? null : parseInt(form.cacheTtl, 10);
      if (ttlValue !== null && isNaN(ttlValue)) throw new Error("TTL must be a number");
      const cacheResult = await updateSourceCache(form.id, form.cacheEnabled, ttlValue);
      if (!cacheResult.success) throw refusalError(cacheResult);
      await saveGovernance();
      const created = editingSourceId ? null : form.id.trim();
      handleCancelForm();
      load();
      if (created) await openCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleGrpcRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      // Registration is entirely server-side (grpc_remote_router.py upserts the `sources` row
      // itself with the real SourceType, "grpc_remote" — the same pattern
      // register_graphql_remote_source uses), so there is no separate createSource call here,
      // matching handleGraphqlRegister just above.
      const resp = await changesTables(
        fetch("/admin/grpc-remote/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            source_id: form.id,
            proto_path: grpcProtoPath,
            server_address: grpcServerAddress,
            namespace: grpcNamespace,
            domain_id: "",
            import_paths: grpcImportPaths
              ? grpcImportPaths
                  .split(",")
                  .map((s) => s.trim())
                  .filter(Boolean)
              : [],
            tls: grpcTls,
            auth_config: authType !== "none" ? { type: authType, ...authFields } : null,
            cache_ttl: parseInt(grpcCacheTtl, 10) || 300,
          }),
        }),
      );
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(serverMessage(body, requestFailed("gRPC register", resp.status)));
      }
      // REQ-1907: the cache TTL offered at create, as the GraphQL and generic paths apply it.
      const ttlValue = form.cacheTtl.trim() === "" ? null : parseInt(form.cacheTtl, 10);
      if (ttlValue !== null && isNaN(ttlValue)) throw new Error("TTL must be a number");
      const cacheResult = await updateSourceCache(form.id, form.cacheEnabled, ttlValue);
      if (!cacheResult.success) throw refusalError(cacheResult);
      await saveGovernance();
      const created = editingSourceId ? null : form.id.trim();
      handleCancelForm();
      load();
      if (created) await openCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleGraphqlRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const resp = await changesTables(
        fetch("/admin/sources/graphql-remote", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(
            form.type in BRAND_CARRIER
              ? {
                  // REQ-1923: a branded source sends its brand and a credential; the endpoint
                  // is the brand's, and no tables are registered by adding it.
                  source_id: form.id,
                  brand: form.type,
                  setup: brandSetup,
                  namespace: gqlNamespace,
                  domain_id: "",
                  auth: { type: "bearer", token: authFields.token ?? "" },
                  description: form.description,
                }
              : {
                  source_id: form.id,
                  url: form.host,
                  namespace: gqlNamespace,
                  domain_id: "",
                  auth: authType !== "none" ? { type: authType, ...authFields } : null,
                  cache_ttl: parseInt(gqlCacheTtl, 10) || 300,
                  description: form.description,
                },
          ),
        }),
      );
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(serverMessage(body, requestFailed("GraphQL register", resp.status)));
      }
      const ttlValue = form.cacheTtl.trim() === "" ? null : parseInt(form.cacheTtl, 10);
      if (ttlValue !== null && isNaN(ttlValue)) throw new Error("TTL must be a number");
      const cacheResult = await updateSourceCache(form.id, form.cacheEnabled, ttlValue);
      if (!cacheResult.success) throw refusalError(cacheResult);
      const loadProtResult = await updateSourceLoadProtection(
        form.id,
        form.loadProtected,
        form.offPeakWindow.trim() || null,
        form.offPeakTz.trim() || "UTC",
      );
      if (!loadProtResult.success) throw refusalError(loadProtResult);
      await saveGovernance();
      const created = editingSourceId ? null : form.id.trim();
      handleCancelForm();
      load();
      if (created) await openCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  // Shared props object passed to SourceFormFields at both call sites.
  const sourceFormFieldsProps: SourceFormFieldsProps = {
    form: heldForm,
    setForm,
    connector,
    heldBy,
    authType,
    setAuthType,
    authFields,
    setAuthFields,
    // A source read is a registered source, as one being edited is.
    editingSourceId: editingSourceId ?? (showForm ? null : readSeeded),
    takenSourceIds: new Set(sources.map((s) => s.id)),
    onOpenHolder: (id) => {
      handleCancelForm();
      detail.open(id, { tab: "settings" });
    },
    onNewSource: openEmptyForm,
    cdc,
    setCdc,
    domainsEnabled,
    domains,
    spAuthType,
    setSpAuthType,
    spCertPath,
    setSpCertPath,
    spCertPassword,
    setSpCertPassword,
    spUsername,
    setSpUsername,
    spPassword,
    setSpPassword,
    splunkDisableSsl,
    setSplunkDisableSsl,
    splunkAuthMode,
    setSplunkAuthMode,
    filesTransport,
    setFilesTransport,
    filesAuthMode,
    setFilesAuthMode,
    filesCertPath,
    setFilesCertPath,
    filesCertPassword,
    setFilesCertPassword,
    govdataSubjects,
    setGovdataSubjects,
    govdataSubjectOptions: govdataCatalog?.subjects ?? null,
    submitting,
    openapiSpecPath,
    setOpenapiSpecPath,
    openapiSpecInline,
    setOpenapiSpecInline,
    openapiSpecMode,
    setOpenapiSpecMode,
    openapiBaseUrl,
    setOpenapiBaseUrl,
    openapiCacheTtl,
    setOpenapiCacheTtl,
    openapiPreview,
    openapiPreviewing,
    openapiPreviewError,
    onOpenapiPreview: handleOpenapiPreview,
    dbt,
    gqlNamespace,
    setGqlNamespace,
    brandSetup,
    setBrandSetup,
    gqlCacheTtl,
    setGqlCacheTtl,
    grpcProtoPath,
    setGrpcProtoPath,
    grpcServerAddress,
    setGrpcServerAddress,
    grpcNamespace,
    setGrpcNamespace,
    grpcTls,
    setGrpcTls,
    grpcImportPaths,
    setGrpcImportPaths,
    grpcCacheTtl,
    setGrpcCacheTtl,
    wsUseSsl,
    setWsUseSsl,
    wsSubscribePayload,
    setWsSubscribePayload,
    wsEventPath,
    setWsEventPath,
    wsReconnectInterval,
    setWsReconnectInterval,
    rssFeedUrl,
    setRssFeedUrl,
    rssPollInterval,
    setRssPollInterval,
    rssUseSsl,
    setRssUseSsl,
    // REQ-1780/1783: kaggle has no createSource of its own to run on the outer form's submit (it
    // is not a real SourceType) — KaggleFormSection stages the dataset, creates its one `files`
    // source and calls this when done: the form closes and that source's setup opens (REQ-2234),
    // as for every other type.
    onKaggleSourceCreated: async (sourceId) => {
      handleCancelForm();
      load();
      try {
        await openCreated(sourceId);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
  };

  const selectedSource = expanded ? (sources.find((x) => x.id === expanded) ?? null) : null;
  // The selected source's settings, in the form's state: its read view is its edit form, read.
  useEffect(() => {
    if (!selectedSource || editingSourceId !== null || showForm) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the form's state is read from the selected source whenever it changes, as Edit reads it
    if (seedFrom(selectedSource)) setReadSeeded(selectedSource.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- seedFrom is a fresh closure each render; the source, edit and create states decide a reseed
  }, [selectedSource, editingSourceId, showForm]);
  // REQ-2277: the create form is a deep link -- ?new=<type>, and for a code source &origin=<where
  // its code comes from> (REQ-1993: entered for code entered here) -- opened again from the URL.
  const linkedOrigin = searchParams.get("origin");
  const openedFromLink = useRef(false);
  useEffect(() => {
    const linked = searchParams.get("new");
    if (openedFromLink.current || !linked || opensKaggle) return;
    openedFromLink.current = true;
    openEmptyForm(linked);
    if (linkedOrigin && CODE_SOURCE_TYPES.has(linked)) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- the form opens once from its link, as a press of + Source opens it
      setAuthFields((held) => ({ ...held, code_origin: linkedOrigin }));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read once, when the page opens from its link
  }, []);
  const creating = showForm && !editingSourceId;
  const createdOrigin =
    creating && CODE_SOURCE_TYPES.has(form.type) ? (authFields.code_origin ?? "package") : null;
  useEffect(() => {
    // Through the panel's own writer: a save closes the form and opens the saved source
    // (?expanded=) before the router has applied the first write, and the two compose there.
    // Written past it, the second put the form's ?new= back (#401).
    setAddressParam("new", creating ? form.type : null, { replace: true });
    setAddressParam("origin", createdOrigin, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the URL follows the create form's type and origin
  }, [creating, form.type, createdOrigin]);

  if (loading) return <PageLoading message={t("sourcesPage.loading")} />;

  // What a source's row offered beside it: now in the head of its panel, with its name.
  const sourceActions = (s: Source) => (
    <PanelActions>
      <Group gap="xs" wrap="nowrap">
        {DISCOVERABLE_TYPES.has(s.type) && (
          <Button
            data-testid={`sources-discover-${s.id}`}
            onClick={() => {
              setDiscoverSourceId(s.id);
              setDiscoverSourceType(s.type);
              setMappingSourceId(null);
            }}
          >
            {t("sourcesPage.discover")}
          </Button>
        )}
        {MAPPING_TYPES.has(s.type) && (
          <Button
            data-testid={`sources-map-table-${s.id}`}
            onClick={() => {
              setMappingSourceId(s.id);
              setMappingSourceType(s.type);
              setDiscoverSourceId(null);
            }}
          >
            {t("sourcesPage.mapTable")}
          </Button>
        )}
        {(s.type === "graphql" ||
          s.type === "openapi" ||
          s.type === "grpc" ||
          s.type === "dbt") && (
          // Held open while the refresh runs: pressing the icon closes its hint, and a busy icon
          // is disabled, so pointing at it shows nothing -- the hint is what says it is running.
          <TipSurface
            content={
              refreshingSourceId === s.id
                ? t("sourcesPage.refreshing")
                : t("sourcesPage.refreshSchema")
            }
            opened={refreshingSourceId === s.id}
            named
          >
            <ActionIcon
              data-changes="true"
              aria-label={t("sourcesPage.refreshSchema")}
              data-testid={`sources-refresh-schema-${s.id}`}
              loading={refreshingSourceId === s.id}
              onClick={() => handleRefreshSchema(s.id, s.type)}
            >
              <RefreshCw size={14} />
            </ActionIcon>
          </TipSurface>
        )}
      </Group>
    </PanelActions>
  );

  // What the right-hand panel shows: a working surface opened from a source (it has a way back
  // to the source), the short step that creates one, or the selected source -- being edited, or
  // read.
  // One form for a source: edited in the panel, or read there.
  const sourceForm = (
    <FormLayout
      component="form"
      id="sources-edit-form"
      className="form-card"
      onSubmit={
        form.type === "dbt"
          ? handleDbtRegister
          : carrierOf(form.type) === "openapi"
            ? handleOpenapiRegister
            : form.type === "grpc"
              ? handleGrpcRegister
              : carrierOf(form.type) === "graphql"
                ? handleGraphqlRegister
                : handleCreate
      }
    >
      <FormIdentifiers>
        <FormField size="medium">
          <TextInput
            label={t("sourcesPage.idLabel")}
            required
            value={form.id}
            onChange={(e) => setForm({ ...form, id: e.target.value })}
          />
        </FormField>
        <FormField size="long">
          <Select
            label={t("sourcesPage.typeLabel")}
            value={form.type}
            onChange={(v) => v && handleTypeChange(v)}
            data={typeSelectData()}
            allowDeselect={false}
            searchable
          />
        </FormField>
      </FormIdentifiers>
      <SourceFormFields {...sourceFormFieldsProps} />
      <FormFooter
        panel
        submit
        form="sources-edit-form"
        saving={submitting}
        onCancel={handleCancelForm}
        saveProps={{
          "data-testid": "sources-edit-submit",
          disabled: seedPending,
        }}
        cancelProps={{ "data-testid": "sources-edit-cancel" }}
      />
    </FormLayout>
  );
  const working =
    setup !== null && selectedSource !== null && setup.sourceId === selectedSource.id ? (
      // REQ-2234: no way back of its own: Finish later is in the setup's command bar (the head).
      <div className="split-pane__working">
        <SourceSetupStepper
          // One source's setup opened from another's starts afresh.
          key={selectedSource.id}
          sourceId={selectedSource.id}
          outcomes={selectedSource.setupOutcomes}
          open
          step={setup.step}
          onConnect={() => {
            setSetup(null);
            handleEdit(selectedSource);
          }}
          onOpen={(step) => setSetup({ sourceId: selectedSource.id, step })}
          onClose={() => setSetup(null)}
          onRelated={(count) => {
            notifySuccess(t("yourData.relationshipsCreated", { count }));
            setSetup(null);
          }}
        />
      </div>
    ) : discoverSourceId && discoverSourceType ? (
      <PanelWorking
        back={t("sourcesPage.backToSource")}
        onBack={() => {
          setDiscoverSourceId(null);
          setDiscoverSourceType(null);
        }}
        testId="sources-working-back"
      >
        <SchemaDiscovery
          sourceId={discoverSourceId}
          sourceType={discoverSourceType}
          onClose={() => {
            setDiscoverSourceId(null);
            setDiscoverSourceType(null);
          }}
          onRegistered={load}
        />
      </PanelWorking>
    ) : mappingSourceId && mappingSourceType ? (
      <PanelWorking
        back={t("sourcesPage.backToSource")}
        onBack={() => {
          setMappingSourceId(null);
          setMappingSourceType(null);
        }}
        testId="sources-working-back"
      >
        <TableMappingBuilder
          sourceType={mappingSourceType}
          onCancel={() => {
            setMappingSourceId(null);
            setMappingSourceType(null);
          }}
          onSave={(_mapping: TableMapping) => {
            setMappingSourceId(null);
            setMappingSourceType(null);
            load();
          }}
        />
      </PanelWorking>
    ) : null;
  const panelBody: React.ReactNode =
    working ??
    (showForm && !editingSourceId ? (
      <PanelBody>
        <FormLayout
          component="form"
          id="sources-new-form"
          data-tour="sources-form"
          className="form-card"
          onSubmit={
            form.type === "dbt"
              ? handleDbtRegister
              : carrierOf(form.type) === "openapi"
                ? handleOpenapiRegister
                : form.type === "grpc"
                  ? handleGrpcRegister
                  : carrierOf(form.type) === "graphql"
                    ? handleGraphqlRegister
                    : // REQ-1780/1783: kaggle registers per-file through KaggleFormSection's own
                      // "Add Dataset" button (each file needs its own createSource+registerTable
                      // call, not one createSource for a single "kaggle" type — which does not
                      // exist as a SourceType) — the outer submit has nothing of its own to do.
                      form.type === "kaggle"
                      ? (e: React.FormEvent) => e.preventDefault()
                      : handleCreate
          }
        >
          <FormIdentifiers>
            <FormField size="medium">
              <TextInput
                label={t("sourcesPage.idLabel")}
                required
                value={form.id}
                onChange={(e) => setForm({ ...form, id: e.currentTarget.value })}
                placeholder={t("sourcesPage.idPlaceholder")}
                data-testid="sources-id-input"
              />
            </FormField>
            <FormField size="long">
              <label>
                {t("sourcesPage.typeLabel")}
                <select
                  className="form-select"
                  data-tour="sources-type"
                  data-testid="sources-type-select"
                  value={form.type}
                  onChange={(e) => handleTypeChange(e.target.value)}
                  // REQ-1938: clicking the field, or opening it from the keyboard, shows the picker
                  // dialog instead of the long native list. The select still holds the value, so
                  // setting it programmatically (selectOption) works unchanged.
                  onMouseDown={(e) => {
                    e.preventDefault();
                    setTypePickerOpen(true);
                  }}
                  // A click that was not preceded by a mouse press (the guided tour's) opens it too.
                  onClick={() => setTypePickerOpen(true)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " " || (e.altKey && e.key === "ArrowDown")) {
                      e.preventDefault();
                      setTypePickerOpen(true);
                    }
                  }}
                >
                  {typeSelectData().map((group) => (
                    <optgroup
                      key={group.group}
                      label={t(`sourceTypePicker.categories.${group.group}`)}
                    >
                      {group.items.map((item) => (
                        <option key={item.value} value={item.value} disabled={item.disabled}>
                          {item.label}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </label>
            </FormField>
          </FormIdentifiers>
          {duplicateOf?.credentialsLeft && (
            <FormField size="full">
              <Alert
                color="yellow"
                variant="light"
                py={4}
                px="sm"
                data-testid="sources-duplicate-note"
              >
                {t("sourcesPage.duplicateCredentialsNote", { source: duplicateOf.source })}
              </Alert>
            </FormField>
          )}
          <SourceTypePicker
            opened={typePickerOpen}
            onClose={() => setTypePickerOpen(false)}
            groups={typeSelectData()}
            value={form.type}
            onPick={handleTypeChange}
          />
          {/* Only what a source needs in order to exist; the rest is set in the edit form the
            new source opens in. */}
          <SourceFormFields {...sourceFormFieldsProps} essential />
          {/* The same two actions, in the same place and order, as the edit form below: Save first,
            Cancel beside it, at the start of the row and as wide as their labels. A Kaggle source
            is created by its own section's button, so it gets Cancel alone. */}
          <FormFooter
            panel
            submit={form.type !== "kaggle"}
            form="sources-new-form"
            saving={submitting}
            onCancel={handleCancelForm}
            saveProps={{ "data-testid": "sources-submit" }}
            cancelProps={{ "data-testid": "sources-cancel" }}
          />
        </FormLayout>
      </PanelBody>
    ) : selectedSource ? (
      ((s: Source) => {
        const shown = shownSourceSections(s.type, formSections);
        // A section the source's kind does not have is not in view; its first is.
        const inView: SourceSection = shown.includes(section) ? section : "overview";
        const sectioned = (node: ReactNode) => (
          <FormSections active={inView} fallback="overview" onSections={noteFormSections}>
            {node}
          </FormSections>
        );
        return (
          <PanelBody>
            {/* While the form is open the panel's head is the form's: its Save and Cancel. */}
            {editingSourceId !== s.id && sourceActions(s)}
            {/* REQ-2234: no setup strip for a source whose tables Provisa itself produces. */}
            {editingSourceId !== s.id && hasSetupFlow(s.type) && (
              <PanelStrip>
                <SourceSetupStepper
                  sourceId={s.id}
                  outcomes={s.setupOutcomes}
                  open={false}
                  step={null}
                  // eslint-disable-next-line react-hooks/refs -- called on a press, as Edit is: the seed's generation ref is read then, never while rendering
                  onConnect={() => handleEdit(s)}
                  onOpen={(step) => setSetup({ sourceId: s.id, step })}
                  onClose={() => setSetup(null)}
                  onRelated={(count) =>
                    notifySuccess(t("yourData.relationshipsCreated", { count }))
                  }
                />
              </PanelStrip>
            )}
            {editingSourceId !== s.id && holdsLog(s.type) && !s.isSystem && (
              <HeldLogOffer key={s.id} sourceId={s.id} onAttached={load} />
            )}
            {/* REQ-2366: a panel with one section fits as it is, without tabs. */}
            {shown.length > 1 && (
              <PanelStrip>
                <SourceSectionTabs value={inView} shown={shown} onChange={setSection} />
              </PanelStrip>
            )}
            {inView === "tables" && <SourceTablesList sourceId={s.id} tables={registeredTables} />}
            {inView === "operations" && <SourceOperations sourceId={s.id} type={s.type} />}
            {editingSourceId === s.id ? (
              sectioned(sourceForm)
            ) : (
              <SourceDetailPanel
                s={s}
                fields={
                  readSeeded === s.id ? (
                    <FormRead
                      testId="source-read"
                      derived={
                        inView === "load"
                          ? [
                              {
                                label: t("sourceDetailPanel.field.effectiveTtl"),
                                value: getEffectiveTtl(s),
                              },
                            ]
                          : []
                      }
                    >
                      {sectioned(sourceForm)}
                    </FormRead>
                  ) : null
                }
                onEdit={() => handleEdit(s)}
                onDuplicate={() => handleDuplicate(s)}
                onNavigate={() => navigate(`/tables?source=${encodeURIComponent(s.id)}`)}
                // REQ-2198: resolves once the list is read again without the source; the
                // panel's Delete closes the panel and says why a failed one did not go through.
                onWithdraw={() => withdrawSource(s.id)}
                onPutBack={(region) => putBackSource(s.id, region)}
                putBackRegions={putBackRegions}
                onDelete={async () => {
                  const result = await deleteSource(s.id);
                  if (refusal.refused(result, s.id)) return false;
                  if (!result.success) throw new Error(serverMessage(result, result.message));
                  await refetchSources();
                }}
              />
            )}
          </PanelBody>
        );
      })(selectedSource)
    ) : null);
  const panelIsReadOnly = working === null && !showForm && editingSourceId === null;
  const panelTitle =
    showForm && !editingSourceId
      ? t("sourcesPage.panelNewSource")
      : (selectedSource?.id ?? discoverSourceId ?? mappingSourceId ?? "");
  // What the panel is working on, dropped: its source's read is what is left.
  const endPanelWork = () => {
    setSetup(null);
    setDiscoverSourceId(null);
    setDiscoverSourceType(null);
    setMappingSourceId(null);
    setMappingSourceType(null);
    if (showForm || editingSourceId) handleCancelForm();
  };
  const closePanel = () => {
    endPanelWork();
    updateExpanded(null);
  };
  /** Another source's setup, opened from a link outside the panel: as a row, it asks first when
   *  what the panel holds would be lost. */
  const openSetupOf = (id: string) =>
    leave.guard(() => {
      endPanelWork();
      updateExpanded(id);
      setSetup({ sourceId: id, step: null });
    });

  return (
    <div className="page page-sticky-head">
      <div className="page-header">
        {/* With no page title, the region choice takes the header's left track, before the
            filter in the middle and the actions at the right. */}
        <RegionSelector
          regions={regions}
          connected={connected}
          value={regionSel}
          onChange={setRegionSel}
          hidden={regionHidden}
          error={regionError}
        />
        {/* REQ-2277 (amended 2026-12-22): the status pills on the filter's line. */}
        <FilterLine
          filter={
            <FilterInput
              value={sourceSearch}
              onChange={updateSearch}
              placeholder={t("sourcesPage.filterPlaceholder")}
            />
          }
          counts={
            <CountStrip
              items={countedSources}
              status={{
                of: sourceStatusOf,
                values: [
                  { value: "active", label: t("sourcesPage.active") },
                  { value: "withdrawn", label: t("sourcesPage.withdrawn"), color: "gray" },
                ],
                active: sourceStatus,
                onSelect: setSourceStatus,
              }}
              testId="sources-counts"
            />
          }
        />
        <PageActions>
          {/* Not shown while its form is open: the panel has its own close. */}
          {!editingSourceId && !showForm && (
            <PageCommand description={t("pageCommands.addSource")} docs="sources/">
              <CreateButton
                label={t("sourcesPage.addSource")}
                data-tour="sources-add"
                data-testid="sources-add-toggle"
                onClick={() => setAddPickerOpen(true)}
              />
            </PageCommand>
          )}
        </PageActions>
        {/* The add's type picker, a modal: no command of the row. Closed without a choice, it
            opens nothing. */}
        <SourceTypePicker
          opened={addPickerOpen}
          onClose={() => setAddPickerOpen(false)}
          groups={typeSelectData()}
          value={form.type}
          onPick={openEmptyForm}
        />
      </div>

      {error && (
        <Alert color="red" mb="md" data-testid="sources-error">
          {error}
        </Alert>
      )}
      {refreshError && (
        <Alert color="red" mb="md" data-testid="sources-refresh-error">
          {t("sourcesPage.schemaRefreshFailed", { message: refreshError })}
        </Alert>
      )}
      <KeptTablesNotice kept={keptTables} onClose={() => setKeptTables([])} />
      <DbtWarehousesNotice
        created={dbtWarehouses}
        onOpen={openSetupOf}
        onClose={() => setDbtWarehouses(null)}
      />

      <SplitPane
        outOfList={detail.outOfList}
        leave={leave}
        testId="sources-split"
        storageKey="provisa.sources.detailWidth"
        title={panelTitle}
        onClose={closePanel}
        // Escape closes a source that is only being looked at; it never drops what is being typed.
        closeOnEscape={panelIsReadOnly}
        labels={{
          panel: t("sourcesPage.detailPanel"),
          resize: t("sourcesPage.resizeDetail"),
          expand: t("sourcesPage.expandDetail"),
          restore: t("sourcesPage.restoreDetail"),
          close: t("sourcesPage.closeDetail"),
          backToList: t("sourcesPage.backToList"),
        }}
        list={
          <>
            {/* REQ-1587: the page owns the vertical scroll, so the table's own scroller is the plain
                horizontal one — a Table.ScrollContainer would become the scrollport the header sticks to
                and, growing to its content, would never scroll vertically. */}
            <ListBulkBar
              selection={selection}
              nameOf={(id) => id}
              onDelete={async (ids) => {
                const result = await deleteSources(ids);
                await refetchSources();
                return result;
              }}
              testId="sources-bulk"
            />
            <ListTable minWidth={860} testId="sources-list" selection={selection}>
              <ListHead
                sortGroup={sortGroup}
                columns={[
                  { col: "id" },
                  { col: "type" },
                  { col: "host" },
                  // The columns of settings give way, first to last, when the detail panel
                  // leaves the list too little room.
                  { col: "port", hide: 3 },
                  { col: "database" },
                  ...(hasRegions ? [{ col: "region", hide: 4 }] : []),
                  { col: "naming", hide: 1 },
                  { col: "cache", hide: 2 },
                  { label: t("sourcesPage.colEffectiveTtl"), hide: 5 },
                ]}
              />
              <Table.Tbody>
                {(() => {
                  if (regionSources.length === 0) {
                    // A list a filter emptied says so, never that there are no sources.
                    return (
                      <ListEmpty colSpan={hasRegions ? 9 : 8} testId="sources-empty">
                        {listableSources.length === 0
                          ? t("sourcesPage.empty")
                          : t("sourcesPage.noMatch")}
                      </ListEmpty>
                    );
                  }
                  return (
                    <ListItems
                      state={sortGroup}
                      colSpan={hasRegions ? 9 : 8}
                      rowKey={(s) => s.id}
                      render={(s) => {
                        const isExpanded = expanded === s.id;
                        const isEditing = editingSourceId === s.id;
                        return (
                          <React.Fragment key={s.id}>
                            <ListRow
                              itemKey={s.id}
                              testId={`sources-row-${s.id}`}
                              // The row whose detail the right-hand panel is showing.
                              selected={isExpanded}
                              onClick={() => {
                                updateExpanded(isExpanded ? null : s.id);
                                if (isEditing && isExpanded) {
                                  setEditingSourceId(null);
                                  handleCancelForm();
                                }
                              }}
                            >
                              <Table.Td>
                                {/* As on Tables: the tag chips follow the identifier, the edit-tags control follows the chips. */}
                                <Group gap="0.35rem">
                                  {s.id}
                                  {/* REQ-1921: out of production until put back. */}
                                  {s.withdrawn && (
                                    <Badge
                                      size="xs"
                                      variant="outline"
                                      color="gray"
                                      title={t("sourcesPage.withdrawnTitle")}
                                      data-testid={`sources-withdrawn-${s.id}`}
                                    >
                                      {t("sourcesPage.withdrawn")}
                                    </Badge>
                                  )}
                                  <TagControl objectType="source" sourceId={s.id} />
                                </Group>
                              </Table.Td>
                              <Table.Td>{sourceTypeLabel(s.type, s.federationHintsJson)}</Table.Td>
                              <Table.Td>{s.host}</Table.Td>
                              <Table.Td>{s.port || "—"}</Table.Td>
                              <Table.Td>{s.database || "—"}</Table.Td>
                              {hasRegions && (
                                <Table.Td c="dimmed" fz="0.85rem">
                                  {s.region ?? t("regionSelector.noRegion")}
                                </Table.Td>
                              )}
                              <Table.Td c="dimmed" fz="0.85rem">
                                {s.gqlNamingConvention || t("sourcesPage.naOrInherit")}
                              </Table.Td>
                              <Table.Td c="dimmed" fz="0.85rem">
                                {s.cacheEnabled
                                  ? t("sourcesPage.cacheOn")
                                  : t("sourcesPage.cacheOff")}
                              </Table.Td>
                              <Table.Td c="dimmed" fz="0.85rem">
                                {getEffectiveTtl(s)}
                              </Table.Td>
                            </ListRow>
                          </React.Fragment>
                        );
                      }}
                    />
                  );
                })()}
              </Table.Tbody>
            </ListTable>

            <ListPager state={sortGroup} />
          </>
        }
      >
        {panelBody}
      </SplitPane>
      {refusal.dialog}
    </div>
  );
}
