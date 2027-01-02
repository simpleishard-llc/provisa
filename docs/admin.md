# Admin API

The admin API is a Strawberry GraphQL endpoint at `POST /admin/graphql`. It requires a superuser or admin role and is separate from the data GraphQL endpoint.

## Authentication

Pass your credentials in the `Authorization` header using the standard Provisa auth provider:

```yaml
Authorization: Bearer <token>
```

Admin access is governed by the `admin` capability assigned to a role.

### Personal access tokens

A personal access token is accepted anywhere a bearer token is, this endpoint included. You issue and revoke your own, because a token is its holder's own credential. That's why it lives on your profile in the admin UI, beside leaving an org and deleting your account. An administrator never mints a token on someone else's behalf.

| Route | Effect |
| ------- | -------- |
| `POST /auth/tokens` | Mint a token for the caller. Body: `name`, `scopes` (the roles the token may act as, at least one), optional `expires_in_days` (1–366). The response is the only place the secret ever appears |
| `GET /auth/tokens` | The caller's active tokens in this org: display prefix, name, lifecycle timestamps, and the hash that identifies a token for revocation. Never a working credential |
| `DELETE /auth/tokens/{token_hash}` | Revoke one of the caller's tokens. 404 when it is not theirs or already revoked |

A token's `scopes` are role names. Each must be a role you hold when you issue it; a scope you don't hold is refused and recorded as a security event, and a token with no scopes isn't issued. The token acts only as a scope you still hold, on every protocol: it never reaches another of your roles, and a scope whose role you lose stops working. Revocation also happens implicitly. Removing a user's org membership revokes their tokens for that org. See [Security Model](security.md#personal-access-tokens) for the credential itself.

## Capabilities

### Config Management

Download the current running config:

```http
GET /admin/config
```

Returns the full `config.yaml` as a YAML file. Upload a new config:

```http
PUT /admin/config
```

Provisa validates the YAML, reloads catalogs, and regenerates schemas. The change reaches every worker of a running server [within the propagation interval](environments.md#changing-the-model-of-a-running-server). In production, [deploy the change and restart](environments.md#changing-a-production-model).

### Runtime Settings

Read and write runtime platform settings without editing the config file:

```http
GET  /admin/settings
PUT  /admin/settings
```

The settings surface covers large-result redirect, default sampling and row limit, response-cache TTL, naming convention, relationship FK auto-tracking, materialization-store DSN, federation-engine memory (`jvm_heap_gb`, `query_max_memory`, `query_max_memory_per_node`, `query_max_total_memory`, `fault_tolerant_execution`, `fault_tolerant_task_memory`, `exchange_spool_dir`), and the full OpenTelemetry tracing-pipeline tuning surface. Remote-GraphQL traversal limits and warm-tier/read-cache settings are also exposed.

The **Connector servers** card names, for each connector with a bundled server (File Crawler, SharePoint, Salesforce, ServiceNow, Cloud Inventory, Splunk, AskAmerica), a folder holding a server bundle built for this host (`connectors.<connector>.bundle_dir`, environment variable `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`). Empty, the connector's server is fetched from the pinned `simpleishard-llc/calcite` release. Set, the folder is used as it is: its launcher must be at `bin/pgwire-<connector>`, and a folder without it stops that connector's server from starting with an error naming the setting; the release is never fetched in its place. The setting is read each time a connector's server starts.

**Decimals in JSON.** `responses.exact_decimals`, on the **Responses** card of Admin → Settings, says how a decimal is written in a JSON answer. It is off as shipped.

| `responses.exact_decimals` | `numeric(10,2)` holding 12.5 | What a client does |
| --- | --- | --- |
| off | `12.50` | Reads it as a number. A client that reads numbers as doubles, as JavaScript does, rounds it past about 15 digits. |
| on | `"12.50"` | Reads the exact digits, and converts the string where it needs a number. |

The digits are the same either way: the ones PostgreSQL writes, with the zeros of the column's scale and no exponent. `NaN` and the infinities are strings under both. The form applies to GraphQL, `/data/sql`, Cypher over HTTP, REST, JSON:API and the event streams, at the top level and inside nested objects and lists. The GraphQL schema and the OpenAPI documents declare a decimal `Float` or `number` when the setting is off, and `String` or `string` when it is on, so clients generated from them need generating again after a change.

These keep their own form:

- OData and RDF write the form their standards name.
- gRPC, Bolt, Arrow Flight and pgwire don't answer in JSON and are unchanged.
- JSON your own SQL builds (`to_json`, `json_build_object`, `json_agg`) is PostgreSQL's.
- An MCP tool result spells a decimal as its nearest double while the setting is off.
- A node or relationship that a Cypher query returns whole (`RETURN n`) writes its properties as numbers under both. `RETURN n.amount` follows the setting.

A change applies to the next request, and no answer cached under one value is given under the other. Admin → Settings asks you to confirm it. Where nobody signs in (`auth.provider: none`), set it in the config file or with `PROVISA_EXACT_DECIMALS`:

```yaml
server:
  responses:
    exact_decimals: true
```

The security posture, `security.mode` (`standard` | `high`), is applied on restart:

```http
GET  /admin/security
PUT  /admin/security
```

AI model assignments, the embedding and vector-model registry, and the NL rate limit take effect on the next request, with no restart:

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Hugging Face hub address.** `embedding.hub_endpoint` names the Hugging Face hub a local embedding model is downloaded from. Its default is `https://huggingface.co`. Behind a firewall, set it to a mirror inside your network. It sits on the Network and TLS card of Admin → Settings, and you can also set it with the `HF_ENDPOINT` environment variable or under `embedding.hub_endpoint` in the config file:

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

A value saved in Admin → Settings wins over `HF_ENDPOINT`, which wins over the config file. The setting is read at each model download, so a change applies to the next one with no restart. A model already downloaded and loaded is not fetched again while the server runs.

**A model whose library is missing stops the start.** Every install carries sentence-transformers, the library a `huggingface` embedding model runs on. Without it, a config file that registers a `huggingface` model in `vector_models` stops the start, and the error names the model:

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

Install the extra it names, adding `--extra-index-url https://download.pytorch.org/whl/cpu` on Linux, or remove the model from `vector_models`. The check runs whether or not the model is enabled.

The admin encryption tab derives its provider list live from the encryption registry; unavailable providers appear but are not selectable.

`GET`/`HEAD /health` and `GET /setup/status` never require authentication. They skip the `Authorization: Bearer` requirement even when an auth provider is configured.

### Federation Engine

Read or change which engine the deployment uses:

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` returns the active engine key and the config fields it needs. `PUT` accepts a body with `engine` (the key) and any engine-specific fields; the selection persists to the platform config and binds on the next service restart.

### Relationship Editor

List relationships:

```graphql
query {
  relationships {
    id
    sourceTableId
    targetTableId
    sourceColumn
    targetColumn
    cardinality
    materialize
  }
}
```

Create a relationship. An id that exists is refused; a relationship is changed with `updateRelationship`, which takes the same input:

```graphql
mutation {
  createRelationship(input: {
    id: "orders-to-customers"
    sourceTableId: "orders"
    targetTableId: "customers"
    sourceColumn: "customer_id"
    targetColumn: "id"
    cardinality: "many_to_one"
  }) {
    success
  }
}
```

Declare a junction-backed relationship:

```graphql
mutation {
  createRelationship(input: {
    id: "pets-bonded-pair"
    sourceTableId: "pets"
    targetTableId: "pets"
    sourceColumn: "id"
    targetColumn: "id"
    cardinality: "one-to-many"
    viaTable: "pet_companions"
    viaSourceColumn: "pet_id"
    viaTargetColumn: "companion_pet_id"
    viaTypeColumn: "companion_type"
    viaTypeValue: "bonded pair"
    viaLabelSource: "column"
  }) {
    success
  }
}
```

You declare an associative table as an edge; Provisa never discovers one. `viaTable` names a registered table. Its two key columns carry the edge, and every other column becomes an attribute of the relationship, filterable like any field. `viaTypeColumn` / `viaTypeValue` split one junction table into several edge types. For example, rows of `pet_companions` whose `companion_type` is `bonded pair`, `littermate` or `shares enclosure` give three distinct relationships over the same pair of tables.

`viaLabelSource` says where the exposed name comes from, and Cypher gets each form in upper snake case. `column` uses `viaTypeValue` (`BONDED_PAIR`), `table` uses the junction table's own name (`PET_COMPANIONS`), and `fixed` uses the declared `alias`. A junction table declared this way is an edge. Provisa drops it from the node labels, so it never appears as a node pill in the graph UI.

Relate two tables with a code resolver. A code `@query` decides which rows match (see [code resolvers](code-sources.md#code-resolvers)). Provisa keeps a materialized view of the matches, a junction relationship through it (Cypher's edge), and two plain relationships to and from it (GraphQL's levels), saved, changed and retired as one:

```graphql
mutation {
  createCodeResolver(input: {
    id: "store_regions"
    resolver: "stores_in_regions"
    sourceTable: "stores"
    sourceColumn: "id"
    sourceMatch: "store_id"
    targetTable: "regions"
    targetColumn: "id"
    targetMatch: "region_id"
  }) {
    success
    message
  }
}
```

`updateCodeResolver` takes the same input and changes the set. `retireCodeResolver(id: "store_regions")` retires the view and its three relationships. `codeResolvers` lists the sets in service. Each relationship of a set carries its id in `codeResolver`, and `updateRelationship`, `deleteRelationship`, `updateTable`, `deleteTable` and `setTableDraft` refuse an object of a set, naming it.

### Relationship Discovery

The discovery dialog on the Relationships page finds structural join candidates from your tables' column names and foreign key declarations, then ranks them by evidence strength. Run it over a domain, a table or the whole estate.

A run works through every pair of columns it finds within the selected domains. Each pair is answered and scored. The only pairs left out are those already registered as a relationship and those an earlier run marked not to recommend again. No other rule drops a pair from the results.

Each row shows four numbers. Key match is the key-value overlap: the share of one column's distinct values found in the other's. This measure runs as one governed query per pair through Provisa's access pipeline. Your role's row rules, masks and redaction apply. Only the check that a join follows an approved relationship is waived for these candidate queries, since the candidate pair has no relationship yet. A pair whose tables your role cannot read is left unscored and says why; it does not stop the rest of the run.

Confidence is the model's own rating, empty where the model did not name the pair. Jev is Jev's re-score, empty where no Jev key is configured. Score is the geometric mean of the numbers a pair has, so a strong no from the model or from Jev pulls a strong key match down. Score alone orders the list and decides which rows start ticked to accept. Two kinds of row never start ticked: one scored by its key match alone, and a likely coincidence, where both columns are their own tables' integer ids (`id` or `<table>_id`), every value read is distinct, and the model did not name the pair. Two tables whose ids both count up from 1 overlap this way without any relationship between them.

The result is a standard list. By default it shows pairs with a Score of 10% or above, and every column has its own filter, from score and cardinality to the matching column names. Change the Score threshold or any other filter to refine the view. Each row shows what the evidence found; a steward accepts a candidate to register it as a relationship, or rejects it to keep it off future runs.

**Scoping.** Discovery works within the domains currently selected in the domain filter. What it checks and what it proposes are limited to those domains.

**API.** Start a run:

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

Accept a candidate:

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### Schema Introspection

Browse published tables across all sources:

```graphql
query {
  tables {
    id
    sourceId
    columns {
      columnName
      unmaskedTo
    }
    writeGrants {
      role
      operation
      columns
      rows
      check
      presets { column source name value }
    }
  }
}
```

### Column dependency check

Before saving a table edit that renames a column's SQL alias or drops a column, ask what else
references it:

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

Renaming an alias breaks every artifact written against the exposed name: views, MVs, metric expressions, RLS predicates and DQ contracts. Dropping a column breaks those too, plus the artifacts that store the physical `column_name`, which are relationships, glossary bindings and tag assignments. `breaksOn` says which. The Tables page runs this check on save and shows the result as an advisory dialog. [Lineage](lineage.md) explains what the query covers and what it can't.

### View Management

Register a materialized view:

```graphql
mutation {
  registerTable(input: {
    viewSql: "SELECT o.id, o.amount, c.name FROM orders o JOIN customers c ON o.customer_id = c.id"
    mvRefreshInterval: 300
    materialize: true
  }) {
    success
  }
}
```

Trigger a manual refresh:

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### Graph Source Registration

Register a Neo4j or SPARQL source and its tables with the admin GraphQL API, as the Sources and Register Table forms do. Each table carries the query that produces its rows.

**Neo4j:**

```graphql
# 1. Register the Neo4j source
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7473
    database: "neo4j"
    username: "reader"
    password: "${secret:graph_password}"
    federationHintsJson: "{\"use_https\": \"true\"}"
    cacheTtl: 300
  }) {
    success
    message
  }
}
```

`use_https` is the form's HTTPS checkbox. Left out, requests and the login they carry go over plain http. A source declared in the configuration takes it under `federation_hints`, or an `https://` address as its `base_url`, but not both.

