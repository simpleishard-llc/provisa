# Kept reads over pgwire: design

How a repeated read over the PostgreSQL protocol is answered by the compiled core of [compiled-operations.md](compiled-operations.md), section 8 (REQ-2404, amended 2026-12-14). Nothing here is built. The maintainer agrees to it first. Dated 2026-12-23, read on main at `f5fe92082b`.

| Evidence tag | Meaning |
|---|---|
| `[code]` | read in this tree |
| `[measured]` | run on the Linux development server, 2026-12-23, as section 2 says |
| `[design]` | proposed here |

## 1. Recommendation

**Build the small form.** Python keeps the connection and everything known about its session. For a kept read it hands the core the read's key and values. The core finds the plan, runs it with the GIL released and returns encoded rows.

REQ-2404 sets the line to pass. A request may take less than 1 ms of processor time, and at most 16 processors have to serve 3,000 requests a second.

| One worker, 64 busy connections `[measured]` | Requests a second | CPU a request |
|---|---|---|
| Today, the read kept by Python | 320 to 670 | 1.5 to 3.8 ms |
| Small form, today's message handlers around the core | 1,900 | 0.81 ms |
| **Small form, short message handlers** | **3,400** | **0.48 ms** |
| Full form, taken from the kept `POST /data/sql` read | 15,300 to 18,000 | 0.11 to 0.13 ms |

The small form passes, with one condition. Handing over the execution alone leaves 0.81 ms with a prepared statement and 1.08 ms with an unnamed one, so Python's handling of the messages before Execute has to be shortened too.

Its limit is the number of connections that are busy at once in one worker. It takes 0.68 ms at 128 and 3.3 ms at 256, which fails the line. Idle connections were not measured. The full form does not have that limit, and section 10 says what it would reuse.

A client also waits longer for the small form. These are the times at 64 busy connections, in one run `[measured]`:

| | Half of the requests within | 99 of 100 within |
|---|---|---|
| Today | 185 ms | 411 ms |
| Small form, short handlers | 15.6 ms | 60 ms |
| Full form (HTTP) | 3.6 ms | 5.1 ms |

**Who gains** `[design]`, from what section 3 says each client sends:

| Client | Gain |
|---|---|
| asyncpg, psycopg 3 with autocommit, pgjdbc without a fetch size | In full |
| SQLAlchemy | The read itself. `BEGIN` and `ROLLBACK` around it still cost 0.46 ms on one connection |
| psycopg2 | Reads by number or text. Those by date, timestamp or UUID wait for job 1 of section 11 |
| pandas | Little. Each `read_sql` still pays the 22 ms catalog lookup |
| DuckDB, ADBC | None until `COPY ... TO STDOUT` is served |

## 2. What was measured, and what was not

The server was the real application with one worker and an embedded PostgreSQL, unsecured, on a machine of 16 processors. A read is `SELECT id, region FROM sales.orders WHERE id = $1`, one row. Other jobs used the host, and the same arm moved by up to 1.8 times between runs, so compare figures within a table.

The small form does not exist, so its handlers were stood in for. The core was a call that waits 0.1 ms and computes for 0.1 ms with the GIL released, about what the kept HTTP read takes in all. The stand-in builds no key, compares no access stamps (an unsecured connection has none) and writes no audit record. **Its figures are therefore a floor for the CPU and a ceiling for the rate.** The build measures again, and section 11 says what happens if it misses the line.

### Both forms by connections

| Connections | Today | | Small form, short handlers | | Full form (HTTP) | |
|---|---|---|---|---|---|---|
| | requests/s | CPU ms | requests/s | CPU ms | requests/s | CPU ms |
| 1 | 744 | 1.25 | 2,385 | 0.24 | 3,075 to 5,499 | 0.23 |
| 8 | 514 | 2.20 | 4,069 | 0.38 | 12,052 to 17,077 | 0.12 to 0.26 |
| 32 | 407 | 2.93 | 3,284 | 0.46 | 16,434 | 0.12 |
| 64 | 320 | 3.81 | 3,420 | 0.48 | 15,302 to 18,000 | 0.11 to 0.13 |
| 128 | 286 | 4.73 | 3,291 | 0.68 | 14,814 to 20,222 | 0.10 to 0.14 |
| 256 | 254 | 7.20 | 2,269 | 3.26 | 18,186 | 0.11 |

