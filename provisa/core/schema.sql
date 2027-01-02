-- Provisa config DB schema. V1: no migrations, this file is source of truth.

-- REQ-1921/1922: the stores an org keeps its data in, per region (a store is a connection URL,
-- a secret reference), and the platform regions the org selects with the store for each kind of
-- data there.
CREATE TABLE IF NOT EXISTS stores (
    id      TEXT PRIMARY KEY,
    url     TEXT NOT NULL,
    kind    TEXT,                           -- REQ-1922: the engine kind, on a region's engine store
    binding TEXT NOT NULL DEFAULT 'own' CHECK (binding IN ('own', 'copied', 'unbound'))  -- REQ-1491, REQ-1942
);
ALTER TABLE stores ADD COLUMN IF NOT EXISTS kind TEXT;
ALTER TABLE stores ADD COLUMN IF NOT EXISTS binding TEXT NOT NULL DEFAULT 'own' CHECK (binding IN ('own', 'copied', 'unbound'));

CREATE TABLE IF NOT EXISTS org_regions (
    id        TEXT PRIMARY KEY,
    engine    TEXT NOT NULL,
    replicas  TEXT NOT NULL,
    views     TEXT NOT NULL,
    cache     TEXT NOT NULL,
    state     TEXT NOT NULL,
    record    TEXT NOT NULL
);

