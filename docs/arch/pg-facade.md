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
| Scan of a table whose `relpages` is 0 (never analyzed, autovacuum off) | No ctid predicate either: `COPY (SELECT "id", "v" FROM "public"."fresh" ) TO STDOUT ...` |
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
| `id <> 2` | `"id" != 2` |
| `code = 'ab'` on a string column | `"code" = 'ab' COLLATE "C"`: every string comparison carries the collation |
| `note <> ''`, `note > ''`, `note = ''` | `"note" != '' COLLATE "C"`, `"note" > '' COLLATE "C"`, `"note" = '' COLLATE "C"` |
| `note IS NOT NULL` | `"note" IS NOT NULL` |
| `id BETWEEN 1 AND 2` | `("id" >= 1 AND "id" <= 2)` |
| `id IN (1, 3)` | `"id" IN (1, 3)` |
| `name LIKE 'a%'` | `("name" >= 'a' COLLATE "C" AND "name" < 'b' COLLATE "C")` |
| `name < 'b'` | `"name" < 'b' COLLATE "C"` |
| `born IS NULL` | `"born" IS NULL` |
| `born >= DATE '2024-01-15'` | `"born" >= '2024-01-15'`, an untyped literal |
| `amount > 2 OR note = 'y'`, `lower(name) = 'a'`, `ORDER BY id DESC LIMIT 1` | Nothing: DuckDB evaluates them after the scan |
| A join of a local two-row table to `big` on `id` | Nothing: the scan of `big` carries no join filter |

DuckDB sends every statement as a simple `Query`; the log shows only `statement:` lines from it.
An unsized `numeric` column reads back in DuckDB as `DOUBLE`, and the value
12345678901234567890123 came back as `1.2345678901234568e+22`.

Every statement of a scan ran on one connection (one backend pid), the ctid ranges of a large table
included. Inside an explicit DuckDB transaction, `CALL postgres_execute('pg', 'SET application_name
= ''req-42''')` ran on that same connection after its `BEGIN`, and every COPY of the transaction
carried `req-42`, a self-join's two scans among them. The `DISCARD ALL` that ended the transaction's
use of the connection reset it to `DuckDB`. With two attached databases in one DuckDB transaction,
each tagged by its own `postgres_execute`, each ran its `BEGIN`, its `SET` and its scan on its own
connection, and a join of the two read both under the tag. A write to a local DuckDB table in the
same transaction was accepted. The same held with both attaches `READ_ONLY`, where the `BEGIN`
reads `REPEATABLE READ READ ONLY`. Section 6 builds the audit on this.

Two things were not captured. A `con.interrupt()` during a scan arrived after the scan had
finished, so whether DuckDB sends libpq's CancelRequest is open (J1 captures it on a slow scan).
DuckDB's catalog also never asked for `pg_export_snapshot()`, in any phase.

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

`relpages` is 0 for every table, so DuckDB sends no ctid predicate at all (captured on the
zero-page table in section 2). The REQ-883 attach test (`tests/integration/test_duckdb_attach_pgwire.py`)
already holds Provisa's pgwire catalog to `relpages` 0. The cost is DuckDB's cardinality estimate, which reads `relpages`: an Oracle table looks
empty to the optimizer and may be put on a join's build side. A later job (J16) reports Oracle's
`ALL_TABLES.BLOCKS` and answers page ranges.

### A scan

`COPY (SELECT ... ) TO STDOUT (FORMAT "binary")` is the statement nearly every read becomes.

1. A statement naming `ctid` anywhere is refused by name. With `relpages` 0 DuckDB names it only
   to address rows for `UPDATE` and `DELETE`, which J12 serves.
2. Comparisons are rewritten into the forms the table below gives, so Oracle answers what the
   replica answers.
3. Untyped literals compared with a column take the column's catalog type before transpiling.
   On an Oracle `DATE` (a timestamp in the catalog), `"born" >= '2024-01-15'` becomes
   `"BORN" >= TIMESTAMP '2024-01-15 00:00:00'`, an ANSI literal. Today `transpile` writes a cast
   as `CAST('2024-01-15' AS TIMESTAMP)`, which Oracle reads through the session's
   `NLS_TIMESTAMP_FORMAT`, so the facade writes the literal form itself.
   `transpile_bound(..., column_types=...)` already takes the registered types.
4. The rest is the source's dialect through `transpile_bound`, with the driver's bind style.
5. The driver streams the answer and the facade writes CopyData per chunk (section 5).

