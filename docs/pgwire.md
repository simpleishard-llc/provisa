# Provisa pgwire Server

Provisa exposes a PostgreSQL wire protocol (pgwire) endpoint. Any tool that speaks the PostgreSQL client protocol, such as psycopg2, asyncpg, DBeaver, Tableau or JDBC, can connect and query Provisa data through the same governance pipeline that governs the HTTP API.

Queries go through the full governance stack: RLS enforcement, masking rules, relationship guards, domain-access checks. The pgwire interface is not a bypass.

---

## Connection Details

The server starts when `PROVISA_PGWIRE_PORT` is set to a non-zero integer. It is disabled by default.

```yaml
Host: 0.0.0.0  (all interfaces)
Port: $PROVISA_PGWIRE_PORT
```

**TLS.** Set `PROVISA_PGWIRE_CERT` and `PROVISA_PGWIRE_KEY` to the paths of a PEM certificate and key. When both are present, the server wraps incoming connections in TLS. When absent, TLS is off and the server replies `N` to SSL negotiation requests.

**Reported server version.** Clients see `14.0.provisa`. Tools that gate features on the version number may behave as though connected to PostgreSQL 14.

---

## Authentication

The startup packet carries a username and one secret field, and no scheme to say what the secret is. Provisa decides from the secret itself, so a client needs no configuration beyond `user` and `password`:

| The secret is | Recognized by | Resolves to |
| --------------- | --------------- | ------------- |
| A personal access token | its `provisa_pat_` prefix | the token's owner and role |
| An OIDC / provider bearer token | the configured provider being a token provider | the identity the token asserts |
| A password | anything else | the account in the configured provider (`basic` or `simple`) |

The decision is made once. A credential the chosen validator refuses is not retried against another, so one rejection does not become a second guess.

Trust mode (`provider: none`, or auth middleware inactive) is the exception. The username is used directly as the `role_id` and the secret is ignored. Do not use it over an unencrypted connection.

**SCRAM-SHA-256.** Under `provider: basic` with `auth.scram: true`, the server advertises SASL (authentication code 10) with `SCRAM-SHA-256` and the password is proved rather than sent. `SCRAM-SHA-256-PLUS` is not offered. A user whose verifier has not been written yet (verifiers cannot be derived from bcrypt hashes) is answered with a mock exchange, so the wire does not reveal who has migrated; that user authenticates by cleartext password over TLS until their next password entry writes one. With `auth.scram` off, the server uses PG auth type 3 (cleartext password). MD5 is not supported in either case.

**Client certificates.** Set `PROVISA_MTLS_CLIENT_CA` and the server verifies a client certificate during the handshake, before any credential is checked. With `PROVISA_MTLS_BIND_PRINCIPAL` the certificate's common name must equal the `user` the connection then authenticates as. See [Configuration](configuration.md#mutual-tls).

**Failed attempts are counted.** Five failures in five minutes lock the account for fifteen minutes. The counter is shared with HTTP and Bolt, so a lockout earned on any surface holds on all of them.

**Choosing an org.** On a multi-org deployment, connect to `<org>.<your-domain>` and pgwire reads the org from the hostname in the TLS ClientHello, the same way HTTP reads it from the `Host` header. The hostname requests an org; it does not grant one, and a principal with no membership there is refused. Connecting by IP address requests no org.

---

## What Works

### SELECT

All SELECT statements go through the governance pipeline (`_pipeline.py`). The pipeline:

1. Rewrites semantic SQL to physical SQL (`rewrite_semantic_to_physical`)
2. Applies governance (RLS, masking, domain access)
3. Validates against registered schema
4. Routes to Trino or direct source pool

Multi-statement simple queries are supported. Semicolon-separated statements are split and executed in order.

