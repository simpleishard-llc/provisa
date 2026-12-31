# Configuration Reference

Provisa is configured via a YAML file (default: `config/provisa.yaml`).

## Includes

Split a config across multiple files with `includes:`. The including file lists fragment paths under this key; Provisa merges them before validation, producing the same result as writing everything in one file.

```yaml
# provisa-with-sources.yaml — wrapper that adds a Neo4j source to the base config
includes:
  - /path/to/config/provisa-install.yaml
  - /path/to/demo/sources/neo4j/fragment.yaml
```

A wrapper file containing only `includes:` is valid. `load_control_plane` reads through includes, so the `control_plane:` section is taken from whichever included file sets it.

**Merge rules**

- Paths resolve relative to the including file. Absolute paths are used as-is.
- List sections (`sources`, `tables`, `domains`, `relationships`, `roles`, …) append, and fragment entries follow the including file's entries.
- A scalar or mapping key the including file does not set is taken from the fragment.
- A key both files set to different values is a conflict; the load fails, naming the key.
- Identical values in both files are not a conflict.
- Includes nest. A file that includes itself, directly or through another fragment, is refused.
- `includes` is consumed at load time and never appears in the validated config.

## Sources

```yaml
sources:
  - id: sales-pg           # unique identifier
    type: postgresql
    host: postgres
    port: 5432
    database: provisa
    username: provisa
    password: ${env:PG_PASSWORD}  # secret resolution
    pool_min: 1
    pool_max: 10
    use_pgbouncer: false
    pgbouncer_port: 6432
```

All sources share a common field set.