The string rows below assume binary comparison. The Oracle pool shares its connections with DIRECT
reads, so the driver sets `ALTER SESSION SET NLS_COMP = BINARY NLS_SORT = BINARY` when the pool
creates a connection (J5). Those are the values Oracle ships with. A DBA can change a database's
defaults, so they are set rather than assumed, and a connection that refuses them is discarded with
its error. The facade reads the database character set (`NLS_CHARACTERSET`) once per source.

Each pushed form, for Oracle:

| Form | Oracle | Why it is exact |
|---|---|---|
| `=`, `!=`, `<`, `>=`, `IN`, `IS NULL`, `IS NOT NULL`, `AND` on numbers and instants | The same operators | Same semantics |
| `x COLLATE "C"` on a `VARCHAR2` column, database character set AL32UTF8 | The comparison without the collation (`transpile` drops it today) | Under `NLS_COMP=BINARY`, AL32UTF8 bytes order by code point, which is what `"C"` gives on UTF-8 |
| `x COLLATE "C"` on an `NVARCHAR2` column, database character set AL32UTF8 | `TO_CHAR(x)` compared | AL16UTF16 code units put supplementary characters below U+E000..U+FFFF; converted to AL32UTF8 the order is code point order again |
| `<`, `<=`, `>`, `>=` on a character column of a database in any other character set | Refused by name | Its binary order is not code point order. Equality and `IS NULL` still run |
| `x = 'ab'` on a `CHAR`/`NCHAR` column | `CAST(x AS VARCHAR2(n)) = 'ab'` (`NVARCHAR2` for `NCHAR`) | Oracle compares `CHAR` with a literal blank-padded, so `'ab   '` would equal `'ab'`. The replica lands `CHAR` as `text` with its trailing blanks, where it does not. The cast gives nonpadded comparison |
| `x = ''`, `x < ''`, `x <= ''`, `'' IN (...)` | `1 = 0`, or `''` dropped from the list | Oracle stores `''` as NULL, and so does the replica. No stored value equals or sorts below `''` |
| `x != ''`, `x > ''`, `x >= ''` | `x IS NOT NULL` | On the replica every non-null value passes. On Oracle `x != ''` compares with NULL and passes nothing |
| An Oracle `DATE` | The catalog types it `timestamp`, so DuckDB never compares it as a date alone | `DATE` carries a time of day |
| `NUMBER` with no precision | The catalog gives the replica's landed type, with its precision and scale written in `atttypmod` | DuckDB reads a typmod of -1 as `DOUBLE` (section 2), which loses digits the replica keeps |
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

DuckDB sends only simple queries. postgres_fdw prepares its cursors and its `INSERT`
(`pgsql_fdw_prep_1`) over the extended protocol. For those, Parse keeps the statement's tree with
its `$n`, and Bind's values go to `transpile_bound` as the driver's parameters. Describe answers
from the facade catalog; `DEALLOCATE` drops the statement. The facade never writes a bound value
into the statement's text.

## 4. Where it listens

| Engine | Address | Port | Who reaches it |
|---|---|---|---|
| DuckDB (in process) | `127.0.0.1` | Ephemeral, picked when the worker starts its engine | The worker's own DuckDB |
| PostgreSQL | `PROVISA_PGWIRE_BIND_HOST` (the address only the engine reaches, as the Calcite pgwire servers use) | Ephemeral, per worker | The engine, at `PROVISA_PGWIRE_ENGINE_HOST`, through that worker's own foreign server |

Each worker process runs its own listener and its own secret. The facade's server class does not set
`SO_REUSEPORT`. `ProvisaServer.server_bind` sets it so workers share the public port (REQ-1900),
and a shared facade port would hand worker A's engine to worker B, whose secret differs.

The secret is `secrets.token_urlsafe(32)`, made when Provisa starts the engine and held only in the
worker's memory. On DuckDB it goes into the `ATTACH` as the DSN's password, by the same `libpq_dsn`
the PostgreSQL connector uses, and nowhere else: no setting, log line, file or trace. Only Provisa
runs SQL on the engine, so no client can read it from `duckdb_databases()`. The facade asks for a
cleartext password (the listener is on loopback) and compares it with `hmac.compare_digest`. A
wrong password is refused at startup, and so is any user other than the engine's.

The facade does not depend on `server.pgwire_port`. A deployment with the client pgwire surface off
still has the facade. `security.mode=high` stops the client pgwire surface because that transport
has no client-side decrypt handshake (REQ-693). The facade is not a client transport. It carries
what a native attach would carry, between two parts of one deployment that only the engine reaches,
so the recommendation is that high security leaves it on. The maintainer confirms this.

