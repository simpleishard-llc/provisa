// Copyright (c) 2026 Kenneth Stott
// Canary: 5f8a2d14-7b3c-4e9f-a0d1-6c4e8b2f7a31
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2234: Register Table holds Source, Domain, Schema when the source has more than one, and
// Tables: the standard multi-select, which takes one table or many, each registered with its
// defaults in one action. Every other setting of a table is edited in its detail panel once it
// is registered. A table that needs input is registered on its own from its option in the list,
// as a draft opened in the panel's edit form.
//
// A source whose table is authored rather than listed (a checker's contract, a query API's or a
// native query's text, a profiler's result relation) and a dbt source's public models still take
// their own fields here: nothing in the table panel authors them yet.

import type { MaskEntry } from "../../lib/masks";
import { PanelBody } from "../../components/list/PanelBody";
import { NEVER_EXPIRES, cacheTtlHint } from "../../components/form/cacheTtl";
import { useState, useEffect, useCallback, useRef } from "react";
import { ProfilerRowRulesField } from "./ProfilerRowRulesField";
import { QueryTableFields } from "./QueryTableFields";
import { WikidataRegisterForm } from "./WikidataRegisterForm";
import { sparqlColumnsNow, useSparqlColumns } from "./useSparqlColumns";
import { sourceBrand } from "../sources/sourceHelpers";
import { WIKIDATA } from "../sources/wikidata";
import { isPipelineArgument, NATIVE_QUERY_MODES, previewedColumns } from "./queryTables";
import { useSuggestColumnAliases } from "../../hooks/useNameSuggestions";
import { QDRANT, QDRANT_SCHEMA, searchQueryArgument } from "../sources/qdrant";
import { QdrantVectorsNote } from "./QdrantVectorsNote";
import { RegisterColumnsField } from "./RegisterColumnsField";
import { RegisterDescriptionField } from "./RegisterDescriptionField";
import { registrationOf } from "./registrationDefaults";
import { useManyTables } from "./useManyTables";
import { useCombineFiles } from "./useCombineFiles";
import { CombineFilesSection } from "./CombineFilesSection";
import { isFilesSourceType } from "./tableSectionFields";
import { tableChoices } from "./tableChoices";
import type { TableRegistrationOutcome } from "../../hooks/useTableQueries";
import { DQ_PLACEHOLDER_COLUMN, registeredColumns } from "./registrationColumns";
import { useTranslation } from "react-i18next";
import {
  Button,
  Input,
  Loader,
  NumberInput,
  SegmentedControl,
  Text,
  TextInput,
} from "@mantine/core";
import { Select } from "../../components/Select";
import { domainToSqlName, toSnakeCase } from "../../naming";
import { useAvailableSchemas, useAvailableTables } from "../../hooks/useAdminQueries";
import {
  useDescribeUnregistered,
  type UnregisteredTable,
} from "../../hooks/useDescribeUnregistered";
import { RegionSelect } from "../../components/admin/RegionSelect";
import { MultiSelect } from "../../components/MultiSelect";
import { useRegionChoice, useRegionChoices } from "../../hooks/useRegionQueries";
import { useQueryPreview } from "../../hooks/useQueryPreview";
import { fetchIrTypes } from "../../api/admin";
import {
  fetchProfilerCatalog,
  type ProfilerCatalogEntry,
  type ProfilerRowRule,
} from "../../api/profiler";
import { DQ_CHECKERS } from "../../types/admin";
import type { Registration } from "./draftTable";
import type { RegisteredTable, Source } from "../../types/admin";
import type { Role } from "../../types/auth";
import type { ColumnForm } from "./types";
import { CDC_TYPES } from "./constants";
import { IR_TYPES_FALLBACK } from "../../irTypes";
import { isWatermarkEligible } from "./helpers";
import { CheckerFields } from "./CheckerFields";
import {
  FieldGroup,
  FormChecks,
  FormField,
  FormFooter,
  FormIdentifiers,
  FormLayout,
  RequiredMark,
} from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { useSourceTablesLand } from "../sources/sourceKind";
import { ttlSignalMissingCacheTtl } from "../sources/loadManagement";
import { usePanelDirty } from "../../components/list/panelLeave";
import { ProseColumnsField } from "./ProseColumnsField";
import { ProfilerResultSelect } from "./ProfilerResultSelect";
import { SourceAndDomainFields } from "./SourceAndDomainFields";
import { requiredParametersOf } from "./lookups";
import { DiscoverColumnsField } from "./DiscoverColumnsField";
import { assignableDomainIds } from "../../lib/internalDomains";
import { DbtPublicProducts } from "./DbtPublicProducts";
import {
  confirmable,
  messageOf,
  registerDbtProducts,
  type DbtProductsPreview,
} from "./dbtProducts";

// REQ-1443: a checker's scans append to a relation in the org's control-plane schema, which the
// server stamps on registration (as for a profiler's results); the form carries this placeholder.
const DQ_RESULTS_SCHEMA = "default";
// REQ-1934: a profiler's result relations live in the org's control-plane schema, which the server
// stamps on registration (as for ingest); the form carries this placeholder until then.
const PROFILER_RESULTS_SCHEMA = "default";
// REQ-1670/REQ-1683: a query-API source lists one schema, named after its type.
const QUERY_API_TYPES = ["neo4j", "sparql"] as const;