```graphql
# 2. Preview a Cypher query (validates scalar projections)
query {
  neo4jPreview(
    sourceId: "graph"
    cypher: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
  ) {
    rows
    columns { name dataType }
    error
  }
}
```

```graphql
# 3. Register a table
mutation {
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "people"
    queryTemplate: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "age", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

**SPARQL:** the same calls with `type: "sparql"`, the endpoint URL as `host`, and a `SELECT` query as the table's `queryTemplate`. Its preview is `sparqlPreview(sourceId, query)`.

An `updateSource` that changes the address or login moves every table already registered on the source. None is registered again.

Once registered, tables appear in the GraphQL schema and are queryable like any other source.

### Hasura / DDN Import

Convert an existing Hasura v2 or Hasura DDN project into Provisa config through the admin UI (Admin → Migrations) or API, without anything landing until you approve it.

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**Preview** converts the uploaded archive and returns the proposed `config_yaml`, a list of warnings, and a summary of what was found (source, domain, table, column, role, relationship, and RLS counts). Nothing is written to the tenant database. Request body:

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` is `"auto"` (detected from the archive structure), `"hasura_v2"`, or `"ddn"`.

**Apply** loads the YAML you reviewed, and edited if you chose to, into the acting org. It uses the same hot-reload path as `PUT /admin/config`. Request body: `{"config_yaml": "<yaml string>"}`.