-- REQ-1919: a configuration file seeds this model store once. The row is written when the seed
-- is applied (at the first start into an empty store, or by an admin's explicit apply); while it
-- exists, a restart, redeploy or reload never applies the file again.
CREATE TABLE IF NOT EXISTS model_seed (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    seeded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The layout this schema was given (provisa.core.db.layout_digest): written once schema.sql and
-- the audit schema have both run, and read before either runs again. A build that finds it
-- current runs no DDL beside a live runtime's reads.
CREATE TABLE IF NOT EXISTS schema_layout (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    digest  TEXT NOT NULL
);

-- REQ-1174: the secret the row ids of ops.usage_by_principal are digested with. Drawn once, here,
-- and never changed: a row's id is the same on every server. No view or ops table shows it.
CREATE TABLE IF NOT EXISTS usage_row_key (
    id   INTEGER PRIMARY KEY CHECK (id = 1),
    key  TEXT NOT NULL DEFAULT gen_random_uuid()::text
);
INSERT INTO usage_row_key (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS sources (
    id            TEXT PRIMARY KEY,
    type          TEXT NOT NULL,
    host          TEXT NOT NULL DEFAULT '',
    port          INTEGER NOT NULL DEFAULT 0,
    database      TEXT NOT NULL DEFAULT '',
    username      TEXT NOT NULL DEFAULT '',
    dialect       TEXT NOT NULL DEFAULT '',
    cache_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    cache_ttl     INTEGER,
    replicate   INTEGER,  -- REQ-826: when this source's tables are served from replicas; NULL = global threshold, -1 never, N hot, 0 always
    region      TEXT,     -- REQ-1921: the region the admin form starts its new tables in
    load_protected BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-1141: scheduled-refresh-only; query path never pulls the source
    off_peak_window TEXT,  -- REQ-1141: "HH:MM-HH:MM" maintenance window for the scheduler; NULL = no window gate
    off_peak_tz   TEXT NOT NULL DEFAULT 'UTC',  -- REQ-1141: IANA zone the off_peak_window is evaluated in
    max_live_concurrency INTEGER,  -- REQ-1909: cap on concurrent LIVE reads of this source; NULL = no cap
    sentinel_path TEXT,  -- REQ-1148: freshness marker URL (file/ftp/sftp/http(s))
    download_from TEXT,  -- REQ-2113: where a CSV or Parquet source's file is downloaded from (mount path, https, s3)
    freshness_gate BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-860: gate reads on the source's freshness decision
    change_signal TEXT NOT NULL DEFAULT 'ttl',  -- REQ-929/1149: source default change signal (ttl|probe|ttl_probe|native|debezium|kafka|signal)
    gql_naming_convention TEXT,
    federation_hints JSONB NOT NULL DEFAULT '{}',  -- connection extras the typed columns can't carry
    brand_setup   JSONB NOT NULL DEFAULT '{}',  -- REQ-1923: the values a branded source's setup was given
    path          TEXT,  -- file path or URL for file-based sources (csv, parquet, sqlite)
    -- REQ-1919: the rest of a source's settings. After the seed the model store alone owns the
    -- model, so everything a configuration can say about a source is held here.
    base_url        TEXT,  -- OpenAPI sources
    pool_min        INTEGER NOT NULL DEFAULT 1,
    pool_max        INTEGER NOT NULL DEFAULT 10,
    use_pgbouncer   BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-053
    pgbouncer_port  INTEGER NOT NULL DEFAULT 6432,  -- REQ-053
    producer_command JSONB,  -- REQ-861
    cache_catalog   TEXT,
    cache_schema    TEXT NOT NULL DEFAULT 'api_cache',
    approval_hook   BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-204/247
    is_system       BOOLEAN NOT NULL DEFAULT FALSE  -- a source Provisa runs for itself; not a target of Register table
    -- the password itself is never stored; password_ref below carries the reference that names it
);
ALTER TABLE sources ADD COLUMN IF NOT EXISTS replicate INTEGER;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS region TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS load_protected BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS off_peak_window TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS off_peak_tz TEXT NOT NULL DEFAULT 'UTC';
ALTER TABLE sources ADD COLUMN IF NOT EXISTS max_live_concurrency INTEGER;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS sentinel_path TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS download_from TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS freshness_gate BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS gql_naming_convention TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS brand_setup JSONB NOT NULL DEFAULT '{}';
ALTER TABLE sources ADD COLUMN IF NOT EXISTS base_url TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS pool_min INTEGER NOT NULL DEFAULT 1;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS pool_max INTEGER NOT NULL DEFAULT 10;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS use_pgbouncer BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS pgbouncer_port INTEGER NOT NULL DEFAULT 6432;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS producer_command JSONB;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS cache_catalog TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS cache_schema TEXT NOT NULL DEFAULT 'api_cache';
ALTER TABLE sources ADD COLUMN IF NOT EXISTS approval_hook BOOLEAN NOT NULL DEFAULT FALSE;

-- REQ-1695: the source's password as a SECRET REFERENCE. A literal typed into the Sources form is
-- put into the org vault and what lands here is the ${secret:NAME} naming it; a reference the
-- operator wrote themselves is stored verbatim. Empty means the source needs no password.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS password_ref TEXT NOT NULL DEFAULT '';

-- REQ-1491, REQ-1942: how this environment reaches -- a connection given in it (own), one copied from its parent
-- (copied), or nothing (unbound) -- the source's connection values. A copy between environments carries the
-- row and never the binding, and an empty value is not an absent one, so an unbound source is
-- MARKED rather than blanked and the query path refuses to dial whatever is local to the node.
-- ``synthetic``: bound to the environment's synthetic store by generating its model -- type and
-- connection; the ``synthetic`` column names the store schema, the tables generated there and the
-- type the model gives the source ({schema, tables, model_type}).
ALTER TABLE sources ADD COLUMN IF NOT EXISTS binding TEXT NOT NULL DEFAULT 'own' CHECK (binding IN ('own', 'copied', 'unbound', 'synthetic'));
-- REQ-1942: a sources table that predates ``synthetic`` kept the three-binding check (ADD COLUMN IF
-- NOT EXISTS leaves an existing column's constraint as it was), and generating a model refused it.
DO $$ BEGIN
    ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_binding_check;
    ALTER TABLE sources ADD CONSTRAINT sources_binding_check
        CHECK (binding IN ('own', 'copied', 'unbound', 'synthetic'));
END $$;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS synthetic JSONB;
-- REQ-2248: deleting a source that holds no live table retires it, as a table is retired: why
-- (status_reason), who (status_by) and when (status_at). Its row is kept under a key of its own
-- and retired_id holds the id it had while live, so that id is free for reuse.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS retired_id TEXT;
-- REQ-1921: withdrawn -- out of production while set: its tables serve no role, no engine
-- attaches it, none of its tables keeps a replica; its definition, grants and relationships stay.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS withdrawn BOOLEAN NOT NULL DEFAULT FALSE;
-- REQ-2262: what became of each step of the source's setup ({tables, relationships, query,
-- decided_at}), shared by every user and environment; empty = nothing decided yet.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS setup_outcomes JSONB NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS domains (
    id            TEXT PRIMARY KEY,
    description   TEXT NOT NULL DEFAULT '',
    graphql_alias TEXT,
    -- REQ-1363: the domain this one sits under; NULL = no parent. No foreign key (see
    -- schema_org.domains): the model store holds the tree.
    parent_domain_id TEXT
);
ALTER TABLE domains ADD COLUMN IF NOT EXISTS parent_domain_id TEXT;
ALTER TABLE domains ADD COLUMN IF NOT EXISTS graphql_alias TEXT;
-- REQ-2248: deleting a domain that holds no live table retires it, as a table is retired: why
-- (status_reason), who (status_by) and when (status_at). Its row is kept under a key of its own
-- and retired_id holds the id it had while live, so that id is free for reuse.
ALTER TABLE domains ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE domains ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE domains ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE domains ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE domains ADD COLUMN IF NOT EXISTS retired_id TEXT;

-- Seed default (no-domain) row so domain_id='' is always a valid FK target
INSERT INTO domains (id, description) VALUES ('', 'No domain')
ON CONFLICT (id) DO NOTHING;

-- Seed built-in system metadata domain
INSERT INTO domains (id, description) VALUES ('meta', 'System metadata')
ON CONFLICT (id) DO NOTHING;

-- Seed built-in operational telemetry domain. A system domain needs no steward (REQ-2219,
-- amended 2026-11-23: system domains are exempt from the REQ-609 steward gate).
INSERT INTO domains (id, description) VALUES ('ops', 'Operational telemetry')
ON CONFLICT (id) DO NOTHING;

-- REQ-2163: the ontology system schema (the glossary's definitions). Its GraphQL alias is stored:
-- the computed one, "o", is ops's.
INSERT INTO domains (id, description, graphql_alias) VALUES ('ontology', 'System ontology', 'ont')
ON CONFLICT (id) DO NOTHING;

-- REQ-2281: the Entities domain, in every org. Owned like any domain and held by ordinary rights
-- (no capability opens it): an org that does not want entities grants nobody rights there. Each
-- entity's hub is a governed table of this domain.
INSERT INTO domains (id, description) VALUES ('entities', 'Entities')
ON CONFLICT (id) DO NOTHING;


-- REQ-1634: a data product groups tables within a single domain for governed publication.
-- REQ-1634: fields aligned to the ODPS (Open Data Product Standard) metamodel where Provisa
-- already has the underlying source of truth -- team_role resolves to individuals via the
-- existing role machinery (OwnerResolutionInline); its owners are people, each holding a
-- data_product_owner entitlement row naming it (REQ-2219); tags/authoritativeDefinitions/
-- inputPorts are derived from existing tag assignments/glossary/lineage rather than stored here,
-- and support stays prose. REQ-2180: its contracts are derived from its offers
-- (data_product_offer_contracts); what they share (freshness, support) is written once here.
CREATE TABLE IF NOT EXISTS data_products (
    id            TEXT PRIMARY KEY,
    domain_id     TEXT NOT NULL REFERENCES domains(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    team_role     TEXT,
    purpose       TEXT NOT NULL DEFAULT '',
    limitations   TEXT NOT NULL DEFAULT '',
    usage         TEXT NOT NULL DEFAULT '',
    version       TEXT,
    -- REQ-1634 STATUS: draft, live, deprecated or retired, each asserted by an action.
    status        TEXT NOT NULL DEFAULT 'draft',
    status_reason TEXT,
    retire_on     DATE,
    status_by     TEXT,
    status_at     TIMESTAMPTZ,
    successor_id  TEXT REFERENCES data_products(id) ON DELETE SET NULL,
    support       TEXT,
    support_contact TEXT,
    custom_properties JSONB NOT NULL DEFAULT '{}',
    -- REQ-2118: when the product was created (ODPS productCreatedTs); set on insert only.
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- REQ-2219: who created it, set on insert only; it grants nothing.
    created_by    TEXT,
    -- REQ-2180: how fresh every contract of the product promises its data, written once on the
    -- product: a read trails its source by at most this many seconds; NULL: each dataset's own.
    freshness     INTEGER,
    -- REQ-2180 (amended 2026-11-14, THE ASK ROW IS THE OWNER'S LIST): the questions its owner
    -- wrote on it, in order, each {question, query}.
    questions     JSONB NOT NULL DEFAULT '[]'
);
ALTER TABLE data_products ADD COLUMN IF NOT EXISTS questions JSONB NOT NULL DEFAULT '[]';
ALTER TABLE data_products ADD COLUMN IF NOT EXISTS freshness INTEGER;
ALTER TABLE data_products ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();

ALTER TABLE data_products ADD COLUMN IF NOT EXISTS created_by TEXT;

-- REQ-1634: added to a table that predates them.
DO $$ BEGIN
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS team_role TEXT;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT '';
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS limitations TEXT NOT NULL DEFAULT '';
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS usage TEXT NOT NULL DEFAULT '';
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS version TEXT;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'draft';
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS status_reason TEXT;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS retire_on DATE;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS status_by TEXT;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS successor_id TEXT REFERENCES data_products(id) ON DELETE SET NULL;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS support TEXT;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS support_contact TEXT;
    ALTER TABLE data_products ADD COLUMN IF NOT EXISTS custom_properties JSONB NOT NULL DEFAULT '{}';
END $$;

CREATE TABLE IF NOT EXISTS naming_rules (
    id          SERIAL PRIMARY KEY,
    pattern     TEXT NOT NULL,
    replacement TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS registered_tables (
    id          SERIAL PRIMARY KEY,
    source_id   TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    domain_id   TEXT NOT NULL REFERENCES domains(id) ON DELETE CASCADE,
    schema_name TEXT NOT NULL,
    table_name  TEXT NOT NULL,
    alias       TEXT,
    root_fields JSONB NOT NULL DEFAULT '{}',  -- REQ-194, REQ-627: Hasura custom root field -> its name
    log         JSONB,  -- REQ-2451: the log it holds: {kind, describes, mapping}; NULL = none of its own
    description TEXT,
    cache_ttl   INTEGER,
    role_ttl    JSONB NOT NULL DEFAULT '{}',  -- REQ-1907: role -> TTL seconds; effective = max(cache_ttl, role_ttl)
    replicate   INTEGER,  -- REQ-826: NULL = inherit source; -1 never, N > 0 once it passes N statements per interval, 0 always
    region      TEXT,     -- REQ-1921: the org region its data lives in; NULL = no region
    -- REQ-1921: withdrawn -- out of production while set: serves no role, attached by no engine,
    -- keeps no replica; its definition, grants and relationships stay. Put back by one action,
    -- naming a region: the waypoint of a move between regions.
    withdrawn   BOOLEAN NOT NULL DEFAULT FALSE,
    load_protected BOOLEAN,  -- REQ-1141: NULL = inherit source; overrides scheduled-refresh-only load protection
    off_peak_window TEXT,    -- REQ-1141: per-table "HH:MM-HH:MM" window override; NULL = inherit source
    off_peak_tz TEXT,        -- REQ-1141: per-table window zone override; NULL = inherit source
    pagination  JSONB,       -- REQ-318: how the table is read page by page; NULL = not paged here
    arguments   JSONB,       -- REQ-2061: its source's parameters fixed for every read; NULL = none
    landing_filter TEXT,     -- REQ-2062: predicate over its own columns, applied when its replica lands
    freshness_gate BOOLEAN,  -- REQ-860: NULL = inherit source; overrides whether its reads are guaranteed fresh
    read_wait   INTEGER,     -- REQ-2224: a read with nothing landed: NULL = the request timeout; N > 0 = waits up to N s; 0 = answers no rows and requests the landing
    gql_naming_convention TEXT,
    watermark_column TEXT,
    change_signal TEXT,  -- REQ-929: override source change signal; NULL = inherit
    probe_query TEXT,    -- REQ-929: source-native freshness probe for change_signal in {probe, ttl_probe}
    probe_type TEXT,     -- REQ-982: input-probe method; NULL = resolve per source class
    freshness_command TEXT,  -- REQ-858: the command its freshness is asked of
    mv_debounce_quiet     DOUBLE PRECISION NOT NULL DEFAULT 0,  -- MV NRT debounce quiet window (s)
    mv_debounce_max_delay DOUBLE PRECISION NOT NULL DEFAULT 5,  -- MV NRT debounce max delay (s)
    push_debounce_quiet     DOUBLE PRECISION NOT NULL DEFAULT 0,  -- REQ-1733: CDC push-source debounce quiet window (s)
    push_debounce_max_delay DOUBLE PRECISION NOT NULL DEFAULT 5,  -- REQ-1733: CDC push-source debounce max delay (s)
    mv_consistency TEXT NOT NULL DEFAULT 'shared',  -- REQ-879: shared (fleet-coordinated) | distributed (per-instance)
    mv_preprocess TEXT,  -- REQ-957: inline preprocess(rows, ctx) hook source; NULL = identity
    mv_hold_on_failing_checks BOOLEAN NOT NULL DEFAULT false,  -- REQ-2133: built-in preflight
    business_key JSONB,  -- REQ-2109: columns identifying the same thing across versions
    valid_time TEXT,  -- REQ-2109: the column holding the date the business gives the record
    recorded_time TEXT,  -- REQ-2109: the column holding when this version was entered or changed
    mv_persist TEXT NOT NULL DEFAULT 'replace',  -- REQ-965: replace | append | upsert
    mv_primary_key JSONB,  -- REQ-970: row identity (required for upsert / incremental)
    mv_incremental BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-969: incremental maintenance
    mv_rebuild_every INTEGER,  -- REQ-2249: seconds between whole rebuilds of a view kept by @change
    mv_calendar TEXT,  -- REQ-962: periodic-snapshot calendar name (NULL = not periodic)
    mv_grain TEXT,  -- REQ-962/1168: nesting grain ('daily'..'annual') or nth-weekday ('3WE'/'LFR')
    mv_allowed_lateness DOUBLE PRECISION NOT NULL DEFAULT 0,  -- REQ-961: seal-deadline slack (s)
    mv_expected_events JSONB,  -- REQ-961: preflight freshness contract (NULL = all lineage inputs)
    mv_business_day_grain BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-962: gate windows to business days
    unique_constraints JSONB NOT NULL DEFAULT '[]',  -- REQ-1093: table-level UNIQUE constraints
    computed_columns JSONB NOT NULL DEFAULT '[]',  -- REQ-2378: [{name, expression}] over the row's own columns
    modeling_role TEXT,     -- REQ-1320: 'dimension' | 'fact' | NULL (entity/fact lowering metadata)
    modeling_history TEXT,  -- REQ-1320: originating entity history mode ('scd2' | 'snapshot' | NULL)
    view_metrics JSONB,     -- REQ-1318: declarative metric-view spec {metrics, dimensions, filters}; view_sql holds the generated SELECT
    golden_record JSONB,    -- REQ-2281: {entity, made_by, made_at, columns} of a view adopting an entity's golden records
    granted_roles JSONB,    -- REQ-2281: the roles an entity view was granted at its last sync; NULL for every other table
    generated_kind TEXT,    -- REQ-1443: what Provisa generated the view as (core.derived_tags.GENERATED_KINDS); NULL for every other table
    -- REQ-1919: the rest of a table's settings, held here so the store alone owns the model.
    approval_hook BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-204/247
    -- REQ-2281: in the canonical MDM crosswalk table's shape; every entity build reads it
    mdm_mapping BOOLEAN NOT NULL DEFAULT FALSE,
    hot           BOOLEAN,  -- NULL = auto-detect
    promotions    JSONB NOT NULL DEFAULT '[]',  -- REQ-119
    query_template TEXT,  -- REQ-1668/1683: neo4j / sparql tables
    relay_pagination BOOLEAN,  -- NULL = inherit
    -- REQ-2249: the code resolver set this view is the bridge of (its id), else NULL. The set's
    -- objects are changed and retired together, through the set.
    code_resolver TEXT,
    -- REQ-2248: deleting it retires it -- the row, its name and its file are kept, out of
    -- service, with why (status_reason), who (status_by) and when (status_at), as a term's.
    retired       BOOLEAN NOT NULL DEFAULT FALSE,
    status_reason TEXT,
    status_by     TEXT,
    status_at     TIMESTAMPTZ,
    -- REQ-413: when it was registered; an upsert by identity keeps it.
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_id, schema_name, table_name)
);
-- REQ-2248: the retirement columns, for a table created before them.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS role_ttl JSONB NOT NULL DEFAULT '{}';
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS replicate INTEGER;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS region TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS withdrawn BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS load_protected BOOLEAN;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS off_peak_window TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS off_peak_tz TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS pagination JSONB;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS arguments JSONB;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS landing_filter TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS computed_columns JSONB NOT NULL DEFAULT '[]';  -- REQ-2378
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS gql_naming_convention TEXT;
-- REQ-194, REQ-627: Hasura custom root field -> its name.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS root_fields JSONB NOT NULL DEFAULT '{}';
-- REQ-2451: the log a table holds.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS log JSONB;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_hold_on_failing_checks BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS approval_hook BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mdm_mapping BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS hot BOOLEAN;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS promotions JSONB NOT NULL DEFAULT '[]';
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS query_template TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS relay_pagination BOOLEAN;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_rebuild_every INTEGER;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS code_resolver TEXT;
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE TABLE IF NOT EXISTS table_columns (
    id          SERIAL PRIMARY KEY,
    table_id    INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    column_name TEXT NOT NULL,
    visible_to  JSONB NOT NULL DEFAULT '[]',
    alias       TEXT,
    description TEXT,
    path        TEXT,
    data_type   TEXT,
    masks        JSONB NOT NULL DEFAULT '[]',  -- REQ-2059: the ordered mask list
    is_primary_key BOOLEAN NOT NULL DEFAULT FALSE,
    not_null BOOLEAN NOT NULL DEFAULT FALSE,
    epoch_unit   TEXT,  -- REQ-1908: epoch-number storage unit of a temporal column
    -- REQ-1965: the hidden attributes of a natively array/struct/map column, from its source
    array_depth  INTEGER NOT NULL DEFAULT 0,
    element_type TEXT,
    native_type  TEXT,
    native_platform TEXT,  -- whose spelling native_type is
    listed_type  TEXT,  -- REQ-2320: the source's own type, as last recorded; data_type is the model's
    listed_by    TEXT,  -- REQ-2320: the engine that listed listed_type; NULL: the source itself
    subtype      TEXT,  -- REQ-2171: the subtype the column was registered as; data_type is its base
    fake         TEXT,  -- REQ-1494: the column's kind of fake, as declared
    fake_stable  BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-1494
    fake_stable_version INTEGER,  -- REQ-1494: the portable definition version a stable fake is pinned to
    synthetic_rule TEXT,  -- REQ-1494, REQ-1939: laid over the fake, for synthetic generation
    rules_from JSONB,  -- REQ-1922: the source columns a materialized view's column's rules were copied from
    fake_why JSONB,  -- REQ-2094: why the column's fake and synthetic rule are what they are
    embedding    BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-421, REQ-1919
    embedding_model TEXT,  -- REQ-421
    embedding_source_column TEXT,  -- REQ-421
    encrypted    BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-1919: surfaced as @encrypted
    -- REQ-2248: deleting it retires it -- the row, its name and its file are kept, out of
    -- service, with why (status_reason), who (status_by) and when (status_at), as a term's.
    retired       BOOLEAN NOT NULL DEFAULT FALSE,
    status_reason TEXT,
    status_by     TEXT,
    status_at     TIMESTAMPTZ,
    UNIQUE (table_id, column_name)
);
-- REQ-2248: the retirement columns, for a table created before them.
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS masks JSONB NOT NULL DEFAULT '[]';
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS not_null BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS epoch_unit TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS array_depth INTEGER NOT NULL DEFAULT 0;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS element_type TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS native_type TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS native_platform TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS listed_type TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS listed_by TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS subtype TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS fake TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS fake_stable BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS fake_stable_version INTEGER;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS synthetic_rule TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS fake_why JSONB;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS embedding BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS embedding_model TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS embedding_source_column TEXT;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS encrypted BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS rules_from JSONB;

-- REQ-1387 (amended 2026-11-14): each registered table or column missing at its source, which the
-- model keeps with its links, raised as a finding by Context Health until it is back. column_name
-- '' is the table itself. Mirrors schema_org.source_losses.
CREATE TABLE IF NOT EXISTS source_losses (
    table_id    INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    column_name TEXT NOT NULL,
    found_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (table_id, column_name)
);

-- Migration: add alias/description columns if missing
DO $$ BEGIN
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS alias TEXT;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS description TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS alias TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS description TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS path TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS native_filter_type TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS native_filter_required BOOLEAN;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS required_by_steward BOOLEAN NOT NULL DEFAULT FALSE;  -- REQ-1986
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS data_type TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS is_primary_key BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS is_foreign_key BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS is_alternate_key BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS object_fields JSONB NOT NULL DEFAULT '[]';
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'domain';
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS gql_selection TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS gql_object_type TEXT;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS gql_is_list BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS domain_id TEXT REFERENCES domains(id) ON DELETE CASCADE;
    -- Backfill existing rows from the owning table's domain_id (registration now sets it going forward).
    UPDATE table_columns tc SET domain_id = rt.domain_id
        FROM registered_tables rt WHERE rt.id = tc.table_id AND tc.domain_id IS NULL;
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS cache_enabled BOOLEAN NOT NULL DEFAULT TRUE;
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS cache_ttl INTEGER;
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS path TEXT;
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS allowed_domains JSONB NOT NULL DEFAULT '[]';
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS mapping JSONB NOT NULL DEFAULT '{}';
    -- Connection extras the typed columns cannot carry (warehouse account/http_path, remote-schema
    -- override, Exasol server-certificate fingerprint) — Source.federation_hints.
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS federation_hints JSONB NOT NULL DEFAULT '{}';
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS cdc JSONB;  -- REQ-824: source-level CDC transport
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS change_signal TEXT NOT NULL DEFAULT 'ttl';  -- REQ-929
    ALTER TABLE sources ADD COLUMN IF NOT EXISTS is_system BOOLEAN NOT NULL DEFAULT FALSE;  -- a source Provisa runs for itself
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS cache_ttl INTEGER;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS read_wait INTEGER;  -- REQ-2224
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS freshness_gate BOOLEAN;  -- REQ-860
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS watermark_column TEXT;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS change_signal TEXT;  -- REQ-929
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS probe_query TEXT;  -- REQ-929
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS probe_type TEXT;  -- REQ-982
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS freshness_command TEXT;  -- REQ-858
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS unique_constraints JSONB NOT NULL DEFAULT '[]';  -- REQ-1093
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS view_sql TEXT;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS dq_contract TEXT;  -- REQ-1443
    -- REQ-1443 clause 10: the contract's checks, parsed at registration, for the meta dq_rules.
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS dq_rules JSONB;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS profiler_source_id TEXT;  -- REQ-1934
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS materialize BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS row_materialize BOOLEAN NOT NULL DEFAULT FALSE;  -- REQ-1865
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS file_glob TEXT;  -- REQ-788
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS source_file_column TEXT;  -- REQ-788
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS table_format TEXT;  -- REQ-1981
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS source_definition TEXT;  -- REQ-2230
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS import_set TEXT;  -- REQ-1954
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS delta JSONB;  -- REQ-874
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_refresh_interval INTEGER NOT NULL DEFAULT 300;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_debounce_quiet DOUBLE PRECISION NOT NULL DEFAULT 0;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_debounce_max_delay DOUBLE PRECISION NOT NULL DEFAULT 5;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS push_debounce_quiet DOUBLE PRECISION NOT NULL DEFAULT 0;  -- REQ-1733
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS push_debounce_max_delay DOUBLE PRECISION NOT NULL DEFAULT 5;  -- REQ-1733
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_consistency TEXT NOT NULL DEFAULT 'shared';  -- REQ-879
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_preprocess TEXT;  -- REQ-957
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS business_key JSONB;  -- REQ-2109
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS valid_time TEXT;  -- REQ-2109
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS recorded_time TEXT;  -- REQ-2109
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_persist TEXT NOT NULL DEFAULT 'replace';  -- REQ-965
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_primary_key JSONB;  -- REQ-970
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_incremental BOOLEAN NOT NULL DEFAULT FALSE;  -- REQ-969
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_calendar TEXT;  -- REQ-962
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_grain TEXT;  -- REQ-962/1168
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_allowed_lateness DOUBLE PRECISION NOT NULL DEFAULT 0;  -- REQ-961
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_expected_events JSONB;  -- REQ-961
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS mv_business_day_grain BOOLEAN NOT NULL DEFAULT FALSE;  -- REQ-962
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS modeling_role TEXT;  -- REQ-1320
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS modeling_history TEXT;  -- REQ-1320
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS view_metrics JSONB;  -- REQ-1318
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS golden_record JSONB;  -- REQ-2281
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS granted_roles JSONB;  -- REQ-2281
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS generated_kind TEXT;  -- REQ-1443
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS enable_aggregates BOOLEAN NOT NULL DEFAULT TRUE;  -- REQ-2400
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS enable_group_by BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS live JSONB;
END $$;

CREATE TABLE IF NOT EXISTS relationships (
    id               TEXT PRIMARY KEY,
    source_table_id  INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    target_table_id  INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    source_column    TEXT NOT NULL,
    target_column    TEXT NOT NULL,
    cardinality      TEXT NOT NULL CHECK (cardinality IN ('many-to-one', 'one-to-many', 'one-to-one')),
    materialize      BOOLEAN NOT NULL DEFAULT FALSE,
    refresh_interval INTEGER NOT NULL DEFAULT 300,
    -- REQ-1132: opt this edge OUT of discovery — its target table's metadata is not exposed to a role
    -- that reaches the target only via this relationship (a sensitive target behind an innocuous edge).
    hide_target_meta BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-2141: the rows this edge joins are the same entity (both tables grounded in one class
    -- term, joined one-to-one on a key of each; repositories/identity.py holds the rule).
    same_entity      BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-2371: what the edge means (amended 2026-12-03, four kinds for inference). 'identity':
    -- the referencing column names the same thing the referenced column names (billing.customer_id
    -- naming the customer crm.customers.id names); 'lookup': many-to-one onto the referenced key,
    -- the referenced row a value of the referencing row (a status code to its label);
    -- 'hierarchical': the one side's row is the parent of the many side's; 'related': two
    -- different things. Suggested when the relationship is created
    -- (repositories/relationship_kind.py) until a steward confirms or changes it;
    -- relation_kind_confirmed says a steward has.
    relation_kind    TEXT NOT NULL CHECK (relation_kind IN ('identity', 'lookup', 'hierarchical', 'related')),
    relation_kind_confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    -- The Cypher type name a steward pinned on this edge; also what the 'fixed' junction
    -- nomination below reads, which is why it is declared here rather than added by the
    -- ALTER block that follows.
    alias            TEXT,
    -- REQ-1586: junction declaration. via_table_id names an associative table this edge traverses
    -- through; its two foreign keys are via_source_column (joined to source_column) and
    -- via_target_column (joined to target_column). Each is a comma-separated ordered column list,
    -- so a composite key is mapped by listing its columns in order and pairing them positionally. via_type_column/via_type_value discriminate a
    -- junction that carries several relationship types — one row declares one exposed type.
    -- All five null = an ordinary single-hop edge.
    via_table_id      INTEGER REFERENCES registered_tables(id) ON DELETE CASCADE,
    via_source_column TEXT,
    via_target_column TEXT,
    via_type_column   TEXT,
    via_type_value    TEXT,
    -- REQ-1586: where this edge's Cypher type name comes from. 'column' = the discriminator value
    -- in via_type_value; 'table' = the junction table's own name; 'fixed' = the alias pinned on
    -- this row. All three are upper-snake-cased before they are exposed, so a junction edge names
    -- itself the same way every other relationship type does.
    via_label_source  TEXT CHECK (via_label_source IN ('column', 'table', 'fixed')),
    -- REQ-2099: the target table's parameters this edge feeds, {parameter: source column}. A join
    -- to a parameterized target (a code table) over this edge calls it with the source's values.
    parameters        JSONB NOT NULL DEFAULT '{}',
    -- REQ-2249: the code resolver set this relationship belongs to (its id), else NULL. The set's
    -- objects are changed and retired together, through the set.
    code_resolver     TEXT,
    -- REQ-2248: deleting it retires it -- the row, its name and its file are kept, out of
    -- service, with why (status_reason), who (status_by) and when (status_at), as a term's.
    retired       BOOLEAN NOT NULL DEFAULT FALSE,
    status_reason TEXT,
    status_by     TEXT,
    status_at     TIMESTAMPTZ,
    CONSTRAINT relationships_via_complete CHECK (
        (via_table_id IS NULL AND via_source_column IS NULL AND via_target_column IS NULL
         AND via_label_source IS NULL)
        OR (via_table_id IS NOT NULL AND via_source_column IS NOT NULL AND via_target_column IS NOT NULL
            AND via_label_source IS NOT NULL)
    ),
    -- REQ-1586: each nomination needs the thing it names. 'column' reads via_type_value, 'fixed'
    -- reads the pinned alias; 'table' needs neither because the junction table is already named.
    CONSTRAINT relationships_via_label_source_complete CHECK (
        via_label_source IS NULL
        OR (via_label_source = 'column' AND via_type_value IS NOT NULL)
        OR (via_label_source = 'fixed' AND alias IS NOT NULL)
        OR via_label_source = 'table'
    ),
    CONSTRAINT relationships_via_type_pairs CHECK (
        (via_type_column IS NULL AND via_type_value IS NULL)
        OR (via_type_column IS NOT NULL AND via_type_value IS NOT NULL AND via_table_id IS NOT NULL)
    )
);
-- REQ-2248: the retirement columns, for a table created before them.
ALTER TABLE relationships ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE relationships ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE relationships ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE relationships ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE relationships ADD COLUMN IF NOT EXISTS hide_target_meta BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE relationships ADD COLUMN IF NOT EXISTS parameters JSONB NOT NULL DEFAULT '{}';
ALTER TABLE relationships ADD COLUMN IF NOT EXISTS code_resolver TEXT;

-- Migration: add materialize columns if missing
DO $$ BEGIN
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS materialize BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS refresh_interval INTEGER NOT NULL DEFAULT 300;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS target_function_name TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS function_arg TEXT;
    ALTER TABLE relationships ALTER COLUMN target_table_id DROP NOT NULL;
    ALTER TABLE relationships ALTER COLUMN target_column DROP NOT NULL;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS alias TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS graphql_alias TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS disable_cypher BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS source_json_key TEXT;
    -- REQ-020: versioning, and re-review flag for join-field schema changes. Its owners are
    -- people holding relationship_owner entitlement rows naming it (REQ-2219).
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS needs_review BOOLEAN NOT NULL DEFAULT FALSE;
    -- REQ-1586: the junction declaration reaches a relationships table that predates it.
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS via_table_id INTEGER
        REFERENCES registered_tables(id) ON DELETE CASCADE;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS via_source_column TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS via_target_column TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS via_type_column TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS via_type_value TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS via_label_source TEXT;
    -- REQ-2141: the same-entity flag reaches a relationships table that predates it.
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS same_entity BOOLEAN NOT NULL DEFAULT FALSE;
    -- REQ-351: the effective names a relationship is served under, derived once and stored
    -- (core.relationship_names), so the meta domain reads what the admin API and Cypher use.
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS cypher_type TEXT;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS graphql_field TEXT;
    -- REQ-2371: the kind reaches a relationships table that predates it as a nullable column; a row
    -- laid out before it has none until relationship_kind.suggest_unstated gives it the suggested kind,
    -- and db.py then sets NOT NULL (the CREATE above declares it NOT NULL for a new plane). No DEFAULT:
    -- the kind is never invented here.
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS relation_kind TEXT
        CHECK (relation_kind IN ('identity', 'lookup', 'hierarchical', 'related'));
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS relation_kind_confirmed BOOLEAN NOT NULL DEFAULT FALSE;
END $$;

-- REQ-2371 (amended 2026-12-03, four kinds for inference): association split into hierarchical
-- and related, and lookup joined them. A relationships table whose check predates them: a
-- confirmed association is related (a steward said the two rows are different things), and a
-- suggested one is emptied, so relationship_kind.suggest_unstated suggests it again by the four
-- kinds' rule and db.py then restores NOT NULL.
DO $$ BEGIN
    ALTER TABLE relationships DROP CONSTRAINT IF EXISTS relationships_relation_kind_check;
    ALTER TABLE relationships ALTER COLUMN relation_kind DROP NOT NULL;
    UPDATE relationships SET relation_kind = 'related'
        WHERE relation_kind = 'association' AND relation_kind_confirmed;
    UPDATE relationships SET relation_kind = NULL WHERE relation_kind = 'association';
    ALTER TABLE relationships ADD CONSTRAINT relationships_relation_kind_check
        CHECK (relation_kind IN ('identity', 'lookup', 'hierarchical', 'related'));
END $$;

-- REQ-1586: the junction CHECKs the CREATE TABLE above declares, for a table that predates them.
-- One block each: a constraint already present must not skip the ones after it.
DO $$ BEGIN
    ALTER TABLE relationships ADD CONSTRAINT relationships_via_label_source_check
        CHECK (via_label_source IN ('column', 'table', 'fixed'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    ALTER TABLE relationships ADD CONSTRAINT relationships_via_complete CHECK (
        (via_table_id IS NULL AND via_source_column IS NULL AND via_target_column IS NULL
         AND via_label_source IS NULL)
        OR (via_table_id IS NOT NULL AND via_source_column IS NOT NULL AND via_target_column IS NOT NULL
            AND via_label_source IS NOT NULL)
    );
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    ALTER TABLE relationships ADD CONSTRAINT relationships_via_label_source_complete CHECK (
        via_label_source IS NULL
        OR (via_label_source = 'column' AND via_type_value IS NOT NULL)
        OR (via_label_source = 'fixed' AND alias IS NOT NULL)
        OR via_label_source = 'table'
    );
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    ALTER TABLE relationships ADD CONSTRAINT relationships_via_type_pairs CHECK (
        (via_type_column IS NULL AND via_type_value IS NULL)
        OR (via_type_column IS NOT NULL AND via_type_value IS NOT NULL AND via_table_id IS NOT NULL)
    );
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Uniqueness constraint: one alias per (source_table, alias) pair
DO $$ BEGIN
    ALTER TABLE relationships ADD CONSTRAINT relationships_source_alias_unique
        UNIQUE (source_table_id, alias);
EXCEPTION WHEN duplicate_table THEN NULL;
END $$;

-- REQ-1865: one-to-one joined the cardinality check after relationships existed.
ALTER TABLE relationships DROP CONSTRAINT IF EXISTS relationships_cardinality_check;
ALTER TABLE relationships ADD CONSTRAINT relationships_cardinality_check
    CHECK (cardinality IN ('many-to-one', 'one-to-many', 'one-to-one'));

CREATE TABLE IF NOT EXISTS roles (
    id              TEXT PRIMARY KEY,
    -- REQ-2080: what the role is for; required on every write. A standard role's is written by
    -- db.assert_standard_roles (REQ-2155).
    description     TEXT NOT NULL DEFAULT '',
    capabilities    JSONB NOT NULL DEFAULT '[]',
    -- REQ-1602: rights this role does NOT hold, whose surfaces are shown to it anyway -- disabled,
    -- and badged with what they are. The sandbox (REQ-2155) demonstrates what org_admin holds and
    -- it does not, and a feature that is simply absent demonstrates nothing.
    -- A right may never appear in both lists; the holder of a right needs no explanation of it.
    demonstrated    JSONB NOT NULL DEFAULT '[]',
    domain_access   JSONB NOT NULL DEFAULT '[]',
    -- REQ-1921: with data_residency, the region values the grant covers (regions, "no_region").
    residency_values JSONB NOT NULL DEFAULT '[]',
    -- REQ-1682: the role's constant session values {name: value}, what
    -- current_setting('provisa.<name>') reads when the request binds nothing of that name.
    session_vars    JSONB NOT NULL DEFAULT '{}',
    rate_limit      JSONB,  -- REQ-1174: per-role rate + burst; mirrors schema_org.roles.rate_limit
    -- REQ-2155: the roles this one inherits from, in declared order; its capabilities are the
    -- union of its own and every ancestor's (security.inheritance). Mirrors schema_org.roles.parents.
    parents         JSONB NOT NULL DEFAULT '[]',
    max_rows        INTEGER,  -- REQ-005: the role's result-size ceiling; NULL = none of its own
    -- A grant of this role unused for this many days is removed (auth.role_grants); NULL = never.
    inactivity_days INTEGER,
    relationship_guard BOOLEAN NOT NULL DEFAULT TRUE,  -- REQ-1919: held so the store owns it
    -- REQ-2219: what a holder gets with no list, {kind: [identifier, ...]}, written from
    -- domain_access when that is set; narrowed afterwards. Absent kinds are the whole role.
    default_entitlements JSONB
);
ALTER TABLE roles ADD COLUMN IF NOT EXISTS residency_values JSONB NOT NULL DEFAULT '[]';
ALTER TABLE roles ADD COLUMN IF NOT EXISTS session_vars JSONB NOT NULL DEFAULT '{}';
ALTER TABLE roles ADD COLUMN IF NOT EXISTS parents JSONB NOT NULL DEFAULT '[]';
ALTER TABLE roles ADD COLUMN IF NOT EXISTS max_rows INTEGER;
ALTER TABLE roles ADD COLUMN IF NOT EXISTS relationship_guard BOOLEAN NOT NULL DEFAULT TRUE;

-- REQ-2080: the seed below writes each seeded role's description before add_missing_columns runs,
-- so a roles table made before the column existed needs it here first.
ALTER TABLE roles ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
ALTER TABLE roles ADD COLUMN IF NOT EXISTS inactivity_days INTEGER;
ALTER TABLE roles ADD COLUMN IF NOT EXISTS default_entitlements JSONB;

-- REQ-2219: the entitlement store. Append-only: a change appends a row whose valid_from ends the
-- row before it for the same principal, role, kind and capability; ``removed`` ends it with none.
-- principal is NULL on a role's own rows (source role).
CREATE TABLE IF NOT EXISTS entitlements (
    id           BIGSERIAL PRIMARY KEY,
    source       TEXT NOT NULL CHECK (source IN ('idp', 'provisa', 'role')),
    principal    TEXT,
    role_id      TEXT NOT NULL,
    kind         TEXT NOT NULL,
    capability   TEXT,
    identifiers  JSONB NOT NULL DEFAULT '[]',
    removed      BOOLEAN NOT NULL DEFAULT FALSE,
    reason       TEXT,
    set_by       TEXT,
    valid_from   TIMESTAMPTZ NOT NULL DEFAULT now(),
    recorded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS entitlements_principal_idx ON entitlements (principal, role_id, kind);

-- REQ-2219: one row per expiry rule on a person's grant; ends is {capability: [identifier, ...]},
-- empty for the whole grant. Append-only: ``removed`` withdraws the rule named by rule_key.
CREATE TABLE IF NOT EXISTS entitlement_expiries (
    id           BIGSERIAL PRIMARY KEY,
    rule_key     TEXT NOT NULL,
    principal    TEXT NOT NULL,
    role_id      TEXT NOT NULL,
    ends_at      TIMESTAMPTZ NOT NULL,
    ends         JSONB NOT NULL DEFAULT '{}',
    removed      BOOLEAN NOT NULL DEFAULT FALSE,
    reason       TEXT,
    set_by       TEXT,
    valid_from   TIMESTAMPTZ NOT NULL DEFAULT now(),
    recorded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- The kind of list the rule was set with: re-setting or ending that list withdraws the rule.
ALTER TABLE entitlement_expiries ADD COLUMN IF NOT EXISTS list_kind TEXT;
CREATE INDEX IF NOT EXISTS entitlement_expiries_principal_idx
    ON entitlement_expiries (principal, role_id);

-- REQ-2219: ops.entitlements and ops.entitlement_expiries are subscribable, as ops.requests is.
-- Every change of either table is reported on its schema's own channel
-- (subscriptions.pg_provider.schema_channel, named for the table) with the row's id only; the
-- subscription reads the row back through the governed pipeline as the subscriber.
CREATE OR REPLACE FUNCTION provisa_notify_entitlement_rows()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  rid bigint;
BEGIN
  rid := CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END;
  PERFORM pg_notify(
    'provisa_' || TG_TABLE_NAME || '_' || substr(md5(TG_TABLE_SCHEMA), 1, 12),
    json_build_object('op', lower(TG_OP), 'row', json_build_object('id', rid))::text
  );
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;
DROP TRIGGER IF EXISTS provisa_sub_entitlements ON entitlements;
CREATE TRIGGER provisa_sub_entitlements
AFTER INSERT OR UPDATE OR DELETE ON entitlements
FOR EACH ROW EXECUTE FUNCTION provisa_notify_entitlement_rows();
DROP TRIGGER IF EXISTS provisa_sub_entitlement_expiries ON entitlement_expiries;
CREATE TRIGGER provisa_sub_entitlement_expiries
AFTER INSERT OR UPDATE OR DELETE ON entitlement_expiries
FOR EACH ROW EXECUTE FUNCTION provisa_notify_entitlement_rows();

-- REQ-2219, ONE API, THREE WAYS TO USE IT: a list granted by typed email to a person not yet seen.
-- Append-only, keyed by (email, role_id, kind): the last row is the grant's state. outcome is NULL
-- while it waits, and ended, attached or refused once it does not; principal names whom a sign-in
-- with that email attached it to, or was refused for, because the identity provider sends that list.
CREATE TABLE IF NOT EXISTS entitlement_pending (
    id           BIGSERIAL PRIMARY KEY,
    email        TEXT NOT NULL,
    role_id      TEXT NOT NULL,
    kind         TEXT NOT NULL,
    identifiers  JSONB NOT NULL DEFAULT '[]',
    expires_at   TIMESTAMPTZ,
    outcome      TEXT CHECK (outcome IN ('ended', 'attached', 'refused')),
    principal    TEXT,
    reason       TEXT NOT NULL,
    set_by       TEXT NOT NULL,
    valid_from   TIMESTAMPTZ NOT NULL DEFAULT now(),
    recorded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS entitlement_pending_email_idx ON entitlement_pending (email);

-- REQ-2219: one effective row per person, role and capability, computed after precedence and
-- within the ceiling. bits is the mask over the role's schema, in hex, for a data-plane capability
-- (NULL for one with no mask); model_version is the version of the bit positions it is over
-- (provisa.entitlements.mask.index_version); expansion is the identifiers it covers (NULL for an
-- unscoped capability, held wherever the role is). Append-only as the source rows are: a change
-- appends a row whose valid_from ends the one before it; ``removed`` ends it with none. Derived
-- state, written from the source rows: it advances no config stamp.
CREATE TABLE IF NOT EXISTS effective_entitlements (
    id             BIGSERIAL PRIMARY KEY,
    principal      TEXT NOT NULL,
    role_id        TEXT NOT NULL,
    capability     TEXT NOT NULL,
    bits           TEXT,
    model_version  TEXT NOT NULL,
    expansion      JSONB,
    removed        BOOLEAN NOT NULL DEFAULT FALSE,
    valid_from     TIMESTAMPTZ NOT NULL DEFAULT now(),
    recorded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS effective_entitlements_principal_idx
    ON effective_entitlements (principal, role_id, capability);

CREATE TABLE IF NOT EXISTS rls_rules (
    id          SERIAL PRIMARY KEY,
    table_id    INTEGER REFERENCES registered_tables(id) ON DELETE CASCADE,
    domain_id   TEXT REFERENCES domains(id) ON DELETE CASCADE,
    role_id     TEXT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    filter_expr BYTEA NOT NULL,  -- REQ-686: encrypted at rest via EncryptionService
    description TEXT NOT NULL DEFAULT '',  -- REQ-2081: what the rule is for; required on write
    -- REQ-1679: a rule may target a tracked function or webhook by name instead of a table.
    action_name TEXT,
    -- REQ-1384: a rule may target a user tag; it then applies to every table carrying the tag.
    -- The reference to tags(id) is declared after that table, below.
    tag_id      TEXT,
    why         JSONB,  -- REQ-2094: why the rule is what it is
    -- REQ-2188: the rights the one predicate narrows: reading a row (R), updating it (U), deleting
    -- it (D), in that order. A right is in at most one rule of a role on a target; no constraint
    -- can say so across rows, so the save does (repositories.rls.upsert).
    rights      TEXT NOT NULL DEFAULT 'R'
                CHECK (rights IN ('R', 'U', 'D', 'RU', 'RD', 'UD', 'RUD'))
);
ALTER TABLE rls_rules ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
ALTER TABLE rls_rules ADD COLUMN IF NOT EXISTS action_name TEXT;
ALTER TABLE rls_rules ADD COLUMN IF NOT EXISTS why JSONB;
ALTER TABLE rls_rules ADD COLUMN IF NOT EXISTS rights TEXT NOT NULL DEFAULT 'R' CHECK (rights IN ('R', 'U', 'D', 'RU', 'RD', 'UD', 'RUD'));

-- REQ-2074: what each role may write to each table, per operation. rows_expr / check_expr are row
-- predicates like rls_rules.filter_expr and are encrypted at rest the same way (REQ-686); NULL is
-- the role's read row filter on the table.
CREATE TABLE IF NOT EXISTS table_write_grants (
    id          SERIAL PRIMARY KEY,
    table_id    INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    role_id     TEXT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    operation   TEXT NOT NULL CHECK (operation IN ('insert', 'update', 'delete')),
    columns     JSONB NOT NULL DEFAULT '[]',
    rows_expr   BYTEA,
    check_expr  BYTEA,
    presets     JSONB NOT NULL DEFAULT '[]',
    why         JSONB,  -- REQ-2094: why the grant is what it is
    tenant_id   UUID,
    UNIQUE (table_id, role_id, operation)
);
ALTER TABLE table_write_grants ADD COLUMN IF NOT EXISTS why JSONB;

ALTER TABLE rls_rules ADD COLUMN IF NOT EXISTS tag_id TEXT;  -- REQ-1384

-- Migration: add domain_id and make table_id nullable for domain-level RLS rules
DO $$ BEGIN
    ALTER TABLE rls_rules ADD COLUMN IF NOT EXISTS domain_id TEXT REFERENCES domains(id) ON DELETE CASCADE;
    ALTER TABLE rls_rules ALTER COLUMN table_id DROP NOT NULL;
END $$;

-- J1158: uniqueness constraints removed from rls_rules (commit 78be70ea) survive on planes
-- built before the removal.  A role may now have multiple rules on the same target — one per
-- rights set — so these keys must go.  The "_right_" variants are from an intermediate column
-- name that predates the current "rights" column; both spellings are dropped unconditionally.
ALTER TABLE rls_rules DROP CONSTRAINT IF EXISTS rls_rules_table_id_role_id_key;
ALTER TABLE rls_rules DROP CONSTRAINT IF EXISTS rls_rules_table_id_role_id_right_key;
ALTER TABLE rls_rules DROP CONSTRAINT IF EXISTS rls_rules_action_name_role_id_key;
ALTER TABLE rls_rules DROP CONSTRAINT IF EXISTS rls_rules_action_name_role_id_right_key;
ALTER TABLE rls_rules DROP CONSTRAINT IF EXISTS rls_rules_tag_role_key;
ALTER TABLE rls_rules DROP CONSTRAINT IF EXISTS rls_rules_domain_role_key;

-- REQ-1373/REQ-1375: org-level tag registry — USER tags only. The system tags
-- are code-defined intrinsics (provisa.core.models.SYSTEM_TAGS),
-- present in every install and never stored, so no rows are seeded here.
CREATE TABLE IF NOT EXISTS tags (
    id             TEXT PRIMARY KEY,
    description    TEXT NOT NULL DEFAULT '',
    applies_to     JSONB NOT NULL DEFAULT '[]',
    is_system      BOOLEAN NOT NULL DEFAULT FALSE,
    -- Per-tag field policy for assignments: whether the picker shows the field and
    -- whether the mutation demands it.
    reason_policy  TEXT NOT NULL DEFAULT 'optional' CHECK (reason_policy IN ('hidden', 'optional', 'required')),
    expires_policy TEXT NOT NULL DEFAULT 'optional' CHECK (expires_policy IN ('hidden', 'optional', 'required')),
    -- REQ-1467: whether assignments of this tag carry a "{tag}:{value}" parameter. No
    -- 'optional': a bare `entity` beside `entity:customer` would need a reading, and the only
    -- reading available is a guessed entity type.
    param_policy   TEXT NOT NULL DEFAULT 'none' CHECK (param_policy IN ('none', 'required')),
    -- REQ-1943: the Sensitive data option: a column carrying this tag is a sensitive column.
    sensitive      BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-2208 (CITATIONS PER ASSIGNMENT): each assignment of this tag must cite a library
    -- document or section (reference_citations); one that does not is a gap, never refused.
    requires_citation BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-2208 (THE TAGS REPORT): the tag is required on every object of the kinds its applies_to
    -- lists; the tags report lists each such object that does not carry it.
    required       BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-2208 (A TAG IS OFFERED BY DOMAIN): the domains whose objects the tag is offered on, as
    -- a source's allowed_domains; empty = every domain.
    allowed_domains JSONB NOT NULL DEFAULT '[]',
    -- REQ-1375: whether a column derived from one carrying the tag is given it: never, when it
    -- holds the source column's values unchanged, or whenever it is computed from it.
    copy_to_derived TEXT NOT NULL DEFAULT 'never' CHECK (copy_to_derived IN ('never', 'same_values', 'any_use')),
    -- REQ-2248: deleting it retires it -- the row, its name and its file are kept, out of
    -- service, with why (status_reason), who (status_by) and when (status_at), as a term's.
    retired       BOOLEAN NOT NULL DEFAULT FALSE,
    status_reason TEXT,
    status_by     TEXT,
    status_at     TIMESTAMPTZ
);
-- REQ-2248: the retirement columns, for a table created before them.
ALTER TABLE tags ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tags ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE tags ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE tags ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE tags ADD COLUMN IF NOT EXISTS sensitive BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tags ADD COLUMN IF NOT EXISTS requires_citation BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tags ADD COLUMN IF NOT EXISTS required BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tags ADD COLUMN IF NOT EXISTS allowed_domains JSONB NOT NULL DEFAULT '[]';
ALTER TABLE tags ADD COLUMN IF NOT EXISTS copy_to_derived TEXT NOT NULL DEFAULT 'never'
    CHECK (copy_to_derived IN ('never', 'same_values', 'any_use'));

-- REQ-1384: a row filter on a tag refers to the tag. No ON DELETE action: a tag that carries a
-- filter is refused deletion (repositories.integrity), never taken with its filter.
DO $$ BEGIN
    ALTER TABLE rls_rules ADD CONSTRAINT rls_rules_tag_id_fkey
        FOREIGN KEY (tag_id) REFERENCES tags(id);
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- REQ-1467: the permitted parameter values for a parameterized tag. Its own table rather than a
-- column on `tags` because the tag that motivates it — `entity` — is a system tag, and system
-- tags are code-defined with no row in `tags` at all. The list is CLOSED: assignment refuses a
-- value that is not here, because an open list accepts `entity:custmoer` and a misspelt entity
-- type reads downstream as an entity that is simply absent from the corpus. tag_id is the BASE
-- id ('entity'), never an assigned 'entity:customer'.
CREATE TABLE IF NOT EXISTS tag_param_values (
    tag_id      TEXT NOT NULL,
    value       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (tag_id, value)
);

DO $$ BEGIN
    ALTER TABLE tags ADD COLUMN IF NOT EXISTS reason_policy TEXT NOT NULL DEFAULT 'optional';
    ALTER TABLE tags ADD COLUMN IF NOT EXISTS expires_policy TEXT NOT NULL DEFAULT 'optional';
    -- REQ-1467: tags_meta unions this column in, so a database created before REQ-1467 fails
    -- every startup at the meta-view DDL until the column exists.
    ALTER TABLE tags ADD COLUMN IF NOT EXISTS param_policy TEXT NOT NULL DEFAULT 'none';
END $$;

-- REQ-1467: the CHECK the CREATE TABLE above declares, for a table that predates it.
DO $$ BEGIN
    ALTER TABLE tags ADD CONSTRAINT tags_param_policy_check
        CHECK (param_policy IN ('none', 'required'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- REQ-1377: tag assignments. Exactly the typed columns implied by object_type are set;
-- their FKs cascade cleanup when the tagged object is deleted. tag_id deliberately has NO
-- FK: system tags have no row to reference (user-tag assignment cleanup happens in the
-- delete mutation). object_key is the canonical dedup identity ('<type>:<id...>') because
-- a UNIQUE over nullable typed columns does not deduplicate under SQL NULL semantics.
CREATE TABLE IF NOT EXISTS tag_assignments (
    id              SERIAL PRIMARY KEY,
    tag_id          TEXT NOT NULL,
    -- REQ-1467: tag_id with the parameter stripped ('entity:customer' -> 'entity'). Stored
    -- rather than derived at read time because the uniqueness rule below is stated over it.
    base_tag_id     TEXT NOT NULL,
    object_type     TEXT NOT NULL CHECK (object_type IN ('source', 'domain', 'table', 'column', 'relationship', 'command', 'command_column', 'product', 'term', 'rls_rule', 'role', 'metric', 'agent')),
    source_id       TEXT REFERENCES sources(id) ON DELETE CASCADE,
    table_id        INTEGER REFERENCES registered_tables(id) ON DELETE CASCADE,
    column_name     TEXT,
    relationship_id TEXT REFERENCES relationships(id) ON DELETE CASCADE,
    -- Commands (tracked functions/webhooks) are named, not serial-keyed; no FK — their
    -- registries split across two tables and deletion cleanup is the mutation's job.
    command_name    TEXT,
    -- REQ-1634: explicit data-product-level tags, distinct from tags inherited/rolled up
    -- from member tables' own assignments (computed, not stored here).
    product_id      TEXT REFERENCES data_products(id) ON DELETE CASCADE,
    -- REQ-2145: the glossary term a tag is on (pii on a Property term). Its reference to
    -- glossary_terms is declared after that table, below.
    term_id         INTEGER,
    -- REQ-2208: a tag on a row rule (its serial: a rule is updated in place, so the id is stable),
    -- on a role, or on a governed metric (its name). The metric's reference to metrics is declared
    -- after that table, below.
    rls_rule_id     INTEGER REFERENCES rls_rules(id) ON DELETE CASCADE,
    role_id         TEXT REFERENCES roles(id) ON DELETE CASCADE,
    metric_name     TEXT,
    -- REQ-2465: the agent a tag is on; its reference to agents is declared after that table, below.
    agent_name      TEXT,
    -- REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): the domain a tag is on.
    domain_id       TEXT REFERENCES domains(id) ON DELETE CASCADE,
    object_key      TEXT NOT NULL,
    -- Why this tag is on this object; REQUIRED for 'deprecated' (system semantic).
    reason          TEXT,
    -- ISO date the assignment stops being intended: for 'deprecated' the planned removal
    -- date, queryable for management reporting (typed on purpose — never buried in prose).
    expires_on      TEXT,
    -- REQ-2094: the rest of the assignment's "why" (reason is above): what it is for, the bases
    -- it cites, a review-by date, and who decided it, when and on what profile evidence.
    purpose         TEXT,
    bases           JSONB,
    review_on       TEXT,
    decided_by      TEXT,
    decided_at      TIMESTAMPTZ,
    evidence        JSONB,
    -- REQ-2141 (FIRST REGISTRATION TAGS): who applied the tag -- 'model', a table's first
    -- registration, or 'person'.
    tag_origin      TEXT NOT NULL DEFAULT 'person' CHECK (tag_origin IN ('model', 'person', 'source')),
    -- REQ-1467: over the BASE id, so one column carries one entity type. A UNIQUE over the full
    -- tag_id would accept entity:customer and entity:employee on the same column, which is a
    -- contradiction — the column's values are entity names of ONE type.
    UNIQUE (base_tag_id, object_key)
);
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS purpose TEXT;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS bases JSONB;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS review_on TEXT;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS decided_by TEXT;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS tag_origin TEXT NOT NULL DEFAULT 'person'
    CHECK (tag_origin IN ('model', 'person', 'source'));

DO $$ BEGIN
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS reason TEXT;
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS command_name TEXT;
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS expires_on TEXT;
END $$;

-- REQ-1634: product-level tags, added to a table that predates them.
DO $$ BEGIN
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS product_id TEXT REFERENCES data_products(id) ON DELETE CASCADE;
    -- REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): a tag on a domain.
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS domain_id TEXT REFERENCES domains(id) ON DELETE CASCADE;
    ALTER TABLE tag_assignments DROP CONSTRAINT IF EXISTS tag_assignments_object_type_check;
    ALTER TABLE tag_assignments ADD CONSTRAINT tag_assignments_object_type_check
        CHECK (object_type IN ('source', 'domain', 'table', 'column', 'relationship', 'command', 'command_column', 'product', 'term', 'rls_rule', 'role', 'metric', 'agent'));
END $$;

-- REQ-1467: base_tag_id on a table that predates it. Added nullable and backfilled from the
-- stored tag_id before the NOT NULL is asserted, because the column carries no default and a
-- bare NOT NULL ADD COLUMN fails outright on a table that already holds assignments. The
-- uniqueness rule is stated over the base id, so the index goes on in the same step.
DO $$ BEGIN
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS base_tag_id TEXT;
    UPDATE tag_assignments SET base_tag_id = split_part(tag_id, ':', 1) WHERE base_tag_id IS NULL;
    ALTER TABLE tag_assignments ALTER COLUMN base_tag_id SET NOT NULL;
    CREATE UNIQUE INDEX IF NOT EXISTS tag_assignments_base_tag_object_key
        ON tag_assignments (base_tag_id, object_key);
END $$;

-- J1158: the original UNIQUE (tag_id, object_key) was replaced by UNIQUE (base_tag_id, object_key)
-- (commit 333860e7) but the old key survives on planes built before the change.
ALTER TABLE tag_assignments DROP CONSTRAINT IF EXISTS tag_assignments_tag_id_object_key_key;

-- REQ-1385/REQ-1389: vendor-side identity bindings captured at publish time. One row per
-- (export target, published asset): vendor_ref is the catalog's own id for the asset (Atlas guid,
-- OpenMetadata entity UUID, Collibra asset UUID, DataHub dataset URN) and physical_key is
-- the vendor-side name-key the asset was published under. On a physical re-address the
-- exporter uses the stored vendor_ref to rebind (or deprecate) the SAME catalog entity
-- instead of relying on the vendor's name-keyed upsert to find it.
CREATE TABLE IF NOT EXISTS catalog_bindings (
    id            SERIAL PRIMARY KEY,
    target        TEXT NOT NULL,
    semantic_uri  TEXT NOT NULL,
    vendor_ref    TEXT NOT NULL,
    physical_key  TEXT NOT NULL,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (target, semantic_uri)
);
-- Nullable here: NOT NULL with no default fails on a table that already has rows.
ALTER TABLE catalog_bindings ADD COLUMN IF NOT EXISTS target TEXT;
-- REQ-2118: a table that predates target was keyed on provider, NOT NULL with no default, which
-- refuses every row written now. The column stays, with what it holds.
DO $$ BEGIN
    ALTER TABLE catalog_bindings ALTER COLUMN provider DROP NOT NULL;
EXCEPTION WHEN undefined_column THEN NULL;
END $$;
ALTER TABLE catalog_bindings DROP CONSTRAINT IF EXISTS catalog_bindings_provider_semantic_uri_key;
-- A row with no target is never read (bindings are loaded by target), and NULLs do not collide in
-- a UNIQUE, so the key goes on whatever the table holds.
DO $$ BEGIN
    ALTER TABLE catalog_bindings ADD CONSTRAINT catalog_bindings_target_semantic_uri_key
        UNIQUE (target, semantic_uri);
EXCEPTION WHEN duplicate_table THEN NULL;
END $$;
-- NOT NULL only once no row lacks a target: a provider is not a target id, so none is derived.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM catalog_bindings WHERE target IS NULL) THEN
        ALTER TABLE catalog_bindings ALTER COLUMN target SET NOT NULL;
    END IF;
END $$;

DO $$ BEGIN
    ALTER TABLE catalog_bindings ADD COLUMN IF NOT EXISTS tenant_id UUID;
END $$;

-- REQ-2294: every Provisa URI a metadata publish has sent, and the object it names, so an object's
-- earlier URIs export beside its current one. Mirrors schema_org.exported_uris.
CREATE TABLE IF NOT EXISTS exported_uris (
    id            SERIAL PRIMARY KEY,
    semantic_uri  TEXT NOT NULL UNIQUE,
    object        TEXT NOT NULL,
    tenant_id     UUID
);

-- REQ-2247, REQ-2122: the value last exchanged with a Syncing entry, per entry, direction (export:
-- Provisa to the system; import: the system to Provisa), kind of difference and object (a table,
-- column or term by its Provisa name). Written when a publish succeeds and when a steward accepts
-- a difference, so the import review can show which side changed since. Mirrors
-- schema_org.catalog_exchanges.
CREATE TABLE IF NOT EXISTS catalog_exchanges (
    id          SERIAL PRIMARY KEY,
    entry       TEXT NOT NULL,
    direction   TEXT NOT NULL CONSTRAINT catalog_exchanges_direction_check
                    CHECK (direction IN ('export', 'import')),
    kind        TEXT NOT NULL,
    object      TEXT NOT NULL,
    value       JSONB NOT NULL,
    decided_by  TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    tenant_id   UUID,
    UNIQUE (entry, direction, kind, object)
);

-- REQ-2247: a Syncing entry's standing choice per direction (export, import) and kind of
-- difference: take Provisa's value, take the other system's, or hold. A kind with no row has no
-- standing choice. Mirrors schema_org.catalog_standing_choices.
CREATE TABLE IF NOT EXISTS catalog_standing_choices (
    id          SERIAL PRIMARY KEY,
    entry       TEXT NOT NULL,
    direction   TEXT NOT NULL CONSTRAINT catalog_standing_choices_direction_check
                    CHECK (direction IN ('export', 'import')),
    kind        TEXT NOT NULL,
    choice      TEXT NOT NULL,
    decided_by  TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    tenant_id   UUID,
    UNIQUE (entry, direction, kind)
);

-- REQ-2247: each unattended run of a Syncing entry's direction (a scheduled import): when it
-- ran, how it was started, its outcome, what it applied and what it held (each a JSON list of
-- {kind, object, reason}), and the error of a run that failed. Mirrors
-- schema_org.catalog_sync_runs.
CREATE TABLE IF NOT EXISTS catalog_sync_runs (
    id          SERIAL PRIMARY KEY,
    entry       TEXT NOT NULL,
    direction   TEXT NOT NULL CONSTRAINT catalog_sync_runs_direction_check
                    CHECK (direction IN ('export', 'import')),
    trigger     TEXT NOT NULL,
    outcome     TEXT NOT NULL CONSTRAINT catalog_sync_runs_outcome_check
                    CHECK (outcome IN ('ok', 'failed')),
    applied     JSONB NOT NULL,
    held        JSONB NOT NULL,
    error       TEXT,
    started_at  TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    tenant_id   UUID
);

-- REQ-2259: each publish of a Syncing entry: when it ran, its outcome (ok or failed) and the error
-- that stopped the whole entry (no role to publish as, a refused request), if any. Mirrors
-- schema_org.catalog_publishes.
CREATE TABLE IF NOT EXISTS catalog_publishes (
    id            SERIAL PRIMARY KEY,
    entry         TEXT NOT NULL,
    outcome       TEXT NOT NULL CONSTRAINT catalog_publishes_outcome_check
                      CHECK (outcome IN ('ok', 'failed')),
    error         TEXT,
    published_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    tenant_id     UUID
);

-- REQ-2259: each data product a publish sent and its outcome there (published or failed, with the
-- catalog's refusal). The Data Products list's sync status is each product's latest row per entry.
-- The product is kept by id, so the record outlives it. Mirrors schema_org.catalog_publish_products.
CREATE TABLE IF NOT EXISTS catalog_publish_products (
    id            SERIAL PRIMARY KEY,
    publish_id    INTEGER NOT NULL REFERENCES catalog_publishes(id) ON DELETE CASCADE,
    entry         TEXT NOT NULL,
    product_id    TEXT NOT NULL,
    outcome       TEXT NOT NULL CONSTRAINT catalog_publish_products_outcome_check
                      CHECK (outcome IN ('published', 'failed')),
    error         TEXT,
    tenant_id     UUID
);

-- REQ-1387: business glossary. Terms are the normalized vocabulary derived from physical
-- field names (the term unit is the phrase — the full normalized field name). Rooted terms
-- hold physical refs; abstract terms hold none and connect to the rooted graph through the
-- closed edge set. Lifecycle is derived from semantic-layer membership: the table repository
-- creates/links terms as columns register and removes refs as they depart; a term losing its
-- last ref is REMOVED unless an abstract term is connected to the rooted graph through it,
-- in which case it is deprecated (kept) so no abstract term is left dangling.
CREATE TABLE IF NOT EXISTS glossary_terms (
    id              SERIAL PRIMARY KEY,
    name            TEXT NOT NULL,
    definition      TEXT,
    -- REQ-2243: how the measure or derived value the term names is computed, in business
    -- language. Curator work governed with the definition: read by everyone who reads the term.
    calculation_method TEXT,
    deprecated      BOOLEAN NOT NULL DEFAULT FALSE,
    -- Out of service, set only by a curator (REQ-2144). Retiring moves what the term holds --
    -- its column refs, or its table groundings with their keys -- to a successor, and keeps the
    -- term as an inert record (definition, edges, experts, the successor's REPLACES edge, the
    -- reason). No consuming surface offers it, and it conducts nothing. Never written by the
    -- derived lifecycle, so a retirement survives its old columns departing and re-registering.
    retired         BOOLEAN NOT NULL DEFAULT FALSE,
    -- Per-term opt-out from metadata export: the term (and any edge touching it) is
    -- withheld from every vendor snapshot while its curation stays intact locally.
    export_excluded BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-1387 (STATUS IS HUMAN): a steward approved the term, which needs a definition. A term
    -- not approved, deprecated or retired is a draft, which every derived term starts as.
    approved        BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-2144: the parts of a term's status a curator asserts: a deprecation of an approved
    -- term, with its reason and an optional planned retirement date, on which the scheduler
    -- retires it; a retirement's reason; and who asserted it, when.
    deprecation_asserted BOOLEAN NOT NULL DEFAULT FALSE,
    status_reason   TEXT,
    retire_on       DATE,
    status_by       TEXT,
    status_at       TIMESTAMPTZ,
    -- REQ-2237: the global identifier of the imported concept the term is (an ontology import,
    -- provisa/ontology_import): the term's own IRI when imported as a new term, or the IRI of the
    -- imported concept a steward aligned with it as the same entity. Curator work, like a definition.
    iri             TEXT,
    -- REQ-2259: when the term last changed. Every repository write to its name, definition,
    -- calculation method, domains, status or an edge at either end sets it; the Glossary's
    -- recent-change sort orders by it. The DEFAULT dates the rows of a control plane created
    -- before the column (the ADD COLUMN below needs one for NOT NULL); a term's insert sets it.
    changed_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- REQ-1591 (amended 2026-11-18): a name is unique only within a domain, and a term's domains
    -- are derived from its refs (glossary.term_domains), so no table constraint can state it; the
    -- create and rename paths refuse a name already held in one of the term's domains.
    tenant_id       UUID
);
ALTER TABLE glossary_terms DROP CONSTRAINT IF EXISTS glossary_terms_name_key;  -- REQ-1591
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS calculation_method TEXT;  -- REQ-2243
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS export_excluded BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS approved BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS deprecation_asserted BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS retire_on DATE;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS iri TEXT;
ALTER TABLE glossary_terms ADD COLUMN IF NOT EXISTS changed_at TIMESTAMPTZ NOT NULL DEFAULT now();  -- REQ-2259

-- REQ-2145: a tag on a glossary term, on a table that predates it. The term's deletion takes its
-- tags: a term holding a column cannot be deleted (glossary.delete_term), so none of them is a
-- column's.
DO $$ BEGIN
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS term_id INTEGER;
END $$;
DO $$ BEGIN
    ALTER TABLE tag_assignments ADD CONSTRAINT tag_assignments_term_id_fkey
        FOREIGN KEY (term_id) REFERENCES glossary_terms(id) ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- A physical ref binds a term to (table_id, column_name) — the stable column identity
-- (table_columns.id is NOT stable: the table upsert replaces column rows wholesale).
-- Each physical field belongs to exactly one term. Table deletion cascades the refs;
-- the glossary sweep then applies the remove-or-deprecate rule to newly refless terms.
-- REQ-1159 (amended 2026-11-25): a command's output column is held the same way, named by the
-- command (command_name, no FK: a command's registry splits across two tables) and the column; a
-- ref names a table or a command, never both.
CREATE TABLE IF NOT EXISTS glossary_term_refs (
    id           SERIAL PRIMARY KEY,
    term_id      INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    table_id     INTEGER REFERENCES registered_tables(id) ON DELETE CASCADE,
    command_name TEXT,
    column_name  TEXT NOT NULL,
    tenant_id    UUID,
    UNIQUE (table_id, column_name),
    UNIQUE (command_name, column_name),
    CONSTRAINT glossary_term_refs_one_owner CHECK ((table_id IS NULL) <> (command_name IS NULL))
);
-- A table that predates command refs: the column, a nullable table_id, the command's key and the
-- one-owner rule.
ALTER TABLE glossary_term_refs ADD COLUMN IF NOT EXISTS command_name TEXT;
ALTER TABLE glossary_term_refs ALTER COLUMN table_id DROP NOT NULL;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'glossary_term_refs'::regclass
                     AND conname = 'glossary_term_refs_command_name_column_name_key') THEN
        ALTER TABLE glossary_term_refs ADD CONSTRAINT glossary_term_refs_command_name_column_name_key
            UNIQUE (command_name, column_name);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'glossary_term_refs'::regclass
                     AND conname = 'glossary_term_refs_one_owner') THEN
        ALTER TABLE glossary_term_refs ADD CONSTRAINT glossary_term_refs_one_owner
            CHECK ((table_id IS NULL) <> (command_name IS NULL));
    END IF;
END $$;

-- REQ-2385 (amended 2026-12-08, A TERM BINDS A COLUMN AT A VALUE): a value ref binds a term to
-- one value of a column, kept apart from the whole-column refs above. It is accepted only while
-- that column is bound, whole, to a term the value term is VALID_VALUE_OF; one term per column
-- value. Grounding counts it as data for its term, as a column ref is counted.
CREATE TABLE IF NOT EXISTS glossary_term_value_refs (
    id          SERIAL PRIMARY KEY,
    term_id     INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    table_id    INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    column_name TEXT NOT NULL,
    value       TEXT NOT NULL,
    tenant_id   UUID,
    UNIQUE (table_id, column_name, value)
);

-- REQ-2130: a class term grounds a whole table or view -- the table is what the term names an
-- instance of. A table has at most one class term (its class_term_id); a term may ground many.
-- Only a table with a primary key may be grounded, so each of its rows is an identifiable instance.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS class_term_id INTEGER
    REFERENCES glossary_terms(id) ON DELETE SET NULL;
-- REQ-2141: TRUE when sync derived the class term from the table's concept; FALSE when a
-- configuration declared it or a person grounded it. A derived grounding whose term is not
-- curated is a draft: the config export does not state it and it goes with its table.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS class_term_derived BOOLEAN NOT NULL DEFAULT FALSE;
-- REQ-2141 (A SQL ALIAS IS NO CLASS): the business name the table had before its alias was first
-- edited: its Class is proposed from that name, whatever the alias says since. NULL = never edited.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS class_name TEXT;
-- REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): TRUE when a person took technical off this
-- table of a technical domain, bringing it back into the ontology; the removal sticks.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS technical_removed BOOLEAN NOT NULL DEFAULT FALSE;
-- REQ-1375 (amended 2026-12-09): TRUE once the tags the table's source supplies are applied. A
-- code table registered from config (seed, rebuild) waits for the first read of its code, which
-- applies them and sets this; it is never applied twice, so a person's removal sticks.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS source_tags_applied BOOLEAN NOT NULL DEFAULT FALSE;
-- REQ-1375, REQ-2282: the tags the table's source supplied at its first registration, as
-- {"table": [...], "columns": {"<column>": [...]}}, those removed before it included. One that is
-- no longer assigned was removed, which a configuration export states.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS source_tags JSONB;
-- REQ-1375 (amended 2026-12-30): what each derived column of the table was given of the tags of the
-- columns it comes from, as {"<column>": {"sources": [address, ...], "tags": {"<tag>": [address,
-- ...]}}}, an address being [source, schema, table, column]. A source is given its tags once, and
-- a tag no longer assigned was taken off, which a configuration export states.
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS copied_tags JSONB;

-- Closed, enum-typed relationship set (REQ-1387) — free-form edge types are not permitted.
CREATE TABLE IF NOT EXISTS glossary_term_edges (
    id           SERIAL PRIMARY KEY,
    from_term_id INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    to_term_id   INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    rel_type     TEXT NOT NULL CONSTRAINT glossary_term_edges_rel_type_check CHECK (rel_type IN (
        'KIND_OF', 'RELATED_TO', 'PART_OF', 'SYNONYM_OF',
        'VALID_VALUE_OF', 'DERIVED_FROM', 'REPLACES', 'PREFERRED_TERM_FOR',
        'TRANSLATION_OF', 'ANTONYM_OF')),
    tenant_id    UUID,
    UNIQUE (from_term_id, to_term_id, rel_type)
);

-- REQ-1387: the edge set is core.glossary.TERM_EDGE_TYPES; a table that predates the wider set
-- carries the four-type check, which refused a config's DERIVED_FROM edge at boot.
DO $$ BEGIN
    ALTER TABLE glossary_term_edges DROP CONSTRAINT IF EXISTS glossary_term_edges_rel_type_check;
    ALTER TABLE glossary_term_edges ADD CONSTRAINT glossary_term_edges_rel_type_check
        CHECK (rel_type IN (
        'KIND_OF', 'RELATED_TO', 'PART_OF', 'SYNONYM_OF',
        'VALID_VALUE_OF', 'DERIVED_FROM', 'REPLACES', 'PREFERRED_TERM_FOR',
        'TRANSLATION_OF', 'ANTONYM_OF'));
END $$;

-- REQ-2281 rule 2 (amended 2026-12-03, THE KIND DECIDES THE TERM EDGE): a term edge is proposed by
-- a table relationship's kind (core.term_edge_proposals) until a steward confirms it; every edge a
-- person states is confirmed, so an edge that predates the column is confirmed. A steward may
-- reject a proposal instead: the rejected row stays so the kind never proposes it again.
ALTER TABLE glossary_term_edges ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'confirmed';
DO $$ BEGIN
    ALTER TABLE glossary_term_edges DROP CONSTRAINT IF EXISTS glossary_term_edges_status_check;
    ALTER TABLE glossary_term_edges ADD CONSTRAINT glossary_term_edges_status_check
        CHECK (status IN ('proposed', 'confirmed', 'rejected'));
END $$;

-- REQ-2281 (amended 2026-12-03, BULK ACCEPT UNDOES AS ONE): each bulk accept of the term edges
-- uncovered table relationships suggest, recorded as one change set and undone as one. mappings:
-- [{edge: [from term, to term, type], was: proposed or null (no edge stood), relationships}].
CREATE TABLE IF NOT EXISTS term_edge_change_sets (
    id        SERIAL PRIMARY KEY,
    mappings  JSONB NOT NULL,
    made_by   TEXT,
    made_at   TIMESTAMPTZ NOT NULL,
    undone_by TEXT,
    undone_at TIMESTAMPTZ,
    tenant_id UUID
);

-- REQ-1591: a term's DECLARED domains. A rooted term's domains are derived from its refs'
-- tables and nothing is written here while it holds a ref; rows appear for two reasons only:
-- an abstract term, which holds no refs to derive from and declares its scope on creation,
-- and the stamp written when a rooted term's last ref departs — without which a deprecated
-- term's domains become underivable and its own curators lose the right to touch it.
-- The rule everywhere: a term's domains are its refs' domains while it has refs, these
-- otherwise. Not an FK to domains(id): a domain deleted out from under a retired term must
-- not silently widen that term's scope to everyone.
CREATE TABLE IF NOT EXISTS glossary_term_domains (
    id        SERIAL PRIMARY KEY,
    term_id   INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    domain_id TEXT NOT NULL,
    tenant_id UUID,
    UNIQUE (term_id, domain_id)
);

-- REQ-2237 (A WHOLE RELEASE IMPORTS, AND NOTHING IS LOST): what an imported ontology states about
-- the thing a term is that the term does not model -- restrictions and cardinalities,
-- disjointness, inverse and transitive properties, property chains, named individuals with
-- properties of their own, datatype ranges, an object property's domain and range, annotations.
-- One row a statement (provisa/ontology_import/kept.py): ``statement`` is its JSON, ``kind`` what
-- it is for a reader. Shown on the term's page and written back out on export; never reasoned over.
CREATE TABLE IF NOT EXISTS glossary_term_statements (
    id        SERIAL PRIMARY KEY,
    term_id   INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    ordinal   INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    statement TEXT NOT NULL,
    tenant_id UUID,
    UNIQUE (term_id, ordinal)
);

-- REQ-2247: the catalog terms a term was sourced from, one row each: the catalog entry's id, the
-- catalog's own id for its term (an OpenMetadata entity id, a DataHub URN) and when it was taken.
-- Several terms of one catalog may be merged into one term, and each keeps its row: it is the record
-- of which term it became.
CREATE TABLE IF NOT EXISTS glossary_term_sources (
    id          SERIAL PRIMARY KEY,
    term_id     INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    catalog     TEXT NOT NULL,
    catalog_ref TEXT NOT NULL,
    sourced_at  TIMESTAMPTZ NOT NULL,
    tenant_id   UUID,
    CONSTRAINT glossary_term_sources_term_catalog_ref_key UNIQUE (term_id, catalog, catalog_ref)
);
-- The key was the term and the catalog alone, one catalog term a term; what it allowed this allows.
ALTER TABLE glossary_term_sources DROP CONSTRAINT IF EXISTS glossary_term_sources_term_id_catalog_key;
DO $$ BEGIN
    ALTER TABLE glossary_term_sources ADD CONSTRAINT glossary_term_sources_term_catalog_ref_key
        UNIQUE (term_id, catalog, catalog_ref);
EXCEPTION WHEN duplicate_table THEN NULL;
END $$;

-- REQ-2178: the commands that carry a term out, linked by a steward. Kept apart from
-- glossary_term_refs, which bind a term to data: this link grounds nothing. The command is held by
-- name, no FK, as a command's registry splits across two tables. Mirrors
-- schema_org.glossary_term_commands.
CREATE TABLE IF NOT EXISTS glossary_term_commands (
    id           SERIAL PRIMARY KEY,
    term_id      INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    command_name TEXT NOT NULL,
    tenant_id    UUID,
    UNIQUE (term_id, command_name)
);

-- People who can answer questions about the term or who authored its definition.
CREATE TABLE IF NOT EXISTS glossary_term_experts (
    id        SERIAL PRIMARY KEY,
    term_id   INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    user_id   TEXT NOT NULL,
    kind      TEXT NOT NULL DEFAULT 'expert' CHECK (kind IN ('expert', 'author')),
    tenant_id UUID,
    UNIQUE (term_id, user_id)
);

-- REQ-2259, REQ-2145: each confirmed tag loss -- a move a person confirmed that took a restricting
-- tag off a column, carried through the term the column left. One row per column and tag, with
-- who confirmed it (NULL when no member signed) and when. Read by Context Health's Tags lost card.
-- The table and term are kept by name too, so the record outlives either. Mirrors
-- schema_org.glossary_tag_losses.
CREATE TABLE IF NOT EXISTS glossary_tag_losses (
    id            SERIAL PRIMARY KEY,
    table_id      INTEGER NOT NULL,
    table_ref     TEXT NOT NULL,
    column_name   TEXT NOT NULL,
    tag_id        TEXT NOT NULL,
    term_id       INTEGER REFERENCES glossary_terms(id) ON DELETE SET NULL,
    term_name     TEXT NOT NULL,
    confirmed_by  TEXT,
    confirmed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Materialized Views (Phase P)
-- REQ-2281: an entity, created from a glossary term whose name and definition it shares (every
-- entity is a term; not every term is an entity). Entity names are org-wide, so the name is the
-- key; the term is one entity at most. Its value sources are its term's groundings, each with a
-- role (entity_groundings). Its normalization rules per role and identifier kind
-- ({"name": [...], "identifier": {kind: [...]}}, provisa.entities.normalize), the disclosure of
-- references a reader cannot read ('count': as a count, 'hidden': not even that), the
-- survivorship rule that picks a hub row's display name where no canonical source links to it,
-- and the similarity at or above which a name is written as a scored candidate of another hub row
-- (NULL: no fuzzy matching; a candidate never merges) are its own. Its canonical sources are name
-- and identifier groundings in order of precedence ([{table_id, column_name}]); a closed entity
-- mints hub rows only from them.
CREATE TABLE IF NOT EXISTS entities (
    name          TEXT PRIMARY KEY,
    term_id       INTEGER NOT NULL UNIQUE REFERENCES glossary_terms(id),
    normalization JSONB NOT NULL DEFAULT '{}',
    disclosure    TEXT NOT NULL DEFAULT 'count' CHECK (disclosure IN ('count', 'hidden')),
    survivorship  TEXT NOT NULL DEFAULT 'most_complete'
                  CHECK (survivorship IN ('most_complete', 'most_recent')),
    fuzzy_threshold DOUBLE PRECISION
                  CHECK (fuzzy_threshold IS NULL OR (fuzzy_threshold > 0 AND fuzzy_threshold < 1)),
    canonical     JSONB NOT NULL DEFAULT '[]',
    closed        BOOLEAN NOT NULL DEFAULT FALSE,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    retired       BOOLEAN NOT NULL DEFAULT FALSE,
    status_reason TEXT,
    status_by     TEXT,
    status_at     TIMESTAMPTZ,
    tenant_id     UUID
);
-- REQ-2372: the frequency (share of the entity's name rows) above which an equal normalized name
-- is a scored candidate instead of a merge (NULL: every equal name merges, scored by frequency).
ALTER TABLE entities ADD COLUMN IF NOT EXISTS name_frequency_threshold DOUBLE PRECISION
    CHECK (name_frequency_threshold IS NULL
           OR (name_frequency_threshold > 0 AND name_frequency_threshold < 1));
-- REQ-2374: the keys fuzzy matching blocks by (NULL: the defaults of the groundings' roles), and
-- the most rows a block may hold and still be compared; a block past it is reported.
ALTER TABLE entities ADD COLUMN IF NOT EXISTS blocking_keys JSONB;
ALTER TABLE entities ADD COLUMN IF NOT EXISTS block_size_limit INTEGER NOT NULL DEFAULT 1000
    CHECK (block_size_limit >= 2);
-- REQ-2375: the most rows a hub row may gather and still merge; one past it is held for a steward.
ALTER TABLE entities ADD COLUMN IF NOT EXISTS hub_size_limit INTEGER NOT NULL DEFAULT 1000
    CHECK (hub_size_limit >= 2);
-- REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM): the kind in the term's
-- entity block: resolved (matched from its groundings) or keyed (amendment cddda6318b).
ALTER TABLE entities ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'resolved'
    CONSTRAINT entities_kind_check CHECK (kind IN ('resolved', 'keyed'));
-- REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): an entity's attributes come from its
-- term, never from its groundings; the survivorship rule a steward chose per attribute,
-- {attribute name: rule}, an attribute absent taking most_complete.
ALTER TABLE entities ADD COLUMN IF NOT EXISTS attribute_survivorship JSONB NOT NULL DEFAULT '{}';
-- REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): the entity's alias lists,
-- each two columns of one table (a canonical column and an alias column) with an optional score
-- column and cutoff: [{table_id, canonical_column, alias_column, score_column, cutoff}].
ALTER TABLE entities ADD COLUMN IF NOT EXISTS alias_lists JSONB NOT NULL DEFAULT '[]';
-- REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): a table or view is marked as an MDM
-- mapping (registered_tables.mdm_mapping); no entity declares one.
ALTER TABLE entities DROP COLUMN IF EXISTS crosswalks;
-- REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): every column the entity's builds
-- have read values from, kept after it stops feeding the entity, so a value of a retired hub row is
-- still judged by the column it came from: [{ref, table_id, column_name}].
ALTER TABLE entities ADD COLUMN IF NOT EXISTS value_sources JSONB NOT NULL DEFAULT '[]';
-- REQ-2282 (amended 2026-12-27, A TEXT ENTITY IS A TERM): the type of name found in text (person,
-- organization, ...) whose names are the entity's rows, one entity a type at most. text_term: its
-- term was created for the type, so the term's name is not searched for in prose.
ALTER TABLE entities ADD COLUMN IF NOT EXISTS text_type TEXT UNIQUE;
ALTER TABLE entities ADD COLUMN IF NOT EXISTS text_term BOOLEAN NOT NULL DEFAULT FALSE;

-- REQ-2281 (amended 2026-12-01): the role of a column grounding (glossary_term_refs) of a term
-- that feeds an entity, confirmed by a steward of the column's domain. A name or identifier is
-- matched (an identifier exactly within its kind, key_space); a surrogate only locates a row and
-- has no key space (amended 2026-12-02: which surrogate values denote the same row comes from the
-- relationships between their columns); an attribute (key_space: its attribute name) is carried
-- for survivorship by its own rule. A row is read only while the column is still grounded to
-- term_id.
CREATE TABLE IF NOT EXISTS entity_groundings (
    table_id      INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    column_name   TEXT NOT NULL,
    term_id       INTEGER NOT NULL REFERENCES glossary_terms(id) ON DELETE CASCADE,
    role          TEXT NOT NULL CONSTRAINT entity_groundings_role_check
        CHECK (role IN ('name', 'identifier', 'surrogate', 'attribute', 'alias', 'key', 'withdrawn')),
    key_space     TEXT,
    survivorship  TEXT CHECK (survivorship IN ('most_complete', 'most_recent')),
    -- REQ-2281 (amended 2026-12-03): an alias column's separator, the literal its text is split
    -- on (NULL: one alias per value, or per element of an array column).
    separator     TEXT,
    confirmed_by  TEXT,
    confirmed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id     UUID,
    PRIMARY KEY (table_id, column_name),
    CONSTRAINT entity_groundings_role_key_space
        CHECK ((role = 'name' OR role = 'surrogate' OR role = 'alias' OR role = 'key' OR role = 'withdrawn') = (key_space IS NULL)),
    CONSTRAINT entity_groundings_attribute_rule
        CHECK ((role = 'attribute') = (survivorship IS NOT NULL)),
    CONSTRAINT entity_groundings_alias_separator
        CHECK (separator IS NULL OR (role = 'alias' AND separator <> ''))
);

-- REQ-2281 (amended 2026-12-02): a surrogate has no key space. A plane laid out before the
-- amendment kept the check that every role but a name names one; it refuses a surrogate now. Its
-- surrogates' stored key spaces stay and are never read (entities/groundings.py).
ALTER TABLE entity_groundings DROP CONSTRAINT IF EXISTS entity_groundings_key_space;

-- REQ-2281 (amended 2026-12-03, ALIASES FROM A COLUMN): a column grounded with the role alias holds
-- aliases of the name in the same row, split on its grounding's separator where it states one. A
-- plane laid out before the amendment has the narrower role and key space checks and no separator.
-- Amended 2026-12-03 (keyed entities): the role key, a keyed entity's authoritative key, has no
-- key space. Amended 2026-12-08 (NOT A SOURCE IS KEPT): the role withdrawn records a column a
-- steward set Not a source; it has no key space and feeds nothing.
ALTER TABLE entity_groundings ADD COLUMN IF NOT EXISTS separator TEXT;
ALTER TABLE entity_groundings DROP CONSTRAINT IF EXISTS entity_groundings_role_check;
ALTER TABLE entity_groundings ADD CONSTRAINT entity_groundings_role_check
    CHECK (role IN ('name', 'identifier', 'surrogate', 'attribute', 'alias', 'key', 'withdrawn'));
ALTER TABLE entity_groundings DROP CONSTRAINT IF EXISTS entity_groundings_role_key_space;
ALTER TABLE entity_groundings ADD CONSTRAINT entity_groundings_role_key_space
    CHECK ((role = 'name' OR role = 'surrogate' OR role = 'alias' OR role = 'key' OR role = 'withdrawn') = (key_space IS NULL));
ALTER TABLE entity_groundings DROP CONSTRAINT IF EXISTS entity_groundings_alias_separator;
ALTER TABLE entity_groundings ADD CONSTRAINT entity_groundings_alias_separator
    CHECK (separator IS NULL OR (role = 'alias' AND separator <> ''));

-- REQ-2281: an entity's aliases, normalized by its rules. An alias stands for a canonical value
-- (matched as that value); a negative alias (canonical NULL) never matches the entity anywhere.
CREATE TABLE IF NOT EXISTS entity_aliases (
    entity     TEXT NOT NULL REFERENCES entities(name) ON DELETE CASCADE,
    alias      TEXT NOT NULL,
    canonical  TEXT,
    negative   BOOLEAN NOT NULL DEFAULT FALSE,
    reason     TEXT,
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id  UUID,
    alias_text     TEXT,
    canonical_text TEXT,
    PRIMARY KEY (entity, alias),
    CONSTRAINT entity_aliases_negative_has_no_canonical CHECK ((canonical IS NULL) = negative)
);
-- REQ-2281 (amended 2026-12-04, AN ALIAS KEEPS ITS OWN TEXT): the alias and its canonical name as
-- written, folded with the entity's current name rules each time they are read. alias and canonical
-- hold their fold as of the write (the key: two spellings folding together are one alias). A row
-- stored before this has no text of its own and is refused by name when read.
ALTER TABLE entity_aliases ADD COLUMN IF NOT EXISTS alias_text TEXT;
ALTER TABLE entity_aliases ADD COLUMN IF NOT EXISTS canonical_text TEXT;

-- REQ-2281: the formatting rules a column adds to its entity's (never a meaning rule), by the
-- column's registered table name.
CREATE TABLE IF NOT EXISTS entity_column_rules (
    table_name  TEXT NOT NULL,
    column_name TEXT NOT NULL,
    rules       JSONB NOT NULL DEFAULT '[]',
    tenant_id   UUID,
    PRIMARY KEY (table_name, column_name)
);

-- REQ-2281 EXCLUSION: a steward excluded a link (domain, table, column and raw value to a hub key)
-- or, with those four NULL, a whole hub entity, with a reason. Reversible, never hard-deleted: a
-- reversal is recorded on the row. A refresh never recreates what an active exclusion names.
CREATE TABLE IF NOT EXISTS entity_exclusions (
    id              SERIAL PRIMARY KEY,
    -- DEFERRABLE: a deploy clears then re-inserts entities in one transaction; exclusions survive.
    entity          TEXT NOT NULL REFERENCES entities(name) DEFERRABLE INITIALLY DEFERRED,
    hub_key         TEXT NOT NULL,
    domain_id       TEXT,
    table_name      TEXT,
    column_name     TEXT,
    raw_value       TEXT,
    reason          TEXT NOT NULL,
    excluded_by     TEXT,
    excluded_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    reversed        BOOLEAN NOT NULL DEFAULT FALSE,
    reversal_reason TEXT,
    reversed_by     TEXT,
    reversed_at     TIMESTAMPTZ,
    tenant_id       UUID,
    CONSTRAINT entity_exclusions_link_complete CHECK (
        (domain_id IS NULL AND table_name IS NULL AND column_name IS NULL AND raw_value IS NULL)
        OR (domain_id IS NOT NULL AND table_name IS NOT NULL AND column_name IS NOT NULL
            AND raw_value IS NOT NULL)
    )
);

-- REQ-2394: the key of each hub row, a random v4 UUID held against what the hub row is: its
-- identity, a digest of its entity and its least name or identifier node. Kept once for the org, so
-- every region's build and the text scanner give one hub row one key. A row is never removed, and a
-- key is random, so none is given to a second identity. Read by the build and the scanner alone, and served nowhere.
CREATE TABLE IF NOT EXISTS entity_hub_keys (
    entity    TEXT NOT NULL,
    identity  UUID NOT NULL,            -- an md5, 16 bytes
    hub_key   UUID NOT NULL,
    tenant_id UUID,
    PRIMARY KEY (entity, identity)
);

-- REQ-2375: what a steward decided of a hub row held for gathering too much, by the key it has when
-- it merges: 'release' lets it merge, 'apart' keeps its rows apart, at every refresh. Kept beside
-- the key it names, which is never removed, so an entity made again keeps its choices.
CREATE TABLE IF NOT EXISTS entity_held_decisions (
    entity     TEXT NOT NULL,
    hub_key    TEXT NOT NULL,
    decision   TEXT NOT NULL CONSTRAINT entity_held_decisions_decision_check
        CHECK (decision IN ('release', 'apart')),
    decided_by TEXT,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id  UUID,
    PRIMARY KEY (entity, hub_key)
);

-- REQ-2394: the key of each linked source row, a random v4 UUID held against the row's locator, a
-- digest of its entity, its table and its key's values. Kept once for the org as a hub row's is, so
-- a link's row_key is the same in every region and in a store built again from nothing. Read by the
-- build alone, and served nowhere.
CREATE TABLE IF NOT EXISTS entity_row_keys (
    entity    TEXT NOT NULL,
    locator   UUID NOT NULL,            -- an md5, 16 bytes
    row_key   UUID NOT NULL,
    tenant_id UUID,
    PRIMARY KEY (entity, locator)
);

-- REQ-2282: a name the statistical model found, under its type's key (text_person,
-- text_organization, ...; its type handled 'review' or 'add'): normalized by its type's name rules,
-- with its display form, the model's best confidence, how many texts it was found in and a few of
-- them. An 'add' name is approved at once, which keeps it as its type; a 'review' name waits in the
-- review list. (Amended 2026-12-27) An approved name is a row of the entity its type's names are
-- rows of (entities.text_type), which resolved_to names.
CREATE TABLE IF NOT EXISTS text_entity_names (
    entity        TEXT NOT NULL,
    norm_value    TEXT NOT NULL,
    display_value TEXT NOT NULL,
    confidence    DOUBLE PRECISION NOT NULL,
    mentions      INTEGER NOT NULL DEFAULT 1,
    examples      JSONB NOT NULL DEFAULT '[]',
    approved      BOOLEAN NOT NULL DEFAULT FALSE,
    rejected      BOOLEAN NOT NULL DEFAULT FALSE,
    found_by      TEXT NOT NULL DEFAULT 'model',
    decided_by    TEXT,
    decided_at    TIMESTAMPTZ,
    first_found   TIMESTAMPTZ NOT NULL DEFAULT now(),
    text_recorded BOOLEAN NOT NULL DEFAULT FALSE,
    alias_of      TEXT,
    resolved_to   JSONB NOT NULL DEFAULT '[]',
    tenant_id     UUID,
    PRIMARY KEY (entity, norm_value),
    CONSTRAINT text_entity_names_one_decision CHECK (NOT (approved AND rejected))
);
-- REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): whether the text the name was found in
-- is among its entity's text_entity_sources. A name found before texts were recorded came from a text
-- not known, so it is shown to nobody until a scan finds it again.
ALTER TABLE text_entity_names ADD COLUMN IF NOT EXISTS text_recorded BOOLEAN NOT NULL DEFAULT FALSE;
-- REQ-2282 (amended 2026-12-26): what a steward made of the name. alias_of: another name of its
-- own type, normalized, whose row it is. resolved_to: the entities it was given to,
-- each {"entity"} (a row of its own there) or {"entity", "alias", "canonical"} (a steward's alias).
ALTER TABLE text_entity_names ADD COLUMN IF NOT EXISTS alias_of TEXT;
ALTER TABLE text_entity_names ADD COLUMN IF NOT EXISTS resolved_to JSONB NOT NULL DEFAULT '[]';

-- REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): every text column a built-in text
-- entity's found names were read from (each a scan found one in, and those scanned at each build),
-- kept after the column is no longer scanned: a found name records no text it was found in, so it is judged by every
-- one of them.
CREATE TABLE IF NOT EXISTS text_entity_sources (
    entity      TEXT NOT NULL,
    table_id    INTEGER NOT NULL,
    column_name TEXT NOT NULL,
    tenant_id   UUID,
    PRIMARY KEY (entity, table_id, column_name)
);

-- REQ-2282: a found ontology edge, aggregated from the row-level mentions of one scanned text
-- column (section_id '') or one section of a library sections table: to an entity's hub row, a
-- term, a table or a column, with a score and a count. 'found' edges enter no review queue; a
-- steward promotes one to 'curated' or excludes it ('excluded', kept so no scan finds it again).
CREATE TABLE IF NOT EXISTS entity_text_edges (
    id              SERIAL PRIMARY KEY,
    source_domain   TEXT NOT NULL,
    source_table_id INTEGER NOT NULL,
    source_table    TEXT NOT NULL,
    source_column   TEXT NOT NULL,
    section_id      TEXT NOT NULL DEFAULT '',
    target_kind     TEXT NOT NULL CHECK (target_kind IN ('entity', 'term', 'table', 'column')),
    target_key      TEXT NOT NULL,
    entity          TEXT,
    score           DOUBLE PRECISION NOT NULL,
    mentions        INTEGER NOT NULL,
    curation_state  TEXT NOT NULL DEFAULT 'found' CHECK (curation_state IN ('found', 'curated', 'excluded')),
    reason          TEXT,
    decided_by      TEXT,
    decided_at      TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id       UUID,
    UNIQUE (source_table_id, source_column, section_id, target_kind, target_key)
);

-- REQ-2282: curation_state reaches an entity_text_edges table that predates it. That table's
-- column was named origin, which the config seed forbids as a column name; a plane laid out with it
-- keeps each edge's state, then loses the old column (its NOT NULL and CHECK would fail every
-- insert that no longer sets it).
ALTER TABLE entity_text_edges ADD COLUMN IF NOT EXISTS curation_state TEXT NOT NULL DEFAULT 'found'
    CHECK (curation_state IN ('found', 'curated', 'excluded'));
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = current_schema() AND table_name = 'entity_text_edges'
                 AND column_name = 'origin') THEN
        UPDATE entity_text_edges SET curation_state = origin;
    END IF;
END $$;
ALTER TABLE entity_text_edges DROP COLUMN IF EXISTS origin;

-- REQ-2281 rule 11 (amended 2026-12-03): the closed list of entity relationship types, the review
-- of proposed unifications and its log are retired; an entity edge is served under its type.
-- CASCADE drops the edge exclusions' foreign key to the list, never the exclusions.
DROP TABLE IF EXISTS entity_relationship_edge_log;
DROP TABLE IF EXISTS entity_relationship_edges;
DROP TABLE IF EXISTS entity_edge_types CASCADE;

-- REQ-2281 EXCLUSION, of an edge: a steward excluded the edge from one hub key to another of a
-- type (in one domain's edge table, or with domain_id NULL in every domain's), with a reason.
-- Reversible, never hard-deleted; a refresh never recreates what an active exclusion names.
CREATE TABLE IF NOT EXISTS entity_edge_exclusions (
    id              SERIAL PRIMARY KEY,
    edge_type       TEXT NOT NULL,
    from_key        TEXT NOT NULL,
    to_key          TEXT NOT NULL,
    domain_id       TEXT,
    reason          TEXT NOT NULL,
    excluded_by     TEXT,
    excluded_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    reversed        BOOLEAN NOT NULL DEFAULT FALSE,
    reversal_reason TEXT,
    reversed_by     TEXT,
    reversed_at     TIMESTAMPTZ,
    tenant_id       UUID
);

CREATE TABLE IF NOT EXISTS materialized_views (
    id              TEXT PRIMARY KEY,
    source_tables   JSONB NOT NULL,
    target_catalog  TEXT NOT NULL,
    target_schema   TEXT NOT NULL,
    target_table    TEXT NOT NULL,
    refresh_interval INTEGER NOT NULL DEFAULT 300,
    enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    join_pattern    JSONB,          -- {left_table, left_column, right_table, right_column, join_type}
    custom_sql      TEXT,           -- custom SELECT for the MV
    expose_in_sdl   BOOLEAN NOT NULL DEFAULT FALSE,
    sdl_config      JSONB,          -- {domain_id, columns}
    -- REQ-1922: the view's definition; each region's build of it is mv_build_state (state store).
    -- REQ-961/962: temporal-processing declaration (calendar-bounded windows + freshness contract).
    calendar          TEXT,
    grain             TEXT,
    allowed_lateness  INTEGER NOT NULL DEFAULT 0,
    expected_events   JSONB,          -- freshness-contract inputs; NULL = all SQL-lineage inputs
    business_day_grain BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE materialized_views ADD COLUMN IF NOT EXISTS calendar TEXT;
ALTER TABLE materialized_views ADD COLUMN IF NOT EXISTS grain TEXT;
ALTER TABLE materialized_views ADD COLUMN IF NOT EXISTS allowed_lateness INTEGER NOT NULL DEFAULT 0;
ALTER TABLE materialized_views ADD COLUMN IF NOT EXISTS expected_events JSONB;
ALTER TABLE materialized_views ADD COLUMN IF NOT EXISTS business_day_grain BOOLEAN NOT NULL DEFAULT FALSE;

-- REQ-879, REQ-1922: a region's build of a materialized view (its state store): the record of what
-- the region built (region names it) and the fleet's refresh coordination (claim, lease, the
-- REQ-862 version stamps the claim dedups on).
CREATE TABLE IF NOT EXISTS mv_build_state (
    mv_id           TEXT PRIMARY KEY,
    region          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'stale'
                    CHECK (status IN ('fresh', 'stale', 'refreshing', 'disabled')),
    last_refresh_at TIMESTAMPTZ,
    row_count       INTEGER,
    last_error      TEXT,
    writer          TEXT,
    lease_until     TIMESTAMPTZ,
    materialized_definition_version TEXT,
    -- REQ-2131: of a view that keeps its history, the time of the first version recorded by a build
    -- of that definition (ISO 8601), or 'whole' when every version is of it; NULL = not known.
    log_since       TEXT,
    materialized_input_version      TEXT,
    snapshot_id     TEXT,
    index_state     JSONB,  -- REQ-2015: the indexes its standing landing asked for, as a replica's
    -- REQ-2249: a view kept by its code resolver's @change function: the cursor stored after its
    -- last successful apply (JSON; NULL = none yet) and when it was last rebuilt whole.
    change_cursor     TEXT,
    change_rebuilt_at TIMESTAMPTZ,
    built_at          TIMESTAMPTZ  -- REQ-1920: when the build its stored rows are from completed
);
ALTER TABLE mv_build_state ADD COLUMN IF NOT EXISTS index_state JSONB;
ALTER TABLE mv_build_state ADD COLUMN IF NOT EXISTS change_cursor TEXT;
ALTER TABLE mv_build_state ADD COLUMN IF NOT EXISTS change_rebuilt_at TIMESTAMPTZ;
ALTER TABLE mv_build_state ADD COLUMN IF NOT EXISTS built_at TIMESTAMPTZ;
ALTER TABLE mv_build_state ADD COLUMN IF NOT EXISTS log_since TEXT;

-- REQ-1317: governed metric definitions — named aggregates with query-time grain.
-- from_fact marks a metric auto-registered from a fact spec's measure (REQ-1320).
CREATE TABLE IF NOT EXISTS metrics (
    name        TEXT PRIMARY KEY,
    expression  TEXT NOT NULL,
    datatype    TEXT,
    description TEXT,
    ai_context  TEXT,  -- REQ-1319: definition text for AI consumers
    visible_to  JSONB NOT NULL DEFAULT '["*"]',
    from_fact   TEXT,
    -- REQ-2319: listed in every domain, not only the domains it reads.
    public      BOOLEAN NOT NULL DEFAULT FALSE,
    -- REQ-2248: deleting it retires it -- the row, its name and its file are kept, out of
    -- service, with why (status_reason), who (status_by) and when (status_at), as a term's.
    retired       BOOLEAN NOT NULL DEFAULT FALSE,
    status_reason TEXT,
    status_by     TEXT,
    status_at     TIMESTAMPTZ
);
-- REQ-2248: the retirement columns, for a table created before them.
ALTER TABLE metrics ADD COLUMN IF NOT EXISTS retired BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE metrics ADD COLUMN IF NOT EXISTS status_reason TEXT;
ALTER TABLE metrics ADD COLUMN IF NOT EXISTS status_by TEXT;
ALTER TABLE metrics ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ;
ALTER TABLE metrics ADD COLUMN IF NOT EXISTS public BOOLEAN NOT NULL DEFAULT FALSE;  -- REQ-2319
-- REQ-2243: the glossary term a metric names, as a table names its class term: its definition and
-- calculation method are read beside the metric. The term's deletion leaves the metric unnamed.
ALTER TABLE metrics ADD COLUMN IF NOT EXISTS term_id INTEGER
    REFERENCES glossary_terms(id) ON DELETE SET NULL;

-- REQ-2208: the row rule, role and metric columns on a table that predates them, then a tag on a
-- metric goes with the metric.
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS rls_rule_id INTEGER REFERENCES rls_rules(id) ON DELETE CASCADE;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS role_id TEXT REFERENCES roles(id) ON DELETE CASCADE;
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS metric_name TEXT;
DO $$ BEGIN
    ALTER TABLE tag_assignments ADD CONSTRAINT tag_assignments_metric_name_fkey
        FOREIGN KEY (metric_name) REFERENCES metrics(name) ON DELETE CASCADE ON UPDATE CASCADE;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- REQ-2515: a property graph declared over the model (CREATE PROPERTY GRAPH), in one domain. It holds
-- no data: its definition is its statement with every part written. Its name is the one SQL reads it
-- by, its domain's SQL schema and its own. The domain it sits in is not removed while it stands.
CREATE TABLE IF NOT EXISTS property_graphs (
    name                TEXT PRIMARY KEY,
    domain_id           TEXT NOT NULL REFERENCES domains(id),
    definition          TEXT NOT NULL
);

-- REQ-2465: an agent, a named setup of the MCP server for one subject, in one domain. It names the
-- other domains it works within, the roles granted its use, its featured commands and its skills; it
-- holds no code and no tables. Its text reaches a model, so writing one is a right of its own
-- (agent_rw). The domain it sits in is not removed while it stands (the reference registry).
CREATE TABLE IF NOT EXISTS agents (
    name                TEXT PRIMARY KEY,
    domain_id           TEXT NOT NULL REFERENCES domains(id),
    other_domains       JSONB NOT NULL DEFAULT '[]',
    roles               JSONB NOT NULL,
    commands            JSONB NOT NULL DEFAULT '[]',
    instructions        TEXT,
    skills              JSONB NOT NULL DEFAULT '[]',
    opening_message     TEXT,
    suggested_questions JSONB NOT NULL DEFAULT '[]',
    chat_page           BOOLEAN NOT NULL DEFAULT FALSE,
    contract            JSONB,              -- what it asks and returns (agents/contract.py)
    settings            JSONB NOT NULL DEFAULT '[]',
    layout              JSONB NOT NULL DEFAULT '[]',
    purpose             TEXT,
    update_when         TEXT,               -- what should update its results, in plain words
    plan                JSONB NOT NULL DEFAULT '[{"name": "answer", "does": "model"}]',
    views               JSONB NOT NULL DEFAULT '[]',
    hints               JSONB NOT NULL DEFAULT '{}', -- REQ-2478: what its author declares of it
    sites               JSONB NOT NULL DEFAULT '[]'  -- where its chat may be embedded (REQ-2468)
);
ALTER TABLE agents ADD COLUMN IF NOT EXISTS contract JSONB;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS settings JSONB NOT NULL DEFAULT '[]';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS layout JSONB NOT NULL DEFAULT '[]';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS purpose TEXT;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS update_when TEXT;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS plan JSONB NOT NULL
    DEFAULT '[{"name": "answer", "does": "model"}]';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS views JSONB NOT NULL DEFAULT '[]';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS hints JSONB NOT NULL DEFAULT '{}';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS sites JSONB NOT NULL DEFAULT '[]';
-- REQ-2465: a person's own values for the settings an agent lets them set, read and written only by
-- their own user_id. agent_name is no foreign key: a deploy clears the agents and writes them again
-- (core/env_deploy.py), and a person's values outlast it. Deleting the agent takes them (the
-- reference registry). A value the agent no longer takes is not in force (agents/contract.py).
CREATE TABLE IF NOT EXISTS agent_setting_values (
    user_id    TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    setting    TEXT NOT NULL,
    value      JSONB NOT NULL,
    PRIMARY KEY (user_id, agent_name, setting)
);
-- REQ-2471: what a person approved an agent to do without asking, in their own words, and the roles
-- they acted as when they gave it. No foreign key, for the reason above.
CREATE TABLE IF NOT EXISTS agent_approvals (
    user_id    TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    text       TEXT NOT NULL,
    roles      JSONB NOT NULL,
    given_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (user_id, agent_name)
);
-- REQ-2471: what an agent did by itself for a person, and what it asks them while they are away.
CREATE TABLE IF NOT EXISTS agent_own_actions (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    at         TIMESTAMPTZ NOT NULL,
    trigger_id TEXT,                   -- the trigger that started it; NULL in a conversation
    says       TEXT NOT NULL,          -- what covered it, what it asks, or its closing word
    command    TEXT,
    arguments  JSONB,
    statement  TEXT,
    reads      TEXT,                   -- the query of the rows the statement touches
    outcome    TEXT NOT NULL,          -- running | succeeded | failed | waiting | dismissed | said
    error      TEXT,
    earlier    JSONB,                  -- the rows as they were, as the person may see them
    read_as    TEXT                    -- how the role that read them reads their table
);
CREATE INDEX IF NOT EXISTS agent_own_actions_person ON agent_own_actions (user_id, agent_name, at);
ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS agent_name TEXT;
DO $$ BEGIN
    ALTER TABLE tag_assignments ADD CONSTRAINT tag_assignments_agent_name_fkey
        FOREIGN KEY (agent_name) REFERENCES agents(name) ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- REQ-962: named, shared, VERSIONED calendars — the temporal-window boundary source. Holiday/
-- business-day set is captured per version so a replay reproduces the same window existence.
CREATE TABLE IF NOT EXISTS calendars (
    name                TEXT NOT NULL,
    version             TEXT NOT NULL,
    base_system         TEXT NOT NULL DEFAULT 'gregorian'
                        CHECK (base_system IN ('gregorian', 'fiscal', 'retail_445')),
    tz                  TEXT NOT NULL DEFAULT 'UTC',
    fiscal_anchor_month INTEGER NOT NULL DEFAULT 1,
    fiscal_anchor_day   INTEGER NOT NULL DEFAULT 1,
    retail_anchor       DATE,
    week_start          INTEGER NOT NULL DEFAULT 0,
    holidays            JSONB NOT NULL DEFAULT '[]',
    weekend             JSONB NOT NULL DEFAULT '[5, 6]',
    day_close           TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (name, version)
);
ALTER TABLE calendars ADD COLUMN IF NOT EXISTS day_close TEXT;

CREATE TABLE IF NOT EXISTS mv_refresh_log (
    id          SERIAL PRIMARY KEY,
    mv_id       TEXT NOT NULL,  -- REQ-1922: state store; no foreign key into the model
    status      TEXT NOT NULL CHECK (status IN ('success', 'failure')),
    row_count   INTEGER,
    duration_ms INTEGER,
    error       TEXT,
    definition_version TEXT,
    input_version      TEXT,
    input_version_kind TEXT,
    trace_id           TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE mv_refresh_log ADD COLUMN IF NOT EXISTS definition_version TEXT;
ALTER TABLE mv_refresh_log ADD COLUMN IF NOT EXISTS input_version TEXT;
ALTER TABLE mv_refresh_log ADD COLUMN IF NOT EXISTS input_version_kind TEXT;
ALTER TABLE mv_refresh_log ADD COLUMN IF NOT EXISTS trace_id TEXT;
-- J1158: FK on mv_id removed (commit c43e33c3); mv_refresh_log is a state store with no FK.
ALTER TABLE mv_refresh_log DROP CONSTRAINT IF EXISTS mv_refresh_log_mv_id_fkey;

-- REQ-877: opt-in per-MV ROW-LEVEL delta ledger (append-only; store-independent, never stamped on
-- the target). One event per changed key per refresh version: change_type, row_key, the row hashes
-- (change detection over the hash-excluded projection), and the row VALUES (value-delta tier for
-- REQ-878 full-content point-in-time reconstruction). Delete carries old_values; insert new_values.
CREATE TABLE IF NOT EXISTS mv_delta_ledger (
    id                 SERIAL PRIMARY KEY,
    mv_id              TEXT NOT NULL,  -- REQ-1922: state store; no foreign key into the model
    refresh_version    INTEGER NOT NULL,
    definition_version TEXT,
    trace_id           TEXT,
    change_type        TEXT NOT NULL CHECK (change_type IN ('insert', 'update', 'delete')),
    row_key            TEXT NOT NULL,
    old_hash           TEXT,
    new_hash           TEXT,
    old_values         JSONB,
    new_values         JSONB,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- J1158: FK on mv_id removed (commit c43e33c3); mv_delta_ledger is a state store with no FK.
ALTER TABLE mv_delta_ledger DROP CONSTRAINT IF EXISTS mv_delta_ledger_mv_id_fkey;

-- Column-Level Masking (Phase Q) — masking rules are inline on table_columns.

-- Approved-query / GPQ registry removed (REQ-001/003) — access is governed solely by
-- table/view + relationship rights. The persisted_queries and approval_log tables are
-- deprecated and no longer created. (Apollo APQ — REQ-288-291 — is separate, lives in
-- Redis, and is unaffected.)

-- REQ-2129: the model's column lineage edges, folded from its compiled views and statement
-- commands. Derived state: each model build replaces every row; nothing else writes it.
CREATE TABLE IF NOT EXISTS lineage_edges (
    id                 SERIAL PRIMARY KEY,
    source_relation    TEXT NOT NULL,
    source_column      TEXT NOT NULL,
    target_relation    TEXT NOT NULL,
    target_column      TEXT NOT NULL,
    via                TEXT NOT NULL,
    via_kind           TEXT NOT NULL CONSTRAINT lineage_edges_via_kind_check
                       CHECK (via_kind IN ('view', 'command')),
    source_table_id    INTEGER,
    source_column_name TEXT,
    target_table_id    INTEGER,
    target_column_name TEXT,
    -- REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): the target is the source passed through
    -- unchanged (provisa.lineage.edges.fold), so the view is not where the value originates.
    passthrough        BOOLEAN NOT NULL DEFAULT FALSE
);
ALTER TABLE lineage_edges ADD COLUMN IF NOT EXISTS passthrough BOOLEAN NOT NULL DEFAULT FALSE;

-- REQ-2229: what OpenLineage events reported: one row per dataset of a job's latest run. Kept apart
-- from lineage_edges, which each model build replaces whole.
CREATE TABLE IF NOT EXISTS openlineage_run_datasets (
    id                SERIAL PRIMARY KEY,
    job_namespace     TEXT NOT NULL,
    job_name          TEXT NOT NULL,
    run_id            TEXT NOT NULL,
    event_time        TIMESTAMPTZ NOT NULL,
    direction         TEXT NOT NULL CONSTRAINT openlineage_run_datasets_direction_check
                      CHECK (direction IN ('input', 'output')),
    dataset_namespace TEXT NOT NULL,
    dataset_name      TEXT NOT NULL,
    column_lineage    JSONB NOT NULL DEFAULT '{}',
    CONSTRAINT openlineage_run_datasets_key UNIQUE
        (job_namespace, job_name, run_id, direction, dataset_namespace, dataset_name)
);

-- REQ-2263: each dataset's latest schema, documentation and ownership facet any OpenLineage event
-- carried, with the run and event time it came from. One row per dataset and facet.
CREATE TABLE IF NOT EXISTS openlineage_dataset_facets (
    dataset_namespace TEXT NOT NULL,
    dataset_name      TEXT NOT NULL,
    facet             TEXT NOT NULL CONSTRAINT openlineage_dataset_facets_facet_check
                      CHECK (facet IN ('schema', 'documentation', 'ownership')),
    payload           JSONB NOT NULL,
    run_id            TEXT NOT NULL,
    event_time        TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (dataset_namespace, dataset_name, facet)
);

-- REQ-2125: the governed table each checker table's contract scans, as the model build resolved
-- it. Derived state: each build replaces every row.
CREATE TABLE IF NOT EXISTS checker_targets (
    table_id         INTEGER PRIMARY KEY,
    checked_table_id INTEGER NOT NULL
);

-- REQ-2219: who owns each data product and relationship, and who stewards each domain. named: a
-- principal its Owner or Steward field names, a person or a role, as entered
-- (provisa.entitlements.owners.named); holds: a person whose entitlement rows of the owner
-- capability name it (a domain's, or a domain above it), a named role's holders among them, as
-- provisa.entitlements.owners.holders reads them. Rights come from holds alone. Derived state for
-- the meta views: each build replaces every row, as does a save of an Owner or Steward field.
CREATE TABLE IF NOT EXISTS object_owners (
    object_kind    TEXT NOT NULL CHECK (object_kind IN ('data_product', 'domain', 'relationship')),
    object_id      TEXT NOT NULL,
    principal_kind TEXT NOT NULL CHECK (principal_kind IN ('person', 'role')),
    principal      TEXT NOT NULL,
    named          BOOLEAN NOT NULL,
    holds          BOOLEAN NOT NULL,
    PRIMARY KEY (object_kind, object_id, principal_kind, principal)
);

-- REQ-194: the names table of the last model version built -- every model object's name on every
-- surface, with the naming problems found in it. Derived state: each build replaces every row.
CREATE TABLE IF NOT EXISTS model_names (
    object_kind   TEXT NOT NULL,
    object_id     TEXT NOT NULL,
    surface       TEXT NOT NULL,
    name          TEXT NOT NULL,
    physical_name TEXT NOT NULL,
    label         TEXT NOT NULL,
    domain_id     TEXT NOT NULL DEFAULT '',
    -- 64-bit: a served entity table's id (hub, link or edge; entities.served) is at or below
    -- -(2^40).
    table_id      BIGINT,
    is_alias      BOOLEAN NOT NULL DEFAULT FALSE,
    warnings      JSONB NOT NULL DEFAULT '[]',
    -- REQ-194 (A COLUMN'S PRIME GROUNDED TERM): a column's owning Property term and its ontology
    -- name (REQ-2163), on each of the column's rows; NULL on every other row.
    prime_term    TEXT,
    prime_term_ontology_name TEXT,
    PRIMARY KEY (object_kind, object_id, surface)
);
ALTER TABLE model_names ADD COLUMN IF NOT EXISTS prime_term TEXT;
ALTER TABLE model_names ADD COLUMN IF NOT EXISTS prime_term_ontology_name TEXT;

-- REQ-194: the name clashes the last model build refused, each naming both objects. Emptied by a
-- build that refuses none.
CREATE TABLE IF NOT EXISTS model_name_clashes (
    surface  TEXT NOT NULL,
    name     TEXT NOT NULL,
    holder   TEXT NOT NULL,
    newcomer TEXT NOT NULL,
    message  TEXT NOT NULL,
    PRIMARY KEY (surface, name, newcomer)
);

-- REQ-2132: each checker table's latest scan, written in the scan's own transaction. A table with
-- no row has never run; the dry run writes none.
CREATE TABLE IF NOT EXISTS checker_latest_runs (
    table_id  INTEGER PRIMARY KEY,
    scan_id   TEXT NOT NULL,
    scan_time TIMESTAMPTZ NOT NULL,
    outcome   TEXT NOT NULL CONSTRAINT checker_latest_runs_outcome_check
              CHECK (outcome IN ('pass', 'fail'))
);

-- REQ-2158: each product member's latest declared-logical-type check, every offer contract on it
-- against its source's columns now. A member with no row has never been checked or holds no
-- contract. ``failing``: each column that failed, by offer, its declared logicalType and live type
-- (null: the column is gone).
CREATE TABLE IF NOT EXISTS contract_type_checks (
    table_id   INTEGER PRIMARY KEY,
    checked_at TIMESTAMPTZ NOT NULL,
    outcome    TEXT NOT NULL CONSTRAINT contract_type_checks_outcome_check
               CHECK (outcome IN ('pass', 'fail')),
    failing    JSONB NOT NULL
);

-- REQ-2371 (amended 2026-12-03, kind checks run on demand and on a schedule): the latest scheduled
-- run of the relationship kind checks: when it ran, how many findings each check listed
-- (``counts``: check -> findings), and how many checks it did not run for want of a read right.
-- Counts and relationship ids only, never a value.
CREATE TABLE IF NOT EXISTS relationship_check_runs (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    ran_at  TIMESTAMPTZ NOT NULL,
    counts  JSONB NOT NULL,
    unread  INTEGER NOT NULL,
    findings JSONB NOT NULL
);
-- REQ-2259 (amended 2026-12-04): ``findings`` -- each check's findings by the relationship ids each
-- concerns (check -> [[relationship id]]), so a reader's domain selection narrows the counts. A run
-- recorded before it has no findings to narrow by, so it is dropped and the next scheduled run
-- records the latest; until then none has run.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = current_schema()
                     AND table_name = 'relationship_check_runs' AND column_name = 'findings') THEN
        DELETE FROM relationship_check_runs;
        ALTER TABLE relationship_check_runs ADD COLUMN IF NOT EXISTS findings JSONB NOT NULL;
    END IF;
END $$;

-- Relationship Discovery Candidates (Phase R)
CREATE TABLE IF NOT EXISTS relationship_candidates (
    id              SERIAL PRIMARY KEY,
    source_table_id INTEGER NOT NULL REFERENCES registered_tables(id),
    target_table_id INTEGER NOT NULL REFERENCES registered_tables(id),
    source_column   TEXT NOT NULL,
    target_column   TEXT NOT NULL,
    cardinality     TEXT NOT NULL,
    confidence      REAL NOT NULL,
    reasoning       TEXT,
    suggested_name  TEXT,
    status          TEXT NOT NULL DEFAULT 'suggested'
                    CHECK (status IN ('suggested', 'accepted', 'rejected', 'expired')),
    scope           TEXT NOT NULL,
    rejection_reason TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source_table_id, source_column, target_table_id, target_column)
);
ALTER TABLE relationship_candidates ADD COLUMN IF NOT EXISTS suggested_name TEXT;

-- REQ-2495: what a BI source's model proposes beside its relationships and glossary terms: a
-- backing table to register, or a metric; suggested until a person accepts or rejects it.
CREATE TABLE IF NOT EXISTS bi_proposals (
    id          SERIAL PRIMARY KEY,
    source_id   TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    model       TEXT NOT NULL,
    kind        TEXT NOT NULL CONSTRAINT bi_proposals_kind_check CHECK (kind IN ('table', 'metric')),
    name        TEXT NOT NULL,
    payload     JSONB NOT NULL,
    unresolved  TEXT,
    status      TEXT NOT NULL DEFAULT 'suggested'
                CONSTRAINT bi_proposals_status_check
                CHECK (status IN ('suggested', 'accepted', 'rejected')),
    decided_by  TEXT,
    decided_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source_id, model, kind, name)
);

-- REQ-2221: the connectors this organization offers: the model's `connectors:` block, promoted
-- with the model. path and build_command are the CLI's build settings; the server keeps them so the
-- block reads back whole, and acts on neither.
CREATE TABLE IF NOT EXISTS connectors (
    name            TEXT PRIMARY KEY,
    git             TEXT NOT NULL,
    ref             TEXT NOT NULL,
    "commit"        TEXT NOT NULL,
    path            TEXT NOT NULL DEFAULT '',
    build_command   TEXT NOT NULL DEFAULT '',
    language        TEXT NOT NULL CHECK (language IN ('node', 'python', 'go')),
    image           TEXT NOT NULL,
    digest          TEXT NOT NULL,
    code_hash       TEXT NOT NULL,
    arch            TEXT NOT NULL CHECK (arch IN ('amd64', 'arm64')),
    requires        JSONB NOT NULL DEFAULT '[]',
    -- From the project's standard file (connector.yaml): what the connector store shows, and the
    -- standard source settings it sets.
    description     TEXT NOT NULL DEFAULT '',
    icon            TEXT NOT NULL DEFAULT '',
    settings        JSONB NOT NULL DEFAULT '[]'
);
ALTER TABLE connectors ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
ALTER TABLE connectors ADD COLUMN IF NOT EXISTS icon TEXT NOT NULL DEFAULT '';
ALTER TABLE connectors ADD COLUMN IF NOT EXISTS settings JSONB NOT NULL DEFAULT '[]';

-- Kafka Sources (Phase V)
CREATE TABLE IF NOT EXISTS kafka_sources (
    id                  TEXT PRIMARY KEY,
    bootstrap_servers   TEXT NOT NULL,
    schema_registry_url TEXT,
    auth_type           TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- REQ-1919: the source as its configuration wrote it (topics, windows, discriminators, auth;
    -- a credential stays its reference). The model store holds it once a configuration seeded it.
    spec                JSONB
);
ALTER TABLE kafka_sources ADD COLUMN IF NOT EXISTS spec JSONB;
ALTER TABLE kafka_sources ALTER COLUMN bootstrap_servers SET DEFAULT '';

-- REQ-1491, REQ-1942: how this environment reaches -- a connection given in it (own), one copied from its parent
-- (copied), or nothing (unbound) -- the cluster's bootstrap servers. A copy between environments carries the
-- row and never the binding, and an empty value is not an absent one, so an unbound kafka source is
-- MARKED rather than blanked and the query path refuses to dial whatever is local to the node.
ALTER TABLE kafka_sources ADD COLUMN IF NOT EXISTS binding TEXT NOT NULL DEFAULT 'own' CHECK (binding IN ('own', 'copied', 'unbound'));

CREATE TABLE IF NOT EXISTS kafka_topics (
    id              SERIAL PRIMARY KEY,
    source_id       TEXT NOT NULL REFERENCES kafka_sources(id) ON DELETE CASCADE,
    topic           TEXT NOT NULL,
    table_name      TEXT NOT NULL UNIQUE,
    schema_source   TEXT NOT NULL DEFAULT 'registry'
                    CHECK (schema_source IN ('registry', 'manual', 'sample')),
    value_format    TEXT NOT NULL DEFAULT 'json'
                    CHECK (value_format IN ('json', 'avro', 'protobuf')),
    columns         JSONB NOT NULL DEFAULT '[]',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source_id, topic)
);

