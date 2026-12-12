// Copyright (c) 2026 Kenneth Stott
// Canary: cd14a3dd-06e4-4cbc-9643-ca1214ad376e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useMemo } from "react";
import { useQuery, useLazyQuery, useMutation } from "@apollo/client/react";
import type { TagLossResolution } from "../api/glossary";
import type { Role } from "../types/auth";
import type {
  Source,
  Domain,
  DataProduct,
  ListedNames,
  Metric,
  DatasetMetric,
  RefreshPolicySummary,
  DqContract,
  DqContractText,
  DqContractParseVars,
  DqContractBuildVars,
  DqCheckCatalog,
  DqCheckCatalogVars,
  DqCheckDefinition,
  DqCheckDefinitionVars,
  DqDryRun,
  DqDryRunVars,
  Relationship,
  MutationResult,
  CodeResolver,
  CodeResolverInput,
  ColumnDependentsResult,
  UserSummary,
} from "../types/admin";
import type { CompileResult, TableMetadata } from "../api/admin";
import { isStillStarting, useStartingPoll } from "./discoveryStartingPoll";
import { isAbort } from "./useOrgHas";
export { useAvailableColumnsMetadataLazy } from "./useAvailableColumnsMetadataLazy";
import { normalizeRole, type RawRole } from "../lib/roles";
import {
  RolesQuery as ROLES_QUERY,
  RLSRulesQuery as RLS_RULES_QUERY, // useTourPrefetch warms the RLS rules page
  SourcesQuery as SOURCES_QUERY,
  DomainsQuery as DOMAINS_QUERY,
  DataProductsQuery as DATA_PRODUCTS_QUERY,
  ListedNamesQuery as LISTED_NAMES_QUERY,
  TablesQuery as TABLES_QUERY,
  TableListQuery as TABLE_LIST_QUERY,
  TableRowsQuery as TABLE_ROWS_QUERY,
  Calendars as CALENDARS_QUERY,
  HoldOnFailingChecksSource as HOLD_ON_FAILING_CHECKS_SOURCE_QUERY,
  CreateCalendar as CREATE_CALENDAR_MUTATION,
  DeleteCalendar as DELETE_CALENDAR_MUTATION,
  RefreshPolicyPreview as REFRESH_POLICY_PREVIEW_QUERY,
  DqContractParse as DQ_CONTRACT_PARSE_QUERY,
  DqContractBuild as DQ_CONTRACT_BUILD_QUERY,
  DqCheckCatalog as DQ_CHECK_CATALOG_QUERY,
  DqCheckDefinition as DQ_CHECK_DEFINITION_QUERY,
  DryRunDqContract as DRY_RUN_DQ_CONTRACT_MUTATION,
  RunDqCheckNow as RUN_DQ_CHECK_NOW_MUTATION,
  MetricsQuery as METRICS_QUERY,
  CreateMetric as CREATE_METRIC_MUTATION,
  UpdateMetric as UPDATE_METRIC_MUTATION,
  DeleteMetric as DELETE_METRIC_MUTATION,
  TableMetricsQuery as TABLE_METRICS_QUERY,
  RelationshipsQuery as RELATIONSHIPS_QUERY,
  AllRelationshipsQuery as ALL_RELATIONSHIPS_QUERY,
  CodeResolversQuery as CODE_RESOLVERS_QUERY,
  CreateCodeResolver,
  UpdateCodeResolver,
  RetireCodeResolver,
  AvailableSchemas,
  AvailableTables,
  KaggleTokenValid,
  KaggleDatasets,
  StageKaggleDataset,
  RefreshKaggleSource,
  AvailableFunctions,
  ColumnDependents,
  GenerateColumnDescription,
  GenerateTableDescription,
  CompileQuery,
  CreateDomain,
  DeleteDomain,
  DeployViewToDb,
  CreateRelationship,
  UpdateRelationship,
  DeleteRelationship,
  CreateSource,
  UpdateSource,
  DeleteSource,
  RenameSource,
  PurgeCache,
  UpdateSourceCache,
  UpdateTableCache,
  ForceRegen,
  UpdateSourceReplicate,
  UpdateTableReplicate,
  UpdateSourceLoadProtection,
  UpdateTableLoadProtection,
  UpdateSourceNaming,
  UpdateTableNaming,
  UpdateSourceAllowedDomains,
  SuggestTableAlias,
  ResolveOwners,
  DeleteMetrics,
  DeleteDomains,
  DeleteRelationships,
  DeleteSources,
} from "./admin.graphql";
import { useBulkDelete } from "./useBulkDelete";
import { firstLoad } from "./firstLoad";
import { useShownTableQueries } from "./useTableQueries";
export { useAllRelationships, useCreateRelationships } from "./useRelationshipQueries";
export type { RelationshipOutcome } from "./useRelationshipQueries";

export { firstLoad } from "./firstLoad";
export {
  useDeleteTable,
  useDeleteTables,
  useReadTableDetails,
  useRegisterEntity,
  useRegisterFact,
  useRegisterTable,
  useRegisterTables,
  useShownTableQueries,
  useTableAccess,
  useTableDetails,
  useTables,
  useUpdateTable,
} from "./useTableQueries";

