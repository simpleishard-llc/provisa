# Kept reads over Bolt: design

How a repeated Cypher read over Bolt is answered by the compiled core of [compiled-operations.md](compiled-operations.md), section 8 (REQ-2404), and how every Bolt answer is encoded in Rust (REQ-2194). Jobs 1 to 5 of section 11 are built. It follows [pgwire-adapter-design.md](pgwire-adapter-design.md) and says only what differs. Dated 2026-12-29, read on main at `bcce1fe41c`.

The evidence tags are that page's: `[code]` read in this tree, `[measured]` run for this page as section 2 says, `[design]` proposed here.

## 1. Recommendation

**Build the small form, on one execute interface that names no engine.** Python keeps the socket, the sign-in and the session. For a kept read it hands the core the RUN message as it came. The core finds the plan, binds, runs and encodes with the GIL released, and gives back a result that PULL and DISCARD take bytes from. Python governs nothing, routes nothing, looks no one up and touches no row.

| One worker, a one-row read by key `[measured]` | Connections | Reads a second | CPU a read | Half within | 99 of 100 within |
|---|---|---|---|---|---|
| Today | 1 | 960 | 1.02 ms | 0.98 ms | 1.9 ms |
| | 8 | 830 | 1.24 ms | 8.4 ms | 30 ms |
| | 64 | 810 | 1.29 ms | 81 ms | 119 ms |
| **Small form, stood in for** | 1 | 3,110 | 0.17 ms | 0.31 ms | 0.55 ms |
| | 8 | 13,900 | 0.21 ms | 0.54 ms | 1.2 ms |
| | 64 | **14,300** | **0.23 ms** | 4.1 ms | 11 ms |

REQ-2404 allows 1 ms of processor time a request. Today's path misses it at every count of connections, and adding connections adds no reads: one processor is full. The small form leaves room for what its stand-in lacks.

The target is a repeated one-row lookup by key in under 1 ms, and no slower than the same read over pgwire (maintainer, 2026-12-29). So job 8 follows the small form in any case: Rust reads the socket itself between Python's messages (section 9). Everything built before it is used unchanged.

## 2. What was measured

The real application, one worker, unsecured, with an embedded PostgreSQL, on a 12-processor Apple M3 Pro shared with other jobs and with the clients. One run of each. **Compare figures within a table only**: the pgwire page's come from a Linux server, where its small form took 0.48 ms at 64 connections.

The small form was stood in for. The core is a call that waits 0.1 ms and computes for about 0.1 ms with the GIL released. It chooses no grant, reads no message and queues no record, and an unsecured connection has no stamps for `_admitted` to compare. Its figures are a floor for the processor time and a ceiling for the rate. At 14,300 reads a second the GIL is held for at most 0.07 ms a read.

The full form does not exist either. Its nearest relative, the same read kept over HTTP, took 0.12 ms of processor time on one connection in the same run.

### Where a read's time goes today

One connection, by stage `[measured]`. A signed-in session adds database reads that are not in it, such as the one for suspended tokens (section 4).

| Stage | Two values | A node |
|---|---|---|
| The graph session, opened and closed | 0.26 ms | 0.27 ms |
| Run on the source | 0.20 | 0.22 |
| Govern and route | 0.19 | 0.23 |
| The rest of `_execute_cypher` | 0.14 | 0.13 |
| The rest of `handle_run` | 0.11 | 0.11 |
| Node numbers | under 0.01 | 0.59 |
| Rows as Python values, packing, framing | 0.03 | 0.05 |
| All else: decode, admission, the kept translation, PULL | 0.06 | 0.06 |
| **Total** | **0.99** | **1.66** |

A node costs more because its number is asked of the control plane on each read. For one row the encoder is 3% of the time, so most of the gain on a small read is the kept plan's.

An answer of 100 nodes, the default row limit, spends 1.1 ms on Python values, 1.0 ms on numbers and 0.9 ms on packing and framing: 30 µs a row. Those three are the most jobs 1 and 4 can save on a large answer. Section 7 has what the Rust encoder takes.

### What clients send

The neo4j Python driver 6.2, recorded at the server `[measured]`:

| Call | Messages for each read |
|---|---|
| `session.run` | RUN, PULL 1000 |
| `execute_read`, `driver.execute_query` | BEGIN, RUN, PULL 1000, COMMIT |
| Any, on `neo4j://` | ROUTE, GOODBYE. The driver gives up: "Unable to retrieve routing information" |

The text was the same bytes each time, with the values in the parameters. `extra` held only the last bookmark. The driver sent no catalog query of its own. The JavaScript driver's test calls `session.run` too `[code]`, but it was not recorded.

`neo4j://` fails because `handle_route` answers a table with no router in it, and names `localhost:17687` whatever the listener's address is `[code]`. That is a defect of its own, outside this design. Until it is fixed only `bolt://` clients gain.

These calls are our own scripts, so they cannot say how often a customer repeats a read, or with which values. They show which messages surround one, and that a driver sends parameters apart from the text.

A read whose values are parameters repeats exactly, so it needs nothing from the plan-per-shape work. A value written in the text makes another read of each value, in the core as in the Cypher front. Python finds the translation of the shape for it and binds the value, then governs and routes as for any read `[code]`. The core lifts none, so each new value is Python's once. That is where `plan-per-shape-fix-3` and the `fc-*` jobs count: they make a read's first answer cheaper. A read sent again does not rest on them.

## 3. One execute interface

The Bolt front hands a kept statement to `core::source` and does not know what runs it. `Source::statement(run, values, limits, out)` is that call today `[code]`, and `Run` has two arms:

| Arm | Runs | Gives the front |
|---|---|---|
| `Run::Pg` | `ops_pgexec` on a lent connection | libpq results, to the front's `Encoder` |
| `Run::Python`, any `Statements` | a source's Python driver, DuckDB's line, a SQLite file | finished text of the front's own form |

The second arm is the obstacle. Its parts are text already encoded, so each engine needs an encoder for each front. `[design]`:

- **`Statements` gives rows.** A part is `Rows`: libpq's result, an Arrow batch, MySQL's raw result or SQLite's cells. The front's `Writing` takes `Rows`. `Run` becomes one `Arc<dyn Statements>` with `start(values, until)`, `cancel` and `closed`.
- **Text parts stay for Python's lines.** Oracle's and SQL Server's drivers give Python rows, and so does DuckDB's line for a REAL or a nanosecond time. GraphQL goes on writing those as it does. No other front takes a text part, so a read that has one is Python's there.
- **One reader of cells.** `rust/encoders/cells` turns libpq, Arrow, MySQL and Python values into one cell type `P`, and both encoders use it `[code]`. SQLite's cells still have to join it.
- **One choice of what runs a plan.** GraphQL's `_kept_field` holds it today. It moves to `kept_reads.run_of(plan, state)`, which every front calls.

An engine then needs one `Statements` in Rust, and every front has it. A front needs one `Writing`, and it has every engine.

### Fronts by engines, today `[code]`

"Rust" means that no Python runs in a served read. "Line" is a thread of Python's that calls the driver for the adapter. An empty cell is Python's, request and all.

| Front | PostgreSQL source | PostgreSQL engine | SQLite file | MySQL, Oracle, SQL Server source | DuckDB engine | Trino, ClickHouse, the warehouses |
|---|---|---|---|---|---|---|
| GraphQL | Rust | Rust | Rust | Line | Line. DuckDB's call and the encoder are Rust | |
| SQL, Cypher, SPARQL, REST, JSON:API, OData over HTTP | Rust | | | | | |
| pgwire | Python, from a kept plan | | Python, from a kept plan | Python, from a kept plan | | |
| **Bolt, after `adapter-bolt`** | **Rust** | **Rust** | | | **Rust** | |
| Flight SQL, gRPC, MCP | | | | | | |

What each empty cell needs `[design]`:

| Cell | Needs |
|---|---|
| PostgreSQL engine, any HTTP front | `_check_plan` widened to `check_route`. The connections are lent already |
| DuckDB, any front | The table below: `kept-reads-on-duckdb` |
| SQLite file, MySQL family | `sqliteexec` for every front, and a `Statements` over `mysqlexec`, whose pool Python calls today: `kept-reads-on-sqlite-and-mysql` |
| Trino | A client of its statement protocol in `rust/ops`: `kept-reads-on-trino` |
| ClickHouse, the warehouses, Oracle, SQL Server | A driver in Rust for each: `kept-reads-on-clickhouse-and-the-rest` |
| pgwire | `pgwire-core-call` and `pgwire-handlers` |
| Flight SQL, gRPC, MCP | A front of their own |