interface RegisterTableFormProps {
  sources: Source[];
  domainHints: string[];
  domainAccess: string[];
  checkedDomains: Set<string>;
  domainsEnabled: boolean;
  tables: RegisteredTable[];
  roles: Role[];
  suggestTableAlias: (tableName: string, domainId: string, sourceId: string) => Promise<string>;
  /**
   * REQ-2109 (settled): a table that is registered on its own is handed over as it will be
   * registered; every setting of it follows in the same sections as its editor, and Save there
   * registers it.
   */
  onContinue: (registration: Registration) => void;
  /** Closes the form without registering anything. Absent in source setup (REQ-2234): its
   * command bar has Finish later, not Cancel, so the form offers no Cancel there. */
  onCancel?: () => void;
  /** REQ-2228: a dbt source's public models were registered and these draft products created. */
  onProductsRegistered: (productIds: string[]) => void;
  setError: (e: string | null) => void;
  /** What the page has to say of a registration that did not go through. */
  problem?: string | null;
  /** REQ-2234: the source the form opens with already chosen (a source just saved). */
  initialSourceId?: string;
  /** REQ-2234: every table that needs no input starts picked (a source just saved). */
  pickReady?: boolean;
  /** REQ-2234: the tables picked were registered in one action; what each one answered. */
  onRegisteredMany: (outcomes: TableRegistrationOutcome[]) => void;
}

