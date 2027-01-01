# Admin GraphQL API Reference

The admin GraphQL API is Provisa's configuration plane. The admin web app calls it for every management operation, from creating a source to setting a row rule. Send requests to `POST /admin/graphql`.

This is not the same API as the data plane at `/data/graphql`. The data plane serves end-user queries over registered domains and is described by the SDL at `/data/sdl`. The admin API configures what that schema looks like and who may see what.

---

## How the UI talks to this API

The admin web app uses Apollo Client, pointed at `${API_BASE}/admin/graphql`.

Every request carries a bearer token (fetched fresh from the auth provider on each call), an `X-Org-Id` header when multi-tenant, and an `X-Env` header when serving a branch environment.

Every mutation is recorded as a commit on the current environment's branch.

---

## Authorization

**Dev mode.** When no auth is configured, every request arrives as an anonymous principal and capability checks are skipped, so a local install works without auth setup.

**Capabilities.** A deployment with auth enforces named capabilities. Each field below names the right it needs. Calling a mutation without the required capability raises a `PermissionError`. The platform administrator role bypasses all capability checks.

**Domains.** Several mutations also check the domain the object belongs to. A caller scoped to `sales` cannot register a table into `finance`, queue an RLS rule for it, or create a relationship whose source table lives in a domain they do not hold. Every table a view's SQL reads must also be within the caller's domains. Otherwise free-hand SQL would give a member data outside their scope.

**Role inheritance.** A parent role's capabilities are inherited by child roles. `createRole` and `deleteRole` refuse cycles and prevent deleting a role that has heirs.

---

## Common return type

Most mutations return `MutationResult`.

```graphql
type MutationResult {
  success: Boolean!
  message: String!
  code: String          # stable i18n key, e.g. "schema.source_created"
  params: JSON          # key/value pairs for client-side localization
}
```

When a mutation fails, `success` is `false` and `message` carries the English reason. `code` is a stable identifier the UI uses to render a localized message.

---

## Queries

### Sources

#### `sources → [SourceType!]!`

All registered data sources.

```graphql
query {
  sources {
    id type host port database username dialect
    cacheEnabled cacheTtl replicate
    loadProtected offPeakWindow offPeakTz
    gqlNamingConvention path allowedDomains
    description mappingJson federationHintsJson
    changeSignal passwordRef
    cdc {
      bootstrapServers topicPrefix consumerGroupId
      schemaRegistryUrl schemaRegistryAuth schemaRegistryUsername schemaRegistryPassword
      schemaRegistryToken schemaRegistryClientCert schemaRegistryClientKey schemaRegistryCa
    }
  }
}
```

`passwordRef` is a `${secret:NAME}` reference into the org vault. The credential itself is never returned.

#### `source(id: String!) → SourceType`

A single source by ID. Returns `null` when not found.

#### `availableSchemas(sourceId: String!) → [String!]!`

Schemas visible in a source, filtered to exclude Provisa-internal ones. Uses native introspection first; falls through to the engine catalog when the source type has no direct pool.

#### `availableTables(sourceId: String!, schemaName: String = "public") → [AvailableTableType!]!`

Tables in one schema of a source, with their comments. For OpenAPI sources, returns GET operations whose response is an array or pagination wrapper. For GraphQL sources, returns query fields returning a list. For gRPC, returns server-streaming RPCs.

#### `availableColumns(sourceId: String!, schemaName: String!, tableName: String!) → [String!]!`

Column names for a table in the engine catalog. For govdata sources, uses a separate resolver.

#### `availableColumnsMetadata(sourceId: String!, schemaName: String!, tableName: String!) → [AvailableColumnType!]!`

Column names with data types, comments, native filter types, and primary-key flags. For OpenAPI sources, derives the shape from the operation's response schema and parameters.

#### `availableFunctions(sourceId: String!, schemaName: String = "openapi") → [AvailableTableType!]!`

Non-GET operations for an OpenAPI source (POST, PUT, PATCH, DELETE). Returns an empty list for non-OpenAPI sources.

#### `crawlSource(path, depth, pattern, recursive, simpleLinks, sameDomain, excludePattern) → CrawlResultType`

Preview the files, tables and columns a file-connector crawl would discover before a source is created. The HTTP-only settings (`simpleLinks`, `sameDomain`, `excludePattern`) are ignored for local, S3, FTP, and SFTP roots.

#### `suggestTableAlias(tableName: String!, domainId: String!, sourceId: String!) → String!`

Returns the alias to use when registering `tableName` in `domainId` from `sourceId`. Returns a plain snake-case alias when no conflict exists, or a source-prefixed alias (`sqlite_b_orders`) when the effective name is already taken by a different source in the same domain.

---

### Tables

#### `tables → [RegisteredTableType!]!`

All registered tables, each with their full column list. Column visibility in the response respects the caller's `table_registration` capability. `canDeployToDb` is gated on whether the caller holds that right.

Each `RegisteredTableType` exposes computed sub-fields:

