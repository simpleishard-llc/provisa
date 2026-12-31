# Federation Engines

A source type says where data lives. A federation **engine** is the runtime Provisa compiles that data's queries into, which holds the connectors, executes the plan and owns the
materialization store. The two are separate registries: `SourceType` in `provisa/core/models.py`
lists what you can register, `_ENGINE_BUILDERS` in `provisa/federation/engine.py` lists what can run
it. `trino` and several warehouses appear in both, meaning Provisa can read a Trino cluster as a
source, run on one as an engine, or do both at once against different clusters.

Provisa ships **32** engine keys.

## Federating engines

These reach sources in place through connectors, so a cross-source JOIN can run without landing
every input first.

| Key | Engine | Notes |
| --- | --- | --- |
| `trino` | Trino (embedded MPP) | Provisa-managed Trino cluster; JVM heap and cluster config are editable in Admin and regenerate on restart |
| `trino-byo` | Trino (bring your own) | External coordinator; same runtime, connection only, no cluster tuning |
| `pg` | PostgreSQL | BYO or embedded; federates via FDWs or pg_duckdb |
| `duckdb` | DuckDB (in-process) | Native partial federator; the desktop and demo default |
| `clickhouse` | ClickHouse (embedded chdb) | OLAP federator; the only engine with a Hudi path |
| `clickhouse-server` | ClickHouse (server or cloud) | Same runtime as above, URL-driven |

### Extensions in your own Postgres

With the `pg` engine pointed at a Postgres you run, the extensions it federates through
(`postgres_fdw`, `file_fdw`, `pg_duckdb`, `sqlite_fdw`, `mysql_fdw`) have to be installed in that
server. `provisa pg-ext install` stages the bundled builds into it:

```bash
pip install provisa-pg-ext
provisa pg-ext install --docker my-postgres        # or --local, for the pg_config on PATH
docker restart my-postgres                         # pg_duckdb loads only at server start
provisa pg-ext install --docker my-postgres --create
```

The first run reads the server's PostgreSQL major and platform from the server itself, checks
every file against the bundle's checksums, copies the files into `pg_config --pkglibdir` and
`--sharedir`, and adds `pg_duckdb` to `shared_preload_libraries` without removing anything already
there. It restarts nothing. The `--create` run creates each extension and reports each one; an
extension whose system library is missing on the server (`sqlite_fdw` needs libsqlite3,
`mysql_fdw` needs the MySQL client library) is reported by name with the reason.

To move to a newer `provisa-pg-ext`, run the same three steps. The running server keeps the
`pg_duckdb` it started with until the restart, and the `--create` run then updates each extension
the database already has. Run it once for each database that uses the extensions (`--database`).

The bundles are built for **PostgreSQL 16 only**, on linux-x64 and darwin-arm64. Any other major
or platform is refused before anything is written, and the message lists the bundles that exist.
A managed service without filesystem access (Amazon RDS, Cloud SQL) cannot take them; use the
extensions the service offers.

## Warehouse engines

These are partial federators. The warehouse executes, and sources it cannot reach natively land into it
first. Each reads Arrow-natively where the vendor's client supports it.

| Key | Engine | Notes |
| --- | --- | --- |
| `snowflake` | Snowflake | Self-only MPP warehouse, Arrow-native |
| `databricks` | Databricks | Partial federator, Arrow-native |
| `bigquery` | BigQuery | Partial federator; GCS external links |
| `fabric` | Microsoft Fabric Warehouse | T-SQL; OneLake `OPENROWSET` links |
| `synapse` | Azure Synapse serverless SQL | T-SQL; ADLS `OPENROWSET` links |

## SQLAlchemy engines

This is one runtime with zero federation connectors, so every source LANDs into the target store and is then
federated with plain SQL. `sqlalchemy` takes any URL from `$PROVISA_ENGINE_URL`; the 20 keys below
are the same runtime pre-named per database so a picker can name the product rather than the
library.

| Key | Engine |
| --- | --- |
| `sqlalchemy` | Any SQLAlchemy URL |
| `mysql`, `mariadb`, `tidb`, `singlestore` | MySQL and its wire-compatible relatives |
| `greenplum`, `cockroachdb`, `yugabytedb`, `opengauss` | PostgreSQL-wire relatives |
| `oracle`, `mssql`, `db2` | Enterprise RDBMS |
| `saphana` | SAP |
| `redshift`, `vertica`, `exasol`, `monetdb` | Analytic stores |
| `firebird` | Firebird |

File-embedded stores are absent on purpose, because the engine's store must be reachable over the network
from wherever Provisa runs, which a local file on someone else's disk is not.

## Two narrower lists

The 32 keys are the complete set, but two other places name a subset on purpose, and they are not
the same list:

- **The install wizard** offers 5 options: `duckdb`, `pg_duckdb`, `postgres_fdw`, `trino`,
  `sqlalchemy`. These are provisioning choices, not builder keys. `pg_duckdb` and `postgres_fdw`
  are two ways to provision the one `pg` engine. A wizard option must declare its platforms,
  provisioning route and startup cost, and the demo preset may only use bundled instant ones.

- **The Admin engine picker** renders the selectable-engine registry, which pairs each key with the
  config fields that engine needs. A selection persists to the platform config and binds on the
  next service restart, because the engine is chosen once at boot.

## What an engine changes

Engine choice decides which sources are reachable in place versus landed as a replica. Ask the
running system. `reachable_source_types(engine_key)` returns what an
engine can federate, and `live_source_types(engine_key)` returns the subset it queries without
materializing.