-- API Sources (Phase U)
CREATE TABLE IF NOT EXISTS api_sources (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL CHECK (type IN ('openapi', 'graphql_api', 'grpc_api', 'neo4j', 'sparql', 'quickbooks')),
    base_url    TEXT NOT NULL,
    spec_url    TEXT,
    auth        BYTEA,  -- REQ-686: API auth (keys/tokens) encrypted at rest
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE api_sources ALTER COLUMN base_url SET DEFAULT '';

-- REQ-1491, REQ-1942: how this environment reaches -- a connection given in it (own), one copied from its parent
-- (copied), or nothing (unbound) -- the API's base URL and auth. A copy between environments carries the
-- row and never the binding, and an empty value is not an absent one, so an unbound API source is
-- MARKED rather than blanked and the query path refuses to dial whatever is local to the node.
ALTER TABLE api_sources ADD COLUMN IF NOT EXISTS binding TEXT NOT NULL DEFAULT 'own' CHECK (binding IN ('own', 'copied', 'unbound'));

-- REQ-2228: what is held of a dbt source's manifest: its definitions, never the document.
CREATE TABLE IF NOT EXISTS dbt_manifests (
    source_id   TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    definitions TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- REQ-2228, REQ-858: what dbt's run results last said of each node it builds. built_at is when dbt
-- last built it, kept through a later run that failed.
CREATE TABLE IF NOT EXISTS dbt_node_runs (
    source_id    TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    unique_id    TEXT NOT NULL,
    status       TEXT NOT NULL,
    generated_at TIMESTAMPTZ NOT NULL,
    built_at     TIMESTAMPTZ,
    PRIMARY KEY (source_id, unique_id)
);

CREATE TABLE IF NOT EXISTS api_endpoints (
    id              SERIAL PRIMARY KEY,
    source_id       TEXT NOT NULL REFERENCES api_sources(id) ON DELETE CASCADE,
    path            TEXT NOT NULL,
    method          TEXT NOT NULL DEFAULT 'GET',
    -- A table is named within its source: two sources may each register a table of one name.
    table_name      TEXT NOT NULL,
    columns         JSONB NOT NULL,
    ttl             INTEGER NOT NULL DEFAULT 300,
    response_root   TEXT,
    error_path      TEXT,
    pk_column       TEXT,
    pagination      JSONB,
    -- REQ-1668: query-API endpoints (neo4j): how the request body is encoded, the query it
    -- carries, and the normalizer that flattens the response. NULL on plain REST endpoints.
    body_encoding       TEXT,
    query_template      TEXT,
    response_normalizer TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT api_endpoints_source_table_key UNIQUE (source_id, table_name)
);

DO $$ BEGIN
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS response_root TEXT;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS error_path TEXT;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS pk_column TEXT;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS pagination JSONB;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS max_concurrency INTEGER;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS default_params JSONB;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS promotions JSONB NOT NULL DEFAULT '[]';
    -- REQ-1668/REQ-1683: query-API endpoints (neo4j, sparql)
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS body_encoding TEXT;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS query_template TEXT;
    ALTER TABLE api_endpoints ADD COLUMN IF NOT EXISTS response_normalizer TEXT;
END $$;

-- An endpoint belongs to its source's table: the key moved from table_name alone to the pair, so
-- what the old key allowed the new one does too.
ALTER TABLE api_endpoints DROP CONSTRAINT IF EXISTS api_endpoints_table_name_key;
DO $$ BEGIN
    ALTER TABLE api_endpoints ADD CONSTRAINT api_endpoints_source_table_key
        UNIQUE (source_id, table_name);
EXCEPTION WHEN duplicate_table THEN NULL;
END $$;

-- REQ-1668/REQ-1683/REQ-2197: the query-API source kinds joined the type check after api_sources existed;
-- an org schema created before them still carries the narrower constraint.
DO $$ BEGIN
    ALTER TABLE api_sources DROP CONSTRAINT IF EXISTS api_sources_type_check;
    ALTER TABLE api_sources ADD CONSTRAINT api_sources_type_check
        CHECK (type IN ('openapi', 'graphql_api', 'grpc_api', 'neo4j', 'sparql', 'quickbooks'));
END $$;

-- REQ-434/063: creation-request queue. A governed create (view, relationship)
-- attempted by a user lacking the authority becomes a persisted request that a
-- rights-holder executes or rejects (with an actionable reason).
CREATE TABLE IF NOT EXISTS creation_requests (
    id               SERIAL PRIMARY KEY,
    request_type     TEXT NOT NULL,        -- 'view' | 'relationship' | 'webhook_registration'
    capability       TEXT NOT NULL,        -- capability required to execute
    payload          JSONB NOT NULL,       -- original create input
    requested_by     TEXT,                 -- user_id of the requester
    status           TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'held', 'executed', 'rejected')),
    rejection_reason TEXT,
    resolved_by      TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at      TIMESTAMPTZ
);
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS approvals JSONB NOT NULL DEFAULT '[]';
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS required_approvals INT NOT NULL DEFAULT 1;
-- REQ-2217: the environment a request is for. REQ-2216/REQ-2215: the roles it is addressed to and
-- their members as resolved when it was raised (principals: id, display_name, email), and the
-- roles none could be resolved for, by name.
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS environment TEXT NOT NULL DEFAULT 'prod';
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS addressed_roles JSONB NOT NULL DEFAULT '[]';
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS addressed_members JSONB NOT NULL DEFAULT '[]';
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS unresolved_roles JSONB NOT NULL DEFAULT '[]';
-- REQ-2340: the id a role or column request carries through the request hook and back with its
-- decision; null for a request no hook carries. A column request sent with a request for a new role
-- is held: waits_on is that role request, whose approval names the role on it and makes it pending,
-- and whose rejection ends it.
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS request_id TEXT UNIQUE;
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS waits_on INTEGER REFERENCES creation_requests(id) ON DELETE CASCADE;
-- REQ-2467: an improvement request's thread, oldest first (who wrote each note, when, and the
-- domain it referred the request to, when it did: REQ-1995); the commits of the model's history the
-- person who accepted it made for it; and when its requester was told, in a conversation, what
-- became of it (null: something is still to be told).
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS notes JSONB NOT NULL DEFAULT '[]';
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS changes JSONB NOT NULL DEFAULT '[]';
ALTER TABLE creation_requests ADD COLUMN IF NOT EXISTS told_at TIMESTAMPTZ;
DO $$ BEGIN
    ALTER TABLE creation_requests DROP CONSTRAINT IF EXISTS creation_requests_status_check;
    ALTER TABLE creation_requests ADD CONSTRAINT creation_requests_status_check
        CHECK (status IN ('pending', 'held', 'executed', 'rejected'));