- **`refreshPolicySummary → RefreshPolicySummaryType`.** The effective refresh/serving policy as plain text, derived server-side from the same planner resolution the engine uses. Returns `null` during startup.
- **`graphqlFieldName → String`.** The field name this table has in the compiled data-plane schema, so the Data Product panel can build a runnable example without replicating the naming algorithm.
- **`dqDataset → String`.** This table as a data-quality contract dataset, in the form the checker scans.
- **`productId → String`.** The data product this table belongs to. A DQ-checker table inherits the product of the table its contract scans.

#### `refreshPolicyPreview(...) → RefreshPolicySummaryType`

Preview the effective refresh/serving summary for *draft* (unsaved) table settings, so the top-of-form summary updates as fields change without persisting anything. Same derivation as `refreshPolicySummary` above.

Arguments: `sourceId`, `domainId`, `schemaName`, `tableName`, `cacheTtl`, `replicate`, `loadProtected`, `offPeakWindow`, `offPeakTz`, `changeSignal`.

#### `columnDependents(tableId: String!, renamed: [String!], removed: [String!]) → [ColumnDependentsType!]!`

Artifacts that a pending alias rename or column drop would break. It is advisory. The admin UI shows this before saving and the administrator decides. Must be called *before* saving, because the dependents were authored against the exposed name the column currently carries.

#### `embeddingEstimate(sourceId: String!, schemaName: String!, tableName: String!, columns: [String!]!) → EmbeddingEstimateType!`

What embedding the text of these columns would take. Each column has its number of texts and about how many tokens they make. The answer also gives the rate the model works at, its price where one is set, and the service the text is sent to. `status` says whether the rows were counted, estimated or not read. Requires `table_registration`.

#### `tableAccess(tableId: Int!, role: String!) → TableAccessType!`

The ways `role` reaches a registered table, each ready to copy: `graphql` (a query for its first rows), `sql` (the statement a SQL client runs), `pgwire` (the connection string for that client), `rest` (the REST read) and `mcp` (the `run_sql` tool call), and `draft`, true when the table is a draft. Every name comes from the role's compiled schema. `pgwire` is null when the pgwire listener is not started, and `rest` is null when the REST surface is not mounted. Both are null when the deployment names no public origin (`mail.base_url`). The caller must hold `role`, or hold `access_config`. A comma-separated set of roles is read as their meta-role, as `compileQuery` reads it. A table the role's schema does not serve is refused. A draft is served only to a role holding table registration in the draft's domain (held by the role itself, a role it inherits from, or a member of a meta-role, as rights are held); org_admin holds it in every domain. For any other role a draft is refused like any table it is not served.

---

### Relationships

#### `relationships → [RelationshipType!]!`

All user-defined relationships (excludes auto-generated `gql_auto__` entries and the synthetic `meta:%` entries used by the ERD).

#### `allRelationships → [RelationshipType!]!`

Same as `relationships`, but includes `meta:%` synthetic entries. Used by the graph ERD, which needs to show every edge including the implicit `HAS_TABLE` links between data tables and the metadata registry.

Each `RelationshipType` exposes:

- **`autoSuggested → Boolean`.** Whether the relationship was suggested by FK analysis (`id` starts with `fk__`).
- **`physicalName → String`.** The relationship's API name, shown as API name in the UI: the name REST and JSON:API `?include=` and gRPC's include take. Plain SQL names no relationship. Derived server-side; clients must not transliterate the GraphQL alias.

---

### Domains, roles & users

#### `domains → [DomainType!]!`

All domains in the active org's tenant database. The tenant database is isolated at the schema level, so an org-admin's domain list contains only their org's rows.

#### `roles → [RoleType!]!`

Roles visible to the caller. An admin sees every role; a non-admin sees only roles with no `org_id` or roles belonging to their org.

#### `resolveOwners(refs: [String!]!) → [UserSummaryType!]!`

Resolve role IDs or user IDs to individual users. Used to expand `DataProduct.ownerRole`, `Domain.steward`, and `Column.visibleTo` into a human-readable list. Unknown refs are echoed back bare so the UI shows the raw ID rather than nothing.

---

### RLS rules

#### `rlsRules → [RLSRuleType!]!`

All row-level security rules. The underlying repository decrypts `filterExpr` at the boundary.

---

### Data products

#### `dataProducts → [DataProductType!]!`

All data products. Requires `data_product_read` capability.

---

### Tags

#### `tags → [TagType!]!`

All tag definitions, including their per-tag permitted parameter values.

#### `tagAssignments → [TagAssignmentType!]!`

All tag assignments across sources, tables, columns, and relationships.

---

### Materialized views

#### `mvList → [MVType!]!`

All materialized views with their runtime status: enabled/disabled, last refresh timestamp, row count, and last error.

---

### Cache

#### `cacheStats → CacheStatsType`