The engine also decides what a replica's indexes buy. The `pg` engine and the relational engines
run joins in a database that indexes replicas. Trino's PostgreSQL store is indexed too, and serves
the work Trino pushes down to it. DuckDB joins its embedded store's replicas over a per-statement
copy, where join indexes do not help. See [Replicas](replicas.md).

## Known anomalies: functions an engine cannot write

The functions Provisa ships for Cypher tools (the APOC set, see [Commands](commands.md#the-apoc-set-provisa-ships)) are SQL templates written in each engine's dialect. Where an engine's dialect has no equivalent, a call is refused by name when the statement is compiled, before anything is sent to the engine. A statement that would go directly to a source whose dialect cannot write the function goes to the engine instead. This table is generated from the templates.

<!-- engine-function-anomalies:begin -->
| Engine | Function not available |
| --- | --- |
| `bigquery` | `apoc.coll.toSet` |
| `bigquery` | `apoc.coll.union` |
| `clickhouse` | `apoc.map.fromLists` |
| `clickhouse-server` | `apoc.map.fromLists` |
| `snowflake` | `apoc.map.fromLists` |
<!-- engine-function-anomalies:end -->

## Statements that cannot be cancelled

A request that reaches its time limit, or whose client closes it, cancels the statement it is running through that database's driver. Three drivers have no cancel:

<!-- no-statement-cancel:begin -->
| Driver | What ends its statement |
| --- | --- |
| IBM Db2 engine | Its Python driver has no cancel. The statement runs until Db2 finishes it. |
| MonetDB engine | Its Python driver has no cancel. The statement runs until MonetDB finishes it. |
| Qdrant source | Its API has no cancel. Each call of a read or a write carries a time limit of 5 seconds, or what is left of the request if that is less. Qdrant stops a read at that limit. A write it has not applied by then fails the statement, and Qdrant still applies it. |
<!-- no-statement-cancel:end -->

A JDBC source is cancelled through its driver's `Statement.cancel`. A JDBC driver that does not support it raises an error, which Provisa logs, and its statement runs until the database finishes it.

## Engine lifecycle (hosted deployment only)

On the hosted cloud deployment, engine shards scale to zero replicas when idle, and no pod means no bill. A desktop or self-hosted install runs the engine as an always-on process; none of the
behavior below applies to it.

**Cold starts.** When the first query arrives after an idle period, Provisa wakes the shard before
dispatching. Autopilot needs 2–4 minutes to provision a node and start Trino. The query waits
rather than failing. The wake happens at the top of `_execute_plan`, so the statement runs once
with its full retry budget intact once the engine is ready.

**UI status.** A query waiting behind a cold start is not the same as a hung server. The UI
polls `GET /data/engine/state`, which never wakes the engine, and shows a timed banner while
the state is `starting`. The banner clears when the shard reports `ready`. Possible states:
`always-on` (desktop/self-hosted or BYO coordinator), `ready`, `starting`, `stopped`.

**Prewarm on sign-in.** Signing in triggers a background wake for the org's shard, so the engine
starts provisioning while the operator reads schemas and composes a query. The sign-in endpoint
returns immediately; it does not block on the wake. If the first query arrives while the prewarm
is still running, the query path waits on it rather than starting a second wake.

**Coordinator re-resolution.** A coordinator pod can move between the cached address check and a
query dispatching to it, through eviction, node repair or a deploy rolling the pod. When a dial reaches
nothing, Provisa re-resolves the shard's address, detects whether the coordinator moved, and if it
did, redispatches the statement once at the new address. A statement error from an engine the query
actually reached is not retried this way.

**Idle reaper.** A shard that has not served traffic for 15 minutes (default; configurable via
`PROVISA_ENGINE_IDLE_SECONDS`) is scaled to zero. The check runs every 60 seconds
(`PROVISA_ENGINE_IDLE_CHECK_SECONDS`). An in-flight query cancels a drain in progress. The pod may already be gone by then, but the wake that follows treats the shard as cold and brings a new
one up.

## Query plans and statistics

The Explore and SQL surfaces can show execution statistics and a plan diagram for any statement.
Turn on **Query stats** in the surface before running the query.

**Plan diagram.** The diagram is a Mermaid flowchart built from the governed plan, after RLS, masking and post-governance optimization. Sources appear on the left, the route node in the
centre, and the row count on the right. Each optimization that fired (hot-table cache serve,
API-cache rewrite, dropped UNION branch) appears as its own node. The diagram reflects the actual
route: if a cross-source query collapsed to a single live source after inlining, it shows `direct`,
not `engine`.

**EXPLAIN and ANALYZE.** The `POST /data/sql/explain` endpoint wraps the governed SQL in the
dialect's EXPLAIN syntax. Passing `analyze: true` runs EXPLAIN ANALYZE. The query actually executes, and the plan carries real row counts and timings. ANALYZE requires connector support;
the dialects that collect statistics are:

| Dialect | EXPLAIN | EXPLAIN ANALYZE |
| --- | --- | --- |
| `postgres` / `postgresql` | `EXPLAIN (FORMAT JSON)` | `EXPLAIN (ANALYZE, FORMAT JSON)` |
| `duckdb` | `EXPLAIN (FORMAT json)` | `EXPLAIN (ANALYZE, FORMAT json)` |
| `trino` | `EXPLAIN (FORMAT JSON)` | `EXPLAIN ANALYZE` (text format) |
| `mysql` | `EXPLAIN FORMAT=JSON` | `EXPLAIN ANALYZE` (text format) |
| `sqlite` | `EXPLAIN QUERY PLAN` | not supported |

Other dialects are not supported for EXPLAIN. Requesting ANALYZE on an unsupported dialect returns
`400`. The plan the endpoint explains is the governed plan, the SQL that actually ran under the
caller's role, after RLS and masking.