END $$;

-- REQ-2216: ops.requests is subscribable. Every insert, update or delete of a request is reported
-- on this schema's own channel (subscriptions.pg_provider.schema_channel: NOTIFY is database-wide
-- and the org schemas share a database) with the request's id only; the subscription reads the
-- row back through the governed pipeline as the subscriber, so the event is the table's columns.
CREATE OR REPLACE FUNCTION provisa_notify_requests()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  rid int;
BEGIN
  rid := CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END;
  PERFORM pg_notify(
    'provisa_requests_' || substr(md5(TG_TABLE_SCHEMA), 1, 12),
    json_build_object('op', lower(TG_OP), 'row', json_build_object('id', rid))::text
  );
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;
DROP TRIGGER IF EXISTS provisa_sub_requests ON creation_requests;
CREATE TRIGGER provisa_sub_requests
AFTER INSERT OR UPDATE OR DELETE ON creation_requests
FOR EACH ROW EXECUTE FUNCTION provisa_notify_requests();

-- REQ-2216: an approve or decide call carrying an Idempotency-Key applies once; a repeat of the
-- same key by the same caller on the same endpoint is answered with the first call's result.
CREATE TABLE IF NOT EXISTS idempotent_calls (
    scope       TEXT NOT NULL,         -- method and path of the call
    actor       TEXT NOT NULL,         -- the caller's user id
    call_key    TEXT NOT NULL,         -- the Idempotency-Key header
    response    JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (scope, actor, call_key)
);

