# The PG facade: live reads of sources the engine cannot attach

Design for REQ-2498 and its four amendments of 2026-12-26 (read them with
`git show origin/main:docs/arch/requirements.yaml`). It changes no product code. The jobs that
build it are in section 10.

DuckDB and PostgreSQL engines read a PostgreSQL database live. An Oracle source has no DuckDB
extension, so today it lands as a replica. Provisa already speaks PostgreSQL's wire protocol and
already transpiles PostgreSQL SQL to Oracle. The facade joins the two. Each source the engine
cannot attach is served to the engine as an internal PostgreSQL database, and what the engine
sends it is converted to the source's dialect and run through the source's driver.

## 1. The flow

For an Oracle source on the DuckDB engine:

1. Provisa writes the engine's `ATTACH` with the facade's local address, the engine secret as the
   password and the source id as the database name.
2. DuckDB sends PostgreSQL SQL over pgwire to the facade.
3. The facade checks the password. The database name then picks the source and its driver.
4. The statement is transpiled to the source's dialect in process. Nothing is planned or governed
   a second time: the role's rules are already in the statement the engine runs.
5. The source's driver runs it: Rust where a Rust driver exists, Python otherwise.
6. Rows come back in chunks, and the pgwire encoder streams each chunk to the engine before the
   next is read.

The facade serves only sources the engine has no native attach for. Why skip the second plan?
A federated statement is planned and governed once, as every attached source's is, and the SQL the
engine sends the facade is a piece of that plan: the scans and filters of one source, at its
physical names, under the engine's identity. Planning it again would govern the engine, which has
no role, and would find nothing the first plan did not already decide.

```mermaid
sequenceDiagram
    participant P as Provisa request
    participant D as DuckDB (in process)
    participant F as Facade listener
    participant G as Governed-SQL entry
    participant O as Oracle driver
    P->>D: governed engine SQL (Oracle table joined to Parquet)
    D->>F: COPY (SELECT ... WHERE ...) TO STDOUT (FORMAT binary)
    F->>G: source = database name, statement, request tag
    G->>O: Oracle SQL (transpiled, no second plan)
    O-->>G: typed cells, one chunk at a time
    G-->>F: chunk
    F-->>D: CopyData per chunk (rust/pgwire writer)
```

## 2. What the engines send

Everything below was captured on 2026-12-26 against a scratch PostgreSQL 18.4 with
`log_statement=all`. J1 in section 10 turns the probe into a test. The DuckDB side was DuckDB 2.0.0
with its core `postgres_scanner` at `c0f5a3c0c4`, the commit Provisa's patched build starts from
(`packaging/duckdb-ext/postgres_scanner/patches/`). postgres_fdw came from the same PostgreSQL.

### DuckDB's postgres extension

Startup is libpq's, with `application_name=DuckDB`. The parameters are those of the DSN in the
`ATTACH`: user, database, password.