**The PostgreSQL engine (recommended).** That engine is one process, often in a container, shared
by every worker. Each worker gets its own foreign server, user mapping and schema per facade source:
`_facade_<source>_<worker>` points at that worker's listener, its user mapping holds that worker's
secret, and its foreign tables sit in that worker's schema. The worker's engine statements name its
own schema, which the worker writes when it builds the engine statement, as each DuckDB worker reads
its own attach today. A worker writes its objects when it starts its engine, replaces the user
mapping when its secret changes, and drops them when it stops. At boot, objects of workers no longer
running are dropped. The secret then sits in the engine's catalog as well as the worker's memory;
`pg_user_mappings` shows a mapping's options only to its owner and superusers, and the engine is
Provisa's own. The PostgreSQL engine already reaches Oracle, SQL Server and MySQL through
`oracle_fdw`, `tds_fdw` and `mysql_fdw` (`connector_duckdb.py`), so its facade is built after
DuckDB's, in J13 to J15.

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
| Encoding a batch | `copy_binary._rows_to_copy_binary` in Python, which writes `numeric`, dates and timestamps as UTF-8 text | A Rust COPY binary writer over an Arrow batch, each cell written by `pgtypes::convert`, the writer DataRow uses (J6) |
| COPY out | `copy_handler._exec_direct_plan` holds every message, then sends them | Header, then one CopyData per batch, sent before the next batch is fetched, then the trailer |
| Rust driver (`oracleexec`, once built) | `kept.rs` reads one whole libpq `RawResult` | One chunk input per source wire format: Oracle's TTC cells read into `pgtypes::convert` with no Python (J17, after `kept-path-streams` and `oracle-rust-driver`) |

At any moment the facade holds one fetched batch and its encoded bytes. A slow engine blocks the
facade's socket write, and that holds the next fetch. A stream closed early (a cancel, or the
request's deadline) cancels the Oracle statement and discards the connection, as
`PooledCursorStream._release` does today.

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
exact answer. When an engine statement reads a facade source, the DuckDB runtime runs it in an
explicit transaction and first sends, for each facade source it reads,
`CALL postgres_execute('<alias>', 'SET application_name = ''<tag>''')`. The tag is a random id
registered in the worker's tag registry (`provisa/executor/request_tags.py`, new), mapped to the
request's audit context, its deadline and its cancel. Every scan of the transaction then runs on
that connection with that tag. The `DISCARD ALL` that returns the connection to the pool clears it.
Two facade sources in one statement each get their own tagged connection (captured, section 2).

The rule covers every engine statement, whoever runs it. A client's query, an MV refresh, a landing
read and a probe all go through the runtime's one execute path, so each registers a tag. A streamed
result keeps its transaction open until it is drained or closed, and the tag lives as long.

The facade reads the tag from each `SET application_name`. A data statement on a connection with no
registered tag is refused by name. A statement is never attributed by guess. Each statement the
facade runs is written to the audit under that request, with the source, the transpiled statement,
the row count and the outcome; the request's own row lists them.

A per-request `ATTACH` would also give an exact answer. It costs a connection, a version query and a
catalog load per request, and the runtime's views over `_src_<id>` would have to be built per
request too. The tag costs one statement per facade source per request.

On a PostgreSQL engine, `postgres_fdw.application_name = 'provisa-%p'` gives the engine backend's
pid at the facade's startup, and the request registers the pid of the engine session it runs on.

## 7. Transactions, snapshots, cancel, deadline and pools

DuckDB opens `REPEATABLE READ` around its scans and expects them to read one snapshot. So the facade
leases one source connection per engine transaction, at its first data statement, and opens
`SET TRANSACTION READ ONLY` on it, which gives Oracle's transaction-level read consistency. A
self-join's two scans then read the same snapshot, as they would from the replica. DuckDB runs the
scans of a transaction one at a time on its connection (the patched lock in
`packaging/duckdb-ext/postgres_scanner/patches/`), so one source connection is enough. `COMMIT` or
`ROLLBACK` ends the source transaction and returns the connection to the pool.

A write (J11, J12) holds the same connection as a read-write transaction and sends the engine's
`COMMIT` or `ROLLBACK` to the source. The Python drivers commit per statement today
(`finish=conn.commit`), so the facade runs the driver with autocommit off for its transaction.

The facade's thread has no request context of its own. It takes the deadline and the cancel from
the request its tag names. When Provisa cancels a request, or its deadline passes, the registry
closes the facade's driver stream, which cancels the source's statement. A libpq CancelRequest
naming the facade connection's backend key does the same, if DuckDB sends one (J1 finds out).