`[measured]` The HTTP read at one connection also gave 1.66 ms in one of its two runs, which nothing explains and the table leaves out. Today's rate falls as connections are added. Each connection has a thread, and every thread that wants the GIL wakes to ask for it.

The rows for today at 8, 64, 128 and 256 include up to 15% of requests planned in full. They fall in moments when the kept plan was refused, and section 6 gives the cause. Runs with none of them gave 582 a second at 1.98 ms (64 connections) and 407 at 2.93 ms (32).

### How long the small form holds the GIL

| Python's part alone, no core work `[measured]` | CPU, 1 connection | Requests/s, 64 connections |
|---|---|---|
| Today's handlers, prepared | 0.25 ms | 3,294 |
| Today's handlers, unnamed Parse each time | 0.39 ms | 1,844 |
| Short handlers, prepared | 0.15 ms | 4,396 |
| Short handlers, unnamed Parse each time | 0.18 ms | 4,122 |

The CPU column bounds the GIL hold from above, since it includes the socket calls made without it. With short handlers a request holds the GIL for at most 0.15 ms. That alone would allow about 6,700 requests a second. Contention between threads brings the ceiling to about 4,400 a worker, and to about 3,400 with the core's work beside it.

### What a statement costs today

One connection, server process only `[measured]`:

| Statement | CPU |
|---|---|
| The same read, same value | 1.0 to 1.2 ms |
| The same read, another value bound as `$1` | 1.6 ms |
| The same read, another value written in the text, lifted into its shape | 3.0 to 3.8 ms |
| The same read, a value written in a form that stays in the text | 14 to 17 ms |
| The same read, session on another time zone than UTC | 1.9 ms |
| `BEGIN`, `ROLLBACK` | 0.23 ms each |
| `SET application_name` | 0.30 ms |
| `SELECT 1` | 4.1 ms |
| A lookup in `pg_class` | 22 ms |

Python's kept plan is found by the values as well as the text. A client that reads by a different id each time never finds one, and gets the 1.6 ms or 3 ms path. The small form's key holds the kind of each bound value, so those reads are served too.

## 3. What clients send

Each client of the test suites was run against the server with ordinary code: one read repeated, the same read with other values, and reads by date, timestamp and UUID. Every message was recorded in the server `[measured]`.

**These runs cannot give the share of repeats in a customer's traffic.** The script decides that. What carries over is the form each client writes and what it sends around each read.

| Client | Protocol | Where the values are | Sent around each read | Result formats |
|---|---|---|---|---|
| psycopg 3 | extended; unnamed Parse five times, then a named statement | bound, binary | nothing with autocommit; `BEGIN` once and `COMMIT` without | text |
| psycopg2 | simple | written in the text | as psycopg 3 | text |
| asyncpg | extended, named, Describe of the statement once | bound, binary | nothing | all binary |
| pgjdbc | extended; unnamed Parse five times, then named | bound | nothing | text at first, then one format a column (`0,1`) |
| SQLAlchemy | as its driver | as its driver, `$1::INTEGER` casts with psycopg 3 | `BEGIN` and `ROLLBACK`: 2 of 3 statements | as its driver |
| pandas `read_sql` with a text | psycopg2's | written | `BEGIN`, `ROLLBACK`, and one catalog lookup of the text as a table name | text |
| DuckDB attached | simple | written, in `COPY (SELECT ...) TO STDOUT (FORMAT "binary")` | `BEGIN`, `COMMIT`, `DISCARD ALL`, `SELECT 1` | binary COPY |
| ADBC | extended `COPY (SELECT ...) TO STDOUT (FORMAT binary)` | bound or written | three statements about the server and its types when it connects | binary COPY |