| When | What it sends |
|---|---|
| `ATTACH` | `SELECT version(), (SELECT COUNT(*) FROM pg_settings WHERE name LIKE 'rds%')` |
| Each connection taken from its pool | `SELECT 1` (`pg_pool_health_check_query`), then `DISCARD ALL` when it is given back |
| First use of the catalog | `SELECT to_regclass('duckdb_secrets')` |
| Catalog load | One simple Query of five statements inside `BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ`: `pg_namespace` (oid, nspname); one join of `pg_class`, `pg_namespace`, `pg_attribute`, `pg_type` and `pg_description` giving each column's `typname`, `atttypmod`, `attndims`, `attnotnull` and the table's `relpages`, unioned with `pg_constraint` primary and unique keys; `pg_enum`; composite types; `pg_indexes`. Then `COMMIT` |
| Each scan | `BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ`, then `COPY (SELECT <columns> FROM "<schema>"."<table>" WHERE ctid BETWEEN '(0,0)'::tid AND '(4294967295,0)'::tid [AND <filters>]) TO STDOUT (FORMAT "binary")`, then `COMMIT` |
| Scan of a table over `pg_pages_per_task` (1000) pages | One COPY per 1000-page ctid range, on the one transaction connection: `'(0,0)'..'(1000,0)'`, then `'(1000,0)'..'(4294967295,0)'` |
| Scan of a view | No ctid predicate: `COPY (SELECT "id", "name" FROM "public"."v_small" ) TO STDOUT ...` |
| `LIMIT n` alone | Pushed, with no ctid predicate: `COPY (SELECT "id" FROM "public"."small"  LIMIT 1) TO STDOUT ...` |
| `count(*)` | Projects nothing: `COPY (SELECT NULL FROM ...)` |
| `postgres_query(db, sql)` | The SQL as written, inside `COPY (...) TO STDOUT (FORMAT "binary")` |
| `INSERT` | `COPY "<schema>"."<table>" FROM STDIN (FORMAT BINARY)` |
| `UPDATE` | A scan with `ctid` projected, then `CREATE LOCAL TEMPORARY TABLE "update_data_<uuid>"(<set columns>, __page_id_string VARCHAR) ON COMMIT DROP`, `COPY ... FROM STDIN (FORMAT TEXT, NULL '')`, and `UPDATE ... FROM "update_data_<uuid>" WHERE "<table>".ctid=__page_id_string::TID` |
| `DELETE` | A scan with `ctid` projected, then `DELETE FROM "<schema>".<table> WHERE ctid IN ('(0,5)')` |

Filters arrive as DuckDB pushed them:

| DuckDB filter | Sent as |
|---|---|
| `id = 2` | `"id" = 2` |
| `id BETWEEN 1 AND 2` | `("id" >= 1 AND "id" <= 2)` |
| `id IN (1, 3)` | `"id" IN (1, 3)` |
| `name LIKE 'a%'` | `("name" >= 'a' COLLATE "C" AND "name" < 'b' COLLATE "C")` |
| `name < 'b'` | `"name" < 'b' COLLATE "C"` |
| `born IS NULL` | `"born" IS NULL` |
| `born >= DATE '2024-01-15'` | `"born" >= '2024-01-15'`, an untyped literal |
| `amount > 2 OR note = 'y'`, `lower(name) = 'a'`, `ORDER BY id DESC LIMIT 1` | Nothing: DuckDB evaluates them after the scan |

Every statement of a scan ran on one connection (one backend pid), the ctid ranges of a large table
included. Inside an explicit DuckDB transaction, `CALL postgres_execute('pg', 'SET application_name
= ''req-42''')` ran on that same connection after its `BEGIN`, and every COPY of the transaction
carried `req-42`, a self-join's two scans among them. The `DISCARD ALL` that ended the transaction's
use of the connection reset it to `DuckDB`. Section 6 builds the audit on this.

### postgres_fdw

Each new remote connection opens with five settings, then a transaction:

```sql
SET search_path = pg_catalog
SET timezone = 'GMT'
SET datestyle = ISO
SET intervalstyle = postgres
SET extra_float_digits = 3
START TRANSACTION ISOLATION LEVEL REPEATABLE READ
```

| When | What it sends |
|---|---|
| `IMPORT FOREIGN SCHEMA` | `SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'public'`, then one join of `pg_class`, `pg_attribute`, `pg_attrdef`, `pg_collation` giving `format_type(atttypid, atttypmod)`, `attnotnull`, `pg_get_expr(adbin, adrelid)`, `attgenerated` and the collation |
| A scan | Extended protocol: `DECLARE c1 CURSOR FOR SELECT name FROM public.small`, then `FETCH 100 FROM c1` until empty, `CLOSE c1`, `COMMIT TRANSACTION`. Text format; no COPY |
| Filters | `WHERE ((born IS NOT NULL)) AND ((name ~~ 'b%')) AND ((id = 2))`; `((id = ANY ('{1,3}'::integer[])))` |
| Sort and limit | `ORDER BY id DESC NULLS FIRST LIMIT 1::bigint` |
| Aggregates | `SELECT count(*), sum(amount) FROM public.small` |
| Two scans in one statement | Two cursors on the one connection |
| `INSERT` | A named prepared statement: `INSERT INTO public.small(id, ...) VALUES ($1, ...)` executed with parameters, then `DEALLOCATE pgsql_fdw_prep_1` |
| `UPDATE`, `DELETE` with a pushable filter | Run directly: `UPDATE public.small SET note = 'r'::text WHERE ((id = 5))` |
| `ANALYZE` | `pg_relation_size(...) / 8192`, `reltuples, relkind` from `pg_class`, a full cursor scan |
| `use_remote_estimate` | `EXPLAIN SELECT ...` before the scan |