-- Live Query Engine watermark state (Phase AM, Phase AY)
CREATE TABLE IF NOT EXISTS live_query_state (
    source          TEXT NOT NULL,
    output_type     TEXT NOT NULL,
    last_watermark  TEXT,
    last_polled_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status          TEXT NOT NULL DEFAULT 'active',
    PRIMARY KEY (source, output_type)
);
-- source and output_type nullable here: NOT NULL with no default fails on a table with rows.
ALTER TABLE live_query_state ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE live_query_state ADD COLUMN IF NOT EXISTS output_type TEXT;
ALTER TABLE live_query_state ADD COLUMN IF NOT EXISTS last_watermark TEXT;
ALTER TABLE live_query_state ADD COLUMN IF NOT EXISTS last_polled_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE live_query_state ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';
-- A table from before (source, output_type) has query_id as its primary key, which refuses every
-- row written now. The column stays, with what it holds.
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = 'live_query_state'::regclass AND c.contype = 'p' AND a.attname = 'query_id'
    ) THEN
        ALTER TABLE live_query_state DROP CONSTRAINT live_query_state_pkey;
        ALTER TABLE live_query_state ALTER COLUMN query_id DROP NOT NULL;
    END IF;
END $$;
-- The primary key cannot go on while a row has no key, and nothing says what its key would be
-- (those rows are never read: watermarks are read by source and output_type). Until they are gone a
-- UNIQUE stands in, which NULLs do not collide in, so ON CONFLICT works either way; the first
-- start after they are gone puts the primary key on.
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM live_query_state WHERE source IS NULL OR output_type IS NULL) THEN
        BEGIN
            ALTER TABLE live_query_state ADD CONSTRAINT live_query_state_source_output_type_key
                UNIQUE (source, output_type);
        EXCEPTION WHEN duplicate_table THEN NULL;
        END;
    ELSIF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'live_query_state'::regclass AND contype = 'p'
    ) THEN
        ALTER TABLE live_query_state ADD CONSTRAINT live_query_state_pkey
            PRIMARY KEY (source, output_type);
        ALTER TABLE live_query_state DROP CONSTRAINT IF EXISTS live_query_state_source_output_type_key;
    END IF;
END $$;