Row limits and cursors:

- pgjdbc with a fetch size sends it as a limit on every Execute, also when the answer is one row.
- asyncpg's `fetchval` sends a limit of 1, and its cursor sends the prefetch.
- A server-side cursor of psycopg2 or psycopg 3 is `DECLARE`, `FETCH FORWARD` and `CLOSE` as simple statements.

**Catalog.** Browsing a schema is all catalog. SQLAlchemy's inspector sent 21 catalog reads and 32 transaction statements for three tables, and no other. Of the statements captured from BI tools while browsing (`scripts/conformance/bi_tools`, each kept once), the catalog answered all 40 of psql's, 71 of DBeaver's 75, 28 of Metabase's 36 and 7 of Grafana's 8. The rest were data previews and pings.

**Not measured.** No BI tool's data queries were recorded: the captures hold schema browsing only, and those tools run in containers, which only CI runs. Section 11 has a job for it.

### Dates, timestamps and UUIDs

Sixty reads of each form, each with another value `[measured]`. "Lifted" means one plan serves them all.

| Written as | Who writes it | Result | CPU |
|---|---|---|---|
| `'2026-01-02'`, `DATE '2026-01-02'` | hand-written SQL, DuckDB | lifted | 3.7 to 3.8 ms |
| `'2026-01-02 03:04:05'` or with `T`, `TIMESTAMP '...'`, on a zone-less column | hand-written SQL | lifted | 3.0 to 3.3 ms |
| `'2026-01-02'::date`, `CAST('...' AS DATE)` | **psycopg2, and SQLAlchemy and pandas over it** | in the text | 15 to 16 ms |
| `'2026-01-02T03:04:05'::timestamp` | **the same three** | in the text | 15.5 ms |
| `'...+00:00'::timestamptz` | **the same three** | in the text | 15.5 ms |
| `BETWEEN '...Z' AND '...Z'` | **Grafana's `$__timeFilter`** | in the text | 14 to 15.5 ms |
| `timestamp with time zone '...'` | Metabase, where it writes values into the SQL it shows | in the text | 14.7 ms |
| `'...'::uuid`, `'...'` on a UUID column | **psycopg2 and SQLAlchemy**; hand-written SQL | in the text | 14 ms |
| `LIMIT n` | any | in the text, since it decides the plan | 14 ms |
| Whole numbers, text, `IN (...)` | any | lifted | 3.0 to 3.3 ms |

Grafana's form is read from its source at v12.0.0, and Metabase's at v0.64.5. Grafana puts the dashboard's time range in every query. With a moving range the text changes on each refresh, so none repeats.

So every date, timestamp and UUID psycopg2 sends stays in the text. In either form of this design its queries by date are kept only where the same text comes again.

### How much rests on the earlier work

| Work | On main | What it does for pgwire |
|---|---|---|
| plan per shape (REQ-1877) | yes | Required. Without it a client that writes its values has no kept read but an exact repeat |
| its dates and timestamps | yes | Covers the first two rows of the table above, and not the casts drivers write |
| Governance and parsing made cheaper (REQ-2403) | yes, but for one branch about lists with a row cap | Lowers the 14 to 17 ms of a first plan. A kept read runs none of it, so the small form does not depend on it |

## 4. Who owns what

Python's connection thread owns the socket, TLS, the sign-in, `BVContext` and `ProvisaSession`, as now. The core owns a request from the moment it is handed a key until it gives back bytes or says "Python's". One core call never outlives one Execute, so no state of the connection is ever in two places.

Python holds all that one connection keeps `[code]`. The table says what each part means for a kept read.