postgres_fdw keeps its remote connection for the engine session and sets `application_name` from
`postgres_fdw.application_name`, whose `%p` escape is the engine backend's pid.

## 3. How the facade answers each

The facade is its own handler, as `provisa/pgwire/minted_server.py`'s `MintedTokenHandler` is: a
subclass of `ProvisaHandler` that keeps the wire protocol (startup, simple and extended query,
COPY out and in, cancel) and replaces every statement path. It never calls `plan_pgwire_sql` and
never reads the governed catalog. It takes no engine lock either. An `ATTACH` or a scan calls back
into the same process while the engine holds its own locks.

### Its catalog

The governed catalog (`catalog_populate._build_catalog_db`) is built per role, from registered
names. The facade's is built per source, from the source's physical tables. It holds only that
source's schemas and tables, so a name outside the source is not found and needs no other check.
Names are kept in the case the source stores them (`HR`.`EMPLOYEES`), so DuckDB quotes them and
`transpile(..., "oracle")` (which quotes every Oracle identifier, `identifies()`) sends them back
unchanged. Each column's type is the type the replica lands it as, from the one mapping both use
(`provisa/core/ir_types.py`), so a live read answers with the replica's types.

| Statement | Answer |
|---|---|
| `SELECT version(), (SELECT COUNT(*) FROM pg_settings ...)` | `catalog_route.VERSION`, 0 |
| `SELECT 1` | 1 |
| `DISCARD ALL` | Clears the connection's request tag (section 6) |
| `SELECT to_regclass('duckdb_secrets')` | NULL |
| The five catalog statements | Answered from the facade catalog, on the DuckDB catalog database `catalog_populate` builds today: the source's schemas, its columns with `typname` and `atttypmod`, `relpages` 0, primary and unique keys from the registered keys, no enums, composites or indexes |
| `BEGIN ...`, `COMMIT`, `ROLLBACK` | Opens and ends the connection's transaction (section 7) |
| postgres_fdw's five `SET`s | Accepted; the facade writes values in exactly those forms |
| postgres_fdw's `IMPORT FOREIGN SCHEMA` reads | From the facade catalog, `format_type` included |

`relpages` is 0 for every table, so DuckDB never splits a scan into ctid ranges. The REQ-883 attach
test (`tests/integration/test_duckdb_attach_pgwire.py`) already holds Provisa's pgwire catalog to
this. The cost is DuckDB's cardinality estimate, which reads `relpages`: an Oracle table looks
empty to the optimizer and may be put on a join's build side. A later job (J12) reports Oracle's
`ALL_TABLES.BLOCKS` and answers page ranges.

### A scan

`COPY (SELECT ... ) TO STDOUT (FORMAT "binary")` is the statement nearly every read becomes.

1. The full-range ctid predicate DuckDB adds with `relpages` 0,
   `ctid BETWEEN '(0,0)'::tid AND '(4294967295,0)'::tid`, is removed from the tree. Any other ctid
   predicate is refused by name.
2. Untyped literals compared with a column take the column's catalog type before transpiling.
   On an Oracle `DATE` (a timestamp in the catalog), `"born" >= '2024-01-15'` becomes
   `"BORN" >= TIMESTAMP '2024-01-15 00:00:00'`, an ANSI literal. Today `transpile` writes a cast
   as `CAST('2024-01-15' AS TIMESTAMP)`, which Oracle reads through the session's
   `NLS_TIMESTAMP_FORMAT`, so the facade writes the literal form itself.
   `transpile_bound(..., column_types=...)` already takes the registered types.
3. The rest is the source's dialect through `transpile_bound`, with the driver's bind style.
4. The driver streams the answer and the facade writes CopyData per chunk (section 5).