| Field | Default | Notes |
| ------- | --------- | ------- |
| `id` | required | Alphanumeric, hyphens, underscores |
| `type` | required | See table below |
| `host` | `""` | Hostname or IP |
| `port` | `0` | `0` means each connector supplies its own default; there is no central default-port map |
| `database` | `""` | |
| `username` | `""` | |
| `password` | `""` | Supports `${env:VAR}` and `${secret:NAME}` credential references; see [Secrets](secrets.md) |
| `path` | `null` | File path or URI for file-based sources |
| `base_url` | `null` | Base URL for API sources |
| `pool_min` / `pool_max` | `1` / `10` | The fewest and most connections each worker process keeps to this source; see [Connections to a source](how-to-scale.md#connections-to-a-source) |
| `cache_enabled` | `true` | Toggle caching for all tables in this source |
| `cache_ttl` | `null` | Seconds; `null` inherits the global default; `-1` never expires |
| `federation_hints` | `{}` | Per-connector extended parameters (dict[str,str]); see type reference below. Also holds the engine hints `join`, `reorder` and `broadcast_size`, the only keys sent to the engine's session. Every other key is a setting for the source's driver or connector, so a raw engine session property here has no effect. |
| `mapping` | `{}` | Mapping DSL for redis, elasticsearch, prometheus. |
| `allowed_domains` | `[]` | Restrict this source to specific domain IDs; empty = unrestricted |
| `description` | `""` | |

### Supported source types

| Type | Connection style | Notes |
| ------ | ----------------- | ------- |
| **RDBMS** | | |
| `postgresql` | host/port | Asyncpg pool; PgBouncer opt-in via `use_pgbouncer` |
| `mysql` | host/port | |
| `mariadb` | host/port | |
| `singlestore` | host/port | |
| `sqlserver` | host/port | |
| `oracle` | host/port | |
| `firebird` | host + `path` (DB file) | DuckDB firebird community extension |
| `duckdb` | host/port | |
| `cockroachdb` | host/port | Reuses PostgreSQL driver/dialect |
| `yugabytedb` | host/port | Reuses PostgreSQL driver/dialect |
| `greenplum` | host/port | Reuses PostgreSQL driver/dialect |
| `tidb` | host/port | Reuses MySQL driver/dialect |
| **Cloud DW** | | |
| `snowflake` | host/port + `federation_hints` | `account` required in hints |
| `bigquery` | `federation_hints` | `project` required; auth via `GOOGLE_APPLICATION_CREDENTIALS` |
| `databricks` | host + `federation_hints` | `http_path` required in hints |
| `fabric` | env vars or `PROVISA_ENGINE_URL` | T-SQL over TDS, Azure AD auth |
| `synapse` | env vars or `PROVISA_ENGINE_URL` | T-SQL over TDS, Azure AD auth |
| `redshift` | host/port | |
| **OLAP** | | |
| `clickhouse` | host/port + `federation_hints` | `secure` hint toggles TLS; port defaults 8123/8443 |
| `elasticsearch` | host/port + `mapping` DSL | |
| `pinot` | host/port | Controller REST endpoint |
| `druid` | host/port | Broker Avatica endpoint |
| `exasol` | host/port | |
| **Data Lake** | | |
| `delta_lake` | `path` (table URI) | DuckDB `delta_scan`; object-store access via `federation_hints` |
| `iceberg` | `path` (table URI) | DuckDB `iceberg_scan`; object-store access via `federation_hints` |
| `hudi` | `path` (table URI) | ClickHouse Hudi engine, zero-copy |
| `hive` | host/port (metastore) + `mapping.storage` | Storage backend in `mapping["storage"]`: hadoop/hdfs/local/s3/azure/adls |
| `hive_s3` | host/port (metastore) + `mapping` S3 keys | Distinct type; always S3 storage |
| **NoSQL** | | |
| `mongodb` | host/port | Plain connection fields; no mapping DSL |
| `cassandra` | host/port | Plain connection fields; no mapping DSL |
| `redis` | host/port + `mapping` DSL | |
| **Streaming** | | |
| `kafka` | registration-only | Real config lives in `kafka_sources[]`; see §Kafka below |
| `websocket` | host/port/path + `federation_hints` | External WebSocket feed |
| `rss` | host/port/path + `federation_hints` | RSS 2.0 / Atom feed |
| **Graph/Semantic** | | |
| `neo4j` | [UNVERIFIED end-to-end mapping] | |
| `sparql` | [UNVERIFIED end-to-end mapping] | |
| **File** | | |
| `sqlite` | `path` | A local file is read directly; the engine runs joins with other sources, reads of a remote file, and statements the file would answer differently |
| `csv` | `path` | |
| `parquet` | `path` | |
| `files` | `path` (directory) | Glob crawler; surfaces CSV/Parquet/XLSX/JSON as tables |
| **API/Remote** | | |
| `google_sheets` | `federation_hints.spreadsheet_id` | |
| `prometheus` | host/port or `mapping.url` + `mapping` DSL | |
| `graphql_remote` | `base_url` + optional `mapping` | Headers, forward-client-headers, timeout in `mapping` |
| `openapi` | `base_url` | |
| `grpc_remote` | [UNVERIFIED end-to-end mapping] | |
| `airport` | `base_url` (Flight location) | DuckDB airport extension |
| `ingest` | push receiver | External services POST JSON events |
| **SaaS** | | |
| `sharepoint` | `base_url` or `host` + `mapping` | Auth via `mapping.auth_type` |
| `splunk` | `host`/`port` or `base_url` + `mapping` | |
| **GovData** | | |
| `govdata` | subject + `domain_id` | Separate `GovDataSource` model; see §GovData below |
| **Data Quality** | | |
| `soda` | host/port aimed at Provisa's pgwire | Needs the `soda` extra; Elastic License 2.0, self-hosted only |
| `great_expectations` | host/port aimed at Provisa's pgwire | Needs the `gx` extra; Apache 2.0 |

### Source type reference

Each type that needs non-obvious config has a short entry below. RDBMS types (postgresql, mysql and so on) use only the common fields above and need no section of their own.

#### GovData

`govdata` sources use a top-level model of their own, `GovDataSource`, instead of the generic `Source`. Access is divided up by subject grouping.

```yaml
sources:
  - id: federal-data
    type: govdata
    subject: COMMERCE
    domain_id: federal-analytics
    api_key: ${env:GOVDATA_API_KEY}   # optional
    start_year: 2020                   # optional year filter
    end_year: 2024                     # optional year filter
```

Each subject maps to one or more GovData schemas. Configuring a `govdata` source with a subject exposes all schemas for that subject automatically.

| Subject | Schemas |
| --------- | --------- |
| `COMMERCE` | `sec`, `patents` |
| `ECONOMY` | `econ`, `econ_reference` |
| `EDUCATION` | `census`, `edu` |
| `HEALTH` | `health` |
| `CYBER` | `cyber_threat`, `cyber_vuln` |
| `PUBLIC_SAFETY` | `crime` |
| `ENVIRONMENT` | `lands` |
| `WEATHER` | `weather` |
| `ENERGY` | `energy` |
| `GOVERNMENT` | `fedregister`, `fec` |

The `ref` and `geo` schemas are always included as linker schemas. They can't be configured and aren't listed above. Use the subject `ALL` to grant access to every schema.

#### Kafka

The `kafka` row in `sources:` only registers the source. Its connector's `details()` returns `{}`; the real configuration lives in the top-level `kafka_sources[]` block. Kafka is always a VIRTUAL_SOURCE, so it routes through the engine and has no direct pool.

```yaml
kafka_sources:
  - id: event-stream
    bootstrap_servers: kafka:9092
    schema_registry_url: http://schema-registry:8081  # optional
    topics:
      - id: order-created
        topic: orders.events
        default_window: 1h          # auto-injected time bound
        schema_source: manual       # manual, registry, or sample
        value_format: json
        discriminator:              # filter shared topic by message type
          field: event_type
          value: OrderCreated
        columns:
          - name: event_type
            type: varchar
          - name: order_id
            type: integer
          - name: amount
            type: double
          - name: metadata
            type: varchar           # raw JSON for complex nested data
      - id: order-shipped
        topic: orders.events        # same physical topic
        default_window: 1h
        discriminator:
          field: event_type
          value: OrderShipped
        columns:
          - name: event_type
            type: varchar
          - name: order_id
            type: integer
          - name: shipped_at
            type: timestamp
```

**Time Window.** `default_window` bounds every query to a recent time period, preventing unbounded reads from high-volume topics. Format: `1h`, `30m`, `7d`, `60s`. Defaults to `1h`. Auto-injected as `WHERE _timestamp >= CURRENT_TIMESTAMP - INTERVAL '1' HOUR`. Clients can override with their own `_timestamp` filter in the GraphQL `where` argument.

**Discriminator.** Multiple topic configs can point to the same physical Kafka topic with different `discriminator` values, producing separate GraphQL types. The discriminator is auto-injected as a WHERE clause.

**Schema Source**

| Value | Behavior |
| ------- | ---------- |
| `registry` | Fetch schema from Confluent Schema Registry |
| `manual` | Define columns inline in config (no Schema Registry needed) |
| `sample` | Auto-discover from sample messages |

#### Snowflake

`account` in `federation_hints` is required. `warehouse`, `role`, and `schema` are optional.

```yaml
sources:
  - id: my-snowflake
    type: snowflake
    host: org.snowflakecomputing.com
    username: svc_provisa
    password: ${env:SNOWFLAKE_PASSWORD}
    database: MY_DB
    federation_hints:
      account: myorg-myaccount     # required
      warehouse: COMPUTE_WH
      role: PROVISA_ROLE
      schema: PUBLIC               # remote schema override
```

#### Databricks

`http_path` in `federation_hints` is required. `password` carries the personal access token. `catalog` is optional and goes in SQL or the hints; the `database` field doesn't hold it.

```yaml
sources:
  - id: my-databricks
    type: databricks
    host: my-workspace.azuredatabricks.net
    password: ${env:DATABRICKS_TOKEN}
    federation_hints:
      http_path: /sql/1.0/warehouses/xxxx   # required
      catalog: my_unity_catalog              # optional
```

#### BigQuery

`project` in `federation_hints` is required. Authentication uses `GOOGLE_APPLICATION_CREDENTIALS` (path to a service-account key file) or Application Default Credentials in the engine environment.

```yaml
sources:
  - id: my-bigquery
    type: bigquery
    federation_hints:
      project: my-gcp-project     # required
```

#### Fabric / Synapse

Both use T-SQL over TDS with Azure AD authentication. Sign in with `az login` (developer) or a managed identity (production); the engine reads the credentials through `azure-identity`'s `DefaultAzureCredential`. Connection details come from environment variables, `FABRIC_SQL_SERVER` / `FABRIC_DATABASE` (Fabric) or `SYNAPSE_SQL_SERVER` / `SYNAPSE_DATABASE` (Synapse), or from `PROVISA_ENGINE_URL`.

```yaml
sources:
  - id: my-fabric
    type: fabric
    # host/database read from FABRIC_SQL_SERVER / FABRIC_DATABASE when not set here
```

#### ClickHouse

`secure` in `federation_hints` enables TLS on the HTTP interface. Port defaults to `8123` (plain) or `8443` (when `secure: "true"`). `schema` in `federation_hints` overrides the remote schema. On the `pg` engine, ClickHouse sources attach live via the `pg_clickhouse` FDW; the attach uses the source's declared port as the HTTP interface port (8123 by default, 8443 when `secure` is set).

```yaml
sources:
  - id: my-clickhouse
    type: clickhouse
    host: ch.example.com
    password: ${env:CLICKHOUSE_PASSWORD}
    federation_hints:
      secure: "true"    # uses port 8443; omit to use 8123
      schema: analytics
```

#### Delta Lake / Iceberg

`path` is the table URI (S3, GCS, ADLS, or local). Object-store access needs `federation_hints` credentials. For Cloudflare R2, add `account_id`.

```yaml
sources:
  - id: events-delta
    type: delta_lake
    path: s3://my-bucket/data/events
    federation_hints:
      access_key_id: ${env:S3_ACCESS_KEY}
      secret_access_key: ${env:S3_SECRET}

  - id: r2-parquet
    type: parquet
    path: s3://my-bucket/data/events.parquet
    federation_hints:
      access_key_id: ${env:R2_ACCESS_KEY}
      secret_access_key: ${env:R2_SECRET}
      account_id: ${env:R2_ACCOUNT_ID}   # Cloudflare R2 account (S3-compatible)
```

#### Hive / Hive S3

`host` and `port` point to the Hive Thrift metastore (default port 9083). For `hive`, set `mapping["storage"]` to choose the object store backend. S3 storage needs an endpoint, both access keys and a region. Azure storage needs the storage account and either an access key or a SAS token. If one is missing, Trino can't attach the source, and the error names what the storage needs.

`hive_s3` is a distinct type that always declares S3 storage; no `mapping.storage` needed.

```yaml
sources:
  - id: hive-s3-lake
    type: hive
    host: metastore.internal
    port: 9083
    mapping:
      storage: s3
      endpoint: https://s3.us-east-1.amazonaws.com
      access_key_id: ${env:AWS_ACCESS_KEY_ID}
      secret_access_key: ${env:AWS_SECRET_ACCESS_KEY}
      region: us-east-1
      path_style: true           # required for MinIO and non-AWS S3-compatible endpoints

  - id: hive-adls-lake
    type: hive
    host: metastore.internal
    port: 9083
    mapping:
      storage: adls
      storage_account: mystorageaccount
      access_key: ${env:ADLS_ACCESS_KEY}
      # sas_token: ${env:ADLS_SAS_TOKEN}   # alternative to access_key
```

`mapping.storage` accepted values: `hadoop` (default), `hdfs`, `local`, `s3`, `azure`, `adls`. S3 mapping keys: `endpoint`, `access_key_id`, `secret_access_key`, `region`, `path_style`. ADLS mapping keys: `storage_account`, `access_key` or `sas_token`.

#### Redis

Uses the `mapping` DSL. `mongodb` and `cassandra` use plain connection fields and do NOT use the mapping DSL.

```yaml
sources:
  - id: my-redis
    type: redis
    host: redis.internal
    port: 6379
    password: ${env:REDIS_PASSWORD}
    mapping:
      tables:
        - name: sessions
          key_pattern: "sessions:*"
          key_column: key           # default "key"
          value_type: hash          # hash | string | zset | list; default hash
          columns:
            - name: user_id
              data_type: VARCHAR
              field: user_id        # Redis hash field name
            - name: expires_at
              data_type: BIGINT
              field: expires_at
```

#### Elasticsearch

```yaml
sources:
  - id: my-es
    type: elasticsearch
    host: es.internal
    port: 9200
    username: elastic
    password: ${env:ES_PASSWORD}
    mapping:
      tls: true
      tables:
        - name: logs
          index: app-logs-*
          discover: false
          columns:
            - name: timestamp
              data_type: TIMESTAMP
              path: "@timestamp"
            - name: level
              data_type: VARCHAR
              path: level
            - name: message
              data_type: VARCHAR
              path: message
```

#### Prometheus

`mapping.url` overrides `host:port` when both are present.

```yaml
sources:
  - id: my-prometheus
    type: prometheus
    mapping:
      url: http://prometheus.internal:9090
      tables:
        - name: http_requests
          metric: http_requests_total
          labels_as_columns: [method, status, handler]
          value_column: value      # default "value"
          default_range: 1h        # default "1h"
```

#### Google Sheets

`spreadsheet_id` in `federation_hints` is required. Auth uses a DuckDB `gsheet` SECRET provisioned at attach time.

```yaml
sources:
  - id: my-sheet
    type: google_sheets
    federation_hints:
      spreadsheet_id: 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgVE2upms
```

#### File sources (csv / parquet / sqlite / files)

`path` is required. `files` crawls a directory for CSV, Parquet, XLSX, and JSON files, surfacing each as a table. All file-based sources are VIRTUAL (route through the engine; no direct pool).

```yaml
sources:
  - id: orders-csv
    type: csv
    path: /data/orders.csv

  - id: data-lake-dir
    type: files
    path: /data/lake/         # directory; each file becomes a table
```

**Kaggle datasets** can't be added through this file, because they need a live token and the dataset picker in the Sources form (Sources → Subscriptions → Kaggle). A Kaggle source exported to YAML appears as `type: files` with `kaggle_owner` and `kaggle_ref` in `federation_hints`. Downloading from Kaggle again takes the `refreshKaggleSource` mutation or the refresh in the UI; editing the YAML won't do it. See [Kaggle datasets](sources.md#kaggle-datasets) in the source types reference.

#### API / Remote sources

**openapi.** Set `base_url` to the OpenAPI base URL. Schema discovery reads the OpenAPI spec at startup.

```yaml
sources:
  - id: payment-api
    type: openapi
    base_url: https://api.payments.example.com/v1
```

**graphql_remote.** Set `base_url`. Optional `mapping` keys: `headers` (dict of static headers), `forward_client_headers` (bool), `timeout_seconds` (int).

```yaml
sources:
  - id: orders-gql
    type: graphql_remote
    base_url: https://orders.internal/graphql
    mapping:
      headers:
        X-Api-Key: ${env:ORDERS_API_KEY}
      forward_client_headers: true
      timeout_seconds: 30
```

**airport.** `base_url` is the Arrow Flight server location, read through the DuckDB airport extension.

```yaml
sources:
  - id: flight-source
    type: airport
    base_url: grpc://flight.internal:8815
```

**websocket / rss.** Use `host`, `port`, `path`, and `federation_hints`.

```yaml
sources:
  - id: market-feed
    type: websocket
    host: feed.example.com
    port: 443
    path: /ws/v1
    federation_hints:
      use_ssl: "true"
      subscribe_payload: '{"action":"subscribe","channels":["ticker"]}'
      event_path: data

  - id: news-rss
    type: rss
    host: feeds.example.com
    port: 443
    path: /rss/latest
    federation_hints:
      use_ssl: "true"
      poll_interval: "300"      # seconds
      # feed_url: https://...  # overrides host/port/path when set
```

**sharepoint**

```yaml
sources:
  - id: my-sharepoint
    type: sharepoint
    base_url: https://myorg.sharepoint.com/sites/data
    username: ${env:SP_CLIENT_ID}
    password: ${env:SP_CLIENT_SECRET}
    database: ${env:SP_TENANT_ID}
    mapping:
      auth_type: CLIENT_CREDENTIALS   # default
      # certificate_path: /path/to/cert.pem
      # certificate_password: ${env:CERT_PASSWORD}
```

**splunk**

```yaml
sources:
  - id: my-splunk
    type: splunk
    host: splunk.internal
    port: 8089
    password: ${env:SPLUNK_TOKEN}
    database: search           # Splunk app name (optional)
    mapping:
      use_token: true          # default; false = username/password auth
      datamodel_filter: ""     # optional Splunk Data Model filter
      disable_ssl_validation: false
```

#### Data quality checkers (soda / great_expectations)

A checker source points at Provisa's own pgwire endpoint, so one postgres driver scans the federated view of a table backed by Snowflake or Iceberg. You declare the scan identity; it's never inherited. Policy applies to that connection, and a filtered set of rows must not let a check pass silently. Connection keys come from `mapping`: `host`, `port`, `database`, `user`, `password`.

```yaml
sources:
  - id: dq
    type: soda                 # or great_expectations
    domain_id: sales-analytics
    mapping:
      host: localhost
      port: 5439               # Provisa's pgwire endpoint
      database: provisa
      user: dq_scanner
      password: ${env:PROVISA_DQ_PASSWORD}
```

Each results table carries `dq_contract`, the Soda contract YAML or Great Expectations suite JSON word for word. Columns, watermark and promotions are derived from it; see [Data Quality Checkers](sources.md#data-quality-checkers) for how.

**Install-time selection.** The checker isn't linked in. The scan runs in a child interpreter, and the library is installed only when an operator names it. Every installer path (`install.sh`, `packaging/linux/first-launch.sh`, and the macOS wizard through `PROVISA_DQ_CHECKER`) writes the choice to `~/.provisa/config.yaml`:

```yaml
dq_checker: none        # none | soda | gx
```

`scripts/provisa` reads that key and exports `PROVISA_EXTRAS`, which `docker-compose.app.yml` passes as a build arg to the `Dockerfile`'s `ARG PROVISA_EXTRAS`:

| `dq_checker` | `PROVISA_EXTRAS` (Docker tier) | Native venv install |
| -------------- | -------------------------------- | --------------------- |
| `none` | `firebase,vector` | `provisa[embedded]` |
| `soda` | `firebase,vector,soda` | `provisa[embedded,soda]` |
| `gx` | `firebase,vector,gx` | `provisa[embedded,gx]` |

Installing the demo dataset raises `none` to `gx` and says so, because the demo config registers a Great Expectations suite over `pet_store.pets` and its quality scorecard would otherwise have nothing to show. Naming `soda` keeps `soda`.

If you reach the demo through pip instead of an installer, you skip that wizard step, so the `demo` extra carries the same checker: `provisa run --demo` needs `pip install 'provisa[embedded,demo]'` for its scan to run. Without it the scan reports `data-quality checker 'great_expectations' is not installed` and names the install command.

Any other value stops the launcher, so it never starts without the checker the operator asked for. The `soda` extra pulls in `soda-postgres`, and `gx` pulls in `great-expectations[postgresql]`. Soda Core is under the Elastic License 2.0, so `config/capabilities.yaml` marks the option `cloud_eligible: false` and the hosted plane refuses it.

## Domains

```yaml
domains:
  - id: sales-analytics
    description: Sales operational data
```

## Naming

```yaml
naming:
  convention: apollo_graphql   # snake, hasura_graphql, apollo_graphql (default)
  domain_prefix: true          # prepend domain_id__ to all GraphQL names
  rules:
    - pattern: "^prod_pg_"
      replace: ""
```

### Naming Convention

The naming authority is the single source of truth for client-facing names; physical backend column names are never exposed to clients. Each query language derives a column's name from its `column.alias` if set, otherwise from the physical column name via its configured convention.

The GraphQL convention is one of three preset enums. Old free-form strings (`none`, `snake_case`, `camelCase`, `PascalCase`) are deprecated.

| Preset | Default | Type names | Field names | Mutation names |
| -------- | --------- | ------------ | ------------- | ---------------- |
| `apollo_graphql` | yes | PascalCase | camelCase | camelCase |
| `hasura_graphql` | | PascalCase | camelCase | snake_case |
| `snake` | | PascalCase | snake_case | snake_case |

The default GraphQL convention is `apollo_graphql`, which produces camelCase field and mutation names. The SQL convention is separate, with default `snake_case`, applied via `apply_sql_name()`; the GraphQL convention is applied via `apply_gql_name()`, and the CQL name is derived from the GraphQL name.

`domain_prefix: bool` is an orthogonal option that applies regardless of the chosen preset.

Explicit `column.alias` is the canonical name: SQL uses it verbatim with no convention applied, GraphQL applies its convention to it, and CQL derives from the GraphQL name.

Per-source override:

```yaml
sources:
  - id: legacy-db
    naming_convention: hasura_graphql  # overrides global for this source
```

Per-table override:

```yaml
tables:
  - source_id: legacy-db
    table: orders
    naming_convention: snake  # overrides source for this table
```

### Per-org override

The `naming` block above sets deployment-wide defaults. Each organisation can override `convention`, `domain_prefix` and `rules` individually in Admin > Settings. The org's value layers over the deployment default: set `convention` for one org and all other orgs inherit the deployment value unchanged.

### Domain Prefix

When `domain_prefix: true`, all GraphQL field and type names are prefixed with the domain ID using a double underscore separator:

| Table | Domain | Field Name |
| ------- | -------- | ----------- |
| `orders` | `sales-analytics` | `sales_analytics__orders` |
| `customer_segments` | `customer-insights` | `customer_insights__customer_segments` |

This prevents name collisions when different domains have tables with the same name, and makes queries self-documenting.

### Inflection

Singular and plural forms in names (relationship fields, aliases, glossary terms) come from an English dictionary lookup. A word the dictionary knows takes its dictionary form (`person` to `people`, `loss` to `losses`). A word not in the dictionary takes a rule-based form.

Where a noun has more than one accepted plural, the regularly formed one wins (`schema` to `schemas`, `index` to `indexes`, `maximum` to `maximums`). Word frequency breaks ties only between irregular forms when no regular form is accepted. Where the zero plural and a regular plural are both accepted, the zero plural wins (`fish` stays `fish`, `salmon` stays `salmon`).

The dictionary is a general English noun-forms dictionary bundled with Provisa under a compatible license. Specialist lexicons are not consulted.

### Naming Rules

Regex rules applied to table names when generating GraphQL field names. Applied in order before uniqueness resolution.

### Names table

After every model build, Provisa materialises a `model_names` meta table. It holds every model object's name in SQL, GraphQL, Cypher, proto and PostgreSQL constraints, alongside any naming problems the convention produced (collisions, reserved words, truncations). Query it like any other meta table:

```sql
SELECT object_kind, object_id, surface, name, problem
FROM model_names
WHERE problem IS NOT NULL
ORDER BY object_kind, object_id;
```

The table covers only the last build. Use it to audit naming before cutting a release, or to confirm that a convention change had the effect you expected.

## Tables

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales-analytics
    schema: public
    table: orders
    alias: purchase_orders     # optional: override GraphQL name
    description: "Customer purchase orders"  # optional: GraphQL description
    columns:
      - name: id
        visible_to: [admin, analyst]
      - name: email
        visible_to: [admin, analyst]
        masks:                    # first entry the reader holds applies
          - to: [admin]           # admin sees raw
          - mask: {type: regex, pattern: "^(.{2}).*(@.*)$", replace: "$1***$2"}  # every other reader sees it masked
        alias: email_address      # optional: override GraphQL field name
        description: "Primary email address"  # optional: appears in SDL
      - name: amount
        visible_to: [admin]
        masks:
          - to: [admin]
          - mask: {type: constant, value: 0}
      - name: created_by
        visible_to: [admin, analyst]
      - name: created_at
        visible_to: [admin, analyst]
        masks:
          - to: [admin]
          - mask: {type: truncate, precision: month}
    write_grants:                 # who may write this table, per role and operation
      - role: admin
        operation: insert
        columns: [email, amount]
        check: "TRUE"             # any row may be inserted
        presets:                  # set by the grant; the statement may not supply them
          - {column: created_by, source: session, name: user_id}
          - {column: created_at, source: now}
      - role: admin
        operation: update
        columns: [email, amount]
        rows: "TRUE"              # any row may be updated
        check: "TRUE"
```

### Column restrictions

A column's `visible_to` is an allow-list: the roles named in it read the column, and so does every role built on one of them. An empty list admits no role. A column registered without a list starts with the role that registers it and your organization's default read roles.

The default read roles are an organization setting. Viewer is the default, so every role built on Viewer reads a new column until you take Viewer out of its list. To change the setting, open **Admin → Domains → Settings → Default read roles** and pick roles of your organization; a role that does not exist is refused. The setting applies to columns registered after you save it. Columns already registered keep their lists.

Write lists start empty. A table holds no write restriction by default, so no role can write it. A grant gives one role one operation (`insert`, `update` or `delete`) on the table. A table holds at most one grant per role and operation.

| Grant field | Meaning |
| ----------- | ------- |
| `columns` | The columns an `INSERT` may list or an `UPDATE` may set. A `delete` grant names none. |
| `rows` | The rows an `UPDATE` or `DELETE` may touch: a SQL predicate over the table's columns. An `insert` grant has none. |
| `check` | What every row an `INSERT` writes, or an `UPDATE` leaves behind, must satisfy: a SQL predicate. A `delete` grant has none. |
| `presets` | Columns the grant sets itself. The statement may not supply them, so a preset column is not also in `columns`. |

Leave `rows` or `check` out and the grant takes the role's read row filter on the table, so a role writes the rows it reads unless the grant says otherwise. `"TRUE"` means every row. The older column `writable_by` and table `column_presets` keys are refused; the configuration fails to load until they are replaced by `write_grants`.

Every write on every surface is admitted in this order: the role holds the `write` right; the role holds a grant for the operation on the table; every column the statement writes is in the grant; the grant's presets are added to the statement; the grant's `rows` predicate is ANDed into the `WHERE` of an `UPDATE` or `DELETE`; and the `check` is evaluated on the new rows before anything is sent to the source. A statement the check cannot decide is refused. The grant's columns also decide which mutation fields GraphQL offers a role: one field per operation it holds a grant for, taking exactly those columns.

Some statements need a wider grant. `TRUNCATE` needs a `delete` grant over every row. `MERGE` needs an `insert` and an `update` grant, both over every row. `INSERT ... ON CONFLICT DO UPDATE` needs an `update` grant over every row with no presets. `COPY ... FROM STDIN` needs an `insert` grant with no presets.

Grants are inherited. A child role takes, per table and operation, the grant of the nearest role in its chain that holds one, its own first. A meta role holds the fold of its members' grants: the union of their columns, the OR of their `rows` and of their `check` predicates, and only the presets every member sets alike.

In the admin UI, a table's **Writes** section lists the grants and edits them together.

### Aliases

Table and column aliases override the default GraphQL name. Use them for:

- Renaming cryptic database names (e.g., `tbl_cust_seg` → `customer_segments`)
- Avoiding abbreviations in the API layer
- Creating a clean, domain-specific vocabulary

### Descriptions

Table and column descriptions are included in the generated GraphQL SDL. They appear in GraphiQL's documentation explorer and introspection queries. Set them in config YAML or via the admin UI.

### Path (Computed JSON Extraction)

Columns can extract values from a JSON/JSONB source column using a dot-notation `path`. This is useful for semi-structured data in Kafka messages, MongoDB documents, or PostgreSQL JSONB columns.

```yaml
columns:
  - name: payload
    type: varchar
    visible_to: []            # hide the raw JSON column
  - name: order_id
    type: integer
    path: payload.order_id    # extracts from payload column
    visible_to: [admin, analyst]
  - name: customer_name
    type: varchar
    path: payload.customer.name
    visible_to: [admin, analyst]
```

The path format is `source_column.key1.key2...`. The compiler generates `json_extract_scalar(source_column, '$.key1.key2')` in the SQL.

**Routing impact.** Path columns use PostgreSQL JSON operators (`->>`), which are natively supported by direct PG routing. For non-PostgreSQL sources (MySQL, SQL Server, etc.), queries with path columns are automatically routed through the federation engine. Mutations are unaffected since path columns are read-only computed fields.

### Masking Types

| Type | Fields | Description |
| ------ | -------- | ------------- |
| `regex` | `pattern`, `replace` | REGEXP_REPLACE (string columns only) |
| `constant` | `value` | Literal replacement (NULL, 0, MAX, MIN, custom) |
| `truncate` | `precision` | DATE_TRUNC (date/timestamp columns only) |

## Relationships

```yaml
relationships:
  - id: orders-to-customers
    source_table_id: orders
    target_table_id: customers
    source_column: customer_id
    target_column: id
    cardinality: many-to-one   # or: one-to-many

  - id: orders-to-reviews
    source_table_id: orders        # sales-pg source
    target_table_id: product_reviews  # reviews-mongo source
    source_column: product_id
    target_column: product_id
    cardinality: one-to-many
    materialize: true              # auto-create MV for this cross-source join
    refresh_interval: 600          # refresh every 10 minutes
```

### Auto-Materialization

Set `materialize: true` on a relationship to automatically generate a materialized view for cross-source JOINs. This avoids expensive federated queries by pre-computing the JOIN result.

- Only cross-source relationships generate MVs (same-source JOINs are already fast)
- On a junction-backed relationship the MV covers the two-hop traversal: source hop, junction hop, discriminator, and the junction's own columns as edge attributes. The junction counts as a leg, so an edge is cross-source when any of the three tables sits in a different source
- The MV starts stale and is populated by the background refresh loop
- Mutations to either source table mark the MV as stale for re-refresh
- `refresh_interval` defaults to 300 seconds (5 minutes)

## Roles

```yaml
roles:
  - id: finance_admin
    description: Registers finance's sources and tables.
    capabilities: [source_registration, table_registration]
    domain_access: [finance]
  - id: sales_analyst
    description: Queries the sales analytics domain.
    parents: [analyst]
    capabilities: [usage, query_development, glossary_read, data_product_read]
    domain_access: [sales-analytics]
  - id: junior_analyst
    description: A new analyst, who reads the data and does not develop queries.
    parents: [sales_analyst]
    capabilities: [usage, glossary_read]
    domain_access: [sales-analytics]
```

A role with `parents` holds what it lists of what they hold: its capabilities, its `domain_access` and its `residency_values` are each intersected with the union of what its parents hold. So list everything the role should hold, not only what it adds. A right no parent holds fails the load, naming the role and the right, as saving one in the role form does. Column restrictions and object role lists that name a parent still admit the child. See [Inherited Roles](#inherited-roles).

A role with no capabilities can do nothing, reads included, and runs no command. It may carry a name or session values for row rules, or be a parent that only role lists name.

### Capabilities

| Capability | What it allows |
| ----------- | ------------- |
| `catalog_read` | Read the meta domain. Viewer does not hold it, so a role holds it by naming it under a parent that holds it (`developer`, `source_admin`, `security_admin` or `org_operator`, and the roles built on them). Without it, a role sees core metadata only for the tables it can read, write or list, and only over SQL. |
| `glossary_read` | Read the business glossary. |
| `data_product_read` | See data products. |
| `usage` | Run queries on governed data. |
| `chat` | Use Provisa's chats, which spend the organization's AI model. Other AI clients do not need this. |
| `query_development` | Use the query development features. Reading data does not need it. |
| `full_results` | Get full results instead of a sample. |
| `write` | Write data, where the role has a write restriction. |
| `command_execution` | Run the commands the role is assigned, in the domains it lists. Alone, it reads no data. The read-only catalog commands of the meta domain need `catalog_read` instead. |
| `no_aggregations` | Take aggregate queries away from the role. |
| `create_view` | Create views. |
| `materialize_view` | Create a materialized view, make a view materialized, or change a materialized view's query, in every domain the view is in or reads. A materialized view keeps only its own rules, so a holder may release data from the rules of the tables it reads. Without this right the save becomes a request, decided by someone who holds it. |
| `approve_view` | Approve views. |
| `create_relationship` | Define relationships between tables. |
| `approve_relationship` | Approve relationships. |
| `ignore_relationships` | Join tables that no approved relationship covers. |
| `source_registration` | Register data sources, and change or remove them. |
| `table_registration` | Register tables from a source, and change or remove them. |
| `access_config` | Configure row rules and other access settings. |
| `column_grant` | Set column restrictions. |
| `masking_config` | Configure column masks. |
| `sensitive_data` | Mark columns as sensitive and change how they are hidden, in every environment. |
| `view_governance` | See the catalog's governance columns: who can read a column, its masks and view SQL. |
| `user_management` | Manage the organization's users and their roles. |
| `assign_entitlements` | Set a member's entitlement lists, within what `user_management` confers. |
| `glossary_rw` | Edit the glossary within the role's domains. |
| `org_glossary_rw` | Edit any glossary term in the organization. |
| `data_product_rw` | Create, edit and delete data products. |
| `agent_rw` | Create, edit and delete agents. |
| `dq_read` | Read data quality checks and their results. |
| `dq_rw` | Manage data quality checks, expectations and promises. |
| `org_settings` | Read and change the organization's settings. |
| `observability` | See performance, health and traces, and read the ops domain. |
| `environment_switch` | Work in environments other than production. |
| `environment_owned_management` | Create environments, and delete the ones the role owns. |
| `environment_management` | Create and delete any environment. |
| `environment_data` | Change an environment's data choices, such as its data mode and source bindings. |
| `data_residency` | Set where the data of a table, a source or a materialized view lives, for the regions in `residency_values`. |
| `platform_settings` | Read and change settings for the whole deployment. |
| `cross_org` | Act in organizations the user is not a member of. |

## RLS Rules

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

## Materialized Views

```yaml
materialized_views:
  - id: mv-orders-customers
    source_tables: [orders, customers]
    join_pattern:
      left_table: orders
      left_column: customer_id
      right_table: customers
      right_column: id
      join_type: left
      # Add via_table with via_left_column/via_right_column (and
      # via_type_column/via_type_value when the junction is discriminated) to
      # cover a two-hop junction traversal instead of a direct join.
    target_catalog: postgresql
    target_schema: mv_cache
    refresh_interval: 300
    enabled: true
```

## Views (Governed Computed Datasets)

Views are SQL-defined computed datasets with full column-level governance. They are the governed mechanism for adding aggregations, transformations, and derived metrics to the model.

```yaml
views:
  - id: monthly-revenue
    sql: |
      SELECT DATE_TRUNC('month', created_at) AS month,
             region,
             SUM(amount) AS revenue,
             COUNT(*) AS order_count
      FROM orders
      GROUP BY 1, 2
    description: "Monthly revenue by region"
    domain_id: sales-analytics
    materialize: true
    refresh_interval: 3600
    columns:
      - name: month
        visible_to: [admin, analyst]
      - name: region
        visible_to: [admin, analyst]
      - name: revenue
        visible_to: [admin]
      - name: order_count
        visible_to: [admin, analyst]
```

| Field | Required | Description |
| ------- | ---------- | ------------- |
| `id` | Yes | Unique view identifier |
| `sql` | Yes | SQL SELECT statement defining the view |
| `domain_id` | Yes | Domain for schema visibility |
| `materialize` | No | `true` = periodic CTAS refresh, `false` = live federated view |
| `refresh_interval` | No | Seconds between refreshes (materialized only, default 300) |
| `description` | No | Appears in GraphQL SDL |
| `alias` | No | Override GraphQL name |
| `columns` | Yes | Column definitions with visibility, masking, descriptions |

### Materialized vs Live

- **`materialize: true`**: Provisa creates a table via CTAS and refreshes it on a schedule. Queries are faster, but data may be stale by up to `refresh_interval` seconds.
- **`materialize: false`**: Provisa creates a federated view. Queries always return live data but may be slower for complex aggregations.

Views go through the same governance pipeline as tables: RLS, masking, sampling and role-based visibility. That way nothing can add new semantics to the platform without a steward's oversight.

### Views with history (time travel)

A table or a materialized view can keep every version of its rows and be read as of a past time. You map three of the source's columns, and you declare all three or none:

```yaml
views:
  - id: customer-history
    sql: SELECT customer_id, tier, effective_date, updated_at FROM crm.customers
    domain_id: sales
    materialize: true
    business_key: [customer_id]
    valid_time: effective_date
    recorded_time: updated_at
    columns:
      - {name: customer_id, visible_to: [analyst]}
      - {name: tier, visible_to: [analyst]}
      - {name: effective_date, visible_to: [analyst]}
      - {name: updated_at, visible_to: [analyst]}
```

| Field | Description |
| ------- | ------------- |
| `business_key` | The columns that identify the same thing across versions, such as `transaction_id`. Every version of a record shares this key. |
| `valid_time` | The column holding the date your business gives the record: when it was agreed, booked or took effect. |
| `recorded_time` | The column holding when this version of the record was entered or changed, such as `updated_at`. |

Each one names a column the table or view has. A view that declares them sets `materialize: true`, and Provisa picks how it stores the versions. An entry under `tables:` takes the same three keys.

The two times have other names elsewhere. Recorded time is called transaction time in the temporal-database literature and system time in SQL:2011. Valid time is called application time in SQL:2011, or effective date.

The two can differ for the same version:

| Example | `valid_time` | `recorded_time` |
| ------- | ------------ | --------------- |
| A payment of 100 for 3 Oct is corrected to 120 on 5 Oct. | The correction keeps 3 Oct. | The correction gets 5 Oct. |
| A field measurement taken 3 Oct 14:10 is keyed in on 6 Oct. A typo in it is fixed on 7 Oct. | 3 Oct 14:10, kept by the fix. | 6 Oct. The fix gets 7 Oct. |
| A trade is booked at execution with trade date 3 Oct. On 4 Oct its quantity is found wrong and amended. | Trade date 3 Oct, kept by the amendment. | 3 Oct 10:02. The amendment gets 4 Oct. |

Read as recorded on 3 Oct, the trade shows the wrong quantity. Read as known now, it shows the corrected one.

A version is in force from its time to the next version's. A delete takes effect when Provisa records it.

**Reading.** A plain read answers the version of each key in force now. To read another time, give the relation its own `as_of` argument where the statement names it, a time or a range given as an ISO 8601 interval `start/end`:

```sql
SELECT * FROM "banking"."view_eod_totals"(as_of => '2026-03-01T00:00:00') AS e
SELECT * FROM "banking"."view_eod_totals"(as_of => '2026-01-01T00:00:00/2026-04-01T00:00:00') AS e
```

A point answers the version of each key in force then. A range answers every version in force at any time within it, one row per version.

**As recorded.** A correction recorded later changes what a view says about the past. The version in force on 30 September is the corrected one once the correction is recorded. To read the view as Provisa had recorded it at a time, before any later correction, add `as_recorded`, one ISO 8601 time:

```sql
SELECT * FROM "banking"."view_eod_totals"(as_of => '2026-09-30T12:00:00', as_recorded => '2026-10-01T00:00:00') AS e
```

Every version recorded after that time is left out, and the as-of then picks the version in force at its own time. With `as_recorded` alone, the read answers the version of each key in force as recorded then. It takes a single time.

**Where the arguments go.** Each reference carries its own time, so one statement can read a view at two times through two references, and a reference with no arguments reads the current state. A time may also be a bound value, `(as_recorded => $1)`, with the value sent in the request's `params`. Only a relation that keeps its versions takes the arguments: a table or view with history, and an Iceberg or Delta table, which travels by its snapshots and so takes `as_recorded` alone (the snapshot current at that time). Any other relation, a malformed time, a range given to `as_recorded`, or `as_of` on an Iceberg or Delta table is refused with HTTP 400, naming the relation.

The same two names are the arguments of the relation's field in GraphQL, on root fields and on a relationship field whose target keeps its versions, so two aliases can read one view at two times:

```graphql
{
  reported: view_eod_totals(as_recorded: "2026-10-01T17:00:00") { branch net_movement }
  restated: view_eod_totals(as_recorded: "2026-10-12T17:00:00") { branch net_movement }
}
```

REST takes them as the table endpoint's `as_of` and `as_recorded` query parameters, and the MCP `describe_table` tool says which arguments a table takes. The `meta` domain's `resolve` field (GraphQL, REST and MCP) takes `as_of` and `as_recorded` too, and a range given to it answers the row's `versions` in place of its `row`; so does the gRPC `Resolve` call. An Arrow Flight ticket takes them as its `as_of` and `as_recorded` options, and a pgwire session sets a default for the statements it runs with `SET provisa.as_of` and `SET provisa.as_recorded`, which a reference's own arguments override. The SQL explorer's "As of" and "As recorded at" pickers write the arguments into the statement. The audit record of each statement keeps the time it read at, `as_of` and `as_recorded`, when it read at one time. Rights, masks and row rules apply as to any read.

Every view with history answers three more columns, granted as its source-time column (else its first key column) is:

| Column | Meaning |
| ------- | ------- |
| `source_from` | When this version took effect: its source time, or its load time without one |
| `source_to` | When the next version took effect; empty while this one is in force |
| `recorded_at` | When Provisa recorded this version |

**Source time from change data capture.** A table landed by change data capture carries its commit time as `source_committed_at`, for a view with history to name as its source time:

- Debezium: the database commit time each change event carries (`source.ts_ms`). A row copied by a full build of the replica has no change event, so its `source_committed_at` is empty until the row next changes, unless the source is PostgreSQL with commit timestamps on (next item).
- PostgreSQL on the `native` change signal: the commit time PostgreSQL keeps for each row (`pg_xact_commit_timestamp(xmin)`), read by the source's own driver when the replica is built. PostgreSQL keeps it only with `track_commit_timestamp = on`. Enable it to get source time on the native signal; without it `source_committed_at` is empty. Turning the setting on or off rebuilds the replica.

Kafka topics without a Debezium envelope carry no commit time.

### Views on a calendar

A materialized view can take its schedule from a calendar: it is built at the close of each window the calendar gives it, a business day, week, month, quarter or year, and a view that keeps history stamps each version with that close. A config declares its calendars under `calendars:`:

```yaml
calendars:
  - name: bank
    version: v1
    tz: America/New_York
    day_close: "18:00"
    holidays: [2026-11-26, 2026-12-25]

views:
  - id: daily-totals
    sql: |
      SELECT store, business_date, SUM(amount) AS total
      FROM fin.payments
      GROUP BY store, business_date
    domain_id: finance
    materialize: true
    calendar: bank
    grain: daily
    business_day_grain: true
    columns:
      - {name: store, visible_to: [analyst]}
      - {name: business_date, visible_to: [analyst]}
      - {name: total, visible_to: [analyst]}
```

| Field | Required | Description |
| ------- | ---------- | ------------- |
| `name` | Yes | The name a view gives as its `calendar` |
| `version` | Yes | The version label. One name can hold several versions, each with its own holidays. |
| `base_system` | No | `gregorian` (default), `fiscal` or `retail_445` |
| `tz` | No | The IANA time zone the calendar's days are in (default `UTC`) |
| `fiscal_anchor_month`, `fiscal_anchor_day` | No | The month and day a fiscal year starts (default 1 and 1) |
| `retail_anchor` | No | The first date of a reference 4-4-5 year; `retail_445` needs it |
| `week_start` | No | The day a week starts, 0 = Monday to 6 = Sunday (default 0) |
| `holidays` | No | Dates that are not business days |
| `weekend` | No | The weekdays that are not business days, 0 = Monday (default `[5, 6]`) |
| `day_close` | No | The local time a business day closes, `"HH:MM"`. Day D then runs from the close of the day before to D's close. Without it a day ends at midnight. Quote it: YAML reads an unquoted `18:00` as a number. |

A calendar is stored before the tables, so the views that name it find it. An entry the `createCalendar` mutation would refuse is refused with the same `invalid calendar: ...` message, and the config is not loaded. The model export writes every calendar under `calendars:`.

A view names its calendar with these keys. An entry under `tables:` takes them as `mv_calendar`, `mv_grain`, `mv_business_day_grain`, `mv_allowed_lateness` and `mv_expected_events`.

| Field | Description |
| ------- | ------------- |
| `calendar` | The calendar's `name` |
| `grain` | `daily`, `weekly`, `monthly`, `quarterly` or `annual`; an nth weekday such as `3WE` (third Wednesday) or `LFR` (last Friday); or an RFC 5545 rule such as `FREQ=WEEKLY;INTERVAL=2;BYDAY=MO` |
| `business_day_grain` | `true`: a daily window exists only on a business day, so no build runs on a weekend or holiday |
| `allowed_lateness` | Seconds past a window's close the build waits for input committed late (default 0) |
| `expected_events` | The inputs that must be fresh through the window's close. Omitted, every input the view reads; `[]`, none. |

A view naming a calendar that no config or `createCalendar` declared is refused when the event loop starts: `unknown calendar 'ledger'; registered: [...]`.

**Building one business day.** The `refreshMv` mutation's `window` argument, a date, builds the view sealed at that business day's close:

```graphql
mutation {
  refreshMv(mvId: "daily-totals", window: "2026-10-02") { success message code }
}
```

What the build appends is stamped with the close of the calendar's window for that date, as the build at the close itself would stamp it, so a read as recorded at that close answers it. A view with history built this way rebuilds the dates its input changed since its last build, so a correction recorded before the next day's build is picked up for its own date. A view that names no calendar is refused (`schema.mv_window_needs_calendar`), and so is a date its calendar has no window on, such as a holiday on a business-day grain.

### Query-only views

Both `materialize: true` and `materialize: false` views expose their GraphQL type as query-only. No insert, upsert, update, or delete mutations are generated for `view_sql`-backed relations.

## Cache

```yaml
cache:
  enabled: true
  redis_url: ${env:REDIS_URL}
  redis_headroom_percent: 10    # share of Redis maxmemory cache writes leave free
  default_ttl: 300
```

### Cache Hierarchy

TTL resolution order (most specific wins): **table** > **source** > **global default**. First non-null value is used.

```yaml
cache:
  enabled: true
  redis_url: ${env:REDIS_URL}
  default_ttl: 300              # global fallback: 5 minutes

sources:
  - id: sales-pg
    cache_enabled: true          # toggle caching for all tables in this source
    cache_ttl: 600               # source override: 10 minutes

tables:
  - source_id: sales-pg
    table: orders
    cache_ttl: 60                # table override: 1 minute (frequently changing)
  - source_id: sales-pg
    table: customers
    # no cache_ttl → inherits source TTL (600s)
```

Setting `cache_enabled: false` on a source disables caching for all tables in that source, regardless of table-level TTL. Cache keys always include `role_id` + RLS context values for security partitioning.

### Per-request opt-in

The response cache is off for every request that does not ask for it. A request opts in with:

| Surface | Opt-in |
| --- | --- |
| GraphQL (`/data/graphql`, Arrow Flight) | `@cached` on the operation, optionally `@cached(ttl: 60)` |
| SQL (pgwire, Flight SQL, `/data/sql`) | a `-- @provisa cache=true` or `-- @provisa cache_ttl=60` comment line in the statement |
| Cypher (`/data/cypher`, the Neo4j Query API, Bolt, Arrow Flight) | a `// @provisa cache=true` or `// @provisa cache_ttl=60` comment line in the query |
| SPARQL (`/data/sparql`) | a `# @provisa cache=true` or `# @provisa cache_ttl=60` comment line in the query |
| gRPC (and the HTTP gRPC proxy) | call metadata (headers on the proxy) `x-provisa-cache: true` or `x-provisa-cache-ttl: 60` |
| REST, JSON:API, and as an alternative to the hint in the text: GraphQL over HTTP, `/data/cypher`, `/data/sparql`, the Neo4j Query API | the request header `Cache-Control: max-age=60` (or `max-stale=60`), or `x-provisa-cache: true` / `x-provisa-cache-ttl: 60` |

A `ttl` that is not an integer fails the request. A request that states the opt-in twice (in its text and a header, or in two headers) with different values fails with `400`; neither is picked. `Cache-Control: no-cache` or `no-store` means no cache, the same as no header.

Without the hint the request neither reads nor writes the cache. With it, the settings above still decide: the result is cached only if every source it reads has `cache_enabled: true` and every table's resolved TTL is above 0. The entry lives for the request's `ttl` when it gives one, otherwise for the shortest resolved TTL of the tables it read.

The hint only accepts older data in exchange for speed. It never makes a read fresher than the operator's settings allow: landing and replica freshness (`cache_ttl`, `change_signal`), `row_materialize`, `load_protected` snapshots and freshness gates apply to a hinted request exactly as to an unhinted one. See [Freshness and load: who decides](#freshness-and-load-who-decides).

`@noCache` and `-- @provisa no_cache=true` no longer exist, because with caching off by default there is nothing to bypass.

A write invalidates every cached entry the writing org holds for the tables it wrote; another org's entries for the same table are untouched. A failed invalidation fails the request instead of leaving stale entries behind.

### Size Redis for large GraphQL answers

A GraphQL answer over HTTP streams at any size. As the rows arrive from the engine, Provisa writes each root field's list to the Redis at `cache.redis_url`, as rows of JSON. Once every list is written, the body streams back out of Redis as one ordinary GraphQL document. Provisa holds one batch of rows at a time, so its own memory stays flat. Redis is where the size of the answer counts.

This happens for every GraphQL list, even with `cache.enabled: false`, so GraphQL over HTTP needs Redis to be reachable. What the cache decides is how long the lists stay. When the request opted in, they live as long as the cache entry, and a hit streams from them. Without the opt-in Provisa deletes them when the body ends. Lists left behind by a server that stopped part way expire after 10 minutes.

An answer takes about the size of its uncompressed JSON body in Redis. To measure one:

```bash
curl -s -H 'Content-Type: application/json' -H 'X-Provisa-Role: analyst' \
  -d '{"query": "{ orders { id amount } }"}' \
  http://localhost:8001/data/graphql | wc -c
```

Add up what Redis holds at its busiest:

| What | Memory |
| --- | --- |
| Cached answers | The size of each answer kept at the same time. Every distinct query, role and set of row-security values is its own entry until its TTL ends |
| Answers being sent | The size of each answer in progress, cached or not |
| Everything else in this Redis | Hot tables, cached results of the other surfaces, rate-limit counts and persisted queries |

Ten cached reports of 200 MB and four uncached exports of 500 MB running together need about 4 GB, plus the last row of the table.

**Set `maxmemory`.** Provisa reads this Redis setting before each write. Keep it below the memory the Redis host or container really has. At `0`, the Redis default on 64-bit hosts, Provisa sees no limit, and a large enough answer can grow until the operating system kills Redis.

The Redis that Provisa ships sets `maxmemory` to 75% of the container's memory limit. The rest is for what Redis uses beyond its data, such as rewriting its append-only file. Raise the limit and `maxmemory` follows:

| Install | Setting | Default limit |
| --- | --- | --- |
| Helm chart | `redis.resources.limits.memory` | 512 MiB |
| Docker Compose (`docker-compose.core.yml`) | `PROVISA_REDIS_MEMORY_MB` | 1024 MiB |

On a Redis you run yourself, set `maxmemory` in its own configuration.

**Set `maxmemory-policy` to `noeviction`.** It is the Redis default, and the shipped Redis sets it. Any other policy lets Redis drop keys Provisa still relies on: the rows of an answer being sent, or the index that says which cached entries a write must invalidate. With `noeviction` a full Redis refuses writes until entries expire or are invalidated, so Provisa stops caching before that point.

**Headroom.** Some requests can't run unless Redis records something: one counted against a role's rate limit, or one that takes a permit on a source with `max_live_concurrency`. Provisa keeps 10% of `maxmemory` free for those writes. Cached results, hot tables, persisted queries and the lists of an answer being sent are written only while Redis stays below the other 90%. Past it, a cache write is skipped and the request is answered without it. Set the share with `cache.redis_headroom_percent` (1 to 90) or `PROVISA_REDIS_HEADROOM_PERCENT`. Raise it if several Provisa processes write large results at the same moment, because each process sees only its own writes in progress. If other applications use this Redis, they can still fill the headroom.

**What happens past the limit.** When the next batch would go into the headroom, Provisa stops writing to Redis and streams the remaining rows straight from the engine. The client still receives the whole answer. It is not cached, so the same request runs the query again, and no other entry is evicted to make room for it. The body has already started by then. If the query fails after that point, the response keeps its `200` status and carries the failure in `errors` at the end of the document.

**For regular large answers, use a remote Redis and scale it vertically.** Run Redis on its own host or as a managed service, and move it to a larger node as the total grows. Provisa uses one Redis endpoint, so the limit is the memory of that node. More Provisa instances do not raise it.

**For an occasional large answer, swap is enough.** Give the Redis host swap space and set `maxmemory` above its RAM but within RAM plus swap. Redis runs commands one at a time, so a command that waits for a swapped page delays every other call. Rate limits, hot tables and cache hits all slow down while the large answer is written and read. Add RAM if this happens often.

With no `cache.redis_url`, or with `PROVISA_REDIS_EMBEDDED` set, the store runs inside the Provisa process and has no `maxmemory`. Large answers then use that process's memory. Configure a Redis server before you serve them.

The `cacheStats` query in the [Admin GraphQL API](admin-graphql.md#cache) reports `usedMemoryBytes`, `maxMemoryBytes`, `evictedKeys` and `skippedWrites`. `skippedWrites` counts the cache writes skipped for lack of room, by every Provisa process on this Redis. If it keeps rising, results are being sent without being cached, and Redis needs more memory.

## Freshness and load: who decides

Three parties have a say in how fresh a result is and how much load a query puts on the systems behind it.

- **The upstream source.** Ideally it manages its own backpressure: connection limits, statement timeouts, read replicas.
- **The operator.** Protects the platform, Provisa itself, from backpressure. When an upstream cannot protect itself, the operator protects it too. The settings for this live on sources and tables: `load_protected`, `replicate`, source `federation_hints`, the large-result redirect threshold, the Kafka cluster sinks write to, and each table's registered watermark.
- **The end user.** Trades speed against recency, one request at a time.

The operator's settings are the floor. A request can move above it, toward older data or less load; opting into the response cache is the usual example. It can never go below it. A request hint that would is refused with an error that names the operator setting.

| Request input | What it may do | Refused when |
| --- | --- | --- |
| `@route(engine: DIRECT)`, `-- @provisa route=direct` | Pick the direct driver for one source | a table the statement reads is `load_protected` or `replicate: 0` |
| `@join`, `@reorder`, `@broadcastSize`, `/*+ ... */` | Set an engine session property the source's `federation_hints` left open | it changes a property the operator set |
| `X-Provisa-Redirect-Threshold`, `@redirect(threshold:)` | Redirect a result sooner | it is higher than the operator's threshold |
| `@sink(broker:)`, `X-Provisa-Sink` broker | Repeat the operator's broker | it names another broker, or no `KAFKA_BOOTSTRAP_SERVERS` is configured |
| `@watermark` on a subscription | Repeat the table's registered watermark | it names another column, or the table has none |
| `@cached`, `-- @provisa cache=true` | Serve an older cached result | never; a cached entry is never fresher than the read that stored it |

Refusals return HTTP 403 with code `query.operator_floor`, SQLSTATE `42501` over pgwire, and `PERMISSION_DENIED` over Flight and gRPC.

A table that is `load_protected` or `replicate: 0` is never read live by a query on any transport. Queries read its replica. Only the replication and its refreshes read the source: a refresh runs when a `cache_ttl` or freshness check calls for one, and with neither the replica is built once and then refreshed only through a change feed or the scheduler. On such a table with an `off_peak_window` (on the table or its source, read in `off_peak_tz`), a refresh runs only while the window is open: one that falls due or is asked for outside it waits for the window's next opening, and a window with no `cache_ttl` refreshes once per opening. The first build is never held, because reads of the table wait for it.

### The `replicate` setting

`replicate` is an integer on a table. A table with no value takes its source's, and when neither is set the global threshold applies. A replica is a copy of a source table kept in the engine's store and refreshed on the table's timeliness settings; it is not a continuous change stream.

| Value | Name | Meaning |
| --- | --- | --- |
| not set | Default | The global threshold applies |
| `-1` | Never | Read live wherever a live path exists. Replicated only on an engine that cannot read the source in place |
| `N` above 0 | Hot-N | Read live until the table passes N governed statements per interval, then served from its replica |
| `0` | Always | Reads come from the replica |

Only Always is a guarantee. Never and the Hot values are best effort. `load_protected` with `replicate: -1` is refused at config load and at save. A source with `replicate: 0` has no live attach on any engine, so every table of it is served from its replica.

The floor is judged by the tables a statement reads. A statement that reads no replica-served table keeps its direct route even when its source has other replicated tables.

A replica is indexed on its declared primary key and on the columns its declared relationships join on, built after it lands. Where those indexes speed up joins, where to keep replicas and how to choose their freshness are in [Replicas](replicas.md).

### Row-level replication

A very large table is a poor fit for a replica of the whole table: the copy is slow to build, large to store, and most of it may never be read. Set `row_materialize: true` on such a table and Provisa copies only the rows that queries ask for.

```yaml
tables:
  - source_id: orders-db
    domain_id: sales
    schema: shop
    table: orders
    row_materialize: true
    cache_ttl: 300
    columns:
      - name: order_id
        data_type: bigint
        is_primary_key: true
        visible_to: [analyst]
      - name: region
        data_type: varchar
        visible_to: [analyst]
      - name: amount
        data_type: decimal(12,2)
        visible_to: [analyst]
```

In the admin UI this is **Replicate row by row** on the table's edit form. The form offers it when the source's type can fetch rows by key.

The first query for order 42 reads that row from the source and stores it. Later queries for order 42 read the stored row until its TTL passes. Nothing is copied ahead of time.

#### What the table must declare

- **A primary key.** Mark the column with `is_primary_key: true`. Provisa trusts the key you declare and does not check the source for duplicates.
- **A `cache_ttl`**, on the table or on its source. The global default does not count.
- **A source that can fetch rows by key.** See the table under [Which filters each source accepts](#which-filters-each-source-accepts).

`row_materialize` cannot be combined with `materialize: true`. A table that breaks one of these rules is refused when the configuration loads and when the table is saved.

#### When it applies

Row-level replication is for a source the engine cannot attach. [What an engine changes](engines.md#what-an-engine-changes) lists what each engine attaches. Where the engine can attach the source, it reads the table live and ignores `row_materialize`.

A query on a single source that Provisa sends straight to that source's own driver also reads live. The stored rows serve queries the engine runs, such as a join to a table in another source.

#### Every query needs a filter

When the engine runs a query that reads the table, the query has to narrow it in one of three ways:

- **By key.** `order_id = 42`, `order_id IN (42, 43)`, or several such equalities joined by `OR`. A key of several columns needs one value for each column.
- **By a join.** `FROM customers c JOIN orders o ON o.customer_id = c.id`. Provisa works out which `customer_id` values the join needs and fetches those orders. The row-level table is the one named after `JOIN`, it is joined once, its `ON` condition is one equality between two columns, and its primary key is a single column. A row-level table named after `FROM` needs a filter of its own. A `LIMIT` on such a join does not reduce what is fetched. A `RIGHT` or `FULL JOIN` that needs every row of the table is refused until you add a filter on it.
- **By another column.** `region = 'east' AND amount > 100`. The comparison is with a literal or a bound parameter, using `=`, `<>`, `<`, `<=`, `>`, `>=`, `IN`, `BETWEEN`, `LIKE` or `IS NULL`, combined with `AND`, `OR` and `NOT`.

The filter belongs in the `SELECT` that names the table. A filter in an outer or nested query does not count.

A query with no filter is refused before it runs, over every protocol. HTTP returns status 400 with the code `data.row_level_filter_required`:

```text
Table 'orders' is replicated row by row because it is large, so it is not read whole: add a filter on its columns, or join it on its key to a relation that is filtered.
```

A filter can still match most of the table. Provisa then fetches all of those rows, in batches, within the request's time limit.

A materialized view cannot read a row-level table, because the table holds only the rows that queries have asked for.

#### Which filters each source accepts

| Source | By key or join | By another column |
| --- | --- | --- |
| SQL databases and warehouses read through their own driver, such as MySQL, Oracle, SQL Server, Snowflake and BigQuery | Yes | Yes |
| PostgreSQL through PgBouncer | Yes | No |
| Cassandra, Cosmos DB, Druid, Elasticsearch, Kafka, MongoDB, Neo4j, Pinot | Yes | No |
| Redis | Yes, though each fetch scans all of the table's keys | No |
| Delta Lake, Hive, Iceberg | Yes | No |
| Files, SharePoint, Splunk, Salesforce, ServiceNow, Jira, CloudOps | Yes | No |
| Remote GraphQL, remote gRPC, OpenAPI | By its key, when the key is a single column and the API has an operation that returns rows for a list of keys | No |

A filter the source cannot apply is refused with the code `data.row_level_filter_not_pushable`. Filter on the key instead.

#### Freshness

A row fetched by its key, or by a join on the key, has its own age. A query reuses a stored row while it is younger than the reader's TTL, which is the table's `cache_ttl` or the role's `role_ttl`, whichever is longer. An older row is fetched again, and only that row. A key the source no longer has is removed from the store.

A join on any other column goes by value. With `JOIN orders o ON o.customer_id = c.id`, the first query that needs customer 5 fetches all of customer 5's orders, and their age is the age of that fetch. An order of customer 5 that is already stored, because a query asked for it by its key, does not stand in for the rest. Once the fetch is older than the TTL, all of customer 5's orders are fetched again and replaced together. An order the source has since moved to customer 6 stays in the store under its new value, so it is not missing from customer 6's orders.

Rows fetched by another filter share the age of that fetch. The same filter with the same values is answered from the store until the TTL passes; a different filter goes to the source, even when it selects some of the same rows. Fetching a filter again replaces all the rows it selects in one step, so a reader sees either the old set or the new one.

On a Kafka source, or a table with `change_signal: debezium` or `change_signal: kafka`, a change to a stored row has Provisa fetch that row again in the background. Reads by key, and joins on the key, therefore keep using a stored row after its TTL has passed. A change to a row nobody has asked for is ignored. Because of that, joins and filters on other columns still go by the TTL.

With any other change signal, every read goes by the TTL. That includes `change_signal: native` on MongoDB, Cosmos DB and PostgreSQL: Provisa takes from those feeds that the table changed, not which row.

### Hot replication

A table whose `replicate` is not set, or is `N` above 0, is read live until it is busy.

```yaml
replication:
  hot_threshold: 100       # statements per interval for a table left at Default
  hot_interval: 60         # seconds: the window the count is taken over, and how often it is judged
  hot_max_rows: 10000000   # a larger table is not replicated for being busy
```

| Setting | Environment variable | Default |
| --- | --- | --- |
| `replication.hot_threshold` | `PROVISA_REPLICATION_HOT_THRESHOLD` | 100 |
| `replication.hot_interval` | `PROVISA_REPLICATION_HOT_INTERVAL` | 60 |
| `replication.hot_max_rows` | `PROVISA_REPLICATION_HOT_MAX_ROWS` | 10000000 |

All three are operator settings: the admin UI shows them under Hot Tables, and a saved value applies at the next evaluation.

How a table is counted:

- A governed statement counts each table it reads once, however many times it reads it.
- A statement answered from the response cache does not count. It put no load on the source.
- A statement governance refused does not count.

A table is promoted when its count reaches its threshold (its own `N`, else its source's, else `hot_threshold`) and demoted when the count falls below half of it. Promotion requests a replica build; the table is read live until that build completes, then from the replica. Demotion returns reads to the source at once.

A table is not promoted when it holds more rows than `hot_max_rows`, when its change signal is `ttl` or `ttl_probe` and neither it nor its source declares a `cache_ttl`, or when the Redis hot tier already manages it. The table's summary in the admin UI states which.

The counts live in Redis. With a shared Redis (`cache.redis_url`) they cover every process of the deployment. With the embedded Redis they are per process, so promotion runs only when one worker serves requests; with several workers and no shared Redis nothing is promoted, and the summary says so.

## Authentication

```yaml
auth:
  provider: simple           # none, firebase, keycloak, oauth, simple
  superuser:
    username: admin
    password: ${env:PROVISA_SUPERUSER_PASSWORD}
  simple:
    allow: true
    jwt_secret: ${env:PROVISA_JWT_SECRET}
    users:
      - username: admin
        password_hash: "$2b$12$..."
        roles: [admin]
  role_mapping:
    - claim: groups
      contains: data-analysts
      provisa_role: analyst
    default_role: analyst
```

### Auth Provider Types

| Provider | Use Case | Token Validation |
| ---------- | ---------- | ----------------- |
| `simple` | Local dev/testing. Users defined in YAML. | JWT signed with `PROVISA_JWT_SECRET` |
| `firebase` | Firebase Authentication (all methods). | `firebase-admin` SDK `verify_id_token()` |
| `keycloak` | Keycloak OIDC. Tenant + client roles mapped. | JWKS-based JWT validation |
| `oauth` | Generic OIDC (Okta, Azure AD, Auth0, PingFederate). | JWKS from discovery URL |
| `basic` | Self-contained deployments. Accounts live in Provisa's own store. | bcrypt password, or SCRAM-SHA-256 on pgwire |

Superuser credentials (`superuser` block) work with any provider and always resolve to admin role with all capabilities. Use them for initial setup before external auth is configured.

### SCRAM-SHA-256 (`auth.scram`)

```yaml
auth:
  provider: basic
  scram: true
```

This makes pgwire advertise SASL with `SCRAM-SHA-256`, so a password is proved and never sent in cleartext. It applies only to the `basic` provider, since no other provider holds the RFC 5802 verifiers SCRAM needs, and channel binding isn't offered.

Verifiers cannot be derived from existing bcrypt hashes. One is written whenever a password passes through in plaintext, so each user's first SCRAM connection follows their next signup, login, password change or admin reset. Until then that user's connections fall back to the cleartext exchange over TLS; the wire does not reveal who has migrated.

### Login throttling (`auth.login_throttle`)

```yaml
auth:
  login_throttle:
    max_attempts: 5      # failures within the window before lockout
    window_seconds: 300  # how far back failures are counted
    lockout_seconds: 900 # how long a locked-out subject is refused
```

Throttling is on by default with the values shown, and the block only tunes them. The counter sits at the credential-validation layer, so failures over HTTP, pgwire and Bolt accumulate against the same subject and a lockout holds on every surface. It is per process: several API workers each allow up to `max_attempts`.

### Personal access tokens

PATs need no configuration block. They're always accepted, and their store is created with the rest of the control-plane schema. What you can configure is the expiry a user may ask for when issuing one: 1 to 366 days, or none for a token that doesn't expire. See [Security Model](security.md#personal-access-tokens).

### Mutual TLS

Client-certificate verification is configured with environment variables, alongside the TLS certificate settings it extends, and has no place in `provisa.yaml`.

| Variable | Default | Meaning |
| ---------- | --------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | unset | PEM bundle of the CA(s) permitted to sign client certificates. Setting it turns client-certificate verification on |
| `PROVISA_MTLS_MODE` | `required` once a CA is set | `required` or `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | `false` | Require the certificate's common name to equal the username the connection authenticates as |

Each one takes a per-protocol override, named the same way as the TLS settings. A mode set without a CA, or a mode that is neither `required` nor `optional`, stops startup, so the server never serves connections the operator believes are verified when they aren't.

### Addressing an org over TLS

There's nothing to configure. On a multi-org deployment, pgwire and Bolt read the org from the hostname the client dialed, carried in the TLS ClientHello, exactly as HTTP reads it from the `Host` header. A client connecting to `acme.provisa.dev` requests org `acme`; the request is refused unless the authenticated principal is a member. Connecting by IP address requests no org, which is every connection on a single-org deployment.

### Full Auth Config Example (commented out)

```yaml
# auth:
#   provider: firebase
#
#   superuser:
#     username: admin
#     password: ${env:PROVISA_SUPERUSER_PASSWORD}
#
#   firebase:
#     project_id: ${env:FIREBASE_PROJECT_ID}
#     service_account_key: ${env:FIREBASE_SERVICE_ACCOUNT}
#
#   # keycloak:
#   #   server_url: https://keycloak.example.com
#   #   # kc-tenant: set to your Keycloak tenant name (e.g. provisa)
#   #   client_id: provisa-app
#   #   client_secret: ${env:KEYCLOAK_CLIENT_SECRET}
#
#   # oauth:
#   #   discovery_url: https://login.example.com/.well-known/openid-configuration
#   #   client_id: provisa
#   #   client_secret: ${env:OAUTH_CLIENT_SECRET}
#   #   role_claim: groups
#   #   audience: provisa-api
#
#   role_mapping:
#     - claim: custom_claims.role
#       value: admin
#       provisa_role: admin
#     - claim: groups
#       contains: data-analysts
#       provisa_role: analyst
#     default_role: analyst
```

## Upsert Mutations

For tables with a primary key, Provisa generates `upsert_<table>` mutation fields. These compile to an upsert in the target dialect: `INSERT ... ON CONFLICT (pk) DO UPDATE SET ...` on PostgreSQL, `ON DUPLICATE KEY UPDATE` on MySQL.

```graphql
mutation {
  upsert_orders(objects: [{id: 1, amount: 150.00, region: "us"}]) {
    affected_rows
  }
}
```

Conflict columns are derived from PK metadata. All column visibility and write permission rules apply.

## Distinct On

The `distinct_on` argument selects the first row for each distinct value of the specified columns. Available on root query fields.

```graphql
{
  orders(distinct_on: [region], order_by: [{region: asc, created_at: desc}]) {
    region
    amount
    created_at
  }
}
```

Compiles to `SELECT DISTINCT ON (region) ...` in PostgreSQL. On a dialect with no `DISTINCT ON`, Provisa writes the same result with a window function, a polyfill of PostgreSQL's behaviour. The [polyfill pages](conformance/polyfill/index.md) list each engine's polyfills.

## Write Restriction Presets

A write restriction sets columns itself on insert and update. Presets are declared in the `presets` list of the grant, per role and operation.

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales-analytics
    schema: public
    table: orders
    columns:
      - {name: amount, visible_to: [analyst]}
      - {name: created_by, visible_to: [analyst]}
      - {name: created_at, visible_to: [analyst]}
      - {name: source_system, visible_to: [analyst]}
    write_grants:
      - role: analyst
        operation: insert
        columns: [amount]
        presets:
          - {column: created_by, source: session, name: user_id}   # from the request's session
          - {column: created_at, source: now}                      # time of the write
          - {column: source_system, source: literal, value: provisa}
```

| Source | Behavior |
| -------- | ---------- |
| `session` | Injects the value of the named session variable (`name`) of the request |
| `now` | Injects the time of the write |
| `literal` | Injects a constant (`value`) |

Presets are added to the statement during compilation, before SQL generation. The statement may not supply a preset column, and a preset column is not in the mutation input type.

## Inherited Roles

Rights and role lists inherit differently.

| | Child role gets |
|---|---|
| **Rights** (capabilities, domains, regions) | What the child is given, narrowed to what its parent roles hold |
| **Role lists** (column restrictions, and the roles a metric, function or webhook names) | Every list that names a parent role admits the child too, beside the lists that name the child |

A role names the roles it inherits from in `parents`, in order. What the role holds is what it is given, narrowed to the union of what its parent roles hold. A role with no parents holds exactly what it is given. A parent role's narrowing reaches every child and grandchild below it. `"*"` stands for every data domain: a parent role holding `"*"` accepts any domain a child role lists, and a child role listing `"*"` reaches what its parent roles reach. A parent role listing a domain also holds the domains under it in the domain tree.

A child role reads only the rows its parent roles could read. The child role's row predicate is the child's own rule AND the OR of each parent's rules. A parent role with no row rule allows every row. When a child role has no row rule of its own, the child role reads under its parent roles' combined rules. The result is one plain predicate per role, right and table.

Provisa ships standard roles (`viewer`, `analyst`, `data_writer`, `developer`, `modeler`, `data_product_owner`, `data_steward`, `security_admin`, `dq_steward`, `source_admin`, `member_admin`, `org_operator`, `org_admin`, `platform_admin`, and `sandbox` for Try it Out visitors). [Access Model](access-model.md#capabilities) lists what each one adds. They are Provisa's and cannot be edited or declared in a config file; extend one with a role of your own that names it in `parents`.

```yaml
roles:
  - id: sales_analyst
    description: Queries the sales analytics domain.
    parents: [analyst]
    capabilities: [usage, query_development, glossary_read, data_product_read]
    domain_access: [sales-analytics]
  - id: junior_analyst
    description: A new analyst, who reads the data and does not develop queries.
    parents: [sales_analyst]        # holds usage and glossary_read, and reads the columns restricted to sales_analyst
    capabilities: [usage, glossary_read]
    domain_access: [sales-analytics]
  - id: auditor
    description: Reads the sales analytics domain's records for audit.
    capabilities: []
    domain_access: [sales-analytics]
    parents: [viewer]
  - id: audit_lead
    description: Leads audits; holds both roles' capabilities and reads what each reads.
    capabilities: []
    domain_access: [sales-analytics]
    parents: [junior_analyst, auditor]
```

Each parent must be an existing role, named once, not the role itself, and may not close a cycle; each is refused at save.

## Scheduled Triggers

Cron-based triggers call a webhook URL on a schedule, through APScheduler.

```yaml
scheduled_triggers:
  - name: daily-report
    cron: "0 8 * * *"           # 8:00 AM daily
    webhook_url: https://hooks.example.com/daily-report
    enabled: true
  - name: hourly-sync
    cron: "0 * * * *"           # every hour
    webhook_url: https://hooks.example.com/sync
    enabled: false
```

Scheduled tasks are managed via the admin UI (enable/disable toggle) or the `toggle_scheduled_task` admin mutation.

A trigger can fire on a registered table instead of a schedule: `on: {table, event}` names the table as `source_id.schema.table` and the event, `change`, `error` or `quarantine`. A `command` trigger runs a registered command as its `role`, through the command's own governed dispatch, and gives it what fired as arguments. A change gives `table` and, where the change signal carries it (Kafka, Debezium), the landed batch as `changes`. An `error` or `quarantine` event gives `table`, `event`, `reason` and `error`. A trigger whose command declares an argument the trigger does not give is refused at save. A change fires once per burst its change signal reports, or once a write made through Provisa lands; a table served from its replica fires when a build lands rows that differ from the last. A command's own write is a change, so triggers chain. Each run is recorded with its time, its outcome (`succeeded`, `refused` or `failed`), its error and what fired it, and the `scheduledTasks` admin query lists it. Only prod's triggers fire, and nothing is installed in a source database.

```yaml
scheduled_triggers:
  - id: bronze_to_silver
    on: {table: bronze_pg.public.bronze, event: change}
    command: promote_to_silver
    role: loader
  - id: alert_on_quarantine
    on: {table: bronze_pg.public.bronze, event: quarantine}
    command: notify_steward      # declares arguments table, reason
    role: loader
```

## OrderBy Format

OrderBy uses the `{column: direction}` format with a 6-value direction enum:

```graphql
{
  orders(order_by: [{created_at: desc_nulls_last}, {amount: asc}]) {
    id
    created_at
    amount
  }
}
```

| Direction | SQL |
| ----------- | ----- |
| `asc` | `ASC` |
| `desc` | `DESC` |
| `asc_nulls_first` | `ASC NULLS FIRST` |
| `asc_nulls_last` | `ASC NULLS LAST` |
| `desc_nulls_first` | `DESC NULLS FIRST` |
| `desc_nulls_last` | `DESC NULLS LAST` |

Relationship ordering is supported via nested objects:

```graphql
{
  orders(order_by: [{customer: {name: asc}}]) {
    id
    customer { name }
  }
}
```

## Observability

```yaml
observability:
  endpoint: "http://localhost:4319"   # OTLP collector; env OTEL_EXPORTER_OTLP_ENDPOINT overrides
  service_name: provisa               # env OTEL_SERVICE_NAME overrides
  sample_rate: 1.0                    # 0.0–1.0; TraceIdRatioBased sampler
  log_level: WARNING                  # env OTEL_LOG_LEVEL overrides
  compact_batch_size: 1000
  telemetry_filter:
    redact_sql_literals: false        # strip literal values from db.statement before export
    redact_attributes: []             # attribute keys dropped entirely before export
  # support_endpoint: ""              # env PROVISA_SUPPORT_OTLP_ENDPOINT; off by default
  support_telemetry_filter:
    redact_sql_literals: true         # default on — strip literals before sending to support
    redact_attributes: []             # additional keys dropped before sending to support
```

### Telemetry Filters

Provisa runs two independent OTLP export paths: your internal collector and the optional Provisa support endpoint. Each path has its own filter. The filters run before spans leave the process, and the original span objects are never changed.

**`telemetry_filter`.** Controls what reaches your internal collector.

| Key | Type | Default | Description |
| ----- | ------ | --------- | ------------- |
| `redact_sql_literals` | bool | `false` | Replaces string and numeric literals in `db.statement` with `?` |
| `redact_attributes` | list[str] | `[]` | Attribute keys dropped entirely from every span |

**`support_telemetry_filter`.** Controls what reaches the Provisa support endpoint. SQL literal redaction defaults to `true` on this path, since query data belongs to you.

| Key | Type | Default | Description |
| ----- | ------ | --------- | ------------- |
| `redact_sql_literals` | bool | `true` | Replaces string and numeric literals in `db.statement` with `?` |
| `redact_attributes` | list[str] | `[]` | Attribute keys dropped entirely from every span |

With `redact_sql_literals: true`, this span attribute:

```yaml
db.statement: SELECT * FROM orders WHERE region = 'us-west' AND amount > 500
```

becomes:

```yaml
db.statement: SELECT * FROM orders WHERE region = ? AND amount > ?
```

### Support Endpoint

`support_endpoint` (or the environment variable `PROVISA_SUPPORT_OTLP_ENDPOINT`) forwards telemetry to Provisa support for diagnostics. When it's unset, no data leaves your infrastructure this way. The support filter works independently of the internal one, so you can redact SQL literals from both exports and still share span timing and error data with support.

### Endpoint Protocol Detection

Provisa selects OTLP/HTTP or OTLP/gRPC from the endpoint URL scheme. URLs starting with `http://` or `https://` use OTLP/HTTP, with `/v1/traces`, `/v1/metrics`, and `/v1/logs` appended automatically. Any other scheme uses OTLP/gRPC with `insecure=True`.

### Sending Telemetry to Your Own Provider

You can send Provisa's telemetry to Datadog, Honeycomb, Grafana Cloud or any other OTLP-capable provider and keep Provisa's own trace tables. Which setup works depends on how your federation engine gets its trace rows.

Every span also goes to an in-process buffer that doesn't depend on any exporter. The recent-traces list on Admin > Observability reads that buffer, so it works with any `endpoint`, or none.

The ops `traces` table is the record the `queries` report joins on `trace_id` for stage timings, route, engine and cache result. Two paths fill it:

- **Engines with the `otel` catalog (Trino).** Rows arrive only through Provisa's OpenTelemetry collector. Its `otlphttp/parquet` exporter writes Parquet, and the compaction job loads it into Iceberg. Keep `observability.endpoint` on that collector and add your provider as another exporter in the collector's pipelines. If you point `endpoint` straight at the provider, the collector never sees the spans. The `traces` table stops filling and the `queries` report loses its trace join.
- **Native engines (DuckDB).** Provisa writes the `traces` rows itself, whatever `endpoint` is. You can point `endpoint` at your provider. If you run the `otlp2sql` receiver instead (see [Deployment](deployment.md#telemetry-backend-otlp2sql)), `endpoint` must stay on that receiver.

To add a provider to the collector, define one more exporter in `observability/otel-collector-config.yaml` and list it in the `traces` pipeline next to `otlphttp/parquet`:

```yaml
exporters:
  otlphttp/provider:
    endpoint: https://YOUR_PROVIDER_OTLP_ENDPOINT
    headers:
      # The header name and value format are your provider's.
      Authorization: ${env:YOUR_PROVIDER_API_KEY}

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [filter/parquet_traces, batch]
      exporters: [otlphttp/parquet, otlphttp/provider, debug]
```

Set `YOUR_PROVIDER_API_KEY` in the collector's environment and restart the collector. The `traces` pipeline runs the `filter/parquet_traces` processor, so your provider receives the same spans as the `traces` table: Provisa's own, without the control plane's database statement spans. To send everything the collector receives, add a second pipeline, for example `traces/provider`, that has the `otlp` receiver, the `batch` processor and only the provider exporter.

Admin > Observability warns when an endpoint is set and the `traces` table has received no rows for ten minutes. If Provisa has been idle that is expected. Otherwise, check that the endpoint is Provisa's collector.

## Federation Engine

Configuring a federation engine is optional. The default is `duckdb`, which needs no configuration and runs in process with no external service. Choose another engine when you need MPP scale or want to reuse a warehouse you already have.

Precedence: `PROVISA_ENGINE` env var → persisted admin-UI `federation_engine` config field → `duckdb`. Changes take effect on service restart.

### Engine overview

| Engine key | Label | Dialect | MPP | External-link mechanism | Auth |
| ----------- | ------- | --------- | ----- | ------------------------ | ------ |
| `trino` | Provisa Federation Engine | Trino SQL | Yes | Trino catalogs (broad connector set) | JDBC credentials |
| `trino-byo` | Trino | Trino SQL | Yes | Same as `trino`; unmanaged coordinator | JDBC credentials |
| `pg` | PostgreSQL | PostgreSQL | No | FDW / pg_duckdb | PostgreSQL credentials |
| `duckdb` | DuckDB | DuckDB | No | Extension-native ATTACH | None (in-process) |
| `clickhouse` | ClickHouse (embedded) | ClickHouse | Yes | S3 / IcebergS3 / DeltaLake table engines | chdb (in-process, no auth) |
| `clickhouse-server` | ClickHouse (Server / Cloud) | ClickHouse | Yes | S3 / IcebergS3 / DeltaLake table engines | ClickHouse credentials |
| `snowflake` | Snowflake | Snowflake | Yes | External stage + external table | `PROVISA_ENGINE_URL` |
| `databricks` | Databricks | Databricks SQL | Yes | Unity Catalog external tables via REST | `PROVISA_ENGINE_URL` (bearer token + `http_path`) |
| `bigquery` | BigQuery | BigQuery | Yes | BigQuery external / BigLake tables | `GOOGLE_APPLICATION_CREDENTIALS` |
| `fabric` | Microsoft Fabric | T-SQL | Yes | OneLake shortcuts → OPENROWSET | Azure AD (`az login` or managed identity) |
| `synapse` | Azure Synapse | T-SQL | Yes | ADLS OPENROWSET / external tables | Azure AD |
| `mysql` | MySQL | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `mariadb` | MariaDB | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `oracle` | Oracle Database | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `mssql` | Microsoft SQL Server | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `db2` | IBM Db2 | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `redshift` | Amazon Redshift | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `greenplum` | Greenplum | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `cockroachdb` | CockroachDB | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `yugabytedb` | YugabyteDB | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `opengauss` | openGauss | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `tidb` | TiDB | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `singlestore` | SingleStore | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `vertica` | Vertica | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `exasol` | Exasol | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `saphana` | SAP HANA | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `monetdb` | MonetDB | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `firebird` | Firebird | Per-dialect | No | None (land-only) | Per-dialect credentials |
| `sqlalchemy` | Other relational database (by connection URL) | Per-dialect | No | None (land-only) | Per-dialect credentials |

### Engine reference

#### trino / trino-byo

`trino` is the managed Provisa coordinator; `trino-byo` connects to your own Trino cluster. Both use Trino SQL and have the broadest source type reach.

```bash
PROVISA_ENGINE=trino
TRINO_HOST=trino.internal
TRINO_PORT=8080
```

Materialization store defaults to `TENANT_DATABASE_URL` (PostgreSQL).

#### pg

This engine federates via the postgres_fdw (SQL/MED) and pg_duckdb extensions. It runs on a single node with no MPP. It works best when your data already lives in PostgreSQL and you want to join in a few remote sources.

```bash
PROVISA_ENGINE=pg
# Connection uses the standard PG_* env vars
```

Materialization store defaults to `TENANT_DATABASE_URL`.

#### duckdb

The default engine runs in process with no external service. `PROVISA_DATA_DIR` controls where the embedded store lives (`~/.provisa` by default).

```bash
PROVISA_ENGINE=duckdb   # or omit — this is the default
```

The materialization store defaults to `~/.provisa/materialize.duckdb`. It's the only engine whose default store isn't PostgreSQL.

#### clickhouse (embedded) / clickhouse-server

`clickhouse` uses chdb (in-process). `clickhouse-server` connects to an external ClickHouse instance or ClickHouse Cloud. Both read Delta Lake, Iceberg, and Hudi directly via native ClickHouse table engines.

```bash
# External server
PROVISA_ENGINE=clickhouse-server
PROVISA_ENGINE_URL="clickhouse://user:pass@host:8123/db"
```

Materialization store defaults to `TENANT_DATABASE_URL`.

#### snowflake

The warehouse is the engine. Snowflake runs the queries, and Provisa pushes source data through external stages.

```bash
PROVISA_ENGINE=snowflake
PROVISA_ENGINE_URL="snowflake://user:pass@account/db/schema?warehouse=WH"
```

Materialization store defaults to `TENANT_DATABASE_URL`.

#### databricks

Unity Catalog external tables bridge Provisa-managed sources into Databricks SQL.

```bash
PROVISA_ENGINE=databricks
PROVISA_ENGINE_URL="databricks://token:TOKEN@my-workspace.azuredatabricks.net?http_path=/sql/1.0/warehouses/xxxx"
```

Materialization store defaults to `TENANT_DATABASE_URL`.

#### bigquery

Provisa uses BigQuery external and BigLake tables. The project comes from the URL or `GOOGLE_CLOUD_PROJECT`, and auth is by service-account key.

```bash
PROVISA_ENGINE=bigquery
PROVISA_ENGINE_URL="bigquery://my-project?location=US"
# GOOGLE_APPLICATION_CREDENTIALS=/path/to/key.json
```

Materialization store defaults to `TENANT_DATABASE_URL`.

#### fabric / synapse

Both use T-SQL over TDS with Azure AD auth (`az login` or managed identity). Omit `PROVISA_ENGINE_URL` to read connection details from env vars instead.

```bash
PROVISA_ENGINE=fabric
# FABRIC_SQL_SERVER=...   FABRIC_DATABASE=...
# or: PROVISA_ENGINE_URL set explicitly

PROVISA_ENGINE=synapse
# SYNAPSE_SQL_SERVER=...  SYNAPSE_DATABASE=...
```

Materialization store defaults to `TENANT_DATABASE_URL`.

#### Relational-database engines (mysql, mariadb, oracle, mssql, db2, redshift, greenplum, cockroachdb, yugabytedb, opengauss, tidb, singlestore, vertica, exasol, saphana, monetdb, firebird) and `sqlalchemy`

One key per network-addressable relational database, all on the same land-only runtime (no federation to external sources): every source lands into the store and is queried there. The key selects the database; `PROVISA_ENGINE_URL` carries the DSN its dialect takes. `sqlalchemy` is the catch-all for a database with no key of its own. File-embedded stores (SQLite, Access) are not offered, because the server has to be reachable over the network.

```bash
PROVISA_ENGINE=mysql
PROVISA_ENGINE_URL="mysql+pymysql://user:pass@host:3306/db"
```

Some of these databases need a SQLAlchemy dialect and a driver that the base install leaves out. Each ships as a pip extra named after its engine key, and `all-drivers` installs every one:

| Engine key | Install | Example `PROVISA_ENGINE_URL` |
| --- | --- | --- |
| `cockroachdb` | `pip install 'provisa[cockroachdb]'` | `cockroachdb://user:pass@host:26257/db` |
| `db2` | `pip install 'provisa[db2]'` | `db2+ibm_db://user:pass@host:50000/db` |
| `exasol` | `pip install 'provisa[exasol]'` | `exa+websocket://user:pass@host:8563/schema` |
| `firebird` | `pip install 'provisa[firebird]'` | `firebird+firebird://user:pass@host:3050/path/to/db.fdb` |
| `monetdb` | `pip install 'provisa[monetdb]'` | `monetdb://user:pass@host:50000/db` |
| `opengauss` | `pip install 'provisa[opengauss]'` | `opengauss://user:pass@host:5432/db` |
| `saphana` | `pip install 'provisa[saphana]'` | `hana+hdbcli://user:pass@host:39015/db` |
| `vertica` | `pip install 'provisa[vertica]'` | `vertica+vertica_python://user:pass@host:5433/db` |

Firebird also needs the Firebird client library on the host. If the extra for the selected key is missing, building the engine fails with an error that names the command to run, for example `the 'vertica' federation engine needs the 'vertica' extra (module 'sqla_vertica_python' is not installed): pip install 'provisa[vertica]'`. The federation engine list in the admin UI shows that key as unavailable, with the same hint.

Materialization store defaults to `TENANT_DATABASE_URL`.

### Materialization store

When a source cannot attach live (no ATTACH connector for the selected engine), it lands into the engine's materialization store. Resolution order: explicit `PROVISA_MATERIALIZE_URL` → engine's declared default → hard error (no silent fallback).

The `pg` engine's store is the database it runs in. Other engines declare their own default, most often `TENANT_DATABASE_URL` (PostgreSQL). Override any engine but `pg` with `PROVISA_MATERIALIZE_URL`. On `pg`, a store naming any other database stops the server at start.

The store decides what a replica's indexes do for joins. A PostgreSQL store indexes replicas and an engine that runs SQL in it reads those indexes, while DuckDB joins its embedded file's replicas over a per-statement copy. See [Replicas](replicas.md#use-a-relational-database-as-the-replica-store-where-the-engine-runs-sql-in-it).

### Per-source federation hints

Extended connection parameters that standard host/port/user/password fields cannot carry go in `federation_hints` on the source. See the source type reference above for per-type hint keys. A consolidated example:

```yaml
sources:
  - id: my-databricks
    type: databricks
    host: my-workspace.azuredatabricks.net
    password: ${env:DATABRICKS_TOKEN}
    federation_hints:
      http_path: /sql/1.0/warehouses/xxxx   # required for Databricks sources

  - id: my-snowflake
    type: snowflake
    host: org.snowflakecomputing.com
    username: svc_provisa
    password: ${env:SNOWFLAKE_PASSWORD}
    federation_hints:
      account: myorg-myaccount
      warehouse: COMPUTE_WH

  - id: my-clickhouse
    type: clickhouse
    host: ch.example.com
    port: 8123
    password: ${env:CLICKHOUSE_PASSWORD}
    federation_hints:
      secure: "true"           # enable TLS on the HTTP interface

  - id: r2-parquet
    type: parquet
    path: s3://my-bucket/data/events.parquet
    federation_hints:
      access_key_id: ${env:R2_ACCESS_KEY}
      secret_access_key: ${env:R2_SECRET}
      account_id: ${env:R2_ACCOUNT_ID}   # Cloudflare R2 account (S3-compatible)
```

For Google Cloud sources, set `GOOGLE_APPLICATION_CREDENTIALS` to the path of your service-account key file. For Fabric and Synapse, sign in with `az login` (developer) or a managed identity (production); the engine reads the credentials through `azure-identity`'s `DefaultAzureCredential`.

## Environment Variables

| Variable | Default | Description |
| ---------- | --------- | ------------- |
| `PROVISA_CONFIG` | `config/provisa.yaml` | Config file path |
| `TENANT_DATABASE_URL` | `postgresql+psycopg://provisa:provisa@localhost:5432/provisa` | Control-plane store URI (SQLAlchemy); accepts `sqlite+pysqlite://…` / `duckdb://…` for the embedded desktop store |
| `PLATFORM_DATABASE_URL` | — | Platform registry URI (tenant directory, engine registry); required at startup, no fallback |
| `PROVISA_REDIS_HEADROOM_PERCENT` | `10` | Share of the Redis `maxmemory`, in percent, that cache writes leave free; sets `cache.redis_headroom_percent` when no value is stored |
| `PROVISA_REDIS_EMBEDDED` | — | `1`/`true` uses embedded fakeredis instead of a Redis server, with no Docker |
| `PG_HOST` | `localhost` | PostgreSQL host |
| `PG_PORT` | `5432` | PostgreSQL port |
| `PG_DATABASE` | `provisa` | PostgreSQL database |
| `PG_USER` | `provisa` | PostgreSQL user |
| `PG_PASSWORD` | `provisa` | PostgreSQL password |
| `PROVISA_ENGINE` | `duckdb` | Federation engine key |
| `PROVISA_ENGINE_URL` | — | Connection URL for URL-driven engines (Snowflake, Databricks, ClickHouse Server, BigQuery, SQLAlchemy) |
| `PROVISA_MATERIALIZE_URL` | — | Override materialization store DSN (defaults to engine's declared default) |
| `PROVISA_DATA_DIR` | `~/.provisa` | Data directory for the embedded DuckDB store |
| `TRINO_HOST` | `localhost` | Trino coordinator host |
| `TRINO_PORT` | `8080` | Trino coordinator HTTP port |
| `PROVISA_ENGINE_FILES_GID` | `1000` | Group Trino reads its secret files as (a Kafka source's SASL settings, a code host's client key) when Provisa runs as neither root nor Trino's user, as a native app beside Trino's container does. Provisa's user must be a member of it, or the file is refused. |
| `PROVISA_PG_ENGINE_FILES_GID` | `999` | The same, for a Postgres engine's server reading a code host's client key |
| `GOOGLE_APPLICATION_CREDENTIALS` | — | Path to GCP service-account key JSON (BigQuery engine/source) |
| `GOOGLE_CLOUD_PROJECT` | — | Default GCP project (BigQuery; overridden by URL) |
| `FABRIC_SQL_SERVER` | — | Fabric Warehouse SQL endpoint (alternative to `PROVISA_ENGINE_URL`) |
| `FABRIC_DATABASE` | — | Fabric Warehouse database name |
| `SYNAPSE_SQL_SERVER` | — | Synapse serverless SQL endpoint |
| `SYNAPSE_DATABASE` | — | Synapse database name |
| `REDIS_URL` | — | Redis connection URL |
| `PROVISA_SAMPLE_SIZE` | `10000` | Default sampling limit |
| `PROVISA_DEFAULT_ROW_LIMIT` | `100` | Row cap when a query supplies no explicit `LIMIT` |
| `PROVISA_RETRY_BUDGET_SECS` | `30` | Tier-1 read-retry budget in seconds; exponential backoff with full jitter |
| `ZAYCHIK_PORT` | `8480` | Zaychik Flight SQL proxy port |
| `FLIGHT_PORT` | `8815` | Provisa Arrow Flight server port |
| `GRPC_PORT` | `50051` | Provisa Protobuf gRPC server port |
| `PROVISA_REDIRECT_ENABLED` | `false` | Enable server-side threshold redirect |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Default row count threshold |
| `PROVISA_EXACT_DECIMALS` | `false` | Write a decimal in JSON as the string of its exact digits; unset or `false`, as a number. Sets `responses.exact_decimals` when no value is stored. See [Runtime Settings](admin.md#runtime-settings) |
| `PROVISA_REDIRECT_FORMAT` | `parquet` | Default redirect format |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | S3 bucket for redirected results |
| `PROVISA_REDIRECT_ENDPOINT` | — | S3-compatible endpoint URL |
| `PROVISA_REDIRECT_ACCESS_KEY` | — | S3 access key |
| `PROVISA_REDIRECT_SECRET_KEY` | — | S3 secret key |
| `PROVISA_REDIRECT_TTL` | `3600` | Presigned URL TTL (seconds) |
| `PROVISA_MTLS_CLIENT_CA` | — | PEM bundle of the CA(s) permitted to sign client certificates; setting it turns on client-certificate verification on pgwire, Bolt, gRPC and Flight |
| `PROVISA_MTLS_MODE` | `required` once a CA is set | `required` or `optional`; any other value refuses to start |
| `PROVISA_MTLS_BIND_PRINCIPAL` | `false` | Require the certificate's common name to equal the authenticating username |
| `PROVISA_BOLT_ALLOWED_ORIGINS` | — | Comma-separated sites permitted to open a Bolt WebSocket from a browser; unset refuses every browser origin |
| `PROVISA_EXTRAS` | `firebase,vector` | Pyproject extras baked into the app image; `scripts/provisa` derives it from `dq_checker` in `~/.provisa/config.yaml` |
| `HF_ENDPOINT` | `https://huggingface.co` | Hugging Face hub a local embedding model is downloaded from; sets `embedding.hub_endpoint` when no value is stored. See [Runtime Settings](admin.md#runtime-settings) |
| `PROVISA_DQ_CHECKER` | `none` | Installer-only: `none`/`soda`/`gx`, read by `first-launch.sh` in non-interactive mode and written to `config.yaml` as `dq_checker` |
| `ANTHROPIC_API_KEY` | — | Anthropic key used when the organization stored none, on an install of one organization only. Other vendors' variables: [Where an AI key comes from](secrets.md#where-an-ai-key-comes-from) |
| `ANTHROPIC_CUSTOM_HEADERS`, `OPENAI_CUSTOM_HEADERS` | — | Leave unset with `multitenancy: true`. The vendor's SDK sends these headers on every call, so while either is set, every call through that SDK is refused with `ai.server_environment_sets` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | — | Overrides `observability.endpoint` |
| `OTEL_SERVICE_NAME` | `provisa` | Overrides `observability.service_name` |
| `OTEL_LOG_LEVEL` | `WARNING` | Overrides `observability.log_level` |
| `OTEL_COMPACT_BATCH_SIZE` | `10` | Overrides `observability.compact_batch_size` |
| `OTEL_SPAN_EXPORT_DELAY_MILLIS` | `1000` | Batch span processor flush delay |
| `PROVISA_SUPPORT_OTLP_ENDPOINT` | — | Overrides `observability.support_endpoint` |