Each cell is filled when its answers equal Python's on that engine, for a full, a restricted and a masked role.

**DuckDB without the line.** `rust/duckdb_driver.rs` runs in the DuckDB library Python loaded, and its functions are exported in C `[code]`. The core takes their addresses once and calls them itself: lend, run, read the Arrow stream, interrupt, give back. What Python does around that call moves with it:

| Python's part today | In the core |
|---|---|
| The catalog gate, held for reading while a result is open | `Pool` gets `pause`, `let_go` and `resume`, as `sqliteexec::File` has. A write that moves an attachment waits for the lent connections |
| A source that is not attached, or a live relation | Not kept. An attachment that goes ends the reads of its source, as `end_sources` does |
| The first description of a statement, for its declared types, and the comparison of each answer's schema with it | Taken when the read is kept, compared on each run. Another shape is Python's |
| A REAL or a nanosecond time, written from Python rows today (`written_as_its_rows`) | The reader of cells spells them as Python does, or the read is not kept |
| `refuse_moved`, asked before the statement and at its first batch | `end_sources` ends the read. The first batch is sent only if the read is still current |
| A failure in DuckDB's words | Given back unsent, and Python words it (`source_errors`) |
| A statement in a session's own time zone, or a ClickHouse read over HTTP | Not kept |

## 4. Who owns what

Python's connection thread owns the socket, in all three of its forms (plain, TLS, WebSocket), and the state machine. The core owns a read from the message it is handed until it says "Python's" or gives a result. The result then belongs to the session, which holds it by its `qid`.

What one connection keeps, and what it means for a kept read `[code]`:

| State | Effect |
|---|---|
| User, org, roles, the sign-in's `Standing` | Section 6 |
| The database last named, and what it resolved to | The grant, below |
| The caller's graph session | Served when `graph_session_cache` knows it to hold nothing, as over HTTP. Otherwise Python's |
| Environment | Production is served. Another is Python's |
| Transaction open | None. `BEGIN` and `COMMIT` group nothing, so a read before or after a write in one reads what Python's path reads |
| Results open in a transaction, by `qid` | Each is a result of its own |
| FAILED | RUN and PULL are ignored before the core is asked |
| The protocol version | Given to the encoder |

**The grant** `[design]`. Python resolves a RUN's `db` to an org, an environment, a role and whether the operations domains are in reach. That is work for each RUN today, some of it in the database. The session keeps the outcome by the `db` string, an absent one included, once Python's path has served a RUN under it. A grant is used while `Standing` holds and is dropped with the sign-in: at LOGON, LOGOFF, a renewed sign-in, and `CREATE` or `DROP DATABASE`. Its role is the resolved one, a meta-role included. A database the principal created is no grant: another connection may drop it, so its name is resolved each time.

The suspension of token access is read from the database on each RUN today. It is a column of `user_org_memberships`, whose changes move the access stamp `[code]`, so `Standing` covers it and the kept path does not ask again. The member orgs of a multi-tenant deployment are the same table.

## 5. A read's way through

1. **RUN.** Python reads the tag and leaves the message packed. It checks `_admitted`, and calls `_hold_to_reach` with the roles of the grants it holds. One call hands the core those grants, the database BEGIN named, the message, the time left and a `Stop`.
2. **The core** reads the text, the parameters and the `extra` map, and chooses the grant by its `db`, else by BEGIN's. With no grant the RUN is Python's. It finds the plan under `Stage::Bolt`, by the text, the shape of the parameters, the role and the reach of the operations domains. It binds, runs, reads the first batch and encodes it.
3. **SUCCESS.** The core gives the field names and any warnings. Python adds `t_first`, the `qid` and the licence notice, and moves the state.
4. **PULL n, DISCARD n.** Python keeps `may_pull`, `_hold_to_reach` and `results_ended`, which are comparisons in memory. Then `result.take(n)` gives the RECORD bytes and whether more is left. Python writes them, with the closing SUCCESS and its bookmark.