Parameterized queries (`$1`, `$2`, ...) are supported in both simple-query and extended-query (Bind/Execute) modes. The values stay bound all the way to the engine or source (see [Caveats and Constraints](#caveats-and-constraints)).

`SELECT * FROM fn(args)` and `SELECT fn(args)`, where `fn` names a registered tracked function, are intercepted before the governance pipeline and routed through the single governed executor (`invoke_tracked_function`). The result is a typed row set identical to what every other surface returns for that command. Command assignment (`visible_to`), the `write` right for a mutation and governance rules are enforced inside the executor.

### Cursors (DECLARE / FETCH / MOVE / CLOSE)

Provisa handles textual SQL cursor syntax over the simple-query protocol. Clients that send `DECLARE`/`FETCH`/`MOVE`/`CLOSE` as plain SQL statements get real server-side streaming, with no protocol error and no full result buffered in client memory.

**This is separate from portal-based streaming.** The extended-query protocol (Bind/Execute with a row-limit field) is a different wire mechanism. asyncpg and most modern PostgreSQL drivers use it automatically without any cursor SQL. If your driver already uses portals, you don't need this syntax. `DECLARE CURSOR` is for clients that send cursor SQL literally: psycopg2's named/server-side cursor feature (`conn.cursor(name="...")`), certain BI tools, and some legacy JDBC drivers.

**DECLARE**

```sql
DECLARE c1 CURSOR FOR SELECT id, amount FROM orders WHERE region = 'us-west';
DECLARE c2 SCROLL CURSOR FOR SELECT * FROM events ORDER BY ts;
DECLARE "CaseSensitive" NO SCROLL CURSOR FOR SELECT * FROM large_table;
```

The inner SELECT runs through Provisa's normal governed pipeline, with the same RLS enforcement, masking and domain-access checks as any standalone SELECT. Declaring a cursor doesn't get around governance.

The `SCROLL` keyword controls both what navigation is allowed and how much memory the cursor uses:

| Declaration | Backward navigation | Memory cost |
|---|---|---|
| `DECLARE c CURSOR FOR ...` (default) | Not allowed | Bounded to one FETCH batch |
| `DECLARE c NO SCROLL CURSOR FOR ...` | Not allowed | Bounded to one FETCH batch |
| `DECLARE c SCROLL CURSOR FOR ...` | Allowed | Full result buffered in Python memory |

When neither `SCROLL` nor `NO SCROLL` is written, the default is `NO SCROLL`, matching PostgreSQL's own default. A `NO SCROLL` cursor trims consumed rows from its internal buffer after each forward step, so a `FETCH FORWARD` scan through a large result never holds more than roughly one batch in Python memory at a time. A `SCROLL` cursor retains every row it has ever pulled. That's the cost of supporting `FETCH BACKWARD`, `ABSOLUTE`, `FIRST`, and `LAST`. Before declaring a `SCROLL` cursor against a large result, budget the full result size as Python heap.

Re-declaring a cursor name that is already open closes the previous cursor first. `WITH HOLD` and `WITHOUT HOLD` are accepted in the syntax; see Cursor Lifetime below.

**FETCH and MOVE**

```sql
FETCH 100 FROM c1            -- next 100 rows
FETCH FORWARD 100 FROM c1    -- same
FETCH ALL FROM c1            -- all remaining rows
FETCH BACKWARD 10 FROM c1    -- previous 10 rows (SCROLL cursors only)
FETCH ABSOLUTE 50 FROM c1    -- the row at absolute position 50 (SCROLL cursors only)
FETCH RELATIVE -5 FROM c1    -- 5 positions back (SCROLL cursors only)
FETCH FIRST FROM c1          -- row 1 (SCROLL cursors only)
FETCH LAST FROM c1           -- the final row (SCROLL cursors only)
MOVE 100 FROM c1             -- advance position without returning rows
```

`FETCH` returns rows and sends command tag `FETCH <n>`, where `n` is the actual count returned, which may be less than requested when the cursor reaches the end. `MOVE` advances the position without returning rows and sends `MOVE <n>`.

`FROM` and `IN` are interchangeable as the cursor name introducer. Unquoted cursor names are case-folded to lowercase; quoted names (`"CaseSensitive"`) preserve case.

Backward navigation (`BACKWARD`, `ABSOLUTE`, `FIRST`, `LAST`, negative `RELATIVE`) against a `NO SCROLL` cursor returns SQLSTATE 55000 (`object_not_in_prerequisite_state`), matching real PostgreSQL's own rejection. A FETCH or MOVE naming a cursor that was never declared returns SQLSTATE 34000 (`invalid_cursor_name`).

**CLOSE**

```sql
CLOSE c1;    -- release one cursor and free its result stream
CLOSE ALL;   -- release every open cursor on this connection
```

`CLOSE` releases the underlying result stream and removes the cursor from the session. Disconnecting without issuing `CLOSE` is safe: `ProvisaSession.close()` releases all still-open cursors automatically on disconnect.

**Cursor lifetime.** Provisa's pgwire server has no transaction state machine (`ProvisaSession.in_transaction()` is hardcoded to `False`). So every cursor behaves as if declared `WITH HOLD`: it lives for the connection, and `COMMIT` doesn't end it. The `WITH HOLD` and `WITHOUT HOLD` keywords are accepted and ignored, since there's no per-transaction cursor lifecycle to enforce.

### Definitions (CREATE, ALTER, DROP)

Three things are defined by a statement through pgwire: a table, with `CREATE TABLE … AS SELECT` (see [Tables made from a query](#tables-made-from-a-query)); a session's own temporary table (see [Temporary tables](#temporary-tables)); and a property graph, with `CREATE PROPERTY GRAPH` and `DROP PROPERTY GRAPH`. Any other statement that creates, alters or drops an object (`CREATE TABLE` with a column list, `CREATE VIEW`, `ALTER`, `DROP`, an index, a sequence or a schema) is refused with SQLSTATE 0A000, whatever the role holds. A table or view is a model object: create it in the model (admin pages, admin API or config), or create it in the data source and admit it into the model. `TRUNCATE` is a data write (see [Data writes](#data-writes-insert-update-delete-merge-copy-from-stdin)) and defines nothing.

The refusal is made once, in the pipeline every SQL surface passes through, so SQL over HTTP, Flight and MCP refuse the same statements with the same message. MCP refuses `CREATE TABLE … AS SELECT` too.

### Tables made from a query

`CREATE TABLE domain.table AS SELECT …` creates a table in a source, fills it with the query's rows and registers it in the model, so it can be queried by name at once. SQL over HTTP, pgwire and Flight SQL take it alike.

```sql
CREATE TABLE sales.sightings AS
SELECT o.id, o.region, b.name AS bird
FROM sales.orders o JOIN zoo.birds b ON b.order_id = o.id;
```

- **Rows.** The query may read any number of sources. It is governed as any read of the person's, so the table holds only what they may read, with their row rules and masks applied. A query whose rows a row limit cuts is refused.
- **Rights.** The role needs `table_registration` in the domain and `write`. Both are asked before the query runs.
- **Who sees it.** The table is governed as one registered by hand with no grants named: the role that made it and the organization's default read roles see its columns. The row rules and masks of the tables it was read from do not follow it. Add its own if it needs them.
- **Where.** In the source the domain's tables sit in. If the domain has tables in several sources that can take it, name one: `"sales-pg".sales.sightings`. The source must be PostgreSQL, CockroachDB, YugabyteDB, Greenplum, MySQL, MariaDB, TiDB or SQL Server. Any other is refused by name.
- **Columns.** Each takes the source's own type for the query's column. MySQL, MariaDB and TiDB have no boolean or UUID, so a boolean is kept there as 0 or 1 and a UUID as text. A column of a type the source cannot hold, such as an interval there or in SQL Server, is refused by name: `CAST` it in the query.
- **Failure.** If a step fails, no table and no registration is left.
- **Approval and audit.** An [approval hook](security.md#abac-approval-hook) is asked for it as a `mutation`. Its audit record holds the whole statement, names the new table as written, and says how the statement ended once the table is registered.
- **Environments.** In an environment other than production, it needs Direct mutation handling and a source bound to a connection of the environment's own.

`OR REPLACE`, `IF NOT EXISTS`, `UNLOGGED`, a column list, storage options and `WITH [NO] DATA` are refused. The command tag is `CREATE TABLE`.

### Temporary tables

A session may create, write, read and drop temporary tables of its own:

```sql
CREATE TEMP TABLE busy AS SELECT customer_id, COUNT(*) AS n FROM sales.orders GROUP BY customer_id;
INSERT INTO busy VALUES (0, 0);
UPDATE busy SET n = n + 1 WHERE customer_id = 0;
DELETE FROM busy WHERE n < 5;
SELECT c.name, b.n FROM sales.customers c JOIN busy b ON b.customer_id = c.id;
DROP TABLE busy;
```

- **Create** with `CREATE TEMP TABLE name (column type, ...)` or `CREATE TEMP TABLE name AS SELECT ...`. The name takes no schema. A `SELECT` it is created from is a read like any other, so the role's row rules, masks, fakes and row limit apply to the rows it takes.
- **Column types** are `smallint`, `integer`, `bigint`, `real`, `double precision`, `boolean`, `date`, `timestamp`, `text`, `varchar` and `DECIMAL(precision, scale)`. A decimal keeps its precision and scale. Any other type is refused, naming the column and the type, because a value is never stored as another type than its own. A column created from a `SELECT` takes the type of its values; one with no value to tell a type by is refused, so `CAST` it in the `SELECT`.
- **Row limit.** The rows a `CREATE ... AS SELECT` or an `INSERT ... SELECT` takes are read as the role reads anything, so the role's row limit applies. A temporary table filled from a read that the limit cut short carries the same statement warning any cut read does (`statement.rows_cut`), naming the limit.
- **Write** with `INSERT ... VALUES`, `INSERT ... SELECT`, `UPDATE` and `DELETE`, without `RETURNING` and without `FROM`. A write into a temporary table is not a mutation. It reaches no source and none of the environment's data, so it works whatever the environment's mutation handling and needs no write right.
- **Read** it by its name, alone or joined to tables of the model. The engine computes the read.
- **Lifetime.** A temporary table is not a model object, no other session sees it, and it ends with the session. On pgwire a session is the connection. On a surface with no connection of its own (SQL over HTTP, Flight, MCP) a session is one request, so a temporary table lives for the statements sent together in that request.
- **Storage.** The rows are held in a schema of the session's own in the engine's store and dropped when the session ends. An `INSERT`, `UPDATE` or `DELETE` rewrites the whole table through the engine, so a temporary table suits scratch data. Avoid one for a large table written row by row. A process that stops without ending its sessions leaves their schemas in the store; they are removed when the environment is retired.

The same statements work on every SQL surface, because they are handled in the pipeline all of them share.

### Data writes (INSERT, UPDATE, DELETE, MERGE, COPY FROM STDIN)

Rows of an existing registered table are written through pgwire as on every other SQL surface, through the one write admission (`provisa/compiler/write_admission.py`):

1. **The right.** The role holds `write`.
2. **The grant.** The role holds a write restriction on the table for the operation: an `INSERT` needs an `insert` grant, an `UPDATE` an `update` grant, a `DELETE` a `delete` grant. A `MERGE` needs an `insert` and an `update` grant over every row, and an `INSERT ... ON CONFLICT DO UPDATE` an `update` grant over every row.
3. **The columns.** Every column the statement writes is one the grant names. A column the grant presets is the grant's to set: the statement may not supply it, and the grant's value (a session variable, a literal or the time of the write) is added.
4. **The rows it may touch.** The grant's `rows` predicate is added to the `WHERE` of an `UPDATE` or `DELETE`. A grant that states none takes the role's row filter, the same predicate its reads carry.
5. **The rows it leaves behind.** An `INSERT`'s rows, and the new values of an `UPDATE` that sets a column the grant's `check` reads, are checked against the `check` before anything is sent to the source. A grant that states no `check` takes the role's row filter.

`TRUNCATE` is a data write too, run as itself and never rewritten to a `DELETE`. It needs the `write` right, a `delete` grant over every row of the table, and a source that takes deletes. It empties one table at a time, and a role whose grant limits the rows (a `rows` predicate, or the role's row filter where the grant states none) is refused it, since a `TRUNCATE` cannot apply the predicate: use `DELETE`, which does.

Whatever cannot be decided is refused rather than admitted on doubt (an `INSERT … SELECT`, a value that is neither a literal nor a bound parameter, a filter that reads a column the statement does not supply).

### lastval() and sequence functions

`lastval()` answers the last identity or serial value an `INSERT` of **this pgwire session** made its source generate. Provisa answers it, not the source: a source connection is pooled, so the source's own `lastval` would belong to whichever session used that connection last. Before any such insert in the session, `lastval()` raises PostgreSQL's own error, SQLSTATE 55000 `lastval is not yet defined in this session`. The value outlives a `ROLLBACK`, as PostgreSQL's does.

The generated columns are read from the source's own catalog when the insert runs: on PostgreSQL an identity column, a serial column (`pg_get_serial_sequence`) or one whose default calls `nextval`; on MySQL a column marked `AUTO_INCREMENT`. The insert is then written to report the value, and the client's rows and command tag are unchanged by it:

| Source kind | How the value is reported | Which value |
| --- | --- | --- |
| PostgreSQL (and CockroachDB, YugabyteDB, Greenplum: the PostgreSQL driver) | `RETURNING` of the generated columns is added after the client's own `RETURNING`, and stripped from the rows sent back | The last row's last generated column, as PostgreSQL's `lastval()` |
| MySQL (and MariaDB, TiDB, SingleStore: the MySQL driver) | `LAST_INSERT_ID()` read on the write's own connection, set to 0 just before it so a value left by another statement is never read | MySQL's own: for an insert of several rows, the **first** row's value |
| Any other source, and a source written through its own pgwire server | None | `lastval()` stays undefined after its inserts (55000) |

A row that gives the generated column its own value generates none, and the session keeps the value it had. On PostgreSQL an `INSERT … ON CONFLICT` is not rewritten: the source draws a value for a row it then skips or updates, which nothing it returns shows, so the session keeps the value it had.

`nextval`, `currval` and `setval` are refused on every source (Provisa does not model a source's sequences).

### COPY

`COPY ... TO STDOUT` and `COPY ... FROM STDIN` are both supported.

**COPY TO STDOUT.** Exports query results in PG COPY wire format. Two forms work:

```sql
-- Table reference
COPY my_table TO STDOUT WITH (FORMAT csv)

-- Arbitrary query
COPY (SELECT col1, col2 FROM my_table WHERE ...) TO STDOUT WITH (FORMAT text)
```

Supported formats: `text` (tab-delimited, default), `csv` and `binary`, PostgreSQL's binary COPY format, which DuckDB's postgres extension reads with.

**COPY FROM STDIN** is a data write into an existing registered table. It is admitted by the same write admission as an `INSERT` of the same rows, with the added condition that the `insert` grant has no presets (see [Data writes](#data-writes-insert-update-delete-merge-copy-from-stdin)). It reads `text` (default) and `csv`. Any other format is refused with SQLSTATE 0A000, naming it, before any data is sent.

The rows are written in bulk, never one statement per row:

| Source | How the rows are written | When the load fails |
| --- | --- | --- |
| PostgreSQL, CockroachDB, YugabyteDB, Greenplum | The source's own `COPY`, in one transaction. A view, a foreign table, a table with rules or row-level security, and a `GENERATED ALWAYS` identity column take `INSERT` statements of many rows instead, because a `COPY` into them differs from an `INSERT`. So does every table of a server older than PostgreSQL 10 (Greenplum 6) | No row is left |
| MySQL, MariaDB, TiDB, SingleStore | `INSERT` statements of many rows, in one transaction | No row is left. A table whose storage engine has no transactions (MyISAM) may keep rows, and the error says so |
| SQL Server, Azure Synapse, Microsoft Fabric, Oracle, Redshift, SAP HANA, Snowflake, BigQuery, Exasol, DuckDB, SQLite | Batches of many rows, in one transaction | No row is left |
| A JDBC source with a `jdbc:` URL | JDBC batches, in one transaction where the driver reports that the database has them | No row is left where the database has transactions, else rows may remain |
| Salesforce, SharePoint and every other source written through its own pgwire server; ClickHouse, Databricks, Hive, Athena, Spark, Trino, Qdrant; a JDBC source whose URL names any other database | `INSERT` statements of many rows, each committed as it runs | **Rows may remain** |

Where rows may remain, the error gives the source's own message followed by `rows written before the failure may remain`. Look at what the table holds before sending the load again, or the rows it kept are written twice.

### Transactions and Session Commands

SET, BEGIN, COMMIT, ROLLBACK, SAVEPOINT, RELEASE, DISCARD, RESET and DEALLOCATE are intercepted and answered with an empty success. The server keeps no transaction state, so there's no transaction isolation and no rollback.

---

## Polyfills

A PostgreSQL client expects PostgreSQL's answers, and most of the engines behind pgwire are not PostgreSQL. Where an engine lacks a PostgreSQL feature or holds it differently, Provisa supplies it: a polyfill. Your client sees PostgreSQL's behaviour and writes no engine-specific SQL.

A feature has a read polyfill, a write polyfill, or both.

- **Read polyfill.** How Provisa computes the feature's values and operations on the engine and returns them. `array_length` on DuckDB, for example, runs as DuckDB's own list functions.
- **Write polyfill.** How the feature's values reach the engine: in literals, parameters, predicates, and in `INSERT` and `UPDATE`.

A polyfill can have limitations, each a stated difference from PostgreSQL. A feature Provisa cannot polyfill on an engine is refused, and your client receives the SQLSTATE and message the grid states for it.

The [polyfill pages](conformance/polyfill/index.md) hold the grid, one page per engine. Each lists every feature with a polyfill or a limitation on that engine, with its read polyfill, write polyfill and their limitations. A feature an engine does natively, with no difference, is left out and counted at the top of the page. The pages are generated from the same grid the translator reads, so what they print is what runs.

A predicate an engine pushes down to a source, and a single-source read sent directly, are evaluated by that source with its own semantics. A difference that comes from the source is not a polyfill gap.

---

## Catalog Intercept

Queries against `information_schema` and `pg_catalog` are answered locally without a Trino round-trip. The intercept layer builds an in-memory DuckDB database per request, populated from the role's compilation context.

Intercepted tables:

**information_schema.** `schemata`, `tables`, `columns`, `views`, `table_constraints`, `key_column_usage`, `referential_constraints`

**pg_catalog.** `pg_namespace`, `pg_class`, `pg_attribute`, `pg_type`, `pg_attrdef`, `pg_description`, `pg_index`, `pg_constraint`, `pg_proc`, `pg_roles`, `pg_auth_members`, `pg_database`, `pg_settings`, `pg_tables`, `pg_stat_user_tables`, `pg_statio_user_tables`, `pg_am`, `pg_extension`, `pg_enum`, `pg_stat_activity`

`pg_constraint` is populated with real PK and FK data derived from the domain model's `pk_columns` and `joins`. BI tools that inspect foreign-key relationships (Tableau, DBeaver, etc.) will see the join graph Provisa knows about. A relationship over several columns is one FK row with multi-element `conkey`/`confkey` arrays, in the relationship's column order. Single-column joins between the same two tables become one such row too, when their target columns together form the target's composite primary key.

A junction-backed relationship produces no FK row. It's an edge through an associative table, and `pg_constraint` has no shape for two hops, so the domain model leaves it out of `joins` and the junction table appears as an ordinary table with its own foreign keys to each end. SQL clients reach it by joining that table; Cypher clients traverse it as a single relationship.

`pg_index` is populated with one row per primary-key and UNIQUE constraint (`indrelid` = table oid, `indkey` = ordered key attnums, `indisprimary`/`indisunique` set). Clients that resolve key columns via `pg_index.indkey` rather than `pg_constraint`, DataGrip for example, discover the correct columns through the standard `pg_index` → `pg_attribute` join.

**Functions and their descriptions.** `pg_proc` lists every function PostgreSQL 17 ships in `pg_catalog` and `information_schema`, and `pg_description` holds PostgreSQL's own description of each. A client that browses functions, or asks for one's signature, gets PostgreSQL's answer. `pg_get_function_arguments`, `pg_get_function_identity_arguments`, `pg_get_function_result`, `pg_get_function_arg_default`, `pg_get_function_sqlbody` and `pg_get_functiondef` write a shipped function as PostgreSQL 17 does, and `to_regproc`, `to_regprocedure` and `obj_description` find it:

```sql
SELECT pg_get_function_arguments('pg_catalog.lpad(text,integer,text)'::regprocedure),
       obj_description('pg_catalog.lpad(text,integer,text)'::regprocedure, 'pg_proc');
```

**A source's enum types.** An enum type declared in a PostgreSQL source is a type of the catalog. It is listed in `pg_type` with category `E`, its labels are rows of `pg_enum` in their declared order, and its schema is in `pg_namespace`. A client that resolves a column's type by its oid finds the enum by name. `'mood'::regtype` resolves it, and `enum_in` reads one of its labels as PostgreSQL does. Enums are read from each PostgreSQL source when the model loads:

```sql
SELECT t.typname, e.enumlabel
FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
WHERE t.typcategory = 'E'
ORDER BY t.typname, e.enumsortorder;
```

The following scalar expressions are also intercepted:

- `current_user`, `session_user` → the authenticated `role_id`
- `current_database()` → `"provisa"`
- `current_schema()` → `"public"`
- `version()` → `"PostgreSQL 14.0 on Provisa"`
- `pg_backend_pid()` → `0`
- `current_setting(...)` → returns from a fixed settings table
- `SHOW <setting>` → returns from the same settings table

---

## Binary Parameter Encoding

The extended-query protocol (Bind/Execute) supports binary-encoded parameters. The following type OIDs are decoded from binary:

| OID | PG type | Python type |
| ----- | --------- | ------------- |
| 16 | bool | bool |
| 17 | bytea | bytes |
| 20 | int8 | int |
| 21 | int2 | int |
| 23 | int4 | int |
| 25 | text | str |
| 700 | float4 | float |
| 701 | float8 | float |
| 1043 | varchar | str |
| 1082 | date | datetime.date |
| 1114 | timestamp | datetime.datetime |
| 1184 | timestamptz | datetime.datetime (UTC) |
| 1700 | numeric | decimal.Decimal |
| 2950 | uuid | str |

Any OID not in this table raises `"Unsupported binary parameter type: <oid>"`.

Result columns are also sent in binary when the client requests it, for the same type set plus ARRAY, JSON, INTERVAL, and BIGINT.

---

## Driver Recommendations

**Native Python drivers (psycopg2, asyncpg).** These negotiate the extended-query protocol by default and use binary encoding for most types. Type fidelity is highest here: `NUMERIC` columns arrive as `Decimal`, `TIMESTAMP` as `datetime`, and so on. Use these for Python-based ETL, scripts, or direct integration.

**JDBC (PostgreSQL JDBC driver).** Use this for Java tools: DBeaver, Tableau, Power BI, Metabase, Airflow JDBC operators. JDBC defaults to the simple-query protocol, which avoids binary encoding complications. Connection string:

```yaml
jdbc:postgresql://<host>:<PROVISA_PGWIRE_PORT>/provisa?user=<role_id>&password=<password>
```

Some JDBC-based BI tools send a burst of `information_schema` and `pg_catalog` queries on connect to populate their schema browser. These are all answered by the catalog intercept layer, so no Trino traffic is generated during schema inspection.

**When to prefer one over the other.** If the client is Python, use psycopg2 or asyncpg for better type handling. If the client is a BI tool or any JVM application, use JDBC. Avoid mixing binary and text protocol expectations in the same connection if you observe type conversion surprises. JDBC's text-mode behavior is simpler to reason about.

---

## Caveats and Constraints

**SQL only.** The pgwire listener parses and runs SQL; it doesn't accept GraphQL or Cypher strings. Data writes to existing tables are admitted by the role's rights, its write restrictions and its row filter; see [Data writes](#data-writes-insert-update-delete-merge-copy-from-stdin).

**No definitions.** `CREATE`, `ALTER` and `DROP` are refused with SQLSTATE 0A000 whatever the role holds, except a session's own temporary table; see [Temporary tables](#temporary-tables). `TRUNCATE` is a data write.

**No real transaction support.** BEGIN/COMMIT/ROLLBACK are accepted and silently ignored. Each statement runs independently.

**Query timeout.** A statement may take pgwire's own request timeout, `limits.request_timeouts.pgwire`, or the shared `limits.request_timeout` when that is unset; both are operator settings.

**COPY input is text or csv.** `COPY ... TO STDOUT` writes `text`, `csv` and `binary`; `COPY ... FROM STDIN` reads `text` and `csv`.

**Parameters stay bound.** `$1`, `$2`, ... values are never spliced into the statement text. They travel bound all the way to the engine or source, so every value shares one SQL text (server-side prepares and caches keyed on SQL text keep working) and a value can never change the governed shape. Only the catalog intercept, which answers `information_schema` and `pg_catalog` queries itself, reads the values inline.

**DECLARE SCROLL buffers the full result.** A `SCROLL` cursor accumulates every row it pulls from the engine into Python heap so `FETCH BACKWARD`, `ABSOLUTE`, `FIRST`, and `LAST` can be served on demand. Against a large result this means the whole result lives in memory for as long as the cursor is open. Use the default `NO SCROLL` for forward-only streaming.

**`pg_stat_user_tables`, `pg_extension`.** These tables exist in the catalog layer but are empty stubs. Monitoring tools that query them will receive zero rows rather than errors. (`pg_index`, `pg_proc`, `pg_enum`, `pg_attrdef` and `pg_stat_activity` are populated; see Catalog Intercept.)