/**
 * REQ-1362: warm the data the guided tour's destination pages read, not just their code.
 *
 * Preloading the route chunks (see pageChunks.ts) only removes the fetch-and-parse delay. The
 * pages still gate their render on their own queries, so the tour would arrive on /relationships,
 * /security/*, or /admin and find a "Loading…" screen with none of the anchors its steps point at
 * — the runner then sits in waitForElement, showing nothing, for as long as those queries take.
 *
 * These are every query mounted by a page the tour navigates to: /relationships reads
 * relationships, all relationships, the tables with their columns and domains; /security/roles and
 * /security/rls read roles, RLS rules, the tables without their columns and domains; /sources reads
 * sources, the tables without their columns and domains, /tables and /views the tables' full rows;
 * /admin reads all of them. Running them fills the Apollo cache the page hooks then read
 * from, so each page paints on arrival and revalidates behind the visible content.
 *
 * A rejection is swallowed per query for the same reason the chunk prefetch swallows its own: an
 * endpoint the visitor's role cannot read (roles and RLS rules need admin capabilities) must not
 * keep the tour from starting. That page then loads on arrival exactly as it does without this.
 */
export function useTourPrefetch(): () => Promise<void> {
  const opts = { fetchPolicy: "network-only" as const };
  const [loadSources] = useLazyQuery(SOURCES_QUERY, opts);
  const [loadDomains] = useLazyQuery(DOMAINS_QUERY, opts);
  const [loadTables] = useLazyQuery(TABLES_QUERY, opts);
  const [loadTableList] = useLazyQuery(TABLE_LIST_QUERY, opts);
  const [loadTableRows] = useLazyQuery(TABLE_ROWS_QUERY, opts);
  const [loadRelationships] = useLazyQuery(RELATIONSHIPS_QUERY, opts);
  const [loadAllRelationships] = useLazyQuery(ALL_RELATIONSHIPS_QUERY, opts);
  const [loadRlsRules] = useLazyQuery(RLS_RULES_QUERY, opts);
  const [loadRoles] = useLazyQuery(ROLES_QUERY, opts);
  return useCallback(
    () =>
      Promise.all(
        [
          loadSources,
          loadDomains,
          loadTables,
          loadTableList,
          loadTableRows,
          loadRelationships,
          loadAllRelationships,
          loadRlsRules,
          loadRoles,
        ].map((run) => run().catch(() => undefined)),
      ).then(() => undefined),
    [
      loadSources,
      loadDomains,
      loadTables,
      loadTableList,
      loadTableRows,
      loadRelationships,
      loadAllRelationships,
      loadRlsRules,
      loadRoles,
    ],
  );
}

const NO_SOURCES: Source[] = [];
const NO_DOMAINS: Domain[] = [];
const NO_DATA_PRODUCTS: DataProduct[] = []; // REQ-1634
const NO_RELATIONSHIPS: Relationship[] = [];

export function useSources() {
  const { data, loading, error, refetch } = useQuery<{ sources: Source[] }>(SOURCES_QUERY, {
    fetchPolicy: "cache-and-network",
  });
  return {
    sources: data?.sources ?? NO_SOURCES,
    loading: firstLoad(loading, data),
    error,
    refetch,
  };
}

/** `skip` sends nothing until the caller refetches (AuthProvider, which first settles the org). */
export function useDomains({ skip = false }: { skip?: boolean } = {}) {
  const { data, loading, error, refetch } = useQuery<{ domains: Domain[] }>(DOMAINS_QUERY, {
    fetchPolicy: "cache-and-network",
    skip,
  });
  return {
    domains: data?.domains ?? NO_DOMAINS,
    loading: firstLoad(loading, data),
    error,
    refetch,
  };
}

export function useDataProducts() {
  // REQ-1634
  const { data, loading, error, refetch } = useQuery<{ dataProducts: DataProduct[] }>(
    DATA_PRODUCTS_QUERY,
    { fetchPolicy: "cache-and-network" },
  );
  return {
    dataProducts: data?.dataProducts ?? NO_DATA_PRODUCTS,
    loading: firstLoad(loading, data),
    error,
    refetch,
  };
}

const NO_LISTED_NAMES: ListedNames[] = [];

// REQ-2153: names listed in domains the caller does not reach.
export function useListedNames() {
  const { data } = useQuery<{ listedNames: ListedNames[] }>(LISTED_NAMES_QUERY, {
    fetchPolicy: "cache-and-network",
  });
  return data?.listedNames ?? NO_LISTED_NAMES;
}

// REQ-1317: registered semantic metrics.
const NO_METRICS: Metric[] = [];

export function useMetrics() {
  const { data, loading, error, refetch } = useQuery<{ metrics: Metric[] }>(METRICS_QUERY, {
    fetchPolicy: "cache-and-network",
  });
  return {
    metrics: data?.metrics ?? NO_METRICS,
    loading,
    error,
    refetch,
  };
}

export interface MetricInput {
  name: string;
  expression: string;
  datatype?: string | null;
  description?: string | null;
  aiContext?: string | null;
  visibleTo?: string[];
  term?: string | null; // REQ-2243
  owners?: string[]; // REQ-2342: the people its Owner field names; omitted keeps them
}