The statement runs at RUN, as now, so a failure answers RUN, and the fields are known before the first PULL.

**Parameters.** PackStream says each value's type. A whole number of at most 32 bits, a finite float and a text are bound where the translation puts them in a comparison with a column of their kind `[code]`. Every other value stays in the key: a read is kept for that value alone.

**Row limits.** An answer that reaches the role's limit is Python's over HTTP. The default is 100 rows, which a `MATCH (n) RETURN n` reaches on any larger table, and it would run twice each time. On Bolt the kept statement asks for one row more than the limit. The core gives that row to nobody and reports the cut, and the last SUCCESS carries the notification. Python's path says it there too `[code]`: a client that leaves rows unread is not told. A read with a list held to the row limit is Python's. The operator's delivery threshold does not redirect Bolt (REQ-1224, amended 2026-12-29) and is no bound here.

**Rows left over.** Each result holds one encoded batch with the end of every row, so `take(n)` cuts between rows and `has_more` is known. It asks the source for the next batch when the held one runs out. `cypher-bolt-streams` comes after this and gives Python's path the same: the session then holds either kind behind one `take(n)`. Until then Python's answers are held whole, as now. A result keeps its connection to the source while rows are left. Before the session answers another RUN, it reads what is left of each open result, so a source with one connection still answers it `[code]`.

**Transactions, bookmarks, routing, RESET.** `BEGIN`, `COMMIT`, `ROLLBACK`, `ROUTE` (apart from its defect, section 2), `TELEMETRY`, `LOGON` and `LOGOFF` stay Python's handlers. None reads a table. A bookmark is met when it is given, so `bookmarks` in `extra` changes nothing. RESET, a commit, a rollback and a closed connection drop the session's results. The drop cancels a statement still running and gives its connection back.

### Node and relationship numbers

A node is sent by its registered number. The HTTP front keeps up to 100,000 of each kind in the core and gives up an answer that needs another. A graph client browses nodes it has not seen, so on Bolt that would run many reads twice.

The core instead reads the batch, collects what it has no number for, and gives that back with the rows still held: of a node its identity, label and properties, of a relationship its identity, type and properties. That is what `register_node_ids` and `register_rel_ids` write to the control plane. Python registers them in one call and hands the numbers in. The core then encodes. No statement runs twice, and a batch whose numbers are known never enters Python. Past the 100,000 the core holds, an answer asks Python for the rest, as every answer does today. As over HTTP, a known node whose properties changed is not written again until Python answers one.

### When the core does not serve it

It says "Python's" before the client has been sent anything. Python unpacks the same message and runs `handle_run` as it stands today, with the session untouched. A failure of the source is no such case: the core returns it, and Python words it with `run_failure`, as for its own.

| Always Python's | Why |
|---|---|
| Writes, `CALL`, `SHOW`, `CREATE` and `DROP DATABASE`, metric and command calls, a browser's own probes, a full-text listing | Not one read of the model |
| `tx_metadata` with a `provisa_redirect` entry | Delivered elsewhere |
| `// @provisa cache=true` | The response cache's answer. A later job, as the HTTP front serves it |
| A read of a role whose own time limit is tighter than the request's | It is answered by the terminal that holds rows whole |
| An answer with JSON in it, of a table with a JSON column `[code]` | Python takes a stored map for a node or a path by what is in it, which is known only as its row is read. The rows before it may have been given |
| What the Cypher front leaves to Python for its plan, except what only its JSON writer has no form for (a duration, a zoned date-time, a point, a map or mixed list), and what `kept_reads.check_deployment` and `check_org` refuse | The same reasons |

Whether a text is one of the first row's is decided once, when it is kept.

**How a read comes to be kept.** Python answers it first. `ObservedStatement.keep_answered` decides as it does for HTTP. Its request-reading half, the host and the headers, is split from its plan half, and Bolt gives the second one the grant. Keeping needs the registry and its tending thread to run where Bolt listens without the HTTP adapter.

## 6. Access, cancel and the deadline