Cache statistics. Returns `storeType: "redis"` with full operational metrics when Redis is configured, including `skippedWrites`, the cache writes skipped because Redis had [no room for them](configuration.md#size-redis-for-large-graphql-answers), `storeType: "memory"` for the embedded fakeredis store, and `storeType: "noop"` when no cache is configured.

#### `cacheTableStats → [CacheTableStatType!]!`

Per-table cached entry counts. Empty when no cache store is configured.

#### `hotTables → [HotTableStatType!]!`

Tables Provisa is keeping a copy of, across two tiers: `hot` (mirrored into the response store for JOIN inlining) and `warm` (landed as an Iceberg copy). A table is in at most one tier.

#### `materializeStoreInfo → MaterializeStoreInfoType`

Identity of the durable materialization store: engine name, store DSN reference, MV count, and whether the store is instance-local (a local file like DuckDB or SQLite, which means each instance behind a load balancer keeps its own copy).

---

### System health

#### `systemHealth → SystemHealthType`

Engine connection status, worker pool counts, metadata DB pool state, cache mode, and liveness of every protocol listener (pgwire, gRPC, Arrow Flight, Bolt).

```graphql
query {
  systemHealth {
    engineConnected engineWorkerCount engineActiveWorkers
    metadataPoolSize metadataPoolFree metadataDialect
    cacheMode cacheConnected mvRefreshLoopRunning
    protocols { name status port }
  }
}
```

---

### Scheduled tasks

#### `scheduledTasks → [ScheduledTaskType!]!`

Scheduled triggers from config with runtime state. Each entry carries its cron expression, `kind` (`webhook` or `sql`), whether it is currently enabled, the last run timestamp (always `null`; the scheduler tracks it), and the next scheduled run time from APScheduler.

#### `textEmbeddings(tableId: Int) → [TextEmbeddingType!]!`

The embedding of each `natural_language` column the caller is served, or those of one table: its state, texts embedded of total, texts refused by the service, rate, time left, last finished run with what it added, changed and removed, model, service, and the error of a failed run. `canManage` says whether the caller may run or pause it.

---

### Data quality

#### `dqContractParse(checker: String!, contractText: String!) → DqContractType`

Parse raw contract text into the builder panel's editable rows. Called on every edit; a parse failure comes back as `error` rather than as a GraphQL error, because half-written text is normal while the operator is typing.

#### `dqCheckCatalog(checker: String!, dataset: String!) → DqCheckCatalogType`

The checks `checker` offers, scoped to the columns of `dataset`. The dataset is the contract's observed target, resolved the same way the scanner resolves it, so the offered checks match the columns the checker will really see.

#### `dqCheckDefinition(checker: String!, check: DqCheckBuildInput!) → DqCheckDefinitionType`

One check's text from the panel's editors. Server-side because the dialect has one implementation; a builder-made check and a hand-typed one must be indistinguishable.

#### `dqContractBuild(checker: String!, dataset: String!, checks: [DqCheckInput!]!) → DqContractTextType`

Serialize edited check rows back into contract text. The inverse of `dqContractParse`. Server-side for the same reason, so the panel cannot emit text the checker would refuse.

---

### Source previews

#### `neo4jPreview(sourceId: String!, cypher: String!) → QueryPreviewType`

Preview a Cypher projection on a Neo4j source: up to five rows and the column types the registration will carry. Failures come back as `error`.

#### `sparqlPreview(sourceId: String!, query: String!) → QueryPreviewType`

Preview a SPARQL SELECT on a SPARQL source: up to five rows, all columns as text.

---

### Kaggle

#### `kaggleTokenValid(token: String!) → Boolean!`

Live check against the Kaggle API. Returns `true` only when the token authenticates. Backs the token-gate step in the Kaggle source form.

#### `kaggleDatasets(token: String!, query: String = "", page: Int = 1) → [KaggleDatasetType!]!`

Search Kaggle's full public dataset catalog. Token-gated.

---

### Calendars

#### `calendars → [CalendarType!]!`

All registered snapshot-boundary calendar versions. Feeds the snapshot-schedule config picker and confirms which calendars a periodic MV may reference.

---

### Metrics

#### `metrics → [MetricType!]!`

All governed metric definitions. Fact-derived metrics carry `fromFact`.

---

### Schema version

#### `schemaVersion → String!`

SHA-256 hash of the current schema state (domains, table IDs, relationship IDs). The Apollo client reads this from the `X-Schema-Version` response header and refetches all active queries when it advances.

---

### AI helpers

#### `generateTableDescription(tableId: String, sourceId: String, schemaName: String, tableName: String, columns: [String!], domainId: String, domains: [String!]) → String!`

Use the configured LLM to generate a one-to-two sentence description of a table. Name the table one of two ways:

- `tableId` alone, for a registered table.
- `sourceId`, `schemaName`, `tableName` and `columns` together, for a table not yet registered. The Register table form and the table editor send these while a table is being created.

Any other combination of arguments is refused with a message naming the arguments given or missing. The caller needs `table_registration` and must be able to read the source: a source open to named domains is read by a caller who reaches one of them. A `tableId` that matches no registered table returns an instructional message.

`domains` is the domain filter's selection; the UI sends it when some domains are selected and not others. The table's domain must be one of them and one the caller reaches, or the request is refused and nothing is sent to the model. For a table not yet registered, `domainId` names the domain it is being registered in, and is required when `domains` is given.

#### `generateColumnDescription(columnName: String!, tableId: String, sourceId: String, schemaName: String, tableName: String, columns: [String!], domainId: String, domains: [String!]) → String!`

Use the configured LLM to generate a one-sentence description of a single column. The table is named as for `generateTableDescription`, and the same rights apply. The prompt lists the table's other columns from `columns`, or from the registered table's columns when `tableId` is given.

---

### Creation requests

#### `creationRequests → [CreationRequestType!]!`

Pending creation requests, visible to callers holding the relevant create capability. Used when a member without `create_relationship` or `create_view` submits a request that a rights-holder must approve. A relationship request is listed for the users whose `create_relationship` right reaches the domain of its source or target table, and for the user who made it.

### Approval hook

#### `approvalHook → ApprovalHookStatusType!`

Whether an [approval hook](security.md#abac-approval-hook) is in force (`configured`) and whether its scope is every registered table (`coversAll`). The table and source forms show it beside the approval flag. Requires `table_registration` or `source_registration`.

---

## Mutations

### Sources

#### `createSource(input: SourceInput!) → MutationResult`

Register a new data source. An id that exists is refused (`schema.source_id_taken`) after the definition checks and before anything is staged or written; changing a source is `updateSource`. Validates the connection before persisting. A rejected source leaves no vault entry behind. Stores credentials in the org vault and records the reference; the plaintext never lands in the database. Requires `source_registration` capability.

#### `updateSource(input: SourceInput!) → MutationResult`

Update an existing source's connection details, description, and config, then provision it again on the bound engine, rebuild the schemas and reconcile its landed tables, so a source saved under one engine is served by one swapped to since. Tears down and re-attaches the pgwire endpoint for file/SharePoint sources so a path change takes effect immediately. `approvalHook` left out keeps the stored flag; null is refused (`schema.source_setting_null`). Requires `source_registration`.

#### `deleteSource(id: String!) → MutationResult`

Remove a source and its vault entry. Drops the engine catalog and rebuilds schemas.

#### `renameSource(oldId: String!, newId: String!) → MutationResult`

Rename a source ID. A new ID that another source holds is refused (`schema.source_id_taken`) and nothing is written; renaming a source onto its own ID changes nothing.

#### `updateSourceCache(sourceId: String!, cacheEnabled: Boolean!, cacheTtl: Int) → MutationResult`

Enable or disable query result caching for a source, and set the TTL in seconds.

#### `updateSourceReplicate(sourceId: String!, replicate: Int) → MutationResult`

Set when a source's tables are served from their replicas: `null` Default, `-1` Never, `N` above 0 once a table passes N governed statements per interval, `0` Always. A table with no value of its own inherits it. Refused when it would pair `load_protected` with `-1`, or leave a `ttl` table that it replicates without a `cache_ttl`. Requires `source_registration`.

#### `updateSourceLoadProtection(sourceId, loadProtected, offPeakWindow, offPeakTz) → MutationResult`

Mark a source load-protected (scheduled-refresh-only). Requires at least one gate (off-peak window, cache TTL cadence, or a probing change signal), or the call fails.

#### `updateSourceNaming(sourceId: String!, gqlNamingConvention: String) → MutationResult`

Set the per-source GraphQL naming convention.

#### `updateSourceAllowedDomains(sourceId: String!, allowedDomains: [String!]!, approvalHook: Boolean) → MutationResult`

Set which domains may use a source (empty list = unrestricted) and, when `approvalHook` is given, whether its tables require approval from the [approval hook](security.md#abac-approval-hook). Requires `source_registration`.

#### `stageKaggleDataset(token, owner, ref, idPrefix) → KaggleStageResultType`

Download and unzip a Kaggle dataset onto local disk. Returns the staged directory path; the caller then creates one `files`-type source pointing at it. SQLite-bearing bundles are rejected whole. Requires `source_registration`.

#### `refreshKaggleSource(sourceId: String!, token: String!) → MutationResult`

Re-fetch a Kaggle-derived source's dataset in place. Skips the download if Kaggle has nothing newer than what is on disk. Requires `source_registration`.

#### `refreshSourceStatistics(sourceId: String!) → MutationResult`

Run `ANALYZE` on all registered tables for a source. Improves join-order and broadcast decisions for federated queries.

---

### Tables

#### `registerTable(input: TableInput!) → MutationResult`

Register a new table (or view) into a domain, with every setting the input carries, among them `gqlNamingConvention`, `roleTtl`, `replicate`, `writeGrants`, `cacheTtl`, `pagination`, `region`, `rowRules` and `draft`, in one transaction, so a refusal of any one registers nothing. Requires `table_registration` capability and membership in the target domain; carrying `writeGrants` also requires `masking_config` there. A caller lacking `create_relationship` who submits a view is queued as a creation request for a rights-holder to approve.

#### `registerTables(inputs: [TableInput!]!) → [TableRegistrationOutcome!]!`

Register several tables in one action. Each input is registered by `registerTable`, with the same rights and checks as registering it alone. Each outcome names its table (`tableName`) and carries the answer of that table's registration (`result`). A table that a check refuses gets that refusal as its result, and `registerTables` still registers the others.

#### `updateTable(input: TableInput!) → MutationResult`

Update an existing table's alias, description, column metadata, MV settings, live-delivery config and the settings the input carries (`gqlNamingConvention`, `roleTtl`, `replicate`, `writeGrants`, `cacheTtl`, `pagination`, `region`, `rowRules`, `approvalHook`, `draft`), in one transaction, so a refusal of any one saves nothing. A setting left out, of the table or of one of its columns, keeps its stored value. Null, or an empty list, clears it; null for a setting that cannot be empty (`enableAggregates`, `materialize`, `approvalHook`) is refused (`schema.table_setting_null`). Requires `table_registration`.

The input carries the `version` the table was read at (the `version` field of `tables`). The update is refused, and stores nothing, when it names no version (`schema.version_missing`) or when the table changed after that version (`schema.version_stale`, whose `params.changed` names what changed). A change to the table's write grants refuses only an update that carries `writeGrants`. The answer's `params.version` is the version to send with the next update.

#### `deleteTable(id: Int!) → MutationResult`

Delete a registered table. Looks up the table's domain for the domain gate before deleting.

#### `updateTableCache(tableId: Int!, cacheTtl: Int) → MutationResult`

Override the cache TTL for one table.

#### `updateTableReplicate(tableId: Int!, replicate: Int) → MutationResult`

Set when one table is served from its replica. `null` = inherit the source's value. Same values and refusals as `updateSourceReplicate`. Requires `table_registration`.

#### `updateTableLoadProtection(tableId, loadProtected, offPeakWindow, offPeakTz) → MutationResult`

Override load protection for one table. `null` for `loadProtected` inherits the source default. Validates the effective (table → source) gate combination.

#### `updateTableNaming(tableId: Int!, gqlNamingConvention: String) → MutationResult`

Set the per-table GraphQL naming convention.

#### `deployViewToDb(tableId: Int!) → MutationResult`

Promote a virtual Provisa view to a real database view on its underlying native source.

#### `forceRegen(tableId: Int!, reason: String!) → MutationResult`

Recompute a table's landed rows on demand, bypassing the normal change gate. `reason` is a required audit annotation. Refused for live-federated tables (no landed rows).

#### `invalidateFileSource(tableId: Int!) → MutationResult`

Force a SQLite file-connector table's next access to re-sync from disk.

#### `registerEntity(input: EntityInput!) → MutationResult`

Sugar for registering a dimension/hub entity. Lowers to a (bitemporal, when historized) MV and calls `registerTable`.

#### `registerFact(input: FactInput!) → MutationResult`

Sugar for registering a star-schema fact. Lowers to an aggregate MV, creates dimension relationships, and auto-registers fact measures as governed metrics.

---

### Relationships

#### `createRelationship(input: RelationshipInput!) → MutationResult`

Create a relationship. The gate checks the source table's domain (not the target's). A cross-domain edge is stored with `needsReview: true`. A caller lacking `create_relationship` is queued as a creation request. Junction (many-to-many) edges require matching key-list lengths. Refused before anything is written: an id that exists (`schema.relationship_id_taken`); a table name that resolves to no registered table or to more than one (`schema.relationship_unknown_source`, `_target`, `_junction`, `schema.relationship_ambiguous_table`); a Cypher alias or a GraphQL alias another relationship of the same source table holds (`schema.relationship_alias_taken`, `schema.relationship_graphql_alias_taken`). A table is named by its virtual name: its alias when it has one.

#### `updateRelationship(input: RelationshipInput!) → MutationResult`

Change an existing relationship, with the same checks as `createRelationship`. An id no relationship holds is refused (`schema.relationship_not_found`). A change needs the right itself; it is never queued as a request.

A save that re-homes key columns between a Property and a Class can take `pii` off them. It is then refused with `tag.move_loses`, and `params.columns` lists each column with the tags it `loses` and `gains`. Save again with `confirmTagLoss` naming every lost tag, or with `carryTags: true` to put them on the term each column moves to.

#### `deleteRelationship(id: String!, confirmTagLoss: [String!], carryTags: Boolean) → MutationResult`

Delete a relationship by ID and rebuild schemas. A delete that re-homes key columns takes the same `confirmTagLoss` and `carryTags` as a save.

---

### Domains

#### `createDomain(input: DomainInput!) → MutationResult`

Create a domain. An id that exists is refused (`schema.domain_id_taken`). Reserved segment words (`tables`, `relationships`, and other URI path segments) are rejected, as is the wildcard literal `*`. Requires `org_settings` capability.

#### `deleteDomain(id: String!) → MutationResult`

Delete a domain. Requires `org_settings`.

#### `updateGqlNamingConvention(convention: String!) → MutationResult`

Set the global GraphQL naming convention and rebuild schemas for all roles. Only recognized convention names are accepted.

---

### Roles

#### `createRole(input: RoleInput!) → MutationResult`

Create a role with capabilities, domain access, optional rate limits, and an optional parent role. Validates that the parent exists and that the parent chain is cycle-free. After the definition checks, an id that exists is refused (`schema.role_id_taken`). Requires `user_management`.

#### `updateRole(input: RoleInput!) → MutationResult`

Change an existing role, with the same checks as `createRole`. An id no role holds is refused (`schema.role_not_found`). Redefining a role is an act in every domain it reaches.

#### `deleteRole(id: String!) → MutationResult`

Delete a role. Fails if other roles inherit from it; reparent those first. Requires `user_management`.

---

### RLS rules

#### `upsertRlsRule(input: RLSRuleInput!) → MutationResult`

Create or update a row-level security rule. The filter expression is validated at save time against the target table's or domain's columns so a rule the admin cannot query is refused with the reason rather than silently failing at query time. Requires `masking_config`.

Targets are mutually exclusive: set `tableId` for a table-level rule, `domainId` for a domain-level rule, or `actionName` for a tracked function/webhook.

#### `deleteRlsRule(roleId, tableId, domainId, actionName) → MutationResult`

Delete an RLS rule. Requires `masking_config`.

---

### Data products

#### `createDataProduct(input: DataProductInput!) → MutationResult`

Create a data product. An id that exists is refused (`schema.data_product_id_taken`). Requires `data_product_rw` capability.

#### `updateDataProduct(input: DataProductInput!) → MutationResult`

Change an existing data product. An id no product holds is refused (`schema.data_product_not_found`). Requires `data_product_rw`.

#### `deleteDataProduct(id: String!) → MutationResult`

Delete a data product. Requires `data_product_rw`.

---

### Tags

#### `createTag(input: TagInput!) → MutationResult`

Create a tag definition. An id that exists is refused (`schema.tag_id_taken`). System tags and derived tags cannot be redefined. `appliesTo` must be a non-empty subset of `["source", "domain", "table", "column", "relationship", "command", "command_column", "product", "term", "rls_rule", "role", "metric", "agent", "document", "section"]`.

#### `updateTag(input: TagInput!) → MutationResult`

Change an existing tag definition, with the same checks as `createTag`. An id no tag holds is refused (`schema.tag_not_found`).

#### `deleteTag(id: String!) → MutationResult`

Delete a tag. Refuses system and derived tags.

#### `assignTag(input: TagAssignmentInput!) → MutationResult`

Assign a tag to a source, table, column, relationship, or command. Enforces the tag's field policies (`reason_policy`, `expires_policy`) and, for a parameterized tag, checks the parameter value against the tag's permitted list.

`pii` can also go on a glossary term, so every column that means it carries the tag, columns registered later included. Set `objectType: "term"` and `termId`:

```graphql
mutation { assignTag(input: {tagId: "pii", objectType: "term", termId: 12}) { success code params } }
```

On a column, `alsoTerm: true` puts the tag on the column's term instead. The result's `params.covers` says how many columns the tag reaches: for a column, how many other columns its term holds; for a term, how many it holds. Refused: a tag other than `pii` on a term (`tag.not_on_terms`), a term that isn't a Property (`tag.term_not_property`), a draft term (`tag.term_not_live`, "Define *term* to mark it"), and, with `alsoTerm`, a key column (`tag.key_column`) or a column with no term (`tag.column_has_no_term`). A column marked directly needs a reason.

#### `unassignTag(input: TagAssignmentInput!) → MutationResult`

Remove a tag assignment, from a term too (`objectType: "term"`, `termId`). Removing `pii` from a column that carries it through its term is refused (`tag.inherited_from_term`). Unmark the term, or move the column to a term that matches what it holds.

#### `upsertTagParamValue(input: TagParamValueInput!) → MutationResult`

Add or re-describe a permitted parameter value for a parameterized tag. The permitted-values list is closed: every assignment must name a value from it.

#### `deleteTagParamValue(tagId: String!, value: String!) → MutationResult`

Remove a permitted value. Refused while any assignment still carries it, because those assignments would name a type the list no longer admits.

---

### Metrics

#### `createMetric(input: MetricInput!) → MutationResult`

Create a governed metric definition. A name that exists is refused (`schema.metric_name_taken`). The expression must parse under sqlglot and contain at least one aggregate function. Regenerates all metric-composed views that reference this metric. Requires `table_registration`.

#### `updateMetric(input: MetricInput!) → MutationResult`

Replace an existing metric's definition, with the same checks as `createMetric`. A name no metric holds is refused (`schema.metric_not_found`). Saving it needs the domains of the new expression and of the definition it replaces.

#### `deleteMetric(name: String!) → MutationResult`

Delete a governed metric. Rebuilds schemas. Requires `table_registration`.

---

### Calendars

#### `createCalendar(input: CalendarInput!) → MutationResult`

Create or replace a versioned snapshot-boundary calendar. Validated by constructing the in-memory `Calendar` before persisting. It fails on an unknown base system, bad time zone, or bad fiscal anchor.

#### `deleteCalendar(name: String!) → MutationResult`

Delete a calendar (all versions). Refused when any materialized view references it.

---

### Materialized views

#### `refreshMv(mvId: String!) → MutationResult`

Trigger a manual refresh of a materialized view. Coordinates across the fleet when the MV consistency mode is `shared`.

#### `toggleMv(mvId: String!, enabled: Boolean!) → MutationResult`

Enable or disable a materialized view.

---

### Cache

#### `purgeCache → MutationResult`

Purge all cached query results.

#### `purgeCacheByTable(tableId: Int!) → MutationResult`

Purge cached results for one table.

---

### Scheduled tasks

#### `createScheduledTask(id, name, cron, kind, webhookName, argsJson, sql) → MutationResult`

Create a scheduled trigger, either a webhook call or a SQL statement, and register it live in APScheduler. `kind` is `"webhook"` or `"sql"`.

#### `deleteScheduledTask(taskId: String!) → MutationResult`

Remove a scheduled trigger from config and the live scheduler.

#### `toggleScheduledTask(taskId: String!, enabled: Boolean!) → MutationResult`

Enable or disable a scheduled task in the config file.

#### `runTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

Starts a refresh of the column's embeddings in the background. Refused while the column is paused. Requires `table_registration` in the table's domain.

#### `pauseTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

Pauses the column's embedding, stopping a run under way. A pause is kept across a restart. Requires `table_registration` in the table's domain.

#### `resumeTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

Resumes the column's paused embedding and runs it. Requires `table_registration` in the table's domain.

---

### Data quality

#### `dryRunDqContract(sourceId: String!, contractText: String!) → DqDryRunType`

Run a contract against the live table and return outcomes without landing anything. A mutation rather than a query because it costs a real scan. What it proves is whether the dataset identifier resolves to the governed table the operator intends.

#### `runDqCheckNow(schemaName: String!, tableName: String!) → MutationResult`

Fire a checker table's poll job immediately. Lands rows the normal way, so results persist and the DQ history shows the new scan.

---

### Schema maintenance

#### `rebuildSchemas → MutationResult`

Rebuild the in-memory schema from database state. Useful after external database changes.

---

### Creation requests

#### `approveCreationRequest(requestId: Int!) → MutationResult`

Approve a creation request: the same rule, refusals and admin-trail entries as `POST /admin/creation-requests/{id}/approve`. The requester cannot approve their own request and one user's approval counts once. The approval that completes the request's count creates what it asks for; `params.status` is `executed` when this one did, otherwise `pending`, and `params.waitingOn` lists the domains a relationship request still waits on.

#### `executeCreationRequest(requestId: Int!) → MutationResult`

Carries out a creation request that has had its approvals (relationship, view, table, source or webhook) through the code the direct mutation uses. Refused with `requests.approvals_incomplete` until the request's required approvals are met (one, or two for a relationship) by users other than the requester; a relationship request is also refused with `requests.waiting_on_domains` while a domain it touches has no approver. Approvals are given through `POST /admin/creation-requests/{id}/approve`, and the approval that completes the count performs the creation, so this mutation serves to retry a creation that failed. A failed creation leaves the request pending and answers with the failure's own code.

#### `rejectCreationRequest(requestId: Int!, reason: String!) → MutationResult`

Reject a queued request with an actionable reason. `reason` is required. A relationship request may be rejected by any user who could approve it. The author of a request of any other type may take it back; that is recorded on the admin trail as a withdrawal.

---

### Query compilation

#### `compileQuery(input: CompileQueryInput!) → [CompileQueryResult!]!`

Compile a data-plane GraphQL query against a role's schema and return the full routing decision: semantic SQL, engine SQL, direct SQL, route, enforcement metadata (RLS filters applied, columns excluded, masking applied), and compiled Cypher. Returns one result per root field in the query.

```graphql
mutation {
  compileQuery(input: {
    role: "analyst"
    query: "{ orders { id customer_id total } }"
  }) {
    sql
    semanticSql
    engineSql
    route
    routeReason
    enforcement {
      rlsFiltersApplied
      columnsExcluded
      maskingApplied
    }
  }
}
```

`CompileQueryInput` fields:

| Field | Type | Description |
|-------|------|-------------|
| `query` | `String!` | Data-plane GraphQL query to compile |
| `role` | `String!` | Role whose schema to compile against |
| `variables` | `JSON` | Variable bindings |
| `flatSql` | `Boolean` | Return a single flattened SQL string instead of a semantic/engine pair |
| `flatCypher` | `Boolean` | Flatten the Cypher output |
| `nodeOnlyCypher` | `Boolean` | Emit node-only Cypher (no edge patterns) |

---

## Key input types

### `SourceInput`

| Field | Type | Notes |
|-------|------|-------|
| `id` | `String!` | Source identifier |
| `type` | `String!` | Connector type (e.g. `postgres`, `files`, `openapi`) |
| `host` | `String` | |
| `port` | `Int` | |
| `database` | `String` | |
| `username` | `String` | |
| `password` | `String` | Plaintext or `${secret:NAME}` reference |
| `path` | `String` | File-system path for file/CSV sources |
| `federationHintsJson` | `String` | JSON object for warehouse extras (Snowflake warehouse/role, Databricks http_path) |
| `changeSignal` | `String` | `ttl` \| `probe` \| `ttl_probe` |
| `loadProtected` | `Boolean` | Scheduled-refresh-only |
| `offPeakWindow` | `String` | `HH:MM-HH:MM` maintenance window |
| `offPeakTz` | `String` | IANA time zone |
| `cdc` | `SourceCdcConfigInput` | Kafka CDC transport config, including how its schema registry is reached (see [Schema registry authentication](subscriptions.md#schema-registry-authentication)). `schemaRegistryPassword` and `schemaRegistryToken` are returned as vault references, never as credentials. |

### `TableInput`

The core table registration input. Key fields beyond the basics:

| Field | Notes |
|-------|-------|
| `materialize` | Land a copy in the materialization store |
| `mvRefreshInterval` | Seconds between refreshes |
| `mvPersist` | `replace` \| `append` \| `upsert` |
| `mvIncremental` | Incremental maintenance |
| `mvHoldOnFailingChecks` | Hold on failing checks: a refresh is aborted, and the view keeps its previous copy, while a checker table scanning one of its inputs failed its latest run |
| `businessKey` | Columns that identify the same thing across versions; declared with `validTime` and `recordedTime`, all three or none |
| `validTime` | Column holding the date the business gives the record |
| `recordedTime` | Column holding when this version was entered or changed |
| `mvCalendar` | Snapshot calendar name |
| `mvGrain` | Snapshot grain: `daily`, `weekly`, `monthly`, `annual`, or custom `3WE` / `LFR` |
| `viewSql` | SQL for a derived view |
| `viewMetrics` | Declarative metric-composed view spec; mutually exclusive with `viewSql` |
| `computedColumns` | The table's [computed columns](modeling.md#computed-columns), `[{ name, expression }]`, checked on save |
| `freshnessGate` | Whether each read checks that the replica is fresh first; `null` inherits the source's value |
| `dqContract` | YAML/JSON data quality contract text |
| `queryTemplate` | Cypher for a Neo4j table |
| `live` | Live delivery config for SSE/Kafka push |
| `discover` | Infer columns from the live source at registration time |
| `gqlNamingConvention` | Per-table GraphQL naming convention; `null` inherits. Left out, a new table inherits and an update keeps the stored one |
| `roleTtl` | The whole role-to-TTL list, `[{ role, ttl }]` |
| `replicate` | When the table is served from its replica; `null` inherits the source's value |
| `mdmMapping` | The table is a [canonical MDM crosswalk table](entity-resolution.md#the-canonical-mdm-crosswalk-table), read by every entity it names. A save without one of its columns is refused, naming the column |
| `writeGrants` | The table's whole set of write restrictions; requires `masking_config` |
| `draft` | `false` releases the table; a registration otherwise starts as draft |
| `cacheTtl` | The table's own Cache TTL; `null` has none of its own |
| `pagination` | The table's declared paging; `null` declares none |
| `region` | Where the table's data lives; on an update a different one moves it, judged as `setTableRegion` judges it |
| `rowRules` | Row rules of the table (`RLSRuleInput`), saved with it; requires `masking_config` |

### `RelationshipInput`

| Field | Notes |
|-------|-------|
| `id` | Relationship identifier |
| `sourceTableId` | Virtual table name (alias if set, else table name) |
| `targetTableId` | Virtual table name; empty for computed relationships |
| `sourceColumn` | Join column on the source side |
| `targetColumn` | Join column on the target side |
| `cardinality` | `one-to-one` \| `one-to-many` \| `many-to-one` \| `many-to-many` |
| `alias` | Cypher edge label (e.g. `WORKS_FOR`) |
| `graphqlAlias` | GraphQL field name on the source type |
| `viaTable` | Junction table name for many-to-many edges |
| `recordCandidate` | Also write an `accepted` relationship_candidates row |

---

## Example: registering a table

```graphql
mutation {
  registerTable(input: {
    sourceId: "sales-pg"
    domainId: "sales"
    schemaName: "public"
    tableName: "orders"
    alias: "orders"
    columns: [
      { name: "id", visibleTo: ["public"], isPrimaryKey: true }
      { name: "customer_id", visibleTo: ["public"] }
      { name: "total", visibleTo: ["public"] }
    ]
  }) {
    success
    message
    code
  }
}
```

## Example: creating an RLS rule

```graphql
mutation {
  upsertRlsRule(input: {
    tableId: "orders"
    roleId: "regional-analyst"
    filterExpr: "region = '{{user.region}}'"
  }) {
    success
    message
  }
}
```