| State | Effect on a kept read |
|---|---|
| Role, role set, held roles, user, org | The key's role and the core's `Caller` |
| The sign-in's `Standing` | Compared before each statement (section 6) |
| Environment | prod is served. A connection in another one is Python's, which reads its expiry on every statement |
| Prepared statements and portals | Section 5 |
| `SET TimeZone` | Section 5, the zone |
| `SET provisa.as_of`, `provisa.as_recorded`, a forced redirect | Any of them set: Python's |
| Temporary tables | The session has one: Python's, since a name may be its own |
| `lastval()` | A text that calls it is never kept |
| Transaction open or failed | None. See below |
| Advisory locks, `application_name`, other settings, open cursors | None on a read of a table. The catalog answers from them, and stays Python's |
| A minted token's call scope | Set: Python's, which admits each statement against it |
| The statement counter, the running deadline | Kept up by Python around the call |

**Transactions.** `BEGIN` and `COMMIT` group nothing here. Each write commits by itself, on a pooled connection, and the block is tracked for the status byte alone (`_transaction_open`) `[code]`. A kept read inside a block, before or after a write, therefore reads exactly what Python's path reads. A block with a failed statement is the same: its status byte is `E`, and Python's path still runs what follows. The request of 2026-12-14 left out reads after a write in an open transaction. I recommend serving them: no flag records such a write today, and leaving them out would send every psycopg and SQLAlchemy session with one write to the slow path for no difference in the answer. If blocks ever become real transactions, a read inside one belongs to its connection and becomes Python's.

## 5. A statement's way through

Python looks the text up once, at Parse, and the messages after it have little left to do `[design]`.

1. **Parse.** The session looks up the text among the reads kept for its role. When found, the prepared statement holds a reference to the kept read, and the syntax check, the parse and the statement-shape work are skipped, because the same text passed them when it was kept. The unnamed statement is looked up the same way.
2. **Bind.** The parameter bytes are held as they came, with their formats and type OIDs. The core decodes them into `ops_bind::Value`.
3. **Describe.** Answered from the kept read, for a statement or a portal. Nothing runs. The RowDescription was encoded when the read was kept, and a portal's has the format codes of its Bind filled in. Today Describe of a portal runs the statement, before Execute's row limit is known.
4. **Execute.** One core call with the GIL released. It returns the rows as DataRow bytes and the CommandComplete, which Python writes.
5. **Sync.** As now: the request span and the deadline end, and ReadyForQuery is sent.

**The held reference is only a shortcut.** Drivers prepare a statement once and execute it for as long as the connection lives, so Parse cannot be the only lookup. At Bind and at Execute the reference is used while two things hold: the session's role, org and other key parts are the ones it was found under, and the core finds the read current. Otherwise the text is looked up again under the session's present key. That also covers a statement prepared before its read was first kept, and one whose read ended with a model change.

A simple Query is one statement by the same path, with RowDescription first and every column in text. A Query of several statements is Python's.

A value written in the text is taken out by `statement_shape.split`, in Python. It holds the GIL for 11 µs on the small read and 52 µs on a join with six values `[measured]`, which is added to the short handlers' 0.15 ms. It moves to Rust only if the build's measurement asks for it.

### When the core does not serve it

The core says "Python's" only before it has given back a byte. Python then runs the handler it runs today, on the same connection, with the same prepared statement, portal and session. Nothing has to be handed back, because nothing was handed over.

It happens when the read was not kept or its versions moved, no connection could be lent, a replica needs a refresh, the row limit cut the answer, or a value is one only Python reads.

A failure of the source is not such a case. The statement is not run again. The call returns the failure, and Python writes the ErrorResponse and the record as it does for its own, after any rows already sent.

A client may have been told the columns before Python takes over. Python's Execute is then given the described columns as its `shape`, as after its own Describe, and refuses an answer with another number of columns `[code]`. A read kept later under the same text is used for that statement only when its columns are the described ones.

### What is kept, and what is always Python's