**An access change holds within 5 seconds on an open connection.** `_admitted` calls `Standing.holds()` at every RUN and `may_pull` at every PULL. Both compare in memory the stamps of the platform, the org and the environment, the rules' generation, and the ends of grants and credentials `[code]`. A reading is at most 5 seconds old. When one moved, the sign-in is resolved again, which drops the grants. The core is called after that check in the same message and adds none. A model change ends the plan by its `Epochs`, and a result already open when a role changes is ended by `results_ended`, as now.

What the Cypher front checks on each request, on Bolt:

| Check | On Bolt |
|---|---|
| The caller's standing | `_admitted`, above |
| The plan's versions, and a source opened again | The core, unchanged |
| The age of a replica | The core's `judged`, unchanged. Its warning becomes a notification |
| The graph session holds nothing | The core's `sessions`, by the grant's caller |
| The audit record | Section 8 |

**The deadline** opens at RUN and covers the result until its last row is taken, as now. The core gets what is left, tightened by the role's limit, and cancels the statement at its source.

**Cancel.** Bolt has no cancel message. A driver sends RESET or closes the connection, and Python reads neither while a RUN is in progress. That stays as it is. The core call takes a `Stop`, so nothing in it prevents an interrupting RESET.

## 7. The encoder

`rust/encoders/packstream`, a crate that builds without Python. It encodes every Bolt answer. A read Python runs reaches it through a Python binding, and so do the small maps of SUCCESS and FAILURE. `packstream.py` keeps the reading of messages.

The input is the engine's batches as cells (section 3), and for each column what it holds: a value, a node, a relationship, a path, or a list or map of them. `encoder_cells::shapes` reads those shapes out of a cell, and both encoders write what it read `[code]`. The binding takes a read in two ways:

- **`records(rows, start, count, version)`** packs Python rows. `session.py` uses it for every RECORD packed from rows.
- **`Read(batches, columns)`** packs an engine's batches with no Python value made, infinities, types and money included. `provisa/bolt/answer.py` gives it each read Python runs `[code]`. A time of day with a zone is written with its offset from UTC, from an engine's batch and from libpq's result alike `[code]`. It answers nothing for a read with a cell whose Bolt form the cell does not say, and that read is packed from its rows.

Python reads the batches in one of two ways `[code]`:

- **From the cursor**, for a read of a PostgreSQL source or of the PostgreSQL engine. For the source, the encoder reads libpq's own result and no Python row is built. The same holds for the engine's, on a connection its read pool lends, whatever the number of rows. A date-time with a zone is told by its offset there, as the engine's rows hold it. A read of a Databricks view the engine reads in place comes from the driver as Python rows, a batch at a time, and those are packed.
- **From the result `_execute_plan` holds**, for every other read: another source or engine, the response cache, a list held to the row limit, a role whose own time limit is the tighter one, a replica or an engine to wait for. An Arrow result goes to the encoder as its batches.

The batches are kept until the answer is packed. If the encoder leaves one to Python, the rows are built from the same batches and the statement is not run again. The answer Python reads is still held whole until it is pulled. A kept read's is not: its batches are read and packed as the client pulls them (section 5).

The output is RECORD messages in chunks of at most 16,384 bytes. A whole batch goes in one buffer, with the end of each row noted. Identities are read from the whole batch first (section 5).

- **Versions.** 5.1, 5.3 and 5.4 have one form, the one `packstream.py` wrote to every client before. In 4.4 a node has three fields, a relationship five, an unbound relationship three, and a date-time counts local seconds under other tags. The encoder takes the version and writes 4.4 its own form `[code]`. This is the one place where its bytes differ from the old packer's.
- **Proof.** `tests/unit/packstream` keeps the old packer and compares its bytes with the encoder's, for every shape and scalar at random. Then the existing Bolt tests.

The encoder alone, before and after, on the maintainer's Mac with other work running `[measured]`. The times are medians, of 5,000 runs for one row and of three for 1,000,000. Neither side writes to a socket, and both give the same number of bytes:

| Input | Row | 1 row, before | after | 1,000,000 rows, before | after |
|---|---|---|---|---|---|
| Python rows, `records` | Three values | 2.3 µs | 0.3 µs | 2.15 s | 0.04 s |
| Python rows, `records` | A node with three properties | 8.0 µs | 0.6 µs | 8.00 s | 0.21 s |
| An Arrow batch, `Read` | Three values | 14.2 µs | 4.9 µs | 7.19 s | 0.06 s |
| An Arrow batch, `Read` | A node with three properties | 19.4 µs | 3.6 µs | 20.16 s | 0.71 s |

For a batch, "before" is Python's whole path from the batch: its values, the node shapes, the numbers put in and the packing. Finding the numbers is in neither. Served reads have the gain of the first two lines when packed from rows, and of the last two when packed from Arrow batches.

A whole read over Bolt, before and after job 4, on the maintainer's Mac with other work running `[measured]`. One signed-in connection, three values to a row, or a node with three properties. Processor time is the server process's, per read; memory is its peak while the 1,000,000 rows were read, and in brackets how far that was above what it held just before. What it held before varied from 174 MB to 798 MB. For 1 and 100 rows the time is the mean of 200 reads, whose memory does not rise by 1 MB:

| Read | 1 row, before | after | 100 rows, before | after | 1,000,000 rows, before | after | Memory, before | after |
|---|---|---|---|---|---|---|---|---|
| Values, a PostgreSQL source | 1.15 ms | 1.08 ms | 1.45 ms | 1.08 ms | 5.01 s | 0.32 s | 1,371 MB (652) | 844 MB (97) |
| Nodes, a PostgreSQL source | 1.96 ms | 2.00 ms | 4.02 ms | 2.48 ms | 49.5 s | 32.4 s | 2,602 MB (2,067) | 1,823 MB (1,026) |
| Values, the PostgreSQL engine over two sources | 2.31 ms | 2.09 ms | 9.13 ms | 7.15 ms | 5.25 s | 1.04 s | 1,192 MB (1,018) | 600 MB (421) |

The 1,000,000 nodes were new, so both times include giving each its number in the control plane. Read again with their numbers given, they took 33.6 s before and 13.1 s after, with peaks of 3,111 MB (746) and 1,996 MB (522). Most of what is left is looking up the numbers. One row is no faster: a second run of the one-node read took 1.35 ms before and 2.09 ms after, where the first run showed no difference.

## 8. Warnings, audit and metering

**Notifications** are in RUN's SUCCESS. The core gives its warnings with the fields. What is known only later, a cut at the row limit, goes in the last PULL's SUCCESS.

**Audit.** The core's `record` queues the record Python would write, under surface `bolt`, with the text as sent. It is queued when the result ends: its last row, a DISCARD, or the session dropping it. It counts the rows the client was given, and so does the record of a read Python answers `[code]`. The Guaranteed level keeps no read.

**Metering.** Python writes every byte, so `egress.report` counts as now, and the core's `Meter` stays unused.

**Tracing.** The span `bolt.run` stays Python's. The core gives its times.

## 9. The full form: Rust reads the socket

This is job 8 (maintainer, 2026-12-29: "Make it firm"). Built on PostgreSQL, source and engine `[code]`: `rust/ops/http_graphql/src/lent.rs`, `BoltSession.lend`.

A connection does not change owner for good. Between two messages its thread lends the plain-TCP socket to the adapter and waits without the GIL. The adapter reads messages and answers these:

- `BEGIN`, `COMMIT`, `ROLLBACK`, `RESET` and `TELEMETRY`, with no result open;
- a RUN that has a kept read, with no other result open;
- the PULLs of that RUN's result, and a DISCARD of all that is left of it.

Any other message, and one longer than 64 KB that has not come whole, goes back to Python as the client sent it, with where the session stands: whether a transaction is open, its database, the next result's number, the open result. Python answers that one message and lends the socket again.

**What is looked at again.** A socket is lent under four things, and each RUN and PULL is answered only while all four are as they were:

- the number of the model the session's databases were resolved under (`model_epochs`);
- the access stamps, read from the same watch as `Standing.holds`, no more than five seconds old;
- the earliest end among the credential, the grants and the reach lists;
- for a session an outside directory answers for, how long its last answer holds.

Rust decides nothing when one differs. It gives the message back, and Python's own checks say what follows. A session whose environment row is read for each statement is not lent.