Preview never caches the converted YAML server-side; apply takes the YAML you supply, so what is applied is exactly what was reviewed.

### Apache Ossie Interchange

Provisa interoperates with Apache Ossie (incubating) as an import/export boundary.

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**Export** (`GET /admin/ossie`) builds the Ossie YAML document from the live governed model on every request. Nothing is cached, so the document is never stale. The response is `text/yaml` with a `Content-Disposition: attachment` header. The document is one model with `version`, `name`, `datasets`, `relationships` and `metrics` at its root. Tables become `dataset` objects, columns become `field` objects, and relationships map to Ossie `relationship` objects. A model with no table is refused with a `422`.

**Import** (`POST /admin/ossie/import`) accepts an Ossie YAML or JSON document and detects the format itself. It parses the document and returns proposed table, relationship and metric registrations as a JSON object. Nothing is registered. It reads only the flat document shape, and a document that wraps its model in `semantic_model` is refused. In the admin UI, the review screen lets you accept or trim proposals before anything changes.

### Object Storage

An org administrator reads the org's storage footprint:

```http
GET  /admin/org-storage
```

`GET` reports how much of the platform storage allowance the org uses.

A platform administrator assigns an organization's own store:

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` registers the org's own storage DSN (encrypted at rest). `GET` never returns it. Once set, the org's materializations land in its own bucket and are no longer counted against the platform allowance. Sending `storage_url: null` clears it and moves the org back to the platform store.

### Org Encryption

Set or rotate the org's at-rest encryption key:

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` returns the key's fingerprint, id and provenance, and never key material. `PUT` sets or rotates the key. Supply `key_b64` (32 raw bytes, base64-encoded) to bring your own key, or omit it and Provisa generates one. There is no delete, because retiring the last key would leave every payload it wrapped unreadable.