A read is kept under the conditions of the SQL front (section 8 of the page above): one read statement, the DIRECT route, one PostgreSQL source, and a governed statement that any caller of the role may be given. `provisa/api/kept_reads.py` decides it for both. pgwire's reads go in the same org registry, under a `Stage` of their own, with the zone rule and the column types told to the client in the key.

| Always Python's | Why |
|---|---|
| Writes, DDL, `DO`, registered functions, several statements in a Query | Not one read |
| `BEGIN`, `COMMIT`, `SET`, `SHOW`, `DISCARD` | They change or read the session. Cheap already |
| The PostgreSQL catalog and `information_schema` | Answered from the model and the session |
| `COPY`, in and out | Its own framing. `COPY (SELECT ...) TO STDOUT` is how DuckDB and ADBC read, so it is the first candidate after this design |
| `DECLARE`, `FETCH`, `MOVE`, `CLOSE` | The cursor's position and its rows are the session's |
| A read on the federation engine, or on a source of another product | The core runs PostgreSQL statements. `SELECT 1` is one of these today |
| A statement that reads a session setting | The SQL front binds these from the request. A pgwire session's own values need the same work, left for later |
| Everything the deployment or org keeps from the HTTP fronts | An approval hook, high security, detailed traces, an open trace window, entitlement lists of a person |

`_execute_sql_bound` checks many things before it runs a statement. Most depend on the text alone, such as whether it calls an advisory lock, names an enum or reads the catalog. Those are decided once, when the read is kept. The rest depend on the session. They are the rows of the table in section 4, compared in memory before each call.

### Large answers and row limits

An answer of up to one batch (65,536 rows) comes back from the call whole. A larger one is handed to Python a batch at a time, through a write callback that takes the GIL only to write, so a slow client holds back the source as it does over HTTP.

A limit on Execute does not make a read Python's, since pgjdbc and asyncpg send one with one-row answers. The core reads the answer to its end when it fits in one batch. Python sends up to the limit, holds the remaining DataRows with the portal, and sends PortalSuspended. An answer that does not fit goes to Python before a byte is sent, and that read is not tried with a limit again.

Rows asked for after the Sync are a new request: `_admitted` checks the sign-in first, and `ended_portals` ends a portal whose roles changed, as now `[code]`. Where rows are left with a portal, the core gives its audit record back unsent. The portal holds it, and Python enqueues it with the rows delivered when the portal is drained or closed.

### Formats

PostgreSQL's client library asks for one format for a whole result. A Bind may ask for one per column, and pgjdbc does.

| The client asks for | The source is asked for | Written by |
|---|---|---|
| Text in every column (psycopg, every simple Query) | text | copied |
| Binary in every column (asyncpg) | binary | copied |
| Binary, except in columns of the text family (pgjdbc) | binary | copied: a text value's two forms are the same bytes |
| Any other mix | text | copied where text is asked for, converted where binary is |

`ops_pgexec::Statement` gives its result in text today, so it needs a result format.

### Can libpq's values be copied into DataRow?

Yes, for the types in `pg_passthrough._OID_TYPE_NAMES`, on the conditions Python's raw path already uses `[code]`:

- **Masks and row filters are in the SQL.** PostgreSQL has applied them before a value reaches libpq, and no step after it changes a value.
- **The type told to the client is the source's own.** A column Provisa presents as another type is converted or is Python's. The text family counts as one type. This is checked once, when the read is kept, against the source's column OIDs.
- **The source connection writes text as PostgreSQL's defaults do.** `Facts::raw_readable` holds `client_encoding`, `DateStyle` and `IntervalStyle`. `bytea_output` is not among them, so it is read when the connection opens, and `bytea` is copied as text only when it is `hex`.
- **Types outside the table are Python's**: arrays, `money`, `inet`, ranges, geometric types.

Each cell becomes its length and its bytes. That is one loop over `PQgetlength` and `PQgetvalue`.

### The zone

A `timestamptz` in text is written in the session's zone. pgjdbc sends the machine's zone when it connects `[measured]`, so a JDBC session is on UTC only where its machine is. Python gives up the raw path for every read of such a session, whatever its columns are.