export function RegisterTableForm({
  sources,
  domainHints,
  domainAccess,
  checkedDomains,
  domainsEnabled,
  tables,
  roles,
  suggestTableAlias,
  onContinue,
  onCancel,
  onProductsRegistered,
  setError,
  problem,
  initialSourceId = "",
  pickReady = false,
  onRegisteredMany,
}: RegisterTableFormProps) {
  const { t, i18n } = useTranslation();
  const [sourceId, setSourceId] = useState(initialSourceId);
  const [chosenDomain, setDomainId] = useState("");
  const [schemaName, setSchemaName] = useState("");
  // An authored table's name (a checker's results, a query's projection, a profiler's result).
  const [tableName, setTableName] = useState("");
  const [tableAlias, setTableAlias] = useState("");
  const [tableDescription, setTableDescription] = useState("");
  const [columns, setColumns] = useState<ColumnForm[]>([]);
  // REQ-2361: each previewed column's alias is the naming authority's suggestion.
  const suggestColumnAliases = useSuggestColumnAliases();
  const [watermarkColumn, setWatermarkColumn] = useState<string>("");
  // REQ-1907 (#208): the table's own Cache TTL, asked for when the table will be a replica and
  // its source states none -- without one the registration is refused. A checker's scan interval.
  const [cacheTtl, setCacheTtl] = useState<string>("");
  const [discover, setDiscover] = useState(false); // REQ-252: infer columns from the live source
  // REQ-1663: a data-quality checker source has no remote schema to pick from — its table's rows
  // are one contract's scan results. The form asks for the governed table to scan (through the
  // contract panel) and derives the rest: results table name, alias, description, columns.
  const [dqContract, setDqContract] = useState("");
  const [dqScanned, setDqScanned] = useState<{ schema: string; table: string } | null>(null);
  const [dqVisibleTo, setDqVisibleTo] = useState<string[]>([]);
  // REQ-1670: a neo4j source has no tables to list — its table IS a Cypher projection. The form
  // takes the Cypher, previews it (rows + inferred column types), and registers the named table.
  const [cypher, setCypher] = useState("");
  const [previewRows, setPreviewRows] = useState<Record<string, unknown>[]>([]);
  const [previewing, setPreviewing] = useState(false);
  const { preview: previewQuery } = useQueryPreview();
  // REQ-1980: a MongoDB table is a collection, or a pipeline with arguments run on each read.
  const [mongoMode, setMongoMode] = useState<"collection" | "pipeline">("collection");
  const [samples, setSamples] = useState<Record<string, string>>({});

  // REQ-1921: a new table starts in its source's region, else the region the operator is
  // connected to; the operator may change it or choose No region. No regions: no field, and the
  // table is registered with none.
  const regionChoices = useRegionChoices();
  const sourceRegion = sources.find((s) => s.id === sourceId)?.region ?? null;
  const [region, setRegion] = useRegionChoice(sourceRegion ?? regionChoices.connected, sourceId);
  const regionInput = regionChoices.regions.length > 0 ? { region } : {};

  const sourceType = sources.find((s) => s.id === sourceId)?.type?.toLowerCase() ?? "";
  const isChecker = (DQ_CHECKERS as readonly string[]).includes(sourceType);
  // REQ-2228: a dbt source registers its tables, or all its public models with enforced
  // contracts at once as draft data products.
  const [dbtMode, setDbtMode] = useState<"tables" | "products">("tables");
  const productsMode = sourceType === "dbt" && dbtMode === "products";
  const [previewed, setPreviewed] = useState<{
    sourceId: string;
    preview: DbtProductsPreview;
  } | null>(null);
  const productsPreview = previewed?.sourceId === sourceId ? previewed.preview : null;
  const onPreview = useCallback(
    (of: string, preview: DbtProductsPreview) => setPreviewed({ sourceId: of, preview }),
    [],
  );
  const [registeringProducts, setRegisteringProducts] = useState(false);
  const chosenSource = sources.find((s) => s.id === sourceId);
  // The server says whether a table of this source is served from a replica under the engine
  // bound here; then a ttl signal with no Cache TTL on the source needs one on the table.
  const needsCacheTtl =
    useSourceTablesLand(sourceType, sourceId) === true &&
    chosenSource !== undefined &&
    ttlSignalMissingCacheTtl(chosenSource.changeSignal, chosenSource.cacheTtl, true);
  // REQ-1934: a Data Profiler source's tables are the result relations it produces per member;
  // its catalog lists them, so the source is never introspected.
  const isProfiler = sourceType === "data_profiler";
  const [profilerCatalog, setProfilerCatalog] = useState<ProfilerCatalogEntry[] | null>(null);
  // The row rules the picked result table is registered with, prefilled from the profiled table's
  // rules and editable here; saved after the table, as the table's own rules.
  const [profilerRowRules, setProfilerRowRules] = useState<ProfilerRowRule[]>([]);
  const isSparql = sourceType === "sparql";
  // REQ-1923: a Wikidata source's tables are chosen: starter tables, and a table of a class or a
  // hand-written query, registered together (WikidataRegisterForm).
  const isWikidata = isSparql && sourceBrand(chosenSource?.federationHintsJson) === WIKIDATA;
  // REQ-1923 (amended 2026-11-20): a SPARQL table's columns are its query's SELECT variables,
  // every binding text; registration never waits on a preview.
  const sparqlColumns = useSparqlColumns(isSparql && !isWikidata ? cypher : "");
  const [previewProblem, setPreviewProblem] = useState<string | null>(null);
  useEffect(() => {
    if (sparqlColumns.state !== "read") return;
    const roleIds = roles.map((r) => r.id);
    let live = true;
    // The columns follow the query's SELECT once it is read, with the server's alias suggestions.
    previewedColumns(
      sparqlColumns.columns.map((c) => ({ name: c.name, dataType: c.data_type })),
      roleIds,
      suggestColumnAliases,
    )
      .then((cols) => live && setColumns(cols))
      .catch((e: unknown) => live && setPreviewProblem(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [sparqlColumns, roles, suggestColumnAliases]);
  // REQ-1670/REQ-1683: a query-API source has no tables to list — its table IS a query projection.
  // REQ-1980/REQ-1982: a document source's table is a collection or container, or a native query.
  // REQ-1983: a Qdrant table is a collection, or a search. REQ-2017: an Elasticsearch table is an
  // index, or a native search.
  const isNativeQuerySource =
    sourceType === "mongodb" ||
    sourceType === "cosmosdb" ||
    sourceType === QDRANT ||
    sourceType === "elasticsearch";
  const isPipeline = isNativeQuerySource && mongoMode === "pipeline";
  const isQueryApi = (QUERY_API_TYPES as readonly string[]).includes(sourceType) || isPipeline;
  const pipelineArgs = columns.filter(isPipelineArgument);
  // A table authored here rather than picked from the source's list.
  const authored = isChecker || isQueryApi || isProfiler;
  // REQ-2234: a source whose tables are listed has them picked in the Tables field.
  const listsTables = sourceId !== "" && !authored && !productsMode;
  // The domains the caller may register in. With one, it is the domain and is not asked.
  const offeredDomains = assignableDomainIds(domainHints).filter(
    (d) => domainAccess.includes("*") || domainAccess.includes(d),
  );
  const domainAsked = domainsEnabled && (authored || offeredDomains.length !== 1);
  const domainId =
    chosenDomain ||
    (domainsEnabled && !authored && offeredDomains.length === 1 ? offeredDomains[0] : "");
  // REQ-1531: a registration names its domain; with domains in use, the Domain field asked is
  // required (useRequiredFields below). In single-domain mode the server places it in the one domain.
  // Leaving the panel once something is chosen asks first (the panel's one mechanism).
  usePanelDirty(Boolean(sourceId || schemaName || tableName), tableName || schemaName || sourceId);

  // REQ-846/REQ-1426: the canonical IR type vocabulary a steward picks from, for an authored
  // table's columns; from the backend (provisa/core/ir_types.py) with a static fallback.
  const [irTypes, setIrTypes] = useState<string[]>(IR_TYPES_FALLBACK);
  useEffect(() => {
    fetchIrTypes()
      .then((types) => {
        if (types.length > 0) setIrTypes(types);
      })
      .catch(() => setIrTypes(IR_TYPES_FALLBACK));
  }, []);

  // An authored table's source is never introspected: the schema/table lookups are not made.
  const { schemas: availableSchemas, loading: loadingSchemas } = useAvailableSchemas(
    listsTables ? sourceId : null,
  );
  // REQ-2234: the Schema field is absent, not disabled, when the source has one schema. The schema
  // a listed table is registered under is then that one schema, read from the list itself: a
  // copy of it kept in state (set by an effect once the list answered) could be empty while the
  // form showed it, and the registration was refused as having no schema.
  const oneSchema = availableSchemas.length === 1;
  const listedSchema = oneSchema ? availableSchemas[0] : schemaName;
  const {
    tables: availableTables,
    loading: loadingTables,
    starting: startingTables,
    startingTimedOut: startingTablesTimedOut,
    error: tablesRefusal,
  } = useAvailableTables(listsTables && listedSchema ? sourceId : null, listedSchema || null);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- form cascade reset: dependent fields cleared when source selection changes
    setSchemaName("");
    setTableName("");
    setTableDescription("");
    setColumns([]);
    setDqContract("");
    setDqScanned(null);
    setCypher("");
    setPreviewRows([]);
  }, [sourceId]);
  // A checker's results are seen by every role until the operator narrows them. The roles may
  // arrive after the source is chosen (a form opened on a source, REQ-2234): only this follows
  // them, so the schema picked meanwhile is kept.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the default grant follows the roles as they load
    setDqVisibleTo(roles.map((r) => r.id));
  }, [sourceId, roles]);

  // REQ-1663: declared after the cascade reset so it lands on the same commit and wins — the schema
  // is fixed for a checker table, not picked.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the results schema is a constant of the checker registration, set once the source is known to be a checker
    if (isChecker) setSchemaName(DQ_RESULTS_SCHEMA);
    if (isProfiler) setSchemaName(PROFILER_RESULTS_SCHEMA);
    // REQ-1670: a neo4j table registers under the source's one schema, "neo4j"; a pipeline table
    // (REQ-1980) under its source's database.
    // A Qdrant search under its source's one schema (REQ-1983).
    if (isQueryApi)
      setSchemaName(
        isPipeline
          ? sourceType === QDRANT || sourceType === "elasticsearch"
            ? QDRANT_SCHEMA // the source's one schema, "default"
            : (chosenSource?.database ?? "")
          : sourceType,
      );
  }, [isChecker, isQueryApi, isPipeline, isProfiler, sourceType, sourceId, chosenSource?.database]);

  useEffect(() => {
    if (!isProfiler || !sourceId) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- cleared before the source's catalog loads
    setProfilerCatalog(null);
    fetchProfilerCatalog(sourceId)
      .then(setProfilerCatalog)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [isProfiler, sourceId, setError]);

  // An authored table's alias follows its name.
  useEffect(() => {
    if (!authored || !tableName || !domainId || !sourceId) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- cascade reset: alias cleared when table/domain/source deselected
      setTableAlias("");
      return;
    }
    // REQ-1663: a results table's semantic name says what it is — the scanned table's quality —
    // as the shipped demo names it (pets → pets_quality).
    if (isChecker && dqScanned !== null) {
      setTableAlias(`${dqScanned.table}_quality`);
      return;
    }
    suggestTableAlias(tableName, domainId, sourceId).then(setTableAlias);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- suggestTableAlias is a stable hook callback; re-run only when the table selection changes
  }, [authored, tableName, domainId, sourceId, isChecker, dqScanned]);

  // REQ-1663: the contract names what it scans; the results table is named after it. A change of
  // scanned table re-derives the name and description, which stay editable afterwards.
  // Every contract edit (a rule added, an arg changed) re-parses and reports the dataset again;
  // only a CHANGE of dataset re-derives, so a name the operator typed over the default survives
  // authoring the rules.
  const lastDqDataset = useRef<string | null>(null);
  const onDqDatasetChange = useCallback((dataset: string | null) => {
    if (dataset === lastDqDataset.current) return;
    lastDqDataset.current = dataset;
    if (dataset === null) {
      setDqScanned(null);
      return;
    }
    const [, schema, table] = dataset.split("/");
    setDqScanned({ schema, table });
    setTableName(`${table}_quality`);
    // REQ-2132: a checker's description is its quality claim, why the check exists -- the
    // registrant's to state, so nothing generic is put there for them.
  }, []);

  useEffect(() => {
    if (!isProfiler) return;
    // REQ-1934: the result relation's fields, granted like any table's columns; the server fixes
    // their types and the watermark.
    const picked = profilerCatalog
      ?.flatMap((entry) => entry.tables)
      .find((tb) => tb.tableName === tableName);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the picked result relation's rules and fields seed the form
    setProfilerRowRules(picked?.rowRules ?? []);
    setColumns(
      (picked?.columns ?? []).map((c) => ({
        name: c.name,
        visibleTo: c.visibleTo,
        masks: c.masks,
        alias: "",
        description: c.description,
        selected: true,
        nativeFilterType: null,
        dataType: c.dataType,
        isPrimaryKey: false,
        scope: "domain",
        path: null,
      })),
    );
  }, [isProfiler, tableName, profilerCatalog]);

  // REQ-1670: run the Cypher (LIMIT 5); the columns and their types come from what it returns.
  const handleNeo4jPreview = async () => {
    setError(null);
    setPreviewProblem(null);
    if (!sourceId || !cypher.trim()) {
      setError(
        t(isSparql ? "registerTableForm.errorSparqlQuery" : "registerTableForm.errorNeo4jCypher"),
      );
      return;
    }
    setPreviewing(true);
    try {
      const res = await previewQuery({
        sourceType: isPipeline
          ? (sourceType as "mongodb" | "cosmosdb" | "qdrant" | "elasticsearch")
          : isSparql
            ? "sparql"
            : "neo4j",
        sourceId,
        query: cypher.trim(),
        ...(isPipeline && {
          arguments: pipelineArgs.map((a) => {
            const name = a.name.replace(/^_nf_/, "");
            return { name, dataType: a.dataType, value: samples[name] || null };
          }),
        }),
      });
      if (isSparql) {
        // A SPARQL table's columns are its SELECT's: the preview only shows rows, or why none.
        setPreviewRows(res.error ? [] : res.rows);
        if (res.error)
          setPreviewProblem(t("registerTableForm.previewFailed", { error: res.error }));
        else if (res.rows.length === 0) setPreviewProblem(t("registerTableForm.previewNoRows"));
        return;
      }
      if (res.error) {
        setError(res.error);
        setPreviewRows([]);
        setColumns(pipelineArgs); // a pipeline's arguments are kept
        return;
      }
      if (res.columns.length === 0) {
        setError(t("registerTableForm.neo4jPreviewNoRows"));
        setPreviewRows([]);
        setColumns(pipelineArgs); // a pipeline's arguments are kept
        return;
      }
      const roleIds = roles.map((r) => r.id);
      try {
        // The rows and the columns they type are shown together, once the server suggested the
        // columns' aliases.
        const previewed = await previewedColumns(res.columns, roleIds, suggestColumnAliases);
        setPreviewRows(res.rows);
        setColumns([...pipelineArgs, ...previewed]);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    } finally {
      setPreviewing(false);
    }
  };

  // The table the AI describe writes for, once the form names it and its domain (REQ-2357: the
  // domain must be one of those selected): what it will register.
  const { describeTable, describeColumn } = useDescribeUnregistered();
  const unregistered: UnregisteredTable | undefined =
    sourceId && schemaName && tableName && (domainId || !domainAsked)
      ? {
          sourceId,
          domainId,
          schemaName,
          tableName,
          columns: columns.filter((c) => c.selected && !isPipelineArgument(c)).map((c) => c.name),
        }
      : undefined;

  const [refusedColumn, setRefusedColumn] = useState<{ column: string } | null>(null);
  const updateCol = (
    i: number,
    key: keyof ColumnForm,
    value: string | boolean | string[] | MaskEntry[],
  ) => {
    const next = [...columns];
    // REQ-2171: a subtype describes the type it came with; a new type has none.
    next[i] = { ...next[i], [key]: value, ...(key === "dataType" ? { subtype: null } : {}) };
    setColumns(next);
  };

  // An authored table (a query API's, a native query's, a profiler's result) goes on to its
  // settings in the table editor.
  const handleSubmit = async () => {
    setError(null);
    // REQ-1968 (amended 2026-11-22): each required field left empty is marked where it is.
    if (!required.validate()) return;
    if (isChecker) {
      submitChecker();
      return;
    }
    // The schema of an authored table is set by the form, not asked (REQ-1663, REQ-1670).
    if (!schemaName) {
      setError(t("registerTableForm.errorRequiredFields"));
      return;
    }
    // REQ-1923 (amended 2026-11-20): a SPARQL table's columns are read from its query's SELECT,
    // never from a preview -- read now when the query changed since they were last read.
    let formColumns = columns;
    if (isSparql && cypher.trim()) {
      try {
        const roleIds = roles.map((r) => r.id);
        formColumns = await previewedColumns(
          (await sparqlColumnsNow(cypher, sparqlColumns)).map((c) => ({
            name: c.name,
            dataType: c.data_type,
          })),
          roleIds,
          suggestColumnAliases,
        );
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
        return;
      }
    }
    // REQ-1983: a Qdrant search's query is the one argument Qdrant requires.
    const searchQuery =
      isPipeline && sourceType === QDRANT ? searchQueryArgument(cypher.trim()) : null;
    const selectedCols = registeredColumns(formColumns, searchQuery);
    if (isQueryApi) {
      if (!cypher.trim()) {
        setError(
          t(isSparql ? "registerTableForm.errorSparqlQuery" : "registerTableForm.errorNeo4jCypher"),
        );
        return;
      }
      if (!isSparql && columns.filter((c) => !isPipelineArgument(c)).length === 0) {
        // Named in the query language of the source: Cypher, or a native query.
        setError(
          t(
            sourceType === "neo4j"
              ? "registerTableForm.errorNeo4jPreviewFirst"
              : "registerTableForm.errorQueryPreviewFirst",
          ),
        );
        return;
      }
    }
    // REQ-252: with discover on, columns are inferred from the live source, so none need be selected.
    if (!discover && selectedCols.length === 0) {
      setError(t("registerTableForm.errorNoColumnsSelected"));
      return;
    }
    // REQ-1426: a design is not complete until every column carries a data type.
    const untyped = selectedCols.filter((c) => !c.dataType).map((c) => c.name);
    if (untyped.length > 0) {
      setRefusedColumn({ column: untyped[0] });
      setError(t("registerTableForm.errorUntypedColumns", { columns: untyped.join(", ") }));
      return;
    }
    onContinue({
      ...registrationOf({
        sourceId,
        domainId,
        regionInput,
        schemaName,
        tableName,
        alias: tableAlias,
        description: tableDescription,
        watermarkColumn: isQueryApi ? "" : watermarkColumn,
        columns: selectedCols,
        uniqueConstraints: [],
        pagingKind: null,
        pagination: null,
        pagingCeilingRows: null,
        extra: {
          cacheTtl: needsCacheTtl && cacheTtl.trim() !== "" ? Number(cacheTtl) : undefined,
          discover: isQueryApi ? false : discover, // REQ-252
          queryTemplate: isQueryApi ? cypher.trim() : undefined, // REQ-1670/REQ-1683
        },
      }),
      rowRules: isProfiler ? profilerRowRules : [],
    });
  };

  // REQ-1663: a checker registration is the contract plus a governance intent (visible_to); every
  // other input the server derives from the checker's fixed envelope (provisa.dq.registration).
  const submitChecker = () => {
    if (dqScanned === null || dqContract.trim() === "") {
      setError(t("registerTableForm.errorDqContract"));
      return;
    }
    if (dqVisibleTo.length === 0) {
      setError(t("registerTableForm.errorDqVisibleTo"));
      return;
    }
    // REQ-1443: the table scans every this many seconds; the server refuses it without one.
    if (!(Number(cacheTtl) >= 1)) {
      setError(t("registerTableForm.errorDqScanInterval"));
      return;
    }
    onContinue({
      input: {
        sourceId,
        domainId,
        ...regionInput,
        schemaName: domainId ? domainToSqlName(domainId) : schemaName,
        tableName,
        alias: tableAlias || undefined,
        description: tableDescription || undefined,
        watermarkColumn: null,
        discover: false,
        columns: [
          {
            ...DQ_PLACEHOLDER_COLUMN,
            visibleTo: dqVisibleTo,
            masks: [],
            scope: "domain",
          },
        ],
        uniqueConstraints: [],
        dqContract,
        cacheTtl: Number(cacheTtl),
      },
      pagination: null,
      pagingKind: null,
      pagingCeilingRows: null,
      rowRules: [],
    });
  };

  const isRegistered = (tbl: { name: string }) =>
    tables.some(
      (rt) => rt.sourceId === sourceId && toSnakeCase(rt.tableName) === toSnakeCase(tbl.name),
    );
  // REQ-1986: what each offered table needs to be read.
  const requiredOf = (tbl: { name: string }) =>
    requiredParametersOf(availableTables.find((a) => a.name === tbl.name) ?? {});
  const manyTables = useManyTables({
    sourceId,
    sourceType,
    domainId,
    domainsEnabled,
    schemaName: listedSchema,
    regionInput,
    roleIds: roles.map((r) => r.id),
    offered: listsTables ? availableTables : [],
    isRegistered,
    suggestTableAlias,
    needsCacheTtl,
    pickReady,
  });
  const choices = tableChoices({
    t,
    tables: availableTables,
    isRegistered,
    requiredOf,
    readings: manyTables.readings,
    needsCacheTtl: manyTables.needsCacheTtl,
    // A table that needs input is registered on its own, opened in edit to be given it.
    onRegisterOne: (name) => void manyTables.registerAsDraft(name, onContinue, setError),
    opening: manyTables.opening,
  });
  // REQ-788: on a files source, files picked or a glob typed may be combined into one table.
  const combine = useCombineFiles({
    sourceId,
    filesSource: listsTables && isFilesSourceType(sourceType),
    offered: availableTables.map((tbl) => tbl.name),
    picked: manyTables.ticked,
  });
  // A glob typed picks the listed tables of the files it matches.
  const { setTicked } = manyTables;
  const globTables =
    combine.typedGlob.trim() && combine.preview
      ? combine.preview.files.map((f) => f.table).join("\n")
      : null;
  useEffect(() => {
    if (globTables !== null) setTicked(globTables ? globTables.split("\n") : []);
  }, [globTables, setTicked]);
  const combinedOf = combine.combining
    ? { reference: combine.preview?.referenceTable ?? null }
    : undefined;
  const registerCombined = () => {
    if (!required.validate()) return;
    const outcome = combine.combined(t);
    if ("problem" in outcome) {
      setError(outcome.problem);
      return;
    }
    void manyTables.registerAll(domainId, onRegisteredMany, setError, outcome.combined);
  };
  // REQ-1968 (amended 2026-11-22): the fields the action needs, those on screen only, in screen
  // order. Each carries its marker from the start; none ever disables the action.
  const required = useRequiredFields<
    "source" | "domain" | "schema" | "tableName" | "combinedName" | "cacheTtl"
  >({
    source: sourceId,
    ...(domainAsked ? { domain: domainId } : {}),
    ...(listsTables && !oneSchema ? { schema: schemaName } : {}),
    // A Wikidata source's own form (WikidataRegisterForm) holds the fields beneath these.
    ...(!isWikidata && (isChecker || isQueryApi || isProfiler) ? { tableName } : {}),
    ...(combine.combining ? { combinedName: combine.name } : {}),
    ...(!isWikidata && authored && needsCacheTtl ? { cacheTtl } : {}),
  });
  const registerTicked = () => {
    if (!required.validate()) return;
    void manyTables.registerAll(domainId, onRegisteredMany, setError);
  };
  // A glob typed and its matches not yet answered: the field shows the loader while it checks.
  const globChecking =
    combine.typedGlob.trim() !== "" && (combine.checking || combine.preview === null);
  const globHint = !combine.typedGlob.trim()
    ? t("combineFiles.globHint")
    : combine.checking || combine.preview === null
      ? t("combineFiles.checking")
      : combine.preview.files.length === 0
        ? t("combineFiles.noMatch")
        : t("combineFiles.matched", {
            count: combine.preview.files.length,
            glob: combine.preview.glob,
          });
  // Listing until the schema's tables first answer. A list already answered stays in use while it
  // is asked again: each schema change in the org asks every open query again, and a field
  // disabled meanwhile closed its open list under the person picking.
  const listing = !listedSchema || (loadingTables && availableTables.length === 0);
  // What the Tables field's hint says: still listing, or that there is nothing to pick.
  // A listing refused says why on the field (a connector bundle not staged names the bundle and
  // the stage command): an empty list then is no answer, so "no tables" is not said.
  const tablesStatus = tablesRefusal
    ? undefined
    : startingTablesTimedOut
      ? t("registerTableForm.tableStartingTimedOut")
      : startingTables
        ? t("registerTableForm.tableStarting")
        : listing
          ? t("registerManyTables.listing")
          : availableTables.length === 0
            ? t("registerManyTables.noTables")
            : choices.length === 0
              ? t("registerTableForm.tableAllRegistered")
              : undefined;
  const isCdcSource = CDC_TYPES.has(sourceType);

  const registerProducts = async () => {
    if (!required.validate()) return;
    setRegisteringProducts(true);
    setError(null);
    try {
      onProductsRegistered(await registerDbtProducts(sourceId, domainId));
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setRegisteringProducts(false);
    }
  };

  // What names the table: its source and, where asked, its domain.
  const sourceAndDomain = (
    <SourceAndDomainFields
      sources={sources}
      checkedDomains={checkedDomains}
      sourceId={sourceId}
      onSourceChange={setSourceId}
      domainAsked={domainAsked}
      domainId={domainId}
      onDomainChange={setDomainId}
      offeredDomains={offeredDomains}
      required={required}
    />
  );

  if (isWikidata) {
    return (
      <WikidataRegisterForm
        identifiers={sourceAndDomain}
        sourceId={sourceId}
        domainId={domainId}
        validateIdentifiers={required.validate}
        regionInput={regionInput}
        roleIds={roles.map((r) => r.id)}
        registeredNames={tables.filter((rt) => rt.sourceId === sourceId).map((rt) => rt.tableName)}
        suggestTableAlias={suggestTableAlias}
        language={i18n.language.split("-")[0]}
        onRegisteredMany={onRegisteredMany}
        onCancel={onCancel}
        setError={setError}
        problem={problem}
      />
    );
  }

  return (
    <PanelBody>
      <FormLayout data-tour="tables-form" className="form-card">
        {/* REQ-1968: what names the table (its source, domain, schema and tables) sits apart at
            the top; the rest flows beneath. */}
        <FormIdentifiers>
          {sourceAndDomain}
          {isChecker && (
            <FormField size="medium">
              <TextInput
                label={
                  <>
                    {t("registerTableForm.dqResultsTableLabel")}{" "}
                    <Text span fw="normal" c="dimmed" fz="xs">
                      {t("registerTableForm.dqResultsTableHint")}
                    </Text>
                  </>
                }
                value={tableName}
                onChange={(e) => setTableName(e.currentTarget.value)}
                {...required.field("tableName")}
                placeholder={t("registerTableForm.dqResultsTablePlaceholder")}
                data-testid="register-table-dq-results-table"
              />
            </FormField>
          )}
          {isNativeQuerySource && (
            <FormField size="medium">
              <SegmentedControl
                aria-label={t("registerTableForm.mongoModeLabel")}
                value={mongoMode}
                onChange={(v) => setMongoMode(v as "collection" | "pipeline")}
                data={NATIVE_QUERY_MODES[sourceType as keyof typeof NATIVE_QUERY_MODES].map(
                  ([value, key]) => ({ value, label: t(`registerTableForm.${key}`) }),
                )}
                data-testid={`register-table-${sourceType}-mode`}
              />
            </FormField>
          )}
          {isQueryApi && (
            <FormField size="medium">
              <TextInput
                {...required.field("tableName")}
                label={t("registerTableForm.neo4jTableNameLabel")}
                value={tableName}
                onChange={(e) => setTableName(e.currentTarget.value)}
                placeholder={t("registerTableForm.neo4jTableNamePlaceholder")}
                data-testid={`register-table-${sourceType}-table-name`}
              />
            </FormField>
          )}
          {isProfiler && (
            <ProfilerResultSelect
              catalog={profilerCatalog}
              value={tableName}
              onChange={setTableName}
              required={required}
            />
          )}
          {sourceType === "dbt" && (
            <FormField size="medium">
              <SegmentedControl
                aria-label={t("dbtPublicProducts.modeLabel")}
                value={dbtMode}
                onChange={(v) => setDbtMode(v as "tables" | "products")}
                data={[
                  { value: "tables", label: t("dbtPublicProducts.modeTables") },
                  { value: "products", label: t("dbtPublicProducts.modeProducts") },
                ]}
                data-testid="register-table-dbt-mode"
              />
            </FormField>
          )}
          {listsTables && !oneSchema && (
            <FormField size="medium">
              <label>
                {t("registerTableForm.schemaLabel")}
                <RequiredMark />
                <select
                  className="form-select"
                  value={schemaName}
                  onChange={(e) => setSchemaName(e.target.value)}
                  {...required.native("schema")}
                  disabled={loadingSchemas}
                  data-testid="register-table-schema-select"
                >
                  <option value="">
                    {loadingSchemas
                      ? t("registerTableForm.schemaLoading")
                      : t("registerTableForm.schemaPlaceholder")}
                  </option>
                  {availableSchemas.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
                <Input.Error>{required.errorOf("schema")}</Input.Error>
              </label>
            </FormField>
          )}
          {listsTables && (
            <FormField size="long" hint={tablesStatus} data-testid="register-tables-field">
              <MultiSelect
                label={t("registerManyTables.tablesLabel")}
                options={choices}
                value={manyTables.ticked}
                onChange={manyTables.setTicked}
                placeholder={t("registerManyTables.pickTables")}
                disabled={listing || choices.length === 0}
                loading={listing || (startingTables && !startingTablesTimedOut)}
                error={tablesRefusal ?? undefined}
              />
            </FormField>
          )}
          {/* The glob and the choice it offers wrap together, beside each other at every width. */}
          {listsTables && isFilesSourceType(sourceType) && (
            <FieldGroup>
              <FormField size="medium" hint={globHint}>
                <TextInput
                  label={t("combineFiles.globLabel")}
                  placeholder={t("combineFiles.globPlaceholder")}
                  value={combine.typedGlob}
                  onChange={(e) => combine.setTypedGlob(e.currentTarget.value)}
                  rightSection={
                    globChecking ? (
                      <Loader size="xs" data-testid="register-tables-file-glob-checking" />
                    ) : undefined
                  }
                  data-testid="register-tables-file-glob"
                />
              </FormField>
              {combine.offeredChoice && (
                <FormField size="medium" afterLabel>
                  <SegmentedControl
                    aria-label={t("combineFiles.modeLabel")}
                    value={combine.mode}
                    onChange={(v) => combine.setMode(v as "perFile" | "combine")}
                    data={[
                      { value: "perFile", label: t("combineFiles.perFile") },
                      { value: "combine", label: t("combineFiles.combine") },
                    ]}
                    data-testid="register-tables-combine-mode"
                  />
                </FormField>
              )}
            </FieldGroup>
          )}
          {authored && (
            <FormField size="medium">
              <TextInput
                data-testid="register-table-alias"
                label={t("registerTableForm.aliasLabel")}
                value={tableAlias}
                onChange={(e) => setTableAlias(e.currentTarget.value)}
                placeholder={t("registerTableForm.aliasPlaceholder")}
              />
            </FormField>
          )}
        </FormIdentifiers>
        {listsTables && <ProseColumnsField {...manyTables.proseOf(combinedOf)} />}
        {combine.combining && (
          <CombineFilesSection {...combine} nameField={required.field("combinedName")} />
        )}
        {productsMode && (
          <DbtPublicProducts key={sourceId} sourceId={sourceId} onPreview={onPreview} />
        )}
        {authored && (
          <>
            {needsCacheTtl && (
              <FormField
                hint={cacheTtlHint(cacheTtl, t)}
                docs="configuration/#cache"
                help={t("registerTableForm.cacheTtlHint")}
                size="short"
              >
                <NumberInput
                  min={NEVER_EXPIRES}
                  data-testid="register-table-cache-ttl"
                  label={t("registerTableForm.cacheTtlLabel")}
                  {...required.field("cacheTtl")}
                  value={cacheTtl === "" ? "" : Number(cacheTtl)}
                  onChange={(v) => setCacheTtl(v === "" ? "" : String(v))}
                />
              </FormField>
            )}
            <FormField size="medium">
              <RegionSelect
                value={region}
                onChange={setRegion}
                regions={regionChoices.regions}
                scope="table"
                testId="register-table-region-select"
              />
            </FormField>
            {isChecker && (
              <CheckerFields
                checker={sourceType}
                sourceId={sourceId}
                contractText={dqContract}
                onContractChange={setDqContract}
                onDatasetChange={onDqDatasetChange}
                scanInterval={cacheTtl}
                onScanIntervalChange={setCacheTtl}
                roles={roles}
                visibleTo={dqVisibleTo}
                onVisibleToChange={setDqVisibleTo}
              />
            )}
            {isQueryApi && (
              <QueryTableFields
                sourceType={sourceType}
                pipeline={isPipeline}
                query={cypher}
                setQuery={setCypher}
                args={pipelineArgs}
                setArgs={(next) =>
                  setColumns([...next, ...columns.filter((c) => !isPipelineArgument(c))])
                }
                samples={samples}
                setSamples={setSamples}
                previewing={previewing}
                canPreview={Boolean(sourceId && cypher.trim())}
                onPreview={handleNeo4jPreview}
                previewRows={previewRows}
                previewProblem={previewProblem}
                columns={columns.filter((c) => !isPipelineArgument(c))}
              />
            )}
            {isPipeline && sourceType === QDRANT && (
              <QdrantVectorsNote sourceId={sourceId} template={cypher} />
            )}
            {isProfiler && tableName && (
              <ProfilerRowRulesField rules={profilerRowRules} onChange={setProfilerRowRules} />
            )}
            {/* REQ-2132: on a checker source the description is the check's claim, why it exists. */}
            {isChecker ? (
              <FormField size="long" hint={t("registerTableForm.checkReasonHint")}>
                <TextInput
                  label={t("registerTableForm.checkReasonLabel")}
                  value={tableDescription}
                  onChange={(e) => setTableDescription(e.currentTarget.value)}
                  placeholder={t("registerTableForm.checkReasonPlaceholder")}
                  data-testid="register-table-description"
                />
              </FormField>
            ) : (
              <RegisterDescriptionField
                value={tableDescription}
                onChange={setTableDescription}
                describe={unregistered && (() => describeTable(unregistered))}
                setError={setError}
              />
            )}
            {!isChecker && !isQueryApi && (
              <FormField
                size="medium"
                hint={
                  isCdcSource
                    ? t("registerTableForm.watermarkHintOptional")
                    : t("registerTableForm.watermarkHintRequired")
                }
              >
                <Select
                  label={t("registerTableForm.watermarkLabel")}
                  placeholder={
                    isCdcSource
                      ? t("registerTableForm.watermarkNoneTriggers")
                      : t("registerTableForm.watermarkNoneSubscriptions")
                  }
                  data={columns
                    .filter((c) => c.selected && isWatermarkEligible(c.dataType))
                    .map((c) => ({ value: c.name, label: `${c.name} (${c.dataType})` }))}
                  value={watermarkColumn || null}
                  onChange={(v) => setWatermarkColumn(v ?? "")}
                  disabled={columns.length === 0}
                  clearable
                  data-testid="register-table-watermark-select"
                />
              </FormField>
            )}
            {/* The ticks sit together beneath the fields. */}
            {!isChecker && !isQueryApi && (
              <FormChecks>
                <DiscoverColumnsField
                  checked={discover}
                  onChange={setDiscover}
                  docs="configuration/#tables"
                  help={t("registerTableForm.discoverHint")}
                />
              </FormChecks>
            )}
            {!isChecker && columns.length > 0 && (
              <RegisterColumnsField
                {...{ columns, updateCol, roles, irTypes, sourceType, setError, refusedColumn }}
                loadingColumns={false}
                describeColumn={unregistered && ((column) => describeColumn(unregistered, column))}
              />
            )}
          </>
        )}
        {/* Register registers the tables picked; an authored table goes on to its settings. */}
        <FormFooter
          panel
          problem={problem}
          onCancel={onCancel}
          cancelProps={{ "data-testid": "register-table-cancel" }}
          action={
            productsMode ? (
              <Button
                data-changes="true"
                onClick={() => void registerProducts()}
                loading={registeringProducts}
                disabled={!confirmable(productsPreview)}
                data-testid="register-table-dbt-products-submit"
              >
                {t("dbtPublicProducts.confirm", { count: productsPreview?.products.length ?? 0 })}
              </Button>
            ) : authored ? (
              <Button onClick={() => void handleSubmit()} data-testid="register-table-submit">
                {t("registerTableForm.continue")}
              </Button>
            ) : combine.combining ? (
              <Button
                data-changes="true"
                onClick={registerCombined}
                loading={manyTables.registering}
                disabled={!combine.registrable}
                data-testid="register-many-tables-submit"
              >
                {t("registerManyTables.register", { count: 1 })}
              </Button>
            ) : (
              <Button
                data-changes="true"
                onClick={registerTicked}
                loading={manyTables.registering}
                // Nothing ticked is nothing to register, and the label says so ("Register 0 tables").
                disabled={manyTables.ticked.length === 0}
                data-testid="register-many-tables-submit"
              >
                {t("registerManyTables.register", { count: manyTables.ticked.length })}
              </Button>
            )
          }
        />
      </FormLayout>
    </PanelBody>
  );
}