Two of these steps lean on the Oracle session. The collation row below assumes binary comparison,
and the timestamp literal assumes nothing about date formats. So each source connection the facade
leases is set once with `ALTER SESSION SET NLS_COMP = BINARY NLS_SORT = BINARY`, the values Oracle
ships with, checked rather than trusted, since a DBA can change a database's defaults. A connection
whose settings cannot be set is refused by name and discarded.

Each pushed form, for Oracle:

| Form | Oracle | Why it is exact |
|---|---|---|
| `=`, `<`, `>=`, `IN`, `IS NULL`, `AND` | The same operators | Same semantics |
| `x COLLATE "C"` on a `VARCHAR2`/`CHAR` column | The comparison without the collation (`transpile` drops it today), on a session with `NLS_COMP=BINARY` and `NLS_SORT=BINARY`, which the facade sets on every connection it leases | Binary order of AL32UTF8 bytes is code point order, which is what `"C"` gives on UTF-8 |
| `x COLLATE "C"` on an `NVARCHAR2`/`NCHAR` column | `TO_CHAR(x)` compared under the same session settings | AL16UTF16 code units order supplementary characters below U+E000..U+FFFF; converted to the database character set, the order is code point order again |
| `''` | `''`, which Oracle reads as NULL | The replica holds NULL for Oracle's empty string too, so `= ''` matches nothing on both |
| An Oracle `DATE` | The catalog types it `timestamp`, so DuckDB never compares it as a date alone | `DATE` carries a time of day |
| `NUMBER` with no precision | `numeric` with no typmod in the catalog, as the replica lands it | DuckDB reads it as the replica's column |
| `LIMIT n` | `FETCH FIRST n ROWS ONLY` | SQLGlot's Oracle writer |
| `SELECT NULL FROM t` | `SELECT NULL FROM t` | Every NULL is written as length -1 |

A form `transpile` refuses for Oracle (it names the construct) is refused to the engine with that
message.

### postgres_fdw's cursors

`DECLARE c CURSOR FOR <select>` opens the driver's stream, and each `FETCH n FROM c` writes the next
n rows as DataRow in text. Closing the cursor closes the stream, which cancels a statement still
sending rows. The server's `_CursorState` (REQ-1862) has this shape over an engine result. Here it
holds a driver stream. `EXPLAIN` answers a one-row plan with Oracle's estimate. `ANALYZE`'s
`pg_relation_size` answers 0 and its `reltuples` Oracle's `NUM_ROWS`.

### Prepared statements

Both clients use the extended protocol: DuckDB's libpq sends its simple queries as `Query`, and
postgres_fdw prepares its cursors and its `INSERT` (`pgsql_fdw_prep_1`). Parse keeps the
statement's tree with its `$n`; Bind's values go to `transpile_bound` as the driver's parameters;
Describe answers from the facade catalog; `DEALLOCATE` drops the statement. The facade never
writes a bound value into the statement's text.

## 4. Where it listens

| Engine | Address | Port | Who reaches it |
|---|---|---|---|
| DuckDB (in process) | `127.0.0.1` | Ephemeral, picked when the worker starts its engine | The worker's own DuckDB |
| PostgreSQL | Deferred to J11 | | |

Each worker process runs its own listener and its own secret. The facade's server class does not set
`SO_REUSEPORT`: `ProvisaServer.server_bind` sets it so workers share the public port (REQ-1900),
and a shared facade port would hand worker A's engine to worker B, whose secret differs.

The secret is `secrets.token_urlsafe(32)`, made when Provisa starts the engine and held only in the
worker's memory. It goes into the `ATTACH` as the DSN's password, by the same `libpq_dsn` the
PostgreSQL connector uses, and nowhere else: no setting, log line, file or trace. Only Provisa runs
SQL on the engine, so no client can read it from `duckdb_databases()`. The facade asks for a
cleartext password (the listener is on loopback) and compares it with `hmac.compare_digest`. A
wrong password is refused at startup; so is any user other than the engine's.

The facade does not depend on `server.pgwire_port`. A deployment with the client pgwire surface off
still has the facade. `security.mode=high` stops the client pgwire surface because that transport
has no client-side decrypt handshake (REQ-693). The facade is not a client transport. It carries
what a native attach would carry, on loopback, between two parts of one process, so high security
leaves it on.