The core needs less. A `timestamptz` parameter sent as text without an offset is read in the session's zone too. A read with none of those, no `timestamptz` column sent as text and no zone-dependent expression in its statement answers the same bytes in any zone and is served as on UTC. For the others the core runs the statement with the session's zone set for its transaction (`Statement::zone`). A zone the source does not know by the same name, or `UNKNOWN_ZONE`, is Python's.

## 6. Access, cancel and the deadline

**Access changes hold within 5 seconds on an open connection.** `_admitted` compares the sign-in's `Standing` with the watcher's readings, in memory, at each message that asks for work, and it stays where it is. A reading serves for less than 5 seconds. When a stamp moved the sign-in is resolved again, and a role that changed gives another key, so no read kept for the old role is found. The core adds no check of its own and none is needed: it is called after Python's, in the same message. A read still running when access is withdrawn finishes, as every protocol's does.

The model's own versions are the registry's `Epochs`, compared in the core at each call.

**The trace-window snapshot.** Python's kept plan is refused while the snapshot of open debug-trace windows is older than 5 seconds, until some request reads it again. Every connection then plans in full at once. All 588 refusals of one run had this cause `[measured]`. The HTTP fronts' tending thread reads it every pass while any org keeps a read, so sharing its registry removes the gap `[design]`.

**Deadline.** The request's one deadline opens at the first message of the cycle. The call is given the time left, tightened by the role's own limit. The core cancels the statement on its source when it passes, and Python answers as it does now.

**Cancel.** A CancelRequest comes on another connection and expires the running deadline. That already calls `Stop.cancel` for a statement in pgexec `[code]`. The core call takes a `Stop` that Python registers the same way, so a cancel needs no new mechanism. The client gets 57014 and keeps its connection.

**The client leaving.** Python reads the socket only between messages. In the small form a client that goes away during a read is noticed when its rows are written, as now.

## 7. The encoder

`rust/pgwire` stays the one DataRow encoder. Today every entry point is a function called from Python, and its input is Arrow batches or Python rows.

It gains one Rust entry, an implementation of the core's `Encoder` and `Writing` over `RawResult`, as `json_encoder::kept` is for JSON:

- **Copied columns** are framed by the crate's DataRow writer.
- **Converted columns** go through `pgtypes::convert`, the function every other row already takes. It accepts PostgreSQL's text for whole numbers, floats, `numeric`, dates, timestamps, times with a zone and UUIDs `[code]`. A boolean and a `bytea` in text need a reader first: `convert` would take the text `f` as true, and wants bytes for `bytea`.
- **RowDescription** is written once, when the read is kept.

The crate must build without Python for this path, since the core names no pyo3. Its error type names Python's exceptions and has to be separated.

The connection's thread waits in the call. The core's functions are async and run on one event-loop thread, and `Lending` cannot move between threads. The call therefore posts the request to a loop of the worker's own for pgwire and waits for the answer. That is the loop the full form would use.

## 8. Warnings, audit and metering

- **Warnings before the rows**, such as an old replica served while its refresh fails, come from the core's `Judged` and are sent as NOTICE messages ahead of the first DataRow.
- **A cut at the row limit** goes to Python while nothing was sent, as for HTTP. After that it cannot. pgwire may send a NOTICE after the last row, and Python's path says a cut there (REQ-1949), so the core has to report the cut to its front. Today it answers "Python's" in both cases.
- **Audit.** The core's `record` hands the record to the queue once every row is read, unless rows are left with a portal (section 5). An answer held whole is sent after that. The record is the one Python writes, under surface `pgwire`, with the statement as the client sent it. A failed statement is recorded as failed. No read is kept at the Guaranteed level.
- **Metering.** Python writes every byte through `CountingWriter`, so the count stays where it is. The core's `Meter` is not used, or the bytes would count twice.
- **Tracing.** The request span stays the handler's. The core gives the times of its two stages.

