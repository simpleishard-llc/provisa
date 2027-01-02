# Copyright (c) 2026 Kenneth Stott
# Canary: bd0b8d35-bfcc-4465-bb89-285979f05154
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pydantic models for Provisa configuration."""

# Requirements: REQ-003, REQ-005, REQ-019, REQ-020, REQ-041, REQ-042, REQ-052, REQ-053, REQ-119,
# REQ-120, REQ-124, REQ-125, REQ-176, REQ-194, REQ-204, REQ-229, REQ-238, REQ-240, REQ-247,
# REQ-250, REQ-251, REQ-281, REQ-369, REQ-370, REQ-393, REQ-399, REQ-400, REQ-415, REQ-419, REQ-421

import re
from datetime import date, datetime
from enum import Enum
from typing import Any, Callable, ClassVar, Literal, Self, TypeVar

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from provisa.core.command_hints import CommandHints
from provisa.core.freshness_contract import FreshnessContract
from provisa.agents.contract import (
    AgentContract,
    AgentSetting,
    LayoutBlock,
    View,
    images_refusal,
    layout_refusal,
    settings_refusal,
    views_refusal,
)
from provisa.agents.embedding import site as embedded_site
from provisa.agents.plan import PlanStep, plan_refusal, reasoning
from provisa.agents.widgets import sources_refusal
from provisa.agents.skills import Skill
from provisa.core.auth_models import ApiAuth
from provisa.core.paging import PaginationConfig
from provisa.core.source_pool_size import SOURCE_POOL_MAX
from provisa.core.source_registry import (
    _MYSQL_WIRE_TYPES,
    _PG_WIRE_TYPES,
)
from provisa.core.source_type_descriptor import dialects
from provisa.core.table_log import TableLog, problem as table_log_problem
from provisa.core.regions import (
    OrgRegion,
    PlatformConfig,
    StoreConfig,
    validate_regions,
)


# The sentinel source id for DERIVED relations — defined by their declaration (view_sql,
# entity/fact lowering, metric-composed views), not scanned from an external system. Their
# provenance is the lineage of the definition, not a connector. SQL-standard vocabulary
# ("derived table"); pairs with base relations the way Denodo base/derived views do.
DERIVED_SOURCE_ID = "__derived__"

# REQ-1513: the sources every org is seeded with, which no plan sells and no plan counts. They back
# the meta and ops domains — the control plane's self-catalog, the telemetry store and the derived
# sentinel — and are written by ``_seed_built_in_sources`` on every boot and every org build, so an
# org that registered nothing at all still holds three rows. Counting them against a source ceiling
# would charge the customer for Provisa's own furniture and would put a brand-new Starter org three
# sources into its allowance.
BUILT_IN_SOURCE_IDS = frozenset({"provisa-admin", "provisa-otel", DERIVED_SOURCE_ID})

# The control plane's own source: its meta, ontology and ops tables are registered on it, and only
# its registrations are read through the views the physical table map names (REQ-884).
ADMIN_SOURCE_ID = "provisa-admin"


class SourceType(str, Enum):
    # RDBMS
    postgresql = "postgresql"
    mysql = "mysql"
    singlestore = "singlestore"
    mariadb = "mariadb"
    sqlserver = "sqlserver"
    oracle = "oracle"
    firebird = "firebird"  # Firebird 3/4/5 — DuckDB firebird community extension (REQ-899)
    duckdb = "duckdb"  # standalone .duckdb file, attached by the DuckDB engine only (REQ-900)
    # MotherDuck-hosted DuckDB database, reached LIVE via pg_duckdb's own FOREIGN DATA WRAPPER
    # (REQ-1868) — distinct from `duckdb` above, which attaches a local file and is scoped to the
    # DuckDB engine; motherduck attaches a remote cloud database on the pg engine.
    motherduck = "motherduck"
    saphana = "saphana"  # SAP HANA — generic self-only landing engine (hana+hdbcli dialect)
    # REQ-2191: a database with no named type, reached at its own SQLAlchemy URL and written in the
    # SQL dialect its admin chose (provisa/jdbc_source).
    jdbc = "jdbc"
    # Postgres-wire-compatible RDBs — reuse the postgres driver/dialect/Trino connector (REQ-950)
    cockroachdb = "cockroachdb"
    yugabytedb = "yugabytedb"
    greenplum = "greenplum"
    # MySQL-wire-compatible RDBs — reuse the mysql driver/dialect/Trino connector (REQ-950)
    tidb = "tidb"
    # Cloud DW
    snowflake = "snowflake"
    bigquery = "bigquery"
    databricks = "databricks"
    fabric = "fabric"  # Microsoft Fabric Warehouse (T-SQL over TDS, Azure AD auth)
    synapse = "synapse"  # Azure Synapse SQL (T-SQL over TDS, Azure AD auth)
    redshift = "redshift"
    athena = "athena"  # REQ-1981: Amazon Athena, through its own API (PyAthena over boto3)
    # REQ-994: a remote Trino/Presto coordinator read as a SOURCE via the SQLAlchemy trino
    # dialect and landed as a replica — distinct from Trino as the federation ENGINE, which is
    # an _ENGINE_BUILDERS key, not a SourceType. The driver already exists
    # (executor/drivers/registry.py "trino"); without this member Source.type rejects it and
    # that driver is unreachable from config.
    trino = "trino"
    # Analytics / OLAP
    clickhouse = "clickhouse"
    elasticsearch = "elasticsearch"
    pinot = "pinot"
    druid = "druid"
    exasol = "exasol"
    # Data Lake
    delta_lake = "delta_lake"
    iceberg = "iceberg"
    hive = "hive"  # storage backend (hadoop/S3/ADLS) is source.mapping["storage"], not a type
    hive_s3 = "hive_s3"  # REQ-229: Hive lake on S3 object storage — distinct type, hive connector
    # REQ-1731: a HiveServer2 endpoint reached directly over Thrift (impyla) — distinct from `hive`/
    # `hive_s3` above, which are Trino-scanned lake STORAGE (files + metastore, no query engine of
    # their own reached). This type is for when HS2 itself is the only thing reachable (no direct
    # filesystem/S3 access to the warehouse) — read-then-land on any engine, like singlestore.
    hiveserver2 = "hiveserver2"
    # NoSQL
    mongodb = "mongodb"
    # REQ-1982: Azure Cosmos DB for NoSQL, read by its own SDK on every engine.
    cosmosdb = "cosmosdb"
    # REQ-1983: Qdrant, read by its own client on every engine.
    qdrant = "qdrant"
    cassandra = "cassandra"
    redis = "redis"
    # Streaming
    kafka = "kafka"
    websocket = "websocket"  # External WebSocket feed — connect, subscribe, receive events
    rss = "rss"  # RSS 2.0 / Atom feed — poll, watermark by pubDate/updated
    # Code (REQ-1984, REQ-1993, REQ-2200, REQ-2227): the organisation's own functions, run in a
    # sandboxed worker; their tables are read per argument set and landed, as a pipeline table is.
    node = "node"
    python = "python"
    go = "go"
    rust = "rust"
    # REQ-2272: a Spark cluster's catalog, read and written over Spark Connect by its own driver.
    spark = "spark"
    # Graph / Semantic
    neo4j = "neo4j"
    sparql = "sparql"
    # File-based
    sqlite = "sqlite"
    csv = "csv"
    parquet = "parquet"
    # Other
    google_sheets = "google_sheets"
    # REQ-1923, REQ-1994: the mail, calendars and tasks of a Google account, read through
    # Google's own API by its loader (provisa/google_workspace) and landed; calendar events and
    # tasks are also written back.
    google_workspace = "google_workspace"
    # REQ-1923, REQ-1994: the mail, calendars and tasks of a Microsoft 365 account, read through
    # Microsoft Graph by its loader (provisa/microsoft365) and landed; calendar events and tasks
    # are also written back.
    microsoft_365 = "microsoft_365"
    # REQ-1996: the lines of log files matched by a glob, read by its loader (provisa/logs) and
    # landed.
    logs = "logs"
    # REQ-2494: OpenTelemetry spans a customer's services push over OTLP to the source's own
    # collector receiver, written into the source's own Iceberg tables (provisa/traces), read in
    # place and never replicated.
    traces = "traces"
    prometheus = "prometheus"
    graphql_remote = "graphql_remote"
    openapi = "openapi"
    # REQ-2192: a generic OData service (V4), reached from its URI as a built-in code source
    # (provisa/odata_source); its tables are read with filters and paging.
    odata = "odata"
    # REQ-2495: Power BI's metadata (workspaces, semantic models, reports, dashboards, activity),
    # read through its REST, admin scanner and Fabric APIs as a built-in code source.
    powerbi = "powerbi"
    # REQ-2228: a dbt project: its manifest offers its models as tables and everything dbt can run
    # as commands; the rows are read through the warehouse source the manifest names.
    dbt = "dbt"
    grpc_remote = "grpc_remote"
    airport = "airport"  # Arrow Flight server — DuckDB airport community extension (REQ-899)
    # Push receiver — external services POST JSON events (Phase AS)
    ingest = "ingest"
    # AskAmerica: U.S. government open data, served by its bundled pgwire adapter (REQ-540)
    govdata = "govdata"
    # Enterprise SaaS via Apache Calcite connectors
    sharepoint = "sharepoint"
    salesforce = "salesforce"
    servicenow = "servicenow"  # REQ-1954: read through the instance's Table API
    # REQ-2197: QuickBooks Online, its Accounting API entities read through the query endpoint
    # (simple conditions pushed into its query language) and landed.
    quickbooks = "quickbooks"
    jira = "jira"  # REQ-2069: Jira Cloud, read through its Calcite adapter (JQL pushed down)
    cloudops = "cloudops"  # REQ-1947: Azure / AWS / GCP resource inventory, read only
    splunk = "splunk"
    # File crawler — directory of CSV/Parquet/XLSX/JSON surfaced as tables
    files = "files"
    # Data-quality checkers (REQ-1443) — an external checker verifies a contract against a governed
    # table through Provisa's own pgwire endpoint, and its scan results land as a governed table.
    # Two types rather than one with a discriminator: every capabilities.yaml source option id maps
    # 1:1 to a SourceType, and the licence tier differs (soda is Elastic 2.0 and self-host only;
    # great_expectations is Apache 2.0 and cloud-eligible).
    soda = "soda"
    great_expectations = "great_expectations"
    # REQ-1934: the built-in Data Profiler — a schedule that profiles its member tables; its result
    # relations are written into the org's control plane, read in place as ingest's are.
    data_profiler = "data_profiler"
    # REQ-1328, REQ-2251: the derived source (DERIVED_SOURCE_ID) -- the views, entities, facts and
    # metric views whose rows their definitions derive from other relations. Seeded, never
    # registered; typed so every source the model holds has a type with a descriptor, whatever
    # the federation engine is named.
    derived = "derived"
    # SaaS-API sources reached via Supabase `wrappers` (REQ-1871/1874) — each a STUB: the type is
    # registrable, but no connector/dialect/driver reaches it yet. Per REQ-1874's isolation policy,
    # each will attach through its own dedicated captive Postgres+wrappers instance (the
    # pgwire-replica pattern, REQ-954/955/956), never bundled into the pg engine's own serving
    # Postgres and never sharing a captive instance across two of these types. Full catalog per
    # fdw.dev/catalog (2026-09-28): native wrappers already covered by an existing SourceType
    # (bigquery, clickhouse, duckdb, iceberg, mongodb, mysql, redis, sqlserver — snowflake is a
    # Wasm wrapper in their catalog, also already covered) are NOT duplicated here. Their `s3`
    # wrapper (CSV/JSONL/Parquet objects) is likewise not duplicated: csv/parquet take s3:// paths
    # and `files` takes mapping.storage_type "s3". Stripe and Shopify are not here: they are brands
    # (REQ-1874, amended 2026-11-24), an `openapi` and a `graphql_remote` source that record their
    # brand (REQ-1923).
    airtable = "airtable"
    auth0 = "auth0"
    aws_cognito = "aws_cognito"
    dynamodb = "dynamodb"
    firebase = "firebase"
    logflare = "logflare"
    s3_vectors = "s3_vectors"
    calcom = "calcom"
    calendly = "calendly"
    clerk = "clerk"
    cloudflare_d1 = "cloudflare_d1"
    gravatar = "gravatar"
    hubspot = "hubspot"
    infura = "infura"
    notion = "notion"
    orb = "orb"
    paddle = "paddle"
    slack = "slack"


class Cardinality(str, Enum):
    # NOTE for future edits: there is no "many-to-many" member and there should never be one.
    # A GraphQL relationship field here is strictly binary — a single object or a flat list,
    # never a list of lists (see schema_gen._add_standard_relationship_field) — so an M:N
    # relationship is represented as two of these binary hops through an associative/junction
    # table (RelationshipInput.via_table/via_source_column/via_target_column, REQ-1586; see
    # provisa/gql/label_map.py's junction handling), not as a third cardinality value. Any
    # report or introspection surface that wants to describe the pair as "many-to-many" to an
    # end user should synthesize that label at the reporting layer from the two hops — it is
    # not a value this enum, or any `cardinality ==` branch in the codebase, ever holds.
    many_to_one = "many-to-one"
    one_to_many = "one-to-many"
    one_to_one = "one-to-one"


class RelationKind(str, Enum):  # REQ-2371
    """What a relationship means, each kind standardizing what may be inferred from it (REQ-2371,
    amended 2026-12-03, four kinds for inference).

    ``identity``: its referencing column names the same thing the column it references names (a
    crosswalk, or billing.customer_id naming the customer crm.customers.id names): equivalence,
    symmetric and transitive. ``lookup``: many-to-one onto the referenced table's key, the
    referenced row a value of the referencing row (a status code to its label): functional, never
    an edge. ``hierarchical``: the row on the one side is the parent or container of the row on
    the many side (:func:`hierarchy_parent_end`): transitive and acyclic. ``related``: two
    different things, with nothing inferred beyond the edge."""

    identity = "identity"
    lookup = "lookup"
    hierarchical = "hierarchical"
    related = "related"


#: REQ-2371 (amended 2026-12-03): the kinds whose relationships relate two different things, the
#: two association used to be: entity resolution offers them as entity edges.
EDGE_KINDS: frozenset[RelationKind] = frozenset({RelationKind.hierarchical, RelationKind.related})


class HierarchyRefused(ValueError):
    """REQ-2371 (amended 2026-12-03): a one-to-one relationship cannot be hierarchical, since
    neither end is the one side; refused by name."""

    def __init__(self, relationship_id: str) -> None:
        self.relationship_id = relationship_id
        super().__init__(
            f"relationship {relationship_id!r}: a one-to-one relationship cannot be "
            "hierarchical, since neither end is the one side that is the parent"
        )


def hierarchy_refused(kind: "RelationKind | None", cardinality: "Cardinality | str") -> bool:
    """Whether ``kind`` is refused for a relationship of ``cardinality``: hierarchical on a
    one-to-one."""
    return kind is RelationKind.hierarchical and Cardinality(cardinality) is Cardinality.one_to_one


def hierarchy_parent_end(cardinality: "Cardinality | str", *, junction: bool) -> str:
    """REQ-2371 (amended 2026-12-03, cardinality gives the hierarchy's direction): which end of a
    hierarchical relationship holds the parent, ``"source"`` or ``"target"``. The one side is the
    parent whichever way the relationship is declared: the target of a many-to-one, the source of
    a one-to-many. A junction-backed one's via target column is the parent, so its target end.
    A one-to-one has no one side and is refused (:class:`HierarchyRefused`)."""
    if junction:
        return "target"
    card = Cardinality(cardinality)
    if card is Cardinality.many_to_one:
        return "target"
    if card is Cardinality.one_to_many:
        return "source"
    raise ValueError("a one-to-one relationship has no parent end")


_SAFE_ID_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")


def source_object_name(value: str, what: str) -> str:
    """``value`` as the name of a schema, table or column of a source, or why it is not one.

    A source's names are its own: they hold spaces, dots, quotes and letters of any script, and
    every statement that carries one writes it as a quoted identifier. What no source's name
    holds is a control character (a NUL, a line break, a tab, an escape), so one is refused
    here, where the name is registered."""
    import unicodedata

    for char in value:
        if unicodedata.category(char) == "Cc":
            raise ValueError(
                f"{what} name {value!r} holds a control character (U+{ord(char):04X}); a "
                "source's schema, table and column names hold none"
            )
    return value


class HoldsSecrets(BaseModel):
    """A model with ``SecretStr`` fields. Each one's value is matched by central redaction from
    when the model is built (REQ-2087): ``SecretStr`` keeps it out of the model's own text, not out
    of an error that quotes what it was sent."""

    @model_validator(mode="after")
    def _matched_by_redaction(self) -> Self:
        from provisa.core.secrets import note_entered

        held = {name: getattr(self, name) for name in type(self).model_fields}
        note_entered(
            {
                name: value.get_secret_value()
                for name, value in held.items()
                if isinstance(value, SecretStr)
            },
            all_secret=True,
            stored=True,
            beside=held,
        )
        return self


class SourceCdcConfig(BaseModel):  # REQ-824
    """Source-level CDC transport config (Debezium/Kafka), entered once per source.

    Holds the delta-transport connection that is common to every table captured
    from this source, so per-table live config never repeats it. Per-table poll
    settings (watermark_column, poll_interval) stay on LiveDeliveryConfig.
    """

    bootstrap_servers: str  # Kafka bootstrap servers for the Debezium/Kafka delta stream
    topic_prefix: str  # Debezium connector topic prefix; topics derived {prefix}.{schema}.{table}
    # Confluent-compatible schema registry URL, for Avro topics. None = the topics are JSON; an
    # Avro message on a source that names no registry is refused by name, never read as JSON.
    schema_registry_url: str | None = None
    # REQ-1951: how the registry is reached. One method -- none, basic, bearer or mtls -- and the
    # fields it needs (provisa.kafka.avro_registry validates them when the source is saved).
    # The password and the token are references into the org vault, never the credential; the
    # certificate, key and CA bundle are absolute paths the server process opens.
    schema_registry_auth: str = "none"
    schema_registry_username: str | None = None
    schema_registry_password: str | None = None
    schema_registry_token: str | None = None
    schema_registry_client_cert: str | None = None
    schema_registry_client_key: str | None = None
    schema_registry_ca: str | None = None
    # REQ-931: consumer group is a RECEIVER-side setting (Provisa's consumer identity), not sender-
    # dictated like the transport fields above. None = inherit the Provisa-level default
    # (ProvisaConfig.cdc_consumer_group_id); set only for deliberate per-source offset isolation.
    consumer_group_id: str | None = None


class SourceSetupOutcomes(BaseModel):  # REQ-2262
    """What became of each step of a source's setup, shared by every user and environment: its
    tables registered or skipped; its relationships found, none found, or skipped; the query
    explorer opened on it, the step marked done, or skipped. None = not decided yet. ``decided_at``
    (ISO 8601) is when every step was last decided -- tables registered after it, related to
    nothing, are what the collapsed line hints at -- and None while any step is open."""

    model_config = ConfigDict(extra="forbid")

    tables: Literal["registered", "skipped"] | None = None
    relationships: Literal["found", "none_found", "skipped"] | None = None
    query: Literal["opened", "done", "skipped"] | None = None
    decided_at: str | None = None

    def all_decided(self) -> bool:
        return None not in (self.tables, self.relationships, self.query)


class Source(BaseModel):  # REQ-012, REQ-052, REQ-053, REQ-204, REQ-229, REQ-250, REQ-251, REQ-281
    model_config = ConfigDict(populate_by_name=True)

    id: str

    @field_validator("id")
    @classmethod
    def validate_id(cls, v: str) -> str:
        if not _SAFE_ID_PATTERN.match(v):
            raise ValueError(f"Source id must be alphanumeric with hyphens/underscores, got: {v!r}")
        return v

    type: SourceType
    host: str = ""
    port: int = 0
    database: str = ""
    username: str = ""
    password: str = ""  # Secret reference e.g. ${env:PG_PASSWORD}
    path: str | None = None  # File path or URL for file-based sources (csv, parquet, sqlite)
    base_url: str | None = None  # Base URL for OpenAPI sources (e.g. https://api.example.com/v1)
    # An OpenAPI source's auth as a config declares it, the caller's own shape (``type: bearer,
    # token: ${env:STRIPE_API_KEY}``): stored with its secret references as written, resolved at
    # each call (api_source.openapi_endpoint.store_openapi_auth), never in the sources row.
    auth: ApiAuth | None = Field(default=None, exclude=True, repr=False)
    # REQ-788: transient (never persisted) — the source's file_glob tables, attached by
    # registry_view so build_model_json can emit each as a glob-url table of the file adapter.
    # Each item: {"name", "file_glob", "source_file_column"}.
    file_glob_tables: list = Field(default_factory=list, exclude=True, repr=False)
    # REQ-1895: transient (never persisted) -- a digest of the source's ``api_sources`` row (its
    # type, base URL and stored credential), attached by registry_view; None for a source with no
    # such row. Part of a replica's place (replica_converge._place).
    api_place: str | None = Field(default=None, exclude=True, repr=False)
    pool_min: int = Field(default=1, alias="pool_min")
    pool_max: int = Field(default=SOURCE_POOL_MAX, alias="pool_max")
    # REQ-053: PgBouncer is opt-in per PostgreSQL source. Default is direct asyncpg pooling
    # (a warm per-source pool, REQ-052); set use_pgbouncer=true to route through PgBouncer on
    # pgbouncer_port (statement_cache_size is then forced to 0). Not defaulted on because it
    # requires a running PgBouncer for every PG source.
    use_pgbouncer: bool = Field(default=False, alias="use_pgbouncer")
    pgbouncer_port: int = Field(default=6432, alias="pgbouncer_port")
    cache_enabled: bool = True
    cache_ttl: int | None = None  # overrides global default; None = inherit; -1 never expires
    # REQ-826: when this source's tables are served from their replicas — the default a table with
    # no value of its own inherits (provisa.core.replicate). Not set = the global threshold; -1 =
    # never (live wherever a live path exists); N > 0 = once a table passes N governed statements
    # per interval; 0 = always (the only guarantee; the source then has no live attach at all).
    replicate: int | None = None
    # REQ-1921: one of the org's ``regions``, or None: the region the admin form starts a new
    # table of this source in. It decides nothing about where copies live — each table carries
    # its own — and changing it later moves no table.
    region: str | None = None
    # REQ-1921: withdrawn -- out of production, as the store holds it: no engine attaches it and
    # none of its tables serves any role. Carried as the store holds it, so a promotion lands a
    # move in progress with it.
    withdrawn: bool = False
    # REQ-2262: what became of each step of the source's setup, as the store holds it; set only by
    # setSourceSetupOutcomes (and carried by a configuration), so a form save keeps it.
    setup_outcomes: SourceSetupOutcomes = Field(default_factory=SourceSetupOutcomes)
    # REQ-1141: mark this source LOAD-PROTECTED. Like replicate 0 it removes the live route
    # AND selects the SCHEDULED freshness discipline: the query path NEVER pulls the source — reads
    # always serve the last materialized snapshot — and the source is refreshed ONLY by the
    # out-of-band scheduler on the configured gates below. At least one gate (off_peak_window, a
    # cache_ttl cadence, or a probing change_signal) is REQUIRED; a load-protected source with no
    # gate is a config error (validated at registration), not a frozen snapshot.
    load_protected: bool = False
    # REQ-1909: cap on queries reading this source LIVE at once (DIRECT, or an engine reading it in
    # place through its attach connector), across every instance sharing one Redis. None = no cap.
    # A read served from the replica (replicate / load_protected) takes no permit.
    max_live_concurrency: int | None = Field(default=None, ge=1)
    # REQ-1141: optional off-peak/maintenance window as "HH:MM-HH:MM" in ``off_peak_tz``; the
    # scheduler refreshes a load-protected source only while this window is open. None = no window
    # gate (the cadence/probe gates drive the refresh instead).
    off_peak_window: str | None = None
    off_peak_tz: str = "UTC"  # IANA zone the off_peak_window is evaluated in (tracks DST)
    # REQ-929: source-level default change signal — how Provisa learns rows changed. Orthogonal to a
    # table's watermark_column (which gates the poll subscription path + append landing, REQ-926/927).
    # Pull: ttl | probe | ttl_probe. Push: native | debezium | kafka. Tables inherit unless overriding.
    change_signal: str = "ttl"
    # REQ-1148: sentinel freshness probe. A URL to a zero-byte marker the producer touches when its
    # data changes (file:/ftp:/sftp:/http(s):); with change_signal in {probe, ttl_probe} and
    # probe_type=hash, the poll node reads only this marker's exists+mtime+size (or ETag/Last-Modified)
    # as its freshness token — never scanning the data. None = no sentinel (the probe degrades to TTL).
    sentinel_path: str | None = None
    # REQ-2113: where a CSV or Parquet source's file is downloaded from -- a file mount path under
    # sources.download_roots, an https:// URL or an s3:// URL -- into the org's folder, where
    # ``path`` then names it ({files}/<id>/<name>). Fetched again as the source's TTL lapses;
    # once for TTL -1. None = the source reads ``path`` where it is.
    download_from: str | None = None
    # REQ-860: opt-in source-level freshness gate. When true, a query reading a table from this
    # source is gated by a freshness decision (built from change_signal + cache_ttl via the
    # freshness module, REQ-856/858) before execution; a stale/failed verdict triggers the caller's
    # refresh/produce path. Default off — gating requires a declared change_signal + cache_ttl.
    freshness_gate: bool = False
    # REQ-861: optional producer command (argv list) for a FILE-based source (csv/parquet/sqlite/
    # files). When the source's freshness gate reports stale, this command runs (subprocess, no
    # shell) BEFORE the file is read — refreshing the file IN PLACE without changing ``path`` or
    # defining an MV. None = no producer; the file is read as-is. Non-zero exit fails loud.
    producer_command: list[str] | None = None
    cache_catalog: str | None = (
        None  # the engine catalog for API cache; None = source's own catalog
    )
    cache_schema: str = "api_cache"  # schema within that catalog
    gql_naming_convention: str | None = None  # overrides global; None = inherit

    @field_validator("gql_naming_convention")
    @classmethod
    def _preset_convention(cls, v: str | None) -> str | None:  # REQ-195, REQ-416
        from provisa.compiler.naming import stored_convention

        return stored_convention(v)

    # REQ-281: Provisa-branded federation hints (join/reorder/broadcast_size, the @provisa
    # vocabulary), translated to the engine session props at query time. Only that vocabulary reaches
    # the session: every other key is a setting its connector or driver reads from here.
    federation_hints: dict[str, str] = Field(default_factory=dict)
    # REQ-1923: the values a branded source's setup was given besides its credential, by the
    # brand's setup field names (Shopify: store, api_version; provisa.graphql_remote.brands
    # Brand.setup). Empty for a source of no brand, or a brand whose setup asks for nothing.
    brand_setup: dict[str, str] = Field(default_factory=dict)
    # REQ-251: type-specific mapping DSL for NoSQL/non-relational sources
    # (redis/elasticsearch/prometheus). Holds {"tables": [...]} plus connector options.
    mapping: dict = Field(default_factory=dict)
    approval_hook: bool = False  # REQ-204/247: scope the ABAC approval hook to this source
    # A source Provisa runs for itself (its control plane, its telemetry, the views' sentinel, a
    # data-quality checker or profiler whose results land as tables): no one registers tables on
    # it, so the Register table source picker leaves it out.
    is_system: bool = False
    allowed_domains: list[str] = Field(
        default_factory=list
    )  # restrict this source to specific domains; empty = unrestricted
    description: str = ""
    # REQ-824: source-level CDC transport (Debezium/Kafka), entered once per source.
    # Only meaningful for CDC-capable RDBMS sources; None for everything else.
    cdc: SourceCdcConfig | None = None

    @model_validator(mode="after")
    def _validate_replicate(self) -> "Source":  # REQ-826
        from provisa.core.replicate import check_replicate, contradiction

        check_replicate(self.replicate)
        refused = contradiction(self.replicate, self.load_protected)
        if refused is not None:
            raise ValueError(f"source {self.id!r}: {refused}")
        return self

    @model_validator(mode="after")
    def _validate_cache_ttl(self) -> "Source":  # REQ-2031
        from provisa.core.cache_ttl import cache_ttl_refusal

        refused = cache_ttl_refusal(self.cache_ttl)
        if refused is not None:
            raise ValueError(f"source {self.id!r}: {refused}")
        return self

    @model_validator(mode="after")
    def _kafka_security_agrees(self) -> "Source":  # REQ-147
        """A Kafka source's TLS and SASL settings are refused when saved if they disagree: a SASL
        protocol with no mechanism or credential, a CA with no TLS. A reference stands for its
        value here; what it resolves to is read at use."""
        if self.type == SourceType.kafka:
            from provisa.kafka.security import check_settings

            check_settings(self.username, self.password, self.federation_hints)
        return self

    @model_validator(mode="after")
    def _neo4j_address_is_said_once(self) -> "Source":  # REQ-295
        """A Neo4j source's ``use_https`` is refused when saved unless it is true or false, or
        beside a ``base_url``, whose scheme says the same thing."""
        if self.type == SourceType.neo4j:
            from provisa.neo4j.source import check_address

            check_address(self.id, self.base_url, self.federation_hints)
        return self

    @model_validator(mode="after")
    def _native_port_is_a_clickhouse_port(self) -> "Source":  # REQ-1870, issue #432
        """A source's ``federation_hints.native_port`` is refused when saved unless the source is
        ClickHouse and the value is a TCP port. A reference stands for its value here; what it
        resolves to is read at use."""
        from provisa.core.clickhouse_native_port import native_port_refusal

        refused = native_port_refusal(self.id, self.type.value, self.federation_hints)
        if refused is not None:
            raise ValueError(refused)
        return self

    @model_validator(mode="after")
    def _connection_string_has_no_port(self) -> "Source":  # REQ-1985
        """A MongoDB source given by a connection string carries its hosts in it; a port beside it
        is refused. A host held as a secret reference is checked where it is resolved, at use."""
        if self.type == SourceType.mongodb and self.port:
            from provisa.mongodb.fetch import ConnectionStringWithPort, is_connection_string

            if is_connection_string(self.host):
                raise ConnectionStringWithPort(self.id)
        return self

    @model_validator(mode="after")
    def _motherduck_database_is_no_share(self) -> "Source":  # REQ-1998
        """A MotherDuck source pointed at a share is refused when saved: a share cannot land
        through MotherDuck's Postgres endpoint. A database held as a secret reference is checked
        where it is resolved, at use."""
        if self.type == SourceType.motherduck:
            from provisa.core.motherduck_share import share_refusal

            refused = share_refusal(self.id, self.database)
            if refused is not None:
                raise ValueError(refused)
        return self

    @model_validator(mode="before")
    @classmethod
    def _resolve_push_source_change_signal(cls, data: Any) -> Any:  # REQ-1907, REQ-929
        # A push source type's rows arrive by push (a kafka/websocket listener, or the ingest
        # inbound endpoint), so its change signal is INHERENTLY a push signal, never the global
        # ``ttl`` default. Resolved here, where UNSET (key absent / None) is still distinguishable
        # from an explicit value: an unset signal takes the type's push signal; an explicit non-push
        # signal is REFUSED by name (a push source cannot be polled) rather than silently overridden.
        # mode="before" so a dict being validated is seen as given; a non-dict (a model being
        # revalidated) is already resolved and passes through untouched.
        if not isinstance(data, dict) or "type" not in data:
            return data
        stype = data["type"]
        stype = stype.value if hasattr(stype, "value") else stype
        from provisa.core.change_signal import PUSH_SOURCE_TYPES, source_change_signal

        if stype in PUSH_SOURCE_TYPES:
            data = {**data, "change_signal": source_change_signal(stype, data.get("change_signal"))}
        return data

    @classmethod
    def settings_view(
        cls, source_id: str, source_type: str, federation_hints: dict[str, str]
    ) -> "Source":  # REQ-2191
        """The source as a runtime's per-source maps hold it -- its id, type and settings -- for a
        reader that holds only those (``FederationEngine.connector_pushdown``). Not validated
        again: it was when the source was saved."""
        return cls.model_construct(
            id=source_id, type=SourceType(source_type), federation_hints=dict(federation_hints)
        )

    @property
    def connector(self) -> str | None:
        """The Trino catalog ``connector.name`` (the ``USING`` label) for this source type, or None if
        Trino has no connector for it. Derived from the Trino connector registry — no parallel map
        (REQ-947). Deferred import: ``core`` reaches ``federation`` lazily, as ``core.catalog`` does."""
        from provisa.federation.trino_connectors import trino_connector_name

        return trino_connector_name(self.type.value)

    @property
    def dialect(self) -> str | None:
        """SQLGlot dialect name, or None for NoSQL sources. A JDBC source's is the one its
        admin chose (REQ-2191)."""
        if self.type == SourceType.jdbc:
            from provisa.jdbc_source.settings import SQL_DIALECT

            return self.federation_hints.get(SQL_DIALECT) or None
        return dialects().get(self.type.value)

    @property
    def catalog_name(self) -> str:
        """the engine catalog name — sanitized source id."""
        return self.id.replace("-", "_")

    def jdbc_url(self, host: str | None = None, port: int | None = None) -> str:
        st = self.type.value
        h = host or self.host
        po = port or self.port
        # Postgres-wire RDBs (postgres + cockroach/yugabyte/greenplum) all use the pgjdbc driver;
        # autosave=conservative prevents pgjdbc crashing on the pg_type_typname_nsp_index
        # duplicate-key race when two concurrent queries register the same anonymous composite type.
        if st in _PG_WIRE_TYPES:
            return f"jdbc:postgresql://{h}:{po}/{self.database}?autosave=conservative"
        # MySQL-wire RDBs (mysql + tidb) use the MySQL JDBC driver; mariadb keeps its own. Neither
        # names a database: Trino's MySQL and MariaDB connectors read each database as a schema and
        # refuse a URL that names one ("Database (catalog) must not be specified in JDBC URL").
        if st in _MYSQL_WIRE_TYPES:
            return f"jdbc:mysql://{h}:{po}"
        if st == "mariadb":
            return f"jdbc:mariadb://{h}:{po}"
        # Druid is queried through its Avatica endpoint on the broker (Trino's druid connector wraps
        # the Avatica JDBC driver) — not a standard jdbc://host:port/db shape and no database segment.
        if st == "druid":
            return f"jdbc:avatica:remote:url=http://{h}:{po}/druid/v2/sql/avatica/"
        # ClickHouse: Trino's connector speaks the JDBC driver over the HTTP interface, which is the
        # port a clickhouse source declares (8123 when it names none). compress=false: the driver
        # Trino bundles (clickhouse-jdbc 0.9 v1) reads a compressed response only as LZ4 blocks,
        # and ClickHouse 26 compresses one with ZSTD ("Magic is not correct - expect [-126] but
        # got [-112]": 0x82 is LZ4's method byte, 0x90 ZSTD's), so the response is sent plain.
        if st == "clickhouse":
            return f"jdbc:clickhouse://{h}:{po or 8123}/{self.database}?compress=false"
        prefix = {
            "sqlserver": "jdbc:sqlserver",
            "oracle": "jdbc:oracle:thin",
            "redshift": "jdbc:redshift",
            "exasol": "jdbc:exa",
        }
        p = prefix.get(st)
        if p is None:
            return ""
        if self.type == SourceType.sqlserver:
            # A self-signed or internal-CA certificate (common on on-prem/internal SQL Server
            # deployments) fails Trino's default JDBC chain validation (encrypt=true implies
            # trustServerCertificate=false unless stated) — trustServerCertificate=true, pinned
            # per-source in federation_hints exactly like exasol's tls_fingerprint below, never a
            # default: absent, the driver validates against the truststore as usual.
            trust = (
                ";trustServerCertificate=true"
                if self.federation_hints.get("trust_server_certificate")
                else ""
            )
            return f"{p}://{h}:{po};databaseName={self.database}{trust}"
        if self.type == SourceType.oracle:
            return f"{p}:@{h}:{po}/{self.database}"
        if self.type == SourceType.exasol:
            # Exasol JDBC is colon-delimited with no //-authority and no db in the URL
            # (schema is selected per-query): jdbc:exa:<host>:<port>.
            #
            # Exasol 8 always serves TLS. A deployment whose certificate the engine's truststore
            # cannot chain (the default self-signed one) is reachable only by pinning the server's
            # SHA-256 fingerprint inline as <host>/<FINGERPRINT>:<port>. That pin is declared per
            # source in federation_hints — never implied, and never a switch that turns validation
            # off: with no declaration the driver validates against the truststore as usual.
            fingerprint = self.federation_hints.get("tls_fingerprint")
            return f"{p}:{h}/{fingerprint}:{po}" if fingerprint else f"{p}:{h}:{po}"
        return f"{p}://{h}:{po}/{self.database}"


class Domain(BaseModel):  # REQ-471, REQ-609
    id: str
    description: str = ""
    graphql_alias: str | None = None
    # REQ-1363: the domain this one sits under — a business unit and the organizations within
    # it. Governance structure only: a role that lists the parent reaches every domain under
    # it, and addressing stays flat (a table is still ``domain.table`` of its one domain).
    parent_domain_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _no_steward(cls, data: Any) -> Any:
        # REQ-2219 (amended 2026-11-23): a domain's stewards are people, each holding a
        # domain_steward entitlement row naming it; the configuration carries no steward, and
        # one that still does is refused rather than read past.
        if isinstance(data, dict) and "steward" in data:
            raise ValueError(
                f"domain {data.get('id')!r}: steward is no longer a setting -- a domain's "
                "stewards are people, named in its Steward field, each holding a domain_steward "
                "entitlement row naming it. Remove the key."
            )
        return data

    @model_validator(mode="before")
    @classmethod
    def _no_definition_target(cls, data: Any) -> Any:
        # A domain once named where client DDL landed (``ddl_catalog`` / ``ddl_schema``). Nothing
        # is defined through a query protocol any more (provisa/compiler/definitions.py), so the
        # keys mean nothing: a config that still carries one is told so, not read past.
        if isinstance(data, dict):
            removed = sorted(k for k in ("ddl_catalog", "ddl_schema") if k in data)
            if removed:
                raise ValueError(
                    f"domain {data.get('id')!r}: {', '.join(removed)} "
                    f"{'is' if len(removed) == 1 else 'are'} no longer a setting — a table or a "
                    "view is created in the model, or in the data source and admitted into the "
                    "model, never through a query protocol. Remove the key."
                )
        return data


#: A data product's lifecycle (REQ-1634 STATUS): every state is asserted by an action.
DATA_PRODUCT_STATUSES = ("draft", "live", "deprecated", "retired")


_Named = TypeVar("_Named")


def named_in_domain(
    named: list[_Named], domain_id: str, domain_of: Callable[[_Named], str | None]
) -> list[_Named]:  # REQ-1634
    """Of the tables a data product's member name answers to, the ones it means: table names are
    per domain (REQ-433), so those of the product's own domain. Where its domain has none, every
    table of the name, for the caller to refuse by the domain it is in."""
    return [t for t in named if domain_of(t) == domain_id] or named


class ProductQuestion(BaseModel):  # REQ-2180
    """A question a data product's owner writes on it (amended 2026-11-14, THE ASK ROW IS THE
    OWNER'S LIST), with the SQL that answers it, if any. The query is run as its reader's role."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=1)
    query: str | None = None

    @field_validator("query")
    @classmethod
    def _an_empty_query_is_none(cls, query: str | None) -> str | None:
        return query or None


class DataProduct(BaseModel):  # REQ-1634
    id: str
    domain_id: str  # required FK — a data product has exactly one owning domain
    name: str
    team_role: str | None = (
        None  # role whose holders form the working team; resolves to individuals
    )
    purpose: str = ""
    limitations: str = ""
    usage: str = ""
    version: str | None = None
    # REQ-1634 STATUS: draft until published (live); deprecated stays in service until retired.
    # ``status_reason`` is why it was deprecated or retired; ``retire_on`` the planned retirement
    # of a deprecated product; ``successor`` the product its members moved to on retirement.
    status: Literal["draft", "live", "deprecated", "retired"] = "draft"
    status_reason: str | None = None
    retire_on: date | None = None
    successor: str | None = None
    created_by: str | None = None  # REQ-2219: set on insert only, and it grants nothing
    # REQ-2180: what all of the product's contracts share -- support, freshness -- is written
    # once here; the contracts themselves are derived from its offers.
    support: str | None = None
    # REQ-1635: Horizon Catalog's CREATE ORGANIZATION LISTING mandates a support contact
    # (email or URL) on the manifest — there is no other email/URL-shaped field on a data
    # product this can be derived from (its owners are people, held as entitlement rows).
    support_contact: str | None = None
    custom_properties: dict[str, str] = Field(default_factory=dict)
    # REQ-2180: the freshness every contract of the product promises: a read trails its source
    # by at most this many seconds. None: each dataset's own (its cache_ttl).
    freshness: int | None = Field(default=None, gt=0)
    # REQ-1634: the product's members, many-to-many: the tables and views it holds, each named by
    # the name it has in the product's domain (its alias, else its table name) or as
    # source.schema.table where that is not unique there, and the commands, by name. A
    # member joins only products of its own domain. The product owns its membership: these lists
    # are the one place it is declared.
    tables: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    # REQ-2180: the product's offers, each added or replaced by its name when the configuration
    # loads; an offer the file does not declare is kept (an apply removes nothing). A product
    # declaring none keeps the default offer it starts with.
    offers: list["DeclaredOffer"] = Field(default_factory=list)
    # REQ-2180 (THE ASK ROW IS THE OWNER'S LIST): the questions its owner wrote, in order. None:
    # this definition says nothing of them, and the product keeps those it has; a list replaces them.
    questions: list[ProductQuestion] | None = None

    @model_validator(mode="before")
    @classmethod
    def _no_owner_role(cls, data: Any) -> Any:
        # REQ-2219 (amended 2026-11-23): a product's owners are people, each holding a
        # data_product_owner entitlement row naming it; the configuration carries no owner_role,
        # and one that still does is refused rather than read past.
        if isinstance(data, dict) and "owner_role" in data:
            raise ValueError(
                f"data product {data.get('id')!r}: owner_role is no longer a setting -- a "
                "product's owners are people, named in its Owner field, each holding a "
                "data_product_owner entitlement row naming it. Remove the key."
            )
        return data

    @model_validator(mode="after")
    def _status_fields_fit(self) -> "DataProduct":
        if self.status in ("deprecated", "retired") and not (self.status_reason or "").strip():
            raise ValueError(f"a {self.status} data product states its reason (status_reason)")
        if self.retire_on is not None and self.status != "deprecated":
            raise ValueError("retire_on is the planned retirement of a deprecated data product")
        if self.successor is not None and self.status != "retired":
            raise ValueError("successor is the data product a retired one's members moved to")
        return self


class VersionColumn(BaseModel):  # REQ-2158
    """A contract's field as two of its versions are compared (provisa.core.contract_versions)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: str = Field(min_length=1)  # registration guarantees a data_type (REQ-1426)
    description: str | None = None
    required: bool = False  # ODCS: the column is never null


class ContractCheck(BaseModel):  # REQ-2158
    """One check the product promised on a dataset, as a contract's terms keep it: promises are
    read live, so what a version promised is kept with it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    column: str | None = None  # None: a check of the table
    severity: Literal["fail", "warn"] = "fail"
    definition: str = ""


class ContractChange(BaseModel):  # REQ-2158
    """One difference of a contract version from the one before it. ``breaking``: it can break a
    consumer (provisa.core.contract_versions)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "field_added",
        "field_removed",
        "field_renamed",
        "field_type_changed",
        "field_required",
        "field_optional",
        "field_described",
        "check_added",
        "check_removed",
        "check_changed",
        # REQ-2180: an offer's contract on a dataset changing with the offer.
        "field_masked",
        "field_unmasked",
        "row_rule_added",
        "row_rule_removed",
        "data_level_changed",
        "dq_results_changed",
        "profiles_changed",
        "duration_changed",
        "terms_of_use_changed",
    ]
    subject: str = Field(min_length=1)
    before: str | None = None
    after: str | None = None
    breaking: bool = False


#: REQ-2180: an offer's level of data: the product's datasets, a sample (existing views over
#: them), or synthetic (the product's shape, generated from each dataset's profile).
OFFER_DATA_LEVELS = ("full", "sample", "synthetic")


class _OfferBase(BaseModel):  # REQ-2180
    """What an offer is, however its sample's views are named: a role its owner may grant, the
    level of data it gives, whether it includes the product's data quality results and its
    profiles, whether it is open (accepted at once), how long what accepting it grants lasts
    (None: no end), and its terms of use in prose -- its purpose, its usage and its limitations,
    each empty where it states none (amended 2026-11-11, THE PRODUCT PAGE IS SUMMARY ROWS). A
    synthetic offer has no profiles."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    role_id: str = Field(min_length=1)
    data_level: Literal["full", "sample", "synthetic"] = "full"
    sample_views: list[Any] = Field(default_factory=list)
    dq_results: bool = True
    profiles: bool = False
    open: bool = False
    duration_days: int | None = Field(default=None, gt=0)
    purpose: str = ""
    usage: str = ""
    limitations: str = ""

    @model_validator(mode="after")
    def _data_fits(self) -> "_OfferBase":
        if self.data_level == "sample" and not self.sample_views:
            raise ValueError("a sample offer names one or more views (sample_views)")
        if self.data_level != "sample" and self.sample_views:
            raise ValueError("only a sample offer names views (sample_views)")
        if self.data_level == "synthetic" and self.profiles:
            raise ValueError("a synthetic offer has no profiles")
        return self


class DataProductOffer(_OfferBase):  # REQ-2180
    """One offer of a data product as it is stored: a sample names the views it gives by table
    id."""

    sample_views: list[int] = Field(default_factory=list)


class DeclaredOffer(_OfferBase):  # REQ-2180
    """One offer of a data product as a configuration declares it: a sample names its views as a
    product names its tables (the alias, else the table name, or ``source.schema.table``)."""

    sample_views: list[str] = Field(default_factory=list)


DataProduct.model_rebuild()


#: REQ-2180: the offer every product starts with, and only it.
DEFAULT_OFFER = DataProductOffer(name="default", role_id="viewer")

#: REQ-2180 (amended 2026-11-11, A BID NAMES ITS CONSUMER AND AGREES TO THE TERMS): the kinds of
#: consumer a request is for.
CONSUMER_KINDS = ("person", "team", "data_product", "agent")

#: REQ-2180 (amended 2026-11-11): an offer's terms of use, in the order its contract states them.
TERMS_OF_USE = ("purpose", "usage", "limitations")
ConsumerKind = Literal["person", "team", "data_product", "agent"]


class OfferField(BaseModel):  # REQ-2180
    """A dataset's column as an offer's role sees it: masked (and how) or not."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    description: str | None = None
    masked: str | None = None  # the mask's kind (regex, constant, truncate); None: unmasked


class OfferTerms(BaseModel):  # REQ-2180
    """What one offer gives on one dataset: what its contract states. Its fields are the dataset's
    columns its role reads; its row rules each in words; its data level, with the sample views over
    the dataset; the data quality promises, always; whether their results can be read; and the
    profile tables where the offer includes them."""

    model_config = ConfigDict(extra="forbid")

    fields: list[OfferField] = Field(default_factory=list)
    row_rules: list[str] = Field(default_factory=list)
    data_level: Literal["full", "sample", "synthetic"] = "full"
    sample_views: list[str] = Field(default_factory=list)
    checks: list[ContractCheck] = Field(default_factory=list)
    dq_results: bool = True
    profiles: list[str] = Field(default_factory=list)
    duration_days: int | None = None
    # The offer's terms of use, in prose; empty where it states none.
    purpose: str = ""
    usage: str = ""
    limitations: str = ""


class OfferContractVersion(BaseModel):  # REQ-2180
    """A saved version of an offer's contract on a dataset, how it differs from the one before it,
    and when and by whom it was saved."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1)
    terms: OfferTerms
    changes: list[ContractChange] = Field(default_factory=list)
    saved_at: datetime
    saved_by: str | None = None


class OfferContract(BaseModel):  # REQ-2180
    """An offer's contract on one dataset: its terms now, at its version, with every saved
    version, oldest first, the last this one."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1)
    terms: OfferTerms
    created_at: datetime
    versions: list[OfferContractVersion] = Field(default_factory=list)


class GlossaryTermEdgeConfig(BaseModel):  # REQ-1641
    """One relationship an abstract config term declares to another term.

    ``to`` is a term *name*, not an id — config is written and reviewed as text, and the
    target may be a physical term this same file causes to exist (derived from a column)
    or another declared abstract term. Resolved to ids at load time, after every term in
    the file has been upserted.
    """

    to: str
    rel_type: str = "KIND_OF"

    @field_validator("rel_type")
    @classmethod
    def _known_rel_type(cls, v: str) -> str:
        from provisa.core.glossary import TERM_EDGE_TYPES

        if v not in TERM_EDGE_TYPES:
            raise ValueError(f"rel_type must be one of {TERM_EDGE_TYPES}")
        return v


class GlossaryTermDeprecation(BaseModel):  # REQ-2144
    """A curator's deprecation of a live term: why, and when it is retired, if planned."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1)
    retire_on: date | None = None


class GlossaryTermRetirement(BaseModel):  # REQ-2144
    """A curator's retirement of a term: why, and the term that succeeds it, if any (a REPLACES
    edge from it)."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1)
    successor: str | None = None


class EntityGroundingConfig(BaseModel):  # REQ-2281
    """A column grounded to an entity's term, with its confirmed role: a table by its virtual name
    (alias, else table name, as a relationship names it), the column, the role, the key space (an
    identifier's kind) and a delimited alias column's separator. ``term`` names a narrower term (a
    kind of the entity's) the column grounds instead; unset, the entity's own. The role
    ``withdrawn`` is a column a person set Not a source (REQ-2281 amended 2026-12-08): unset, its
    ``term`` is the one the column is grounded to. No grounding is an
    attribute (REQ-2281 amended 2026-12-07): an entity's attributes come from its term."""

    table: str
    column: str
    role: str
    key_space: str | None = None
    term: str | None = None
    # REQ-2281 (amended 2026-12-03, column aliases): a delimited alias column's separator, the
    # literal its text is split on. Only an alias grounding on a text column states one; confirming
    # the role refuses it by name otherwise (provisa.entities.groundings.confirm_role).
    separator: str | None = None


class EntityColumnConfig(BaseModel):  # REQ-2281
    """A canonical source of an entity: one of its name or identifier groundings."""

    table: str
    column: str


class EntityAliasConfig(BaseModel):  # REQ-2281
    alias: str
    canonical: str


class EntityNegativeAliasConfig(BaseModel):  # REQ-2281
    alias: str
    reason: str


class EntityAliasListConfig(BaseModel):  # REQ-2281 (amended 2026-12-08, ALIAS LISTS)
    """An alias list: a canonical and an alias column of one table, by address
    (``domain.table.column``), with an optional numeric score column of the same table and a cutoff
    from 0 to 1 below which a row gives no alias. Checked by
    :func:`provisa.entities.store.check_alias_lists`, as the admin API's are."""

    model_config = ConfigDict(extra="forbid")

    canonical: str
    alias: str
    score: str | None = None
    cutoff: float | None = None


class EntityBlockConfig(
    BaseModel
):  # REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM)
    """The entity block of a class term: the entity is not a separate model object but a property
    of its term, whose name it shares. The block holds its kind, groundings and their roles,
    authoritative (canonical) sources, normalization rules, aliases and negative aliases,
    thresholds, blocking and closed setting. A load writes it through the entities store, the path
    the admin API takes (provisa.entities.declared)."""

    model_config = ConfigDict(extra="forbid")

    # REQ-2281 (amended 2026-12-03): resolved (matched from its groundings) or keyed (amendment
    # cddda6318b: recognized by its authoritative source's key, a grounding with role "key").
    kind: Literal["resolved", "keyed"] = "resolved"
    groundings: list[EntityGroundingConfig] = Field(default_factory=list)
    canonical: list[EntityColumnConfig] = Field(default_factory=list)
    # {"name": [rules], "identifier": {kind: [rules]}}; a role left out keeps the requirement's.
    normalization: dict[str, Any] | None = None
    aliases: list[EntityAliasConfig] = Field(default_factory=list)
    negative_aliases: list[EntityNegativeAliasConfig] = Field(default_factory=list)
    disclosure: str = "count"
    survivorship: str = "most_complete"
    fuzzy_threshold: float | None = None
    name_frequency_threshold: float | None = None
    # REQ-2374: unset blocks by the roles' default keys.
    blocking_keys: list[str] | None = None
    # REQ-2374: unset takes the entity's design default (entities.model.DEFAULT_BLOCK_SIZE_LIMIT).
    block_size_limit: int | None = None
    # REQ-2375: unset takes the entity's design default (entities.model.DEFAULT_HUB_SIZE_LIMIT).
    hub_size_limit: int | None = None
    closed: bool = False
    # REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the survivorship rule chosen per
    # attribute (attribute name: rule); an attribute left out is chosen most_complete.
    attribute_survivorship: dict[str, str] = Field(default_factory=dict)
    # REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS; AN ALIAS LIST MAY CARRY A
    # SCORE): the entity's alias lists, in order.
    alias_lists: list[EntityAliasListConfig] = Field(default_factory=list)
    # REQ-2282 (amended 2026-12-27, A TEXT ENTITY IS A TERM): the type of name found in text whose
    # names are the entity's rows (person, organization, ...), and whether the term was created for
    # that type, so its name is not searched for in prose.
    text_type: str | None = None
    text_term: bool = False


class GlossaryTermConfig(BaseModel):  # REQ-1641
    """A config-declared glossary term, upserted the same way an admin curates one by hand.

    A config-declared term holds no column refs of its own, so ``domains`` (required,
    non-empty) is the only thing that scopes it — see ``create_abstract_term``'s docstring for
    why an unscoped term is a governance gap. Until it grounds something it is a Concept, and
    otherwise inert — it reaches data only through an edge to a term that does hold a column
    ref — so ``edges`` is how config connects it to the concrete terms it actually means. Whether it is abstract is derived, never declared
    (REQ-2141).
    """

    name: str
    definition: str | None = None
    # REQ-2243: how the measure the term names is computed, in business language.
    calculation_method: str | None = None
    domains: list[str] = Field(min_length=1)
    edges: list[GlossaryTermEdgeConfig] = Field(default_factory=list)
    # REQ-1387, REQ-2144: its status, set by people. ``approve`` approves it (it needs a
    # definition), and only an approved term is deprecated; of deprecate, retire and restore one
    # at most.
    approve: bool = False
    deprecate: GlossaryTermDeprecation | None = None
    retire: GlossaryTermRetirement | None = None
    restore: bool = False
    # REQ-2281 (amended 2026-12-03): the term's entity, when it is one.
    entity: EntityBlockConfig | None = None

    @model_validator(mode="after")
    def _one_status_action(self) -> "GlossaryTermConfig":
        if sum((self.deprecate is not None, self.retire is not None, self.restore)) > 1:
            raise ValueError(
                f"glossary term {self.name!r} states more than one of deprecate, retire and restore"
            )
        if self.approve and (self.retire is not None or self.restore):
            raise ValueError(
                f"glossary term {self.name!r} states approve with retire or restore; approve goes "
                "alone or with deprecate"
            )
        if self.approve and not (self.definition or "").strip():
            raise ValueError(f"glossary term {self.name!r} is approved, which needs a definition")
        return self

    @model_validator(mode="before")
    @classmethod
    def _abstract_is_derived(cls, data: Any) -> Any:
        if isinstance(data, dict) and "is_abstract" in data:
            raise ValueError(
                f"glossary term {data.get('name')!r}: abstract is derived from grounding, not "
                "declared -- a term with no column refs and no grounded tables is a Concept"
            )
        return data


# REQ-2208: a reference library document, and a section of one, carry registry tags as columns and
# terms do (a pii policy section tagged as the pii columns are).
TAG_OBJECT_TYPES = (
    "source",
    # REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): a domain, whose tables are technical by
    # membership when it carries technical.
    "domain",
    "table",
    "column",
    "relationship",
    "command",
    # REQ-1159 (amended 2026-11-25): an output column of a command's dataset, named by the command
    # and the column, carries a table column's tags.
    "command_column",
    "product",
    "term",
    "rls_rule",  # REQ-2208
    "role",  # REQ-2208
    "metric",  # REQ-2208
    "agent",  # REQ-2465
    "document",
    "section",
)

# REQ-2208: the object types whose tags live with the reference library (reference_document_tags),
# the environment's own as the documents are; every other type's live in tag_assignments, with the
# model. A tag follows its object's environment class.
LIBRARY_TAG_OBJECT_TYPES = ("document", "section")
MODEL_TAG_OBJECT_TYPES = tuple(t for t in TAG_OBJECT_TYPES if t not in LIBRARY_TAG_OBJECT_TYPES)


TAG_FIELD_POLICIES = ("hidden", "optional", "required")


# REQ-1467: a parameterized tag is assigned as "{base_id}:{value}" — the parameter is part of
# the assignment, not a second tag. "none" is every tag that existed before; "required" refuses
# a bare assignment. There is deliberately no "optional": a tag that sometimes carries a
# parameter would need a reading for the bare form, and for `entity` that reading is a guessed
# entity type — the failure this design exists to prevent.
TAG_PARAM_POLICIES = ("none", "required")
#: REQ-2282: a system tag alone may take its parameter optionally, where its bare form has a
#: reading of its own (``natural_language``: scanned for every entity). A stored tag never does.
SYSTEM_TAG_PARAM_POLICIES = (*TAG_PARAM_POLICIES, "optional")

# REQ-1375 (amended 2026-12-30, A TAG SAYS WHETHER IT IS COPIED TO DERIVED COLUMNS): never; onto
# a column holding a source column's values unchanged; or onto any column computed from one.
TAG_COPY_RULES = ("never", "same_values", "any_use")

TAG_PARAM_SEPARATOR = ":"


def split_tag_id(tag_id: str) -> tuple[str, str | None]:
    """Split an assigned tag id into ``(base_id, parameter)``.

    ``"entity:customer"`` → ``("entity", "customer")``; ``"pii"`` → ``("pii", None)``.
    Mirrors :func:`provisa.auth.role_mapping.resolve_assignments`, which parses
    ``"role_id:domain_id"`` the same way — one split, leftmost separator wins, so a
    parameter may itself contain a colon.

    Unlike the role parser this returns ``None``, not a wildcard, for the bare form:
    whether a missing parameter is legal is the tag's ``param_policy`` to decide, and
    substituting a default here would put that decision in the wrong place.
    """
    base, sep, parameter = tag_id.partition(TAG_PARAM_SEPARATOR)
    if not sep:
        return tag_id, None
    return base, parameter


def base_tag_id(tag_id: str) -> str:
    """The registry id an assigned tag id refers to, parameter stripped."""
    return split_tag_id(tag_id)[0]


class CalendarConfig(BaseModel):  # REQ-962, REQ-2120
    """A named, versioned calendar a config declares (``calendars:``): the ``calendars`` table's
    columns, as the ``createCalendar`` mutation takes them. A view names it as ``mv_calendar``."""

    name: str
    version: str
    base_system: str = "gregorian"
    tz: str = "UTC"
    fiscal_anchor_month: int = 1
    fiscal_anchor_day: int = 1
    retail_anchor: str | None = None
    week_start: int = 0
    holidays: list[str] = Field(default_factory=list)
    weekend: list[int] = Field(default_factory=lambda: [5, 6])
    day_close: str | None = None  # REQ-2111: "HH:MM", None = midnight

    @field_validator("retail_anchor", mode="before")
    @classmethod
    def _anchor_as_text(cls, v: Any) -> Any:
        # YAML reads an unquoted date as a date; the column's text form is its ISO date.
        return v.isoformat() if isinstance(v, date) else v

    @field_validator("holidays", mode="before")
    @classmethod
    def _holidays_as_text(cls, v: Any) -> Any:
        if isinstance(v, list):
            return [d.isoformat() if isinstance(d, date) else d for d in v]
        return v

    @model_validator(mode="after")
    def _defines_a_calendar(self) -> "CalendarConfig":
        from provisa.events.calendars import calendar_of

        calendar_of(self.model_dump())  # the mutation's own validation (raises InvalidCalendar)
        return self


class Tag(BaseModel):  # REQ-1373, REQ-1375
    id: str
    description: str = ""
    # Which object types this tag may attach to; subset of TAG_OBJECT_TYPES.
    applies_to: list[str] = Field(default_factory=list)
    is_system: bool = False
    # REQ-1443: the tag is COMPUTED from the object's registered state, not assigned by a
    # steward. A derived tag is read-only everywhere — the picker does not offer it and the
    # assign mutation refuses it — because the state it reports is the only way to change it.
    derived: bool = False
    # Per-tag assignment-field policy (hidden | optional | required): whether the picker
    # shows reason/expires_on and whether the assign mutation demands them.
    reason_policy: str = "optional"
    expires_policy: str = "optional"
    # REQ-1467: whether assignments of this tag carry a parameter (see TAG_PARAM_POLICIES).
    # The permitted parameter values are not here — they are maintainer-editable data in the
    # tag_param_values table, so a code-defined tuple would be a second, stale source.
    param_policy: str = "none"
    # REQ-1943: the Sensitive data option. A column carrying a tag with it set is a sensitive
    # column, whose hiding only a holder of the sensitive_data right changes.
    sensitive: bool = False
    # REQ-2208 (CITATIONS PER ASSIGNMENT): each assignment must cite a library document or section;
    # one that does not is reported as a gap, never refused.
    requires_citation: bool = False
    # REQ-2208 (THE TAGS REPORT): required on every object of the kinds applies_to lists; an object
    # without it is listed by the tags report, never refused.
    required: bool = False
    # REQ-2208 (A TAG IS OFFERED BY DOMAIN): offered for assignment, and assignable, only on objects
    # of these domains, and required only there; empty = every domain, as a source's.
    allowed_domains: list[str] = Field(default_factory=list)
    # REQ-1375: whether a column derived from one carrying the tag is given it (TAG_COPY_RULES).
    copy_to_derived: str = "never"

    @field_validator("copy_to_derived")
    @classmethod
    def _known_copy_rule(cls, v: str) -> str:
        if v not in TAG_COPY_RULES:
            raise ValueError(f"copy_to_derived must be one of {TAG_COPY_RULES}")
        return v


# REQ-1375: the system tags are code-defined intrinsics — present in EVERY install, never
# stored, seeded, edited, or deleted. Only user tags live in the tags table.
SYSTEM_TAGS: tuple[Tag, ...] = (
    Tag(
        id="technical",
        # No semicolons in these descriptions: they are inlined into view DDL that the
        # SQLite execute path splits on ';'.
        description=(
            "Technical plumbing with no business meaning — left out of the ontology, and a "
            "column also of the Data Product metadata export"
        ),
        # REQ-1375 (amended 2026-12-08): a column, a table or a domain. A technical table, or a
        # table of a technical domain, is left out of the ontology whole
        # (provisa.core.ontology_exclusion); at table level the Data Product flag stays the
        # export control.
        applies_to=["column", "table", "domain"],
        is_system=True,
        reason_policy="hidden",  # technical is self-explanatory
        expires_policy="hidden",  # technical is a state, not a countdown
    ),
    # REQ-1387 (amended 2026-12-07, COVERAGE STATES): a person's decision that the column has
    # meaning its description carries. Applied, recorded and removed as technical is, and like it
    # it leaves the column out of the ontology (provisa.core.ontology_exclusion), so it is never
    # in the ontology, SPARQL, the RDF and catalog ontology exports, MCP or entity rules. Context
    # Health counts it apart (provisa.core.column_coverage).
    Tag(
        id="not_modeled",
        description=(
            "Column has meaning its description carries, left out of the ontology by a "
            "person's decision and counted apart in Context Health coverage"
        ),
        applies_to=["column"],
        is_system=True,
        reason_policy="hidden",  # as technical: the tag is the decision
        expires_policy="hidden",  # a state, not a countdown
    ),
    Tag(
        id="pii",
        description="Personally identifiable information",
        # REQ-2145: pii is on columns, and on a Property term, whose every column -- those it
        # holds now and those it comes to hold -- carries it. Never a source, table, Class or
        # Concept: a column is what holds a person's data, and a Property is what a column means.
        # REQ-2208: and on reference library documents and their sections, so the policy sections
        # about personal data carry the same tag as the columns. REQ-1159 (amended 2026-11-25): and
        # on a command's output column, which carries a table column's governance.
        applies_to=["column", "command_column", "term", "document", "section"],
        is_system=True,
        reason_policy="required",  # REQ-2145: a column marked pii by hand says why
        expires_policy="hidden",  # pii does not lapse
        sensitive=True,  # REQ-1943: set, and locked -- a system tag is never redefined
        copy_to_derived="any_use",  # REQ-1375: what is computed from it may still tell it
    ),
    Tag(
        id="deprecated",
        description="Scheduled for removal — consumers should migrate off",
        applies_to=["source", "table", "column", "relationship", "command", "command_column"],
        is_system=True,
        reason_policy="required",  # a deprecation must say why
        expires_policy="optional",  # planned removal date, when known
    ),
    # The two retrieval tags. Tagging IS the registration — there is no second place to
    # declare a derived document source, so the tag carries the whole decision.
    Tag(
        id="entity",
        description=(
            "Column values are entity names of the named type — the distinct values become "
            "retrieval vocabulary for entity matching"
        ),
        # Column-only: a vocabulary is drawn from one column's values, and there is no
        # table-level reading of "these rows are entity names".
        applies_to=["column"],
        is_system=True,
        reason_policy="hidden",  # the tag states its own purpose
        expires_policy="hidden",  # a declaration about the column, not a countdown
        # REQ-1467: the parameter is the entity type — "entity:customer", "entity:employee".
        # Retrieval identity is (type, name), so an untyped assignment cannot be indexed
        # without inventing a type, and the invented one silently mislabels every value in
        # the column while entity-type filters keep returning rows.
        param_policy="required",
    ),
    # REQ-2141 (KEYS AND IDENTIFIERS, amended 2026-12-05 and 2026-12-07): a soft identifier -- a
    # name, or a code meant to identify a row though not declared unique. Its table's Class holds
    # it (provisa.core.class_identifiers); removing the tag makes it an ordinary column again.
    Tag(
        id="identifier",
        description=(
            "Identifies the thing each row stands for (such as an account), though the column is "
            "not declared unique: a name, code or number. The table's class in the ontology lists "
            "it as an identifier."
        ),
        applies_to=["column"],
        is_system=True,
        copy_to_derived="same_values",  # REQ-1375: a value computed from it identifies nothing
        reason_policy="hidden",  # the tag states its own purpose
        expires_policy="hidden",  # a declaration about the column, not a countdown
    ),
    # REQ-2282 (amended 2026-12-01): a prose column is also what the text scanner searches.
    # Bare, it is searched for every entity, glossary term and table and column name;
    # natural_language:<name>[,<name>...] narrows the scan to the entities and terms named. Its
    # parameter is optional: the bare form has its own reading (every entity), so nothing is
    # guessed. Each domain's library sections table carries it on its body column, applied by
    # the system (reference_library.domain_tables.sync). (Amended 2026-12-21, REQ-2145) It also
    # goes on a Property term, as pii does, and reaches the term's text columns
    # (provisa.core.term_tags.TEXT_ONLY_TAGS).
    Tag(
        id="natural_language",
        description=(
            "Column holds prose — extract information with regex, LIKE, ILIKE or "
            "cosine_similarity rather than equality or range predicates. Its text is scanned "
            "for entities, glossary terms and table and column names; "
            "natural_language:<name>,... narrows the scan to the entities and terms named"
        ),
        applies_to=["column", "term"],
        is_system=True,
        reason_policy="hidden",  # the tag states its own purpose
        expires_policy="hidden",  # a declaration about the column, not a countdown
        param_policy="optional",
    ),
    # REQ-2282 (amended 2026-12-12, NL_TIMESTAMP): separate from the watermark column, which
    # decides how a copy is refreshed. Its type and the one column per table it goes on are held
    # to at every write (provisa.core.nl_timestamp).
    Tag(
        id="nl_timestamp",
        description=(
            "Column says when its row's text last changed — embedding reads only the rows past "
            "it. A date and time column, at most one per table. It never changes a copy, a "
            "subscription or a query"
        ),
        applies_to=["column"],
        is_system=True,
        reason_policy="hidden",  # the tag states its own purpose
        expires_policy="hidden",  # a declaration about the column, not a countdown
    ),
    # REQ-2179, REQ-2208 (amended 2026-12-16): ties a term to the library sections that define
    # it, one citation per section. Find terms puts it on each term it creates or matches from a
    # library document, citing each section whose passage defines the term
    # (provisa.term_finding.defined); those are proposals a steward accepts, corrects, moves to
    # another section or removes. A section that only uses the term is no citation of it.
    Tag(
        id="defined",
        description=(
            "Term is defined by the library sections its assignment cites — its definition in "
            "the documents"
        ),
        applies_to=["term"],
        is_system=True,
        reason_policy="hidden",  # the cited sections are the reason
        expires_policy="hidden",  # a definition in a document is not a countdown
        requires_citation=True,  # an assignment that cites no section is reported as a gap
    ),
)

SYSTEM_TAG_IDS = tuple(tag.id for tag in SYSTEM_TAGS)
#: REQ-2179, REQ-2208 (amended 2026-12-16): the system tag tying a term to the sections that define it.
DEFINED_TAG = "defined"


# REQ-1443: derived tags name what a table already IS, read off its registration. They are
# code-defined like the system tags and never stored, but unlike them they are not assignable
# either: `fact` follows modeling_role, `data_quality` follows a checker source carrying a
# contract, `entity_links` and `library` follow the record of what generated the view,
# `parameterized` follows the table's required parameters, and letting a steward hang one on an
# unrelated table would put the registry in disagreement with the model it describes. The rule lives in provisa.core.derived_tags.
DERIVED_TAGS: tuple[Tag, ...] = (
    Tag(
        id="fact",
        description=(
            "Star-schema fact table — measures at a declared grain, the centre of a join star"
        ),
        applies_to=["table"],
        is_system=True,
        derived=True,
        reason_policy="hidden",  # derived: the modeling role is the reason
        expires_policy="hidden",
    ),
    Tag(
        id="dimension",
        description="Star-schema dimension table — the descriptive attributes facts are sliced by",
        applies_to=["table"],
        is_system=True,
        derived=True,
        reason_policy="hidden",
        expires_policy="hidden",
    ),
    Tag(
        id="data_quality",
        description=(
            "Data-quality scan results — rows are check outcomes landed by an external checker, "
            "not business records"
        ),
        applies_to=["table"],
        is_system=True,
        derived=True,
        reason_policy="hidden",
        expires_policy="hidden",
    ),
    # (Amended 2026-12-23) The views Provisa generates for a domain, by its own record of them.
    Tag(
        id="entity_links",
        description=(
            "Generated by Provisa: a domain's entity links or entity edges, which tie its rows to "
            "the entities they stand for"
        ),
        applies_to=["table"],
        is_system=True,
        derived=True,
        reason_policy="hidden",
        expires_policy="hidden",
    ),
    Tag(
        id="library",
        description=(
            "Generated by Provisa: a domain's reference library, its documents or their sections"
        ),
        applies_to=["table"],
        is_system=True,
        derived=True,
        reason_policy="hidden",
        expires_policy="hidden",
    ),
    # (Amended 2026-12-24) By the rule every read is refused by (provisa.core.parameters).
    Tag(
        id="parameterized",
        description=(
            "Requires parameters — read only when a value is given for each parameter the table "
            "requires"
        ),
        applies_to=["table"],
        is_system=True,
        derived=True,
        reason_policy="hidden",
        expires_policy="hidden",
    ),
)

DERIVED_TAG_IDS = tuple(tag.id for tag in DERIVED_TAGS)


class TagParamValue(BaseModel):  # REQ-1467
    """One permitted parameter value for a parameterized tag.

    Maintainer-editable data, not part of the tag definition: `entity` is code-defined and
    unstored like every system tag, but which entity types an org recognises is theirs to
    extend. Keeping the list here rather than on Tag is what lets a system tag have an
    editable part without the tag itself acquiring a row.

    The list is closed — assignment refuses a value that is not in it. An open list would
    accept `entity:custmoer`, and a misspelt entity type reads downstream as an entity that
    simply is not in the corpus.
    """

    tag_id: str  # base id; a parameter value belongs to the tag, not to another parameter
    value: str
    description: str = ""


class RowRuleRef(BaseModel):  # REQ-2208
    """A row rule as a configuration names it: its role, its target (a table by name, a domain,
    an action or a tag, as :class:`RLSRule` names it) and its rights. A role holds a right in at
    most one rule on a target (REQ-2188), so the three name one rule in every environment, where
    the rule's serial names it in one."""

    role_id: str
    table_id: str | None = None
    domain_id: str | None = None
    action_name: str | None = None
    tag_id: str | None = None
    rights: list[str] = Field(default_factory=lambda: ["R"])


class TagAssignment(BaseModel):  # REQ-1377
    tag_id: str
    object_type: str  # one of TAG_OBJECT_TYPES
    source_id: str | None = None
    table_id: int | None = None
    column_name: str | None = None
    relationship_id: str | None = None
    # Commands (tracked functions/webhooks) are identified by their registered name.
    command_name: str | None = None
    product_id: str | None = None  # REQ-1634: explicit data-product-level tag
    # Why this tag is on this object; required for 'deprecated' (system semantic).
    reason: str | None = None
    # ISO date the assignment stops being intended — for 'deprecated', the planned removal
    # date. Typed (not prose) so management reporting can query it.
    expires_on: str | None = None
    # REQ-2094: the rest of the assignment's why -- purpose, bases, review_on given; who decided
    # it, when and on what evidence set by the server (exported read-only, recomputed on import).
    # None: a save that does not restate it keeps the stored one.
    why: dict[str, Any] | None = None
    # Qualified table address "source.schema.table" — the config-vocabulary identity used by
    # the export builder (TableIndex resolves names, not DB serials). Filled from a DB join on
    # hydration; a YAML config may provide it instead of table_id and the loader resolves it.
    table_ref: str | None = None
    # REQ-2145: a glossary term the tag is on (object_type "term"): its serial, and its name --
    # the config-vocabulary identity, filled from a DB join on hydration and resolved by the
    # loader as table_ref is.
    term_id: int | None = None
    term: str | None = None
    # REQ-2208: a library document the tag is on (object_type "document"), or the document a
    # tagged section is in (object_type "section"), the section named by its heading, or by its
    # page when it has none (a PDF's sections are its pages).
    document_id: int | None = None
    section_heading: str | None = None
    section_page: int | None = None
    # REQ-2208: a row rule (its serial, and its config-vocabulary identity ``rls_rule``: the rule's
    # role, target and rights, which a load resolves as it resolves table_ref), a role (its id) or
    # a governed metric (its name) the tag is on.
    rls_rule_id: int | None = None
    rls_rule: RowRuleRef | None = None
    role_id: str | None = None
    metric_name: str | None = None
    agent_name: str | None = None  # REQ-2465: the agent an "agent" assignment is on
    # REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): the domain a "domain" assignment is on.
    domain_id: str | None = None

    def base_tag_id(self) -> str:
        """The registry tag this assignment refers to, parameter stripped (REQ-1467)."""
        return base_tag_id(self.tag_id)

    def tag_param(self) -> str | None:
        """The parameter this assignment carries, or None for an unparameterized tag."""
        return split_tag_id(self.tag_id)[1]

    def object_key(self) -> str:
        """Canonical dedup identity for the tagged object."""
        if self.object_type == "source":
            return f"source:{self.source_id}"
        if self.object_type == "domain":  # REQ-1375 (amended 2026-12-08)
            return f"domain:{self.domain_id}"
        if self.object_type == "table":
            return f"table:{self.table_id}"
        if self.object_type == "column":
            return f"column:{self.table_id}:{self.column_name}"
        if self.object_type == "command":
            return f"command:{self.command_name}"
        if self.object_type == "command_column":  # REQ-1159
            return f"command_column:{self.command_name}:{self.column_name}"
        if self.object_type == "term":
            return f"term:{self.term_id}"
        if self.object_type == "product":  # REQ-1634
            return f"product:{self.product_id}"
        if self.object_type == "document":  # REQ-2208
            return f"document:{self.document_id}"
        if self.object_type == "section":  # REQ-2208
            if self.section_heading is not None:
                return f"section:{self.document_id}:heading:{self.section_heading}"
            return f"section:{self.document_id}:page:{self.section_page}"
        if self.object_type == "rls_rule":  # REQ-2208
            return f"rls_rule:{self.rls_rule_id}"
        if self.object_type == "role":
            return f"role:{self.role_id}"
        if self.object_type == "metric":
            return f"metric:{self.metric_name}"
        if self.object_type == "agent":  # REQ-2465
            return f"agent:{self.agent_name}"
        return f"relationship:{self.relationship_id}"


class NamingRule(BaseModel):
    pattern: str
    replace: str


class NamingConfig(BaseModel):  # REQ-154, REQ-155, REQ-194, REQ-195, REQ-415, REQ-416
    convention: str = "apollo_graphql"

    @field_validator("convention")
    @classmethod
    def _preset_convention(cls, v: str) -> str:  # REQ-195, REQ-416
        from provisa.compiler.naming import preset_convention

        return preset_convention(v)

    sql_convention: str = "snake"
    rules: list[NamingRule] = Field(default_factory=list)
    relay_pagination: bool = False  # opt-in: generate _connection fields + Edge/PageInfo types
    # REQ-415: FK-derived relationship names follow Hasura V2 conventions —
    # singular object (many-to-one), plural array (one-to-many) via inflection.
    hasura_v2_relationship_style: bool = False
    domain_prefix: bool = False  # prepend domain initials to GraphQL names (namespaced mode)
    # Tri-state domain feature. None = inert (default); False = single stored default_domain,
    # domain hidden from names/UI/access; True = namespaced, domain_id required.
    use_domains: bool | None = None
    default_domain: str = (
        "default"  # stored domain_id when use_domains is False (must be non-empty)
    )

    @field_validator("convention", "sql_convention")
    @classmethod
    def _validate_convention(cls, v: str) -> str:
        from provisa.compiler.naming import VALID_CONVENTIONS

        if v not in VALID_CONVENTIONS:
            raise ValueError(
                f"Invalid naming convention {v!r}. Valid options: {sorted(VALID_CONVENTIONS)}"
            )
        return v

    @model_validator(mode="after")
    def _validate_default_domain(self) -> "NamingConfig":
        # Non-empty/identifier rule only applies when single-domain mode is engaged.
        if self.use_domains is False:
            if not self.default_domain:
                raise ValueError("naming.default_domain must be non-empty when use_domains=false")
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", self.default_domain):
                raise ValueError(
                    f"naming.default_domain {self.default_domain!r} is not a valid identifier"
                )
        return self


class Mask(BaseModel):  # REQ-038, REQ-040, REQ-2059
    """How an entry of a column's mask list masks the value: a regex rewrite (pattern, replace), a
    constant (value) or a truncation (precision)."""

    type: str
    pattern: str | None = None
    replace: str | None = None
    value: int | float | str | None = None
    precision: str | None = None

    @model_validator(mode="after")
    def _a_mask_type(self) -> "Mask":
        if self.type == "fake":
            # REQ-1942: a fake is the column's own declaration (``fake``), read in place of the
            # column's values in a Test (fake) environment, by every role -- never a role mask.
            raise ValueError(
                "a fake is not a role mask. Declare it as the column's fake, and read it in a "
                "Test (fake) environment"
            )
        if self.type not in ("regex", "constant", "truncate"):
            raise ValueError(f"mask type {self.type!r} is not one of regex, constant, truncate")
        if self.type == "regex" and self.pattern is not None and self.replace is not None:
            # REQ-2142: a mask's regex is written in the universal dialect, checked here (the
            # API's save and the config's load) and nowhere per engine.
            from provisa.security.universal_regex import NotUniversal, check

            try:
                check(self.pattern, self.replace)
            except NotUniversal as exc:
                field = getattr(exc, "field")
                raise ValueError(f"mask {field} is not universal: {exc}") from None
        return self


class MaskEntry(BaseModel):  # REQ-2059, REQ-2153
    """One entry of a column's ordered mask list: the readers it is for (grant entries, as
    ``visible_to`` takes them, composites included) and the mask they read the column through, or
    none (``mask`` None: unmasked). A reader reads the column through the first entry it holds; a
    reader holding none reads it completely masked, so unmasked is only ever given by an entry.
    An entry with no ``to`` (None) is for every other reader: it is the list's last entry, at most
    one per list."""

    to: list[str] | None = None
    mask: Mask | None = None
    # REQ-2094: why this entry is what it is (provisa.judgments.why); optional.
    why: dict[str, Any] | None = None

    @field_validator("to")
    @classmethod
    def _star_is_no_reader(cls, value: list[str] | None) -> list[str] | None:  # REQ-2153
        if value is not None and "*" in value:
            raise ValueError(
                "'*' names no reader; the last entry of a mask list, with no 'to', is for every "
                "other reader"
            )
        return value


class ColumnRuleModel(BaseModel):  # REQ-2278
    """A column rule keyed on a tag or a classification kind, never both: for ``role_id`` and the
    roles descending from it, every column carrying the key -- a table's or a command's output
    column -- is hidden (``hide``) or read through ``mask`` (``mask``; no mask: completely
    masked)."""

    tag_id: str | None = None
    classification: str | None = None
    role_id: str
    action: Literal["hide", "mask"]
    mask: Mask | None = None

    @model_validator(mode="after")
    def _one_key_and_mask_of_mask(self) -> "ColumnRuleModel":
        if (self.tag_id is None) == (self.classification is None):
            raise ValueError("a column rule is keyed on a tag or a classification, exactly one")
        if self.action == "hide" and self.mask is not None:
            raise ValueError("a hide rule takes no mask")
        return self


class ObjectField(BaseModel):
    name: str
    type: str = "string"  # provisa scalar type: string, integer, number, boolean, object
    alias: str | None = None
    description: str | None = None
    visible_to: list[str] = []  # empty = inherit from parent column
    fields: list["ObjectField"] = []  # nested sub-fields when type == "object"


class Column(
    BaseModel
):  # REQ-038, REQ-039, REQ-119, REQ-151, REQ-155, REQ-156, REQ-393, REQ-399, REQ-421
    name: str
    data_type: str | None = (
        None  # source column type (e.g. "varchar", "integer"); lets startup skip the engine introspection
    )
    visible_to: list[str]
    masks: list[MaskEntry] = []  # REQ-2059: the ordered mask list, first entry held applies
    alias: str | None = None  # GraphQL field name override
    gql_selection: str | None = (
        None  # literal GraphQL selection override (e.g. "employee_id: employee { id }")
    )
    description: str | None = None  # GraphQL field description
    path: str | None = None  # JSON extraction path (e.g. "payload.order_id")
    # REQ-1986: set, the column is a parameter of the table (``_nf_<name>``) -- a value a caller
    # passes to the source -- and this says how it reaches the source: "path_param" or
    # "query_param" (an OpenAPI operation), "graphql_arg" (a remote GraphQL field's argument),
    # "grpc_input" (a gRPC request's field), "query_arg" (an argument of the table's native
    # query: a MongoDB pipeline, a Cosmos DB query), "partition_key" (a Cosmos DB container's
    # partition key, REQ-1982), "column_value" (a real column of the table, given by equality,
    # that narrows the read to the rows having that value: a JDBC source's floor,
    # REQ-2191).
    native_filter_type: str | None = None
    # Whether the source cannot be read without a value for this parameter, as the source's own
    # description says (an OpenAPI path parameter or one marked required, a GraphQL argument
    # that is non-null with no default). Recorded at registration and never changed by a
    # steward; stated on every parameter column, None on a column that is no parameter.
    native_filter_required: bool | None = None
    # REQ-1986: a steward made this parameter required for the table, though the source does not
    # require it. The parameter is required when either says so.
    required_by_steward: bool = False
    is_primary_key: bool = False  # user-designated PK (informational, not enforced)
    not_null: bool = False  # REQ-2190: its source declares it NOT NULL, recorded at registration
    is_foreign_key: bool = False  # derived from relationships (source_column side)
    is_alternate_key: bool = (
        False  # derived from relationships (target_column when PK already exists)
    )
    object_fields: list[ObjectField] = []  # sub-fields for object/jsonb columns
    # A remote GraphQL table's column holding an object: the object's GraphQL type, and whether
    # the field is a list of them (#245). A column pointing at a registered type is a
    # relationship, not data (graphql_remote/relation_columns.py).
    gql_object_type: str | None = None
    gql_is_list: bool = False
    scope: str = "domain"  # "domain" | "listed" | "public" | "own-domain" (core/column_scope.py)
    # REQ-1387: a column stated here is one its source has. That a registered column is missing at
    # its source is found, never stated: it is kept in ``source_losses`` and carried by the registry
    # row (registry_view), which a source's reader takes as well as this. No field, so no
    # configuration sets it and no save or export writes it.
    missing_at_source: ClassVar[bool] = False

    @field_validator("name")
    @classmethod
    def _a_sources_column_name(cls, v: str) -> str:
        return source_object_name(v, "column")

    @model_validator(mode="after")
    def _not_one_of_provisas_own_names(self) -> "Column":  # REQ-266
        from provisa.core.domain_policy import refuse_reserved_column

        refuse_reserved_column(self.name, self.alias)
        return self

    @model_validator(mode="before")
    @classmethod
    def _writes_are_granted_by_table(cls, data: Any) -> Any:  # REQ-2074
        if isinstance(data, dict) and "writable_by" in data:
            raise ValueError(
                f"column {data.get('name')!r}: 'writable_by' is replaced by the table's "
                "'write_grants' (role, operation, columns, rows, check, presets)"
            )
        return data

    @model_validator(mode="after")
    def _every_other_reader_is_last(self) -> "Column":  # REQ-2153
        # The entry for every other reader matches any reader, so one before the end would leave
        # every entry after it unreached.
        open_ended = [i for i, e in enumerate(self.masks) if e.to is None]
        if open_ended and open_ended != [len(self.masks) - 1]:
            raise ValueError(
                f"column {self.name!r}: the mask entry with no 'to' is for every other reader, "
                "so it is the list's last entry, and the only one"
            )
        return self

    @model_validator(mode="after")
    def _embedding_is_not_masked(self) -> "Column":  # REQ-652
        # A vector cannot be partly masked and still be compared; an embedding column is served
        # whole or not at all (visibility, scope, row filters).
        if self.embedding and any(e.mask is not None for e in self.masks):
            raise ValueError(
                f"column {self.name!r}: an embedding column cannot be masked; restrict who sees "
                "it with visible_to or its scope instead"
            )
        return self

    @model_validator(mode="after")
    def _parameter_is_stated(self) -> "Column":  # REQ-1986
        from provisa.core.parameters import NF_PREFIX, PARAMETER_KINDS

        if self.native_filter_type is None:
            if self.native_filter_required is not None or self.required_by_steward:
                raise ValueError(f"column {self.name!r}: only a parameter column is required")
            return self
        if self.native_filter_type not in PARAMETER_KINDS:
            raise ValueError(
                f"column {self.name!r}: native_filter_type {self.native_filter_type!r} is not one "
                f"of {sorted(PARAMETER_KINDS)}"
            )
        if self.native_filter_required is None:
            raise ValueError(
                f"parameter column {self.name!r}: native_filter_required must say whether the "
                "source requires it"
            )
        if not self.name.startswith(NF_PREFIX):
            # REQ-1986: a parameter is the column _nf_<name>; a statement gives it by that column.
            raise ValueError(
                f"parameter column {self.name!r}: a parameter column is named "
                f"{NF_PREFIX}<parameter>, e.g. {NF_PREFIX + self.name!r}"
            )
        return self

    @model_validator(mode="after")
    def _a_declared_size_is_given(self) -> "Column":  # REQ-826
        from provisa.core.numeric_type import require_size_given

        if self.declare_size:
            require_size_given(self.name, self.data_type)
        return self

    @model_validator(mode="after")
    def _scope_is_a_column_scope(self) -> "Column":
        from provisa.core.column_scope import require_column_scope

        require_column_scope(self.name, self.scope)
        return self

    # REQ-1375, REQ-2282: the tags the table's source supplies for the column that were removed
    # from it: an export states them, and the table's first registration does not apply them.
    removed_source_tags: list[str] = []
    # REQ-421: declare a column as an embedding vector. embedding_model references a
    # registered vector model (REQ-419); embedding_source_column is the text column it
    # is generated from (for the generation tier). dimensions come from the model.
    embedding: bool = False
    embedding_model: str | None = None
    embedding_source_column: str | None = None
    # REQ-689/REQ-691/REQ-692: column holds a client-decryptable envelope blob. The backend
    # passes the ciphertext through undecrypted; clients configured with a KMS key decrypt it.
    # Surfaced to clients as the GraphQL @encrypted directive and the SQL/Arrow encrypted-column
    # metadata flag.
    encrypted: bool = False
    # REQ-1908: the source stores this temporal column as an epoch number in this unit ("s", "ms",
    # "us"). The compiler translates it in emitted SQL, so every surface reads and filters it as its
    # registered temporal type (ISO 8601 text in GraphQL). Declared, never inferred.
    epoch_unit: str | None = None
    # REQ-1965: the three hidden attributes of a column that is natively an array, a struct or a
    # map at its source (provisa.core.ir_types.column_typing). Recorded from the source at
    # registration, never declared: its array depth (0 unless it is an array of one primitive
    # type), the semantic SQL type of its innermost element, and the source's own spelling of the
    # type. A column that is not natively nested carries none of them.
    array_depth: int = 0
    element_type: str | None = None
    native_type: str | None = None
    # Whose spelling native_type is: the source's kind, or the engine's when the engine listed
    # the column. A value is cast into the native type only on that platform.
    native_platform: str | None = None
    # REQ-2320: the source's own type of the column, apart from data_type, which may be set to
    # another: recorded when a steward registers or saves the table, and for a table loaded from a
    # configuration by the first detached check (provisa.api.column_drift). listed_by: the engine
    # that listed it, None where the source's own driver or reader did.
    listed_type: str | None = None
    listed_by: str | None = None
    # REQ-826 (A MEASURED SIZE CAN BE DECLARED): the size data_type gives is declared as it
    # stands, though registration measured it. Stored as a native_type with that size, which is
    # what a configuration export states.
    declare_size: bool = False
    # REQ-2171: the subtype of data_type the column registers as (inet, money, ...). A data_type
    # that names a subtype is stored as its base carrying it.
    subtype: str | None = None
    # REQ-1494: the column's kind of fake, as the operator writes it ("categories((a, b))",
    # "bool(.8)", "email()"), and whether it is stable -- the same on every engine. Checked against
    # the rest of the table by provisa.fakes.checks.check_table.
    fake: str | None = None
    fake_stable: bool = False
    # REQ-1494, REQ-1939: the column's synthetic rule, laid over its fake and used by synthetic
    # generation only -- generation uses the rule, else the fake, else the column's profile.
    synthetic_rule: str | None = None
    # REQ-2094: why the fake and synthetic rule are what they are (provisa.judgments.why). Given:
    # reason, purpose, bases, review_on; the server sets who decided it, when and on what evidence.
    fake_why: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _fake_is_a_kind(self) -> "Column":
        from provisa.fakes.kinds import FakeRefused, parse

        try:
            if self.fake is not None:
                parse(self.fake)
            if self.synthetic_rule is not None:
                parse(self.synthetic_rule, rule=True)
        except FakeRefused as exc:
            raise ValueError(f"column {self.name}: {exc}") from exc
        return self

    @model_validator(mode="after")
    def _epoch_unit_needs_a_temporal_type(self) -> "Column":
        if self.epoch_unit is None:
            return self
        from provisa.core.ir_types import EPOCH_TEMPORAL_TYPES, EPOCH_UNITS

        if self.epoch_unit not in EPOCH_UNITS:
            raise ValueError(
                f"column {self.name}: epoch_unit {self.epoch_unit!r} is not one of "
                f"{sorted(EPOCH_UNITS)}"
            )
        if (self.data_type or "").lower() not in EPOCH_TEMPORAL_TYPES:
            raise ValueError(
                f"column {self.name}: epoch_unit needs a temporal data_type "
                f"({sorted(EPOCH_TEMPORAL_TYPES)}), got {self.data_type!r}"
            )
        return self


def own_names_refused(sql: str, what: str) -> str:  # REQ-266
    """``sql``, a predicate or an expression an administrator writes (``what`` says which), refused
    where it uses one of Provisa's own names: it is put into statements Provisa's own stand in."""
    from provisa.core.domain_policy import refuse_reserved_names_in

    refuse_reserved_names_in(sql, what)
    return sql


def row_predicate_refused(sql: str, what: str) -> str:  # REQ-039, REQ-266, REQ-1676
    """:func:`own_names_refused` of a predicate over a row, refused too where it reads of a
    relation of its own a column that relation does not have (``rls.read_rule``). One that does not
    parse reads nothing yet: it is refused as such where it is read to be applied."""
    from sqlglot.errors import ParseError

    from provisa.compiler.rls import read_rule

    own_names_refused(sql, what)
    try:
        read_rule(sql)
    except ParseError:
        # REQ-1676: a configuration's rule that does not parse fails closed when it is read
        # (read_rule raises again there); this check judges only the names of one that does.
        return sql
    return sql


class ColumnPreset(BaseModel):  # REQ-2074
    """A value a write grant sets on a column itself: the request's session variable ``name``
    (``source: session``), a literal ``value`` (``source: literal``), or the time of the write
    (``source: now``). The statement may not supply a preset column."""

    model_config = ConfigDict(extra="forbid")

    column: str
    source: Literal["session", "literal", "now"]
    name: str | None = None  # the session variable (source=session)
    value: str | None = None  # the literal (source=literal)

    @model_validator(mode="after")
    def _names_its_value(self) -> "ColumnPreset":
        if self.source == "session" and not self.name:
            raise ValueError(f"preset of {self.column!r}: a session preset names its variable")
        if self.source == "literal" and self.value is None:
            raise ValueError(f"preset of {self.column!r}: a literal preset carries its value")
        return self


WRITE_OPERATIONS = ("insert", "update", "delete")


class WriteGrant(BaseModel):  # REQ-2074
    """What one role may write to one table by one operation.

    ``columns``: the columns an INSERT may list or an UPDATE may set (none for a DELETE).
    ``rows``: the rows an UPDATE or DELETE may touch. ``check``: what every row an INSERT writes,
    or an UPDATE leaves, must satisfy. Both are SQL predicates over the table's columns; ``None``
    is the role's read row filter on the table -- a role writes the rows it reads unless the grant
    says otherwise (REQ-2074) -- and ``TRUE`` is every row. ``presets`` set columns the statement
    may not supply."""

    model_config = ConfigDict(extra="forbid")

    role: str
    operation: Literal["insert", "update", "delete"]
    columns: list[str] = Field(default_factory=list)
    rows: str | None = None
    check: str | None = None
    presets: list[ColumnPreset] = Field(default_factory=list)
    # REQ-2094: reason, purpose, bases and review_on given; who decided it, when and on what
    # evidence set by the server. None: a save that does not restate it keeps the stored one.
    why: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _never_to_public(self) -> "WriteGrant":  # REQ-1058
        from provisa.security.rights import PUBLIC_ROLE, public_write_grant_message

        if self.role == PUBLIC_ROLE:
            raise ValueError(public_write_grant_message(self.operation))
        return self

    @field_validator("rows", "check")
    @classmethod
    def _names_nothing_of_provisas(cls, value: str | None) -> str | None:  # REQ-266
        return None if value is None else row_predicate_refused(value, "Write grant")

    @model_validator(mode="after")
    def _fits_its_operation(self) -> "WriteGrant":
        where = f"{self.operation} grant for {self.role!r}"
        if self.operation == "delete" and (self.columns or self.check or self.presets):
            raise ValueError(
                f"{where}: a delete writes whole rows; it names no columns, check or presets"
            )
        if self.operation == "insert" and self.rows is not None:
            raise ValueError(
                f"{where}: an insert touches no existing rows; it has a check, not rows"
            )
        preset = {p.column for p in self.presets}
        if len(preset) != len(self.presets):
            raise ValueError(f"{where}: a column is preset at most once")
        both = sorted(preset & set(self.columns))
        if both:
            raise ValueError(f"{where}: {both} are preset, so the statement may not supply them")
        return self


class UniqueConstraint(BaseModel):  # REQ-1093
    """A source-declared UNIQUE constraint: an ordered column set (single or composite).

    Recorded only from a declared source constraint, never inferred from data. `columns`
    preserves ordinal_position — order is significant for index-prefix usability and DDL.
    """

    name: str
    columns: list[str]


class ComputedColumn(BaseModel):  # REQ-2378
    """A computed column of a registered table: a name and a scalar SQL (PostgreSQL) expression
    over that row's own columns, which may name another computed column of the same table. It is
    read-only. Checked against the table's columns when the table is saved
    (provisa.core.computed_columns.check)."""

    name: str
    expression: str

    @field_validator("expression")
    @classmethod
    def _names_nothing_of_provisas(cls, value: str) -> str:  # REQ-266
        return own_names_refused(value, "Computed column")


class LiveOutputConfig(BaseModel):  # REQ-565, REQ-286
    """Single output destination for a live query (SSE fanout or Kafka output).

    A Kafka output publishes the table's rows governed as ``role`` -- its row rules, column
    visibility and masks -- so it names one; an output naming none is refused by name."""

    type: str  # "sse" | "kafka"
    topic: str | None = None  # Kafka topic (required when type="kafka")
    key_column: str | None = None  # Kafka message key column
    bootstrap_servers: str | None = None  # Kafka bootstrap (required when type="kafka")
    role: str | None = None  # the role a Kafka output publishes as (required when type="kafka")

    @model_validator(mode="after")
    def _kafka_publishes_as_a_role(self) -> "LiveOutputConfig":
        if self.type == "kafka" and not self.role:
            raise ValueError(
                f"live Kafka output to topic {self.topic!r} names no role: a Kafka output "
                "publishes rows governed as the role it names (outputs[].role)"
            )
        return self


class LiveKafkaParams(BaseModel):  # REQ-813
    """Per-table params for strategy=kafka (arbitrary Kafka delta topic).

    Transport (bootstrap_servers) is inherited from the source's cdc block
    (REQ-824), never repeated here — only the topic shape is per-table.
    """

    topic: str  # Kafka topic carrying this table's deltas
    format: str = "json"  # "json" | "avro"
    key_column: str | None = None  # column used as the Kafka message key
    field_mapping: dict[str, str] = Field(default_factory=dict)  # kafka field → table column
    # REQ-813 (amended 2026-10-21): a column Provisa fills with the time it lands each message,
    # stamped as mail landing stamps its rows (federation.mail_landing.Stamps): one stamp per
    # landed batch, each later than the last. None: the table carries no landing time.
    landing_time_column: str | None = None


class DeltaConfig(BaseModel):  # REQ-874
    """A replica's incremental-reload (delta) declaration. The replica is refreshed by applying
    only the rows that changed since the stored cursor, not re-pulled whole.

    - ``query``: the source-native delta query with the ``$wm`` (cursor) and ``{{fields}}``
      (selection) placeholders Provisa substitutes but never parses. Omitted for a SQL source,
      where Provisa generates ``SELECT {{fields}} FROM <table> WHERE <cursor> > $wm ORDER BY
      <cursor>`` from the table's watermark_column.
    - ``apply``: ``upsert`` (on the registered primary key) or ``append`` (immutable sources).
    - ``deletes``: ``none`` (a whole rebuild on ``rebuild_every`` catches deletes) or
      ``tombstone`` with ``tombstone_column`` (a returned row whose column is true deletes its key).
    - ``rebuild_every``: seconds between whole rebuilds; None = never on a clock (model/definition
      changes and the declared fallbacks still rebuild). The cursor field is the table's
      watermark_column.
    """

    query: str | None = None
    apply: str = "upsert"  # upsert | append
    deletes: str = "none"  # none | tombstone
    tombstone_column: str | None = None
    rebuild_every: int | None = None


class LiveDeliveryConfig(BaseModel):  # REQ-565, REQ-813
    """Unified live change-feed config attached to a table.

    ``strategy`` selects the delta-capture mechanism (REQ-813/814); it replaces
    the old binary ``delivery: poll|cdc``:
      * poll     — watermark polling routed through the engine (watermark_column/poll_interval)
      * native   — source-native push (PostgreSQL LISTEN/NOTIFY, MongoDB change streams)
      * debezium — Debezium/Kafka CDC; transport inherited from Source.cdc (REQ-824)
      * kafka    — arbitrary Kafka delta topic (see ``kafka`` params); transport from Source.cdc

    ``query_id`` and ``outputs`` are optional so this covers both raw table
    change-feeds and live persisted-query output fan-out.
    """

    strategy: str = "poll"  # poll | native | debezium | kafka
    watermark_column: str | None = None  # strategy=poll: column whose max value is the watermark
    poll_interval: int = 10  # strategy=poll: seconds between polls
    kafka: LiveKafkaParams | None = None  # strategy=kafka params
    query_id: str | None = None  # optional stable_id of the persisted query to run
    outputs: list[LiveOutputConfig] = Field(default_factory=list)


class Metric(BaseModel):  # REQ-1317
    # A named, governed aggregate definition with no grain of its own. Shape follows
    # Apache Ossie's metric natively (REQ-1316) so interchange of this slice is lossless.
    # Dataset binding is implicit through the semantic table.column references inside the
    # expression; grain is bound at query time by the requested dimension set.
    name: str
    # Aggregate ANSI-SQL expression over semantic references, e.g.
    # "SUM(orders.amount) - SUM(orders.refunds)". Must contain at least one aggregate.
    expression: str
    datatype: str | None = None
    description: str | None = None
    # REQ-1319: definition text written for AI consumers; projected into MCP tool output,
    # GraphQL introspection docs, pg_description, and Ossie ai_context.
    ai_context: str | None = None
    # REQ-1317: the roles that read the metric; none named is no role.
    visible_to: list[str] = Field(default_factory=list)
    # REQ-2319: marked public, it is listed in every domain, not only the domains it reads. Who
    # reads it stays visible_to's to say, as a public column's grant does (REQ-1959).
    public: bool = False
    # REQ-1320: set when this metric was auto-registered from a fact spec's measure.
    from_fact: str | None = None
    # REQ-2243: the glossary term the metric names, by its name, as a table names its class term.
    term: str | None = None

    @field_validator("expression")
    @classmethod
    def _names_nothing_of_provisas(cls, value: str) -> str:  # REQ-266
        return own_names_refused(value, "Metric expression")

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", v):
            raise ValueError(f"metric name {v!r} must be snake_case (letters, digits, underscores)")
        return v


class Agent(BaseModel):  # REQ-2465
    """A named setup of the MCP server for one subject: the domain it sits in, the roles granted
    its use, and what it brings to a conversation. It names what it uses -- other domains,
    commands, skills -- and holds no code and no tables; it grants no right to data.

    It has four parts, kept apart: its governance, its contract, its behaviour and its
    presentation. Only a change of the contract can break a caller."""

    model_config = ConfigDict(extra="forbid")

    name: str
    # Governance: the domain whose stewards own it, and the roles granted its use, each by its id;
    # there is no agent open to every role.
    domain_id: str = Field(min_length=1)
    roles: list[str] = Field(min_length=1)
    # What it is for, in a sentence: read by whoever picks an agent, and by the agent itself.
    purpose: str | None = None
    # Contract: what it asks and the results it returns; none is a question answered in text.
    contract: AgentContract | None = None
    # Behaviour.
    other_domains: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    # What its author declares of it as a command (REQ-2478).
    hints: CommandHints = Field(default_factory=CommandHints)
    instructions: str | None = None
    # Folders in the Agent Skills format, each kept whole.
    skills: list[Skill] = Field(default_factory=list)
    settings: list[AgentSetting] = Field(default_factory=list)
    # The words or requests that should update its results, in plain words, judged by meaning.
    update_when: str | None = None
    # The steps it is (REQ-2479); an agent that reasons is one step done by the model.
    plan: list[PlanStep] = Field(default_factory=reasoning)
    # Presentation: whether it has a page, how that is laid out, and what it opens with.
    chat_page: bool = False
    layout: list[LayoutBlock] = Field(default_factory=list)
    # The views its page offers, the one it opens in first; none leaves it to what it returns.
    views: list[View] = Field(default_factory=list)
    opening_message: str | None = None
    suggested_questions: list[str] = Field(default_factory=list)
    # The sites whose pages may embed its chat (REQ-2468), each as a browser names it.
    sites: list[str] = Field(default_factory=list)

    @field_validator("sites")
    @classmethod
    def _one_site_each(cls, v: list[str]) -> list[str]:
        return [embedded_site(given) for given in v]

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        # The name is a segment of the agent's address (provisa://org/domain/agents/name).
        if not re.fullmatch(r"[a-z][a-z0-9_]*", v):
            raise ValueError(f"agent name {v!r} must be snake_case (letters, digits, underscores)")
        return v

    @model_validator(mode="after")
    def _names_each_thing_once(self) -> "Agent":
        for field in ("other_domains", "roles", "commands", "skills", "sites"):
            named = [n.name if isinstance(n, Skill) else n for n in getattr(self, field)]
            if any(not n.strip() for n in named):
                raise ValueError(f"agent {self.name!r}: {field} holds an empty name")
            twice = sorted({n for n in named if named.count(n) > 1})
            if twice:
                raise ValueError(f"agent {self.name!r}: {field} names {twice} more than once")
        if self.domain_id in self.other_domains:
            raise ValueError(
                f"agent {self.name!r}: {self.domain_id!r} is its own domain, not another one"
            )
        return self

    @model_validator(mode="after")
    def _its_answers_vary(self) -> "Agent":  # REQ-2478
        if self.hints.deterministic is not None:
            # REQ-2479: whether an agent is deterministic follows from its plan.
            raise ValueError(
                f"agent {self.name!r}: whether an agent is deterministic follows from its plan, "
                "so it does not declare it"
            )
        return self

    @model_validator(mode="after")
    def _parts_hold_together(self) -> "Agent":
        contract = self.contract or AgentContract()
        refusal = (
            settings_refusal(self.settings, contract)
            or images_refusal(contract, self.commands)
            or layout_refusal(self.layout, contract, self.settings)
            or sources_refusal(self.layout)
            or views_refusal(self.views)
            or plan_refusal(self.plan, contract, self.settings, self.commands)
        )
        if refusal is not None:
            raise ValueError(f"agent {self.name!r}: {refusal}")
        return self


class ViewMetricsSpec(BaseModel):  # REQ-1318
    # Declarative view definition: close the open grain of one or more metrics at
    # definition time. The compiler generates the SQL; the view regenerates whenever a
    # referenced metric changes, so it cannot drift from the business definition.
    metrics: list[str]
    dimensions: list[str]
    filters: list[str] = Field(default_factory=list)

    @field_validator("filters")
    @classmethod
    def _name_nothing_of_provisas(cls, value: list[str]) -> list[str]:  # REQ-266
        return [own_names_refused(f, "View filter") for f in value]

    @field_validator("metrics")
    @classmethod
    def _nonempty(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("view_metrics.metrics must name at least one metric")
        return v


class GoldenRecord(BaseModel):  # REQ-2281
    """What a materialized view adopting an entity's records records of the choice: the entity it
    was made from, who made it and when (None on one a configuration declares without them).
    ``columns``: those the entity offered when the view was last written from it, and those the
    adopter left out, offered or not, which tells one the entity gained since from one the adopter
    left out; None on one no sync has written yet."""

    entity: str
    made_by: str | None = None
    made_at: str | None = None
    columns: list[str] | None = None


def pending_profile_result_name(member: str, kind: str) -> str:  # REQ-2052
    """The name a result table named by its member holds until the seed resolves its id."""
    return f"{member}_profile_{kind}"


def config_table_name(raw: dict) -> str:  # REQ-2052
    """A configuration table's name as written: its ``table``, or -- a profile result named by its
    member -- the pending name it holds until the seed resolves it."""
    if raw.get("profile_of") is not None:
        return pending_profile_result_name(raw["profile_of"], raw["kind"])
    return raw["table"]


def _refuse_member_product_id(data: Any, member: str) -> Any:  # REQ-1634
    """A table, view or command declaring ``product_id`` is refused by name: membership is
    many-to-many and declared on the product (DataProduct.tables / .commands), never on a member."""
    if isinstance(data, dict) and "product_id" in data:
        name = data.get("table") or data.get("table_name") or data.get("id") or data.get("name")
        raise ValueError(
            f"{member} {name!r} declares product_id; a data product's members are declared on the "
            "product, in its tables or commands list"
        )
    return data


def _refuse_draft(data: Any) -> Any:  # REQ-1921
    """A table declaring ``draft`` is refused by name: there is no draft state. A table out of
    production, or midway through a move between regions, is ``withdrawn``."""
    if isinstance(data, dict) and "draft" in data:
        name = data.get("table") or data.get("table_name") or data.get("name")
        raise ValueError(
            f"table {name!r} declares draft, which is not a setting; a table out of production "
            "is declared withdrawn: true"
        )
    return data


#: ``Table.read_wait``: a read with nothing landed does not wait for it (REQ-2224).
READ_WAIT_NO_ROWS = 0


class Table(
    BaseModel
):  # REQ-013, REQ-014, REQ-016, REQ-119, REQ-133, REQ-135, REQ-204, REQ-237, REQ-240, REQ-260, REQ-393
    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _no_product_id(cls, data: Any) -> Any:  # REQ-1634
        return _refuse_member_product_id(data, "table")

    @model_validator(mode="before")
    @classmethod
    def _no_draft(cls, data: Any) -> Any:  # REQ-1921
        return _refuse_draft(data)

    @model_validator(mode="before")
    @classmethod
    def _no_contract(cls, data: Any) -> Any:  # REQ-2180
        # A table once declared its product contract by hand. Contracts are derived from the
        # product's offers now, so the key means nothing: a config carrying it is told so.
        if isinstance(data, dict) and "contract" in data:
            name = data.get("table") or data.get("table_name")
            raise ValueError(
                f"table {name!r} declares a contract; a data product's contracts are derived "
                "from its offers (declare offers on the data product). Remove the key."
            )
        return data

    source_id: str
    domain_id: str
    schema_name: str = Field(
        validation_alias=AliasChoices("schema", "schema_name"),
        serialization_alias="schema",
        default="default",
    )
    table_name: str = Field(
        validation_alias=AliasChoices("table", "table_name"),
        serialization_alias="table",
    )
    columns: list[Column]
    # REQ-2074: what each role may write, per operation. A role with no grant for an operation
    # may not perform it on this table.
    write_grants: list[WriteGrant] = Field(default_factory=list)
    # REQ-1093: table-level UNIQUE constraints (single-column or composite), seeded from
    # source introspection and editable in the admin "Uniques" panel. Distinct from
    # is_alternate_key (FK-derived, per-column); this is the declared-constraint source of truth.
    unique_constraints: list[UniqueConstraint] = Field(default_factory=list)
    # REQ-2378: computed columns -- each a scalar SQL expression over the row's own columns.
    computed_columns: list[ComputedColumn] = Field(default_factory=list)
    # REQ-119: JSONB field promotions → PG generated columns. Each entry:
    # {jsonb_column, field (dot-path), target_column, target_type}.
    promotions: list[dict] = Field(default_factory=list)
    alias: str | None = None  # GraphQL type/field name override
    # REQ-194, REQ-627: the custom root fields Hasura set for the table beyond its select (which
    # is its alias), by Hasura's custom_root_fields key (naming.CUSTOM_ROOT_FIELDS): a table
    # served in a Hasura preset serves each under that exact name. Empty = none set.
    root_fields: dict[str, str] = Field(default_factory=dict)
    # REQ-2451: the log the table holds -- its kind, the source it describes, and which of its
    # columns give the common views' values. None: not a log, or a Logs source's own table, whose
    # log says it (logs.settings.log_held_by).
    log: TableLog | None = None
    # REQ-1375, REQ-2282: the tags its source supplies for the table that were removed from it
    # (Column.removed_source_tags for a column's).
    removed_source_tags: list[str] = Field(default_factory=list)
    # REQ-1375 (amended 2026-12-30): by derived column (a view's, or a calculated one), the tags of
    # its sources it was given that were taken off it.
    removed_copied_tags: dict[str, list[str]] = Field(default_factory=dict)
    description: str | None = None  # GraphQL type description
    cache_ttl: int | None = None  # overrides source-level; None = inherit; -1 never expires
    # REQ-1907: operator-set role -> TTL seconds. A reader's effective TTL on this table is
    # max(cache_ttl, role_ttl(role)); an unlisted role uses cache_ttl. Empty = every role uses it.
    role_ttl: dict[str, int] = Field(default_factory=dict)
    # REQ-826: when this table is served from its replica (provisa.core.replicate): -1 never,
    # N > 0 once it passes N governed statements per interval, 0 always. None = its source's value.
    replicate: int | None = None
    # REQ-1921: the org region this table's data lives in; None = no region (a copy may be kept in
    # every region). Its source's region is only the admin form's default for a new table.
    region: str | None = None
    # REQ-1921: withdrawn -- out of production, as the store holds it; the waypoint of a move
    # between regions. A registration never sets it, so a registered table is live. Carried as
    # the store holds it, so a promotion lands a move in progress with it.
    withdrawn: bool = False
    # REQ-1141: per-table load-protection override; None = inherit the source's load_protected.
    load_protected: bool | None = None
    # REQ-1141: per-table off-peak window override ("HH:MM-HH:MM"); None = inherit source window.
    off_peak_window: str | None = None
    off_peak_tz: str | None = None  # None = inherit source off_peak_tz
    gql_naming_convention: str | None = None  # overrides source; None = inherit

    @field_validator("schema_name")
    @classmethod
    def _a_sources_schema_name(cls, v: str) -> str:
        return source_object_name(v, "schema")

    @field_validator("table_name")
    @classmethod
    def _a_sources_table_name(cls, v: str) -> str:
        return source_object_name(v, "table")

    @model_validator(mode="after")
    def _not_the_reserved_name(self) -> "Table":  # REQ-1929
        from provisa.core.domain_policy import require_table_name

        require_table_name(self.table_name, self.alias)
        return self

    @field_validator("gql_naming_convention")
    @classmethod
    def _preset_convention(cls, v: str | None) -> str | None:  # REQ-195, REQ-416
        from provisa.compiler.naming import stored_convention

        return stored_convention(v)

    hot: bool | None = None  # None = auto-detect, True = force hot, False = opt out
    relay_pagination: bool | None = None  # None = inherit from source/global NamingConfig
    # REQ-318: how this table is read page by page -- a paged REST endpoint's paging, or a
    # connection table's row bound (provisa.core.paging). Authored here only; the api_endpoints
    # row a REST table is served from carries a copy written from it.
    pagination: PaginationConfig | None = None
    # REQ-2061: values for the parameters the table's source takes by name -- a GraphQL root
    # field's arguments, an OpenAPI operation's path or query parameters -- sent on every read.
    # A fixed argument is no parameter of the table: a read neither gives nor may give it, and a
    # table whose arguments are all fixed is a whole that lands like any table.
    arguments: dict[str, Any] = Field(default_factory=dict)
    # REQ-2062: a SQL predicate over the table's own columns, applied when its replica lands; the
    # replica holds only the rows that pass it.
    landing_filter: str | None = None
    # REQ-2224: what a read does while nothing has landed. None: waits as long as the request
    # allows; N > 0: waits up to N seconds, in place of the request timeout; READ_WAIT_NO_ROWS:
    # answers no rows, with the table's columns, and asks for the landing.
    read_wait: int | None = Field(default=None, ge=READ_WAIT_NO_ROWS)
    # REQ-860: per-table freshness guarantee; None = inherit the source's freshness_gate.
    freshness_gate: bool | None = None
    live: LiveDeliveryConfig | None = None  # live query delivery config (Phase AM)
    # REQ-924/926/927: the single watermark column (an existing column). Set → append landing +
    # incremental refresh (WHERE wm > cursor) + poll-path subscription (insert/update grain, no
    # hard deletes). Unset → replace landing, full refresh, no poll-path subscription.
    watermark_column: str | None = None
    # REQ-929: change signal for this table; None = inherit the source's. Push variants (debezium/
    # kafka) carry the rows and form the CDC subscription path (deletes included) with no watermark.
    change_signal: str | None = None
    # REQ-929: source-native freshness probe for change_signal in {probe, ttl_probe}; the query
    # returns one comparable token. None → derive MAX(watermark_column) when a watermark exists.
    probe_query: str | None = None
    # REQ-982: input-side change-detection method ∈ {watermark, hash, count, none}. Gated by the
    # source's capability class (probe_capabilities) and implies the landing shape (watermark → append,
    # else replace). None → resolved per class at wiring time (ttl forces none). Validated at parse.
    probe_type: str | None = None
    # REQ-858: the registered command that answers for the table's freshness, under probe_type
    # "command"; it declares the freshness contract (core.freshness_contract).
    freshness_command: str | None = None
    # REQ-1668: the query a query-API source (neo4j) runs to produce this table's rows — the
    # Cypher text, verbatim as authored. Required on a table registered under a neo4j source and
    # forbidden anywhere else; validated at config parse. Persisted on the table's api_endpoints
    # row so the served table survives a restart without the config file.
    query_template: str | None = None
    # REQ-930: cache_ttl is the SINGLE per-table TTL. change_signal in {ttl, ttl_probe} requires it
    # (the poll/staleness cadence); when materialized it is also the refresh cadence. One value, so
    # the change-detection interval and the materialized-copy lifetime can never diverge.
    # REQ-1443: the data-quality contract this table's rows are the SCAN RESULTS of — a soda contract
    # or a Great Expectations suite, verbatim as authored. Required on a table registered under a
    # checker source and forbidden anywhere else. The contract names the table it scans, so the
    # observed target is DERIVED from this text rather than declared beside it (REQ-939); the
    # results columns are the shipped schema and are replaced at parse, not authored.
    dq_contract: str | None = None
    # REQ-1443 clause 10: the contract's checks, parsed once at registration
    # (provisa.dq.registration.derive_checker_table) and stored, so the meta domain serves them.
    dq_rules: list[dict] | None = None
    # REQ-1934: the Data Profiler source this table is a member of. A table belongs to at most one
    # profiler; the profiler's schedule profiles it and its result relations carry its history.
    profiler_source_id: str | None = None
    # REQ-2052: a profile result table of a profiler source, named by its member and kind rather
    # than by the member's id (which a configuration does not know): the seed resolves its name,
    # <member>_<member's id>_profile_<kind> (provisa.profiler.schema), once the member is stored.
    profile_of: str | None = None
    profile_kind: str | None = Field(
        default=None, validation_alias=AliasChoices("kind", "profile_kind")
    )
    view_sql: str | None = None  # when set, table is a Provisa-managed view
    # REQ-1318: declarative metric-composed view definition; mutually exclusive with
    # view_sql (one view concept, two definition forms — validated below).
    view_metrics: ViewMetricsSpec | None = None
    # REQ-2281: set on a materialized view made from an entity's record view.
    golden_record: GoldenRecord | None = None
    # REQ-1320: star/vault modeling role retained after entity/fact lowering
    # ("dimension" | "fact" | None). Metadata only — never changes what is generated.
    modeling_role: str | None = None
    # REQ-1320: SCD/history mode of the originating entity spec (scd2 | snapshot | None).
    modeling_history: str | None = None
    materialize: bool = False  # when True, view_sql is materialized as a physical CTAS in mv_cache
    # REQ-1865: row-level, query-driven materialize. Opt-in per table (never global). A row is
    # fetched and cached lazily, strictly when a query's resolved plan names its PK value(s) — never
    # eagerly, never a background prefetch of a key nothing has asked for yet. The cached unit is
    # always the FULL row (never a column subset). Each cached row carries its OWN freshness clock,
    # independent of every other row's, driven off the SAME `cache_ttl` duration this table already
    # has (no separate row-level TTL field — one setting, tracked per row). Mutually exclusive with
    # `materialize` (view_sql CTAS) and with the existing whole-table MATERIALIZED pull path for the
    # same table — a table is either whole-table-landed on staleness or row-landed on demand, never
    # both. COMPATIBLE with a push change_signal (debezium/kafka/native): an incoming CDC event for a
    # row ALREADY in this table's row cache refreshes it in the background (never inserts a key
    # nothing has queried yet — see docs/arch/row_level_materializer_design.md).
    row_materialize: bool = False
    # REQ-788: a files source table that is ONE logical table over every file matching this
    # glob (relative to the source's path), not one table per file. The matched files must share
    # a column set; a differing file is refused by name (files_glob.FileColumnsDiffer). None: the
    # table is a single file, as before.
    file_glob: str | None = None
    # REQ-788: when set, the name of a column carrying each row's matched file path. Opt-in — a
    # files-glob table has no such column unless it is declared.
    source_file_column: str | None = None
    # REQ-1981: the table's format where its source reports one (an Athena table: "iceberg" or
    # "hive"), read from the source when the table is registered, never set by a steward. It
    # decides the writes the table takes (``executor/write_capability``).
    table_format: str | None = None
    # REQ-2230: the statement that defines the table in its source, where the source reports one
    # (a Snowflake Dynamic Table's), read when the table is registered, never set by a steward.
    # What it reads joins the lineage graph (``lineage/source_definitions``). "" is read and none
    # reported; None is not read.
    source_definition: str | None = None
    # REQ-1954: a ServiceNow table bound to one of the instance's import sets: the staging table
    # of the transform map (targeting this table) its inserts go through, by the instance's Import
    # Set API. None: its inserts are written to the table directly. Updates and deletes are always
    # direct.
    import_set: str | None = None
    # REQ-874: incremental (delta) reload of this table's replica. None = whole rebuild only.
    delta: "DeltaConfig | None" = None
    mv_refresh_interval: int = 300  # seconds between MV refreshes (only used when materialize=True)
    # REQ-963: live-MV debounce. deadline = min(last_change+quiet, first_change+max_delay). A burst
    # of upstream changes collapses into one recompute-to-current. quiet=0 disables debounce (pure
    # real-time); max_delay is the mandatory staleness-SLA cap. Consumed by the event loop (Phase 3).
    mv_debounce_quiet: float = 0.0  # seconds of quiet before firing; 0 = real-time (no debounce)
    mv_debounce_max_delay: float = (
        5.0  # hard cap: never more than this stale under continuous churn
    )
    # REQ-1733: push-source landing debounce (kafka/websocket CDC — subscriptions.cdc_landing's
    # consume_cdc_into_store). Same quiet+max_delay shape as mv_debounce_* above, but for the CDC
    # streaming path, not the poll/MV tick loop — independent knobs on independent mechanisms.
    # quiet=0 lands every message as it arrives (no batching); the UI surface for the operator's
    # own latency/throughput tradeoff on a push source.
    push_debounce_quiet: float = 0.0
    push_debounce_max_delay: float = 5.0
    # REQ-962: temporal-window boundary source. calendar names a registered, versioned calendar;
    # grain ∈ daily/weekly/monthly/quarterly/annual. Declaring a calendar makes the MV PERIODIC
    # (calendar-boundary trigger, REQ-961) instead of live-debounce — the two are mutually exclusive.
    mv_calendar: str | None = None
    mv_grain: str | None = None
    mv_business_day_grain: bool = False  # gate window existence on the calendar's business days
    # REQ-961: allowed_lateness (seconds) extends the claim deadline past window.end.
    mv_allowed_lateness: float = 0.0
    # REQ-961: the freshness-contract inputs — the inputs that must be fresh-through window.end for
    # the periodic output to be trusted, each resolved against the model like the view's SQL. None =
    # default to every input the view reads (REQ-939); [] = calendar-only (verify nothing).
    mv_expected_events: list[str] | None = None
    # REQ-879: cross-instance MV consistency tier. "shared" = one fleet-coordinated copy (CAS on
    # the shared materialized_views catalog; one instance refreshes at a time). "distributed" =
    # per-instance materialization, the distributed tier (eventually consistent).
    mv_consistency: str = "shared"
    # REQ-957: the one optional user preprocess hook, as inline Python source defining
    # preprocess(rows, ctx) -> rows. Run after produce (source fetch or MV SQL) and before
    # land. None = identity. MUST be deterministic (REQ-964): purity-checked at registration
    # (provisa.mv.preprocess) and executed in a restricted namespace with no dangerous builtins.
    mv_preprocess: str | None = None
    # REQ-2133: Hold on failing checks -- a built-in preflight that holds a refresh while a checker
    # scanning one of the view's nearest physical inputs failed its latest run; combined with
    # mv_preprocess, the refresh lands only if both continue.
    mv_hold_on_failing_checks: bool = False
    # REQ-2109: the bitemporal declaration of a table or a view, all three or none. business_key
    # names the columns identifying the same thing across versions; valid_time the column holding
    # the date the business gives the record (when it was agreed, booked or took effect);
    # recorded_time the column holding when this version was entered or changed. A view declaring
    # them is materialized and keeps every version, appended (REQ-1162), read on recorded_time.
    business_key: list[str] = []
    valid_time: str | None = None
    recorded_time: str | None = None
    # REQ-965/969/970: how a materialized view's recompute is applied to its own store, and whether
    # it is maintained incrementally. mv_persist ∈ replace|append|upsert; mv_primary_key is the row
    # identity (required for upsert and for incremental); mv_incremental applies upstream deltas
    # instead of a full recompute (an infeasible declaration is an explicit error, not a fallback).
    mv_persist: str = "replace"
    mv_primary_key: list[str] = []
    mv_incremental: bool = False
    # REQ-2249: seconds between whole rebuilds of a view kept by its code resolver's @change
    # function; required while it is kept incrementally. None = no clock.
    mv_rebuild_every: int | None = None
    # REQ-2141: the glossary term this table's rows are instances of, by name. Resolved when the
    # configuration loads, after the terms it declares or derives exist; the table must have a
    # primary key.
    class_term: str | None = None
    enable_aggregates: bool = True  # REQ-2400: _aggregate root field on by default; off per table
    enable_group_by: bool = False  # REQ-653: opt-in for _group_by root field
    approval_hook: bool = False  # REQ-204/247: scope the ABAC approval hook to this table
    # REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): the table or view is in the canonical
    # MDM crosswalk table's shape (checked when it is saved, entities.crosswalk_store), and every
    # entity build reads who is the same as whom from it.
    mdm_mapping: bool = False

    @model_validator(mode="before")
    @classmethod
    def _presets_belong_to_grants(cls, data: Any) -> Any:  # REQ-2074
        if isinstance(data, dict) and "column_presets" in data:
            raise ValueError(
                f"table {data.get('table_name') or data.get('table')!r}: 'column_presets' is "
                "replaced by the 'presets' of a write restriction"
            )
        return data

    @model_validator(mode="after")
    def _one_grant_per_role_and_operation(self) -> "Table":  # REQ-2074
        seen: set[tuple[str, str]] = set()
        columns = {c.name for c in self.columns}
        for grant in self.write_grants:
            key = (grant.role, grant.operation)
            if key in seen:
                raise ValueError(
                    f"table {self.table_name!r}: two {grant.operation} grants for role {grant.role!r}"
                )
            seen.add(key)
            unknown = (
                sorted(({*grant.columns} | {p.column for p in grant.presets}) - columns)
                if columns and "*" not in columns
                else []
            )
            if unknown:
                raise ValueError(
                    f"table {self.table_name!r}: the {grant.operation} grant for {grant.role!r} "
                    f"names columns the table does not have: {unknown}"
                )
        return self

    @property
    def is_bitemporal(self) -> bool:
        """REQ-2109: the table or view declares its business key, valid time and recorded time."""
        return bool(self.business_key)

    @model_validator(mode="after")
    def _bitemporal_declares_all_three(self) -> "Table":
        """REQ-2109: business_key, valid_time and recorded_time are declared together or not at
        all, each naming a column the table has (where its columns are known); a view declaring
        them is materialized. Its read columns are added where it is declared or saved
        (mv.bitemporal.with_read_columns)."""
        declared = {
            "business_key": bool(self.business_key),
            "valid_time": bool(self.valid_time),
            "recorded_time": bool(self.recorded_time),
        }
        if not any(declared.values()):
            return self
        missing = [name for name, given in declared.items() if not given]
        if missing:
            raise ValueError(
                f"table {self.table_name!r}: business_key, valid_time and recorded_time are "
                f"declared together; missing {', '.join(missing)}"
            )
        names = {c.name for c in self.columns}
        if names and "*" not in names:
            named = [*self.business_key, self.valid_time, self.recorded_time]
            unknown = [c for c in named if c not in names]
            if unknown:
                raise ValueError(
                    f"table {self.table_name!r}: business_key, valid_time and recorded_time name "
                    f"columns the table does not have: {unknown}"
                )
        if (self.view_sql is not None or self.view_metrics is not None) and not self.materialize:
            raise ValueError(
                f"view {self.table_name!r}: a view declaring business_key, valid_time and "
                "recorded_time is materialized (materialize: true)"
            )
        return self

    @model_validator(mode="after")
    def _landing_time_names_a_column(self) -> "Table":
        """REQ-813 (amended 2026-10-21): a live Kafka table's landing-time column is one of its
        columns (where its columns are known), a timestamp."""
        kafka = self.live.kafka if self.live is not None else None
        column = kafka.landing_time_column if kafka is not None else None
        if column is None:
            return self
        declared = {c.name: c for c in self.columns}
        if not declared or "*" in declared:
            return self
        if column not in declared:
            raise ValueError(
                f"table {self.table_name!r}: its landing-time column {column!r} is not one of "
                "its columns"
            )
        data_type = declared[column].data_type
        if data_type is None or not data_type.lower().startswith("timestamp"):
            raise ValueError(
                f"table {self.table_name!r}: its landing-time column {column!r} is "
                f"{data_type or 'untyped'}, not a timestamp"
            )
        return self

    @model_validator(mode="after")
    def _validate_view_definition_forms(self) -> "Table":
        # REQ-1318: exactly one definition form per view — view_sql (free-hand) or
        # view_metrics (declarative). Both set is rejected at parse.
        if self.view_sql is not None and self.view_metrics is not None:
            raise ValueError(
                f"table {self.table_name!r}: view_sql and view_metrics are mutually "
                "exclusive — a view has exactly one definition form"
            )
        if self.view_sql is not None:  # REQ-266
            from provisa.core.domain_policy import refuse_reserved_names_in

            refuse_reserved_names_in(self.view_sql, "View SQL")
        if self.golden_record is not None and not (self.view_sql and self.materialize):
            raise ValueError(
                f"table {self.table_name!r}: golden_record states a materialized view made from an "
                "entity; declare its view_sql and materialize: true"
            )
        if self.modeling_role not in (None, "fact", "dimension"):
            raise ValueError(
                f"table {self.table_name!r}: modeling_role must be 'fact' or "
                f"'dimension', got {self.modeling_role!r}"
            )
        return self

    @model_validator(mode="after")
    def _validate_arguments(self) -> "Table":
        # REQ-2061: an argument is fixed or a parameter of the table, never both.
        both = sorted(
            name
            for name in self.arguments
            if any(c.native_filter_type and c.name == f"_nf_{name}" for c in self.columns)
        )
        if both:
            raise ValueError(
                f"table {self.table_name!r}: argument(s) {', '.join(both)} are fixed and also "
                f"parameters of the table (_nf_ columns); a fixed argument is no parameter"
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def _pending_profile_result_name(cls, data: Any, info: ValidationInfo) -> Any:
        """REQ-2052: a result table named by ``profile_of`` and ``kind`` has no table name yet;
        it takes the pending one, ``<member>_profile_<kind>``, until the seed resolves it."""
        if not isinstance(data, dict) or data.get("profile_of") is None:
            return data
        kind = data.get("kind", data.get("profile_kind"))
        if kind is None:
            raise ValueError(f"table profile_of {data['profile_of']!r} names no kind")
        held = data.get("table", data.get("table_name"))
        if held is not None:
            if (info.context or {}).get(STORED_MODEL):
                return data  # REQ-2222: the store's model names it by its member and its stored id
            raise ValueError(
                f"table profile_of {data['profile_of']!r}: its name is resolved from its member; "
                "it names no table"
            )
        return {**data, "table": pending_profile_result_name(data["profile_of"], kind)}

    @model_validator(mode="after")
    def _validate_landing_filter(self) -> "Table":
        if self.landing_filter is not None:  # REQ-2062
            from provisa.core.landing_filter import check

            check(
                self.table_name,
                self.landing_filter,
                [c.name for c in self.columns if not c.native_filter_type],
            )
        return self

    @model_validator(mode="after")
    def _validate_computed_columns(self) -> "Table":  # REQ-2378
        if self.computed_columns:
            from provisa.core.computed_columns import check

            check(
                self.table_name,
                [(c.name, c.expression) for c in self.computed_columns],
                [c.name for c in self.columns if not c.native_filter_type],
            )
        return self

    @model_validator(mode="after")
    def _validate_root_fields(self) -> "Table":  # REQ-194, REQ-627
        from provisa.compiler.naming import CUSTOM_ROOT_FIELDS

        unknown = sorted(set(self.root_fields) - set(CUSTOM_ROOT_FIELDS))
        if unknown:
            raise ValueError(
                f"table {self.table_name!r}: root_fields names {unknown}; a table keeps a custom "
                f"name for {', '.join(CUSTOM_ROOT_FIELDS)} (its select is its alias)"
            )
        return self

    @model_validator(mode="after")
    def _validate_log(self) -> "Table":  # REQ-2451
        if self.log is not None:
            why = table_log_problem(self.log, [c.name for c in self.columns])
            if why is not None:
                raise ValueError(f"table {self.table_name!r}: {why}")
        return self

    @model_validator(mode="after")
    def _validate_role_ttl(self) -> "Table":
        # REQ-1907: a TTL is a non-negative number of seconds. Role existence is checked where the
        # role set is known (config_loader._validate_role_ttl, the admin mutation).
        for role, ttl in self.role_ttl.items():
            if ttl < 0:
                raise ValueError(
                    f"table {self.table_name!r}: role_ttl for role {role!r} must be >= 0, got {ttl}"
                )
        return self

    @model_validator(mode="after")
    def _validate_replicate(self) -> "Table":  # REQ-826
        from provisa.core.replicate import check_replicate, contradiction

        check_replicate(self.replicate)
        # The table's own two values; a value it inherits is judged with its source at config
        # load (config_loader._validate_replicate) and at save.
        refused = contradiction(self.replicate, bool(self.load_protected))
        if refused is not None:
            raise ValueError(f"table {self.table_name!r}: {refused}")
        return self

    @model_validator(mode="after")
    def _validate_cache_ttl(self) -> "Table":  # REQ-2031
        from provisa.core.cache_ttl import cache_ttl_refusal

        refused = cache_ttl_refusal(self.cache_ttl)
        if refused is not None:
            raise ValueError(f"table {self.table_name!r}: {refused}")
        return self

    @model_validator(mode="after")
    def _validate_delta(self) -> "Table":  # REQ-874
        # The table's own shape checks (its source is not visible here — the cross-table rules,
        # replicate and the probe/delta exclusivity, live in config_loader._validate_delta).
        if self.delta is None:
            return self
        d = self.delta
        if d.apply not in ("upsert", "append"):
            raise ValueError(f"table {self.table_name!r}: delta.apply must be upsert or append")
        if d.deletes not in ("none", "tombstone"):
            raise ValueError(f"table {self.table_name!r}: delta.deletes must be none or tombstone")
        if d.deletes == "tombstone" and not d.tombstone_column:
            raise ValueError(
                f"table {self.table_name!r}: delta.deletes=tombstone needs a tombstone_column"
            )
        if d.apply == "upsert" and not any(c.is_primary_key for c in self.columns):
            raise ValueError(
                f"table {self.table_name!r}: delta.apply=upsert needs an is_primary_key column "
                "to key the delete+insert on"
            )
        if not self.watermark_column:
            raise ValueError(
                f"table {self.table_name!r}: delta needs watermark_column (the cursor field)"
            )
        if d.query is not None and ("$wm" not in d.query or "{{fields}}" not in d.query):
            raise ValueError(
                f"table {self.table_name!r}: delta.query must carry both $wm and {{{{fields}}}} "
                "placeholders"
            )
        if d.rebuild_every is not None and d.rebuild_every <= 0:
            raise ValueError(
                f"table {self.table_name!r}: delta.rebuild_every must be positive seconds"
            )
        return self

    @model_validator(mode="after")
    def _validate_row_materialize(self) -> "Table":
        if (problem := self.row_materialize_problem()) is not None:
            raise ValueError(problem)
        return self

    def row_materialize_problem(self) -> str | None:
        """Why this table may not be row-materialized by its own fields, or None (REQ-1865)."""
        # REQ-1865: row_materialize requires a declared, trusted primary key (constraint 5) — a
        # declared PK is never runtime-verified for uniqueness, same trust level as data_type.
        if not self.row_materialize:
            return None
        if not any(c.is_primary_key for c in self.columns):
            return (
                f"table {self.table_name!r}: row_materialize requires at least one "
                "is_primary_key column"
            )
        if self.materialize:
            return (
                f"table {self.table_name!r}: row_materialize and materialize (view_sql CTAS) "
                "are mutually exclusive — a table is either whole-table-materialized or "
                "row-materialized, never both"
            )
        # The cache_ttl-resolution check (table's own OR inherited from its source) cannot live
        # here — Table's own validator does not see Source. That check is enforced where table
        # registration already combines table.cache_ttl or source.cache_ttl:
        # provisa/core/config_loader.py's _validate_row_materialize, and
        # provisa/federation/residency.py's resolve_landing_args callers.
        return None


class HotTablesConfig(BaseModel):  # REQ-544
    auto_threshold: int = 1_000  # max rows for auto-detection
    refresh_interval: int = 300  # seconds between refreshes
    max_rows: int | None = None  # REQ-230: own ceiling; None = fall back to auto_threshold
    max_bytes: int = 10 * 1024 * 1024  # REQ-230: serialized-blob ceiling (10 MB)


class ReplicationConfig(BaseModel):  # REQ-826
    """When a table left at Default (or set to Hot-N) is replicated because it is busy."""

    # The Default threshold: governed statements per ``hot_interval`` that read the table. A
    # table set to Hot-N uses its own N. It goes back to live below half its threshold.
    hot_threshold: int = 100
    hot_interval: int = (
        60  # seconds: the window the count is taken over, and how often it is judged
    )
    hot_max_rows: int = 10_000_000  # a table larger than this is not replicated for being busy


class RowMaterializeConfig(BaseModel):  # REQ-1865
    """Operator-set tuning knobs for the row-level, query-driven materializer (design doc section
    6c): cold-row reap cadence/grace/batch, and the CDC-triggered background-refresh drain cadence.
    None of these is auto-derived from any assumption about a deployment's source characteristics
    (key-space size, churn rate, storage headroom) — sizing them for a specific deployment's real
    load is the operator's problem, the same posture as ``cache_ttl`` itself. These are ordinary
    static config defaults (like every other *_interval field in this module), not "smart" values."""

    refresh_tick_seconds: int = 5  # cadence for draining pending row_refresh events
    reap_interval_seconds: int = 300  # cadence for the cold-row reaper sweep
    reap_grace_period: float = 3600.0  # seconds past _row_expires_at before a row is reaped
    reap_batch_size: int = 1000  # rows deleted per reaper batch


class MaterializedViewsConfig(BaseModel):  # REQ-543
    # REQ-199: default TTL / refresh interval (seconds) for materialized views that do not
    # specify their own. Materialization is opt-in (per-table/relationship materialize flag);
    # there is no cost-based auto-materialization.
    default_ttl: int = 300


class Relationship(BaseModel):  # REQ-019, REQ-020, REQ-158, REQ-159, REQ-399, REQ-400
    id: str
    source_table_id: str
    target_table_id: str = ""  # empty for computed (function-target) relationships
    source_column: str
    target_column: str = ""  # empty for computed relationships
    cardinality: Cardinality
    materialize: bool = False  # auto-create MV for cross-source joins
    refresh_interval: int = 300  # MV refresh interval in seconds
    target_function_name: str | None = None  # computed relationship: DB function name
    function_arg: str | None = None  # which function arg receives source_column value
    alias: str | None = (
        None  # human-readable relationship type (e.g. WORKS_FOR); unique per source table
    )
    graphql_alias: str | None = (
        None  # persisted GraphQL field name override (computed from target+cardinality when absent)
    )
    disable_cypher: bool = False  # when True, exclude this relationship from Cypher graph edges
    hide_target_meta: bool = False  # REQ-1132: when True, suppress the TARGET's metadata from DEFAULT-tier meta discovery
    # REQ-2141: the rows this edge joins are the same entity -- two tables one class term grounds,
    # joined one-to-one on a key of each (repositories/identity.py).
    same_entity: bool = False
    # REQ-2371: what the edge means. None: not stated, so a new relationship is given the suggested
    # kind (repositories/relationship_kind.py) and a stored one keeps the kind it has.
    # relation_kind_confirmed: a steward stated it; a suggestion or a discovery default is not.
    relation_kind: RelationKind | None = None
    relation_kind_confirmed: bool = False
    # REQ-2281: generated from a grounding of an entity's term (provisa.entities.relationships),
    # never registered: the grounding is its approval, and removing it retires it.
    generated: bool = False
    # REQ-1586: junction-backed edge. When via_table is set the join traverses that associative
    # table (source_column = via.via_source_column, via.via_target_column = target_column) and the
    # junction's remaining columns become the relationship's attributes. via_type_column/value
    # discriminate a junction carrying several relationship types. Each end is a comma-separated
    # ordered column list, so a composite key is mapped by listing its columns in order and
    # pairing them positionally against source_column/target_column.
    via_table: str = ""  # registered table name of the junction; empty = FK/PK-backed edge
    via_source_column: str = ""
    via_target_column: str = ""
    via_type_column: str | None = None
    via_type_value: str | None = None
    # REQ-1586: which of the three nominations names this edge's Cypher type — the discriminator
    # value ("column"), the junction table name ("table"), or cypher_alias ("fixed").
    via_label_source: str = ""
    source_json_key: str | None = (
        None  # when set, JOIN extracts this key from source column as JSON object
    )
    # REQ-2099: the target table's parameters this edge feeds, {parameter: source column}. A
    # statement joining the target over this edge calls it once per distinct set of the source's
    # values, read as the statement's role reads them.
    parameters: dict[str, str] = Field(default_factory=dict)
    # REQ-020: version, and re-review flag. Its owners are people holding relationship_owner
    # entitlement rows naming it (REQ-2219); the configuration carries no owner.
    version: int = 1  # bumped on every upsert and on re-review flagging
    needs_review: bool = False  # set when a join-field schema change may have stale-d the join

    @model_validator(mode="before")
    @classmethod
    def _no_owner(cls, data: Any) -> Any:
        # REQ-2219 (amended 2026-11-23): a relationship's owners are people, each holding a
        # relationship_owner entitlement row naming it; a config that still names one is refused
        # rather than read past.
        if isinstance(data, dict) and "owner" in data:
            raise ValueError(
                f"relationship {data.get('id')!r}: owner is no longer a setting -- a "
                "relationship's owners are people, named in its Owner field, each holding a "
                "relationship_owner entitlement row naming it. Remove the key."
            )
        return data

    @model_validator(mode="after")
    def _confirmed_kind_stated(self) -> "Relationship":
        # REQ-2371: a steward confirms a kind; there is none to confirm when none is stated.
        if self.relation_kind_confirmed and self.relation_kind is None:
            raise ValueError(
                f"relationship {self.id!r}: relation_kind_confirmed needs a relation_kind"
            )
        # REQ-2371 (amended 2026-12-03): a one-to-one has no one side to be the parent.
        if hierarchy_refused(self.relation_kind, self.cardinality):
            raise HierarchyRefused(self.id)
        return self

    @property
    def kind(self) -> str:
        """REQ-1586: how this edge is backed — 'junction' (via an associative table) or
        'direct' (an FK/PK column pair). Derived, so it can never disagree with via_table."""
        return "junction" if self.via_table else "direct"


class LlmLimit(BaseModel):  # REQ-1174
    """An LLM spend limit: an amount of tokens, or of USD at ``polly.model_prices`` (REQ-2012)."""

    amount: float = Field(gt=0)
    unit: Literal["tokens", "usd"]


class RoleRateLimit(BaseModel):
    """Per-role rate limits (REQ-369) and query limits (REQ-1174). None = unlimited for that
    dimension.

    ``requests_per_second`` throttles REQUEST VOLUME; the query limits cap a SINGLE statement,
    which a rate limit cannot (one huge statement does more harm than many small ones).
    ``max_query_complexity`` caps the statement's complexity score, measured on the semantic
    statement before it is governed, so it holds on every surface
    (provisa.compiler.complexity); the org's ``limits.max_query_complexity`` is the ceiling a
    role may tighten. ``max_query_time_ms`` caps execution wall-time per request for the role."""

    # REQ-369, REQ-2404: counted by the adapter's count, which takes 1 to 2**32 - 1 requests a
    # second; a value outside that is refused here, by name, when the role is loaded.
    requests_per_second: int | None = Field(default=None, ge=1, le=2**32 - 1)
    max_sse_subscriptions: int | None = None
    max_flight_streams: int | None = None
    max_query_complexity: int | None = None
    max_query_time_ms: int | None = None
    # REQ-1174 (amended 2026-10-27): the most one Polly turn or LLM service call may use, and the
    # rolling windows (hour, day, week, month) the role's LLM spend is held to
    # (security.llm_budget). None / absent: no limit.
    llm_call_cap: LlmLimit | None = None
    llm_windows: dict[Literal["hour", "day", "week", "month"], LlmLimit] = Field(
        default_factory=dict
    )


def required_description(kind: str, owner: str, value: str) -> str:  # REQ-2080, REQ-2081
    """A role's or a row rule's description, which access reviews read: never empty."""
    text = value.strip()
    if not text:
        raise ValueError(f"{kind} {owner} needs a description of what it is for")
    return text


class Role(BaseModel):  # REQ-003, REQ-005, REQ-042, REQ-059, REQ-060, REQ-369
    id: str
    # REQ-2080: what the role is for, in words an access review reads. Required: a role nobody can
    # explain is one nobody can review.
    description: str
    capabilities: list[str]
    domain_access: list[str]
    rate_limit: RoleRateLimit | None = None  # REQ-369
    # REQ-2155: the roles this one inherits from, in order; what it holds is what it is given
    # intersected with the union of what they hold (security.inheritance.effective_rights).
    parents: list[str] = Field(default_factory=list)
    relationship_guard: bool = (
        True  # when False (+ SQL opt-out), V002 join approval check is skipped
    )
    max_rows: int | None = None  # REQ-005: per-role result-size ceiling (LIMIT injected by Stage 2)
    # A Provisa-held grant of this role unused for this many days is removed (auth.role_grants).
    inactivity_days: int | None = Field(default=None, ge=1)
    # REQ-1921: with the data_residency right, the region values its grant covers — the org's
    # region ids and "no_region" (security/residency.NO_REGION).
    residency_values: list[str] = Field(default_factory=list)
    # REQ-1682: the role's constant session values, by name -- what
    # current_setting('provisa.<name>') reads when the request binds nothing of that name. A child
    # takes its ancestors' under its own (nearest wins).
    session_vars: dict[str, str] = Field(default_factory=dict)
    # REQ-2219: what a holder gets with no list. Left out, a save writes it from domain_access
    # when domain_access changed, and keeps what is stored when it did not.
    default_entitlements: dict[str, list[str]] | None = None

    @field_validator("description")
    @classmethod
    def _described(cls, value: str, info) -> str:  # REQ-2080
        return required_description("Role", repr(info.data.get("id")), value)

    @model_validator(mode="after")
    def _public_is_read_only(self) -> "Role":  # REQ-1058
        from provisa.security.rights import public_read_only_refusal

        refused = public_read_only_refusal(self.id, self.capabilities)
        if refused is not None:
            raise ValueError(refused)
        return self

    @field_validator("session_vars")
    @classmethod
    def _session_vars_named(cls, value: dict[str, str]) -> dict[str, str]:  # REQ-1682
        from provisa.auth.attributes import normalize_name, session_constant_problem

        out: dict[str, str] = {}
        for name, val in value.items():
            problem = session_constant_problem(name)
            if problem is not None:
                raise ValueError(problem[1])
            normalized = normalize_name(name)
            if normalized in out:
                raise ValueError(f"Session value '{normalized}' is named twice")
            out[normalized] = val
        return out


def flatten_roles(roles: list[Role]) -> list[Role]:  # REQ-003, REQ-005, REQ-042, REQ-2155
    """Flatten the inherited role hierarchy: each role with what it holds, its rights intersected
    with the union of its parents', and each property (max_rows, session values) set by the
    nearest ancestor that declares it -- the one resolution the runtime build applies
    (security.inheritance.flatten_role_dicts). Refuses an inheritance cycle by name (REQ-1677).
    """
    from provisa.security.inheritance import flatten_role_dicts

    return [Role(**r) for r in flatten_role_dicts([r.model_dump() for r in roles])]


class DerivedRole(BaseModel):  # REQ-2057, REQ-2078, REQ-2080
    """An attribute that becomes a rightless parent role, with a sub-role per value it is seen with."""

    attribute: str
    description: str

    @field_validator("attribute")
    @classmethod
    def _named(cls, value: str) -> str:
        from provisa.auth.attributes import attribute_name_problem, normalize_name

        problem = attribute_name_problem(value)
        if problem is not None:
            raise ValueError(problem[1])
        return normalize_name(value)

    @field_validator("description")
    @classmethod
    def _described(cls, value: str, info) -> str:  # REQ-2080
        return required_description("Derived role", repr(info.data.get("attribute")), value)


class RLSRule(BaseModel):  # REQ-041, REQ-402, REQ-1679
    table_id: str | None = None
    domain_id: str | None = None
    action_name: str | None = None  # REQ-1679: a tracked function/webhook, by name
    # REQ-1384: a user tag, by its base id — the rule applies to every table carrying the tag,
    # AND-ed with the table's own (or its domain's) rule.
    tag_id: str | None = None
    # REQ-2094: reason, bases and review_on given (the description is its purpose); who decided it,
    # when and on what evidence set by the server. None: a save that does not restate it keeps it.
    why: dict[str, Any] | None = None
    role_id: str
    filter: str
    # REQ-2081: what the rule is for, as an access review reads it. Required, as a role's is.
    description: str
    # REQ-2188: the rights this one predicate narrows: R reading a row, U updating it, D deleting
    # it. A rule only narrows: the role's R or RW on the model is the ceiling, and U or D on a role
    # with only R does nothing. Each right is in at most one rule of a role on a target.
    rights: list[str] = Field(default_factory=lambda: ["R"])
    # The stored rule a save replaces. None: the rule of this target and role holding exactly
    # these rights, or a new one.
    id: int | None = None

    @field_validator("filter")
    @classmethod
    def _names_nothing_of_provisas(cls, value: str) -> str:  # REQ-266
        return row_predicate_refused(value, "Row rule")

    @field_validator("rights", mode="before")
    @classmethod
    def _rights(cls, value: Any) -> list[str]:  # REQ-2188
        held = list(value)
        unknown = [r for r in held if r not in ("R", "U", "D")]
        if unknown or not held:
            raise ValueError(f"A row rule's rights are some of R, U and D, not {value!r}")
        return [r for r in ("R", "U", "D") if r in held]

    @model_validator(mode="after")
    def _action_rule_reads(self) -> "RLSRule":  # REQ-2188
        if self.action_name and self.rights != ["R"]:
            raise ValueError(
                f"The row rule for {self.role_id!r} on action {self.action_name!r} has rights "
                f"{self.rights!r}: an action's rows are read, so it takes only R"
            )
        return self

    @field_validator("description")
    @classmethod
    def _described(cls, value: str, info) -> str:  # REQ-2081
        target = next(
            (
                info.data[k]
                for k in ("table_id", "domain_id", "action_name", "tag_id")
                if info.data.get(k)
            ),
            None,
        )
        return required_description(
            "The row rule", f"for {info.data.get('role_id')!r} on {target!r}", value
        )


class EventTrigger(BaseModel):  # REQ-565
    """Database event trigger: PG LISTEN/NOTIFY → webhook POST."""

    table_id: str  # table name or schema.table
    operations: list[str] = Field(default_factory=lambda: ["insert", "update", "delete"])
    webhook_url: str
    retry_max: int = 3  # max retry attempts
    retry_delay: float = 1.0  # base delay in seconds (exponential backoff)
    enabled: bool = True


class DatasetColumn(BaseModel):  # REQ-1159
    """One declared column of a dataset argument's contract: an IR-typed field.

    ``type`` is a canonical IR type name (provisa.core.ir_types) — the ONE vocabulary the platform
    speaks, matching the ``data_type`` a real relation column already carries. GraphQL/SQL type
    spellings are edge projections, never stored here."""

    name: str
    type: str  # canonical IR type name (provisa.core.ir_types)
    # REQ-1679: per-column governance of the action's response, the shape a table column carries.
    # None = no grant list declared = visible (the contract is the action's public shape).
    visible_to: list[str] | None = None
    masks: list[MaskEntry] = Field(default_factory=list)  # REQ-2059, as a table column's
    # REQ-1159 (amended 2026-11-25): an output column carries a table column's naming too, the SQL
    # alias consumers query it by and its description.
    alias: str | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _not_one_of_provisas_own_names(self) -> "DatasetColumn":  # REQ-266
        from provisa.core.domain_policy import refuse_reserved_column

        refuse_reserved_column(self.name, self.alias)
        return self


def queried_name(column: dict) -> str:
    """The name consumers see and query a command's result column by (REQ-1159, amended
    2026-11-25): its SQL alias, as a table column's alias is the name it is read by, else the name
    its service returns it under. Every surface that names a command's result columns asks this."""
    return column.get("alias") or column["name"]


class FunctionArgument(BaseModel):
    """Argument definition for a tracked DB function."""

    name: str
    type: str  # IR type name (provisa.core.ir_types) for a scalar arg; GraphQL/SQL are projections
    # REQ-885: relation-argument kind for Provisa-hosted functions.
    #   column_value = scalar, passed row-wise (default; existing behaviour)
    #   table_ref    = lazy reference (relation name/metadata passed, not materialized)
    #   result_set   = eager, referenced relation materialized to an Arrow buffer
    arg_kind: str = "column_value"
    # REQ-1159: for a dataset arg (table_ref/result_set), the declared column contract of the input
    # relation — an ordered list of IR-typed columns, validated on the way in (fail-loud). None for
    # a column_value scalar. This is the per-DATASET contract; the output dataset's contract is
    # Function.return_schema. The dataset is what carries the contract, not the command.
    columns: list[DatasetColumn] | None = None
    # REQ-2168: the value a call that omits the argument passes. Declared or not, as written:
    # an argument that declares none is required (``default`` absent from the stored argument);
    # ``default: null`` is a declared default of null.
    default: Any = None

    @model_validator(mode="after")
    def _default_fits_the_type(self) -> "FunctionArgument":  # REQ-2168
        if "default" in self.model_fields_set:
            from provisa.core.argument_defaults import check_default

            check_default(self.name, self.type, self.default)
        return self

    def stored(self) -> dict:
        """The argument as stored: ``default`` only when it declares one."""
        return self.model_dump(exclude=None if "default" in self.model_fields_set else {"default"})


class InlineType(BaseModel):
    """Inline return type field for webhooks (no registered table)."""

    name: str
    type: str  # GraphQL scalar type name
    # REQ-1679: per-column governance of the webhook's response — see DatasetColumn.
    visible_to: list[str] | None = None
    masks: list[MaskEntry] = Field(default_factory=list)  # REQ-2059, as a table column's


class ResultTemplate(BaseModel):  # REQ-2466
    """The page a command's result is shown in: one HTML file, by its name and its text, and the
    output columns it needs. The text is held here, as a skill's files are held in an agent's
    definition, so that it is versioned, exported and promoted with the command."""

    name: str
    html: str
    columns: list[str]

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _one_html_file(self) -> "ResultTemplate":
        if not self.name.lower().endswith((".html", ".htm")) or "/" in self.name:
            raise ValueError(f"a template is one HTML file, named as one; {self.name!r} is not")
        if not self.html.strip():
            raise ValueError(f"the template {self.name!r} is empty")
        if any(not c.strip() for c in self.columns):
            raise ValueError(f"the template {self.name!r} names a column with no name")
        return self


class CommandBinding(BaseModel):  # REQ-2168
    """A command's name in one language: renamed by ``name``, or left out by ``exclude``. A
    language a command declares nothing for offers it under its generated name."""

    name: str | None = None
    exclude: bool = False
    # REQ-2466: the template its result is shown in, on the MCP binding alone.
    template: ResultTemplate | None = None

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _a_name_or_left_out(self) -> "CommandBinding":
        if self.exclude and self.template is not None:
            raise ValueError(
                f"a command binding either has a template ({self.template.name!r}) or excludes "
                "the command, not both"
            )
        if self.exclude and self.name is not None:
            raise ValueError(
                f"a command binding either names the command ({self.name!r}) or excludes it, "
                "not both"
            )
        if self.name is not None and not self.name.strip():
            raise ValueError("a command binding's name is empty")
        return self


class Function(BaseModel):  # REQ-205, REQ-206, REQ-207, REQ-208
    """Tracked DB function exposed as a GraphQL query or mutation."""

    @model_validator(mode="before")
    @classmethod
    def _no_product_id(cls, data: Any) -> Any:  # REQ-1634
        return _refuse_member_product_id(data, "command")

    name: str  # exposed field name
    source_id: str
    schema_name: str = Field(
        validation_alias=AliasChoices("schema", "schema_name"),
        serialization_alias="schema",
        default="public",
    )
    function_name: str
    returns: str  # registered table id (source_id.schema.table)
    arguments: list[FunctionArgument] = Field(default_factory=list)
    # The one list of roles the command is assigned to; empty assigns it to every role. A role
    # calls it when it holds command_execution, is assigned and reaches its domain, whether the
    # command writes or not (security/mutation_authz.admit_command).
    visible_to: list[str] = Field(default_factory=list)
    domain_id: str = ""
    description: str | None = None
    kind: str = "mutation"  # "mutation" or "query"
    # REQ-885: implementation-kind dimension. Addressing (name/function_name) is decoupled
    # from binding (transport + location, swappable). ``source_procedure`` is the existing
    # REQ-205–208 path; the others are Provisa-hosted / external implementations.
    #   source_procedure | source_operation | source_query | script | http | grpc | python
    # source_operation (REQ-1924): a write operation of a remote source (OpenAPI, GraphQL, gRPC),
    # named by source_id and function_name and passed through as is.
    # source_query (REQ-1988): a query command running its source's native query -- a MongoDB
    # pipeline, its binding {"inputCollection", "pipeline"} -- with the call's typed arguments;
    # on a relational source, native SQL in the source's dialect, its binding {"sql"}, one
    # statement or several run in one transaction (executor/native_sql_command).
    # statement (REQ-2001): a Provisa SQL statement, its binding {"sql"}, an argument written
    # {{name}}; run through the one pipeline as the caller's role (executor/statement_command).
    impl_kind: str = "source_procedure"
    # Per-kind transport+location. Never a fallback: dispatch fails loud when a hosted kind
    # is registered without the binding keys its transport requires (REQ-885).
    #   script: {"argv": [...]}   http: {"url", "method"?}   grpc: {"target", "method"}
    #   python: {"callable": "module:attr"}   source_procedure: {} (uses source_id/function_name),
    #   or for a stored procedure, not a function, {"procedure": [{"name", "mode", "type"}]}: its
    #   parameters (REQ-205, core/procedure)
    binding: dict = Field(default_factory=dict)
    # REQ-885 identity model: True ⇒ admin/DEFINER, output-governed; False ⇒ user/INVOKER,
    # input-governed. Selects the identity context stamped into the invocation trace (REQ-886).
    materialize: bool = False
    # REQ-885: JSON-Schema of a custom (set-returning) return shape when `returns` is not a
    # registered "schema.table". Drives the generated GraphQL return type for hosted functions —
    # the edge PROJECTION of the output contract, not the canonical contract (REQ-1159).
    return_schema: dict | None = None
    # REQ-1159: the canonical IR-typed output dataset contract — the ONE output relation the command
    # returns, symmetric with each input dataset arg's `columns`. Validated on the way out (fail-loud).
    # This is the source of truth; return_schema is its GraphQL projection. None ⇒ output unvalidated.
    output_columns: list[DatasetColumn] | None = None
    # REQ-1924: each call is put to the deployment's approval hook (REQ-203) before it runs, and
    # runs only when the hook approves it. With no hook configured the call is refused.
    requires_approval: bool = False
    # REQ-1924, REQ-871: the registered table of the same source this command writes, as
    # "schema.table", where it is known. After a call, what is held of that table's rows stops
    # being served, as after any write to it.
    writes_table: str | None = None
    # REQ-1008: a built-in that acts only on the caller's own state (its graph session), reading
    # and changing nothing of any domain: admitted to every role it is granted to, with no reach
    # into meta (security/mutation_authz.command_reachable). Only a built-in declares it.
    caller_scoped: bool = False
    # REQ-2168: the command's name per language (sql, cypher, graphql, rest, mcp, sparql). A
    # language left out offers it under its generated name; SQL cannot be excluded.
    language_bindings: dict[str, CommandBinding] = Field(default_factory=dict)
    # REQ-1986: for a source operation that returns rows, the type of one row as the source's
    # own schema names it (an OpenAPI component, a GraphQL type, a gRPC message); None where the
    # source names none. Two operations of a source return the same type when this is equal.
    source_type: str | None = None
    # REQ-1986: whether this function is also exposed as a parameterized table, derived from it
    # and never registered on its own. None for a function with no table form (anything but a
    # source operation that reads rows and requires a parameter).
    exposed_as_table: bool | None = None
    # REQ-2478: what its author declares of it, for its callers to read.
    hints: CommandHints = Field(default_factory=CommandHints)
    # REQ-858: declared by a command that answers whether a table is fresh; None for any other.
    freshness_contract: FreshnessContract | None = None

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="after")
    def _command_bindings_name_known_languages(self) -> "Function":  # REQ-2168
        from provisa.core.command_bindings import check_declared

        check_declared(self.name, {k: v.model_dump() for k, v in self.language_bindings.items()})
        return self

    @model_validator(mode="after")
    def _void_names_no_return(self) -> "Function":  # REQ-2001
        """A command declaring no outputs (``output_columns: []``) is VOID: it names no return."""
        from provisa.core.void_command import check

        check(self.name, self.output_columns, self.returns, self.return_schema)
        return self

    @model_validator(mode="after")
    def _agent_is_defined_as_one(self) -> "Function":  # REQ-2478
        if self.impl_kind == "agent":
            raise ValueError(
                f"command {self.name!r}: an agent is a command of its own type, defined under agents"
            )
        return self

    @model_validator(mode="after")
    def _builtin_names_a_builtin(self) -> "Function":  # REQ-2168
        if self.impl_kind == "builtin":
            from provisa.core.builtin_commands import check

            check(self.name, self.binding)
        return self

    @model_validator(mode="after")
    def _procedure_is_a_mutation(self) -> "Function":  # REQ-205
        if self.impl_kind == "source_procedure":
            from provisa.core.procedure import check

            check(self.name, self.binding, self.kind, [a.name for a in self.arguments])
        return self

    @model_validator(mode="after")
    def _caller_scoped_is_a_builtin(self) -> "Function":  # REQ-1008
        """Only a command Provisa ships may be caller-scoped: what it touches is its own code's."""
        if self.caller_scoped and self.impl_kind != "builtin":
            raise ValueError(f"command {self.name!r}: only a builtin command is caller_scoped")
        return self

    @model_validator(mode="after")
    def _sql_expression_is_a_query_template(self) -> "Function":  # REQ-2168
        """A function declared as a SQL expression is a query, its binding one PostgreSQL-dialect
        expression naming each of its arguments as {name} and nothing else."""
        if self.impl_kind != "sql_expression":
            return self
        if self.kind != "query":
            raise ValueError(f"function {self.name!r}: a sql_expression function is a query")
        from provisa.core.sql_expression import parse_template

        parse_template(self.name, self.binding, [a.name for a in self.arguments])
        return self

    @model_validator(mode="after")
    def _source_query_is_a_reading_native_query(self) -> "Function":  # REQ-1988
        """A source_query command is a query, and its binding is a native query that names only
        its arguments, uses each, and only reads. One whose binding holds native SQL for a
        relational source (amended 2026-11-13) reads or writes, as it declares; its text is
        checked against its source's dialect where the source is known (ProvisaConfig, the admin
        API)."""
        if self.impl_kind != "source_query":
            return self
        from provisa.core.native_sql import BINDING_KEY, native_sql_text

        if BINDING_KEY in self.binding:
            native_sql_text(self.name, self.binding)
            return self
        if self.kind != "query":
            raise ValueError(f"command {self.name!r}: a source_query command is a query")
        from provisa.mongodb.native_query import check_command

        check_command(self.name, self.binding, [a.stored() for a in self.arguments])
        return self

    @model_validator(mode="after")
    def _statement_is_the_declaration(self) -> "Function":  # REQ-2001
        """A statement command's kind and written table are what its statement declares: one
        declared beside it that contradicts the statement is refused naming both; one left
        undeclared is the statement's."""
        if self.impl_kind != "statement":
            return self
        from provisa.core.statement_declaration import check

        found = check(
            self.name,
            self.binding,
            [a.name for a in self.arguments],
            self.kind if "kind" in self.model_fields_set else None,
            self.writes_table,
        )
        self.kind = found.kind
        self.writes_table = found.writes
        return self

    @model_validator(mode="after")
    def _keeps_its_freshness_contract(self) -> "Function":  # REQ-858
        from provisa.core.freshness_contract import check

        check(self)
        return self

    @model_validator(mode="before")
    @classmethod
    def _one_role_list(cls, data: Any) -> Any:
        """A command carries one role list, ``visible_to``. A configuration still naming a second
        one fails here, by name, rather than being read as something it no longer is."""
        if isinstance(data, dict) and "writable_by" in data:
            raise ValueError(
                f"command {data.get('name')!r}: 'writable_by' is not a command key — a command "
                "is assigned to roles by 'visible_to' alone"
            )
        return data


class Webhook(BaseModel):  # REQ-209, REQ-210, REQ-211
    """External HTTP webhook exposed as a GraphQL query or mutation."""

    name: str  # exposed field name
    url: str
    method: str = "POST"
    timeout_ms: int = 5000
    returns: str | None = None  # registered table id, or None for inline type
    inline_return_type: list[InlineType] = Field(default_factory=list)
    arguments: list[FunctionArgument] = Field(default_factory=list)
    visible_to: list[str] = Field(default_factory=list)
    domain_id: str = ""
    description: str | None = None
    kind: str = "mutation"  # "mutation" or "query"
    # REQ-209, REQ-1924: each call is put to the deployment's approval hook (REQ-203) before the
    # webhook is called, and is made only when the hook approves it; with no hook configured the
    # call is refused. The same approval a command declares.
    requires_approval: bool = False
    # REQ-2478: what its author declares of it, for its callers to read.
    hints: CommandHints = Field(default_factory=CommandHints)
    # REQ-858: declared by a command that answers whether a table is fresh; None for any other.
    freshness_contract: FreshnessContract | None = None

    @model_validator(mode="after")
    def _keeps_its_freshness_contract(self) -> "Webhook":  # REQ-858
        from provisa.core.freshness_contract import check

        check(self)
        return self

    @model_validator(mode="before")
    @classmethod
    def _governance_names_approval(cls, data: Any) -> Any:
        """REQ-209 writes the setting as ``governance: requires_approval``. That spelling sets
        ``requires_approval``; any other ``governance`` value is refused by name rather than
        dropped, since a dropped one would leave the webhook callable without the approval its
        author asked for."""
        if isinstance(data, dict) and "governance" in data:
            data = dict(data)
            governance = data.pop("governance")
            if governance != "requires_approval":
                raise ValueError(
                    f"webhook {data.get('name')!r}: governance {governance!r} is not a webhook "
                    "setting; 'requires_approval' is (or requires_approval: true)"
                )
            data["requires_approval"] = True
        return data


#: What a trigger may fire on for a table (REQ-2054): a burst of changes to it, or the event
#: loop's ``error`` or ``quarantine`` event for it.
TRIGGER_EVENTS = ("change", "error", "quarantine")


def trigger_arguments(cron: str | None, on_event: str | None, args: dict) -> frozenset[str]:
    """The arguments a trigger gives the command it runs (REQ-2054): a schedule's are its declared
    ``args``; a change gives the table ("source_id.schema.table") and, where the change signal
    carries it, the landed batch (``changes``); an ``error`` or ``quarantine`` event gives the
    table, the event and its reason and error."""
    if cron is not None:
        return frozenset(args)
    if on_event == "change":
        return frozenset({"table", "changes"})
    return frozenset({"table", "event", "reason", "error"})


def trigger_refusal(
    trigger: "ScheduledTrigger",
    *,
    commands: dict[str, list[str]],
    tables: set[str],
    roles: set[str],
    agents: set[str],
) -> str | None:
    """Why ``trigger`` is refused at save, or None (REQ-2054): the table it is on is registered,
    the command it runs is registered and declares only arguments the trigger gives it, and the
    role it runs as exists, or the agent it starts does (REQ-2471). ``commands`` maps each registered command to its argument names;
    ``tables`` holds each registered table as "source_id.schema.table"."""
    if trigger.on_table is not None and trigger.on_table not in tables:
        return f"trigger {trigger.id!r}: it is on {trigger.on_table!r}, which is not registered"
    if trigger.agent is not None and trigger.agent not in agents:
        return f"trigger {trigger.id!r}: it starts {trigger.agent!r}, which is no agent"
    if trigger.command is None:
        return None
    if trigger.command not in commands:
        return f"trigger {trigger.id!r}: it runs {trigger.command!r}, which is no command"
    if trigger.role not in roles:
        return f"trigger {trigger.id!r}: it runs as {trigger.role!r}, which is no role"
    given = trigger_arguments(trigger.cron, trigger.on_event, trigger.args)
    missing = [a for a in commands[trigger.command] if a not in given]
    if missing:
        return (
            f"trigger {trigger.id!r}: command {trigger.command!r} takes {', '.join(missing)}, "
            f"which the trigger does not give (it gives {', '.join(sorted(given)) or 'nothing'})"
        )
    return None


#: REQ-2054, REQ-2282: what the scan of text for entities is listed and recorded as among the org's
#: triggers. It is Provisa's own, so no trigger takes the id.
SCAN_TRIGGER_ID = "entities:text_scan"


class ScheduledTrigger(BaseModel):  # REQ-1003, REQ-2054
    """A trigger: WHEN something runs -- on a ``cron`` schedule, or ``on`` a table's change or
    event-loop event -- and WHAT runs: a webhook, a SQL statement, or a registered ``command``,
    as ``role``; or an ``agent``, for the ``person`` whose approval in advance it acts under
    (REQ-2471). Exactly one of ``cron`` and ``on_table`` says when."""

    id: str
    cron: str | None = None  # cron expression (e.g. "0 * * * *" for hourly)
    # REQ-2054: the registered table ("source_id.schema.table") and the event (TRIGGER_EVENTS)
    # it fires on, in place of a schedule. Written ``on: {table, event}`` in a config.
    on_table: str | None = None
    on_event: str | None = None
    name: str | None = None  # display name; the id when unset
    url: str | None = None  # webhook URL (mutually exclusive with sql and command)
    webhook_name: str | None = None  # display name for the webhook
    args: dict = Field(default_factory=dict)  # arg name → value for webhook POST body
    # REQ-2054: the registered command it runs, as ``role``, given the trigger's arguments.
    command: str | None = None
    # REQ-2471: the agent it starts and the person it acts for. It acts under the approval that
    # person gave it, in the roles they chose there, and does nothing without one.
    agent: str | None = None
    person: str | None = None
    # REQ-1003: SQL statement executed against the federated engine on the cron schedule.
    # Mutually exclusive with url/function. REQ-1004: the text may contain {{date-token}}
    # placeholders substituted with the run's execution date/time before execution.
    sql: str | None = None
    # The role a SQL trigger's statement runs as, through the one write admission. Required for a
    # SQL trigger: a schedule acts as a role someone chose, never as a built-in one.
    role: str | None = None
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _on_a_table(cls, data: Any) -> Any:
        """``on: {table, event}`` is the config's way of writing ``on_table`` and ``on_event``.
        YAML reads a bare ``on`` key as true, so a config file's ``on:`` arrives under ``True``."""
        if isinstance(data, dict) and True in data and "on" not in data:
            data = {("on" if k is True else k): v for k, v in data.items()}
        if isinstance(data, dict) and isinstance(data.get("on"), dict):
            on = data["on"]
            data = {k: v for k, v in data.items() if k != "on"}
            data["on_table"] = on.get("table")
            data["on_event"] = on.get("event", "change")
        return data

    @model_validator(mode="after")
    def _says_when_and_what(self) -> "ScheduledTrigger":  # REQ-2054
        """Exactly one of a schedule and a table says when; exactly one target says what; a
        command runs as a role, as a SQL statement does."""
        if self.id == SCAN_TRIGGER_ID:
            raise ValueError(f"trigger id {self.id!r} is the text scan's own: choose another")
        if (self.cron is None) == (self.on_table is None):
            raise ValueError(
                f"trigger {self.id!r}: it fires on a 'cron' schedule or 'on' a table, one of them"
            )
        if self.on_table is not None:
            if self.on_event not in TRIGGER_EVENTS:
                raise ValueError(
                    f"trigger {self.id!r}: 'on' event {self.on_event!r} is not one of "
                    f"{', '.join(TRIGGER_EVENTS)}"
                )
            if len(self.on_table.split(".")) != 3:
                raise ValueError(
                    f"trigger {self.id!r}: 'on' table {self.on_table!r} is not "
                    "source_id.schema.table"
                )
        targets = [
            n for n in ("url", "webhook_name", "sql", "command", "agent") if getattr(self, n)
        ]
        if len(targets) > 1 and set(targets) != {"url", "webhook_name"}:
            raise ValueError(f"trigger {self.id!r}: it runs one thing, not {', '.join(targets)}")
        if self.command is not None and not self.role:
            raise ValueError(f"trigger {self.id!r}: a command trigger names the role it runs as")
        if (self.agent is None) != (self.person is None):  # REQ-2471
            raise ValueError(
                f"trigger {self.id!r}: an agent trigger names its agent and the person it acts for"
            )
        return self

    @model_validator(mode="after")
    def _sql_trigger_writes_rows_as_a_role(self) -> "ScheduledTrigger":
        if self.sql is None:
            return self
        if not self.role:
            raise ValueError(f"trigger {self.id!r}: a SQL trigger names the role it runs as")
        from datetime import datetime, timezone

        from provisa.scheduler.trigger_sql import checked_trigger_sql

        checked_trigger_sql(self.sql, self.id, datetime.now(timezone.utc))
        return self


class LoginThrottleConfig(BaseModel):  # REQ-1393
    """Failed-authentication brake, shared by every credential-validating surface.

    The counter lives at the credential-validation layer (provisa/auth/throttle.py), so attempts
    made over HTTP, pgwire and Bolt accumulate against the same subject and a lockout earned on one
    surface holds on all of them. These defaults mirror the ones the throttle applies when the
    ``login_throttle`` block is absent — REQ-1393 requires the brake to be on without configuration.
    """

    max_attempts: int = 5  # failures within the window before the subject is locked out
    window_seconds: int = 300  # how far back failures are counted
    lockout_seconds: int = 900  # how long a locked-out subject is refused before it may retry


class AuthConfig(
    BaseModel
):  # REQ-120, REQ-121, REQ-122, REQ-123, REQ-124, REQ-125, REQ-203, REQ-247, REQ-1393
    provider: str = "none"  # none, firebase, keycloak, oauth, oidc, ldap, saml, simple
    firebase: dict | None = None
    keycloak: dict | None = None
    oauth: dict | None = None
    oidc: dict | None = (
        None  # REQ-890: generic OIDC (discovery_url, client_id, audience, role_claim)
    )
    ldap: dict | None = None  # REQ-1265: provisa/auth/providers/ldap.py LdapSettings
    saml: dict | None = None  # REQ-1265: provisa/auth/providers/saml.py SamlSettings
    # REQ-2440: the directory asked for the groups of a validated token's subject;
    # provisa/auth/directory_lookup.py
    directory: dict | None = None
    simple: dict | None = None
    allow_simple_auth: bool = False  # REQ-124: production guard — simple auth refused unless true
    # REQ-1265: whether /auth/register creates local accounts (basic provider). The chart's
    # auth.provider: local turns it off: the break-glass account is the only sign-in.
    allow_registration: bool = True
    # REQ-1394: pgwire advertises SASL/SCRAM-SHA-256 instead of cleartext. Only the basic provider
    # holds the verifiers SCRAM needs, so the flag has no effect under any other provider.
    scram: bool = False
    superuser: dict | None = None
    role_mapping: list[dict] = Field(default_factory=list)
    default_role: str = "analyst"
    assignments_source: str = "claims"  # claims | provisa
    default_assignments: list[dict] = Field(default_factory=list)
    trust_upstream: bool = False
    approval_hook: dict | None = None  # REQ-247: ABAC approval hook config block
    login_throttle: LoginThrottleConfig = Field(default_factory=LoginThrottleConfig)  # REQ-1393


class SmtpMailConfig(HoldsSecrets):  # REQ-1310, REQ-1576
    """A mail server spoken to over SMTP -- a corporate relay, a self-managed server, or the
    loopback server the delivery test starts.

    port: 25 is plain SMTP, which is what the local test server listens on; 587 with
        ``use_starttls`` and 465 with ``use_ssl`` are the two production pairs.
    """

    host: str = ""
    port: int = 25
    username: str = ""
    password: SecretStr = SecretStr("")
    use_starttls: bool = False
    use_ssl: bool = False


class ResendMailConfig(HoldsSecrets):  # REQ-1330, REQ-1576
    """Resend. ``api_url`` is overridden only by the delivery test, which captures on loopback."""

    api_key: SecretStr = SecretStr("")
    api_url: str = "https://api.resend.com/emails"


class SendgridMailConfig(HoldsSecrets):  # REQ-1576
    api_key: SecretStr = SecretStr("")
    api_url: str = "https://api.sendgrid.com/v3/mail/send"


class MailgunMailConfig(HoldsSecrets):  # REQ-1576
    """Mailgun. ``domain`` is the sending domain the account is provisioned for, and ``api_url``
    is the regional base -- the EU region is a different host, not a different account."""

    api_key: SecretStr = SecretStr("")
    domain: str = ""
    api_url: str = "https://api.mailgun.net/v3"


class PostmarkMailConfig(HoldsSecrets):  # REQ-1576
    """Postmark. The token is per SERVER, not per account, so it names which stream mail is sent
    on as well as authenticating."""

    server_token: SecretStr = SecretStr("")
    api_url: str = "https://api.postmarkapp.com/email"
    message_stream: str = "outbound"


class SesMailConfig(HoldsSecrets):  # REQ-1576
    """Amazon SES v2, through boto3. Empty credentials mean the ambient AWS chain -- an instance
    role or a profile -- which is how SES is normally reached from inside AWS."""

    region: str = ""
    access_key_id: str = ""
    secret_access_key: SecretStr = SecretStr("")


class Microsoft365MailConfig(HoldsSecrets):  # REQ-1576
    """Microsoft 365 through Graph ``sendMail``, for a tenant whose mail already leaves through
    Exchange Online. ``sender`` is the mailbox the message is sent AS -- Graph sends on behalf of
    a named user or shared mailbox, so there is no such thing as a tenant-wide from address."""

    tenant_id: str = ""
    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    sender: str = ""
    api_url: str = "https://graph.microsoft.com/v1.0"
    login_url: str = "https://login.microsoftonline.com"


#: The port every launcher serves the UI on when the operator states none: the installer's start
#: script, the bundled compose file and the UI's own dev server. A local install is opened at
#: ``http://localhost:<this>``; tests/unit/test_ui_public_address.py holds the three to it.
DEFAULT_UI_PORT = 3000
#: Where a local install's UI is opened, and so the public origin of a deployment that states
#: none.
DEFAULT_UI_ORIGIN = f"http://localhost:{DEFAULT_UI_PORT}"


class MailConfig(BaseModel):  # REQ-1310, REQ-1330, REQ-1576
    """Outbound mail for platform communications -- today the org invitation. Sending happens only
    in SaaS deployments (multitenancy) -- REQ-1330.

    provider: which EmailSender adapter backs the port, by registry key (REQ-1576). Empty means no
        transport is configured, and sending raises rather than dropping, so an org_admin learns
        the invitation must be distributed by hand.
    Each transport keeps its OWN block below rather than sharing one flat set of fields, so a
    deployment can hold an SMTP host and an API key at once and switch between them without
    retyping either (REQ-1576).
    from_address: envelope and header sender. The SaaS deployment sends as invites@provisa.dev.
    base_url: public origin of the UI, used to build the redemption link in the message. It cannot
        be derived from the request that created the invitation -- that request may arrive on an
        internal address or an org subdomain, and the link must work from the invitee's mailbox.
        It is also where an identity provider returns a source's sign-in (REQ-1923). Its default
        is where a local install's UI is served (:data:`DEFAULT_UI_ORIGIN`), so a local install
        needs nothing set; a deployment reached at another address states it.
    """

    provider: str = "smtp"
    from_address: str = "provisa@localhost"
    base_url: str = DEFAULT_UI_ORIGIN
    timeout_seconds: int = 10
    smtp: SmtpMailConfig = Field(default_factory=SmtpMailConfig)
    resend: ResendMailConfig = Field(default_factory=ResendMailConfig)
    sendgrid: SendgridMailConfig = Field(default_factory=SendgridMailConfig)
    mailgun: MailgunMailConfig = Field(default_factory=MailgunMailConfig)
    postmark: PostmarkMailConfig = Field(default_factory=PostmarkMailConfig)
    ses: SesMailConfig = Field(default_factory=SesMailConfig)
    microsoft365: Microsoft365MailConfig = Field(default_factory=Microsoft365MailConfig)

    @field_validator("base_url")
    @classmethod
    def _an_empty_address_is_not_stated(cls, value: str) -> str:
        # A launcher that passes PROVISA_MAIL_BASE_URL on whether or not the operator set it
        # delivers an empty string, and ``${env:NAME:-default}`` gives a default only to an
        # ABSENT variable. Empty states no address, so it is read as none stated and takes the
        # default (maintainer's ruling, 2026-10-09: an empty value must not defeat a default).
        return value if value.strip() else DEFAULT_UI_ORIGIN


# The fields of a catalog connection: where the catalog is and how to sign in to it (REQ-2122).
# Export and import both read a catalog through one connection, so these live on its Syncing entry
# with its export settings (REQ-2247).
_CATALOG_CONNECTION_FIELDS = (
    "id",
    "provider",
    "endpoint",
    "api_key",
    "token",
    "auth_mode",
    "username",
    "entra_tenant_id",
    "entra_client_id",
    "entra_client_secret",
    "google_service_account_json",
    "gcp_project",
    "gcp_location",
    "aws_region",
    "datazone_domain_id",
    "aws_access_key_id",
    "aws_secret_access_key",
    "timeout_seconds",
)


class MetadataExportTarget(HoldsSecrets):  # REQ-1068, REQ-2118, REQ-2122, REQ-2247
    """What an export provider is built from: one data catalog's connection with its export
    settings (REQ-2247). Never stored: :meth:`CatalogConnection.export_target` builds it from the
    stored entry.

    id: the catalog's name within the org, unique there; its catalog bindings are kept under it,
        so two catalogs of one provider (two OpenMetadata servers) never share them (REQ-2118).
    provider: which MetadataExport adapter backs the port — "openlineage", "openmetadata",
        "atlas" (also the Microsoft Purview path, whose ingestion API is Atlas-compatible),
        "datahub", "atlan", "collibra", "snowflake_horizon", "dataplex", "purview" (the Data
        Map through Atlas, then the Unified Catalog's data products), "datazone",
        "unity_catalog" or "alation". An unknown name is refused at construction.
    endpoint: base URL of the target catalog.
    api_key / token: adapter credentials, held as SecretStr so a config dump or a log line
        renders them redacted.
    auth_mode: how the adapter authenticates — "api_key", "bearer", "basic" (Apache Atlas's
        own default authentication, which pairs `username` with the secret in token/api_key),
        or "entra" for Purview's Entra ID client-credentials flow, which needs the
        tenant/client fields below, or "google_service_account" for Dataplex, which signs in
        with ``google_service_account_json``.
    username: the account name for "basic". Unused by the other modes.
    gcp_project / gcp_location: where Dataplex keeps the org's data products (REQ-2118).
    aws_region / datazone_domain_id / datazone_project_id: the DataZone domain and the project
        that owns the org's data products; aws_access_key_id / aws_secret_access_key sign its
        requests (REQ-2118).
    delta_share: whether a unity_catalog target also publishes each product as a Delta Share
        (REQ-2117).
    domains: the domains whose tables and data products this catalog is published (REQ-2122).
    role: the role the catalog is published as: it is sent exactly what that role reads
        (REQ-2152, ruling Q1). None until the export names one, and then nothing is published to it.
    """

    id: str
    provider: str
    endpoint: str = ""
    api_key: SecretStr = SecretStr("")
    token: SecretStr = SecretStr("")
    auth_mode: str = "api_key"
    username: str = ""
    entra_tenant_id: str = ""
    entra_client_id: str = ""
    entra_client_secret: SecretStr = SecretStr("")
    google_service_account_json: SecretStr = SecretStr("")
    gcp_project: str = ""
    gcp_location: str = ""
    aws_region: str = ""
    datazone_domain_id: str = ""
    datazone_project_id: str = ""
    aws_access_key_id: SecretStr = SecretStr("")
    aws_secret_access_key: SecretStr = SecretStr("")
    delta_share: bool = False
    timeout_seconds: int = 30
    domains: list[str] = Field(default_factory=list)
    role: str | None = None

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        if not _SAFE_ID_PATTERN.match(v):
            raise ValueError(f"a metadata export target's id is a name like 'catalog-1', not {v!r}")
        return v

    @model_validator(mode="after")
    def _validate_endpoint(self) -> "MetadataExportTarget":
        _check_catalog_connection(self)
        return self


def _check_catalog_connection(catalog: Any) -> None:  # REQ-1068, REQ-2118, REQ-2122
    """Refuse a connection that cannot reach its catalog, naming the setting it lacks."""
    # REQ-1068: a target with no endpoint cannot publish. Failing here names the setting;
    # failing at publish time names a connection. REQ-1635: snowflake_horizon is
    # engine-native — it opens its own connection off configured_engine_url() rather than a
    # remote catalog's endpoint, so endpoint is not a setting this provider has.
    # REQ-2118: datazone signs AWS requests to its region's own service address.
    if (
        catalog.provider not in ("snowflake_horizon", "datazone", "unity_catalog")
        and not catalog.endpoint
    ):
        raise ValueError(f"catalog {catalog.id!r} has no endpoint")
    # REQ-2118: DataZone's assets live in a domain, in a region.
    if catalog.provider == "datazone" and not (catalog.aws_region and catalog.datazone_domain_id):
        raise ValueError(f"catalog {catalog.id!r} needs the AWS region and the DataZone domain")
    # REQ-2118: Purview's Unified Catalog is reached with the tenant's Entra credentials.
    if catalog.provider == "purview" and catalog.auth_mode != "entra":
        raise ValueError(f"catalog {catalog.id!r} signs in to Purview with Microsoft Entra")
    # REQ-2118: a Dataplex data product lives in a project and a location.
    if catalog.provider == "dataplex" and not (catalog.gcp_project and catalog.gcp_location):
        raise ValueError(
            f"catalog {catalog.id!r} needs the GCP project and location its data products are "
            "kept in"
        )
    # REQ-2330: Alation takes an API access token, or a user id with the refresh token that makes one.
    if catalog.provider == "alation" and not (
        catalog.auth_mode == "api_key" or (catalog.auth_mode == "basic" and catalog.username)
    ):
        raise ValueError(
            f"catalog {catalog.id!r} signs in to Alation with an API access token (api_key), or "
            "with basic: the Alation user id as the username and a refresh token as the password"
        )


# The types of entry on the Syncing page (REQ-2247): a data catalog Provisa has an adapter for, an
# ontology system whose releases are uploaded to it, and a custom system its webhooks sync.
SyncEntryType = Literal["data_catalog", "ontology", "custom"]
# Which way an entry syncs (REQ-2247): Export is Provisa to the system, Import the system to Provisa.
SyncDirection = Literal["export", "import", "both"]
# One direction a run goes in.
SyncRunDirection = Literal["export", "import"]

# An entry's export settings: what a metadata export target carried beside its catalog (REQ-2247).
_EXPORT_SETTING_FIELDS = ("role", "datazone_project_id", "delta_share")

#: REQ-2247: the schedule each direction of an entry runs on, by the direction.
SYNC_SCHEDULE_FIELDS: dict[SyncRunDirection, str] = {
    "export": "export_cron",
    "import": "import_cron",
}


class SyncDirectionOff(ValueError):  # REQ-2247
    """A run asked of an entry in a direction it does not sync: it never runs, by schedule or by
    hand."""


class CatalogConnection(HoldsSecrets):  # REQ-2122, REQ-2247
    """One entry of the Syncing page: an outside system kept in sync with Provisa.

    type: ``data_catalog`` (a catalog reached through its provider's adapter), ``ontology`` or
        ``custom``. Only a data catalog has a provider, a connection and export settings.
    direction: ``export`` (Provisa to the system), ``import`` (the system to Provisa) or ``both``.
        A direction that is off never runs, on a schedule or by hand (:meth:`require_runs`).

    A data catalog's connection fields are :class:`MetadataExportTarget`'s
    (``_CATALOG_CONNECTION_FIELDS``), each held as entered and resolved at use. ``domains`` are the
    domains that work with it: their tables offer only their catalogs, and their tables and data
    products publish to them; a data catalog serves at least one domain.

    Its export settings are what a metadata export target carried (REQ-2247): ``role``, the role
    it is published as -- it is sent exactly what that role reads, and a publish refuses an entry
    that names none (REQ-2152, ruling Q1); ``datazone_project_id``, the DataZone project that owns
    the org's data products (REQ-2118); ``delta_share``, whether a unity_catalog catalog also gets
    each product as a Delta Share (REQ-2117).

    ``export_cron`` and ``import_cron`` are the schedules of the entry's Export and of its Import
    (REQ-2247, REQ-1072), each a crontab; empty is no schedule. Only a data catalog that syncs in
    a direction has that direction's: an ontology's releases are uploaded. A scheduled Export
    publishes the full snapshot, which corrects drift; a change is published as it happens with or
    without one.
    """

    id: str
    type: SyncEntryType
    direction: SyncDirection
    provider: str = ""
    endpoint: str = ""
    api_key: SecretStr = SecretStr("")
    token: SecretStr = SecretStr("")
    auth_mode: str = "api_key"
    username: str = ""
    entra_tenant_id: str = ""
    entra_client_id: str = ""
    entra_client_secret: SecretStr = SecretStr("")
    google_service_account_json: SecretStr = SecretStr("")
    gcp_project: str = ""
    gcp_location: str = ""
    aws_region: str = ""
    datazone_domain_id: str = ""
    aws_access_key_id: SecretStr = SecretStr("")
    aws_secret_access_key: SecretStr = SecretStr("")
    timeout_seconds: int = 30
    domains: list[str] = Field(default_factory=list)
    role: str | None = None
    datazone_project_id: str = ""
    delta_share: bool = False
    export_cron: str = ""
    import_cron: str = ""

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        if not _SAFE_ID_PATTERN.match(v):
            raise ValueError(f"an entry's id is a name like 'catalog-1', not {v!r}")
        return v

    @model_validator(mode="after")
    def _validate(self) -> "CatalogConnection":
        for direction in SYNC_SCHEDULE_FIELDS:
            cron = self.schedule(direction)
            if not cron:
                continue
            # REQ-2247: a direction that is off never runs, so it has no schedule to run on.
            if self.type != "data_catalog" or not self.runs(direction):
                raise ValueError(
                    f"entry {self.id!r} does not {direction}, so it has no {direction} schedule"
                )
            from provisa.core.cron import cron_trigger

            cron_trigger(cron)
        if self.type != "data_catalog":
            # Only a data catalog is reached through a provider's adapter, so only it has one.
            given = [name for name in ("provider", *_EXPORT_SETTING_FIELDS) if getattr(self, name)]
            if given:
                raise ValueError(
                    f"entry {self.id!r} is of type {self.type!r}, which has no {', '.join(given)}"
                )
            return self
        if not self.provider:
            raise ValueError(f"catalog {self.id!r} names no provider")
        if not self.domains:
            raise ValueError(f"catalog {self.id!r} is assigned to no domain")
        _check_catalog_connection(self)
        # REQ-2118: a DataZone data product is owned by a project, which only the export names.
        if self.exports and self.provider == "datazone" and not self.datazone_project_id:
            raise ValueError(
                f"the export to {self.id!r} needs the DataZone project that owns its data products"
            )
        return self

    @property
    def exports(self) -> bool:
        """Whether the entry syncs from Provisa to the system."""
        return self.direction in ("export", "both")

    @property
    def imports(self) -> bool:
        """Whether the entry syncs from the system to Provisa."""
        return self.direction in ("import", "both")

    def runs(self, direction: SyncRunDirection) -> bool:
        return self.exports if direction == "export" else self.imports

    def schedule(self, direction: SyncRunDirection) -> str:
        """The crontab ``direction`` runs on; empty when it has no schedule."""
        return getattr(self, SYNC_SCHEDULE_FIELDS[direction])

    def require_runs(self, direction: SyncRunDirection) -> None:
        """Refuse a run in ``direction`` unless the entry syncs that way (REQ-2247)."""
        if not self.runs(direction):
            raise SyncDirectionOff(f"{self.id!r} does not {direction}: its direction is off")

    def export_target(self) -> MetadataExportTarget:
        """The export provider's settings for this data catalog: its connection and its export
        settings."""
        if self.type != "data_catalog":
            raise ValueError(f"entry {self.id!r} is of type {self.type!r}, which has no provider")
        return MetadataExportTarget(
            **{name: getattr(self, name) for name in _CATALOG_CONNECTION_FIELDS},
            datazone_project_id=self.datazone_project_id,
            delta_share=self.delta_share,
            domains=list(self.domains),
            role=self.role,
        )


class CatalogsConfig(BaseModel):  # REQ-2122, REQ-2247
    """The org's Syncing entries, each held once."""

    catalogs: list[CatalogConnection] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_ids(self) -> "CatalogsConfig":
        ids = [c.id for c in self.catalogs]
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            raise ValueError(f"entries named twice: {', '.join(repeated)}")
        return self

    def by_id(self) -> dict[str, CatalogConnection]:
        return {c.id: c for c in self.catalogs}

    def scheduled(self, direction: SyncRunDirection) -> dict[str, str]:
        """The crontab of each entry that runs in ``direction`` on a schedule, by entry id. An entry
        has one only for a direction it syncs in (:class:`CatalogConnection`)."""
        return {c.id: cron for c in self.catalogs if (cron := c.schedule(direction))}

    def export_targets(self, only: str | None = None) -> list[MetadataExportTarget]:
        """What a publish reaches: every data catalog whose direction includes Export, or, with
        ``only``, that one entry, refused (:class:`SyncDirectionOff`) when it does not export
        (REQ-2247). A missing entry is a ``KeyError``."""
        if only is None:
            return [
                c.export_target() for c in self.catalogs if c.type == "data_catalog" and c.exports
            ]
        entry = self.by_id()[only]
        entry.require_runs("export")
        return [entry.export_target()]


#: REQ-1072, REQ-2247: why a configuration stating the former organisation-wide export schedule is
#: refused, and where the schedule goes.
ORG_WIDE_EXPORT_SCHEDULE_REMOVED = (
    "metadata_export.reconcile_cron is no longer a setting -- each entry of catalogs (the Syncing "
    "page) has its own export schedule. Set export_cron on each entry that is to export on a "
    "schedule, and remove the metadata_export section."
)


class SubsystemTracesConfig(BaseModel):  # REQ-1432
    """Which subsystems emit spans.

    Named for what they are in this product, not for the instrumentation library behind them —
    an operator deciding whether to keep a signal is reasoning about "the catalog database", not
    about psycopg. Each field gates one instrumentor in setup_otel.

    catalog_database is off by default: every catalog read and every metadata write is a psycopg
    call, so it buries the query traces an operator opened the panel to read.
    """

    # An unknown subsystem name is a mistake, not a forward-compatible extra: it would be written
    # to the config file and gate nothing.
    model_config = ConfigDict(extra="forbid")

    http_api: bool = True
    outbound_http: bool = True
    catalog_database: bool = False
    result_cache: bool = True
    document_sources: bool = True
    search_sources: bool = True
    grpc_services: bool = True


class OtelConfig(BaseModel):  # REQ-545
    """OpenTelemetry tracing configuration.

    endpoint: OTLP collector address (e.g. http://otel-collector:4317).
    Empty string means nothing is exported: traces are written to the process's own Parquet
    trace store (REQ-2442).
    Overridden at runtime by OTEL_EXPORTER_OTLP_ENDPOINT env var.

    protocol: which OTLP transport that endpoint speaks — "grpc" (default) or "http/protobuf".
    The URL cannot answer it: a gRPC endpoint is written http://host:4317 exactly as an HTTP
    one is written http://host:4318. Overridden by OTEL_EXPORTER_OTLP_PROTOCOL.

    service_name: reported service name. Overridden by OTEL_SERVICE_NAME env var.
    sample_rate: fraction of traces to sample (1.0 = 100%).
    log_level: Python log level name forwarded to the OTLP log exporter (default WARNING).
    compact_cron: cron expression for the Parquet→Iceberg compaction job (default every minute).
    compact_batch_size: rows per INSERT batch during compaction; reduce for low-memory engines.
        Each batch is one Iceberg commit, which costs seconds regardless of its size, so this is
        what sets the job's throughput. The value was 10 because the Trino client carried
        parameterised statements in an HTTP header whose cap allowed no more; _execute_batch_inserts
        inlines its literals now and bounds a statement by characters instead, so the old value only
        survived as a hundredfold ceiling on the drain rate — the trace backlog outgrew compaction
        and the ops queries report read an empty table.
    compact_file_chunk: Parquet files processed per compaction chunk; reduce for low-memory environments.
    compact_max_files_per_run: Parquet files each signal may take in one compaction run. The signals
        are compacted in a fixed order, so this is what keeps a large backlog in an earlier signal
        from starving a later one; the remainder is picked up on the next tick.
    ops_snapshot_retention_hours: if set, expire Iceberg snapshots and orphan files older than
        this many hours on each startup. None (default) disables expiry.
    span_export_delay_millis: how often the BatchSpanProcessor flushes spans to the collector
        (milliseconds). Lower values reduce trace latency; default 1000.
    otlp2parquet_max_age_secs: max age before otlp2parquet flushes a Parquet batch to S3
        (seconds). Lower values reduce trace latency; default 5.
    collector_batch_timeout_ms: OTel Collector batch processor timeout (milliseconds).
        Lower values reduce trace latency; default 200.
    s3_endpoint: S3/MinIO endpoint for Parquet→Iceberg compaction. Default http://minio:9000
        works in Docker; set to http://localhost:9000 when running the backend locally.
        Overridden at runtime by PROVISA_OTEL_S3_ENDPOINT env var.
    """

    endpoint: str = ""
    protocol: str = "grpc"
    service_name: str = "provisa"
    sample_rate: float = 1.0
    # REQ-1910: the deployment's default trace detail. "normal" exports one span per request;
    # "debug" exports the span waterfall with SQL text. $PROVISA_TRACE_DETAIL overrides it, and
    # a request can be given its own (provisa.otel_compat.set_trace_detail).
    trace_detail: Literal["normal", "debug"] = "normal"
    log_level: str = "WARNING"
    compact_cron: str = "* * * * *"
    compact_batch_size: int = 1000
    compact_file_chunk: int = 50
    compact_max_files_per_run: int = 500
    ops_snapshot_retention_hours: int | None = None
    span_export_delay_millis: int = 1000
    otlp2parquet_max_age_secs: int = 5
    collector_batch_timeout_ms: int = 200
    s3_endpoint: str = "http://minio:9000"
    subsystem_traces: SubsystemTracesConfig = SubsystemTracesConfig()  # REQ-1432


class FederationConfig(BaseModel):  # REQ-259
    """Provisa as an Apollo Federation v2 subgraph. ``sdl_role`` is the role whose schema the
    subgraph publishes through ``_service``, so a router plans against one stable schema; it is
    never the identity a request runs under. The router forwards its caller's ``Authorization``
    header, and every request, ``_entities`` included, is governed as that user. Disabled by
    default."""

    enabled: bool = False
    subgraph_name: str = "provisa"
    sdl_role: str | None = None

    @model_validator(mode="after")
    def _enabled_names_its_sdl_role(self) -> "FederationConfig":
        if self.enabled and not self.sdl_role:
            raise ValueError(
                "federation is enabled with no sdl_role: name the role whose schema the subgraph "
                "publishes"
            )
        return self


class GraphQLRemoteConfig(BaseModel):
    max_object_depth: int = 5
    max_list_depth: int = 2
    max_list_items: int = 100
    # The most rows one read of a Relay connection table takes, following its cursor page by
    # page (max_list_items rows a page). A connection can hold more rows than a rate-limited
    # remote will serve in one sitting; a read that reaches this bound stops and logs it.
    max_rows: int = 10000


class VectorModelConfig(BaseModel):  # REQ-500
    """A registered embedding model (REQ-419). The registry is an allowlist."""

    id: str  # provider model id, e.g. "text-embedding-3-small"
    provider: str  # "openai" | "ollama" | "huggingface"
    dimensions: int
    api_key_env: str | None = None  # env var holding the API key
    base_url: str | None = None  # provider base URL override
    enabled: bool = True
    # REQ-2002: the model's version as the operator states it, recorded with every use of the
    # model; a provider that reports its model's version (Ollama, a local HuggingFace model)
    # gives that instead.
    version: str | None = None
    # REQ-2282: the most texts and tokens one request to the model's service may hold; None takes
    # the provider's own limit (provisa.vector.providers, EmbeddingProvider.service_limits).
    batch_texts: int | None = Field(default=None, ge=1)
    batch_tokens: int | None = Field(default=None, ge=1)
    # REQ-2282: how many embedding requests run at a time.
    concurrent_requests: int = Field(default=4, ge=1)
    # REQ-2282 (ESTIMATE): what the model's service charges, in USD a million input tokens; None:
    # no price is set and the registration form shows no cost.
    price_per_million_tokens: float | None = Field(default=None, ge=0)


class AiEndpointConfig(BaseModel):  # REQ-1790
    """A custom LLM endpoint reachable over the OpenAI or Anthropic wire protocol.

    Lets a deployment point AI-model role assignments at a self-hosted or third-party gateway
    (LiteLLM, OpenRouter, an internal proxy) that isn't one of aisuite's named vendors. ``style``
    selects which wire protocol ``base_url`` speaks; ``id`` is what the role-assignment vendor
    picker offers alongside the built-in vendors.
    """

    id: str
    style: Literal["openai", "anthropic"]
    base_url: str
    api_key_env: str | None = None  # env var holding the API key
    enabled: bool = True


class ModelLimitsConfig(BaseModel):  # REQ-464
    """One model's input and output limits in tokens, as an administrator set them."""

    input_tokens: int = Field(gt=0)
    output_tokens: int = Field(gt=0)


class AIModelsConfig(BaseModel):  # REQ-464
    """AI model configuration for various operations.

    Each field accepts either:
    - A string (shorthand): model name (e.g. "claude-haiku-4-5-20251001")
    - A dict (full form): {"vendor": str, "model": str, "fallback": dict | null}
    """

    table_description: str | dict = "claude-haiku-4-5-20251001"
    column_description: str | dict = "claude-haiku-4-5-20251001"
    relationship_inference: str | dict = "claude-haiku-4-5-20251001"
    sql_generation: str | dict = "claude-opus-4-6"
    table_selection: str | dict = "claude-haiku-4-5-20251001"
    # REQ-1794: the right-hand chat assistant panel's model (provisa/api/mcp/chat.py
    # _resolve_model() falls back to this same default when unconfigured).
    mcp_chat: str | dict = "claude-opus-4-8"
    # REQ-2179: no default. A scan reads a whole document, so a model is chosen for it, and until
    # one is a scan is refused saying so (provisa/term_finding/model.py).
    glossary_term_finding: str | dict = ""
    # REQ-2389 (amended 2026-12-19): no default. It reads an unstructured PDF's layout into its
    # reading profile, only while the org's library setting is on
    # (provisa/reference_library/structure_model.py); with no model chosen the rules read it.
    library_pdf_structure: str | dict = ""
    # REQ-464: the organization's own input and output limits, in tokens, by vendor and model id
    # ({"anthropic": {"claude-haiku-4-5": {"input_tokens": 200000, "output_tokens": 8192}}}). A
    # model with none set takes the vendor's published figure or the default pair
    # (provisa.llm.limits.limits_for).
    model_limits: dict[str, dict[str, ModelLimitsConfig]] = Field(default_factory=dict)


class NlConfig(BaseModel):  # REQ-464
    """Natural-language query service config."""

    rate_limit: int | None = None  # REQ-370: requests per minute per role (None = unlimited)


class ServerConfig(BaseModel):
    """Server network configuration.

    Set ``hostname`` to the publicly reachable hostname or IP of the Provisa
    server.  Used by gRPC, Arrow Flight, SSE, and any self-referential URLs
    (e.g. redirect presign base URLs).  Defaults to ``localhost`` for desktop
    development; set to the pod/VM hostname or load-balancer address in production.

    Override via ``PROVISA_HOSTNAME`` environment variable at runtime.

    Ports can be overridden via env vars: ``PROVISA_PORT``, ``GRPC_PORT``,
    ``FLIGHT_PORT``.
    """

    hostname: str = "localhost"
    port: int = 8000
    grpc_port: int = 50051
    flight_port: int = 8815


class GovDataSubject(str, Enum):
    """Subscription subject groupings for GovData schemas.

    ALL is equivalent to subscribing to the full GOVDATA service.
    """

    all = "ALL"
    commerce = "COMMERCE"
    economy = "ECONOMY"
    education = "EDUCATION"
    health = "HEALTH"
    cyber = "CYBER"
    public_safety = "PUBLIC_SAFETY"
    environment = "ENVIRONMENT"
    weather = "WEATHER"
    energy = "ENERGY"
    government = "GOVERNMENT"
    demographics = "DEMOGRAPHICS"


# THE one place a subject's schemas are stated (REQ-540, REQ-541). The Sources form reads it from
# the server (admin ``govdataSubjects``), a tenant's subscription is checked against it, and a
# unit test holds it to the schemas the pinned adapter bundle serves
# (``provisa/govdata/bundle_schemas.json``): every schema the bundle serves is in a subject or
# is a linker schema, and no subject names a schema the bundle lacks.
#
# A schema may serve more than one subject (census: EDUCATION and DEMOGRAPHICS).
GOVDATA_SUBJECT_SCHEMAS: dict[str, list[str]] = {
    "COMMERCE": ["sec", "patents", "cftc"],
    "ECONOMY": ["econ", "econ_reference", "ag", "banking", "fiscal", "housing", "transport"],
    "EDUCATION": ["census", "edu", "research"],
    "HEALTH": ["health"],
    "CYBER": ["cyber_threat", "cyber_vuln"],
    "PUBLIC_SAFETY": ["crime", "disasters"],
    "ENVIRONMENT": ["lands", "environment", "fisheries"],
    "WEATHER": ["weather"],
    "ENERGY": ["energy"],
    "GOVERNMENT": ["fedregister", "fec", "officials", "law"],
    "DEMOGRAPHICS": ["census"],
}

# The linker schemas: reference data (``ref``) and geography (``geo``) that every subject's
# tables join through. They belong to no one subject, so a source serves them whatever
# subjects it is given (REQ-541); this is the one statement of that.
GOVDATA_LINKER_SCHEMAS: tuple[str, ...] = ("ref", "geo")

# What the Sources form calls each subject.
GOVDATA_SUBJECT_LABELS: dict[str, str] = {
    "COMMERCE": "Commerce",
    "ECONOMY": "Economy",
    "EDUCATION": "Education",
    "HEALTH": "Health",
    "CYBER": "Cyber",
    "PUBLIC_SAFETY": "Public Safety",
    "ENVIRONMENT": "Environment",
    "WEATHER": "Weather",
    "ENERGY": "Energy",
    "GOVERNMENT": "Government",
    "DEMOGRAPHICS": "Demographics",
}


class GovDataSource(BaseModel):  # REQ-540
    """A GovData dataset group: one set of GovData schemas sharing a subject tag, the unit a
    tenant's subscription is checked against (``govdata.subscription.check_source_access``)."""

    id: str
    subject: GovDataSubject
    govdata_schemas: list[str]
    domain_id: str
    description: str = ""
    api_key: str = ""
    start_year: int | None = None
    end_year: int | None = None
    ciks: str | None = None


class GovDataSubscription(BaseModel):  # REQ-540
    """Per-tenant list of allowed GovData subjects.

    ``subjects`` containing GovDataSubject.all grants access to every subject.
    An empty list means no GovData access.
    """

    subjects: list[GovDataSubject] = Field(default_factory=list)


class ControlPlaneNotPostgresql(ValueError):
    """A control-plane URL that names a backend other than PostgreSQL (REQ-2014)."""

    def __init__(self, setting: str, backend: str) -> None:
        self.setting = setting
        self.backend = backend
        super().__init__(
            f"{setting} names a {backend} database; the control plane is PostgreSQL only "
            "(postgresql+psycopg://...): an embedded one where none is named, or an external server"
        )


def _postgresql_control_plane(setting: str, url: str) -> str:
    """``url`` when it names PostgreSQL, else :class:`ControlPlaneNotPostgresql` naming the setting
    and the backend it named. Its login is the server's own: matched in every org's text, for good
    (REQ-2087)."""
    from sqlalchemy.engine import make_url

    from provisa.security.redaction import note_platform_address

    backend = make_url(url).get_backend_name()
    if backend != "postgresql":
        raise ControlPlaneNotPostgresql(setting, backend)
    note_platform_address("database_login", url)
    return url


class ControlPlaneConfig(BaseModel):
    """Database connections for the two control planes.

    The ONLY place database connection details enter Provisa. Both planes are
    driven purely by SQLAlchemy, each by its own URI. Values may embed
    ``${env:VAR}`` / ``${env:VAR:-default}`` references resolved through the
    secrets provider — config is the single chokepoint that reads the
    environment; everything else reads this resolved config.

      * tenant plane  — per-org control plane, schema-scoped at runtime.
      * platform plane — global registry (orgs/users/invites) + billing.
    """

    # REQ-837: required like the platform's, with no fallback.
    tenant_url: str = "${env:TENANT_DATABASE_URL}"  # reference-convention: REQ-837
    # REQ-837: PLATFORM_DATABASE_URL is required at startup with no fallback —
    # a missing var raises in resolve_secrets rather than silently defaulting.
    platform_url: str = "${env:PLATFORM_DATABASE_URL}"  # reference-convention: REQ-837
    # reference-convention: REQ-695 -- an unset ORG_ID is the org named "default", by that REQ
    org_id: str = "${env:ORG_ID:-default}"
    pool_min: int = 2
    pool_max: int = 10

    @property
    def max_overflow(self) -> int:
        return max(self.pool_max - self.pool_min, 0)

    def resolved_tenant_url(self) -> str:
        from provisa.core.secrets import resolve_secrets

        return _postgresql_control_plane("TENANT_DATABASE_URL", resolve_secrets(self.tenant_url))

    def resolved_platform_url(self) -> str:
        from provisa.core.secrets import resolve_secrets

        return _postgresql_control_plane(
            "PLATFORM_DATABASE_URL", resolve_secrets(self.platform_url)
        )

    def resolved_org_id(self) -> str:
        from provisa.core.secrets import resolve_secrets

        return resolve_secrets(self.org_id)

    def tenant_parts(self) -> tuple[str | None, int, str | None, str | None, str | None]:
        """(host, port, database, username, password) parsed from the tenant URL —
        drives the raw asyncpg tenant pool and the engine self-catalog.

        For a unix-socket URL (the embedded/native tier — no host in the netloc, the
        socket directory carried in ``?host=/dir``), the host lives in the query, so
        read it there when the netloc host is absent. asyncpg treats a directory host
        as a unix socket, so this feeds ``create_pool(host=/dir)`` directly."""
        from sqlalchemy import make_url

        u = make_url(self.resolved_tenant_url())

        def _q(name: str) -> str | None:
            value = u.query.get(name)  # SQLAlchemy multi-valued query params can be a tuple
            return value[0] if isinstance(value, tuple) else value

        socket_host = _q("host")
        # The socket URL carries its port in the query for the same reason it carries its host
        # there, and that port is not the default one: the embedded plane picks a free port and
        # names the socket file after it, so reading 5432 here addresses a socket that is not
        # listening. 5432 stands only for a TCP URL that stated no port at all.
        socket_port = _q("port")
        port = u.port or (int(socket_port) if socket_port else 5432)
        return u.host or socket_host, port, u.database, u.username, u.password


class SecurityConfig(BaseModel):  # REQ-693
    """Platform security posture.

    ``mode=high`` is the zero-trust posture: the pgwire server is not started, REST
    and GraphQL data-API endpoints return 403, and JDBC/Python connections without a
    ``kms_key_arn`` (client-side decrypt configured) are rejected at auth. Only clients
    that decrypt locally may reach data. ``mode=standard`` is the default posture.
    """

    mode: str = "standard"  # "standard" | "high"

    @property
    def high(self) -> bool:
        return self.mode.lower() == "high"


class ConnectorRequirement(BaseModel):  # REQ-2221
    """A named value a connector needs from whoever sets it up: a ``@requires`` tag in its code."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    secret: bool = False
    # From the project's standard file (connector.yaml). A secret takes none of these: its value is
    # the organization's, and the block is committed with the model.
    multiline: bool = False  # REQ-2225: entered as multi-line text
    default_value: str | None = None
    fixed_value: str | None = None

    @model_validator(mode="after")
    def _one_value_and_no_secret_value(self) -> "ConnectorRequirement":
        if self.default_value is not None and self.fixed_value is not None:
            raise ValueError(f"{self.name} has both a default and a fixed value")
        if self.secret and (
            self.multiline or self.default_value is not None or self.fixed_value is not None
        ):
            raise ValueError(f"{self.name} is a secret: it takes no value and is not multi-line")
        return self


def _is_int(value: object) -> bool:  # object-ok: raw connector-file value
    return isinstance(value, int) and not isinstance(value, bool)


def _bad_cache_ttl(value: object) -> str | None:  # object-ok: raw connector-file value
    from provisa.core.cache_ttl import cache_ttl_refusal

    return "is a whole number of seconds" if not _is_int(value) else cache_ttl_refusal(value)  # type: ignore[arg-type]


def _bad_change_signal(value: object) -> str | None:  # object-ok: raw connector-file value
    from provisa.core.change_signal import resolve

    if not isinstance(value, str):
        return "is a change signal's name"
    try:
        resolve(None, value)
    except ValueError as exc:
        return str(exc)
    return None


def _bad_zone(value: object) -> str | None:  # object-ok: raw connector-file value
    from zoneinfo import ZoneInfo

    if not isinstance(value, str):
        return "is a time zone's name"
    try:
        ZoneInfo(value)
    except (KeyError, ValueError, OSError):
        return f"names no time zone: {value}"
    return None


def _flag(value: object) -> str | None:  # object-ok: raw connector-file value
    return None if isinstance(value, bool) else "is true or false"


def _text(value: object) -> str | None:  # object-ok: raw connector-file value
    return None if isinstance(value, str) else "is text"


#: The standard source settings a connector's file may set (REQ-2221), each a source field of that
#: name, with what says a value will not do.
CONNECTOR_SETTINGS: dict[str, Any] = {
    "cache_enabled": _flag,
    "cache_ttl": _bad_cache_ttl,
    "replicate": lambda v: None if _is_int(v) and v >= -1 else "is -1, 0 or a whole number above 0",
    "change_signal": _bad_change_signal,
    "load_protected": _flag,
    "off_peak_window": lambda v: (
        None
        if isinstance(v, str) and re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", v)
        else "is HH:MM-HH:MM"
    ),
    "off_peak_tz": _bad_zone,
    "sentinel_path": _text,
    "max_live_concurrency": lambda v: None if _is_int(v) and v >= 1 else "is a whole number from 1",
    "freshness_gate": _flag,
}


class ConnectorSetting(BaseModel):  # REQ-2221
    """A standard source setting a connector's file sets: a default a steward can change, or a
    fixed value that no save may change."""

    model_config = ConfigDict(extra="forbid")

    name: str
    default_value: bool | int | str | None = None
    fixed_value: bool | int | str | None = None

    @model_validator(mode="after")
    def _one_valid_value(self) -> "ConnectorSetting":
        check = CONNECTOR_SETTINGS.get(self.name)
        if check is None:
            raise ValueError(
                f"{self.name} is not a source setting; one of {', '.join(CONNECTOR_SETTINGS)}"
            )
        if (self.default_value is None) == (self.fixed_value is None):
            raise ValueError(f"{self.name} has a default or a fixed value, and not both")
        problem = check(self.fixed_value if self.default_value is None else self.default_value)
        if problem:
            raise ValueError(f"{self.name} {problem}")
        return self


#: How large an icon the block may carry, encoded: it travels with the model and to every browser.
CONNECTOR_ICON_MAX = 128 * 1024


class ConnectorConfig(BaseModel):  # REQ-2221
    """A connector the organization offers: where its code is, and the image built from it. The
    operator's own deployment runs the image; Provisa pairs with it (REQ-2098)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    git: str
    ref: str = Field(min_length=1)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    # Where the standard project is in the repository, once any build_command has run. Build
    # settings: the CLI reads these two, the server never does.
    path: str = ""
    build_command: str = ""
    # REQ-2221: the source type it becomes, read from the project's standard files when it is built.
    language: Literal["node", "python", "go", "rust"]
    image: str
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    # What a paired host is held to: the hash of the code the image at ``digest`` was built from.
    code_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    # An image is built for one architecture, so a rebuild has to be told which.
    arch: Literal["amd64", "arm64"]
    requires: list[ConnectorRequirement] = Field(default_factory=list)
    # From the project's standard file (connector.yaml): what the connector store shows, and the
    # standard source settings it sets. A project with no file has none of these.
    description: str = ""
    icon: str = ""  # a data: URI, so the block is the whole of what is shown
    settings: list[ConnectorSetting] = Field(default_factory=list)

    @field_validator("icon")
    @classmethod
    def _icon_is_an_image(cls, value: str) -> str:
        if value and not re.match(
            r"^data:image/(svg\+xml|png|jpeg|webp);base64,[A-Za-z0-9+/=]+$", value
        ):
            raise ValueError("icon is a base64 data: URI of an SVG, PNG, JPEG or WebP image")
        if len(value) > CONNECTOR_ICON_MAX:
            raise ValueError(f"icon is over {CONNECTOR_ICON_MAX} bytes encoded")
        return value

    @field_validator("git")
    @classmethod
    def _git_carries_no_credential(cls, value: str) -> str:
        # The block is committed with the model. A credential belongs to the git of whoever runs
        # the build; the message leaves the address out, since the address is what holds it.
        if re.match(r"^https?://[^/]*@", value):
            raise ValueError("the git address carries a credential; give it to git instead")
        if not value:
            raise ValueError("a connector names its git project")
        return value

    @field_validator("ref")
    @classmethod
    def _ref_is_not_a_commit(cls, value: str) -> str:
        if re.fullmatch(r"[0-9a-f]{40}", value):
            raise ValueError(f"ref {value} is a commit; ref names the branch or tag to follow")
        return value

    @field_validator("path")
    @classmethod
    def _path_stays_in_the_repository(cls, value: str) -> str:
        if value.startswith("/") or ".." in value.split("/"):
            raise ValueError(f"path {value!r} is not a path within the repository")
        return value

    @field_validator("image")
    @classmethod
    def _image_is_a_repository(cls, value: str) -> str:
        host, slash, repository = value.partition("/")
        if not slash or not repository or not ("." in host or ":" in host or host == "localhost"):
            raise ValueError(f"image {value!r} is a registry host and a repository")
        if "@" in repository or ":" in repository:
            raise ValueError(f"image {value!r} names no tag or digest; digest holds the digest")
        return value

    @model_validator(mode="after")
    def _requires_are_unique(self) -> "ConnectorConfig":
        names = [r.name for r in self.requires]
        if len(set(names)) != len(names):
            raise ValueError(f"connector {self.name}: a required value is named more than once")
        settings = [s.name for s in self.settings]
        if len(set(settings)) != len(settings):
            raise ValueError(f"connector {self.name}: a source setting is named more than once")
        return self


def repeated_connector_names(connectors: list[ConnectorConfig]) -> list[str]:  # REQ-2221
    """The names used by more than one connector, sorted."""
    names = [c.name for c in connectors]
    return sorted({n for n in names if names.count(n) > 1})


#: Validation-context key: the configuration parsed is the model the store holds (REQ-1919).
STORED_MODEL = "stored_model"


class ProvisaConfig(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def _no_org_wide_export_schedule(cls, data: Any) -> Any:
        # REQ-1072, REQ-2247: the section held one schedule for every entry; each entry has its own.
        # A file that still carries it is refused rather than read past, which would stop its
        # scheduled exports without a word.
        if isinstance(data, dict) and "metadata_export" in data:
            raise ValueError(ORG_WIDE_EXPORT_SCHEDULE_REMOVED)
        return data

    # The config as its file wrote it (config_loader.parse_config_dict): the same model with each
    # text value that the file gave as a reference (``${env:...}``, ``${secret:...}``) still that
    # reference. The fields below hold the RESOLVED values, for the running process; what is
    # stored in the control plane is taken from ``written``, so a credential's value is never
    # stored where its reference was written.
    _written: "ProvisaConfig | None" = PrivateAttr(default=None)

    @property
    def written(self) -> "ProvisaConfig":
        """The config as written. A config built in code is what it was built with."""
        return self if self._written is None else self._written

    # REQ-1634: the names that identify a seeded table, which the store holds and ``tables`` does
    # not. Only the metadata export model carries them (publishing._model_for_export), read from
    # the store; a file cannot state them, so it cannot excuse a member name that names nothing.
    _seeded_table_names: frozenset[str] = PrivateAttr(default_factory=frozenset)

    @property
    def seeded_table_names(self) -> frozenset[str]:
        return self._seeded_table_names

    # REQ-1443: what Provisa generated each view as, by (source, schema, table), carried as the
    # seeded names are: read from the store's record, so a file cannot claim its view was generated.
    _generated_kinds: dict[tuple[str, str, str], str] = PrivateAttr(default_factory=dict)

    @property
    def generated_kinds(self) -> dict[tuple[str, str, str], str]:
        return self._generated_kinds

    server: ServerConfig = Field(default_factory=ServerConfig)
    # REQ-1921/1922: the platform's physical regions (a deployment key: a node reads them before
    # it opens any store), and the regions this org selects with the stores it keeps in each.
    platform: PlatformConfig = Field(default_factory=PlatformConfig)
    stores: list[StoreConfig] = Field(default_factory=list)
    regions: list[OrgRegion] = Field(default_factory=list)
    control_plane: ControlPlaneConfig = Field(default_factory=ControlPlaneConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)  # REQ-693
    multitenancy: bool = False
    # Federation engine selection + connection config (set via the admin UI; applied on restart).
    # The selected engine's own implementation reads these — generic code never branches on the value.
    federation_engine: str = "duckdb"  # REQ-989: zero-config default is the embedded DuckDB engine
    federation_engine_url: str | None = None  # DSN for sqlalchemy/clickhouse/pg engines
    federation_engine_host: str = "localhost"  # coordinator host (engine)
    federation_engine_port: int = 8080  # coordinator port (engine)
    # This embedded-MPP instance's role in the cluster: "coordinator" (also schedules work on itself)
    # or "worker". Drives which template write_trino_config renders into config.properties.
    node_role: str = "coordinator"
    # Fits docker-compose.core.yml's 7g engine container with room for the JVM's native memory;
    # trino/etc/jvm.config carries the same -Xmx.
    jvm_heap_gb: int = 5
    query_max_memory: str = "4GB"
    query_max_memory_per_node: str = "2GB"
    query_max_total_memory: str = "8GB"
    # Fault-tolerant execution (replaces the previous spill-to-disk). All sizes/locations
    # are config-driven and engine-agnostic — no execution-engine identifiers leak
    # into the config vocabulary.
    fault_tolerant_execution: bool = True
    fault_tolerant_task_memory: str = "1GB"
    exchange_spool_dir: str = "/data/provisa/exchange"
    exchange_spool_bucket: str = "provisa-exchange"
    # S3-backed spool for multi-host deployments (a local dir is not shared across
    # hosts). Empty endpoint → local filesystem spool at exchange_spool_dir.
    exchange_spool_s3_endpoint: str = ""
    exchange_spool_s3_region: str = "us-east-1"
    exchange_spool_s3_access_key: str = ""
    exchange_spool_s3_secret_key: str = ""
    # REQ-1286: unset means "the control plane's org_id" — resolved at wiring time. A separate
    # literal default here would let active_org_id name an org whose org_<id> schema was never
    # created, and every runtime resolution for it fails.
    default_org_id: str | None = None
    # REQ-1669: config fragments merged into this file at parse. Paths resolve relative to the
    # including file. A fragment may carry only the list-valued sections (sources, domains,
    # tables, relationships, roles, …); its entries are appended after the including file's.
    # Consumed by ``parse_config`` and cleared before validation — never reaches the DB.
    includes: list[str] = Field(default_factory=list)
    sources: list[Source]
    domains: list[Domain]
    tags: list[Tag] = Field(default_factory=list)  # REQ-1373
    calendars: list[CalendarConfig] = Field(default_factory=list)  # REQ-2120
    tag_assignments: list[TagAssignment] = Field(default_factory=list)  # REQ-1377
    naming: NamingConfig = Field(default_factory=NamingConfig)
    tables: list[Table]
    data_products: list[DataProduct] = Field(default_factory=list)  # REQ-1634
    glossary_terms: list[GlossaryTermConfig] = Field(default_factory=list)  # REQ-1641
    relationships: list[Relationship] = Field(default_factory=list)
    # REQ-1317: governed metric definitions — named aggregates with query-time grain.
    metrics: list[Metric] = Field(default_factory=list)
    agents: list[Agent] = Field(default_factory=list)  # REQ-2465
    vector_models: list[VectorModelConfig] = Field(default_factory=list)  # REQ-419
    roles: list[Role]
    # REQ-2057, REQ-2078: the attributes that become derived roles -- a parent role per attribute
    # and a sub-role ``<attribute>__<value>`` for the value a user's attributes give it. Only these,
    # never every claim.
    derived_roles: list[DerivedRole] = Field(default_factory=list)
    rls_rules: list[RLSRule] = Field(default_factory=list)
    # REQ-2278: the column rules keyed on a tag or a classification, as the row rules on a tag are
    # declared beside them.
    column_rules: list[ColumnRuleModel] = Field(default_factory=list)
    event_triggers: list[EventTrigger] = Field(default_factory=list)
    scheduled_triggers: list[ScheduledTrigger] = Field(default_factory=list)
    functions: list[Function] = Field(default_factory=list)
    webhooks: list[Webhook] = Field(default_factory=list)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    hot_tables: HotTablesConfig = Field(default_factory=HotTablesConfig)
    # PostgreSQL DSN where non-attachable sources LAND for native (duckdb/…) engines; set via the
    # admin UI. Empty → the native materialize path is unavailable. Applied on restart.
    materialize_store_url: str | None = None
    # REQ-931: Provisa-level Kafka consumer group for inbound CDC (Debezium/Kafka). Receiver-side —
    # one consumer identity across all sources; a source's cdc.consumer_group_id overrides it.
    cdc_consumer_group_id: str = "provisa-debezium"
    replication: ReplicationConfig = Field(default_factory=ReplicationConfig)  # REQ-826
    materialized_views: MaterializedViewsConfig = Field(default_factory=MaterializedViewsConfig)
    row_materialize: RowMaterializeConfig = Field(default_factory=RowMaterializeConfig)  # REQ-1865
    observability: OtelConfig = Field(default_factory=OtelConfig)
    mail: MailConfig = Field(default_factory=MailConfig)  # REQ-1310
    # REQ-2122: the catalogs the org connects to once, for export and import.
    catalogs: list[CatalogConnection] = Field(default_factory=list)
    graphql_remote: GraphQLRemoteConfig = Field(default_factory=GraphQLRemoteConfig)
    federation: FederationConfig = Field(default_factory=FederationConfig)  # REQ-259
    ai_models: AIModelsConfig = Field(default_factory=AIModelsConfig)
    ai_endpoints: list[AiEndpointConfig] = Field(default_factory=list)  # REQ-1790
    nl: NlConfig = Field(default_factory=NlConfig)
    govdata_sources: list[GovDataSource] = Field(default_factory=list)
    govdata_subscriptions: list[GovDataSubscription] = Field(default_factory=list)
    # REQ-147, REQ-1919: the Kafka sources and their topics, as the file writes them. Model: seeded
    # into the store once (repositories.kafka_source) and read from it after; each topic is also a
    # table of its source (config_loader.kafka_topics_as_tables).
    kafka_sources: list[dict[str, Any]] = Field(default_factory=list)
    # REQ-2221: the connectors this organization offers, built by `provisa connector build`.
    connectors: list[ConnectorConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _stated_kinds_are_confirmed(self) -> "ProvisaConfig":
        # REQ-2371: a kind a configuration states is its author's, so it is stored confirmed; a
        # relationship stating none is given the suggested kind, unconfirmed.
        for rel in self.relationships:
            if rel.relation_kind is not None:
                rel.relation_kind_confirmed = True
        return self

    @model_validator(mode="after")
    def _connector_names_are_unique(self) -> "ProvisaConfig":
        repeated = repeated_connector_names(self.connectors)
        if repeated:
            raise ValueError(f"connector names used more than once: {repeated}")
        return self

    @model_validator(mode="after")
    def _assignments_source_fits_the_tenancy(self) -> "ProvisaConfig":
        from provisa.core.assignments_source import require_assignments_source

        require_assignments_source(self.multitenancy, self.auth.model_dump())
        return self

    @model_validator(mode="after")
    def _domains_form_a_tree(self) -> "ProvisaConfig":
        """REQ-1363: every parent a domain names is a domain of this config, and no domain is
        its own ancestor. The load fails naming the domain, or the domains of the cycle."""
        from provisa.security.domain_tree import parent_map, tree_problem

        problem = tree_problem(parent_map(d.model_dump() for d in self.domains))
        if problem is not None:
            raise ValueError(problem)
        return self

    @model_validator(mode="after")
    def _validate_regions(self) -> "ProvisaConfig":
        validate_regions(self)  # REQ-1922
        return self

    @model_validator(mode="after")
    def _native_sql_commands_run_on_their_source(self) -> "ProvisaConfig":  # REQ-1988
        """A source_query command holding native SQL is on a relational source that runs it, and
        its text, split in that source's dialect, names exactly its arguments."""
        from provisa.core.native_sql import BINDING_KEY, check_on_source

        types = {s.id: s.type.value for s in self.sources}
        for f in self.functions:
            if f.impl_kind != "source_query" or BINDING_KEY not in f.binding:
                continue
            if f.source_id not in types:
                raise ValueError(f"command {f.name!r}: its source {f.source_id!r} is not declared")
            check_on_source(
                f.name,
                f.source_id,
                types[f.source_id],
                f.binding,
                [a.name for a in f.arguments],
            )
        return self

    @model_validator(mode="after")
    def _commands_share_one_address_space(self) -> "ProvisaConfig":
        # REQ-1385: functions and webhooks are both commands, named in one address space.
        names = [f.name for f in self.functions] + [w.name for w in self.webhooks]
        seen: set[str] = set()
        dupes = sorted({n for n in names if n in seen or seen.add(n)})
        if dupes:
            raise ValueError(
                f"command names used more than once (functions and webhooks share one address "
                f"space): {dupes}"
            )
        return self

    @model_validator(mode="after")
    def _products_list_members_of_their_domain(self) -> "ProvisaConfig":
        # REQ-1634: a member joins only products of its own domain, and its name is read there. A
        # product listing a table or command this configuration declares only in another domain is
        # refused as it is read; one the configuration does not declare is held to the same rule
        # where the members are stored (data_product.set_members).
        tables: dict[str, list[Table]] = {}
        for t in self.tables:
            tables.setdefault(t.alias or t.table_name, []).append(t)
            tables.setdefault(f"{t.source_id}.{t.schema_name}.{t.table_name}", []).append(t)
        commands = {f.name: f for f in self.functions}
        for product in self.data_products:
            for name in product.tables:
                named = tables.get(name, [])
                for t in named_in_domain(named, product.domain_id, lambda t: t.domain_id):
                    if t.domain_id and t.domain_id != product.domain_id:
                        raise ValueError(
                            f"data product {product.id!r} lists table {name!r}, which is in domain "
                            f"{t.domain_id!r}; a product's members share its domain "
                            f"{product.domain_id!r}"
                        )
            for name in product.commands:
                f = commands.get(name)
                if f is not None and f.domain_id and f.domain_id != product.domain_id:
                    raise ValueError(
                        f"data product {product.id!r} lists command {name!r}, which is in domain "
                        f"{f.domain_id!r}; a product's members share its domain "
                        f"{product.domain_id!r}"
                    )
        return self

    @model_validator(mode="after")
    def _relationship_types_are_one_per_source_table(self) -> "ProvisaConfig":
        # REQ-388: a relationship's type (alias) names one edge of its source table; the model
        # store keeps it once per table (relationships_source_alias_unique).
        first: dict[tuple[str, str], str] = {}
        for rel in self.relationships:
            if not rel.alias:
                continue
            held = first.setdefault((rel.source_table_id, rel.alias), rel.id)
            if held != rel.id:
                raise ValueError(
                    f"relationships {held!r} and {rel.id!r} both have the type {rel.alias!r} "
                    f"from {rel.source_table_id!r}: a type names one relationship of its table"
                )
        return self

    @model_validator(mode="after")
    def _agent_names_are_unique(self) -> "ProvisaConfig":  # REQ-2465
        names = [a.name for a in self.agents]
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            raise ValueError(f"duplicate agent names: {twice}")
        return self

    @model_validator(mode="after")
    def _validate_metrics(self) -> "ProvisaConfig":
        # REQ-1317: metric names are unique. REQ-1318: view_metrics references resolve.
        seen: set[str] = set()
        dupes = [m.name for m in self.metrics if m.name in seen or seen.add(m.name)]
        if dupes:
            raise ValueError(f"duplicate metric names: {sorted(set(dupes))}")
        known = {m.name for m in self.metrics}
        offenders = [
            f"table {t.table_name} references unknown metric {name!r}"
            for t in self.tables
            if t.view_metrics
            for name in t.view_metrics.metrics
            if name not in known
        ]
        if offenders:
            raise ValueError("view_metrics: " + "; ".join(offenders))
        return self

    @model_validator(mode="before")
    @classmethod
    def _roles_state_their_domains(cls, data: Any) -> Any:
        """A role that omits ``domain_access`` fails the load BY NAME. There is no default: a
        missing list would have to be read as either every domain or none."""
        if isinstance(data, dict):
            for role in data.get("roles") or []:
                if isinstance(role, dict) and "domain_access" not in role:
                    raise ValueError(
                        f"role {role.get('id')!r} has no domain_access: a role must list at "
                        'least one domain, or "*" for all domains'
                    )
        return data

    @model_validator(mode="after")
    def _roles_list_a_domain(self, info: ValidationInfo) -> "ProvisaConfig":
        """A role is always one or more domains, or all (``rights.role_domain_problem``).

        An empty list reads no data, so it fails the load naming the role rather than loading a
        role that silently reaches nothing. A role with parents is held to the form's rule: a
        right no parent holds fails the load by name (REQ-2155), judged where every parent is a
        role of this config or a standard role.

        A configuration a file or an apply gives is judged here. The model the store already holds
        (``STORED_MODEL`` in the validation context, ``config_loader.parse_store_raw``) is not: the
        save paths refuse an empty list, and a stored role that nevertheless has none reaches
        nothing on every surface (REQ-1530: a role's domain_access is the limit of what it reaches;
        REQ-039: what a role may not see does not appear) -- one such row must not refuse the whole
        org's model.
        """
        if (info.context or {}).get(STORED_MODEL):
            return self
        from provisa.core.db import STANDARD_ROLES, standard_role_dicts
        from provisa.security import domain_tree
        from provisa.security.inheritance import parent_map, right_not_in_parents, role_chain
        from provisa.security.rights import role_domain_problem

        rows = {
            **{r.id: r.model_dump() for r in self.roles},
            **{r["id"]: r for r in standard_role_dicts()},
        }
        domain_parents = domain_tree.parent_map(d.model_dump() for d in self.domains)
        parents = parent_map(rows.values())
        for role in self.roles:
            problem = role_domain_problem(role.id, role.capabilities, set(role.domain_access))
            if problem is not None:
                raise ValueError(problem)
            if role.id in STANDARD_ROLES:
                continue
            try:
                chain = role_chain(role.id, parents)
            except ValueError:
                continue  # a cycle has its own rule and error, where roles flatten (REQ-1677)
            if not set(chain) <= set(rows):
                continue
            refused = right_not_in_parents(
                role.id,
                role.parents,
                role.capabilities,
                role.domain_access,
                role.residency_values,
                [rows[rid] for rid in chain],
                domain_parents,
            )
            if refused is not None:
                kind, right, why = refused
                raise ValueError(f"Role {role.id!r} cannot hold {kind} {right!r}: {why}")
        return self

    @model_validator(mode="after")
    def _federation_publishes_a_role_of_this_config(self) -> "ProvisaConfig":
        # REQ-259: the role whose schema the subgraph publishes is one this config defines.
        role = self.federation.sdl_role
        if self.federation.enabled and role not in {r.id for r in self.roles}:
            raise ValueError(f"federation.sdl_role {role!r} is not a role of this configuration")
        return self

    def placed_outside(self, domain: str) -> list[str]:  # REQ-433, REQ-1919
        """What this configuration places in a domain other than ``domain``, each by name with the
        domain it names. An object naming none is placed in the one domain, so it is not listed."""
        placed = [
            *((f"table {t.source_id}.{t.table_name}", t.domain_id) for t in self.tables),
            *((f"function {fn.name}", fn.domain_id) for fn in self.functions),
            *((f"webhook {wh.name}", wh.domain_id) for wh in self.webhooks),
            *((f"govdata_source {gd.id}", gd.domain_id) for gd in self.govdata_sources),
        ]
        return [f"{name}={held!r}" for name, held in placed if held and held != domain]

    @model_validator(mode="after")
    def _validate_domain_policy(self, info: ValidationInfo) -> "ProvisaConfig":
        # REQ-1327: the store's model is read under its org's own domain mode (its settings), so the
        # mode the deployment's file states does not judge it.
        if (info.context or {}).get(STORED_MODEL):
            return self
        # Inert when the feature is not engaged (use_domains absent).
        if self.naming.use_domains is None:
            return self
        if self.naming.use_domains is False:
            if self.domains:
                raise ValueError(
                    "naming.use_domains=false is mutually exclusive with a non-empty `domains:` list"
                )
            allowed = self.naming.default_domain
            offenders = self.placed_outside(allowed)
            if offenders:
                raise ValueError(
                    f"naming.use_domains=false permits only domain {allowed!r}; offending: "
                    + ", ".join(offenders)
                )
        return self