A PostgreSQL engine is a separate process, often in a container, shared by every worker. The
secret, the address it reaches (`PROVISA_PGWIRE_BIND_HOST`, `PROVISA_PGWIRE_ENGINE_HOST`), and the
one foreign server all workers' statements name do not fit a per-worker listener. That design is
J11. The PostgreSQL engine already reaches Oracle, SQL Server and MySQL through `oracle_fdw`,
`tds_fdw` and `mysql_fdw` (`connector_duckdb.py`), so DuckDB comes first.

## 5. Streaming with bounded memory

The facade always streams. A size threshold would need the size before the read, and it would make
two paths.

The source driver stays format-blind and hands typed cells in chunks. Which encoder runs is the
front's choice. HTTP writes JSON from the chunks, and the facade writes pgwire from the same ones.
So the facade links `rust/pgwire` (which builds without Python) into `provisa._encoders` and writes
COPY binary and DataRow there.

| Stage | Today | The facade |
|---|---|---|
| Python driver (Oracle now) | `OracleDriver.open_stream` returns a `PooledCursorStream` of rows built from Arrow batches | Returns a `PooledArrowCursorStream`: `_ArrowCursor.fetch_batch` already hands python-oracledb's batches of `FETCH_CHUNK_ROWS` (50,000) rows (J5) |
| Encoding a batch | `copy_binary._rows_to_copy_binary` in Python, which writes `numeric`, dates and timestamps as UTF-8 text | A Rust COPY binary writer over an Arrow batch, each cell written by `pgtypes::convert`, the writer DataRow uses (J4) |
| COPY out | `copy_handler._exec_direct_plan` holds every message, then sends them | Header, then one CopyData per batch, sent before the next batch is fetched, then the trailer |
| Rust driver (`oracleexec`, once built) | `kept.rs` reads one whole libpq `RawResult` | One chunk input per source wire format: Oracle's TTC cells read into `pgtypes::convert` with no Python (J9, after `kept-path-streams` and `oracle-rust-driver`) |

At any moment the facade holds one fetched batch and its encoded bytes. A slow engine blocks the
facade's socket write, and that holds the next fetch. A stream closed early (DuckDB
cancels, the request's deadline passes) cancels the Oracle statement and discards the connection,
as `PooledCursorStream._release` does today.

## 6. The governed-SQL entry and its audit

The entry is one function, `run_governed_sql(source, statement, request)`, in
`provisa/executor/governed_sql.py` (new). It takes PostgreSQL SQL that is already governed, skips
planning and governance, transpiles it for the one source, runs it through the source's driver and
returns the driver's stream. Reads and writes both run: a write that reaches it was admitted when
the federated statement was planned and governed. The facade is its first caller and, today, the
only one.

Only the engine reaches it, under the engine's credential. The secret of section 4 is that
credential, and no person or client holds it. The connection's database name fixes the source, and
the catalog holds only that source's tables, so a statement can name nothing else.

**Which request.** The `ATTACH` is per source and its connections are pooled, so the connection
alone does not say which federated request a statement serves. The capture in section 2 gives an
exact answer. When a request reads a facade source, the DuckDB runtime runs its statement in an
explicit transaction and first sends, for each facade source it reads,
`CALL postgres_execute('<alias>', 'SET application_name = ''<tag>''')`. The tag is a random
id the request registers in the worker's registry, mapped to its audit context, its deadline and its
cancel. Every scan of the transaction then runs on that connection with that tag; `DISCARD ALL`
clears it when the connection goes back to the pool.

The facade reads the tag from each `SET application_name`. A data statement on a connection with no
registered tag is refused by name. A statement is never attributed by guess. Each statement the
facade runs is written to the audit under that request, with the source, the transpiled statement,
the row count and the outcome; the request's own row lists them.

A per-request `ATTACH` would also give an exact answer. It costs a connection, a version query and a
catalog load per request. It would also need the runtime's views over `_src_<id>` per request. The
tag costs one statement per facade source per request.