## 9. The four questions

| Asked on 2026-12-14 | Answer | Section |
|---|---|---|
| CPU and rate of both forms at many connections, and how long the small one holds the GIL | 0.48 ms against 0.11 to 0.13 ms at 64 connections. The GIL is held for at most 0.15 ms with a prepared statement, and a worker's ceiling is about 3,400 requests a second | 2 |
| Which session state rules a read out | The rows of section 4's table marked Python's, a zone the source cannot be given, and an answer over a batch that is read in parts | 4, 5 |
| Whether libpq's values can be copied into DataRow | Yes, in text and binary, where the type told to the client is the source's | 5 |
| Whether the full form reuses the small one's call and encoder | Yes, unchanged. Nothing the call takes names the owner of the socket | 10 |

## 10. The full form, if it is wanted later

Rust would accept the connection, end TLS and read the messages, and give Python what it does not serve. The core call, the encoder, the kept reads and the loop are the small form's. New would be the protocol reader, TLS and SCRAM in Rust, prepared statements and portals kept where both sides see them, and the hand-over of a connection in the middle of a session.

That last part is the cost. An HTTP request handed to Python ends there. A pgwire session goes on, and SQLAlchemy alone sends two session statements around each read. Either Rust answers `BEGIN`, `SET` and `SHOW` too, or the connection changes hands twice for each query.

It is worth building when one worker must serve more than about 3,000 requests a second, or more than about 128 busy connections. Until then more workers answer both. Plan on two for 3,000 a second, because the 3,400 measured for one is a ceiling that leaves out the key, the access check and the audit record.

## 11. Order of work and estimate

| | Job | Depends on | Size |
|---|---|---|---|
| 1 | **Casts drivers write.** Lift `'...'::date`, `::timestamp`, `::timestamptz`, `::uuid` and `'...Z'`, where the source compares the bound value as it compares the text (REQ-1877) | nothing | 1 job |
| 2 | **Encoder.** `rust/pgwire` without Python, over `RawResult`, with a result format in `pgexec::Statement` | nothing | 1 job |
| 3 | **Core call.** pgwire's `Stage`, key, values from Bind, the loop, `Stop`, warnings and the audit record | 2 | 1 job |
| 4 | **Handlers.** The kept read on the prepared statement, short Parse, Bind, Describe, Execute and Query, row limits, zones. Each request sent by both paths and compared, as `test_http_sql_adapter.py` does, with a statement prepared before its read was kept, and a role and a model changed after Parse | 3 | 1 job |
| 5 | **Measure and prove.** The table of section 2 on the build, signed in and with the query log on; the pgwire and driver conformance suites; access withdrawn on an open connection under load; cancel | 4 | 1 job |
| 6 | **BI data queries.** Extend `bi_tools/capture.py` to saved questions and dashboards with date filters, in CI, every statement kept | nothing | 1 job |

Jobs 1, 2 and 6 can run at once. Job 1 is worth doing even if the rest is not. Reads that write such a value would go from about 15 ms to about 3.

**It should take three days, and seven at most.** The nearest work is the SQL front over HTTP. Its build took one agent about three hours and was followed by a review and at least four jobs of fixes. Four such builds in a row, each with its review and fixes, are two to three days when the queue is free. pgwire has more state than HTTP, and job 4 carries most of the risk.

**If job 5 misses the line**, with more than 1 ms at 64 busy connections or a conformance score that drops, the form does not ship and the question goes back to the maintainer with the figures.

## 12. For the maintainer to decide

1. **The form.** Recommended: the small one, as above.
2. **Reads after a write in an open transaction.** Recommended: served, since a block groups nothing today.
3. **The release.** The decision of 2026-12-14 said 519. 519 and 520 are both tagged, so this needs a new target. Recommended: the next release cut after job 5 passes.
4. **Job 1 first.** Recommended: yes, on its own, ahead of the rest.