-- Tracked DB functions exposed as GraphQL mutations (REQ-205)
CREATE TABLE IF NOT EXISTS tracked_functions (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    source_id     TEXT NOT NULL DEFAULT '',
    schema_name   TEXT NOT NULL DEFAULT 'public',
    function_name TEXT NOT NULL DEFAULT '',
    returns       TEXT NOT NULL DEFAULT '',
    arguments     JSONB NOT NULL DEFAULT '[]',
    visible_to    JSONB NOT NULL DEFAULT '[]',
    domain_id     TEXT NOT NULL DEFAULT '',
    description   TEXT,
    output_columns JSONB,  -- REQ-1159: canonical IR-typed output dataset contract [{name,type}]
    requires_approval BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-1924: each call approved by the hook
    writes_table  TEXT,  -- REQ-1924, REQ-871: "schema.table" of the registered table it writes
    language_bindings JSONB NOT NULL DEFAULT '{}',  -- REQ-2168: the command's name per language
    source_type   TEXT,  -- REQ-1986: the returned row's type as the source's schema names it
    hints         JSONB NOT NULL DEFAULT '{}',  -- REQ-2478: what its author declares of it
    freshness_contract JSONB,  -- REQ-858: the freshness contract it declares (NULL: none)
    exposed_as_table BOOLEAN,  -- REQ-1986: also a parameterized table, derived from it (NULL: no table form)
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS output_columns JSONB;
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS requires_approval BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS writes_table TEXT;
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS language_bindings JSONB NOT NULL DEFAULT '{}';
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS source_type TEXT;
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS exposed_as_table BOOLEAN;
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS hints JSONB NOT NULL DEFAULT '{}';
ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS freshness_contract JSONB;

-- Tracked webhooks exposed as GraphQL mutations (REQ-211)
CREATE TABLE IF NOT EXISTS tracked_webhooks (
    id                 SERIAL PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,
    url                TEXT NOT NULL DEFAULT '',
    method             TEXT NOT NULL DEFAULT 'POST',
    timeout_ms         INTEGER NOT NULL DEFAULT 5000,
    returns            TEXT,
    inline_return_type JSONB NOT NULL DEFAULT '[]',
    arguments          JSONB NOT NULL DEFAULT '[]',
    visible_to         JSONB NOT NULL DEFAULT '[]',
    domain_id          TEXT NOT NULL DEFAULT '',
    description        TEXT,
    requires_approval  BOOLEAN NOT NULL DEFAULT FALSE,  -- REQ-209, REQ-1924: each call approved by the hook
    hints              JSONB NOT NULL DEFAULT '{}',  -- REQ-2478: what its author declares of it
    freshness_contract JSONB,  -- REQ-858: the freshness contract it declares (NULL: none)
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE tracked_webhooks ADD COLUMN IF NOT EXISTS requires_approval BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tracked_webhooks ADD COLUMN IF NOT EXISTS hints JSONB NOT NULL DEFAULT '{}';
ALTER TABLE tracked_webhooks ADD COLUMN IF NOT EXISTS freshness_contract JSONB;

-- REQ-1003, REQ-1004: the org's scheduled triggers, in its model (REQ-1919). The schema is the org:
-- a trigger runs bound to the org whose model holds it, and only prod's are scheduled.
CREATE TABLE IF NOT EXISTS scheduled_triggers (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    cron          TEXT,                   -- when: a schedule, or (REQ-2054) on_table/on_event
    on_table      TEXT,                   -- REQ-2054: "source_id.schema.table" it fires on
    on_event      TEXT,                   -- REQ-2054: change | error | quarantine
    kind          TEXT NOT NULL,          -- 'webhook' | 'sql' | 'command' | 'agent'
    url           TEXT,                   -- webhook: the URL it calls (a config trigger)
    webhook_name  TEXT,                   -- webhook: the org's tracked webhook, resolved at fire time
    args          JSONB NOT NULL DEFAULT '{}',
    sql           TEXT,                   -- sql: the statement (REQ-1003/1004)
    command       TEXT,                   -- command (REQ-2054): the registered command it runs
    role          TEXT,                   -- sql, command: the role of this org it runs as
    agent         TEXT,                   -- agent (REQ-2471): the agent it starts
    person        TEXT,                   -- agent: who it acts for, under their approval
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT scheduled_triggers_kind_fields CHECK (
        (kind = 'sql' AND sql IS NOT NULL AND role IS NOT NULL)
        OR (kind = 'webhook' AND (url IS NOT NULL OR webhook_name IS NOT NULL))
        OR (kind = 'command' AND command IS NOT NULL AND role IS NOT NULL)
        OR (kind = 'agent' AND agent IS NOT NULL AND person IS NOT NULL)
    ),
    CONSTRAINT scheduled_triggers_when CHECK (
        (cron IS NOT NULL AND on_table IS NULL)
        OR (cron IS NULL AND on_table IS NOT NULL AND on_event IS NOT NULL)
    )
);
ALTER TABLE scheduled_triggers ADD COLUMN IF NOT EXISTS on_table TEXT;
ALTER TABLE scheduled_triggers ADD COLUMN IF NOT EXISTS on_event TEXT;
ALTER TABLE scheduled_triggers ADD COLUMN IF NOT EXISTS command TEXT;
ALTER TABLE scheduled_triggers ADD COLUMN IF NOT EXISTS agent TEXT;
ALTER TABLE scheduled_triggers ADD COLUMN IF NOT EXISTS person TEXT;
-- REQ-2054: a trigger on a table has no cron, and a command trigger joined the kinds. A row of a
-- table that predates these has a cron and no on_table, which the new checks accept.
ALTER TABLE scheduled_triggers ALTER COLUMN cron DROP NOT NULL;
ALTER TABLE scheduled_triggers DROP CONSTRAINT IF EXISTS scheduled_triggers_kind_fields;
ALTER TABLE scheduled_triggers ADD CONSTRAINT scheduled_triggers_kind_fields CHECK (
    (kind = 'sql' AND sql IS NOT NULL AND role IS NOT NULL)
    OR (kind = 'webhook' AND (url IS NOT NULL OR webhook_name IS NOT NULL))
    OR (kind = 'command' AND command IS NOT NULL AND role IS NOT NULL)
    OR (kind = 'agent' AND agent IS NOT NULL AND person IS NOT NULL)
);
DO $$ BEGIN
    ALTER TABLE scheduled_triggers ADD CONSTRAINT scheduled_triggers_when CHECK (
        (cron IS NOT NULL AND on_table IS NULL)
        OR (cron IS NULL AND on_table IS NOT NULL AND on_event IS NOT NULL)
    );
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- REQ-1939: an environment's synthetic datasets, their (table, profile run) pairs and their report.
CREATE TABLE IF NOT EXISTS synthetic_datasets (
    id            TEXT PRIMARY KEY,
    seed          BIGINT NOT NULL,
    scale         DOUBLE PRECISION NOT NULL,
    status        TEXT NOT NULL,          -- defined | generating | generated | failed
    store_schema  TEXT NOT NULL,
    error         TEXT,
    report_error  TEXT,             -- REQ-1942: why the report on its generated rows failed
    generated_at  TIMESTAMPTZ,
    -- REQ-1939: conditional child counts by relationship, and statements checked after generation
    fanout_conditions JSONB NOT NULL DEFAULT '[]',
    assertions    JSONB NOT NULL DEFAULT '[]',
    private_epsilon DOUBLE PRECISION,     -- REQ-1939: the privacy budget ε; NULL: not private
    -- REQ-1939, NOT TOO CLOSE TO A REAL ROW: the threshold (a share of the real rows' own typical
    -- nearest-neighbour distance) and the draws a row takes; both NULL: not checked
    closeness_threshold DOUBLE PRECISION,
    closeness_draws INTEGER,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE synthetic_datasets ADD COLUMN IF NOT EXISTS report_error TEXT;
ALTER TABLE synthetic_datasets ADD COLUMN IF NOT EXISTS fanout_conditions JSONB NOT NULL DEFAULT '[]';
ALTER TABLE synthetic_datasets ADD COLUMN IF NOT EXISTS assertions JSONB NOT NULL DEFAULT '[]';
ALTER TABLE synthetic_datasets ADD COLUMN IF NOT EXISTS private_epsilon DOUBLE PRECISION;
ALTER TABLE synthetic_datasets ADD COLUMN IF NOT EXISTS closeness_threshold DOUBLE PRECISION;
ALTER TABLE synthetic_datasets ADD COLUMN IF NOT EXISTS closeness_draws INTEGER;

CREATE TABLE IF NOT EXISTS synthetic_dataset_tables (
    dataset_id    TEXT NOT NULL REFERENCES synthetic_datasets(id) ON DELETE CASCADE,
    table_id      INTEGER NOT NULL UNIQUE REFERENCES registered_tables(id) ON DELETE CASCADE,
    profile_env   TEXT NOT NULL,
    run_id        TEXT NOT NULL,
    scale         DOUBLE PRECISION,
    PRIMARY KEY (dataset_id, table_id)
);

-- REQ-1942: what each source of a Test (synthetic) environment was bound to before generating
-- bound it to the synthetic store; dropping the dataset or leaving the mode restores exactly that.
-- REQ-1942: each finished whole-model generation of the environment -- the rows it generated
-- and the seconds it took -- which the next generation's time is estimated from.
CREATE TABLE IF NOT EXISTS synthetic_generations (
    finished_at   TIMESTAMPTZ PRIMARY KEY,
    generated_rows BIGINT NOT NULL,
    seconds       DOUBLE PRECISION NOT NULL
);

-- REQ-2094: named bases a judgment can cite; declaring one changed dates its judgments.
CREATE TABLE IF NOT EXISTS judgment_bases (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    description   TEXT,
    owner         TEXT,
    changed_at    TIMESTAMPTZ,
    changed_by    TEXT,
    change_note   TEXT
);

-- REQ-2094: the review queue, one row per (object, judgment, finding kind).
CREATE TABLE IF NOT EXISTS judgment_findings (
    id            SERIAL PRIMARY KEY,
    object_type   TEXT NOT NULL,
    object_key    TEXT NOT NULL,
    judgment      TEXT NOT NULL,
    category      TEXT NOT NULL,
    finding       TEXT NOT NULL,
    observed      JSONB,
    first_seen    TIMESTAMPTZ NOT NULL,
    last_seen     TIMESTAMPTZ NOT NULL,
    resolved_at   TIMESTAMPTZ,
    resolved_by   TEXT,
    resolution    TEXT,
    UNIQUE (object_type, object_key, judgment, finding)
);

-- REQ-2091: the adequacy checks Provisa runs on each sensitive column's fake and synthetic rule,
-- one row per check per run; the sensitive_coverage view reads each check's latest. A result is
-- a share or a count and a reason, never a value.
CREATE TABLE IF NOT EXISTS fake_adequacy_checks (
    table_id      INTEGER REFERENCES registered_tables(id) ON DELETE CASCADE,
    column_name   TEXT NOT NULL,
    check_name    TEXT NOT NULL,
    checked_at    TIMESTAMPTZ NOT NULL,
    status        TEXT NOT NULL,
    measure       DOUBLE PRECISION,
    detail        TEXT NOT NULL,
    PRIMARY KEY (table_id, column_name, check_name, checked_at)
);

CREATE TABLE IF NOT EXISTS synthetic_source_bindings (
    source_id     TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    previous      JSONB NOT NULL
);

-- REQ-1934 PROPOSED CONSTRAINTS: the operator's decision on a constraint a profile proposed.
CREATE TABLE IF NOT EXISTS profiler_constraints (
    id            TEXT PRIMARY KEY,
    table_id      INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    signature     TEXT NOT NULL,
    kind          TEXT NOT NULL,
    column_name   TEXT NOT NULL,
    other_column  TEXT,
    physical_column        TEXT NOT NULL,
    physical_other_column  TEXT,
    definition    TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    share         DOUBLE PRECISION,
    sampled       BOOLEAN NOT NULL,
    status        TEXT NOT NULL,
    run_id        TEXT NOT NULL,
    decided_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (table_id, signature)
);
-- Nullable here: NOT NULL with no default fails on a table that already has rows.
ALTER TABLE profiler_constraints ADD COLUMN IF NOT EXISTS physical_column TEXT;
ALTER TABLE profiler_constraints ADD COLUMN IF NOT EXISTS physical_other_column TEXT;
-- NOT NULL only once no row lacks it: column_name is the published name, not the registered one.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM profiler_constraints WHERE physical_column IS NULL) THEN
        ALTER TABLE profiler_constraints ALTER COLUMN physical_column SET NOT NULL;
    END IF;
END $$;

-- REQ-2147: a steward's decision on a classification a profile suggested for a column.
-- REQ-1159 (amended 2026-11-25): and a steward's classification of a command's output column, named
-- by the command (command_name) and the column, which no profile run reads (run_id NULL). A decision
-- names a table or a command, never both.
CREATE TABLE IF NOT EXISTS profiler_classifications (
    id               SERIAL PRIMARY KEY,
    table_id         INTEGER REFERENCES registered_tables(id) ON DELETE CASCADE,
    command_name     TEXT,
    physical_column  TEXT NOT NULL,
    kind             TEXT NOT NULL,
    status           TEXT NOT NULL,
    evidence         TEXT NOT NULL,
    run_id           TEXT,
    decided_by       TEXT,
    decided_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (table_id, physical_column, kind),
    UNIQUE (command_name, physical_column, kind),
    CONSTRAINT profiler_classifications_one_owner
        CHECK ((table_id IS NULL) <> (command_name IS NULL)),
    CONSTRAINT profiler_classifications_run_of_table CHECK ((run_id IS NULL) = (table_id IS NULL))
);
-- A table that predates command classifications: it was keyed on (table_id, physical_column, kind)
-- with table_id and run_id required. Add the surrogate id and command_name, keep the old key as a
-- unique constraint, move the primary key to id, then relax the two columns and add the owner rules.
ALTER TABLE profiler_classifications ADD COLUMN IF NOT EXISTS id SERIAL;
ALTER TABLE profiler_classifications ADD COLUMN IF NOT EXISTS command_name TEXT;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'profiler_classifications'::regclass
                     AND conname = 'profiler_classifications_table_id_physical_column_kind_key') THEN
        ALTER TABLE profiler_classifications
            ADD CONSTRAINT profiler_classifications_table_id_physical_column_kind_key
            UNIQUE (table_id, physical_column, kind);
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_constraint c
        WHERE c.conrelid = 'profiler_classifications'::regclass AND c.contype = 'p'
          AND NOT EXISTS (SELECT 1 FROM pg_attribute a
                          WHERE a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
                            AND a.attname = 'id')
    ) THEN
        ALTER TABLE profiler_classifications DROP CONSTRAINT profiler_classifications_pkey;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'profiler_classifications'::regclass AND contype = 'p') THEN
        ALTER TABLE profiler_classifications ADD PRIMARY KEY (id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'profiler_classifications'::regclass
                     AND conname = 'profiler_classifications_command_name_physical_column_kind_key') THEN
        ALTER TABLE profiler_classifications
            ADD CONSTRAINT profiler_classifications_command_name_physical_column_kind_key
            UNIQUE (command_name, physical_column, kind);
    END IF;
END $$;
ALTER TABLE profiler_classifications ALTER COLUMN table_id DROP NOT NULL;
ALTER TABLE profiler_classifications ALTER COLUMN run_id DROP NOT NULL;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'profiler_classifications'::regclass
                     AND conname = 'profiler_classifications_one_owner') THEN
        ALTER TABLE profiler_classifications ADD CONSTRAINT profiler_classifications_one_owner
            CHECK ((table_id IS NULL) <> (command_name IS NULL));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'profiler_classifications'::regclass
                     AND conname = 'profiler_classifications_run_of_table') THEN
        ALTER TABLE profiler_classifications ADD CONSTRAINT profiler_classifications_run_of_table
            CHECK ((run_id IS NULL) = (table_id IS NULL));
    END IF;
END $$;

-- REQ-2278: a column rule keyed on a tag or a classification kind, never both: for one role (and the
-- roles descending from it) every column carrying the key -- a table's or a command's output
-- column -- is hidden, or masked through ``mask`` (NULL on a mask rule: completely masked). It names
-- no column. tag_id has no FK: a system tag (pii) is code-defined, with no row in tags; a user tag
-- carrying a rule is refused deletion (repositories.integrity).
CREATE TABLE IF NOT EXISTS column_rules (
    id             SERIAL PRIMARY KEY,
    tag_id         TEXT,
    classification TEXT,
    role_id        TEXT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    action         TEXT NOT NULL CHECK (action IN ('hide', 'mask')),
    mask           JSONB,
    tenant_id      UUID,
    UNIQUE (tag_id, role_id),
    UNIQUE (classification, role_id),
    CONSTRAINT column_rules_one_key CHECK ((tag_id IS NULL) <> (classification IS NULL)),
    CONSTRAINT column_rules_hide_no_mask CHECK (action = 'mask' OR mask IS NULL)
);

-- REQ-2147 (CONTAINED VALUES ARE HINTS): a background scan of a table's text columns for sensitive
-- kinds held inside their values.
CREATE TABLE IF NOT EXISTS profiler_sensitive_scans (
    scan_id          TEXT PRIMARY KEY,
    table_id         INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    status           TEXT NOT NULL,
    started_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at      TIMESTAMPTZ,
    sampled_rows     INTEGER,
    scanned_columns  INTEGER,
    requested_by     TEXT,
    error            TEXT
);

-- REQ-2147 (CONTAINED VALUES ARE HINTS): a column's latest hint per kind; counts only, never the
-- matched text.
CREATE TABLE IF NOT EXISTS profiler_sensitive_hints (
    table_id         INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    physical_column  TEXT NOT NULL,
    kind             TEXT NOT NULL,
    scan_id          TEXT NOT NULL,
    values_tested    INTEGER NOT NULL,
    values_matched   INTEGER NOT NULL,
    share            DOUBLE PRECISION NOT NULL,
    evidence         TEXT NOT NULL,
    PRIMARY KEY (table_id, physical_column, kind)
);