On a PostgreSQL engine, `postgres_fdw.application_name = 'provisa-%p'` gives the engine backend's
pid at the facade's startup, and the request registers the pid of the engine session it runs on.
J11 settles it with the rest of that engine.

## 7. Transactions, cancel, deadline and pools

A read takes a connection from the source's pool for one statement, as every DIRECT read does.
Writes are different. A write holds one source connection from the first write of the engine's
transaction until its `COMMIT` or `ROLLBACK`, which the facade then sends to the source. The Python
drivers commit per statement today (`finish=conn.commit`), so a write is the one place the facade
runs a driver with autocommit off.

DuckDB cancels with libpq's CancelRequest, naming the facade connection's backend key, and the
facade closes the driver stream; closing it cancels the source's statement.

The facade's thread has no request context of its own. It takes the deadline from the request its
tag names and cuts the stream when that passes.

Reads go through the source's own driver pool, sized by `pool_max` and the live cap
`max_live_concurrency` (REQ-1909). DuckDB's pool for the attach is sized by `pg_pool_size`, as a
PostgreSQL source's is.

## 8. Which sources it serves

On each engine, the facade serves a SQL source type that has a direct driver
(`available_drivers()`) and a SQLGlot dialect `transpile` writes, and that the engine has no attach
connector for. Where does it register? Before `complete_reach()`, which adds a land connector only
where an engine has none for a type. An attach always wins, so the type stops landing.

| Engine | Served by the facade | Attached natively |
|---|---|---|
| DuckDB | Oracle; MySQL and MariaDB (no DuckDB connector today); the other SQLAlchemy-driver types the rule admits | PostgreSQL, SQLite, DuckDB, SQL Server and Fabric (`mssql`), Snowflake, BigQuery, the Calcite pgwire servers |
| PostgreSQL | J11 | Oracle (`oracle_fdw`), SQL Server (`tds_fdw`, read only), MySQL (`mysql_fdw`) |

A native extension whose probe fails leaves the type with no attach connector on that engine, and
the facade serves it. A source still chooses live or replica as an attached PostgreSQL source does,
through `replicate` and `load_protected`. Landing stays one setting away.

## 9. Refused by name