// REQ-2243: the governed metrics a dataset uses, as the caller's role may see them.
export function useTableMetrics(tableId: number) {
  const { data, loading, error } = useQuery<{ tableMetrics: DatasetMetric[] }>(
    TABLE_METRICS_QUERY,
    { variables: { tableId }, fetchPolicy: "cache-and-network" },
  );
  return { metrics: data?.tableMetrics, loading, error };
}

export function useUpsertMetric() {
  // The save is done when the list holds the metric: the page opens it straight away.
  const saved = { refetchQueries: [{ query: METRICS_QUERY }], awaitRefetchQueries: true };
  const [createMetric, { loading: creating }] = useMutation<{ createMetric: MutationResult }>(
    CREATE_METRIC_MUTATION,
    saved,
  );
  const [updateMetric, { loading: updating }] = useMutation<{ updateMetric: MutationResult }>(
    UPDATE_METRIC_MUTATION,
    saved,
  );
  return {
    /** A new metric is created (a name that exists is refused); one that exists is updated. */
    upsertMetric: async (input: MetricInput, isNew: boolean) => {
      if (isNew) {
        const result = await createMetric({ variables: { input } });
        return (result.data?.createMetric ?? { success: false, message: "" }) as MutationResult;
      }
      const result = await updateMetric({ variables: { input } });
      return (result.data?.updateMetric ?? { success: false, message: "" }) as MutationResult;
    },
    loading: creating || updating,
  };
}