-- REQ-2189: a saved, named arrangement of the ERD. Only the arrangement: what is drawn in it comes
-- from the live model, and a table or domain removed from the model goes from every layout with it.
CREATE TABLE IF NOT EXISTS erd_layouts (
    name        TEXT PRIMARY KEY,
    options     JSONB NOT NULL,
    updated_by  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS erd_layout_domains (
    layout_name  TEXT NOT NULL REFERENCES erd_layouts(name) ON DELETE CASCADE,
    domain_id    TEXT NOT NULL REFERENCES domains(id) ON DELETE CASCADE,
    selected     BOOLEAN NOT NULL DEFAULT false,
    collapsed    BOOLEAN NOT NULL DEFAULT false,
    x            DOUBLE PRECISION,
    y            DOUBLE PRECISION,
    w            DOUBLE PRECISION,
    h            DOUBLE PRECISION,
    PRIMARY KEY (layout_name, domain_id)
);

CREATE TABLE IF NOT EXISTS erd_layout_tables (
    layout_name  TEXT NOT NULL REFERENCES erd_layouts(name) ON DELETE CASCADE,
    table_id     INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    selected     BOOLEAN NOT NULL DEFAULT false,
    x            DOUBLE PRECISION,
    y            DOUBLE PRECISION,
    PRIMARY KEY (layout_name, table_id)
);

CREATE TABLE IF NOT EXISTS synthetic_report (
    id               SERIAL PRIMARY KEY,
    dataset_id       TEXT NOT NULL REFERENCES synthetic_datasets(id) ON DELETE CASCADE,
    table_name       TEXT NOT NULL,
    column_name      TEXT,
    measure          TEXT NOT NULL,
    source_value     DOUBLE PRECISION,
    synthetic_value  DOUBLE PRECISION,
    delta            DOUBLE PRECISION,
    note             TEXT
);

-- Migration: add kind column to tracked_functions and tracked_webhooks
DO $$ BEGIN
    ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'mutation';
    ALTER TABLE tracked_webhooks ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'mutation';
END $$;

-- Migration: add return_schema to tracked_functions (custom shape for non-table returns)
DO $$ BEGIN
    ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS return_schema JSONB;
END $$;

-- REQ-885: implementation-kind dimension + swappable binding (transport+location),
-- decoupled from addressing (name/function_name). materialize selects DEFINER vs INVOKER.
DO $$ BEGIN
    ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS impl_kind TEXT NOT NULL DEFAULT 'source_procedure';
    ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS binding JSONB NOT NULL DEFAULT '{}';
    ALTER TABLE tracked_functions ADD COLUMN IF NOT EXISTS materialize BOOLEAN NOT NULL DEFAULT FALSE;
END $$;

-- REQ-1634: data-product membership is many-to-many, a relation of its own: one row per product and
-- member table (or view), and one per product and member command. A member joins only products of
-- its own domain (checked when the product's members are set). A member's rows go with it; a
-- product's members block its deletion (integrity.REFERENCES), so the cascade there never fires.
CREATE TABLE IF NOT EXISTS data_product_tables (
    product_id TEXT NOT NULL REFERENCES data_products(id) ON DELETE CASCADE,
    table_id   INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    PRIMARY KEY (product_id, table_id)
);
CREATE INDEX IF NOT EXISTS idx_data_product_tables_table ON data_product_tables(table_id);

CREATE TABLE IF NOT EXISTS data_product_commands (
    product_id   TEXT NOT NULL REFERENCES data_products(id) ON DELETE CASCADE,
    command_name TEXT NOT NULL REFERENCES tracked_functions(name) ON DELETE CASCADE ON UPDATE CASCADE,
    PRIMARY KEY (product_id, command_name)
);
CREATE INDEX IF NOT EXISTS idx_data_product_commands_command ON data_product_commands(command_name);

-- REQ-2180 OFFERS: access to a data product is by offers. Each is a role the owner may grant, a
-- level of data (the product's datasets, a sample of existing views over them, or synthetic), and
-- whether it includes the product's data quality results and its profiles, whether it is open
-- (accepted at once), and how long what it grants lasts (none: no end). ``version`` counts its
-- changes; ``published_by`` is the owner who published it; ``review`` says why it is listed for
-- review (its data no longer public, or a profiler gone), NULL when not.
CREATE TABLE IF NOT EXISTS data_product_offers (
    id            SERIAL PRIMARY KEY,
    product_id    TEXT NOT NULL REFERENCES data_products(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    role_id       TEXT NOT NULL,
    data_level    TEXT NOT NULL DEFAULT 'full'
                  CONSTRAINT data_product_offers_data_level_check
                  CHECK (data_level IN ('full', 'sample', 'synthetic')),
    sample_views  JSONB NOT NULL DEFAULT '[]',
    dq_results    BOOLEAN NOT NULL DEFAULT TRUE,
    profiles      BOOLEAN NOT NULL DEFAULT FALSE,
    open          BOOLEAN NOT NULL DEFAULT FALSE,
    duration_days INTEGER,
    -- REQ-2180 (amended 2026-11-11): the offer's terms of use in prose, shown on its card and in
    -- its contract; empty where it states none.
    purpose       TEXT NOT NULL DEFAULT '',
    usage         TEXT NOT NULL DEFAULT '',
    limitations   TEXT NOT NULL DEFAULT '',
    version       INTEGER NOT NULL DEFAULT 1,
    published_by  TEXT,
    review        TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (product_id, name)
);
ALTER TABLE data_product_offers ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT '';
ALTER TABLE data_product_offers ADD COLUMN IF NOT EXISTS usage TEXT NOT NULL DEFAULT '';
ALTER TABLE data_product_offers ADD COLUMN IF NOT EXISTS limitations TEXT NOT NULL DEFAULT '';

-- REQ-2180 CONTRACTS ARE DERIVED FROM THE OFFERS: for every offer, each dataset of the product has
-- the contract that is the offer's terms applied to it, versioned on its own (offer_contracts).
CREATE TABLE IF NOT EXISTS data_product_offer_contracts (
    offer_id INTEGER NOT NULL REFERENCES data_product_offers(id) ON DELETE CASCADE,
    table_id INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    contract JSONB NOT NULL,
    PRIMARY KEY (offer_id, table_id)
);

-- REQ-2180: a requester's bid for an offer, or the cancel of an accepted one, as the request it
-- fired through the outbound request hook (REQUESTS GO THROUGH HOOKS), and its outcome.
-- ``request_id`` is the id the hook carries, which makes a repeat harmless and which the decision
-- names; ``hook`` where the request went ('local': the org's own request queue, else the hook's
-- URL); ``payload`` the request as fired. ``terms`` is the offer as bid, which the decider accepts
-- or declines and never alters; ``granted`` what an accepted bid granted, which its cancel removes.
CREATE TABLE IF NOT EXISTS data_product_bids (
    id             SERIAL PRIMARY KEY,
    request_id     TEXT NOT NULL UNIQUE,
    kind           TEXT NOT NULL DEFAULT 'bid'
                   CONSTRAINT data_product_bids_kind_check CHECK (kind IN ('bid', 'cancel')),
    cancels        INTEGER REFERENCES data_product_bids(id) ON DELETE CASCADE,
    product_id     TEXT NOT NULL REFERENCES data_products(id) ON DELETE CASCADE,
    offer_id       INTEGER REFERENCES data_product_offers(id) ON DELETE SET NULL,
    offer_version  INTEGER NOT NULL,
    terms          JSONB NOT NULL,
    requester      TEXT NOT NULL,
    -- REQ-2180 (amended 2026-11-14, A BID STATES A PURPOSE): a bid's purpose (NULL on a cancel),
    -- and a cancel's reason (NULL on a bid).
    purpose        TEXT,
    reason         TEXT,
    -- REQ-2180 (amended 2026-11-11, A BID NAMES ITS CONSUMER AND AGREES TO THE TERMS): a bid's
    -- kind of consumer (person, team, data_product, agent), who it named as approving it (the
    -- product's owner role, or the host its hook reaches), and when its requester agreed to the
    -- offer's terms of use, as ``terms`` holds them. NULL on a cancel.
    consumer_kind  TEXT
                   CONSTRAINT data_product_bids_consumer_kind_check
                   CHECK (consumer_kind IN ('person', 'team', 'data_product', 'agent')),
    approver       TEXT,
    agreed_at      TIMESTAMPTZ,
    hook           TEXT NOT NULL,
    payload        JSONB NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending'
                   CONSTRAINT data_product_bids_status_check
                   CHECK (status IN ('pending', 'accepted', 'declined', 'withdrawn', 'cancelled')),
    decided_by     TEXT,
    decided_at     TIMESTAMPTZ,
    decline_reason TEXT,
    granted        JSONB,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE data_product_bids ADD COLUMN IF NOT EXISTS purpose TEXT;
ALTER TABLE data_product_bids ALTER COLUMN reason DROP NOT NULL;
ALTER TABLE data_product_bids ADD COLUMN IF NOT EXISTS consumer_kind TEXT
    CONSTRAINT data_product_bids_consumer_kind_check
    CHECK (consumer_kind IN ('person', 'team', 'data_product', 'agent'));
ALTER TABLE data_product_bids ADD COLUMN IF NOT EXISTS approver TEXT;
ALTER TABLE data_product_bids ADD COLUMN IF NOT EXISTS agreed_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_data_product_bids_product ON data_product_bids(product_id);

-- REQ-2180 (amended 2026-10-28, SUGGEST A PRODUCT FROM A LISTED TABLE): a reader's suggestion that a
-- domain make a data product of tables the catalog lists to them (REQ-2153), and its reason.
-- ``recipients`` the people it went to: the domain's data stewards and its products' owners.
CREATE TABLE IF NOT EXISTS product_suggestions (
    id            SERIAL PRIMARY KEY,
    domain_id     TEXT NOT NULL REFERENCES domains(id) ON DELETE CASCADE,
    suggested_by  TEXT NOT NULL,
    reason        TEXT NOT NULL,
    recipients    JSONB NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- REQ-2340: what came of a suggestion, for the one who made it: a product built from it, its tables
-- added to an existing product (product_id either way), or declined with a reason; who decided and
-- when. Null until a receiver decides.
ALTER TABLE product_suggestions ADD COLUMN IF NOT EXISTS outcome TEXT
    CHECK (outcome IN ('built', 'added', 'declined'));
ALTER TABLE product_suggestions ADD COLUMN IF NOT EXISTS product_id TEXT REFERENCES data_products(id) ON DELETE SET NULL;
ALTER TABLE product_suggestions ADD COLUMN IF NOT EXISTS decline_reason TEXT;
ALTER TABLE product_suggestions ADD COLUMN IF NOT EXISTS decided_by TEXT;
ALTER TABLE product_suggestions ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ;
-- The tables a suggestion names; counting these counts the suggestions per table.
CREATE TABLE IF NOT EXISTS product_suggestion_tables (
    suggestion_id INTEGER NOT NULL REFERENCES product_suggestions(id) ON DELETE CASCADE,
    table_id      INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    PRIMARY KEY (suggestion_id, table_id)
);
CREATE INDEX IF NOT EXISTS idx_product_suggestion_tables_table
    ON product_suggestion_tables(table_id);

-- Bridge table: every registered user table → its meta:registered_tables row
-- Populated automatically on register_table; enables REGISTERED_AS Cypher edges
CREATE TABLE IF NOT EXISTS table_meta_links (
    source_table_id INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    target_table_id INTEGER NOT NULL REFERENCES registered_tables(id) ON DELETE CASCADE,
    PRIMARY KEY (source_table_id)
);

-- File source staleness tracking — mtime per registered SQLite/CSV/Parquet table
CREATE TABLE IF NOT EXISTS file_source_mtimes (
    table_id     INTEGER PRIMARY KEY,  -- REQ-1922: state store; no foreign key into the model
    source_mtime DOUBLE PRECISION NOT NULL,
    synced_at    DOUBLE PRECISION NOT NULL
);
-- J1158: FK on table_id removed (commit c43e33c3); file_source_mtimes is a state store with no FK.
ALTER TABLE file_source_mtimes DROP CONSTRAINT IF EXISTS file_source_mtimes_table_id_fkey;

-- REQ-1349: per-org settings overrides. The deployment config file is the BASE for every setting;
-- a row here narrows one top-level config key for the org whose schema this table lives in. Only
-- keys an org administrator may own are ever written (see _ORG_OVERRIDABLE_KEYS in
-- provisa/core/org_settings.py) — deployment-wide concerns (federation engine, cache storage,
-- encryption, auth) have no representation here and stay gated on platform_settings.
CREATE TABLE IF NOT EXISTS org_settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by  TEXT
);

-- REQ-1914: the config stamp of this plane -- one row per kind ('model', 'build', 'settings'),
-- advanced by trigger in the same transaction as any write to a table of that kind. The rows and the triggers
-- are created by provisa/core/config_stamp.py once every table exists.
CREATE TABLE IF NOT EXISTS config_stamp (
    kind   TEXT PRIMARY KEY,
    stamp  BIGINT NOT NULL
);

-- REQ-2307: the version of each part of a model object, and of each field of it, kept by the config
-- stamp's triggers (provisa/core/object_version.py): what an update's read version is checked against.
CREATE TABLE IF NOT EXISTS object_versions (
    kind        TEXT NOT NULL,
    object_key  TEXT NOT NULL,
    part        TEXT NOT NULL,
    version     BIGINT NOT NULL,
    fields      JSONB NOT NULL,
    replaced    JSONB,
    PRIMARY KEY (kind, object_key, part)
);

-- REQ-1914: the workers reading this model, each with the 'model' stamp up to which it knows every
-- change of a source's connection, and when it last read that by this database's clock
-- (provisa/core/source_watch.py).
CREATE TABLE IF NOT EXISTS source_watchers (
    node_id    TEXT PRIMARY KEY,
    confirmed  BIGINT NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL
);

-- REQ-231: the mark of each table's last write through Provisa, by which every worker of a
-- deployment with no shared Redis finds that the rows it holds hot are from before it
-- (provisa/cache/write_marks.py).
CREATE TABLE IF NOT EXISTS table_write_marks (
    table_id BIGINT PRIMARY KEY,
    mark     TEXT NOT NULL
);

-- REQ-1914: each engine catalog of this model's sources that the engine can say nothing of (a
-- Trino catalog's properties cannot be read back): the 'model' stamp the source rows it was made
-- from are no older than, and the mark of the connection it was made of
-- (provisa/federation/attach_record.py).
CREATE TABLE IF NOT EXISTS engine_attaches (
    catalog   TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    made_at   BIGINT NOT NULL,
    mark      TEXT NOT NULL
);

-- REQ-1395: per-org secrets (e.g. the org's Anthropic API key), encrypted at rest via
-- provisa.encryption.runtime.encryption_service() — same pattern as api_sources.auth.
-- Never echoed back in reads; write-only from the admin API.
CREATE TABLE IF NOT EXISTS org_secrets (
    key         TEXT PRIMARY KEY,
    value_enc   BYTEA NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by  TEXT
);

-- Orgs, users, memberships, invites are the PLATFORM control plane's global
-- registry (see provisa/core/schema_admin.py). They are NOT created per-org
-- here; they live in a separate control-plane database (init_registry_schema).
-- The org_id columns below therefore hold a plain org identifier — no FK to
-- orgs, which lives in a different physical database.

-- Add org_id to domains. REQ-1293: this script runs inside EVERY org schema, so it cannot know
-- which org it is running in — an earlier `UPDATE domains SET org_id = 'root'` here stamped every
-- org's seeded domains with another org's id, and the admin read path that trusted the stamp
-- returned nothing for any org but 'root'. The org a domain belongs to is the schema it lives in;
-- the column is left unstamped rather than filled with a value that is wrong by construction.
DO $$ BEGIN
    ALTER TABLE domains ADD COLUMN IF NOT EXISTS org_id TEXT;
END $$;

-- Add org_id to roles (nullable = system role: admin, superadmin)
DO $$ BEGIN
    ALTER TABLE roles ADD COLUMN IF NOT EXISTS org_id TEXT;
END $$;

-- Add demonstrated to roles (REQ-1602) -- pre-1602 control planes lack it, and the roles query
-- selects every column.
DO $$ BEGIN
    ALTER TABLE roles ADD COLUMN IF NOT EXISTS demonstrated JSONB NOT NULL DEFAULT '[]';
END $$;

-- Add rate_limit to roles (REQ-1174) — pre-1174 control planes lack it, so the role
-- repository's rate_limit upsert fails against an existing Postgres roles table.
DO $$ BEGIN
    ALTER TABLE roles ADD COLUMN IF NOT EXISTS rate_limit JSONB;
END $$;

-- User role:domain assignment pairs.
-- domain_id = '*' means the user has this role across all domains.
-- For external IdP users, user_id matches the IdP subject claim.
CREATE TABLE IF NOT EXISTS user_role_assignments (
    id          SERIAL PRIMARY KEY,
    user_id     TEXT NOT NULL,
    role_id     TEXT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    domain_id   TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- A time-limited grant: held until this instant, then absent (auth.role_grants).
    expires_at  TIMESTAMPTZ,
    -- The last day a request depended on the grant, written at most once a day; with the role's
    -- inactivity_days it decides when an unused grant is removed.
    last_used_at TIMESTAMPTZ,
    -- When the holder and the org's admins were told of the coming expiry, and of the coming
    -- removal for inactivity (cleared by a new expiry; the second is stale once the grant is used).
    expiry_notified_at   TIMESTAMPTZ,
    inactive_notified_at TIMESTAMPTZ,
    UNIQUE (user_id, role_id, domain_id)
);

-- REQ-2077: the org registry view (core/org_registry_view.py) reads expires_at at startup, before
-- add_missing_columns reaches an org schema made before these columns existed, so they are added
-- here first.
ALTER TABLE user_role_assignments ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
ALTER TABLE user_role_assignments ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMPTZ;
ALTER TABLE user_role_assignments ADD COLUMN IF NOT EXISTS expiry_notified_at TIMESTAMPTZ;
ALTER TABLE user_role_assignments ADD COLUMN IF NOT EXISTS inactive_notified_at TIMESTAMPTZ;

-- REQ-1439: tenant-local mirror of the platform user directory. Every ops report keys rows by
-- user_id, which is an IdP subject and unreadable to a person. The directory that maps it to a
-- name (user_profiles) lives in the PLATFORM control plane — a different engine and possibly a
-- different physical database — so a report view cannot join to it. The auth middleware writes
-- this copy into the tenant plane at the same moment it upserts the platform profile, which puts
-- the name a plain SQL LEFT JOIN away from the audit rows it labels.
CREATE TABLE IF NOT EXISTS user_directory (
    user_id      TEXT PRIMARY KEY,
    display_name TEXT,
    email        TEXT,
    -- REQ-2219 (amended 2026-11-18): whether the identity provider verified this address at the
    -- person's latest sign-in; only a verified address names this person in a write by email.
    email_verified BOOLEAN NOT NULL DEFAULT FALSE,
    email_opt_in BOOLEAN NOT NULL DEFAULT TRUE,
    -- REQ-413: the score from which a discovery run's proposals start ticked, the person's own.
    discovery_threshold DOUBLE PRECISION NOT NULL DEFAULT 0.7,
    -- REQ-413: Key value overlap, the person's own: chosen, its measure cutoff, its sample size.
    discovery_key_values BOOLEAN NOT NULL DEFAULT TRUE,
    discovery_measure_cutoff DOUBLE PRECISION NOT NULL DEFAULT 0.2,
    discovery_sample_size INTEGER NOT NULL DEFAULT 10000,
    -- REQ-413 (amended 2026-11-18): the share of values in a key target at which a pair is a key
    -- relationship, the most a pair scores when neither side is a key, the sample values shown
    -- per column: the person's own, each set in the discover dialog.
    discovery_contained_at DOUBLE PRECISION NOT NULL DEFAULT 0.95,
    discovery_shared_ceiling DOUBLE PRECISION NOT NULL DEFAULT 0.6,
    discovery_samples_per_column INTEGER NOT NULL DEFAULT 5,
    -- REQ-413: the filter on a run's Score column, the person's own: JSON; NULL when cleared.
    discovery_score_filter TEXT DEFAULT '{"op": "ge", "a": "10"}',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS email_opt_in BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_threshold DOUBLE PRECISION NOT NULL DEFAULT 0.7;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_key_values BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_measure_cutoff DOUBLE PRECISION NOT NULL DEFAULT 0.2;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_sample_size INTEGER NOT NULL DEFAULT 10000;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_contained_at DOUBLE PRECISION NOT NULL DEFAULT 0.95;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_shared_ceiling DOUBLE PRECISION NOT NULL DEFAULT 0.6;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_samples_per_column INTEGER NOT NULL DEFAULT 5;
ALTER TABLE user_directory ADD COLUMN IF NOT EXISTS discovery_score_filter TEXT DEFAULT '{"op": "ge", "a": "10"}';

-- REQ-1382: attributes the org records for a member, beside what their identity provider
-- supplies. Bound as session variables (current_setting('provisa.<name>')); where the provider
-- supplies the same name, the org's record wins (provisa.auth.attributes).
CREATE TABLE IF NOT EXISTS user_attributes (
    id         SERIAL PRIMARY KEY,
    user_id    TEXT NOT NULL,
    name       TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, name)
);

-- REQ-1383: the scalar claims each user's identity provider supplied at their last sign-in, so
-- an administrator can see an attribute's source for a user who is not the caller.
CREATE TABLE IF NOT EXISTS user_idp_attributes (
    user_id TEXT NOT NULL,
    name    TEXT NOT NULL,
    value   TEXT NOT NULL,
    seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, name)
);

-- REQ-2219 (IDENTITY PROVIDER ROLES ARE MIRRORED): the role claims each user's identity provider
-- sent at their last sign-in, where roles come from its claims, so the roles a person holds are
-- listed with the identity provider as their origin. Read-only in Provisa.
CREATE TABLE IF NOT EXISTS user_idp_roles (
    user_id   TEXT NOT NULL,
    role_id   TEXT NOT NULL,
    domain_id TEXT NOT NULL,
    seen_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, role_id, domain_id)
);

CREATE TABLE IF NOT EXISTS email_send_authority_audit (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email_address   TEXT NOT NULL,
    user_id         TEXT,
    granted_by      TEXT,
    org_id          TEXT,
    action          TEXT NOT NULL CHECK (action IN ('granted', 'revoked', 'verified')),
    reason          TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_email_audit_email ON email_send_authority_audit(email_address);
CREATE INDEX IF NOT EXISTS idx_email_audit_user ON email_send_authority_audit(user_id);
CREATE INDEX IF NOT EXISTS idx_email_audit_org ON email_send_authority_audit(org_id);

-- tenant_id isolation for _META_TABLES (SaaS multi-tenancy)
DO $$ BEGIN
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE table_columns ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE domains ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE relationships ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE rls_rules ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE roles ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE tags ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE tag_assignments ADD COLUMN IF NOT EXISTS tenant_id UUID;
    ALTER TABLE tag_param_values ADD COLUMN IF NOT EXISTS tenant_id UUID;  -- REQ-1467
END $$;

-- REQ-2155: the standard roles (org_admin, analyst, sandbox, platform_admin and the rest) are not
-- seeded here: init_schema writes every one as provisa.core.db.STANDARD_ROLES defines it, on every
-- run (db.assert_standard_roles), once the metadata has reconciled this schema.

-- Org invite tokens live in the platform control plane (schema_admin.org_invites),
-- not per-org here.

-- Louvain cluster assignments as computed attributes on registered_tables
DO $$ BEGIN
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS l1_cluster INTEGER;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS l2_cluster INTEGER;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS l3_cluster INTEGER;
    ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS clusters_computed_at TIMESTAMPTZ;
END $$;

-- Stable integer node identity registry.
-- Each unique graph node (label + primary key) gets a BIGSERIAL id on first sight.
-- Properties are merged on update so the registry always reflects the latest attributes.
CREATE TABLE IF NOT EXISTS node_ids (
    id           BIGSERIAL PRIMARY KEY,
    composite_id TEXT UNIQUE NOT NULL,   -- "Label|pkValue" — internal lookup key
    label        TEXT NOT NULL,
    properties   JSONB NOT NULL DEFAULT '{}'
);

-- Each unique graph relationship gets a BIGSERIAL id on first sight, mirroring node_ids.
-- composite_id is the edge identity string, e.g. "SUBMITTED_BY:1-1".
CREATE TABLE IF NOT EXISTS rel_ids (
    id           BIGSERIAL PRIMARY KEY,
    composite_id TEXT UNIQUE NOT NULL,   -- edge identity "Type:startPk-endPk"
    rel_type     TEXT NOT NULL,
    properties   JSONB NOT NULL DEFAULT '{}'
);

-- Event substrate (REQ-940/941): the control-plane event table as a transactional outbox.
-- Injectors POST events here in the same transaction as the state change (atomic); table
-- processors CLAIM their work via event_status; repeaters fanout-read events by id cursor.
-- Mirrors provisa.core.schema_org.events.
CREATE TABLE IF NOT EXISTS events (
    id           BIGSERIAL PRIMARY KEY,  -- ordering key AND repeater replay cursor
    source_table TEXT NOT NULL,          -- the data-source table or MV this event is ABOUT
    event_type   TEXT NOT NULL,
    payload      JSONB NOT NULL DEFAULT '{}',  -- cursor / changed rows / warn|error detail
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT events_event_type_check
        CHECK (event_type IN ('delta','append','replace','warn','error','quarantine','row_refresh'))
);

-- REQ-1865: row-materialize CDC-triggered background refresh event, added to a table that predates it.
DO $$ BEGIN
    ALTER TABLE events DROP CONSTRAINT IF EXISTS events_event_type_check;
    ALTER TABLE events ADD CONSTRAINT events_event_type_check
        CHECK (event_type IN ('delta','append','replace','warn','error','quarantine','row_refresh'));
END $$;

-- One row per (event x dependent node): the fanout work item, dispatched from the SQLGlot lineage
-- and claimed exactly once. unclaimed -> claimed (heartbeat-leased) -> completed; a stale heartbeat
-- reverts to unclaimed. Mirrors schema_org.event_status.
CREATE TABLE IF NOT EXISTS event_status (
    event_id        BIGINT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    dependent_table TEXT NOT NULL,
    claim_status    TEXT NOT NULL DEFAULT 'unclaimed',
    processor_name  TEXT,                -- lease owner while claimed; the REQ-959 ownership-CAS key
    heartbeat_at    TIMESTAMPTZ,         -- lease; stale -> reaper reclaims
    deadline        TIMESTAMPTZ,         -- REQ-959 fire-by deadline (NULL = heartbeat lapse only)
    completed_at    TIMESTAMPTZ,
    PRIMARY KEY (event_id, dependent_table),
    CONSTRAINT event_status_claim_status_check
        CHECK (claim_status IN ('unclaimed','claimed','completed'))
);

-- Per-node freshness state (REQ-981/982/961): content hash of the last land (output gate),
-- the last probe token (input probe baseline), and the last-refresh timestamp/outcome the
-- periodic freshness contract PULLs (REQ-961). One row per node; upserted on each successful
-- land. Mirrors provisa.core.schema_org.node_freshness_state.
CREATE TABLE IF NOT EXISTS node_freshness_state (
    node            TEXT PRIMARY KEY,    -- the source-table / MV node key
    content_hash    TEXT,                -- REQ-981: hash of the last landed replace-shaped content
    probe_token     TEXT,                -- REQ-982: last probe token (watermark/hash/count baseline)
    last_refresh_at TIMESTAMPTZ,         -- REQ-961: instant of the last completed refresh (NULL = never)
    last_refresh_ok BOOLEAN,             -- REQ-961: outcome of that refresh (freshness-contract input)
    command_name    TEXT,                -- REQ-858: the freshness command last called for the node
    command_asked_at TIMESTAMPTZ,        -- REQ-858: when it was called
    command_answered_at TIMESTAMPTZ,     -- REQ-858: when that call ended (NULL = it runs)
    command_token   TEXT,                -- REQ-858: the version token it gave (NULL = none)
    command_error   TEXT,                -- REQ-858: why it gave none
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE node_freshness_state ADD COLUMN IF NOT EXISTS last_refresh_at TIMESTAMPTZ;
ALTER TABLE node_freshness_state ADD COLUMN IF NOT EXISTS last_refresh_ok BOOLEAN;
ALTER TABLE node_freshness_state ADD COLUMN IF NOT EXISTS command_name TEXT;
ALTER TABLE node_freshness_state ADD COLUMN IF NOT EXISTS command_asked_at TIMESTAMPTZ;
ALTER TABLE node_freshness_state ADD COLUMN IF NOT EXISTS command_answered_at TIMESTAMPTZ;
ALTER TABLE node_freshness_state ADD COLUMN IF NOT EXISTS command_token TEXT;
ALTER TABLE node_freshness_state ADD COLUMN IF NOT EXISTS command_error TEXT;

-- Where the last completed read of a mail source reached (REQ-1923): a token for each mailbox
-- (scope '') or each of its folders (scope = the folder's id); kind 'probe' or 'delta'.
-- Mirrors provisa.core.schema_org.mail_sync_state.
CREATE TABLE IF NOT EXISTS mail_sync_state (
    source_id   TEXT NOT NULL,
    account     TEXT NOT NULL,
    scope       TEXT NOT NULL,
    kind        TEXT NOT NULL,
    token       TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (source_id, account, scope, kind)
);

-- REQ-2054: each trigger's last run (a scheduled one, or one run on a table's change or event).
-- Mirrors provisa.core.schema_org.trigger_runs.
CREATE TABLE IF NOT EXISTS trigger_runs (
    trigger_id TEXT PRIMARY KEY,
    ran_at     TIMESTAMPTZ NOT NULL,
    outcome    TEXT NOT NULL,  -- succeeded | refused | failed
    error      TEXT,
    fired_by   TEXT            -- the table and event that fired it; NULL for a schedule
);

-- REQ-2054 (TRIGGER LOAD): one row per trigger run, for the admin load view (see schema_org.py).
-- Mirrors provisa.core.schema_org.trigger_run_log.
CREATE TABLE IF NOT EXISTS trigger_run_log (
    id          UUID PRIMARY KEY,
    trigger_id  TEXT NOT NULL,
    owner_kind  TEXT NOT NULL,     -- hand | mv | bot
    owner_id    TEXT,              -- the owning MV's or bot's id; NULL for one made by hand
    fired_by    TEXT,
    due_at      TIMESTAMPTZ NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL,
    wait_ms     DOUBLE PRECISION NOT NULL,
    duration_ms DOUBLE PRECISION NOT NULL,
    cpu_ms      DOUBLE PRECISION NOT NULL,
    rows        BIGINT,
    engine_ms   DOUBLE PRECISION,
    outcome     TEXT NOT NULL,     -- succeeded | refused | failed | skipped
    error       TEXT
);
CREATE INDEX IF NOT EXISTS trigger_run_log_started ON trigger_run_log (started_at);
CREATE INDEX IF NOT EXISTS trigger_run_log_trigger_started
    ON trigger_run_log (trigger_id, started_at);

-- REQ-2282: the embedding of each natural_language column as a job (see schema_org.py).
-- Mirrors provisa.core.schema_org.text_embedding_runs.
CREATE TABLE IF NOT EXISTS text_embedding_runs (
    table_id     BIGINT NOT NULL,
    column_name  TEXT NOT NULL,
    paused       BOOLEAN NOT NULL,
    requested_at TIMESTAMPTZ,
    finished_at  TIMESTAMPTZ,
    added        BIGINT,
    changed      BIGINT,
    removed      BIGINT,
    error        TEXT,
    PRIMARY KEY (table_id, column_name)
);

-- REQ-1926: state -- the store schema each session holds its temporary tables in, with the last
-- time its worker said the session is alive (see schema_org.py). Never part of the model.
CREATE TABLE IF NOT EXISTS session_temp_schemas (
    store_schema TEXT NOT NULL PRIMARY KEY,
    session_id   TEXT NOT NULL,
    beat_at      TIMESTAMPTZ NOT NULL
);

-- REQ-2176: state -- each principal's ephemeral graph session in this environment: its tables'
-- shapes, generation and graph index, read under a lock for each statement (see schema_org.py).
-- Never part of the model.
CREATE TABLE IF NOT EXISTS graph_sessions (
    user_id    TEXT NOT NULL PRIMARY KEY,
    generation BIGINT NOT NULL,
    stored     BOOLEAN NOT NULL,
    tables     JSONB NOT NULL,
    graph      JSONB NOT NULL,
    roles      JSONB NOT NULL,
    assigned   JSONB NOT NULL,
    rights     TEXT NOT NULL,
    used_at    TIMESTAMPTZ NOT NULL
);

-- REQ-2446: state -- the write statements that built each principal's graph session, in the order
-- they ran, deleted when the session ends (see schema_org.py). Never part of the model. Each
-- statement and its parameters are encrypted at rest, as query_audit_log's text is.
CREATE TABLE IF NOT EXISTS graph_session_statements (
    id        BIGSERIAL PRIMARY KEY,
    user_id   TEXT NOT NULL,
    statement BYTEA NOT NULL,
    params    BYTEA NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_graph_session_statements_user
    ON graph_session_statements (user_id, id);

-- REQ-2469: state -- what an agent's answer had said and read when it paused for a person's browser,
-- encrypted at rest; ref names it to that browser (see schema_org.py). Never part of the model.
CREATE TABLE IF NOT EXISTS paused_agent_answers (
    ref        TEXT NOT NULL PRIMARY KEY,
    user_id    TEXT NOT NULL,
    role_id    TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    rounds     BYTEA NOT NULL,
    used_at    TIMESTAMPTZ NOT NULL
);

-- REQ-2448: state -- the named graphs each principal projected in its graph session, deleted when
-- the session ends (see schema_org.py). Never part of the model.
CREATE TABLE IF NOT EXISTS graph_projections (
    user_id     TEXT NOT NULL,
    name        TEXT NOT NULL,
    described   JSONB NOT NULL,
    graph       BYTEA NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL,
    modified_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (user_id, name)
);

-- Replica state (REQ-1912, REQ-826): one row per replica of a source table, shared by every
-- worker and instance. ``promoted`` is the automatic-promotion decision (a Hot-N table past its
-- threshold); the replica build's own state is added to this same row. Keyed by the table's
-- registered identity, source first. Mirrors provisa.core.schema_org.replica_state.
CREATE TABLE IF NOT EXISTS replica_state (
    source_id    TEXT NOT NULL,
    schema_name  TEXT NOT NULL,
    table_name   TEXT NOT NULL,
    -- REQ-1921: the calling region whose replica of a homed table this is, built in the home
    -- region under that region's rules; '' for the table's own replica (a primary-key column
    -- cannot be NULL, and '' names no region).
    for_region   TEXT NOT NULL DEFAULT '',
    promoted     BOOLEAN NOT NULL DEFAULT FALSE,  -- reads go to the replica once it is built
    promoted_at  TIMESTAMPTZ,                     -- when it was last promoted (NULL = never)
    -- REQ-1915: the replica's build. A replica exists when completed_at is set, whatever
    -- build_state says: a refresh that is requested, running or failed leaves the previous
    -- replica readable.
    build_state      TEXT NOT NULL DEFAULT 'idle'
        CONSTRAINT replica_state_build_state_check
        CHECK (build_state IN ('idle','requested','building','failed')),
    requested_at     TIMESTAMPTZ,
    requested_reason TEXT,          -- model | definition | hot | refresh | operator | read
    -- REQ-2031: when a read first waited on this replica's coming build; awaited builds run
    -- first, oldest wait first. Cleared when the build ends. NULL: no read waits on it.
    awaited_at       TIMESTAMPTZ,
    build_started_at TIMESTAMPTZ,
    build_holder     TEXT,          -- host:pid of the process building it
    build_method     TEXT,          -- engine_statement | stream_batches
    rows_copied      BIGINT,        -- progress of the running build; the total once complete
    completed_rows   BIGINT,        -- rows of the last whole build, kept while the next runs; NULL: none
    completed_at     TIMESTAMPTZ,   -- NULL: there is no replica
    next_refresh_at  TIMESTAMPTZ,   -- NULL: refreshed only on request
    content_hash     TEXT,          -- order-independent hash of the last completed build
    built_store      TEXT,          -- the store the last completed build was written into
    definition_hash  TEXT,          -- what the last completed build was built from
    built_columns    JSONB,         -- the columns the standing replica has
    model_stamp      BIGINT,        -- the model stamp of the process that asked for the build
    load_kind        TEXT,          -- bulk_stream | row_copy, of the running or last build
    -- What a running build is waiting out: {"by", "seconds", "until"} while its source's
    -- service is throttling the read. NULL: it is not waiting.
    build_wait       JSONB,
    -- How far a running build that lands a part at a time has got: {"done", "total", "unit",
    -- "first"} (mailboxes read to their end). NULL: not such a build.
    build_progress   JSONB,
    retired_at       TIMESTAMPTZ,   -- set when the model stops declaring it; dropped after a grace
    last_error       TEXT,
    last_error_code  TEXT,          -- REQ-1350: the failure's code, when its cause is a named one
    last_error_params JSONB,        -- and its params
    build_notes      JSONB,         -- what the last completed build had to say of its copy: [{code, params}]
    verified_at      TIMESTAMPTZ,   -- REQ-855: when its probe last found the source unchanged since the build
    source_token     TEXT,          -- REQ-855: the probe's token just before the build read the source
    failed_at        TIMESTAMPTZ,
    failed_attempts  INTEGER NOT NULL DEFAULT 0,  -- builds failed in a row since the last completed
    waiting_on       TEXT,          -- why a requested build did not start on the last pass (a code)
    feed_down_since  TIMESTAMPTZ,    -- REQ-1861: since when the change-feed listener is down; NULL = watching
    feed_error       TEXT,           -- REQ-1861: the server's reason while the listener is down
    delta_cursor     JSONB,          -- REQ-874: the stored delta cursor
    delta_skipped    TEXT,           -- REQ-874: why the last build was a whole rebuild, not a delta
    -- REQ-2015: the indexes of the standing replica, built after it lands: {"for": the landing
    -- (completed_at) they belong to, "wanted": [{name, columns, primary}], "built": [name],
    -- "failed": {name: {error, code, columns}}}. NULL: no landing has asked for any.
    index_state      JSONB,
    PRIMARY KEY (source_id, schema_name, table_name, for_region)
);
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS build_state TEXT NOT NULL DEFAULT 'idle' CONSTRAINT replica_state_build_state_check CHECK (build_state IN ('idle','requested','building','failed'));
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS requested_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS requested_reason TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS awaited_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS build_started_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS build_holder TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS build_method TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS rows_copied BIGINT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS completed_rows BIGINT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS next_refresh_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS content_hash TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS built_store TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS definition_hash TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS built_columns JSONB;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS model_stamp BIGINT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS load_kind TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS build_wait JSONB;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS build_progress JSONB;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS retired_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS last_error TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS last_error_code TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS last_error_params JSONB;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS build_notes JSONB;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS source_token TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS failed_at TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS failed_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS waiting_on TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS feed_down_since TIMESTAMPTZ;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS feed_error TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS delta_cursor JSONB;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS delta_skipped TEXT;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS index_state JSONB;
ALTER TABLE replica_state ADD COLUMN IF NOT EXISTS for_region TEXT NOT NULL DEFAULT '';
-- REQ-1921: a table from before for_region is keyed by (source_id, schema_name, table_name), which
-- refuses a second calling region's replica of the same table. Every row it holds is the table's
-- own replica (for_region ''), so the wider key takes them all as they are.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = 'replica_state'::regclass AND c.contype = 'p' AND a.attname = 'for_region'
    ) THEN
        ALTER TABLE replica_state DROP CONSTRAINT IF EXISTS replica_state_pkey;
        ALTER TABLE replica_state ADD CONSTRAINT replica_state_pkey
            PRIMARY KEY (source_id, schema_name, table_name, for_region);
    END IF;
END $$;

-- The replica builds that ended: one row a build that completed or failed, appended as its
-- record above is written. Bounded per replica: only its last REPLICA_BUILD_LOG_KEEP builds
-- are kept (federation/replica_state.py), pruned as each is written.
CREATE TABLE IF NOT EXISTS replica_build_log (
    id            BIGSERIAL PRIMARY KEY,
    source_id     TEXT NOT NULL,
    schema_name   TEXT NOT NULL,
    table_name    TEXT NOT NULL,
    for_region    TEXT NOT NULL DEFAULT '',  -- REQ-1921: the replica's calling region, as replica_state holds it
    started_at    TIMESTAMPTZ,     -- NULL: the build's start was not recorded
    finished_at   TIMESTAMPTZ NOT NULL,
    outcome       TEXT NOT NULL
        CONSTRAINT replica_build_log_outcome_check CHECK (outcome IN ('completed','failed')),
    method        TEXT,            -- engine_statement | stream_batches | delta
    rows_copied   BIGINT,          -- a completed build's rows
    error_code    TEXT,            -- a failed build's cause, when it is a named one
    error_message TEXT             -- a failed build's error, in English
);
ALTER TABLE replica_build_log ADD COLUMN IF NOT EXISTS for_region TEXT NOT NULL DEFAULT '';
-- REQ-1921: a table from before for_region has this index without it; IF NOT EXISTS below would
-- keep that one, so it is dropped and built again with the replica's whole key.
DO $$ BEGIN
    IF to_regclass('idx_replica_build_log_replica') IS NOT NULL
        AND pg_get_indexdef(to_regclass('idx_replica_build_log_replica')) NOT LIKE '%for_region%'
    THEN
        DROP INDEX idx_replica_build_log_replica;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_replica_build_log_replica
    ON replica_build_log(source_id, schema_name, table_name, for_region, id);

-- Preserved snapshots (REQ-983): a point-in-time dataset MATERIALIZED-AND-SEALED because it is NOT
-- reconstructible from current state + retained event history — the one PIT form that departs from
-- the NRT ideal. DECLARED (never inferred) and MUST be why-tagged. The row is the immutability
-- record — a second seal of the same name fails loud. Mirrors schema_org.preserved_snapshots.
CREATE TABLE IF NOT EXISTS preserved_snapshots (
    name         TEXT PRIMARY KEY,       -- the declared snapshot identity
    reason       TEXT NOT NULL,          -- REQ-983 mandatory why-tag (non-reconstructible reason)
    location     TEXT NOT NULL,          -- the sealed store-table location
    content_hash TEXT NOT NULL,          -- the frozen content digest (immutability proof)
    window_id    TEXT,                   -- optional calendar-addressable period this snapshot froze
    sealed_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- REQ-2105: what each code source's calls to Provisa's LLM service used and cost, one row a call;
-- a source's monthly cap is read against the sum of its month's rows. Mirrors
-- schema_org.code_source_llm_usage.
CREATE TABLE IF NOT EXISTS code_source_llm_usage (
    id                 BIGSERIAL PRIMARY KEY,
    source_id          TEXT NOT NULL,
    month              TEXT NOT NULL,               -- YYYY-MM, UTC
    model              TEXT NOT NULL,
    input_tokens       BIGINT NOT NULL DEFAULT 0,
    output_tokens      BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens  BIGINT NOT NULL DEFAULT 0,
    cache_write_tokens BIGINT NOT NULL DEFAULT 0,
    cost_usd           DOUBLE PRECISION,            -- NULL: the model has no polly.model_prices entry
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- REQ-1174 (amended 2026-10-27): what each role's LLM calls used, per-minute buckets kept an hour,
-- per-hour a week, per-day 31 days. Mirrors schema_org.role_llm_usage.
CREATE TABLE IF NOT EXISTS role_llm_usage (
    role_id TEXT NOT NULL,
    grain   TEXT NOT NULL,                       -- minute | hour | day
    bucket  TIMESTAMPTZ NOT NULL,                -- the bucket's start, UTC
    tokens  BIGINT NOT NULL DEFAULT 0,
    usd     DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (role_id, grain, bucket)
);

-- REQ-2478: what the calls of each command took together, from which its usual time and cost are
-- read (core/command_hints.py). Mirrors schema_org.command_usage.
CREATE TABLE IF NOT EXISTS command_usage (
    command      TEXT PRIMARY KEY,
    calls        BIGINT NOT NULL,
    seconds      DOUBLE PRECISION NOT NULL,
    model_calls  BIGINT NOT NULL,                -- those a model was used in
    priced_calls BIGINT NOT NULL,                -- those whose cost is known
    usd          DOUBLE PRECISION NOT NULL
);


-- REQ-2098: a code source's image builds: each one's state, what it made (a pushed image, or an
-- archive kept on the node that built it), and why it failed. Mirrors schema_org.code_source_builds.
CREATE TABLE IF NOT EXISTS code_source_builds (
    id           TEXT PRIMARY KEY,
    source_id    TEXT NOT NULL,
    code_hash    TEXT NOT NULL,
    arch         TEXT NOT NULL,          -- amd64 | arm64
    registry_id  TEXT,                   -- pushed there; NULL: downloaded
    status       TEXT NOT NULL,          -- building | done | failed
    image_ref    TEXT,
    digest       TEXT,
    archive_path TEXT,
    node         TEXT,                   -- the node that holds the archive
    error        TEXT,
    started_by   TEXT,
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ
);


-- REQ-2106: a code source's own cache, shared by every worker of it in every process; a value is
-- JSON, gone at expires_at (NULL: kept until deleted or replaced). Mirrors schema_org.code_source_cache.
CREATE TABLE IF NOT EXISTS code_source_cache (
    source_id  TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    expires_at TIMESTAMPTZ,
    PRIMARY KEY (source_id, key)
);

-- REQ-2106: a code source's own vector collection, which its code builds and searches; never a
-- governed table's data. vector is the embedding as a JSON array of floats.
-- Mirrors schema_org.code_source_vectors.
CREATE TABLE IF NOT EXISTS code_source_vectors (
    source_id     TEXT NOT NULL,
    item_id       TEXT NOT NULL,
    vector        TEXT NOT NULL,
    text          TEXT,
    item_metadata TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (source_id, item_id)
);


-- REQ-2185: the org's reference library: documents its assistants draw on, each proposed or kept,
-- with domains (a list, or '*' for the whole org, as a glossary term's). A document's content is
-- held as its passages; each domain's sections table made from them is searched by its
-- natural_language companion embeddings (REQ-2282). Mirrors schema_org.reference_documents,
-- reference_document_domains and reference_passages.
-- REQ-2389: a folder or a GitHub repository the library reads, each matching file one library
-- document (reference_documents.collection_id). Mirrors schema_org.reference_collections.
CREATE TABLE IF NOT EXISTS reference_collections (
    id               SERIAL PRIMARY KEY,
    title            TEXT NOT NULL,
    source_kind      TEXT NOT NULL CONSTRAINT reference_collections_kind_check
                         CHECK (source_kind IN ('folder', 'github')),
    source_id        TEXT,
    root             TEXT NOT NULL,
    ref              TEXT,
    token            TEXT,
    glob             TEXT NOT NULL,
    exclude_dirs     JSONB NOT NULL DEFAULT '[]',
    domains          JSONB NOT NULL DEFAULT '[]',
    last_commit      TEXT,
    added_by         TEXT,
    added_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    scan_status      TEXT NOT NULL DEFAULT 'scanning',
    scan_error       TEXT,
    scan_launch      TEXT,
    scan_progress_at TIMESTAMPTZ,
    scanned_at       TIMESTAMPTZ,
    scan_report      JSONB,
    -- REQ-2389: a crawl's link depth, the schemes and hosts it follows, its own sign-in
    depth            INTEGER NOT NULL DEFAULT 0,
    follow_schemes   JSONB NOT NULL DEFAULT '[]',
    -- the list of hosts a crawl was given before it took an expression; only read
    follow_hosts     JSONB NOT NULL DEFAULT '[]',
    follow_host_pattern TEXT,
    sign_in          JSONB,
    tenant_id        UUID
);
-- REQ-2389: these came after the table first landed; a control plane made before has none.
ALTER TABLE reference_collections ADD COLUMN IF NOT EXISTS depth INTEGER NOT NULL DEFAULT 0;
ALTER TABLE reference_collections ADD COLUMN IF NOT EXISTS follow_schemes JSONB NOT NULL DEFAULT '[]';
ALTER TABLE reference_collections ADD COLUMN IF NOT EXISTS follow_hosts JSONB NOT NULL DEFAULT '[]';
ALTER TABLE reference_collections ADD COLUMN IF NOT EXISTS follow_host_pattern TEXT;
ALTER TABLE reference_collections ADD COLUMN IF NOT EXISTS sign_in JSONB;

CREATE TABLE IF NOT EXISTS reference_documents (
    id              SERIAL PRIMARY KEY,
    title           TEXT NOT NULL,
    source_kind     TEXT NOT NULL CONSTRAINT reference_documents_kind_check
                        CHECK (source_kind IN ('file', 'url', 'folder', 'github')),
    source          TEXT NOT NULL,
    media_type      TEXT NOT NULL,
    content_sha256  TEXT NOT NULL,
    status          TEXT NOT NULL CONSTRAINT reference_documents_status_check
                        CHECK (status IN ('proposed', 'kept')),
    added_by        TEXT,
    added_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    refreshed_at    TIMESTAMPTZ,
    replaced_at     TIMESTAMPTZ,
    index_status    TEXT NOT NULL DEFAULT 'ready',
    index_error     TEXT,
    index_step      TEXT,
    index_done      INTEGER,
    index_total     INTEGER,
    index_launch    TEXT,
    index_progress_at TIMESTAMPTZ,
    pending_content BYTEA,
    terms_note      TEXT,
    markdown        TEXT,
    collection_id   INTEGER REFERENCES reference_collections(id) ON DELETE CASCADE,
    member_path     TEXT,
    member_stamp    TEXT,
    structure       TEXT,
    reading_profile JSONB,
    reading_lines   BYTEA,
    tenant_id       UUID,
    CONSTRAINT reference_documents_collection_id_member_path_key UNIQUE (collection_id, member_path)
);
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS index_status TEXT NOT NULL DEFAULT 'ready';
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS index_error TEXT;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS index_step TEXT;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS index_done INTEGER;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS index_total INTEGER;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS index_launch TEXT;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS index_progress_at TIMESTAMPTZ;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS pending_content BYTEA;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS terms_note TEXT;
-- REQ-2185 (amended 2026-12-18): a document written in Provisa keeps its Markdown, to be edited.
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS markdown TEXT;
-- REQ-2389: a folder's or a repository's files are documents of two more kinds, each naming its
-- collection, its path there and the stamp it was read at.
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS collection_id INTEGER
    REFERENCES reference_collections(id) ON DELETE CASCADE;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS member_path TEXT;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS member_stamp TEXT;
-- REQ-2389 (amended 2026-12-19): how a PDF's sections were found, its reading profile (the org's
-- model's or a steward's), and the lines of a PDF the rules found no structure in.
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS structure TEXT;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS reading_profile JSONB;
ALTER TABLE reference_documents ADD COLUMN IF NOT EXISTS reading_lines BYTEA;
ALTER TABLE reference_documents DROP CONSTRAINT IF EXISTS reference_documents_kind_check;
ALTER TABLE reference_documents ADD CONSTRAINT reference_documents_kind_check
    CHECK (source_kind IN ('file', 'url', 'folder', 'github'));
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'reference_documents_collection_id_member_path_key'
          AND conrelid = 'reference_documents'::regclass
    ) THEN
        ALTER TABLE reference_documents ADD CONSTRAINT
            reference_documents_collection_id_member_path_key UNIQUE (collection_id, member_path);
    END IF;
END $$;
-- Maintainer decision 2026-12-02 (REQ-2185 / REQ-2282, amended 2026-12-02): the library keeps one
-- embedding, the sections tables' natural_language companion; the per-document model name and the
-- passage vector are retired. A control plane laid out before still has both columns NOT NULL, so
-- an insert that omits them fails; dropping them (and, with the vector column, its per-dimension
-- reference_passages_vector_<n> indexes, which depend on it) is idempotent. This is a design-required
-- schema change, not a fallback.
ALTER TABLE reference_documents DROP COLUMN IF EXISTS embedding_model;

CREATE TABLE IF NOT EXISTS reference_document_domains (
    id          SERIAL PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES reference_documents(id) ON DELETE CASCADE,
    domain_id   TEXT NOT NULL,
    tenant_id   UUID,
    UNIQUE (document_id, domain_id)
);

CREATE TABLE IF NOT EXISTS reference_passages (
    id          SERIAL PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES reference_documents(id) ON DELETE CASCADE,
    ordinal     INTEGER NOT NULL,
    section     TEXT,
    page        INTEGER,
    text        TEXT NOT NULL,
    -- REQ-2389: the headings the passage sits under, outermost first, its section's own last,
    -- joined by ' > '; the ordinal of the first passage of the section above its own; and whether it
    -- opens inside the paragraph the passage before it ends in. A document read before they were
    -- kept has no path and no parent until it is read again.
    heading_path TEXT,
    parent_ordinal INTEGER,
    continues   BOOLEAN NOT NULL DEFAULT FALSE,
    tenant_id   UUID,
    UNIQUE (document_id, ordinal)
);
ALTER TABLE reference_passages ADD COLUMN IF NOT EXISTS heading_path TEXT;
ALTER TABLE reference_passages ADD COLUMN IF NOT EXISTS parent_ordinal INTEGER;
ALTER TABLE reference_passages ADD COLUMN IF NOT EXISTS continues BOOLEAN NOT NULL DEFAULT FALSE;
-- Same maintainer decision 2026-12-02 (REQ-2185 / REQ-2282, amended 2026-12-02): see
-- reference_documents above. DROP COLUMN removes the column's per-dimension HNSW indexes with it.
ALTER TABLE reference_passages DROP COLUMN IF EXISTS vector;

-- REQ-2208: the registry's tags on library documents and their sections. They live with the library,
-- the environment's own as the documents are (env_classes), never in tag_assignments, which travels
-- with the model: a tag follows its object's environment class. The columns are a tag assignment's
-- (tag_assignments): the section is named by its heading, or by its page when it has none (a PDF's
-- pages). Mirrors schema_org.reference_document_tags.
CREATE TABLE IF NOT EXISTS reference_document_tags (
    id              SERIAL PRIMARY KEY,
    tag_id          TEXT NOT NULL,
    base_tag_id     TEXT NOT NULL,
    object_type     TEXT NOT NULL CONSTRAINT reference_document_tags_object_type_check
                        CHECK (object_type IN ('document', 'section')),
    document_id     INTEGER NOT NULL REFERENCES reference_documents(id) ON DELETE CASCADE,
    section_heading TEXT,
    section_page    INTEGER,
    object_key      TEXT NOT NULL,
    reason          TEXT,
    expires_on      TEXT,
    purpose         TEXT,
    bases           JSONB,
    review_on       TEXT,
    decided_by      TEXT,
    decided_at      TIMESTAMPTZ,
    evidence        JSONB,
    -- REQ-2141 (FIRST REGISTRATION TAGS): as tag_assignments'; a library tag is always a person's.
    tag_origin      TEXT NOT NULL DEFAULT 'person' CHECK (tag_origin IN ('model', 'person', 'source')),
    tenant_id       UUID,
    UNIQUE (base_tag_id, object_key)
);
ALTER TABLE reference_document_tags ADD COLUMN IF NOT EXISTS tag_origin TEXT NOT NULL
    DEFAULT 'person' CHECK (tag_origin IN ('model', 'person', 'source'));

-- REQ-2208: citations of reference library documents and their sections. One shape for whatever
-- cites the library: a tag's definition (citer_kind 'tag', object_key ''), and each assignment of
-- a tag (citer_kind 'tag_assignment', object_key the assignment's, in tag_assignments or
-- reference_document_tags); a data quality check ('dq_check') and a glossary term ('term', object_key
-- the term's id) cite with no tag; a security item cites the same way under a kind of its own. tag_id is
-- the BASE id. The cited section is named as a section tag names it, by heading or by page, and
-- the whole document when neither is given; cite_key is that name ('document:<id>',
-- 'section:<id>:heading:<h>', 'section:<id>:page:<n>'). text_sha256 is of the section's text when
-- it was cited: a revised section no longer matches it and its citer is flagged for review. The
-- document's title and source are kept, so a citation outlives the document. They are the
-- environment's own, as the documents they cite are (env_classes). Mirrors
-- schema_org.reference_citations.
CREATE TABLE IF NOT EXISTS reference_citations (
    id              SERIAL PRIMARY KEY,
    citer_kind      TEXT NOT NULL CONSTRAINT reference_citations_citer_kind_check
                        CHECK (citer_kind IN ('tag', 'tag_assignment', 'dq_check', 'term')),
    tag_id          TEXT,
    object_key      TEXT NOT NULL DEFAULT '',
    document_id     INTEGER REFERENCES reference_documents(id) ON DELETE SET NULL,
    document_title  TEXT NOT NULL,
    document_source TEXT NOT NULL,
    section_heading TEXT,
    section_page    INTEGER,
    cite_key        TEXT NOT NULL,
    text_sha256     TEXT NOT NULL,
    cited_by        TEXT,
    cited_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id       UUID,
    UNIQUE (citer_kind, tag_id, object_key, cite_key)
);

-- REQ-2185 (GRAPH RETRIEVAL): each in-service glossary term's embedding (its name and definition, by
-- the org's vector model), under one partial HNSW index per dimension in use
-- (provisa.reference_library.terms). Mirrors schema_org.glossary_term_vectors.
CREATE TABLE IF NOT EXISTS glossary_term_vectors (
    term_id         INTEGER PRIMARY KEY REFERENCES glossary_terms(id) ON DELETE CASCADE,
    embedding_model TEXT NOT NULL,
    digest          TEXT NOT NULL,
    vector          public.vector NOT NULL,
    tenant_id       UUID
);

-- REQ-2179: the glossary's scans of reference library documents for terms, and the review queue of
-- the candidate terms each proposes, drafts until a steward accepts, merges or rejects them. A scan
-- keeps the document's title and source, so its citations outlive the document. Mirrors
-- schema_org.glossary_term_scans and glossary_term_drafts.
CREATE TABLE IF NOT EXISTS glossary_term_scans (
    id              SERIAL PRIMARY KEY,
    document_id     INTEGER REFERENCES reference_documents(id) ON DELETE SET NULL,
    document_title  TEXT NOT NULL,
    document_source TEXT NOT NULL,
    domains         TEXT NOT NULL,
    status          TEXT NOT NULL CONSTRAINT glossary_term_scans_status_check
                        CHECK (status IN ('running', 'done', 'failed')),
    error           TEXT,
    summary         TEXT,
    started_by      TEXT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ,
    model           TEXT,
    step            TEXT,
    batch           INTEGER,
    batches         INTEGER,
    budget_limit    INTEGER,
    launch          TEXT,
    progress_at     TIMESTAMPTZ,
    source_table    TEXT,  -- REQ-2202: a table's scan: its domain, table, id and text columns
    tenant_id       UUID
);
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS model TEXT;
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS step TEXT;
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS batch INTEGER;
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS batches INTEGER;
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS budget_limit INTEGER;
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS launch TEXT;
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS progress_at TIMESTAMPTZ;
ALTER TABLE glossary_term_scans ADD COLUMN IF NOT EXISTS source_table TEXT;

-- REQ-413: a relationship discovery run in the background and its progress; Stop is asked on the
-- row. Mirrors schema_org.discovery_runs.
CREATE TABLE IF NOT EXISTS discovery_runs (
    id              SERIAL PRIMARY KEY,
    status          TEXT NOT NULL CONSTRAINT discovery_runs_status_check
                        CHECK (status IN ('running', 'done', 'stopped', 'failed')),
    scope           TEXT NOT NULL,
    model           TEXT,
    requests_total  INTEGER NOT NULL DEFAULT 0,
    requests_done   INTEGER NOT NULL DEFAULT 0,
    suggestions     INTEGER NOT NULL DEFAULT 0,
    report          TEXT,
    error           TEXT,
    stop_requested  BOOLEAN NOT NULL DEFAULT false,
    stopped_by      TEXT,
    started_by      TEXT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ,
    launch          TEXT,
    progress_at     TIMESTAMPTZ,
    tenant_id       UUID
);

-- REQ-413: every proposal a discovery run read, kept with the run. Mirrors
-- schema_org.discovery_run_proposals.
CREATE TABLE IF NOT EXISTS discovery_run_proposals (
    id              SERIAL PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES discovery_runs(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    source_table_id INTEGER REFERENCES registered_tables(id),
    source_column   TEXT,
    target_table_id INTEGER REFERENCES registered_tables(id),
    target_column   TEXT,
    confidence      DOUBLE PRECISION,
    scored          DOUBLE PRECISION,
    score           DOUBLE PRECISION,
    cardinality     TEXT,
    measure         TEXT,
    reasoning       TEXT,
    suggested_name  TEXT,
    left_out        TEXT,
    answer          TEXT,
    decision        TEXT,
    accepted_as     TEXT,
    -- REQ-1586: a junction suggestion's junction and its two referring columns; null otherwise.
    via_table_id      INTEGER REFERENCES registered_tables(id),
    via_source_column TEXT,
    via_target_column TEXT,
    tenant_id       UUID
);
ALTER TABLE discovery_run_proposals ADD COLUMN IF NOT EXISTS via_table_id INTEGER REFERENCES registered_tables(id);
ALTER TABLE discovery_run_proposals ADD COLUMN IF NOT EXISTS via_source_column TEXT;
ALTER TABLE discovery_run_proposals ADD COLUMN IF NOT EXISTS via_target_column TEXT;

CREATE TABLE IF NOT EXISTS glossary_term_drafts (
    id              SERIAL PRIMARY KEY,
    scan_id         INTEGER NOT NULL REFERENCES glossary_term_scans(id) ON DELETE CASCADE,
    ordinal         INTEGER NOT NULL,
    name            TEXT NOT NULL,
    category        TEXT NOT NULL,
    sense           TEXT NOT NULL,
    definition      TEXT,
    definition_kind TEXT NOT NULL CONSTRAINT glossary_term_drafts_definition_check
                        CHECK (definition_kind IN ('explicit', 'synthesized', 'missing')),
    proposal        TEXT NOT NULL CONSTRAINT glossary_term_drafts_proposal_check
                        CHECK (proposal IN ('new', 'merge')),
    match_term_id   INTEGER REFERENCES glossary_terms(id) ON DELETE SET NULL,
    match_kind      TEXT,
    payload         TEXT NOT NULL,
    status          TEXT NOT NULL CONSTRAINT glossary_term_drafts_status_check
                        CHECK (status IN ('draft', 'accepted', 'merged', 'rejected')),
    term_id         INTEGER REFERENCES glossary_terms(id) ON DELETE SET NULL,
    decided_by      TEXT,
    decided_at      TIMESTAMPTZ,
    tenant_id       UUID,
    UNIQUE (scan_id, ordinal)
);

-- REQ-2237: an ontology imported as an alignment (provisa/ontology_import). An import keeps the
-- file's ontology as items, each an imported class, property, value type or concept with its
-- definition and IRI, and the alignments proposed between each item and the glossary's terms or
-- another item, until a steward approves or rejects each. Applying an import makes each item a
-- draft term (or, aligned as the same entity, the existing term it is) and writes the approved
-- alignments as edges. Mirrors schema_org.glossary_ontology_imports, glossary_ontology_items and
-- glossary_ontology_alignments.
CREATE TABLE IF NOT EXISTS glossary_ontology_imports (
    id          SERIAL PRIMARY KEY,
    title       TEXT NOT NULL,
    file_name   TEXT NOT NULL,
    format      TEXT NOT NULL CONSTRAINT glossary_ontology_imports_format_check
                    CHECK (format IN ('ossie', 'turtle', 'xml', 'nt', 'json-ld', 'archive')),
    domains     TEXT NOT NULL,
    summary     TEXT NOT NULL,
    imported_by TEXT,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    applied_by  TEXT,
    applied_at  TIMESTAMPTZ,
    tenant_id   UUID
);

CREATE TABLE IF NOT EXISTS glossary_ontology_items (
    id          SERIAL PRIMARY KEY,
    import_id   INTEGER NOT NULL REFERENCES glossary_ontology_imports(id) ON DELETE CASCADE,
    ordinal     INTEGER NOT NULL,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL CONSTRAINT glossary_ontology_items_kind_check
                    CHECK (kind IN ('class', 'property', 'value', 'concept', 'individual')),
    definition  TEXT,
    iri         TEXT,
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL CONSTRAINT glossary_ontology_items_status_check
                    CHECK (status IN ('pending', 'excluded', 'applied')),
    term_id     INTEGER REFERENCES glossary_terms(id) ON DELETE SET NULL,
    tenant_id   UUID,
    UNIQUE (import_id, ordinal)
);

CREATE TABLE IF NOT EXISTS glossary_ontology_alignments (
    id             SERIAL PRIMARY KEY,
    import_id      INTEGER NOT NULL REFERENCES glossary_ontology_imports(id) ON DELETE CASCADE,
    item_id        INTEGER NOT NULL REFERENCES glossary_ontology_items(id) ON DELETE CASCADE,
    term_id        INTEGER REFERENCES glossary_terms(id) ON DELETE CASCADE,
    other_item_id  INTEGER REFERENCES glossary_ontology_items(id) ON DELETE CASCADE,
    rel_type       TEXT NOT NULL CONSTRAINT glossary_ontology_alignments_rel_type_check
                       CHECK (rel_type IN ('SAME_AS', 'SYNONYM_OF', 'KIND_OF', 'PART_OF',
                                           'VALID_VALUE_OF', 'RELATED_TO')),
    item_is_source BOOLEAN NOT NULL,
    basis          TEXT NOT NULL,
    status         TEXT NOT NULL CONSTRAINT glossary_ontology_alignments_status_check
                       CHECK (status IN ('proposed', 'approved', 'rejected', 'written')),
    use_definition BOOLEAN NOT NULL DEFAULT FALSE,
    decided_by     TEXT,
    decided_at     TIMESTAMPTZ,
    tenant_id      UUID,
    CONSTRAINT glossary_ontology_alignments_end_check
        CHECK ((term_id IS NULL) <> (other_item_id IS NULL))
);

-- REQ-1303/REQ-1308: administrative acts inside THIS org — org_admin granted or revoked, a member
-- offboarded, a member's role changed. Separate from query_audit_log (which records data access):
-- an intervention by a platform_admin must be visible to the org afterward, and the query trail is
-- the wrong shelf for it. Per-org, because the entry belongs to the org it was performed against.
-- Never deleted (REQ-1312) — org deletion drops the schema, account deletion tombstones the actor.
-- Mirrors schema_org.admin_audit_log.
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id          BIGSERIAL PRIMARY KEY,
    action      TEXT NOT NULL,          -- grant_org_admin | revoke_org_admin | remove_member | leave_org | change_role
    actor_id    TEXT NOT NULL,          -- who performed it (tombstoned on account deletion)
    subject_id  TEXT NOT NULL,          -- who it was performed against
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- REQ-2266: an access review. Each review is a snapshot, taken on demand or on the org's schedule,
-- of the grants Provisa holds (user_role_assignments): one row per member, role and domain, with
-- the entitlement lists of that grant and its last use. The owner of the row's domain confirms or
-- revokes it; the decision, who made it, when and why stay on the row. A revocation deletes the
-- grant at once. Mirrors schema_org.access_reviews / access_review_rows.
CREATE TABLE IF NOT EXISTS access_reviews (
    id          BIGSERIAL PRIMARY KEY,
    started_by  TEXT NOT NULL,          -- the person who asked for it, or 'schedule'
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    webhook_status TEXT CONSTRAINT access_reviews_webhook_status_check
                      CHECK (webhook_status IN ('delivered', 'failed')),
    webhook_error  TEXT,
    webhook_at     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS access_review_rows (
    id            BIGSERIAL PRIMARY KEY,
    review_id     BIGINT NOT NULL REFERENCES access_reviews(id) ON DELETE CASCADE,
    user_id       TEXT NOT NULL,
    role_id       TEXT NOT NULL,
    domain_id     TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'provisa' CONSTRAINT access_review_rows_source_check
                      CHECK (source IN ('provisa', 'identity_provider')),
    entitlements  JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{kind, capability, identifiers}]
    expires_at    TIMESTAMPTZ,
    last_used_at  TIMESTAMPTZ,
    decision      TEXT CONSTRAINT access_review_rows_decision_check
                      CHECK (decision IN ('confirmed', 'revoked')),
    decided_by    TEXT,
    decided_at    TIMESTAMPTZ,
    reason        TEXT,
    UNIQUE (review_id, user_id, role_id, domain_id)
);

-- REQ-2411: shared channels. A channel is a conversation members of this org share on the MCP
-- server and in Polly; its owner invites people of the same org, who join only by their own accept.
-- A post is an immutable request: the statement and its resolved parameters, its poster (a label,
-- never used for access), its time and the model version then; never rows. Each reader runs it as a
-- new request under their own rights. A member's last_seen_post is the newest post they have read:
-- the new-post notice counts the posts after it. Mirrors schema_org.channels and the rest.
CREATE TABLE IF NOT EXISTS channels (
    id                  BIGSERIAL PRIMARY KEY,
    name                TEXT NOT NULL UNIQUE,
    owner_id            TEXT NOT NULL,
    members_may_invite  BOOLEAN NOT NULL DEFAULT false,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at         TIMESTAMPTZ,            -- read-only, kept and restorable
    owner_left_at       TIMESTAMPTZ             -- the owner left: read-only until a new owner
);

CREATE TABLE IF NOT EXISTS channel_members (
    channel_id      BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    user_id         TEXT NOT NULL,
    joined_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_post  BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (channel_id, user_id)
);

CREATE TABLE IF NOT EXISTS channel_invitations (
    id          BIGSERIAL PRIMARY KEY,
    channel_id  BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    invitee_id  TEXT NOT NULL,
    invited_by  TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    decision    TEXT CONSTRAINT channel_invitations_decision_check
                    CHECK (decision IN ('accepted', 'declined')),
    decided_at  TIMESTAMPTZ
);
-- One pending invitation per person and channel.
CREATE UNIQUE INDEX IF NOT EXISTS channel_invitations_pending
    ON channel_invitations (channel_id, invitee_id) WHERE decision IS NULL;

CREATE TABLE IF NOT EXISTS channel_posts (
    id             BIGSERIAL PRIMARY KEY,
    channel_id     BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    poster_id      TEXT NOT NULL,           -- the label only, never used for access
    question       TEXT NOT NULL,           -- what the poster typed, shown as theirs
    statement      TEXT NOT NULL,
    parameters     JSONB NOT NULL DEFAULT '[]'::jsonb,  -- the values of $1..$n, as resolved
    model_version  BIGINT NOT NULL,         -- the model config stamp when posted
    posted_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- REQ-2425: favorites, each person's own. A favorite is a query (its language and text), a
-- reference to a view, metric or report (object_id: a view's or report's registered table id, a
-- metric's name), or a diagram (object_id: the page or graph it is on; state: that page as it was
-- left, one document). object_id is no foreign key: a target withdrawn or deleted leaves its favorite,
-- shown as unavailable. A favorite grants nothing; it is read, renamed and removed only by its own
-- user_id. Kind and target are checked by repositories/favorite.py, not here: the kinds grow with
-- REQ-2425's later pieces, and a table created before them keeps its constraints. copied_from is
-- the id a browser kept the favorite under before the server did, or a name made of the item kept;
-- unique per person, it keeps one once however many tabs send it at once. Mirrors schema_org.favorites.
CREATE TABLE IF NOT EXISTS favorites (
    id          BIGSERIAL PRIMARY KEY,
    user_id     TEXT NOT NULL,
    kind        TEXT NOT NULL,          -- query, view, metric, report, diagram (repositories/favorite.py)
    label       TEXT NOT NULL,
    language    TEXT,                   -- a query's
    text        TEXT,                   -- a query's
    object_id   TEXT,                   -- a view's, metric's or report's; a diagram's page
    state       JSONB,                  -- a diagram's
    copied_from TEXT,                   -- a browser's id for it, or the name of the item kept
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, copied_from)
);
ALTER TABLE favorites ADD COLUMN IF NOT EXISTS state JSONB;
CREATE INDEX IF NOT EXISTS favorites_user ON favorites (user_id);

-- REQ-2281: entity_exclusions.entity FK must be DEFERRABLE so a deploy can clear then re-insert
-- entities within one transaction without violating the constraint on the intermediate state.
-- Exclusions are environment-local (NEVER_RUNTIME) and must survive a deploy unchanged.
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name = 'entity_exclusions'
          AND constraint_name = 'entity_exclusions_entity_fkey'
    ) THEN
        ALTER TABLE entity_exclusions DROP CONSTRAINT entity_exclusions_entity_fkey;
    END IF;
    -- The constraint may have been created with a different name on some backends; remove any FK
    -- on entity_exclusions.entity before adding the deferred one.
    ALTER TABLE entity_exclusions ADD CONSTRAINT entity_exclusions_entity_fkey
        FOREIGN KEY (entity) REFERENCES entities(name) DEFERRABLE INITIALLY DEFERRED;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