| What | Answer |
|---|---|
| A password other than the engine secret, or another user | `FATAL 28P01` at startup |
| A database name that is not a source the facade serves | `FATAL 3D000` naming the source |
| A data statement on a connection with no registered request tag | `ERROR 42501`: a facade statement outside a federated request |
| A table or column outside the source | `42P01` or `42703`, as PostgreSQL answers: the catalog does not hold it |
| A ctid predicate other than DuckDB's full range | `0A000`: page-range scans are not served (until J12) |
| `pg_export_snapshot()`, `SET TRANSACTION SNAPSHOT` | `0A000`; DuckDB does not send them with `relpages` 0 |
| A function, operator or type `transpile` cannot write for the source | `0A000` with `transpile`'s own message |
| Any statement outside sections 2 and 3 (DDL other than DuckDB's update temp table, `LISTEN`, `COPY` to a file) | `0A000` naming the statement |

## 10. Jobs

Each row is one bounded change on its own branch from `main`.

| Id | Change | Owns | Depends on | Proved by |
|---|---|---|---|---|
| J1 `facade-capture-test` | The section 2 capture as a test: a scratch PostgreSQL with `log_statement=all`, DuckDB and postgres_fdw driven through every row of section 2, the statements compared with a recorded list. It fails when a DuckDB or PostgreSQL upgrade changes what the facade must answer | `tests/integration/test_pg_clients_send.py` (new) | none | Itself, in a targeted CI run |
| J2 `governed-sql-entry` | `run_governed_sql(source, statement, request)`: transpile for the one source, run through its driver, return the stream, audit each statement under the request | `provisa/executor/governed_sql.py` (new), its tests | none | Unit tests: a statement is transpiled once and run on the source's driver; its audit row names the request; a second source's name is not found |
| J3 `facade-listener` | `FacadeHandler` and its listener: per-worker loopback port without `SO_REUSEPORT`, the secret, database name to source, the facade catalog, the section 3 answers, every refusal of section 9 | `provisa/pgwire/facade_server.py`, `provisa/pgwire/facade_catalog.py` (new), their tests | none | DuckDB `ATTACH`es a facade over a fake source: `information_schema` lists its tables with the replica's types; a wrong password, a wrong database and an untagged COPY are each refused by name |
| J4 `copy-binary-rust` | A COPY binary writer for an Arrow batch in `rust/pgwire`, each cell through `pgtypes::convert`, exposed in `provisa._encoders.pgwire` | `rust/pgwire`, `tests/unit/pgwire_encoder` | none | Byte-for-byte against PostgreSQL 17's `COPY ... TO STDOUT (FORMAT binary)` for every type `pgtypes` writes, numeric, dates and timestamps included |
| J5 `oracle-arrow-stream` | `OracleDriver.open_stream` returns a `PooledArrowCursorStream` | `provisa/executor/drivers/oracle.py`, its tests | none | The stream's batches equal `execute`'s rows; memory over a result many batches long stays at one batch |
| J6 `facade-copy-out` | The scan path: ctid predicate removed, untyped literals typed, `run_governed_sql`, CopyData per batch through J4 | `provisa/pgwire/facade_server.py` | J2, J3, J4, J5 | Each row of the section 3 form table against an Oracle Free container; a result far larger than one batch streams in bounded memory |
| J7 `facade-request-tag` | The DuckDB runtime runs a request that reads a facade source in an explicit transaction, sends the tag through `postgres_execute`, and registers it with the request's audit context, deadline and cancel | `provisa/federation/duckdb_runtime.py`, `provisa/federation/facade_tags.py` (new) | J3 | Two concurrent requests reading one Oracle table: each facade statement is audited under its own request; a cancel and a deadline each stop the Oracle statement |
| J8 `duckdb-facade-connector` | The DuckDB connector for each type section 8 admits: `ATTACH` with the facade's address, the secret and the source id; pool size; registered before `complete_reach()` | `provisa/federation/connector_facade.py` (new), its tests | J3, J6, J7 | The REQ-2498 scenario: an Oracle table joined to Parquet, marked live, read through the facade with the filter run on Oracle, the answer equal to the replica's with row rules and masks |
| J9 `facade-oracleexec-chunks` | The facade reads `oracleexec`'s TTC chunks through its chunk input in `rust/pgwire` | `rust/pgwire`, `provisa/pgwire/facade_server.py` | `oracle-rust-driver`, `kept-path-streams`, J6 | J6's tests unchanged, byte for byte, on the Rust driver |
| J10 `facade-writes` | `COPY ... FROM STDIN (FORMAT BINARY)` inserts through the driver's `load`; a per-transaction map from Oracle `ROWID` to the ctid the scan hands DuckDB; the update temp table held by the facade; `UPDATE` and `DELETE` by that map; one source connection per write transaction | `provisa/pgwire/facade_server.py`, `provisa/pgwire/facade_writes.py` (new) | J6, J7 | DuckDB `INSERT`, `UPDATE` and `DELETE` on an Oracle table give the rows a direct write gives; a `ROLLBACK` leaves Oracle unchanged |
| J11 `facade-postgres-engine` | Design, then build: the PostgreSQL engine's reach to the facade across workers, the secret in its user mapping, `application_name` `%p` tags, postgres_fdw's cursors, `IMPORT FOREIGN SCHEMA`, `ANALYZE` and `EXPLAIN` | `docs/arch/pg-facade.md`, then its own files | J6, J7 | The REQ-2498 scenario on the PostgreSQL engine, for a type with no fdw |
| J12 `facade-page-ranges` | `relpages` from `ALL_TABLES.BLOCKS`, and ctid page ranges answered by `DBMS_ROWID.ROWID_BLOCK_NUMBER` ranges, so DuckDB plans with Oracle's size and scans in parallel | `provisa/pgwire/facade_catalog.py`, `provisa/pgwire/facade_server.py` | J6 | A large table scanned in ranges equals one scan; DuckDB puts it on a join's probe side |

J1 through J5 are independent and can run at once. J6 waits for J2 to J5, and J8 is the
acceptance job.