export function useDeleteMetric() {
  const [deleteMetric, { loading }] = useMutation<{ deleteMetric: MutationResult }>(
    DELETE_METRIC_MUTATION,
    { refetchQueries: [{ query: METRICS_QUERY }] },
  );
  return {
    deleteMetric: async (name: string) => {
      const result = await deleteMetric({ variables: { name } });
      return (result.data?.deleteMetric ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

// REQ-962: the registered snapshot-boundary calendars — the picker source for an MV snapshot schedule.
export interface CalendarSummary {
  name: string;
  version: string;
  baseSystem: string;
  tz: string;
  fiscalAnchorMonth: number;
  fiscalAnchorDay: number;
  retailAnchor: string | null;
  weekStart: number;
  holidays: string[];
  weekend: number[];
  dayClose: string | null; // REQ-2111: the local close of the day, "HH:MM"; null = midnight
}
const NO_CALENDARS: CalendarSummary[] = [];

/** REQ-2133: the code a view's Hold on failing checks option applies, shown for a steward to copy. */
export function useHoldOnFailingChecksSource(skip: boolean) {
  const { data, loading, error } = useQuery<{ holdOnFailingChecksSource: string }>(
    HOLD_ON_FAILING_CHECKS_SOURCE_QUERY,
    { skip, fetchPolicy: "cache-first" },
  );
  return { source: data?.holdOnFailingChecksSource ?? null, loading, error };
}

export function useCalendars() {
  const { data, loading, error, refetch } = useQuery<{ calendars: CalendarSummary[] }>(
    CALENDARS_QUERY,
    { fetchPolicy: "cache-and-network" },
  );
  return { calendars: data?.calendars ?? NO_CALENDARS, loading, error, refetch };
}

export function useCreateCalendar() {
  const [mutate, { loading, error }] = useMutation(CREATE_CALENDAR_MUTATION, {
    refetchQueries: [{ query: CALENDARS_QUERY }],
  });
  return { createCalendar: mutate, loading, error };
}

export function useDeleteCalendar() {
  const [mutate, { loading, error }] = useMutation(DELETE_CALENDAR_MUTATION, {
    refetchQueries: [{ query: CALENDARS_QUERY }],
  });
  return { deleteCalendar: mutate, loading, error };
}

// REQ-1143: preview the effective refresh/serving summary for draft editor knobs, server-derived
// (the decision tree is never re-derived client-side). Returns a lazy fetcher the editor debounces.
export interface RefreshPolicyPreviewVars {
  sourceId: string;
  domainId: string;
  schemaName: string;
  tableName: string;
  cacheTtl?: number | null;
  replicate?: number | null;
  loadProtected?: boolean | null;
  offPeakWindow?: string | null;
  offPeakTz?: string | null;
  changeSignal?: string | null;
}

export function useRefreshPolicyPreview() {
  const [fetch] = useLazyQuery<
    { refreshPolicyPreview: RefreshPolicySummary | null },
    RefreshPolicyPreviewVars
  >(REFRESH_POLICY_PREVIEW_QUERY, { fetchPolicy: "no-cache" });
  return async (vars: RefreshPolicyPreviewVars): Promise<RefreshPolicySummary | null> => {
    const res = await fetch({ variables: vars });
    return res.data?.refreshPolicyPreview ?? null;
  };
}

/**
 * A one-off read's answer, or null when it was cut short. Apollo aborts a lazy query when its hook
 * unmounts, and rejects the promise it handed out when no result had arrived: leaving the panel
 * mid-read (a tour step moving on, a table closed) is the panel's own teardown, not a failure, and
 * these reads' callers already treat null as "nothing to apply". Any other rejection is still theirs.
 */
async function nullWhenCutShort<T>(read: () => Promise<T>): Promise<T | null> {
  try {
    return await read();
  } catch (e) {
    if (isAbort(e)) return null;
    throw e;
  }
}

// REQ-1443: the contract builder's three server calls. The soda / Great Expectations dialects are
// parsed and serialized server-side, so the panel holds contract TEXT and check rows and never a
// dialect of its own — a hand edit in the raw editor can therefore never disagree with the builder.
export function useDqContract() {
  const [parse] = useLazyQuery<{ dqContractParse: DqContract }, DqContractParseVars>(
    DQ_CONTRACT_PARSE_QUERY,
    { fetchPolicy: "no-cache" },
  );
  const [build] = useLazyQuery<{ dqContractBuild: DqContractText }, DqContractBuildVars>(
    DQ_CONTRACT_BUILD_QUERY,
    { fetchPolicy: "no-cache" },
  );
  const [catalog] = useLazyQuery<{ dqCheckCatalog: DqCheckCatalog }, DqCheckCatalogVars>(
    DQ_CHECK_CATALOG_QUERY,
    { fetchPolicy: "no-cache" },
  );
  const [buildOne] = useLazyQuery<{ dqCheckDefinition: DqCheckDefinition }, DqCheckDefinitionVars>(
    DQ_CHECK_DEFINITION_QUERY,
    { fetchPolicy: "no-cache" },
  );
  const [dryRun] = useMutation<{ dryRunDqContract: DqDryRun }, DqDryRunVars>(
    DRY_RUN_DQ_CONTRACT_MUTATION,
  );
  const [runNow] = useMutation<{ runDqCheckNow: MutationResult }, { tableId: number }>(
    RUN_DQ_CHECK_NOW_MUTATION,
  );
  return {
    checkCatalog: useCallback(
      async (vars: DqCheckCatalogVars): Promise<DqCheckCatalog | null> =>
        (await nullWhenCutShort(() => catalog({ variables: vars })))?.data?.dqCheckCatalog ?? null,
      [catalog],
    ),
    buildCheck: useCallback(
      async (vars: DqCheckDefinitionVars): Promise<DqCheckDefinition | null> =>
        (await nullWhenCutShort(() => buildOne({ variables: vars })))?.data?.dqCheckDefinition ??
        null,
      [buildOne],
    ),
    parseContract: useCallback(
      async (vars: DqContractParseVars): Promise<DqContract | null> =>
        (await nullWhenCutShort(() => parse({ variables: vars })))?.data?.dqContractParse ?? null,
      [parse],
    ),
    buildContract: useCallback(
      async (vars: DqContractBuildVars): Promise<DqContractText | null> =>
        (await nullWhenCutShort(() => build({ variables: vars })))?.data?.dqContractBuild ?? null,
      [build],
    ),
    dryRunContract: useCallback(
      async (vars: DqDryRunVars): Promise<DqDryRun | null> =>
        (await dryRun({ variables: vars })).data?.dryRunDqContract ?? null,
      [dryRun],
    ),
    runCheckNow: useCallback(
      async (vars: { tableId: number }): Promise<MutationResult> =>
        (await runNow({ variables: vars })).data?.runDqCheckNow ?? {
          success: false,
          message: "",
        },
      [runNow],
    ),
  };
}

export function useRelationships() {
  const { data, loading, error, refetch } = useQuery<{ relationships: Relationship[] }>(
    RELATIONSHIPS_QUERY,
    { fetchPolicy: "cache-and-network" },
  );
  return {
    relationships: data?.relationships ?? NO_RELATIONSHIPS,
    loading: firstLoad(loading, data),
    error,
    refetch,
  };
}

export function useCreateDomain() {
  const [createDomain, { loading }] = useMutation<{ createDomain: MutationResult }>(CreateDomain, {
    refetchQueries: [{ query: DOMAINS_QUERY }],
  });
  return {
    createDomain: async (
      id: string,
      description: string,
      graphqlAlias: string | null,
      parentDomainId: string | null,
      stewards: string[],
      stewardRoles: string[],
    ) => {
      const result = await createDomain({
        variables: { id, description, graphqlAlias, parentDomainId, stewards, stewardRoles },
      });
      return (result.data?.createDomain ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useDeleteDomain() {
  const [deleteDomain, { loading }] = useMutation<{ deleteDomain: MutationResult }>(DeleteDomain, {
    refetchQueries: [{ query: DOMAINS_QUERY }],
  });
  return {
    deleteDomain: async (id: string) => {
      const result = await deleteDomain({ variables: { id } });
      return (result.data?.deleteDomain ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useUpsertRelationship() {
  // The save is done when the list holds the relationship: the page opens it straight away.
  const saved = { refetchQueries: [{ query: RELATIONSHIPS_QUERY }], awaitRefetchQueries: true };
  const [createRelationship, { loading: creating }] = useMutation<{
    createRelationship: MutationResult;
  }>(CreateRelationship, saved);
  const [updateRelationship, { loading: updating }] = useMutation<{
    updateRelationship: MutationResult;
  }>(UpdateRelationship, saved);
  return {
    /** A new relationship is created (an id that exists is refused); one that exists updated. */
    upsertRelationship: async (input: Record<string, unknown>, isNew: boolean) => {
      if (isNew) {
        const result = await createRelationship({ variables: { input } });
        return (result.data?.createRelationship ?? {
          success: false,
          message: "",
        }) as MutationResult;
      }
      const result = await updateRelationship({ variables: { input } });
      return (result.data?.updateRelationship ?? { success: false, message: "" }) as MutationResult;
    },
    loading: creating || updating,
  };
}

export function useDeleteRelationship() {
  const [deleteRelationship, { loading }] = useMutation<{ deleteRelationship: MutationResult }>(
    DeleteRelationship,
    {
      refetchQueries: [{ query: RELATIONSHIPS_QUERY }],
    },
  );
  return {
    /** ``resolve``: how a delete that re-homes key refs off a tagged term goes ahead (REQ-2145). */
    deleteRelationship: async (id: string, resolve?: TagLossResolution) => {
      const result = await deleteRelationship({
        variables: {
          id,
          confirmTagLoss: resolve?.confirm_tag_loss ?? null,
          carryTags: resolve?.carry_tags === true,
        },
      });
      return (result.data?.deleteRelationship ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

/** REQ-2249: the code resolver sets in service, and saving, changing and retiring one. Each
 * act changes three objects (a bridge view and two relationships), so the lists are read again. */
export function useCodeResolvers() {
  const reread = {
    refetchQueries: [{ query: RELATIONSHIPS_QUERY }, { query: CODE_RESOLVERS_QUERY }],
    awaitRefetchQueries: true,
  };
  const { data, loading } = useQuery<{ codeResolvers: CodeResolver[] }>(CODE_RESOLVERS_QUERY);
  const [create] = useMutation<{ createCodeResolver: MutationResult }>(CreateCodeResolver, reread);
  const [update] = useMutation<{ updateCodeResolver: MutationResult }>(UpdateCodeResolver, reread);
  const [retire] = useMutation<{ retireCodeResolver: MutationResult }>(RetireCodeResolver, reread);
  const failed: MutationResult = { success: false, message: "" };
  return {
    codeResolvers: data?.codeResolvers ?? [],
    loading,
    saveCodeResolver: async (input: CodeResolverInput, isNew: boolean): Promise<MutationResult> => {
      if (isNew) {
        const result = await create({ variables: { input } });
        return result.data?.createCodeResolver ?? failed;
      }
      const result = await update({ variables: { input } });
      return result.data?.updateCodeResolver ?? failed;
    },
    retireCodeResolver: async (id: string): Promise<MutationResult> => {
      const result = await retire({ variables: { id } });
      return result.data?.retireCodeResolver ?? failed;
    },
  };
}

export function useCreateSource() {
  const [createSource, { loading }] = useMutation<{ createSource: MutationResult }>(CreateSource);
  return {
    createSource: async (input: Record<string, unknown>) => {
      const result = await createSource({ variables: { input } });
      return (result.data?.createSource ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useRefreshKaggleSource() {
  const [refreshKaggleSource, { loading }] = useMutation<{
    refreshKaggleSource: MutationResult;
  }>(RefreshKaggleSource);
  return {
    refreshKaggleSource: async (sourceId: string) => {
      const result = await refreshKaggleSource({ variables: { sourceId } });
      return (result.data?.refreshKaggleSource ?? {
        success: false,
        message: "",
      }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateSource() {
  const [updateSource, { loading }] = useMutation<{ updateSource: MutationResult }>(UpdateSource);
  return {
    updateSource: async (input: Record<string, unknown>) => {
      const result = await updateSource({ variables: { input } });
      return (result.data?.updateSource ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useDeleteSource() {
  const [deleteSource, { loading }] = useMutation<{ deleteSource: MutationResult }>(DeleteSource);
  return {
    deleteSource: async (id: string) => {
      const result = await deleteSource({ variables: { id } });
      return (result.data?.deleteSource ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function usePurgeCache() {
  const [purgeCache, { loading }] = useMutation<{ purgeCache: MutationResult }>(PurgeCache);
  return {
    purgeCache: async () => {
      const result = await purgeCache();
      return (result.data?.purgeCache ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateSourceCache() {
  const [updateSourceCache, { loading }] = useMutation<{ updateSourceCache: MutationResult }>(
    UpdateSourceCache,
  );
  return {
    updateSourceCache: async (sourceId: string, cacheEnabled: boolean, cacheTtl: number | null) => {
      const result = await updateSourceCache({ variables: { sourceId, cacheEnabled, cacheTtl } });
      return (result.data?.updateSourceCache ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateTableCache() {
  const [updateTableCache, { loading }] = useMutation<{ updateTableCache: MutationResult }>(
    UpdateTableCache,
  );
  return {
    updateTableCache: async (tableId: number, cacheTtl: number | null) => {
      const result = await updateTableCache({ variables: { tableId, cacheTtl } });
      return (result.data?.updateTableCache ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useForceRegen() {
  // REQ-968: the reason is the audit why-tag the server records on the forced event, so it is a
  // required argument here rather than an optional note the caller may omit.
  const [forceRegen, { loading }] = useMutation<{ forceRegen: MutationResult }>(ForceRegen);
  return {
    forceRegen: async (tableId: number, reason: string) => {
      const result = await forceRegen({ variables: { tableId, reason } });
      return (result.data?.forceRegen ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateSourceReplicate() {
  const [updateSourceReplicate, { loading }] = useMutation<{
    updateSourceReplicate: MutationResult;
  }>(UpdateSourceReplicate);
  return {
    updateSourceReplicate: async (sourceId: string, replicate: number | null) => {
      const result = await updateSourceReplicate({
        variables: { sourceId, replicate },
      });
      return (result.data?.updateSourceReplicate ?? {
        success: false,
        message: "",
      }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateTableReplicate() {
  const [updateTableReplicate, { loading }] = useMutation<{
    updateTableReplicate: MutationResult;
  }>(UpdateTableReplicate);
  return {
    updateTableReplicate: async (tableId: number, replicate: number | null) => {
      const result = await updateTableReplicate({
        variables: { tableId, replicate },
      });
      return (result.data?.updateTableReplicate ?? {
        success: false,
        message: "",
      }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateSourceLoadProtection() {
  const [updateSourceLoadProtection, { loading }] = useMutation<{
    updateSourceLoadProtection: MutationResult;
  }>(UpdateSourceLoadProtection);
  return {
    updateSourceLoadProtection: async (
      sourceId: string,
      loadProtected: boolean,
      offPeakWindow: string | null,
      offPeakTz: string,
    ) => {
      const result = await updateSourceLoadProtection({
        variables: { sourceId, loadProtected, offPeakWindow, offPeakTz },
      });
      return (result.data?.updateSourceLoadProtection ?? {
        success: false,
        message: "",
      }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateTableLoadProtection() {
  const [updateTableLoadProtection, { loading }] = useMutation<{
    updateTableLoadProtection: MutationResult;
  }>(UpdateTableLoadProtection);
  return {
    updateTableLoadProtection: async (
      tableId: number,
      loadProtected: boolean | null,
      offPeakWindow: string | null,
      offPeakTz: string | null,
    ) => {
      const result = await updateTableLoadProtection({
        variables: { tableId, loadProtected, offPeakWindow, offPeakTz },
      });
      return (result.data?.updateTableLoadProtection ?? {
        success: false,
        message: "",
      }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateSourceNaming() {
  const [updateSourceNaming, { loading }] = useMutation<{ updateSourceNaming: MutationResult }>(
    UpdateSourceNaming,
  );
  return {
    updateSourceNaming: async (sourceId: string, gqlNamingConvention: string | null) => {
      const result = await updateSourceNaming({ variables: { sourceId, gqlNamingConvention } });
      return (result.data?.updateSourceNaming ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateTableNaming() {
  const [updateTableNaming, { loading }] = useMutation<{ updateTableNaming: MutationResult }>(
    UpdateTableNaming,
  );
  return {
    updateTableNaming: async (tableId: number, gqlNamingConvention: string | null) => {
      const result = await updateTableNaming({ variables: { tableId, gqlNamingConvention } });
      return (result.data?.updateTableNaming ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useUpdateSourceAllowedDomains() {
  const [updateSourceAllowedDomains, { loading }] = useMutation<{
    updateSourceAllowedDomains: MutationResult;
  }>(UpdateSourceAllowedDomains);
  return {
    updateSourceAllowedDomains: async (sourceId: string, allowedDomains: string[]) => {
      const result = await updateSourceAllowedDomains({ variables: { sourceId, allowedDomains } });
      return (result.data?.updateSourceAllowedDomains ?? {
        success: false,
        message: "",
      }) as MutationResult;
    },
    loading,
  };
}

// ── Query hooks ──

const NO_ROLES: Role[] = [];

/** `skip`: as useDomains. */
export function useRoles({ skip = false }: { skip?: boolean } = {}) {
  const { data, loading, error, refetch } = useQuery<{ roles: Role[] }>(ROLES_QUERY, {
    fetchPolicy: "cache-and-network",
    skip,
  });
  const rawRoles = data?.roles ?? NO_ROLES;
  const roles = useMemo(
    () => rawRoles.map((r) => ({ ...r, ...normalizeRole(r as unknown as RawRole) })),
    [rawRoles],
  );
  return { roles, loading: firstLoad(loading, data), error, refetch };
}

// ── Lazy (on-demand) query hooks: imperative trigger that still participates in the cache ──

// The lazy executors returned below are wrapped in useCallback so they have a
// STABLE identity across renders. Callers list them in effect deps; without this,
// every render produces a new function, re-running the effect → infinite loop.

/** Why a source's tables could not be listed: the server's refusal (a connector bundle
 * not staged names the bundle and the stage command), or null. A source still starting is not a
 * refusal: it is asked again (useStartingPoll). */
function listingRefusal(error: { message?: string } | undefined): string | null {
  if (!error || isStillStarting(error)) return null;
  return error.message ?? null;
}

export function useAvailableSchemas(sourceId: string | null) {
  // A connector-server source (files/sharepoint/splunk) answers STARTING while its server boots
  // (REQ-1824): asked again until it answers, as the table list is. Without the poll, the first
  // answer was an error and the schema list stayed empty for good.
  const { data, loading, error, refetch } = useQuery<{ availableSchemas: string[] }>(
    AvailableSchemas,
    {
      variables: { sourceId },
      skip: !sourceId,
      fetchPolicy: "no-cache",
      errorPolicy: "all",
    },
  );
  const { starting, timedOut } = useStartingPoll(error, refetch);
  return {
    schemas: data?.availableSchemas ?? [],
    loading: loading || starting,
    starting,
    startingTimedOut: timedOut,
  };
}

export function useAvailableTables(sourceId: string | null, schemaName: string | null) {
  const { data, loading, error, refetch } = useQuery<{ availableTables: TableMetadata[] }>(
    AvailableTables,
    {
      variables: { sourceId, schemaName },
      skip: !sourceId || !schemaName,
      fetchPolicy: "no-cache",
      errorPolicy: "all",
    },
  );
  const { starting, timedOut } = useStartingPoll(error, refetch);
  return {
    tables: data?.availableTables ?? [],
    loading: loading || starting,
    starting,
    startingTimedOut: timedOut,
    error: listingRefusal(error),
  };
}

// REQ-1783: the Kaggle source form's token-gate step. A live check, not client-side format
// validation — Kaggle rejects invalid/expired tokens server-side and there is no other signal.
export function useKaggleTokenValidLazy() {
  const [run] = useLazyQuery<{ kaggleTokenValid: boolean }>(KaggleTokenValid, {
    fetchPolicy: "no-cache",
  });
  return useCallback(
    async (token: string): Promise<boolean> => {
      const { data } = await run({ variables: { token } });
      return data?.kaggleTokenValid ?? false;
    },
    [run],
  );
}

// REQ-1783: search-as-you-type dataset picker, enabled only once the token step validates. A
// fresh query per keystroke (debounced by the caller) — Kaggle's own datasets/list is the source
// of truth, never cached client-side stale results a re-search should replace.
export function useKaggleDatasetsLazy() {
  const [run] = useLazyQuery<{
    kaggleDatasets: { ref: string; title: string; subtitle: string }[];
  }>(KaggleDatasets, { fetchPolicy: "no-cache" });
  return useCallback(
    // Null, not an empty list, for a search a newer one replaced: it found nothing out.
    async (token: string, query: string) => {
      const answer = await nullWhenCutShort(() => run({ variables: { token, query } }));
      return answer && (answer.data?.kaggleDatasets ?? []);
    },
    [run],
  );
}

// (Amended 2026-09-19, one `files` Source per dataset:) downloads+unzips the dataset bundle
// server-side and hands back its staged directory. Registration itself is NOT part of this call
// — the caller creates exactly ONE `files`-type Source (useCreateSource, path = the returned
// directory) and lets the normal Register Table screen discover its tables live through the
// pgwire-file connector (REQ-1690), single- or multi-file alike — see KaggleFormSection's
// handleConfirmDataset. [SUPERSEDED by this amendment: the previous shape returned one
// KaggleStagedFile per bundle file, each meant to become its own plain csv/parquet Source.]
export function useStageKaggleDataset() {
  const [run, { loading }] = useMutation<{
    stageKaggleDataset: {
      success: boolean;
      message: string;
      directory: string;
      suggestedSourceId: string;
    };
  }>(StageKaggleDataset);
  return {
    stageKaggleDataset: async (token: string, owner: string, ref: string, idPrefix: string) => {
      const { data } = await run({ variables: { token, owner, ref, idPrefix } });
      return (
        data?.stageKaggleDataset ?? {
          success: false,
          message: "no response",
          directory: "",
          suggestedSourceId: "",
        }
      );
    },
    loading,
  };
}

export function useAvailableFunctionsLazy() {
  const [run] = useLazyQuery<{ availableFunctions: TableMetadata[] }>(AvailableFunctions, {
    fetchPolicy: "cache-first",
  });
  return useCallback(
    async (sourceId: string, schemaName = "openapi"): Promise<TableMetadata[]> => {
      const { data } = await run({ variables: { sourceId, schemaName } });
      return data?.availableFunctions ?? [];
    },
    [run],
  );
}

// REQ-1484: what a pending alias rename or column drop would break. Asked BEFORE the save, because
// a renamed column is located by the exposed name it still carries in the registry.
export function useColumnDependents() {
  const [run] = useLazyQuery<{ columnDependents: ColumnDependentsResult[] }>(ColumnDependents, {
    fetchPolicy: "network-only",
  });
  return useCallback(
    async (
      tableId: number,
      renamed: string[],
      removed: string[],
    ): Promise<ColumnDependentsResult[]> => {
      const { data } = await run({
        variables: { tableId: String(tableId), renamed, removed },
      });
      return data?.columnDependents ?? [];
    },
    [run],
  );
}

// REQ-609/REQ-1634: resolves an owners/stewards/team role/visible_to ref list to the individuals it names.
export function useResolveOwners() {
  const [run] = useLazyQuery<{ resolveOwners: UserSummary[] }>(ResolveOwners, {
    fetchPolicy: "cache-first",
  });
  return useCallback(
    async (refs: string[]): Promise<UserSummary[]> => {
      const { data } = await run({ variables: { refs } });
      return data?.resolveOwners ?? [];
    },
    [run],
  );
}

export function useGenerateColumnDescription() {
  const [run, { loading }] = useLazyQuery<{ generateColumnDescription: string }>(
    GenerateColumnDescription,
    { fetchPolicy: "network-only" },
  );
  return {
    generateColumnDescription: async (tableId: number, columnName: string): Promise<string> => {
      const { data } = await run({ variables: { tableId: String(tableId), columnName } });
      return data?.generateColumnDescription ?? "";
    },
    loading,
  };
}

export function useGenerateTableDescription() {
  const [run, { loading }] = useLazyQuery<{ generateTableDescription: string }>(
    GenerateTableDescription,
    { fetchPolicy: "network-only" },
  );
  return {
    generateTableDescription: async (tableId: number): Promise<string> => {
      const { data } = await run({ variables: { tableId: String(tableId) } });
      return data?.generateTableDescription ?? "";
    },
    loading,
  };
}

export function useSuggestTableAlias() {
  const [run, { loading }] = useLazyQuery<{ suggestTableAlias: string }>(SuggestTableAlias, {
    fetchPolicy: "no-cache",
  });
  return {
    suggestTableAlias: async (
      tableName: string,
      domainId: string,
      sourceId: string,
    ): Promise<string> => {
      // REQ-2361: the alias is the naming authority's suggestion; the table's own name is no
      // stand-in for it.
      const { data, error } = await run({ variables: { tableName, domainId, sourceId } });
      if (error) throw error;
      if (!data) throw new Error("The server returned no table alias suggestion.");
      return data.suggestTableAlias;
    },
    loading,
  };
}

// ── Mutation hooks ──

export function useCompileQuery() {
  const [compile, { loading }] = useMutation<{ compileQuery: Record<string, unknown>[] }>(
    CompileQuery,
  );
  // Stable identity so callers can list it in effect deps without re-running.
  const compileQuery = useCallback(
    async (
      roleId: string,
      query: string,
      variables?: Record<string, unknown>,
      flatSql?: boolean,
      flatCypher?: boolean,
      nodeOnlyCypher?: boolean,
    ): Promise<CompileResult | { queries: CompileResult[] }> => {
      const result = await compile({
        variables: {
          input: {
            query,
            role: roleId,
            variables: variables ?? null,
            flatSql: flatSql ?? false,
            flatCypher: flatCypher ?? false,
            nodeOnlyCypher: nodeOnlyCypher ?? false,
          },
        },
      });
      const rows = (result.data?.compileQuery ?? []) as Record<string, unknown>[];
      const results = rows.map((r) => ({
        ...r,
        semantic_sql: r.semanticSql ?? r.semantic_sql,
        engine_sql: r.engineSql ?? r.engine_sql,
        direct_sql: r.directSql ?? r.direct_sql,
        route_reason: r.routeReason ?? r.route_reason,
        root_field: r.rootField ?? r.root_field,
        canonical_field: r.canonicalField ?? r.canonical_field,
        compiled_cypher: r.compiledCypher ?? r.compiled_cypher,
        cypher_error: r.cypherError ?? r.cypher_error,
        compiled_sparql: r.compiledSparql ?? r.compiled_sparql,
        sparql_error: r.sparqlError ?? r.sparql_error,
        column_aliases: (
          (r.columnAliases ?? r.column_aliases ?? []) as Record<string, unknown>[]
        ).map((ca) => ({ field_name: ca.fieldName ?? ca.field_name, column: ca.column })),
      })) as CompileResult[];
      return results.length === 1 ? results[0] : { queries: results };
    },
    [compile],
  );
  return { compileQuery, loading };
}

export function useRenameSource() {
  const [renameSource, { loading }] = useMutation<{ renameSource: MutationResult }>(RenameSource, {
    refetchQueries: [{ query: SOURCES_QUERY }],
  });
  return {
    renameSource: async (oldId: string, newId: string) => {
      const result = await renameSource({ variables: { oldId, newId } });
      return (result.data?.renameSource ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

export function useDeployViewToDb() {
  const refetchTables = useShownTableQueries();
  const [deployViewToDb, { loading }] = useMutation<{ deployViewToDb: MutationResult }>(
    DeployViewToDb,
    { refetchQueries: refetchTables },
  );
  return {
    deployViewToDb: async (tableId: number) => {
      const result = await deployViewToDb({ variables: { tableId } });
      return (result.data?.deployViewToDb ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}

/** REQ-2240: several metrics deleted in one call, each through its single delete; the same lists
 *  read again. */
export function useDeleteMetrics() {
  return useBulkDelete(DeleteMetrics, "deleteMetrics", "names", [{ query: METRICS_QUERY }]);
}

/** REQ-2240: several domains deleted in one call, each through its single delete; the same lists
 *  read again. */
export function useDeleteDomains() {
  return useBulkDelete(DeleteDomains, "deleteDomains", "ids", [{ query: DOMAINS_QUERY }]);
}

/** REQ-2240: several relationships deleted in one call, each through its single delete; the same lists
 *  read again. */
export function useDeleteRelationships() {
  return useBulkDelete(DeleteRelationships, "deleteRelationships", "ids", [
    { query: RELATIONSHIPS_QUERY },
  ]);
}

/** REQ-2240: several sources deleted in one call, each through its single delete; the same lists
 *  read again. */
export function useDeleteSources() {
  return useBulkDelete(DeleteSources, "deleteSources", "ids");
}