**A RUN that was asked and not answered** goes back with the reason or the failure, and Python does not ask the core again. An answer that carries warnings, or may have to wait for its client on its connection, goes back before the client is told of it.

**The deadline.** A RUN's time starts when its message is read. A write to a client that takes nothing waits no longer than that time, and the client is then told of it after the last whole record. A stopping server ends the statements of lent connections with the others.

**What is written** is the same: the audit record, the bytes metered, and for a sampled request its span and metrics. The adapter's tending task writes those after the answer, 256 at a time.

A connection with TLS, one over WebSocket, and one whose messages are logged at DEBUG keep calling the core from Python.

## 10. The four questions

| Asked on 2026-12-14 | Answer | Section |
|---|---|---|
| CPU and rate of both forms at many connections, the hold on the GIL, a worker's ceiling | 0.23 ms and 14,300 reads a second at 64 connections, against 1.29 ms and 810 today. The full form is about 0.12 ms. The GIL is held for at most 0.07 ms, and the ceiling is the rate given | 1, 2 |
| Which session state rules a read out | A graph session that holds something or is not known to be empty, an environment other than production, a redirect in `tx_metadata`. A transaction that has written does not. Bolt has no temporary tables or session settings of SQL's kind. A result read in parts is served | 4, 5 |
| Whether libpq's values can be copied | Text can, after its PackStream length. Whole numbers, floats and temporal values are binary in PackStream and are converted | 7 |
| Whether the full form reuses the small one's call and encoder | Yes, unchanged | 9 |

## 11. Order of work and estimate

Each job lands by itself on main.

| | Job | Depends on | Size |
|---|---|---|---|
| 1 | **Encoder.** Built `[code]`. `rust/encoders/packstream` and its Python binding, on one reader of cells and graph shapes shared with JSON. It replaces `pack_message` for every RECORD. Measured alone, before and after, at 1 row and 1,000,000 | nothing | 1 job |
| 2 | **Execute interface.** Built `[code]`. `Rows` out of `Statements`, one `Run`, `kept_reads.run_of`. No front behaves otherwise | nothing | 1 job |
| 3 | **The call from a thread.** Built `[code]`. A loop of the worker's own, a blocking call with `Stop`, a result with `take(n)`, the cut reported. Written once, for pgwire and Bolt: `pgwire-core-call` then adds only what is pgwire's | 2 | 1 job |
| 4 | **Python's path feeds batches.** Built `[code]`. `_execute_cypher` hands the encoder the engine's batches and the numbers, in place of `assemble_rows` and dictionaries | 1 | 1 job |
| 5 | **Keeping and serving**, on PostgreSQL, source and engine. Built `[code]`: `provisa/bolt/kept.py`, `rust/ops/http_graphql/src/bolt.rs`. The plan half of `keep_answered`, `Stage::Bolt`, the grants, the short RUN, PULL and DISCARD, unknown numbers handed back. Each read sent by both paths and compared, with a restricted role and one with masks | 3, 4 | 1 job, the largest |
| 6 | **DuckDB**, for Bolt: `Statements` over the exported functions, with the gate. `kept-reads-on-duckdb` then takes the other fronts to it | 5 | 1 job |
| 7 | **Measure and prove.** The table of section 1 on the build, signed in, on both engines. Bolt conformance, access withdrawn on an open connection under load, the deadline, a connection closed with rows left | 6 | 1 job |
| 8 | **Rust reads the socket** (section 9). Built on PostgreSQL `[code]`. Held to the target of section 1: a repeated one-row lookup by key, signed in, under 1 ms and no slower than over pgwire, both measured side by side on one machine | 7 | 1 to 2 jobs |

Jobs 1 and 4 are built, and job 2 needs nothing from it: job 1 owns the encoder crates, job 2 `core/source.rs` and `kept_reads.py`. A whole number past 64 bits is refused by the encoder until `bolt-large-int-pack` settles its answer. `cypher-bolt-streams` follows job 5, since both edit `session.py`.

**Jobs 1 to 7 should take three to four days, and seven at most.** The basis is the pgwire page's: a front of this kind took one agent about three hours, then a review and several fixes. Job 8 adds one to two days, so all eight should take four to six days, and nine at most.
