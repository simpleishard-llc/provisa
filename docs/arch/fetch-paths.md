# Fetch paths: how each engine and source hands a result to the encoders

This page maps how each engine and source hands a query result to the wire encoders, and plans the changes still open. It is a map and a plan, dated 2026-11-02. The pgwire surface is now wired to the Rust encoder (section 1.1).

The requirement came from the maintainer on 2026-11-02. Every engine hands the encoder an Arrow buffer or a direct row cursor on its own result. Where a columnar endpoint exists and Provisa calls a row endpoint, the call is redesigned. An engine or source with neither is documented here with what it costs.

| Evidence tag | Meaning |
|---|---|
| `[code]` | read in this tree |
| `[probe]` | run against the installed client |
| `[doc]` | vendor documentation, not run here |

## 1. The four engine calls every read goes through

Every read reaches `pgwire._pipeline._run_plan_terminal` (`_execute_plan`'s terminal) through one
of four calls on the bound `FederationEngine` (`provisa/federation/runtime.py`).

| Call | Used by | Returns |
|---|---|---|
| `execute_engine` (async) | ENGINE route of every buffered surface | a materialized result |
| `execute_engine_sync` | the AUTOMATIC threshold drain, pgwire, Flight SQL, gRPC | a `ResultStream` |
| `execute_engine_arrow` / `execute_engine_stream` | Flight SQL, airport, MV refresh | `pa.Table` / `(schema, batches)` |
| `execute_native` / `execute_native_stream` | DIRECT route (one source on its own driver) | a materialized result / a row stream |

Until this change, the result contract (`provisa/executor/result.py`) had only row results. `QueryResult` is a list of tuples, and `StreamingQueryResult` is batches of tuples. Two Arrow results now join them, so a terminal can carry the engine's Arrow to the consumer unchanged.

| Result | What it is | How rows are built |
|---|---|---|
| `ArrowStreamResult` | a `StreamingQueryResult` whose source is the engine's record batches | `arrow_batches()` yields the batches as produced; `batches()`/`iter_rows()`/`rows` build Python rows from each batch only as a row consumer pulls it |
| `ArrowResult` | a `QueryResult` holding the engine's `pa.Table` | `rows` is built on first read (and its `repr` does not build it) |

Encoders that read `arrow_batches()` get no Python row at all. The row consumers in place today (GraphQL, JSON:API, Bolt) keep working, converting at the point they read. An async terminal builds the rows on its executor thread before handing the result back (`ArrowResult.with_rows()`), so the event loop does no per-row work.

### 1.1 Every encoder takes the result in the form it has

pgwire's DataRow messages are written by the Rust encoder (`provisa._encoders.pgwire`, crate `rust/pgwire`). So are gRPC's messages (`provisa._encoders.grpc`) and the JSON surfaces' documents (`provisa._encoders.json`).

Each encoder takes a result in the form it has.

| Form | Results | What the encoder reads |
|---|---|---|
| Arrow | `ArrowResult`, `ArrowStreamResult` (`executor.result.is_arrow`) | the engine's record batches (`arrow_batches()`) |
| Rows | `QueryResult`, `StreamingQueryResult`: a DIRECT driver's rows, a response-cache entry held as rows, an API source, an admin or catalog answer | its batches of rows (`batches()`), each cell read as it is (pgwire `encode_rows_stream`, gRPC `Encoder.encode_rows`, JSON `RowBatches`); a row result has no `arrow_batches()` |
| libpq result | `PgRows` batches of the PostgreSQL DIRECT driver, when every column qualifies ([2.4](#24-postgresql-column-types-libpq-or-psycopg-rows)) | JSON `PgBatches`: each cell's text in libpq's own buffer |
| Passthrough | `DataRowResult`, `DataRowStreamResult` | `datarow_batches()`, forwarded unchanged (`forward_raw`) |

Each crate reads a row result's cell into the value model its Arrow reader already produces (pgwire `PyVal`, gRPC `V`, JSON `P`, the value `column_values` gives of an Arrow cell), so one set of writers answers both forms. No rule reads a range, a point, an address or a time with a zone. Such a value is written as the text `ir_arrow.text_of` gives of it, chosen by the engine's type name for the column.

Two kinds of test hold the forms together. Each encoder's differential holds the rows form to the Arrow form's bytes for every value both can hold (`tests/unit/*_encoder/`). Each `test_rows.py` holds a driver's own values (UUIDs, addresses, memoryviews, relativedeltas, PostgreSQL's infinities, pytz datetimes) to what the encoder answered of them when they were built into Arrow first.

Some values the Arrow form could not hold as they are, and the rows form now writes them itself. Dicts of differing keys become JSON objects, where Arrow held their repr's text. An int past 128 bits is a JSON number. A timestamp keeps its own offset, where Arrow held an instant in UTC.

A wrapper keeps the kind of the stream it wraps (`executor.result.rewrapped`). The live-read permit guard and the response-cache tee hand Arrow on as Arrow, and a passthrough's DataRow messages as DataRow messages. The tee keeps an Arrow IPC entry, which a hit replays as an `ArrowResult`. A SQL cursor buffers the batches it pulled and hands out slices of them. `query_to_xml` and its kin read Python values from the batches, because they write an XML document.

DuckDB's lossless export carries `HUGEINT`, `UHUGEINT`, `VARINT`, `BIT` and `TIMETZ` as its own bytes (Arrow opaque types). The encoder reads them from those bytes as `duckdb_arrow.arrow_rows` does. A DuckDB result therefore reaches the wire with no Python row at all.

### 1.2 gRPC

Each Query{Type} / Query{Type}Batch RPC hands its result to one `Encoder` built from the organisation's compiled service. That result may be an ENGINE stream, a DIRECT stream or buffered read, a response-cache hit or an API route, and it arrives in the form it has (1.1). Arrow record batches go through `encode`, one call per batch. Batches of rows go through `encode_rows`, and a DIRECT stream's rows reach it as they are fetched.

A group's nodes (Query{Type}GroupBy) are written by the encoder from the JSON its nodes column holds. `rust/encoders/grpc/RESULTS.md` records what each value is written as and the differential.

## 2. Map

"Python rows built at" is where a Python object per value is first created for a result.

### 2.1 ENGINE terminals (the bound federation engine)

| Engine | Read call today | What it returns | Python rows built at | Columnar alternative |
|---|---|---|---|---|
| DuckDB (`duckdb_runtime`) | **this change:** `run`/`run_sync` read `to_arrow_table`/`to_arrow_reader` on a lossless-export cursor | `ArrowResult` / `ArrowStreamResult` | the consumer, via `duckdb_arrow.arrow_rows` | — (done) `[code]` |
| DuckDB, before | `run_sync`: `stream_from_dbapi` (`fetchmany`) unless an INTERVAL/DATE/TIMESTAMP column; `run`: `fetch_rows` | row stream / `QueryResult` | DuckDB's C++ row fetch | its Arrow reader `[code]` |
| Trino (`TrinoBackend.execute`/`execute_sync`) | `executor.trino_flight.execute_trino_flight`/`_sync`: ADBC Flight SQL through the Zaychik proxy | `ArrowResult` / `ArrowStreamResult` | `trino_flight.trino_rows` at the consumer | done (option A, §4) `[code]` |
| Postgres engine (`pg_runtime`) | `run_sync`: psycopg2 named (server-side) cursor, `fetchmany`; `run`: same, drained | row stream / `QueryResult` | psycopg2 text-protocol decode | ADBC postgresql (already pooled for `run_arrow*`, COPY BINARY under the hood) `[code]` |
| SQLAlchemy engines (`sqlalchemy_runtime`) | `run_sync`: `stream_results` / DB-API `fetchmany`; `run`: `fetchall` | row stream / `QueryResult` | the dialect's DB-API driver | per dialect, §3 |
| Snowflake (`snowflake_runtime`) | `run_sync`: `fetch_arrow_batches` → `stream_rows_from_arrow` | row stream | `stream_rows_from_arrow` (`column_values` / `to_pylist`) at the fetch | return `ArrowStreamResult` instead (§3) `[code]` |
| Databricks (`databricks_runtime`) | `run_sync`: `fetchmany_arrow` (Cloud Fetch) → `stream_rows_from_arrow` | row stream | `stream_rows_from_arrow` | same `[code]` |
| BigQuery (`bigquery_runtime`) | `run_sync`: `to_arrow_iterable` (Storage Read API) → `stream_rows_from_arrow` | row stream | `stream_rows_from_arrow` | same `[code]` |
| ClickHouse (`clickhouse_runtime`) | `run_sync`: `query_arrow_stream` → `stream_rows_from_arrow` | row stream | `stream_rows_from_arrow`; the chDB backend also `to_pylist`s per column | same `[code]` |
| Fabric / Synapse (`mssql_warehouse_runtime`) | `run_sync`: pyodbc `fetchmany` → packed into Arrow → `stream_rows_from_arrow` | row stream | pyodbc, then again from Arrow (rows → Arrow → rows) | `arrow-odbc` (§3) `[code]` |

Every `run` (async) of the Arrow warehouses goes through `run_async_materialized`, which drains
the row stream into a `QueryResult` on the executor thread. That pays the same `to_pylist` cost, all of it.

### 2.2 DIRECT terminals (`executor/direct.py`, `executor/drivers/`)

| Source | Driver | Python rows built at | Columnar alternative |
|---|---|---|---|
| PostgreSQL, pgwire servers | psycopg 3 pool (`drivers/postgresql.py`), server-side cursor for streams | psycopg 3 text loaders, when a consumer iterates the batch | the libpq result itself, for the column types in [2.4](#24-postgresql-column-types-libpq-or-psycopg-rows) (ADBC postgresql not taken, see section 3, item 4); for pgwire, the raw DataRow passthrough is the direct cursor `[code]` |
| DuckDB / MotherDuck | **this change:** `drivers/duckdb_driver.py` reads `to_arrow_table` (an `ArrowResult`) and streams from `to_arrow_reader`; before, `fetchall` / `fetchmany` | `duckdb_arrow.arrow_rows`, in the driver (`execute`) or per fetch (`open_stream`) | — (done) `[code]` |
| Snowflake | `drivers/snowflake.py`: `fetchall` / `fetchmany` | the connector's row conversion | `fetch_arrow_batches` (the runtime already uses it) or ADBC snowflake (installed, 1.11.0) `[code]` |
| Databricks | `drivers/databricks.py` via `pooled.py`: `fetchall` / `fetchmany` | the connector | `fetchmany_arrow` / `fetchall_arrow` (the runtime already uses it) `[code]` |
| BigQuery | `drivers/bigquery.py`: `_JobCursor.fetchmany` over the job's row iterator (REST `tabledata.list`, JSON) | google-cloud-bigquery JSON decode | `RowIterator.to_arrow_iterable(bqstorage_client=...)`, the Storage Read API (installed 2.39.0) `[code]` `[probe]` |
| ClickHouse | `drivers/clickhouse.py`: `execute` reads `client.query` rows, `open_stream` `query_row_block_stream` | clickhouse-connect's row decode | `query_arrow_stream` (the driver's own `execute_arrow` already uses it) `[code]` |
| SQL Server, Fabric/Synapse | pyodbc (`drivers/sqlserver.py`, `mssql_warehouse.py`, `cursor_stream.py`) | pyodbc | `arrow-odbc` (not installed) `[doc]` |
| Oracle | oracledb (`drivers/oracle.py`, `cursor_stream.py`) | oracledb | `Connection.fetch_df_batches` (oracledb 4.0.1: present), Arrow PyCapsule data frames `[probe]` |
| MySQL / MariaDB / SingleStore | PyMySQL unbuffered cursor | PyMySQL | none native; `arrow-odbc` over Connector/ODBC is the only no-Python-rows path `[doc]` |
| Athena | PyAthena default cursor, `fetchall` | PyAthena | `pyathena.arrow.cursor.ArrowCursor` (present in 3.39.0), optionally with UNLOAD to Parquet `[probe]` |
| Exasol | pyexasol, `fetchmany` | pyexasol | `export_to_parquet` / `export_to_polars` (HTTP transport; present in 2.4.0) `[probe]` |
| HiveServer2 | impyla, `fetchall`/`fetchmany` | impyla | `HiveServer2Cursor.fetchcolumnar` (HS2 columnar TRowSet; present in 0.24.0) — columns, still Python lists `[probe]` |
| Trino / Presto as a source | SQLAlchemy `trino` dialect | the trino client (JSON pages) | the same as the Trino engine, §4 |
| Other SQLAlchemy dialects | `drivers/sqlalchemy_driver.py` | the dialect's DB-API | per dialect |
| Neo4j | neo4j Bolt driver, records | the driver | none |
| Qdrant, code sources | their own clients / Python functions | the client / the function | none: the data is Python objects by nature |

### 2.3 The admin route (`source_id == "provisa-admin"`)

`_run_plan_terminal` reads `meta.*` through `state.model_db` (`core/database.py`), a synchronous SQLAlchemy engine on psycopg behind an asyncpg-shaped API. Its `fetch_with_columns` / `fetch_described` return records, which the terminal makes into tuples. Python rows are built by psycopg.

The columnar alternative is ADBC postgresql, or psycopg `COPY (...) TO STDOUT (FORMAT BINARY)` decoded straight into Arrow buffers. These results are small catalog reads. Of all the row paths, this one has the lowest priority.

### 2.4 PostgreSQL column types: libpq or psycopg rows

A stream from the PostgreSQL DIRECT driver hands over each batch as a `PgRows`, which holds psycopg's `PGresult` undecoded `[code]`. The JSON encoder can read that result through `PgBatches` (`rust/encoders/json/src/pgraw.rs`). It takes each cell's text from libpq's buffer with the GIL released and makes no Python object for it. Two kinds of value are the exception, and each takes the GIL for its one cell: a numeric `NaN` or infinity, and a date or timestamp Python's calendar cannot hold (BC, or past year 9999).

The choice is made per result. One column that does not qualify sends the whole batch through psycopg's rows.

#### Column types

| PostgreSQL type | Read by | Value the encoder gets |
|---|---|---|
| `bool` | libpq | a boolean |
| `int2`, `int4`, `int8`, `oid` | libpq | an integer |
| `float4`, `float8` | libpq | a float at the column's width |
| `numeric` | libpq | its digits and scale |
| `money` | libpq | its numeric value, in cents with scale 2 |
| `text`, `varchar`, `bpchar`, `name`, `"char"` | libpq | the text |
| `json`, `jsonb` | libpq | the document's text |
| `uuid` | libpq | its 16 bytes |
| `bytea` | libpq, under either `bytea_output` | the decoded bytes |
| `inet`, `cidr` | libpq | PostgreSQL's text |
| `date`, `timestamp`, `timestamptz` | libpq, under an ISO `DateStyle` | a day number or a microsecond count; a `timestamptz` also keeps its offset |
| `time`, `timetz` | libpq, under an ISO `DateStyle` | the time of day; `24:00:00` is kept as text |
| `interval` | libpq, when `IntervalStyle` is `postgres` | months, days and microseconds |
| ranges and multiranges | libpq | PostgreSQL's text |
| enums and named composite types | libpq | PostgreSQL's text |
| domains | libpq | the base type's value (PostgreSQL reports the base type for the column) |
| types psycopg has no loader for: `macaddr`, `macaddr8`, `bit`, `varbit`, `xml`, `tsvector`, `tsquery`, `pg_lsn`, `xid`, the `reg*` types, `point` and the other geometric types, extension types | libpq | PostgreSQL's text |
| arrays of any built-in type above except `box` | libpq | a list, nested once per dimension |
| arrays of an enum, a domain, a composite or an extension type | libpq | PostgreSQL's text of the whole array |
| `box[]` | libpq | a list of each box's text, nested once per dimension. PostgreSQL separates boxes with `;`, the only built-in element type whose `pg_type.typdelim` is not a comma `[probe]` |
| `record` and `record[]` (an anonymous `ROW(...)`) | psycopg rows | the tuple psycopg loads |

`postgresql._column_kind` makes this choice from the loader the connection holds for the column's type, so the table has no list of its own in the code. A type qualifies when the reader has a rule for it (`PG_RAW_OIDS`) or when psycopg reads it as plain text. In both cases the connection's loader must be the one the driver registers.

#### Results that keep psycopg's rows

A result with only qualifying types still goes through psycopg's rows in these cases:

| Condition | Columns it applies to |
|---|---|
| `DateStyle` is not ISO | `date`, `time`, `timetz`, `timestamp`, `timestamptz` and their arrays |
| `IntervalStyle` is not `postgres` | `interval` and its arrays |
| the client encoding is not UTF-8 | all |
| a column came back in binary format | all |
| the connection has a loader of its own for the type | that type and its arrays |

#### Who reads it

`PgRows` is also a sequence of rows. A consumer that iterates it gets the tuples psycopg loads, decoded once with the connection's own loaders. `json_encoders.result_batches` is the only caller that builds `PgBatches`, and it does so for a result whose batches are all `PgRows`.

No client answer takes that path yet `[code]`. The readers of the driver's stream iterate its rows: a streamed GraphQL field builds `RowBatches` from each batch, gRPC calls `encode_rows`, and Flight SQL packs the rows into Arrow. Every caller of `result_batches` passes the result of `_execute_plan`, whose DIRECT terminal is the buffered `execute_native`, and that call fetches psycopg's rows. The libpq reader is exercised by `tests/unit/test_pg_raw_encoder.py`, which holds its answers to the row path's bytes for each type above it covers.

## 3. Plan for each remaining engine

The items are ordered by what each path costs today and how small its change is.

| # | Engine or source | Change | Proven on |
|---|---|---|---|
| 1 | **Snowflake, Databricks, BigQuery, ClickHouse runtimes** | They already read Arrow; only `stream_rows_from_arrow` turns it into rows at the fetch. `run_sync` returns `ArrowStreamResult(schema, batches, types, to_rows=<column_values rows>)`, and `run` returns an `ArrowResult` over the table (`run_arrow`) instead of `run_async_materialized`. One shared helper in `runtime_support`. Values a row consumer sees are unchanged (same `column_values`). | the warehouse lane only |
| 2 | **DIRECT Snowflake / Databricks / ClickHouse** | The same Arrow calls the runtimes use (`fetch_arrow_batches`, `fetchmany_arrow`, `query_arrow_stream`) behind `open_stream` and `execute`. | the warehouse lane |
| 3 | **BigQuery DIRECT** | Replace the REST row iterator with `job.result().to_arrow_iterable(bqstorage_client=BigQueryReadClient(...))`. The Storage Read API is billed per byte read; a small result read through it costs more than through `tabledata.list`. | the warehouse lane |
| 4 | **Postgres DIRECT driver; Postgres engine (`pg_runtime`)** | The driver's stream keeps libpq's result for the encoder to read ([2.4](#24-postgresql-column-types-libpq-or-psycopg-rows)); its consumers still read psycopg's rows. The engine plan is unchanged. See [item 4](#item-4-postgres). | |
| 5 | **Fabric / Synapse / SQL Server** | `arrow-odbc` (`read_arrow_batches_from_odbc`) on the same ODBC connection string pyodbc uses; removes the rows → Arrow → rows round trip in `mssql_warehouse_runtime`. New dependency (MIT; BSL-compatible). | the warehouse lane, for Fabric |
| 6 | **Oracle** | `connection.fetch_df_batches(sql, size=...)`, wrapped with `pa.table(df)` (PyCapsule, no copy). | |
| 7 | **Athena** | `ArrowCursor` (results file read into Arrow, or UNLOAD to Parquet for large reads). | |
| 8 | **Exasol** | `export_to_parquet`/`export_to_polars` through the HTTP transport (needs the transport reachable from Provisa). | |
| 9 | **HiveServer2** | `fetchcolumnar` gives columns, not Arrow; Arrow is built from them in Python (one list per column, no row tuples). Partial. | |
| 10 | **SQLAlchemy runtime** | Follows its dialect: Postgres → 4, MSSQL → 5, Oracle → 6, MySQL → documented below. | |
| 11 | **Admin route** | ADBC postgresql or `COPY ... BINARY` into Arrow; low priority (small reads). | |

### Item 4: Postgres

The Postgres DIRECT driver stayed on psycopg rows when the maintainer decided the question on 2026-11-03. Every encoder took a row result's rows as they are, which removed the Arrow build in Python that made DIRECT Postgres slow. What remained was psycopg's own per-value decode. Since 2026-12-11 the driver's stream holds libpq's result and the JSON encoder can read the cells from it, which skips that decode. [Section 2.4](#24-postgresql-column-types-libpq-or-psycopg-rows) lists the types and says which consumers still read rows.

ADBC postgresql (1.11.0, probed against PostgreSQL 17, J567) was not taken. It cannot give the values the driver serves today.

| PostgreSQL value | What ADBC gives |
|---|---|
| `infinity` / `-infinity` dates and timestamps | an error inside ADBC ("date value out of range"), so there is no value to encode |
| uuid, inet, cidr, macaddr, timetz, point and the other geometric types, bit, tsvector, the reg* types, every range | PostgreSQL's binary wire bytes (`arrow.opaque` on binary storage), which an encoder would write as bytes |
| money | int64 cents |
| numeric | text, with NaN lowercased to `nan` |
| oid | int32, which overflows past 2^31 |

Taking ADBC would need readers for those opaque types in each encoder crate, and a way past the infinity failure.

The plan for the Postgres engine (`pg_runtime`) is unchanged. `run_sync`/`run` move to the ADBC postgresql connection the runtime already pools for `run_arrow*` (`cursor.fetch_record_batch()`), returning `ArrowStreamResult`/`ArrowResult`. One point is open. The rows a row consumer is given must equal psycopg's for interval, infinity, numeric, json, arrays and the column type oids pgwire reports. The same parity test this change wrote for DuckDB (`tests/unit/test_duckdb_arrow_rows.py`) would prove it, run against a Postgres container.

### Documented exceptions (no columnar endpoint)

| Source | Read path | Rows through Python | Cost |
|---|---|---|---|
| MySQL / MariaDB / SingleStore | PyMySQL unbuffered cursor | yes, one Python tuple per row | PyMySQL is pure Python: decode of every value in Python, typically the slowest driver here. `arrow-odbc` over Connector/ODBC avoids it at the cost of an ODBC driver in the image. |
| Neo4j | Bolt records | yes | per-record Python objects; graph results are rarely wide or long |
| Qdrant | its Python client | yes | points arrive as Python objects |
| Code sources | Python functions | yes | the function produces Python values by definition |
| Trino (engine) | Zaychik Flight SQL proxy over Trino's client protocol (§4) | no | Trino delivers JSON only; the proxy decodes it to Arrow once, in Java |

## 4. Trino: the engine read through Flight (option A)

`execute`/`execute_sync` read through the Zaychik Flight SQL proxy only, as `execute_arrow`/
`execute_stream` already did.

Trino itself cannot hand over an Arrow buffer. Its client protocol delivers results as JSON, paged or spooled, whatever the client. Provisa converts that JSON to Arrow once, in the proxy (Java), and the encoders read the Arrow. No Python touches the rows on the way. That one JSON decode in the proxy is the remaining cost of a Trino read, and the reason Trino is a documented exception to an engine's own Arrow buffer.

The proxy at the commit the image builds (`Raiffeisen-DGTL/zaychik-trino-proxy@17fce97`) answered differently from the trino client in six ways. `zaychik/trino-statement-protocol.patch` and `executor/trino_flight.py` close each one `[code]`.

1. **Precision**: the proxy ran statements through Trino JDBC and mapped TIMESTAMP/TIME to
   milliseconds. A Flight statement now runs through the Trino client protocol
   (`StatementClient`, the protocol the Python client speaks) and TIME/TIMESTAMP are microsecond
   Arrow types; a value with more than six fractional digits is rounded half-to-even, as the
   Python client rounds it. A date is read from the protocol's text in the proleptic Gregorian
   calendar. The JDBC path converted dates through `java.sql.Date`.
2. **Types JDBC could not map** (`JAVA_OBJECT`/`OTHER`: map, row, uuid, json, ipaddress, the
   intervals; also time with time zone): Utf8 holding the protocol's text (scalars) or JSON
   (structural), `trino.encoding` saying which. An array of a type Arrow has is an Arrow list of
   it, nested as deep as the array (`trino.encoding` `arrow`), so pgwire writes PostgreSQL's
   `{...}` from it; an array of a type Arrow lacks is JSON with the rest.
   `trino_rows` decodes them with the Trino client's own value mappers (`trino.mapper`), so a
   nested value is the Python value the client gave (`NamedRowTuple`, `UUID`, `relativedelta`,
   ...). A REAL is read as the shortest decimal of the float, as the protocol writes it.
3. **Session**: every Flight statement is a Trino session of its own. Its `source` (the org),
   catalog, schema and session properties (the FTE hints, the caller's hints,
   `query_max_execution_time`) travel in the `x-provisa-trino-context` call header and reach
   Trino as the client protocol sends them. A statement in a pgwire session set to a time zone
   names that zone there too (`timeZone`), and the proxy opens the statement's Trino session in
   it. With no header the proxy keeps the JDBC driver's source `trino-jdbc` (the
   `global.flight` resource group).
4. **Type names**: every field carries `trino.type` (the coordinator's own type string, what
   the trino client's `description` gave) and `trino.type_signature`; `column_types` come from it.
5. **Errors**: a failed statement's Flight error carries Trino's error name, type, code, message
   and query id as trailers (`x-trino-error-*`); `trino_flight.engine_error` builds the same
   `FederationError` (and `SystemCatalogUnavailable`) the trino client's `TrinoQueryError` did, so
   the coordinator-loss retry and the memory-error refusal work by name. A proxy or coordinator
   that cannot be reached is `EngineUnreachable` (a `ConnectionError`: retried inside the budget,
   classified `connection`).
6. **Parameters**: bound as the trino client binds them, `EXECUTE IMMEDIATE '<sql>' USING
   <literals>`, with the client's own literal rendering (`trino_flight.render_param`).

The statement runs at GetFlightInfo until Trino names its columns. The schema the FlightInfo announces is therefore the stream's, and a statement Trino rejects is answered there. When a streamed read fails while its rows are being read, the engine's error is raised at the consumer with no retry. The materialized `execute` retries the whole read.

Some orgs have a terminal coordinator other than the proxy's configured one, such as an external engine or an isolated host. Such an org names its coordinator in the context header (`server`). The proxy dials it only if the deployment declared it at start, in `TF_TRINO_ALLOWED_SERVERS`. That variable holds `scheme://host:port` entries, and a host may hold `{org_id}`. Compose fills it from `PROVISA_ZAYCHIK_ALLOWED_SERVERS`, and `docker-compose.isolated-engine.yml` adds the isolated host template. Any other address is refused by name (`CoordinatorRefused`) with nothing dialed. A request never chooses where the proxy connects.

On a provisioning deployment, each shard's proxy is a sidecar in front of that shard's own coordinator, and no statement names one.

## 5. Measured: DuckDB, 2,000,000 rows

The query was `select i, i::varchar, i * 0.5 from range(2000000)`, and the same with a DATE column added. Each figure is the median of 5 runs on this machine, through `~/.provisa-agent/heavy.sh`. Before is `origin/main` (1a218e2236).

| Read | Before | After |
|---|---|---|
| `run_sync`, terminal gets the result (encoder face, `arrow_batches()`) | n/a (rows only) | 0.06 s |
| `run_sync`, drained as Python rows | 1.17 s | 0.45 s |
| `run_sync` with a DATE column, as Python rows | 2.56 s | 1.44 s |
| `run` + `.rows` (rows built on the executor thread) | 1.23 s | 0.52 s |
| `run` with a DATE column + `.rows` | 2.76 s | 1.55 s |

Row consumers got faster too. `arrow_rows` reads text, decimals and null-free numbers through numpy, giving the same Python values five to ten times faster than `to_pylist`.