## GraphiQL

The admin API ships with GraphiQL at `GET /admin/graphql` in the browser. Use it to browse the full admin schema and try calls.

## Admin Dashboard

The first page under Admin tells you whether anything needs fixing and how the system is being used. The switch at the top sets the period to the last 24 hours, 7 days or 30 days.

**Needs attention** appears only when there is something to act on. It warns that the audit store is not taking records, that some records are missing or still waiting to be entered, or that the deployment has a single platform administrator. Each warning has a button that opens the page where you fix it.

**System health** has a tile for the federation engine, the metadata database, the cache, the loop that refreshes materialized views, and the protocols. If a protocol has stopped, its tile names it. A tile links to its details, and the full table is below.

**Model** counts your sources, domains, tables, views, relationships, roles and row-security rules.

**Use** compares the period with the one before it:

| Card | What it shows |
| --- | --- |
| Queries | How many statements ran, with a bar for each hour |
| Cache hit rate | The share of cacheable reads the cache answered, and the query that missed it most |
| 95th-percentile query time | The time 95% of statements finished within, and the slowest source |

These figures come from the query audit log. While that log is off there is nothing to count, and the cards say so. Reading them needs the `observability` right, and programs can get them from `GET /admin/dashboard/usage?period=7d`.

## Ops-domain management views