Reads go through the source's own driver pool, sized by `pool_max` and the live cap
`max_live_concurrency` (REQ-1909). DuckDB's pool for the attach is sized by `pg_pool_size`, as a
PostgreSQL source's is.

## 8. Which sources it serves

On each engine, the facade serves a SQL source type that has a direct driver
(`available_drivers()`) and a SQLGlot dialect `transpile` writes, and for which the engine has no
native attach. Where does it register? Before `complete_reach()`, which adds a land connector only
where an engine has none for a type. An attach always wins, so the type stops landing.

| Engine | Served by the facade | Attached natively |
|---|---|---|
| DuckDB | Oracle first; then the other driver types the rule admits, each confirmed by J1's capture and J7's form table for its dialect | PostgreSQL, SQLite, DuckDB, SQL Server and Fabric (`mssql`), Snowflake, BigQuery, the Calcite pgwire servers |
| PostgreSQL | Types with no fdw the rule admits (J13 to J15) | Oracle (`oracle_fdw`), SQL Server (`tds_fdw`, read only), MySQL (`mysql_fdw`) |

MySQL and MariaDB are an open question. DuckDB has a `mysql` extension, and the requirements name it
as a native attach, but Provisa has no DuckDB connector for it today, so these types land. The
recommendation is a native connector over that extension, as the brief keeps the facade to sources
with no native attach; it is listed for the lead as its own job.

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
| Any statement naming `ctid` | `0A000`: until J12 serves update and delete; page ranges until J16 |
| An ordering comparison on a character column of a database not in AL32UTF8 | `0A000` naming the column and the character set |
| `pg_export_snapshot()`, `SET TRANSACTION SNAPSHOT` | `0A000`. DuckDB did not send them in any captured phase |
| A function, operator or type `transpile` cannot write for the source | `0A000` with `transpile`'s own message |
| Any statement outside sections 2 and 3 (DDL other than DuckDB's update temp table, `LISTEN`, `COPY` to a file) | `0A000` naming the statement |

## 10. Jobs

Each row is one bounded change on its own branch from `main`, in an order that works: no job uses a
file a later job owns.

| Id | Change | Owns | Depends on | Proved by |
|---|---|---|---|---|
| J1 `facade-capture-test` | The section 2 capture as a test: a scratch PostgreSQL with `log_statement=all`, DuckDB and postgres_fdw driven through every row of section 2, the statements compared with a recorded list; plus an interrupt during a slow scan, to record whether DuckDB sends a CancelRequest. It fails when an upgrade changes what the facade must answer | `tests/integration/test_pg_clients_send.py` (new) | none | Itself, in a targeted CI run |
| J2 `governed-sql-entry` | `run_governed_sql(source, statement, request)` and the tag registry: transpile for the one source, run through its driver, return the stream, audit each statement under the request the tag names | `provisa/executor/governed_sql.py`, `provisa/executor/request_tags.py` (new), their tests | none | Unit tests: a statement is transpiled once and run on the source's driver; its audit row names the request; an unregistered tag is refused |
| J3 `facade-listener` | `FacadeHandler` and its listener: per-worker loopback port without `SO_REUSEPORT`, the secret, database name to source, the transaction verbs, `SELECT 1`, `DISCARD ALL`, the tag read from `SET application_name`, every refusal of section 9 | `provisa/pgwire/facade_server.py` (new), its tests | J2 | A libpq client: a wrong password, a wrong database and an untagged COPY are each refused by name; a tag is cleared by `DISCARD ALL` |
| J4 `facade-catalog` | The facade catalog: the source's physical tables in stored case, the replica's landed types with explicit `atttypmod`, `relpages` 0, keys; DuckDB's five catalog statements and postgres_fdw's import query answered from it | `provisa/pgwire/facade_catalog.py` (new), its tests | J3 | DuckDB `ATTACH`es a facade over a fake source: `information_schema` lists its tables with the replica's types; an unsized `NUMBER` reads as the replica's decimal |
| J5 `oracle-arrow-stream` | `OracleDriver.open_stream` returns a `PooledArrowCursorStream`; the pool sets `NLS_COMP` and `NLS_SORT` to `BINARY` on each connection it creates | `provisa/executor/drivers/oracle.py`, its tests | none | The stream's batches equal `execute`'s rows; memory over a result many batches long stays at one batch; a new connection reports both settings `BINARY` |
| J6 `copy-binary-rust` | A COPY binary writer for an Arrow batch in `rust/pgwire`, each cell through `pgtypes::convert`, exposed in `provisa._encoders.pgwire` | `rust/pgwire`, `tests/unit/pgwire_encoder` | none | Byte-for-byte against PostgreSQL 17's `COPY ... TO STDOUT (FORMAT binary)` for every type `pgtypes` writes, numeric, dates and timestamps included |
| J7 `facade-oracle-forms` | The section 3 rewrites as tree steps: typed literals, the empty-string, `CHAR`, `NVARCHAR2` and character-set rows | `provisa/pgwire/facade_forms.py` (new), its tests | none | Each row of the form table: its Oracle text, and against an Oracle Free container the rows the replica gives |
| J8 `facade-copy-out` | The scan path: `run_governed_sql` over J7's tree, one read-only source transaction per engine transaction, CopyData per batch through J6 | `provisa/pgwire/facade_server.py` | J3, J4, J5, J6, J7 | A self-join reads one snapshot; a result far larger than one batch streams in bounded memory |
| J9 `facade-request-tag` | The DuckDB runtime runs every engine statement that reads a facade source in an explicit transaction, sends the tag through `postgres_execute` per facade source, registers it, and holds the transaction until a stream drains | `provisa/federation/duckdb_runtime.py` | J2 | Two concurrent requests reading one Oracle table: each facade statement is audited under its own request; a cancel and a deadline each stop the Oracle statement; an MV refresh is audited too |
| J10 `duckdb-facade-connector` | The DuckDB connector for each type section 8 admits: `ATTACH ... (TYPE postgres, READ_ONLY)` with the facade's address, the secret and the source id; `Mechanism.ATTACH_R`; pool size; registered before `complete_reach()` | `provisa/federation/connector_facade.py` (new), its tests | J8, J9 | The REQ-2498 scenario: an Oracle table joined to Parquet, marked live, read through the facade with the filter run on Oracle, the answer equal to the replica's with row rules and masks |
| J11 `facade-insert` | `COPY ... FROM STDIN (FORMAT BINARY)` inserts through the driver's `load`, in the engine's read-write transaction | `provisa/pgwire/facade_writes.py` (new), `provisa/pgwire/facade_server.py` | J10 | A DuckDB `INSERT` gives the rows a direct insert gives; `ROLLBACK` leaves Oracle unchanged |
| J12 `facade-update-delete` | A per-transaction map from Oracle `ROWID` to the ctid the scan hands DuckDB; the update temp table held by the facade; `UPDATE` and `DELETE` by that map; the connector moves to `ATTACH_RW` | `provisa/pgwire/facade_writes.py`, `provisa/federation/connector_facade.py` | J11 | DuckDB `UPDATE` and `DELETE` give the rows direct writes give; `ROLLBACK` leaves Oracle unchanged |
| J13 `facade-pg-engine-reach` | Section 4's per-worker foreign server, user mapping and schema on the PostgreSQL engine; the listener on the bind host | `provisa/federation/connector_facade.py`, `provisa/pgwire/facade_server.py` | J10 | Two workers each read through their own server; a stopped worker's objects are dropped at boot |
| J14 `facade-fdw-cursors` | postgres_fdw's path: its five `SET`s, `DECLARE`/`FETCH`/`CLOSE` in text, prepared `INSERT`, `ANALYZE`, `EXPLAIN` | `provisa/pgwire/facade_server.py` | J13 | Each postgres_fdw row of section 2 answered over the facade |
| J15 `facade-fdw-tags` | `postgres_fdw.application_name = 'provisa-%p'` and the request's registration of its engine pid | `provisa/federation/connector_facade.py`, the PostgreSQL runtime | J13, J2 | Two concurrent requests on the PostgreSQL engine audited under their own requests |
| J16 `facade-page-ranges` | `relpages` from `ALL_TABLES.BLOCKS`, and ctid page ranges answered by `DBMS_ROWID.ROWID_BLOCK_NUMBER` ranges, so DuckDB plans with Oracle's size and scans in parallel | `provisa/pgwire/facade_catalog.py`, `provisa/pgwire/facade_server.py` | J8 | A large table scanned in ranges equals one scan; DuckDB puts it on a join's probe side |
| J17 `oracleexec-chunks` | The facade reads `oracleexec`'s TTC chunks through its chunk input in `rust/pgwire` | `rust/pgwire`, `provisa/pgwire/facade_server.py` | `oracle-rust-driver`, `kept-path-streams`, J8 | J8's tests unchanged, byte for byte, on the Rust driver |

J1, J2, J5, J6 and J7 can start at once. J3 waits for J2, and J4 for J3. J8 needs J3 to J7, and J10,
the acceptance job, needs J8 and J9.