Every install seeds nine SQL views into the built-in `ops` domain. They expose the query audit log as governed tables. You query them through SQL (pgwire), GraphQL and Cypher under the same domain access, RLS and masking rules as any business table.

`org_admin` is designated as the ops-domain steward at seed time, so the domain never appears as a governance gap in `stale_metadata`.

| View | What it answers |
| --- | --- |
| `usage_ranking` | Query count and distinct users per registered table; zero-hit tables surface as deprecation candidates |
| `deprecated_usage` | Every access to a table or column carrying the `deprecated` tag, which shows the active consumers blocking safe removal |
| `pii_access` | Every access to a table or column carrying the `pii` tag: who queried it, under which role, over which surface |
| `policy_denials` | All access attempts that governance rejected (HTTP 401/403) |
| `surface_mix` | Daily query count and distinct users per protocol surface (SQL, GraphQL, Cypher, gRPC, etc.) |
| `usage_by_principal` | Daily queries, rows and bytes sent per principal, data product and protocol surface, for a billing system |
| `query_health` | Daily error count and average/max latency per surface |
| `stale_metadata` | Tables and columns missing descriptions; domains missing a steward |
| `join_hotspots` | Table pairs co-queried most often, as candidates for materialization or caching |

`GET /admin/usage/export` returns `usage_by_principal` for a range of days as CSV. Taking it needs the `observability` right and a role that reads every column the export has. Provisa meters and exports usage; it does not invoice. See [the API reference](api-reference.md#get-adminusageexport).

Granularity stops at the table. The audit log records `table_ids`, and the individual columns a query read aren't recorded. Query text is encrypted and left out of every view here; only the authorised admin decrypt path can read it.

A role needs `ops` domain access before these views are visible. Grant it the same way you grant access to any other domain.

```sql
-- Which tables have never been queried?
SELECT table_name, domain_id
FROM ops.usage_ranking
WHERE query_count = 0;

-- Who accessed PII-tagged data in the last 7 days?
SELECT user_id, role_id, source, pii_column, logged_at
FROM ops.pii_access
WHERE logged_at >= CURRENT_DATE - INTERVAL '7 days'
ORDER BY logged_at DESC;

-- Where does traffic originate by protocol?
SELECT source, day, query_count, distinct_users
FROM ops.surface_mix
ORDER BY day DESC, query_count DESC;
```

Because the views are governed tables, you can write the same queries in GraphQL or Cypher.

## Reports viewer

The Reports viewer is at `/admin/reports`. Roles without the `observability` capability cannot reach it.

The left panel lists every registered table in the `ops` domain, sorted by alias. The nine seeded management views appear there automatically. Click any report to load it in the governed data viewer on the right.

**Adding a custom report.** The "Add report" button opens a dialog where you give a name, an optional description and a SELECT statement. Saving registers the view as a governed derived table in the `ops` domain. It's cataloged, access-controlled and queryable through every surface, alongside the seeded views.

**Deleting.** The trash icon appears only for custom reports. Seeded management views cannot be deleted from this interface.

### What tags are for

A tag is a named label you apply to an object of the model: a source, domain, table, column, relationship, command, command output column, data product, glossary term, row rule, role, metric or agent, or a library document or one of its sections. It records what obligation the object carries, who is responsible for it and what state it is in. Each assignment can hold a reason, a cited policy section, an expiry and a parameter.

**Decision record.** Each assignment keeps its reason, its purpose, who made it and when, a date to review it by and a date it ends. The tag's definition says whether a reason and an end date are hidden, optional or required. Example: a `pending-steward-review` tag that requires a reason. Apply it to every table that lacks a domain owner, and take it off when one is named. The Tags report lists the tables still waiting and flags the assignments past their end date.

**Policy traceability.** A tag's definition can cite the library document section that justifies the tag's existence, and each assignment can cite why that tag belongs on a particular object. When the cited section's text changes after the citation was made, the citation is flagged for review. Example: a `customer-data` governance tag whose definition cites section 2.1 of your data classification policy. Assign it to `customers.email`. When section 2.1 is revised, `meta.tag_citations` marks that citation as `drifted`, and `meta.policy_coverage` lists every column and table that falls under that policy clause.

**Development state.** Tags are queryable data. A `needs-docs` lifecycle tag on a column whose glossary term is missing shows up in `tags_report` alongside every other tag assignment. Query it in SQL, ask Polly, or walk to it from a table in the Cypher explorer.

**Finding tables by tag.** On the Tables and Views pages, type `tag:NAME` in the filter box to list the tables that carry a tag: `tag:fact`, `tag:entity_links`, `tag:pii`. It finds the tags Provisa derives and the ones people assign, on the table or on any of its columns. Put `-` in front to leave those tables out, and `or` between two items to accept either. The tag menu beside the box writes this text for you. Choose a tag to add it and choose it again to take it out. **Not generated** adds `-tag:entity_links -tag:library`, which leaves out the views Provisa generates.

### Copying a tag to derived columns

A view's column or a calculated column is made from other columns. A tag that applies to columns says whether such a column gets the tag from the column it is made from. Set it in **Copy to derived columns** on the tag:

| Value | The derived column gets the tag |
|---|---|
| Never | Not at all. This is the default for your own tags. |
| Same values | When it holds the source column's values unchanged. |
| Any use | Whenever it is computed from the source column. |

Three built-in tags show the range. `pii` is copied on any use, `identifier` only with the same values, and `natural_language` never. You cannot change the setting on a built-in tag.

The tag is copied once, when the column is made or gains a source. The form lists each tag it will copy, with the source column, in its **Columns** section, and the form that adopts golden records lists them too. Whoever makes the column can untick a tag there before saving, and it then stays off. Once saved, a copied tag is removed like any other: on a tag with the Sensitive data option that needs the `sensitive_data` right.

An adopted golden record gets `identifier` on the columns its entity declares as identifiers, and `pii` from the columns that feed it. Changing the setting affects columns made from then on. On a tag with the Sensitive data option, changing it needs the `sensitive_data` right in every domain.

### Tags report

Use `tags_report` to follow open reviews, track development state and find objects where required tags are missing or citations have drifted.

`tags_report` has one row for each tag on each object. It also has a row for each required tag missing from an object of a kind the tag applies to. Polly and MCP clients read the same rows from the meta table `meta.tag_instances`. The report covers tags that someone assigned, tags a column inherits from its glossary term, tags Provisa derives from an object's registered state, and the library sections each of them cites. Attestations, gates and the people behind each tag are not in it, and it shows the present state only.

Each row carries the object's kind, id, domain and owner. Its name comes from the names table of the last model build, and is empty for kinds that table does not name, such as roles. The row also carries the tag's definition, whether the tag is required, and whether its assignments must cite a library section. An assigned row adds the parameter, reason, expiry, purpose, review date, and who assigned it and when.

The `via` column says how the tag got onto the object. `assigned` means someone put it there. `inherited` means the column's glossary term carries it. `derived` means Provisa computes it from the object's registered state, as it does for `fact`. `missing` marks a required tag the object lacks.

Provisa computes the citation columns and the status each time you read the report and stores none of them. `citations_broken` counts cited sections that no longer exist. `citations_drifted` counts sections whose text changed after they were cited. `citation_missing` is true when the tag requires a citation and the assignment has none. `expired` is true once the expiry date has passed. A row with any of these, a `missing` row, or whose tag definition cites a section that changed, has the status `needs attention`, and `status_reason` lists why. Every other row is `clean`.

You see a row exactly when the tag admin would show you that assignment. A tag on a table, column, relationship, command, data product or row rule needs every domain the object touches. A tag on a domain needs that domain. A tag on a source needs one of the source's allowed domains, if it names any. A tag on a glossary term or a library document is read the way the term or document is. A tag on a row rule also needs the `access_config` right. A tag on a role needs `user_management`, unless the role is your own. A tag on a metric needs the metric's role list to name your role.

Group by `base_tag_id` to see each tag's quality, or by `domain_id` or `object_key` to see what needs attention there.

### Readers of a library document

A document's readers are the domains it is read in. Roles that read one of those domains read the document and draw on it. Whole organization stands alone in the list.

On the document's detail page, the Readers picker offers only the domains where you hold the right to register tables. Change the set there and save, and the edit applies at once.

Need a domain outside that set? Choose **Request a change of readers** and pick the full set the document should have. The request goes to the org admins and appears on the Requests page. When an admin approves it, the new set applies to the same document, which keeps its id.

### Tags, library sections and objects

Query these four views to trace which policy sections govern which objects, and to find which citations need attention after a document is revised.

Four meta tables connect the reference library to the model. You query them through SQL, GraphQL or Cypher like any other meta table, and Polly and MCP clients read them the same way.

`meta.library_documents` has one row per library document: its title, source, status, and the domains it is read in.

`meta.tag_citations` has one row per citation of a library document or section. `citer` is `definition` when a tag's definition cites the place, and `assignment` when the tag's assignment to an object cites it. An assignment's row names the object as `tag_instances` does. `state` is `current`, `drifted` when the section's text changed after it was cited, or `broken` when the section or document is gone. `needs_review` is true for any state other than `current`.

`meta.section_tags` has one row per tag on a document or on a section of one. `section_heading` and `section_page` are empty when the tag is on the whole document. The row carries the assignment's reason, expiry, purpose and review date.

`meta.policy_coverage` has one row per path from a document or section to an object. The `link` column says how the path runs:

| `link` | The path |
|---|---|
| `shared tag` | The section carries a tag the object also carries. |
| `tag cites it` | The definition of a tag the object carries cites the section. |
| `assignment cites it` | The object's assignment of the tag cites the section. |

Each coverage row names the object by kind, key, id, name, domain and table, as `tag_instances` does, with `via` saying how the tag got onto the object. A citation's path also carries the citation's state in `citation_state`.

You see a document, and any row about it, only where you read that document. A row that names an object also needs you to read the tag on that object, by the rule the tags report uses. A citation of a tag's definition needs the document alone.

To find the columns relevant to document 12:

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

To find the tags whose definition cites a section that changed:

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

In GraphQL and Cypher, a document reaches its coverage rows, section tags and citations, and each of those reaches the document back. A coverage row and a citation also reach their `tag_instances` row, their tag, and the registered table and column the object is or belongs to. So you can walk from a document to its coverage and on to each column. A tagged section reaches the objects covered from it. A table, a column and a tag instance reach the paths that cover them.

The same walk in SQL:

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## Table preview

Expand any table row on the Tables page. The **Identity** section shows one link per query surface the table is exposed on, with the icons you see in a data product's Access section and in the relationship detail panel. Each link opens that surface's Explore editor with a ready-to-run query against the table, at a row limit, using the names the role sees. A surface the table is not exposed on shows no link.

The **Preview** button opens a 90%-width modal with the table's live governed data.

Tables backed by APIs with required path parameters block preview until those values are supplied. An inline form collects each required parameter before the first query runs; optional query parameters appear in the same form.

## Governed data viewer

The same viewer component powers the preview modal and the Reports viewer. Its behavior is identical in both contexts.

**Server-side paging.** Each page is its own governed `SELECT *` with `LIMIT 101 OFFSET n`. 100 rows appear per page; the 101st signals whether more exist. The full dataset is never loaded into the browser.

**Pushed-down filters and sorts.** Each column header has a filter input. A filter term becomes a `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')` predicate, and a sort click produces an `ORDER BY` clause. Both run in the database. A filter on a billion-row table scans the source, and its reach is never limited to the 100-row page in front of you.

**Multi-level group-by.** The Layers icon in any column header toggles that column into the grouping. Group columns lead the `ORDER BY` so group members land on the same page as their header across page boundaries. Primary-key columns are appended as a stable tiebreaker. Group-header rows are collapsible; collapsing hides members without issuing a new query.

**Persistent choices.** Filter, sort, and group-by settings persist to `localStorage` under `provisa.grid.table:<domain>.<table>` and restore on the next visit.

**Export.** Download the current page as CSV, or copy it to the clipboard as tab-separated text. Export covers the visible page only.
