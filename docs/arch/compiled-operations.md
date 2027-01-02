# Compiled operations of the warm request path

The interface each compiled operation of REQ-2404 offers, and how an adapter composes them to serve a kept read without the GIL. The types are in `rust/ops`; this page gives the rules the types cannot state. Dated 2026-12-12, on main at `70bb68412c`.

| Evidence tag | Meaning |
|---|---|
| `[code]` | read in this tree |
| `[measured]` | `demo/named/perf/bench/results/small-query-gap-2026-12-11.md`, trips_1 at one connection |
| `[design]` | decided here, built by the job named |

## 1. The parts

| Crate | Module | Owns | Built by |
|---|---|---|---|
| `rust/ops/token` | `provisa._encoders.token` | JWT signature and claims, the unsecured role header, resolved principals | rust-ops-token |
| `rust/ops/plans` | `provisa._encoders.plans` | kept plans, their keys, the versions they are valid under | rust-ops-plans |
| `rust/ops/bind` | `provisa._encoders.bind` | a kept statement's values | rust-ops-bind |
| `rust/ops/pgexec` | `provisa._encoders.pgexec` | one statement on one lent PostgreSQL connection, up to the deadline | rust-ops-pgexec |
| `rust/ops/audit` | `provisa._encoders.audit` | audit records between the request and the writer thread | rust-ops-audit |
| `rust/ops/redis` | `provisa._encoders.redis` | reads of the response cache's Redis, on the listener's event loop | cached-read-compiled |
| `rust/encoders/json` | `provisa._encoders.json` | the answer's JSON (exists) | done, REQ-2194 |
| `rust/ops/listener` | `provisa._encoders.listener` | the worker's HTTP socket, TLS, and the hand-over of a connection to uvicorn | rust-ops-listener |
| `rust/ops/http_graphql` | `provisa._encoders.http_graphql` | the core every front uses (section 8), HTTP framing, and the GraphQL front | rust-ops-http-graphql, adapter-shared-core |
| `rust/ops/mysqlexec` | `provisa._encoders.mysqlexec` | the MySQL driver: its pool, sign-in, TLS, one statement up to the deadline, its raw result (REQ-2415) | mysql-rust-driver |
| `rust/ops/sqliteexec` | `provisa._encoders.sqliteexec` | the SQLite files the adapter reads: a file's read-only connections, one statement up to the deadline, its cells (REQ-2444) | adapter-sqlite |
| `rust/ops/graph` | `provisa._encoders.graph` | a projected graph as arrays: made from columns, its binary form in the control plane, what an algorithm runs over, the algorithms, and the copies a worker keeps (REQ-2448) | graph-algorithms-on-arrays, graph-algorithms-in-rust |

Each crate has two halves. `src/lib.rs` is the core. It does not name pyo3, so it cannot take the GIL, and `cargo test -p ops_<name>` in `rust/encoders` runs it with no Python. `src/python.rs`, behind the `python` feature, is the module Python imports. `tests/unit/test_compiled_operations.py` holds both rules and runs the crates' tests.

One part is no crate. `rust/duckdb_driver.rs` is DuckDB's own call for the engine's kept reads (REQ-2404): a DuckDB extension, `provisa_driver`, written against DuckDB's C API and compiled by `rustc` alone. It runs in the DuckDB library Python has loaded, on the engine's open database, and `provisa/federation/duckdb_driver.py` is its one Python caller. `scripts/ci/mirror_duckdb_extensions.py` builds and signs it for each platform, and it ships in `provisa-duckdb-ext` beside `postgres_scanner`. Where it does not load, DuckDB's Python driver makes the call and the log says so once.

The crates are members of `rust/encoders`' workspace, so they share its `Cargo.lock`. A changed dependency means running `scripts/rust-third-party-notices.sh` and committing the notices with the lock. A new class needs its entry in `provisa/_encoders/<name>.pyi`. A new crate needs a workspace member, a dependency and an `add_encoder` line in `rust/encoders`, and its name in the two `OPERATIONS` lists. The images, the sdist, the uv cache keys and the local start already take all of `rust/ops`.

The traits in the crates, and what implements each:

- `TokenCheck`: `token::Checker`; `provisa/auth/token_check.py` is its one Python caller `[code]`.
- `Principals` (a type, no trait): filled by `provisa/auth/kept_principals.py`.
- `KeptPlans`: `plans::Registry`.
- `Bind`: `bind::Binder`.
- `Queue`: `audit::Bounded`; `provisa/audit/writer.py` is its one Python caller `[code]`.

`pgexec` has its implementation, as the types section 5 names. Each job writes the one implementation of its own and points every present caller at it. It may extend its types. A change to a type another crate uses is reported as a contract change.

### Rules for every part

Six rules hold in all the crates. The first is what makes the rest worth having: a part that reads a Python object needs the GIL, and one GIL take puts the request back in the queue this work removes.

1. **No Python object is read on the hot path.** An `Arc` may keep one alive. It is dropped wherever the last request ends, and pyo3 defers that decref until the GIL is next held.
2. **Python publishes snapshots.** A snapshot is immutable. Publishing swaps one `Arc` under a lock held for the swap alone, so a request reads one whole version and never a mixture.
3. **A version is compared for equality.** Any difference is a miss. No part decides whether a change matters.
4. **No verdict means Python.** A part that cannot answer says so (`Undecided`, `Miss`, `Refusal::Variable`), and the request goes to the Python pipeline whole. A refusal is final and is never retried on an older implementation.
5. **A clock is an argument**, so a test supplies it.
6. **Secrets are never shown.** `Debug`, `repr` and error text hold no token, key or bound value.

## 2. Token check

**Owns.** `TokenCheck::check(token, now)` answers `Valid(Claims)`, `Refused(Refusal)` or `Undecided`. What the token proves is kept apart from what its holder may do, which is a `Principal`.

**What Python hands it, and when.** A `Rules` snapshot per provider, at its first token and when its keys are read. Rules are of two kinds that never mix: a deployment's one HS256 secret, or the RS256 keys of a JWKS by `kid`. So a token cannot choose how it is checked.

| Caller today `[code]` | Algorithm | Required claims | Audience and issuer |
|---|---|---|---|
| `auth/providers/simple.py` | HS256 | sub, username | none |
| `auth/providers/basic.py` (session) | HS256 | none; the account is then read | none |
| `auth/session_token.py` (ldap, saml) | HS256 | exp, aud, sub | aud is the provider's name |
| `auth/superuser.py` (two sites) | HS256 | none | none |
| `auth/providers/keycloak.py`, `oauth.py` | RS256, JWKS | exp, iss, aud | both |

The unsecured role header is parsed to a `RoleHeader`. Which roles it may name, derived roles and the refusal of a meta-role's name stay in `auth/middleware.py`, whose result is a `Principal`.

**Invalidation.**

- A changed provider setting moves `auth_reconfig_generation`. Python builds new `Rules` with a higher `generation`.
- A rotated key arrives as a token naming a `kid` the snapshot lacks, or as `keys_valid_until` passing. Both answer `Undecided(KeysStale)`. Python reads the JWKS, publishes, and the check runs once more. A `kid` still unknown is then refused with the text raised today.
- A model or role change does not touch `Rules`. It ends the `Principal`.

**Principals.** `auth/middleware.py` reads the database on every authenticated request: the bootstrap slot, role grants and memberships `[code]`. A kept request cannot do that in Python. Python resolves a bearer credential once in full and keeps the `Principal` in `token::Principals`, found by the SHA-256 of the credential, the org named by the host, the role header and the environment header `[code]`. `Principal::in_force` ends it when any of these moves:

- `AccessStamp.grants`, the `access` kind of `config_stamp`: one stamp on the platform plane, one in the deployment's own org and one in the request's org. Database triggers advance it in the transaction of every write to role grants, roles, memberships, accounts and access tokens. A write of bookkeeping columns alone (last seen, last used) does not;
- `AccessStamp.serving`, the authentication configuration's generation and the model stamp the org's runtime was loaded at. The process knows both without a read;
- `valid_until`, the earliest of the token's end, the end of the keys it was checked with and the first grant to expire.

**A revocation holds within 5 seconds of its save** `[code]` (REQ-2404). Each worker has a watcher (`auth/access_watch.py`) that reads the `access` stamps its requests rest on once a second, on a thread and connections of its own. `token::Watch` keeps each reading with the moment its read began. `Principals::find` gives a `Candidate`, which says nothing about the caller. `Principals::settle` compares it with the reading in memory, then gives the `Principal` or drops everything that rested on a stamp that moved. No request asks the control plane for this.

The 5 seconds rest on the reading's age alone:

- A reading serves requests for less than 5 seconds from the instant its read began. A write it did not see was saved after that instant. Age is taken by whichever of the machine's two clocks says more, so a suspended machine's readings are old when it wakes.
- A watcher that stalls, dies or loses its connection lets the readings lapse. The next request then reads the stamps itself (`AccessWatch.reading`), in Python: the adapter hands it over, and serves again from that reading. So a stalled watcher costs one request in 5 seconds its place in the adapter.
- A request that cannot read them has no verdict. The adapter hands it to Python, whose own reads fail with the control plane. A pgwire or Bolt statement is refused, and its connection stays open.
- The interval is fixed. `config.reload_interval` says how soon a changed model is loaded and has no part in this.

There is no notification. One would shorten the second between two reads, and the bound would still have to hold with the notification lost.

**pgwire and Bolt** sign in once and stay connected, so each connection keeps a `Standing` (`auth/standing.py`): the stamps as they were before its credential was checked, and the moment its first grant or token ends. Before each statement it is compared in memory. When a stamp moved, the connection resolves its sign-in again: it goes on with the roles it now holds, or it ends when its account, token, membership or role is gone. The other protocols authenticate each request in full and keep nothing.

Three rules keep the Python half (`auth/kept_principals.py`) as strict:

- The stamps a principal is kept under were read before its credential was resolved, so a write made meanwhile ends the result.
- When a stamp has moved, the org's model is brought current before the request is resolved, so a redefined role takes effect on that request too.
- A principal is kept only when the stamps and an instant say everything that can end it. Python resolves every request of the others: a password, a directory (ldap), an environment other than production, a derived role, entitlements of the person's own, a sandbox, and the break-glass and superuser accounts.

Nothing is kept until an adapter calls `kept_principals.open_store`. It opens none where the platform and tenant planes are two databases, since one statement cannot read both; those deployments authenticate in Python.

An HTTP Basic credential always goes to Python. A locked account must refuse even the right password (REQ-1393), and only the Python throttle knows the lock. The last-seen write each request makes is batched by the audit writer's thread.

**Where it is stricter than PyJWT** `[code]`. Three things PyJWT accepts are refused: JSON in UTF-16 or UTF-32 (RFC 7519 allows UTF-8 alone), an instant written as text in digits that are not ASCII, and an RSA key under 1,024 or over 8,192 bits. RS256 naming a JWKS key of another type, which fails in PyJWT with a `TypeError`, is refused with the text PyJWT has for a key that is not RSA.

**Refusals.** `Refusal` carries the PyJWT class and text, because callers catch the class and some surfaces show the text. The differential tests run the same tokens through PyJWT and this check. They cover expired, not yet valid, wrong audience, wrong issuer, each missing claim, wrong key, tampered payload, `alg: none`, HS256 signed with an RS256 public key, and malformed segments.

**Without the GIL.** All of `check` and the principal lookup. Reading a JWKS is Python's.

## 3. Kept plans

**Owns.** One registry per org runtime, as `compiled_query_cache` is today `[code]`. A key names no org or environment, so a lookup cannot cross one. The store is bounded by bytes and by number, and drops the least recently used.

**One registry, two kinds of plan.** `Registry<V, P>` keeps a plan `P` with the versions `V` it was made under, and a lookup names both. `[code]`

| Used by | `V` | `P` |
|---|---|---|
| A compiled adapter, through `KeptPlans` | `Epochs`, the set last published | `Kept<S>` |
| The Python pipeline, through `governed_plan.PlanSlot` | the model version, the two governance settings by value, and the governance objects by identity | the governed statement, parsed document or translation |
| One governed statement's decisions, through `governed_plan.DecisionSlot` | what each decision reads: the engine, the replica generation, the hot and view generations, the session zone | its lowering, its engine form, its route |

The Python pipeline keeps a plan while the hot tier, a view or a replica changes, and decides again only what reads the one that moved. `Kept<S>` holds every decision, so any version ends it. The request then goes to Python, which still holds the governed statement.

Python's plans are Python objects of unknown size, so their registry is bounded by number (4,096). A plan made under other versions is not dropped by the lookup that finds it: a request that began before a model change must not drop the plan made after it.

**The key.** `Key` is the surface, the query digest, the shape digest, the role, the entitlement mask digest (REQ-2219) and the selected domains' digest (REQ-2253).

`shape` is how variables are handled. The compiler marks each variable of a document as *bound*, meaning its value only reaches the statement as a parameter, or *compiled*, meaning the plan depends on it (`@include(if:)`, an ordering, a limit that changes the route). The registry keeps that list by query digest. A lookup hashes the compiled variables by name and value, and the bound ones by name and by whether they are absent, null or given. A document seen for the first time has no list, which is a miss.

**What Python hands it, and when.**

- `keep(key, Kept)` after the pipeline has answered a read once and found it eligible.
- `publish(Epochs)` when any version moves, and `close()` when a rebuild begins.

**Compiled once.** Requests that miss on one key under the same versions at the same time are one compile. `Registry::claim` gives the first a `Ticket` and the others its `Flight`. `[code]`

- The plan goes to every request waiting. They looked under the versions it was made under, so each gets what it would have made itself. It is kept for later requests only while those versions are in force.
- A request that looks after a change names other versions, so it never joins a compile begun before it.
- A ticket dropped without an answer is a failed compile. Nothing is kept, and one of those waiting compiles next.
- A statement that is not one to keep (a write, a statement that runs a registered command) is answered by each request's own compile. That is remembered for the versions, so the next requests do not wait for one another.
- Each waiter keeps its own deadline. Its expiry, or its client leaving, ends the wait and not the compile.

A request with no GIL does not wait: a miss goes to Python, and Python waits.

**Eligible reads.** A single PostgreSQL source on the DIRECT route, or one statement on the PostgreSQL federation engine that states it returns at most one batch, buffered, with a raw-readable result. The plan has no response-cache opt-in, redirect, materialization, scratch table, code source, vector call, time travel, catalog setting or engine landing. Its answer raised no warning but that of an old copy (below), and its org's plan sets no ceiling the engine must enforce. Any other read is not kept here, and Python keeps its own plan as it does now.

**A read on the PostgreSQL engine** (amended 2026-12-16) is read by Python as a direct PostgreSQL read is, so the adapter can keep it. psycopg2, which reads every other engine statement, loads a libpq of its own, and pgexec cannot run on its connections. So the engine runtime also opens psycopg's pool on the engine's database, with a `Lender` of its own (`PgFederationRuntime.lent_pool`, at most 10 connections, as the psycopg2 pool). A GraphQL field whose engine statement fits one batch, has no session settings and no tier ceiling, and names no in-place Databricks view is read through that pool (`_lent_plan_rows`, `EngineRuntime.execute_engine_lent`). The adapter is lent the same connections, and Python gives them back to that lender. As each is given back, `Session.wipe` sends the statements that undo what a read may have left on it (a setting, a lock, a temporary table), and nothing waits for them there. A direct PostgreSQL source's connections are given back the same way, except behind PgBouncer, which may run the statements on another session. A server is sent only the statements it takes, asked once as the driver connects: CockroachDB lacks some of PostgreSQL's functions. The next run takes their results before it sends its own statement, and a connection whose wipe failed runs nothing and is closed `[code]`. Every table the statement reads is attached first, as for every read, and the read is refused when the engine must be woken or a code source's sidecar started for it `[code]`.

**Replica facts** (amended 2026-12-14). A kept read holds no verdict on the replicas it reads `[code]`. For each one it holds what a read of it asks (`query_residency.JudgedReplica`): the org environment's facts table (`ops_freshness::Table`), the replica's key, the reader's rule of age, whether the read is load-protected, and the store it reads. The adapter asks the table on every request, before the request is counted, run or answered (`core/replicas.rs`), and Python's own reads take their verdict from the same table:

| Verdict | The request |
|---|---|
| Every replica is fresh for the reader | Answered |
| One is past its freshness, and its source gives no freshness guarantee | Answered from the old copy; the worker's background reader asks for its refresh after (amended 2026-12-24) |
| The same, and its last refresh failed | Answered from the old copy, with the warning in `extensions.warnings` and in `X-Provisa-Warnings` |
| Anything else | Python's, which asks for the refresh |

The table remembers each replica a read was answered the old copy of, whichever path judged the read (`Table::take_past`). The background reader takes those every 0.1 s, re-reads their records in one statement, and asks for a build of each one still past its freshness with none coming. A burst makes one request, and one that fails is owed until it is made. A replica whose refresh is already asked for, running or failed waits for the pass that re-reads every record, once a second (`Table::take_due`), so a finished refresh shows up to a second later. That pass costs little while nothing changes: on a PostgreSQL control plane the rows are compared in the crate, without the GIL, with the ones the entries were published from (`Table::changed`), and Python builds only the records whose row differs. On another control plane every record is built. The reader gives way to requests between every 20 records it publishes. While no reader runs, no copy is published as one that may be read old, and such a read is Python's, which asks for the refresh before it answers (`ReplicaStateView.kept`) `[code]`.

A new build of a replica moves no epoch by itself. The next request reads the new copy, and its audit records name the build the facts give at that moment (`provenance.answered_from`). One thing a landing does still ends kept reads on the PostgreSQL engine: it builds the copy's indexes anew, and a worker that reads them before they are built, or after, sets `source_indexes` (`read_copies`), which moves the turn of the copy's table (`model_epochs.tables_moved`). Each kept read of that table is then Python's once and kept again; the reads of other tables stay kept. The copy of a stored view can answer reads of the tables it is built from, so a change of its indexes moves the epoch and ends every kept read. A copy that stops fitting the model still ends the kept reads of it (`ReplicaStateView.await_definition`). Whether a copy fits is judged on every worker (amended 2026-12-23): each of Python's reads gives the table the columns its own model declares (`ReplicaStateView.model_declares`), and an entry whose copy lacks one of them, or holds it with another type, is dropped. So a worker that only answers queries, where no convergence runs, never serves a copy without a column added to the model. A table nobody has read for a minute is retired: a kept read that holds it is Python's, which keeps the read again with a new table.

Four reads stay Python's, because more than the facts decides them: one of a source gated on freshness, one of a replica kept in another region, one of a table landed row by row, and one of a table read live while its replica is first built (`Residency.by_facts` is None).

What a 1-row read of a replicated table costs `[measured]`, server process only, `audit.query_log` off, on the Linux development server (2026-12-23). `tests/unit/test_http_graphql_adapter_pg_engine.py` prints it. "Before" is `main` at 4177633572:

| The replica | CPU before | CPU after | Requests a second before | After | The adapter's share before, at least | After, at least |
|---|---|---|---|---|---|---|
| Fresh | 0.26 to 0.29 ms | 0.28 to 0.36 ms | 4992 to 6052 | 3953 to 5722 | 100.0% | 100.0% |
| Refreshed every few seconds under the reads | 0.40 to 0.47 ms | 0.30 to 0.35 ms | 2643 to 3041 | 3611 to 4947 | 99.0% | 100.0% |
| Old, its refresh failed | 18.53 to 20.54 ms | 0.32 to 0.35 ms | 59 to 70 | 2778 to 3492 | 0.0% | 100.0% |

Before is two runs and after is five, on a host other jobs share. The refreshed table had a primary key in the first run before and the first three after, and none in the others. A fresh copy was the adapter's before too, and may cost a few hundredths of a millisecond more now that each request judges it.

**What a `Kept` holds.** Its `served` part is the adapter's: for HTTP GraphQL, each root field's `bind::Template`, `pgexec::Statement`, encoder plan and row bound, and the request's audit constant. A buffered read runs with the threshold bound of REQ-1224. An answer past it is discarded and the request goes to Python.

**Invalidation.** `Kept::in_force` compares the whole `Epochs` and the clock.

| Field | What moves it |
|---|---|
| `model` | `schema_boot_id`, `schema_version`: every model, role, filter, mask and relationship change |
| `governance` | a change to the default row limit or high security |
| `replicas` | `replica_routes.generation` |
| `hot` | a table held in memory for every read (`hot: true`, or rows a statement fetched) loaded or dropped. One held for the engine's reads alone moves nothing: a kept statement has none of its rows, and a GraphQL read that DuckDB or PostgreSQL runs as the engine is given none and holds none |
| `views` | `mv_registry.generation` |
| `sources` | a source attached, detached, rebound or given new credentials |
| `engine` | the federation engine replaced |
| `valid_until` | a load window opening |

A change made on another worker arrives when the config watcher reloads, within `config.reload_interval` (2 seconds by default) `[code]`. That is today's rule and stays. A role's own definition and row filters are part of the model and arrive this way; who holds the role does not (section 2).

`keep` refuses a plan whose epochs are not those in force, so a model change during a first compile keeps nothing. A request that found its plan before a `publish` finishes on it, as a request already past its lookup does now.

**Never kept.** The caller's user, session values, trace and provenance stamp (REQ-1176). Each served request is stamped by its own audit event. When Python serves a kept plan it mints its stamp per request as it does now.

**What publishes.** No one yet. `Epochs` has no reader until the first adapter keeps a `Kept<S>`, so the adapter's job adds the calls to `publish` and `close` where each field above moves. `federation.model_answers` is made once per model version and is the natural place for the model's.

**Without the GIL.** Hashing, lookup, comparison, dropping. Keeping is Python's.

## 4. Binding

**Owns.** `Binder`. `bind(template, inputs)` binds a request. `bind_values(written, values)` is for callers that hold the values in `$1..$n` order. `[code]`

**What Python hands it, and when.** A `Written` when a statement is written for a style and a count of values: its text, its `Style`, the `order` a positional style binds in, and, for a style that writes its values, the holes they are written in. A `Template` when a plan is kept: a `Written` and a `Slot` for each value. `Style` has every style of `bind_style.py` under the same name.

**Who uses it.** `bind_style.Written.bind`, which is every statement `Lowered.bound` binds: every source driver and every engine backend. Trino over Flight runs each statement in `EXECUTE IMMEDIATE`, and that form is kept too. A statement in another wrapper (an `EXPLAIN`, a redirect's `CREATE TABLE AS`) is written for its one request by `bound_text`. `[code]`

**Rules.**

- In every style but three, a value is sent beside the statement and its text never changes. `inline`, `clickhouse` and `execute_immediate` write text from values. Their statement is kept with holes, and each request's literals are put in them, exactly as the Python style writes them.
- `bind_style.py` marks the holes as it writes the statement, with a number drawn for that one write. A string in the statement is never read as a hole, and a value's text is never read again.
- The binder has a literal for null, booleans, numbers and text, and for bytes and arrays in Trino. For a value of any other type (a date, a decimal, a tuple) the Python wrapper asks the style's own writer. With no Python the answer is `Refusal::Literal`, and the request goes to Python.
- A wrong count is `Refusal::Count`, whose text is `ParametersDoNotFit`'s.
- A variable of its declared type binds as the request gave it, which is what the compiler binds. One that is missing or of another type is `Refusal::Variable`: nothing is converted, and the request goes to Python.
- A session value is read for each caller (REQ-1877). An absent one is NULL, so the filter matches no row. A list setting is split at its commas, as `expand_list_settings` splits it, and binds as one array. Its filter is written `= ANY($n)`.
- A bound session value must select the same rows as the literal `_with_session_values` writes. On PostgreSQL both are of unknown type and take the column's, so the parameter is sent with type oid 0.

The Python pipeline writes session values into the governed statement as literals (`_with_session_values`) and marks each one `[code]`. The SQL front (section 8) gives each marked literal a `Slot::Session` when it makes a `Template`.

**What PostgreSQL is sent.** `postgres::wire(values)` turns bound values into the `pgexec::Values` an `Exchange` sends, and the type of each. `[code]`

- Every value has the bytes, the type and the format psycopg gives it on the Python path. Booleans, integers, floats, bytes and integers past 64 bits go in binary. Text, decimals and arrays go as text.
- An integer's type follows its size (`int2`, `int4`, `int8`, then `numeric`), so `Statement.types` is made for each request. A session value and a list of them have type oid 0.
- The text is UTF-8, so the connection's `Facts.raw_readable` must hold.
- A text holding a NUL and an array of mixed kinds are `Refusal::Wire`, and the request goes to Python.

**Invalidation.** None of its own. A template belongs to a kept plan and ends with it. A `Written` ends with the tree it was written from.

**Without the GIL.** `bind` for values already in Rust. A value given as a Python object is converted first, under the GIL, by the module's wrapper.

## 5. PostgreSQL execute

**Owns.** One statement on one connection: prepare once, send, wait, read the raw result, cancel. psycopg still opens, configures, ages and closes connections.

**What Python hands it, and when.** At connect, the path of the libpq psycopg loaded, through the call `pgraw` already makes (`_prepare_raw_reader`). `pgraw` and `pgexec` read through one table of its functions (`libpq.rs`). The first time a connection is lent, `conn.pgconn` and a `Facts`, which make its `Session`. The session keeps what the connection has prepared and lives as long as the connection object.

**The lender.** Two pools would break the source's `pool_max`. `Lender` is the one place a connection is lent, and `_borrow`, `borrow_raw` and the compiled adapter all use it. It holds idle connections checked out of psycopg's pool. When it has none, it grants the caller a place to ask psycopg's pool for one, which may open it. The place ends with `returned`. A read of the compiled adapter that is granted that place keeps waiting in the line: a thread of Python's opens the connection with the grant (`PostgreSQLDriver.open_for`) and lends it there, and the read takes whichever connection comes first. Where none can be opened, the read raises what psycopg's pool raised. A connection past psycopg's maximum lifetime is given back with `putconn`, which closes it, and `returned` follows. A caller waits at most `min(10 s, the time left)` `[code]`, in arrival order. The connection returned last is lent first, of those whose wipe the server has answered; when it has answered none, the one wiped first is lent, and its borrower's statement is sent after the wipe. The run that follows a wipe takes its results itself, without Python (`Run::take_wiped`); where the server refused the wipe, that run raises the refusal, its statement is not sent and the connection is closed. Connections past the pool's smallest size that stay idle for psycopg's `max_idle` go back to its pool, which closes them.

**An exchange.** `Run` is the one state machine: `advance` does what can be done without blocking and names what the socket must be ready for. `Session.run`, the Python driver's call, loops over it and `poll` with the GIL released, and has psycopg take each result, so a row reader and an exception are psycopg's own. `Exchange` is the same `Run` for a caller with no Python: it owns its result as a `RawResult`. The listener registers its socket with the event loop, calls `readable` and then `step`.

**Rows as they arrive.** `Exchange.in_chunks` and `Session.read` ask libpq for a statement's rows so many to a result (`PQsetChunkedRowsMode`). It is still one statement and one round trip, with no transaction and no cursor. Each chunk is taken as it arrives, so libpq holds no more of the answer than one chunk and what is in its read buffer. A caller that stops taking them stops reading the socket, and the server waits. The adapter reads every statement so. The Python driver does too, 1,000 rows at a time, for a read whose own limit does not fit one batch of 65,536. Its connection goes back with the last row. A stream closed before that cancels its statement and drops what still arrives.

**Rules.**

- A prepared name is a function of the text and parameter types with a prefix of its own, so psycopg's `_pg3_` names never collide. A connection keeps the 100 most recently used, as `_PREPARED_MAX` sets `[code]`.
- `Facts.prepares` is false behind PgBouncer. The statement then goes whole, unnamed.
- `Statement.zone` set means one transaction around the statement with `set_config('TimeZone', …, true)`, and a `ROLLBACK` if the statement fails. The Python driver opens that transaction itself and reads the result inside it: psycopg reads a `timestamptz` in the zone its connection is on.
- `Statement.result` is the format of the whole result, text or binary: libpq's `resultFormat`. The HTTP fronts ask for text. A kept pgwire read asks for the format its client's Bind decides ([pgwire-adapter-design.md](pgwire-adapter-design.md), section 5).
- A statement refused with "cached plan must not change result type" (SQLSTATE 0A000) or an unknown prepared name (26000) is prepared again only where psycopg does so today. Otherwise it is a failure.

- A result tagged `DROP …` or `ROLLBACK` makes the session forget every prepared statement and send `DEALLOCATE ALL`, as psycopg does.
- A statement with no values goes by the simple protocol behind PgBouncer, when its result is text. That protocol answers only in text, so one asked for in binary goes by the extended protocol with no values.

**The deadline (REQ-1905).** At the deadline, or when the client leaves, `Stop.cancel` sends the server's cancel request on a socket and a thread of its own and returns at once. The exchange has the watchdog's grace of 0.25 s to end. Past it the connection is discarded unread.

A server drops a cancel that finds the session between two statements, so one cancel can end nothing. Once cancelled, an exchange sends no further part of the caller's statement. If the server may still run what was sent, `abandoned.rs` keeps a handle on the discarded connection's socket and asks again, at intervals that double from 0.25 s to 5 s, until the server has closed the connection. That connection is never lent again, so the later requests reach no other statement.

| Exchange ended by | Connection |
|---|---|
| a result, or the server's refusal of the statement | `Keep` |
| the deadline, or the client leaving, and the server's own `57014` in answer | `Keep`, unless the watchdog raised in the thread (`request_deadline.interrupted`) |
| the deadline, or the client leaving, and a result all the same, or nothing within the grace | `Discard`: the cancel may still reach the server and would end the connection's next statement |
| a lost connection, or an exchange dropped unfinished | `Discard` |

**Errors.** `ServerError` carries libpq's message and every diagnostic field. Python raises psycopg's own exception for the SQLSTATE, so the text, class and redaction are unchanged.

**The result.** `RawResult` owns the `PGresult` and clears it once. `PgRead::of` in `pgraw.rs` reads the cells of `RawResult`s; `PgBatches` takes its pointers from psycopg's results. No cell needs the GIL: a numeric NaN or infinity is PostgreSQL's text of it.

**Invalidation.** Changed source credentials or address replace the source's pool. Its lender is closed with it, and lent connections are discarded as they return. A model change needs nothing, because a statement's name follows its text.

**Without the GIL.** Everything from `lend` to `give_back`, except opening a connection. On the Python path the GIL is also taken for each result psycopg takes.

### MySQL execute (REQ-2415)

**Owns.** The whole driver for MySQL, MariaDB and SingleStore, which REQ-2415 moves to Rust: the connection (TCP, TLS by rustls against the authorities Python's default context trusts, and every sign-in method PyMySQL 1.2 has), the pool, one statement, its cancel and its rows. Python's part (`provisa/executor/drivers/mysql_rust.py`) writes a statement's values with PyMySQL's escaping and raises PyMySQL's exceptions, so the descriptors name it in place of the PyMySQL driver and nothing above the driver changes.

**The wire.** The text protocol, as PyMySQL speaks it: the same capability flags, utf8mb4, and the session the PyMySQL driver sets (`SET NAMES utf8mb4`, `SET time_zone = '+00:00'`, autocommit on). A cell is the server's bytes. `RawResult` holds a batch's cells in one buffer, copied once from the socket's.

**The pool.** At most the source's `pool_max`, the connection returned last lent first of those already wiped, a caller waiting in arrival order for `min(10 s, the time left)`. One older than an hour is closed as it comes back; one idle for ten minutes is closed while more than the smallest size are open.

**Rows as they arrive.** `Lent.start` reads a statement's columns, `Lent.next_rows(n)` up to `n` more rows. Rows the caller has not asked for wait in the socket, and the server waits behind them. A stream closed before its last row has its statement killed and its connection closed.

**The deadline (REQ-1882).** MySQL has no cancel in its protocol: `Lent.kill` sends `KILL QUERY <thread>` on a connection opened for it. A connection whose statement was killed is closed when given back, as the kill may reach the server after the statement has ended.

**The result.** Each column carries the rule PyMySQL reads it by (`Rule`: its encoding and converter). `value::read` applies it, PyMySQL's fallbacks included: a zero date is its text. `RawResult.rows()` builds the Python values PyMySQL would. `myraw.rs` reads the same cells into the encoders' values with the GIL released (`json.MyBatches`), and builds no Python object.

### SQLite execute (REQ-2444)

**Owns.** `sqliteexec::File` holds one file's read-only connections. `Reading` is one statement under way with the connection it runs on, read a page of rows at a time by whichever pool thread has the job. The library is SQLite's own source, compiled in by rusqlite (MIT; SQLite is in the public domain).

**Who runs it.** Only the GraphQL front keeps a SQLite source's read (`kept_reads.opened_file`). `core/file.rs` implements `Statements` with it and gives the request its cells (`Rows::Cells`), which the front's encoder writes as it writes PostgreSQL's rows. Each page is one job on the shared pool. A client that reads slowly holds a connection between pages, and no thread. The pool is for short jobs, so a statement with no page after half a second is ended and its request goes to Python, as every later request of that read does.

**A second SQLite in the process.** Python's `sqlite3` links its own copy. SQLite's file locks belong to the process, so neither copy sees the other's, and when either closes the file the process loses both's locks. Three rules follow:

- A write through Provisa pauses the file (`file_locks.paused`): the reads under way end, every connection is closed, and the next read opens one again.
- A file in WAL mode is never kept. A file changed to WAL mode later is refused at the first page of its next read, before any of the answer is sent.
- A statement is bound only values SQLite has a class for. A timestamp variable that the compiler rewrites stays in the read's key, because SQLite compares it as text.

**What is Python's.** A locked file, a paused one, a statement this SQLite does not take, a cell that is not UTF-8: with nothing of the answer sent, the request goes to Python whole. A failure after that ends the field with SQLite's message, as `(sqlite3.OperationalError) ...`.

## 6. Audit queue

**Owns.** The bounded queue between requests and `audit/writer.py`'s thread. That thread still resolves tables, encrypts, meters, counts hot tables and writes.

**What Python hands it, and when.** `Limits` from the writer's constants (10,000 records, batches of 500, 0.05 s, 30 s) at `start_audit_writer`. A whole `AuditRecord` from each `enqueue_audit` call, as `Record::Whole`. A streamed result's record, built when the stream opens, with the `Event` of its end, as `Record::Parts`. A plan's constant part once, when the plan is kept.

A kept request enqueues `Record::Parts`: the shared constant and an `Event` of user, status, duration, rows, time, trace and region. The writer's thread joins the two into the `AuditRecord` the Python path would have made. The constant holds the org's record handle, encryption service, role, query text, tables, source, route, model stamp and what governance enforced. A record is made even with the query log off, because metering and grant use need it `[code]`.

**Rules.**

- Records leave in the order they were accepted, across both kinds and all callers.
- A full queue drops a statement's own record and counts it (`audit.failure_level` at Best effort). The writer adds the count to a gap entry in the log once the store is back.
- A denial's record and an admin's engine SQL are not dropped. A full queue holds their caller until its deadline, or 30 s without one, then refuses with `AuditQueueFull`, and the statement fails with it.
- The adapter calls `accept_or_drop`, which never waits. What it drops is tallied in the queue by plan, user and whether it was served, and the writer takes the tally with its next batch (`take_dropped`). Until then the queue's `dropped` reads it without taking it, so the health report's missing-records warning counts it at once (REQ-2410).
- At Guaranteed no read is kept. Python commits each statement's start before it runs (`audit/start.py`), so every request is Python's.
- The record is accepted before the first byte of the answer is sent, as now, except in an answer streamed as its rows are read: the compiled adapter hands its records over once every root field is read, after the part of the document already sent (section 7).
- `accepted` and `settled` count as they do in the writer. `flush`, `close`, the shutdown budget, the retry of held rows and the exit hook keep their meaning.
- The writer's thread opens the queue before it reads and closes it before its last drain. A record is accepted before that drain and written, or refused with `NotRunning`. A caller held by a full queue when it closes is refused too.
- A caller wakes the writer for a batch's first record and for the one that fills it, and for no other.
- A record that appends no row (the query log is off) wakes it only when it fills a batch. Otherwise the writer takes the record when it next looks, within 0.05 s.
- A started writer has a queue of its own, so an adapter takes the running writer's and is given the next one's. A forked process has no writer until it starts one.

**Invalidation.** A plan's constant ends with the plan. An org whose record store or encryption key is replaced moves `Epochs.sources`.

**Without the GIL.** `enqueue`, `try_enqueue` and the wait inside `drain`. The writer takes the GIL once per batch.

## 7. How the HTTP GraphQL adapter takes a request

**The choice: a compiled listener that hands every miss to the Python server.** `[design]`

| Cost of a trips_1 request `[measured]` | µs |
|---|---|
| All Provisa CPU | 4,400 |
| Front loop: uvicorn, uvloop, httptools, wake-ups | 903 |
| Hand-off to the request thread | 294 |
| FastAPI parameters | 156 |
| Starlette | 86 |
| FastAPI and Starlette routing | 60 |
| asyncio, uvloop and socket frames | 52 |
| **Server and framework, before Provisa's own work** | **1,551** |
| Target for the whole request | under 1,000 |

A hook in the present server runs after the front loop has read and parsed the request. It saves the hand-off, the framework and the routing, and still pays 903 + 52 = 955 µs. That leaves 45 µs for the token, plan, bind, execute, encode and audit. It also runs on the loop's thread with the GIL held, and at 64 connections the front loop grows to 1,289 µs and the driver's own CPU from 240 to 1,905 µs, mostly threads waiting to run again. The target is out of reach from there.

Some hand-off and framework cost has been cut on main since the measurement. The front loop remains, so the choice does not change.

### Shape

The listener stands in front of uvicorn inside the same worker process. Python stays the server for everything it does not answer itself, and a deployment's address, ports, certificates and worker count do not change.

- The listener takes the worker's existing HTTP socket, through `provisa/api/http_listener.py`: its own `SO_REUSEPORT` socket under several workers on Linux, the one shared socket otherwise.
- It runs one event-loop thread per worker with no GIL.
- TLS uses the certificate and key the present server is given. `SIGTERM` stops accepting, lets requests in flight end, and then returns, as uvicorn does.
- `POST /data/graphql` over HTTP/1.1 with a JSON body of at most 1 MiB is looked at. Every other request goes to Python at once: another path, GET, an upgrade, a chunked or larger body.
- A request handed to Python is the bytes as they were read. Each client connection gets its own socket pair on its first miss, and the worker's loop serves uvicorn's own protocol on the other end with the client's real address as its peer. Python then runs the request exactly as now.
- Answers keep the order of their requests. While Python owes an answer on a connection, later requests on it go to Python too.

What the listener does today `[code]`:

- It is in front of every HTTP server of the application, except on Windows. No setting turns it off. `tests/python_listener.py` starts a test's server without it, to compare the two.
- Each request on a connection is looked at once Python owes no answer there. A request that is not plainly framed (an upgrade, a chunked body, HTTP/1.0) makes the rest of its connection Python's.
- A connection that has sent nothing has no socket pair and is unknown to uvicorn. `--limit-concurrency`, which Provisa does not set, therefore does not count it.
- A connection holds at most one read of 64 KiB each way, plus the pair's kernel buffers. An idle one holds none.
- A connection takes three file descriptors instead of one. The start raises the process's soft limit threefold, up to the hard limit.
- TLS is rustls over aws-lc, at 1.2 and 1.3 or at 1.3 alone, as the server's context says. It has no DHE or CBC cipher suites, which OpenSSL's defaults still offer to TLS 1.2 clients. A client that offers nothing else is refused.
- Windows has no socket pair for an event loop to serve. The Python server keeps the socket there.
- The role's request rate counts per org and role, not per address. The record of a refused role names the client's own address, or the one a trusted proxy forwards.

What it adds to a request it passes to Python `[measured]`: about 30 µs of CPU. One worker on an Apple laptop that was running other work, median of three runs each way on 2026-12-12:

| Request | CPU off | CPU on | p50 off | p50 on |
|---|---|---|---|---|
| `/live`, 1 connection | 391 µs | 423 µs | 0.43 ms | 0.46 ms |
| Static file of 20 KB, 1 connection | 281 µs | 312 µs | 0.37 ms | 0.38 ms |
| Static file of 2 MB, 1 connection | 1,726 µs | 2,192 µs | 2.94 ms | 2.99 ms |
| GraphQL read of one row, 1 connection | 1,921 µs | 1,989 µs | 1.91 ms | 1.93 ms |
| GraphQL read of one row, 16 connections | 2,647 µs | 2,706 µs | 33.8 ms | 33.6 ms |

The runs of one GraphQL row differ among themselves by more than the two columns do. A large answer costs more because its bytes are copied once more.

Memory of the process per 1,000 connections, without the kernel's socket buffers `[measured]`:

| Connections | Off | On |
|---|---|---|
| Have sent nothing | 3.0 MB | 0.3 MB |
| Idle after one request | 5.8 MB | 7.7 MB |
| Waiting for an answer | 12.6 MB | 15.0 MB |

### How a read is kept

`provisa/api/http_graphql.py` is the Python half `[code]`.

- The GraphQL route observes a request the adapter could have answered. Once it has been answered by one statement on a PostgreSQL source per root field, the route hands the adapter the read: the text and slots of each statement, the encoder's plan, the answer's headers, the audit records it left, its deadline, and what its server span and metrics are written from.
- A read is kept under one process generation, `provisa/core/model_epochs.py`. Anything that could decide a request differently moves it: a model change, a setting, a key, a connection pool, a replica that stops fitting the model, a materialized view's refresh. A replica's new build moves nothing, though its indexes may (section 3, "Replica facts"). The request after the move is Python's, which keeps the read again. Answering requests moves nothing.
- A setting needs no mention in a kept read for that reason. Turning `audit.query_log` on or off ends every kept read, so the next request leaves the records the new value asks for. With it off, and no metering, grant marking or Hot count to feed, a kept read holds no record and enqueues none.
- What is known of one source's tables (`core/source_indexes.py`) moves a number of its own (`model_epochs.sources_moved`). It is read on a schedule and dropped when nobody queries the source, and it ends the kept reads run on that source only (`Registry::end_sources`; over pgwire, `served_plan._At`).
- A variable is bound when the document only compares a column with it, and compiling the request with two other values changes that one parameter and nothing else. Every other variable's value is part of the read's key. `Int`, `String` and `ID` variables are bound; a `BigInt` variable is part of the key, because the binder does not refuse the values its parser refuses.
- A thread drains what the adapter leaves for Python: connections whose state psycopg must settle, the metered bytes, the access log, the spans and the metrics.

### What goes to Python

Any of these headers or fields: `X-Provisa-Redirect*`, `X-Provisa-Stats` on a SQL request, or of a role without `query_development`, `X-Provisa-Normalized`, `X-Provisa-Trace`, `X-Provisa-Env`, `X-Forwarded-*`, `Cache-Control`, `traceparent`, `baggage`, an `Accept` whose answer today is anything but `application/json`, persisted-query `extensions`, a federation subgraph role. Any mutation or subscription. Any miss.

Every request of these is Python's too:

| Where | Why |
|---|---|
| A root field read from anything but one PostgreSQL source, one SQLite file, one source whose Python driver runs the statement or one statement on the PostgreSQL engine, or from several, unless the response cache answers it | Nothing else runs a statement for the adapter. A cached answer runs no statement, so its sources do not matter. |
| A read that a row limit may cut, when one of its root fields may give more rows than a batch | The warning belongs in the answer's head, which is sent before the last row is read. |
| A plan that reads a session value (kept by the SQL front alone, section 8), a view within its load window, or a replica that more than the replica facts judge (section 3) | More than the plan decides the answer. |
| A request for which the replica facts say neither that a copy is fresh nor that its old copy may answer | Python asks for the refresh. |
| A read that asks for the response cache, until the cache holds its answer; every one of them when the cache is off, embedded in the process, or at a URL with options of redis-py's | Python lands an answer and keeps it. The adapter reads a Redis over TCP or TLS, by host, port, login and database. |
| An org with a person's own entitlement lists, a sandbox, an open debug-trace window | Python narrows or records each request. |
| A deployment with high security, the audit level Guaranteed (section 6), or detailed traces | Each request passes a step Python owns. |
| A read the approval hook covers, the response cache's answer to it included | Python asks the hook on every request. |

### A deployment with an approval hook

A hook takes from the adapter only the reads it covers (REQ-203, REQ-204) `[code]`. `check_deployment` in `provisa/api/kept_reads.py` does not look at the hook. `_approval_stage` in `provisa/pgwire/_pipeline.py` says of each statement whether the hook was asked for it, and the plan holds that as `approval_asked`. `check_answer` refuses to keep a plan that has it set, so every request of a covered read is Python's. Any other read is kept as it is without a hook, and the hook is never asked for it.

The hook covers a read when one of these is true of a registered table it reads:

- The table is flagged, or its source is.
- It is a view or a Class, and a table its rows come from is flagged or is on a flagged source.
- It is an entity table, whose values are copies, and a table they were copied from is flagged or is on a flagged source.
- The hook's scope is `all`, which covers every registered table.

Changing a flag, the scope or the hook itself moves the process generation and ends every kept read. Python then answers the next request of each, and the read is kept again only where the hook does not cover it.

pgwire's own kept plans (`provisa/pgwire/served_plan.py`) are stricter `[code]`. While a hook is set, `_serves` lets no statement use or leave a kept plan, whether or not the hook covers it. The pipeline plans each one, and asks the hook for those it covers.

### A read the response cache answers

Caching stays opt-in per request (REQ-544). A request that asks for it is Python's until the cache has answered Python once. The route then hands the adapter that read as a cached one `[code]`:

- **Its key is Python's.** The read is kept with the Redis key its answer was found by. That key holds the statement as governed for the role, every value given, the model's version and the org, so rights, row filters and masks are in it. A cached read binds no variable: another value is another answer. Cached reads have a registry of their own in each org, so their number takes no room from the kept statements.
- **Its sources may be any.** A join of sources, a replica, a landed table, a hot table or an API call is kept like a read of one PostgreSQL source (`_OF_THE_RUN` in `provisa/api/http_graphql.py`). Python looks for the answer before it routes the read (REQ-1897), so a hit asks no source and lands nothing, whichever of the two answers. The record names the sources of the tables the statement reads, also where a materialized view or rows read inline gave the answer.
- **Expiry and invalidation are the store's.** The adapter reads the entry on every request (`MGET` of the entry and its `:meta`). An entry that expired, was evicted or was dropped with its table is not there, and the request goes to Python, which lands the answer again. The kept read stays.
- **The lists come whole.** A list is a Redis list, named in the entry (`provisa/cache/parts.py`). One `MULTI` asks for the length and the elements of them all. Redis answers it as of one instant and holds that answer, so nothing that happens to a list afterwards reaches the request. A length that is not the one kept is a miss.
- **Memory.** The elements go to the client as they arrive, 256 KiB at a time. A client that reads slowly holds its answer in Redis's output buffer, and one of the 50 connections a worker opens, until its deadline.
- **Records.** Each field's record has route `cache`, and in `data_age` the answer's age and what the entry says that field was read from: the region, the replicas, and the stored views. The request's record has the same of all its fields, and the rows kept with the answer. All are accepted before the first byte is sent.
- **When Redis fails** before anything was sent, the request goes to Python. After that the connection closes before the document's end, and the log says why.

Python reads a kept answer's lists with separate commands after it has sent the head. An entry that expired, was invalidated or was replaced by another client's miss used to take its lists with it, and cut such an answer short. The lists now outlive their entry by `limits.request_timeouts` for GraphQL, the most a request may take.

What a cached trips_1 read costs `[measured]`, server process only, `audit.query_log` on, one connection, against a Redis stand-in written in Python (`tests/served_redis.py`), so the elapsed times are above a Redis server's (the Linux development server, 2026-12-13). `tests/unit/test_http_graphql_cached_reads.py` prints it:

| Answered by | CPU | Elapsed |
|---|---|---|
| Python | 4.12 ms | 4.12 ms |
| The adapter | 0.34 ms | 0.56 ms |

The adapter reads the header names it knows and sends a request with any other `X-Provisa-*` header to Python, so a header added later cannot be ignored here. `_Pythons` in `http_graphql.py` carries the reason a read was not kept, logged at debug.

### Order of a served request

1. Read the request. Start the deadline from `limits.request_timeouts` for the transport.
2. Find the `Principal` and read its access stamps, or parse the role header of an unsecured deployment.
3. Apply the rules of the table below that can refuse. A refusal is written by Python.
4. Hash and find the plan. Tighten the deadline to the role's `role_limit_ms`.
5. Bind every root field's statement.
6. Read every value root first (an aggregate's map, a `_by_pk` row), in the document's order, with nothing sent: a value root that fails fails the request, as on Python's own path. Then, for each list root in order: execute it, and encode each chunk of its rows as it arrives. One connection serves them all.
7. Enqueue the audit events.
8. Write the headers and body, and count its bytes.

Fields run one after another, as they do now.

**An answer of any size (REQ-2399).** A read is kept whatever its size, nested or flat, with a limit or without. The encoder writes a chunk's rows as soon as it has them and holds only the root object that is still open. Nothing is sent until a root field has given more than one batch, 65,536 rows, or 64 MiB of text is waiting. A smaller answer is one write, after its last row is read and its records are accepted. From then on the text goes out 64 KiB or more at a time, as soon as the client takes the last of it. A client that reads slowly therefore holds back the encoder, the socket to PostgreSQL and the server's own scan. A chunk of more than 20,000 cells or 128 KiB of JSON is encoded on a worker thread, and the event loop serves its other connections between any two chunks.

**When an answer already begun fails.** It ends as Python ends it:

| What happens | The answer | Audit record |
|---|---|---|
| The source refuses a row, or its connection is lost | The list ends at its last whole row, the other root fields follow, and `errors` after `data` names the field | The field's statement with status 500 and no row count; the request with 200 |
| The deadline, or the client leaving | The connection closes before the document's end | As above |
| A value only Python reads | It is read with the GIL, on a worker thread | Unchanged |
| A to-one path matched several rows | The warning is in `extensions` at the end of the document, since the head has gone | Unchanged |

**When execution fails.** This is before anything was sent. A request cut off by its deadline, refused by the source or left by its client is not run again. The adapter hands Python the request and its failure, in a header whose secret only this process knows (`x-provisa-kept-failure`), and Python raises the same exception through its own error path. That gives the same status, body, redaction and audit record. A failure before anything was sent to the source is a miss.

### Every middleware rule, and how it holds

| Rule today, outermost first `[code]` | For a served request |
|---|---|
| CORS: allow-origin and credentials when `Origin` is sent; preflight | A header block Python publishes, written by the CORS middleware itself, with the place the origin goes. `OPTIONS` goes to Python. |
| Error redaction of bodies of 400 and above | Served answers are 200. Every error is written by Python. |
| A request runs on its own request thread, in arrival order, refused `server.busy` past its budget | A served request needs no thread. Connections are lent in arrival order within the time left. |
| Query UI gate, coordinator refusing `/data/*` | A node or setting that refuses `/data/graphql` publishes no epochs, so nothing is found. |
| Base URI, transport deadline, 504, client disconnect | Same setting and same cancel. A closed client socket ends the exchange. |
| Model change committed before the answer | A kept plan is a read and changes no model. |
| License notice and warnings headers | The notice is in the published header block. The warnings of a served answer are written in `X-Provisa-Warnings` after it, where the middleware writes them. A to-one path found cut once the answer was being sent is at the document's end alone. |
| Egress meter: body bytes per org, as sent, none for no org | One counter per org, added to after each write and drained by the Python meter. |
| Authentication, `WWW-Authenticate` on 401 | Section 2. Python writes the 401. |
| Org from the host, environment header, sandbox touch, trace scope | The host is part of the principal's lookup. The environment header goes to Python. A sandbox's requests go to Python, which records the touch. |
| High security needs `X-Provisa-KMS-Key` | Part of `Epochs.governance`. With high security on, requests go to Python. |
| Rate limit per org and role, 429 and `Retry-After` | Python's middleware and the adapter count in one count per worker, held in memory (`rate.rs`). Every 200 ms Python adds the worker's admitted requests to the bucket's Redis sorted set and reads back what every worker admitted in the window. A request over the limit goes to Python, which writes the 429. A request the adapter admitted and then handed to Python is taken out of the count, so Python counts it once. |
| `X-Provisa-Cache`, `Cache-Control`, `Date`, `Server`, content type with charset | Written as Python writes them. A served answer is `MISS`, as a request with no cache opt-in is now, or `HIT` with its age. |
| Access log line | The same line, logged in batches by the drain thread. |
| Server span, request facts | With tracing off nothing is recorded (REQ-2403). With it on, the drain thread emits the same span with the request's own start and end, with the rows it answered, without the times of the pipeline's stages, which it does not run, and counts each statement with its own time. An answer of the response cache has the times of its two stages: finding it (`stage.cache.ms`) and writing it (`stage.encode.ms`). The span ends in the request's org on either path, so that org's recent traces show it. A request in a debug-trace window goes to Python. |

`tests/unit/test_http_graphql_adapter.py` sends each request to both paths and compares status, headers other than `Date`, body and audit records, with callers anonymous and signed in. It answers kept reads while a thread holds the GIL for four seconds, and measures the processor's time.

What a kept read of the trips_1 shape (one row of nine columns, its LIMIT a variable) costs `[measured]`, server process only, mean of 4,000 requests on one connection to a PostgreSQL on the same machine (the Linux development server, 2026-12-14):

| Callers | `audit.query_log` | CPU | Elapsed |
|---|---|---|---|
| Anonymous | on | 0.25 ms | 0.20 ms |
| Anonymous | off | 0.15 ms | 0.14 ms |
| Signed in | on | 0.26 ms | 0.16 ms |
| Signed in | off | 0.17 ms | 0.18 ms |

A signed-in caller's request compares the access stamps in memory. With the stamps read by each request, the same machine took 0.33 ms of CPU and 0.31 ms elapsed with the log on, 0.20 ms and 0.26 ms with it off.

What a parent by id with its first N children in order costs `[measured]`, server process only, mean of 500 requests on one connection, `audit.query_log` on, PostgreSQL on the same machine (the Linux development server, 2026-12-13). `tests/unit/test_http_graphql_large_reads.py` prints it:

| Children | CPU, Python | CPU, kept | Elapsed, Python | Elapsed, kept |
|---|---|---|---|---|
| 1 | 5.36 ms | 0.34 ms | 5.01 ms | 0.34 ms |
| 10 | 4.94 ms | 0.44 ms | 4.70 ms | 0.40 ms |
| 100 | 5.06 ms | 0.42 ms | 4.88 ms | 0.44 ms |
| 1,000 | 7.14 ms | 1.16 ms | 7.39 ms | 1.54 ms |

PostgreSQL takes most of what is left. On an Apple laptop a kept read took 0.95 ms at 1,000 children and 69.8 ms at 90,000, and its statement alone, sent through libpq, 0.59 ms and 56.3 ms. The statement's outermost sort is over half of PostgreSQL's own time at both sizes, though the rows reach it in order already.

## 8. The core and its fronts

The adapter of section 7 answered `POST /data/graphql` alone. The maintainer asked on 2026-12-14 for the same path to serve SQL, Cypher and SPARQL (REQ-2404). What does not depend on GraphQL is one core in `rust/ops/http_graphql/src/core/`, and each endpoint is a front that uses it. GraphQL over HTTP is the first front, SQL over HTTP the second, Cypher over HTTP the third, SPARQL the fourth, REST the fifth, JSON:API the sixth and OData the seventh. pgwire and Bolt are to use the same core next, so its interface names no HTTP: the caller comes in already resolved, and rows go out to an encoder the front gives. `[design]`

### What the core does

| Step | The core's part | Module |
|---|---|---|
| The caller | takes a `Caller` (org, user, role) the front resolved | `core/org.rs` |
| The kept read and its versions | finds the plan in the org's registry by the key the front computes, and refuses a stale one | `core/org.rs` |
| The deadline | holds the request's deadline and watches for the client leaving (`Limits`); the front sets the deadline: the transport's, then the role's own (REQ-1980) | `core/run.rs`; set in `answer.rs` |
| Binding | binds each statement's `Template` from the values the front reads (`ops_bind::Inputs`) | `core/source.rs` |
| The run on a source | begins the statement on whatever runs it (`Statements`: PostgreSQL connections, a SQLite file, a line of Python's driver), takes its rows (`Rows`) or its text, and keeps the connection from one statement to the next. `kept_reads.run_of` chooses which, for every front | `core/source.rs`, `core/pg.rs`, `core/run.rs`, `core/file.rs` |
| The reply | holds what is written until it can no longer be taken back, then sends it in frames the front writes | `core/out.rs` |
| The audit record | hands each record to the queue once every statement is read: before the first byte of an answer held whole, after the bytes already sent of one streamed as its rows are read | `core/record.rs` |
| Metering | counts the bytes of each org's answers for Python's meter (`Meter`) | `core/record.rs` |
| The call from a thread | runs a read for a front whose connections each have a thread of Python's, as pgwire's and Bolt's do (below) | `core/call.rs` |

`[code]` `tests/unit/test_http_graphql_core_boundary.py` holds that no file under `core/` names the HTTP request, its framing or GraphQL, and that no other file of the crate defines five of the core's names again: `struct Running`, `struct Source`, `async fn record(`, `struct Limits` and `fn off_the_loop`. `core::tests` serves a kept read through a front of the test's own, which names a statement by its text, takes values by their place and frames its reply as length-prefixed parts.

The Python half of the core is `provisa/api/kept_reads.py` `[code]`. Whether any front's read may be kept is decided there, by the deployment, the org, the plan, its route and its row bound. It decides which records a served request owes: `owed` passes a record on or drops it. It also runs the statements of a source whose Python driver runs them, through the front's `Reader`. GraphQL's request, its variables and its fields' text stay in `provisa/api/http_graphql.py`.

### The call from a thread

No front calls it yet. pgwire and Bolt are to. `[code]`

`Call::answer` is called by a connection's thread, which has let go of the GIL. It judges the replicas, keeps room for the audit record, binds, and hands the statement to one event loop of the worker's own (`provisa-calls`), started by the first call. The loop only moves rows. The thread encodes them itself with the front's `RowEncoder`, which says where each row ends, so a long answer holds up no other.

`Answering::take(n)` gives at most `n` rows, whole messages, and what is left of the answer.

| Rule | How it holds |
|---|---|
| Rows left | The statement's connection stays lent and the source is held back. After the last encoded row the call waits for the next, so `rest` is None exactly when no row is left |
| The end | The connection is given back before the last rows are. It is given back too when the answer is dropped, at the deadline and at a `Stop`, though nobody takes a row |
| `Stop` | Ends the call from any thread, whatever runs the statement. A stopped read is never given to Python to run again |
| The row limit | The kept statement asks for one row more than the limit. That row is never given, and `cut` is said with the last rows only when it came (REQ-1949) |
| A failure | Before the first rows it is the call's (`Short`), and Python words and records it. After them the rows already read are given first, then the failure |
| The audit record | One for each answer, in the queue before its last rows are given: the rows given, status 200, or 500 for one that failed. An answer the limit cut is recorded by the recorder of `RowLimit`, whose constant part says so. A dropped answer is recorded with the rows given, as Python records a stream its client leaves |

### What a front gives

A front gives the core six things. Each is a trait or a type in `core/`:

1. **Which requests are its own.** The listener reads a request's head (`http::next`), which says whether its method, path and length are a front's; today the paths of GraphQL, SQL and Cypher are. Everything else goes to Python as it was sent. The HTTP fronts share the head's reading and `http::Headers`: the headers only Python knows (`X-Provisa-*`, `X-Forwarded-*`, `Cache-Control`, a trace parent), the forms of answer an `Accept` may ask for, and the bearer credential the caller is resolved from.
2. **The kept read's name** (`core::Named`). Its `Stage` (`ops_plans::Stage` has one for each endpoint), the digest of the document without the values written in it, and the shape: each value by its text, or by its kind for a value the plan binds. A front whose requests narrow wildcards by the domains selected (REQ-2253) puts their digest in `Key.domains`.
3. **Its values** (`ops_bind::Inputs`). The binder asks for a variable by name; a value written in the text is a variable named by its number (section 7, `written.rs`).
4. **The encoder of each statement** (`core::Encoder`, `core::Writing`). It is chosen when the plan is kept and writes a chunk of rows as they arrive, whichever `Statements` gave them. The JSON crate's kept writer (`json_encoder::kept`) is the HTTP fronts' encoder.
5. **The document around the rows.** The front writes what comes before the first statement's rows, between statements, and after the last, including the errors and warnings of statements that failed part way.
6. **The frames of the reply** (`core::Frame`). The head, the framing of each part and the end. HTTP's head and chunked framing are written once for every HTTP front (`sending.rs`).

### The SQL, Cypher and SPARQL endpoints against it

Checked on main at `7b6009921a` `[code]`:

| | SQL, `POST /data/sql` | Cypher, `POST /data/cypher` | SPARQL, `GET` or `POST /data/sparql` |
|---|---|---|---|
| Its request | JSON: `sql`, `params`, `paged`, `role`, `results` (`endpoint_dev.SQLRequest`) | JSON: `query`, `variables`, `results` (`cypher_router.CypherRequest`); the query string's `domains` | the query string's `query` on GET; on POST an `application/sparql-query` body or the `query` field of a form; the query string's `domains` |
| How it names its kept read | `Stage::Sql` and the statement's text | `Stage::Cypher` and the statement's text, with `domains` | `Stage::Sparql` and the query's text, with `domains` |
| Its values | `params`, by position, `$1` first (REQ-1937). The binder's `bind_values` takes them in that order | `variables`, by name, as the binder's variables are | none in the protocol. A value is written in the text and stays in the read's name: each text is its own read |
| Its answer form | `{"data":{"sql":[{column: value}]},"columns":[...],"column_types":[...]}`, warnings in `extensions`. A registered integer column's type is `integer` (REQ-1961) | `{"columns":[...],"rows":[{column: value}],"type":"cypher","graph_columns":{column: kind}}`. A node, a relationship or a path is one column of JSON the statement builds, which Python reads and numbers (`gql.assembler.assemble_rows`) | SELECT as `application/sparql-results+json`: `head.vars` and `results.bindings`, each value an RDF term (IRI, literal with its datatype, blank node) minted by `rust/encoders/json/src/rdf.rs`. ASK is one boolean. `rust/encoders/json/src/sparql.rs` writes both, for the endpoint and for the adapter (REQ-2194) |
| The JSON crate today | writes rows as objects (`surfaces::rest`). The envelope, `columns` and `column_types` are the front's | writes the rows and their nodes, relationships and paths (`json_encoder::graph`) | writes a SELECT's and an ASK's answer in JSON, XML, CSV and TSV (`json_encoder::sparql`) |
| What stays Python's | an `Accept` other than JSON, `X-Provisa-Stats`, `results: "each"`, a redirect, a batch of several statements, a write | a write, a read that writes into the principal's graph session (REQ-2176), a session that holds anything, `results: "each"`, `query_id` | an update, export, CONSTRUCT and DESCRIBE, a session that holds anything (the SPARQL front, below) |

SPARQL reads the principal's graph session as Cypher does (REQ-2176), and uses the same stamp of the sessions that hold nothing (`sessions.rs`, below).

### The SQL front

`POST /data/sql` is served by `rust/ops/http_graphql/src/sql.rs` and kept by `provisa/api/http_sql.py` `[code]`. `tests/unit/test_http_sql_adapter.py` sends each request to both paths and compares the answers and the audit records.

**What is kept.** One read statement on one PostgreSQL source by the DIRECT route, answered as plain JSON.

- **Its name** is the statement's text, `paged`, and each of `params`: by its kind for one the plan binds, by its value for one that decides the plan (a `LIMIT`).
- **Its role** is the `X-Provisa-Role` header's. A body `role` is served when it equals the header's, and is Python's otherwise.
- **Its session values.** `resolve_settings` marks each literal it writes for a `current_setting`. The front puts a parameter in its place and binds each caller's own value there: the principal's, then the role's constant, as Python resolves them, and NULL when there is neither. A read is Python's unless every such value is compared with a column, and unless the marks account for every setting the governed statement reads. No value of one caller is in a kept read.
  Places that read one variable under the same cast, or in the same comparison of one `SELECT`, share one parameter, so a statement may group by such a comparison.
- **An answer of the response cache.** A request that asks for the cache (`-- @provisa cache=true`) is Python's until the cache has answered Python once. The read is then kept with the Redis key of that entry and the name its encoded answer has beside it (`provisa/cache/encoded.py`). Every value is in both. On each request the adapter reads the entry's presence, its `:meta` and the encoded answer in one `MULTI`, and Python answers when one of them is gone. A statement that reads a session value its caller decides is Python's here: its answer is that caller's. So is an answer over 1 MiB, whose encoded form is not kept, and one with a warning.
- **Its row bound** is the lower of the row limit and the threshold over which a result is delivered elsewhere (REQ-1224). An answer that reaches it is discarded and the request is Python's.

**How it is written.** As one message, with its length. Nothing is sent before the last row is read, so a source's failure is answered with its status. A float is spelled as `json_response` spells it (`5.0`), which is not GraphQL's spelling (`5`). One that is no number is the text GraphQL has for it (`"NaN"`, `"Infinity"`, `"-Infinity"`, REQ-1908, REQ-2171).

**What stays Python's**, beyond what section 7 lists for every front:

| Request or read | Why |
|---|---|
| An `Accept` other than JSON, a `Content-Type` other than JSON, any `X-Provisa-*` header but the role's | Another answer form, or a step Python owns |
| `results: "each"`, several statements, a write, a registered command, a temporary table | Not one read |
| A statement on the federation engine, on a source whose Python driver runs it, or on a SQLite file | The front runs statements through pgexec alone |
| A redirect, a comment directive other than the response cache's | Python decides each request |
| Two columns of one name, an array of decimals | Python writes them in a form the front's writer does not |
| A role constant that is a secret reference, a session value used other than in a comparison with a column | The value is not known to select the same rows when bound |

What a 1-row read with one parameter costs, server process only, on the Linux development server (2026-12-23) `[measured]`. `test_the_processors_time_a_kept_read_takes` prints it:

| `audit.query_log` | CPU before | CPU after, kept | Requests a second before | After, kept |
|---|---|---|---|---|
| on | 3.78 to 4.02 ms | 0.28 to 0.34 ms | 288 to 289 | 4486 to 6880 |
| off | 3.32 to 3.82 ms | 0.26 to 0.28 ms | 294 to 336 | 5437 to 5960 |

On one connection, on a host other jobs share. "Before" is one run at f554d0785f, measured twice in it, where Python answers every request. "After" is four runs. In those runs the requests Python still answered took 2.42 to 3.28 ms, at 297 to 399 a second.

### The Cypher front

`POST /data/cypher` is read and served by the same code as SQL's (`json.rs`, `sql.rs`) and kept by `provisa/api/http_cypher.py`, which shares `ObservedStatement` with SQL's half `[code]`. `tests/unit/test_http_cypher_adapter.py` and `tests/unit/test_http_cypher_cached_reads.py` send each request to both paths and compare the answers and the audit records.

**What is kept.** One read of the model on one PostgreSQL source by the DIRECT route, or an answer of the response cache (`// @provisa cache=true`), under the rules of the SQL front for its role, its session values and its row bound.

- **Its name** is the statement's text and each of `variables`: by its kind for one the plan binds, by its value for any other. A parameter is bound when every place the translation puts it in is a comparison's operand. A value written in the text stays in the name.
- **Its caller's graph session.** `graph_session_cache` tells the adapter of each session it learns to hold nothing, and takes that back with the copy it was learnt from: at a write, at the news of one from another worker, and when the listening connection is lost. The word lasts until the session's last-use mark is an hour old. A caller without it is Python's, which reads the session and gives it.
- **Its numbers.** A node and a relationship are answered by the number each is registered under (REQ-394), which is given once and never changes. Every request Python answers on this path tells the adapter the numbers it registered or read, up to 100,000 of each kind for a model store. An answer that needs one the adapter lacks is discarded, and the request is Python's.

**How it is written.** Whole, with its length, as SQL's is. `rust/encoders/json/src/graph.rs` writes the rows. Whatever it is not certain to write as Python does, it hands back, and nothing has been sent by then.

**What stays Python's**, beyond the lists of section 7 and of the SQL front:

| Request or read | Why |
|---|---|
| A query string (`domains`, `query_id`), `X-Provisa-Stats`, `results: "each"` | Another answer form, or a step Python owns |
| A write, a procedure, a `CALL` block | Not one read of the model |
| A caller whose graph session holds something, or is not known to hold nothing | REQ-2176 |
| A map or mixed list literal, a duration, a zoned date time, a point, two columns of one name | The writer has no form for the column |
| The first answer with a given node or relationship | Python registers it |
| A number that is none, a date outside years 1 to 9999, a timestamp with an offset other than UTC, a walk cut at the depth limit, a list as long as the row limit | Python refuses it, words it, or warns of it |

What a 1-row read with one parameter costs, server process only, on the Linux development server (2026-12-24) `[measured]`. `test_the_processors_time_a_kept_read_takes` prints it:

| What it returns | `audit.query_log` | CPU by Python | CPU, kept | Requests a second by Python | Kept |
|---|---|---|---|---|---|
| two values | on | 11.38 ms | 0.47 ms | 90 | 4071 |
| two values | off | 9.08 ms | 0.34 ms | 109 | 4190 |
| a node | on | 11.84 ms | 0.45 ms | 82 | 4001 |
| a node | off | 11.04 ms | 0.37 ms | 86 | 4015 |

One run, on one connection, on a host other jobs share. The figures by Python are of the same request sent so that Python answers it, on the same server.

### The SPARQL front

`GET` and `POST /data/sparql` are read by `rust/ops/http_graphql/src/sparql.rs` and served by the statement path SQL's and Cypher's use (`sql.rs`). `provisa/api/http_sparql.py` keeps a read, through the `ObservedStatement` SQL's and Cypher's share `[code]`. `tests/unit/test_http_sparql_adapter.py` sends each request to both paths and compares the answers and the audit records; `tests/unit/test_sparql_written.py` compares the writer with rdflib's, term by term and on random answers.

**What is kept.** A SELECT or an ASK that is one read of the model on one PostgreSQL source by the DIRECT route, under the rules of the SQL front for its role, its session values and its row bound, and of the Cypher front for its caller's graph session.

- **Its name** is the query's text, how it was sent (a `GET`'s query string as it was sent; a `POST`'s body, as a query or as a form) and the form of answer the `Accept` header asks for a SELECT and for an ASK, as `sparql_query.results.negotiate` ranks it.
- **Its vocabulary.** The classes and predicates a query is planned over are built from the glossary (REQ-2403), whose version Python reads at each request. No write to the glossary moves the model's epoch. So each read is kept under the version it was planned with, and the thread that tends the adapter reads the version of each org whose SPARQL reads are kept at most every half second (`kept_reads.TEND_S`): a change ends them all. Python sees a change at the next request; the adapter within about one such interval, or sooner when Python plans another query under the new version.
- **Its answer** is written whole, with its length, by `rust/encoders/json/src/sparql.rs`, as rdflib writes it: the JSON keys in orjson's order, the XML of `XMLGenerator` (no element closed on itself, a literal whose value Python holds false written empty), CSV with `\r\n`, TSV in N3. A subject's IRI and a glossary term's are built from the row as `gql.iri` builds them. A literal is written by the rules rdflib applies to its value and datatype; a value it would rewrite (`"007"` as an `xsd:integer`) is written in its normal form.

**What stays Python's**, beyond the lists of section 7 and of the SQL and Cypher fronts:

| Request or read | Why |
|---|---|
| An update, export, CONSTRUCT and DESCRIBE | Not one read, or its answer is a graph, which the endpoint writes (`rust/encoders/json/src/triples.rs`) |
| A query string with anything but `query` (`domains`, `default-graph-uri`), a `POST` with a query string, `X-Provisa-Stats`, an `Accept` sent twice, or one Python's `negotiate` reads otherwise than the adapter (a `q` other than digits and a point, such as `q=1e0`; a byte outside printable ASCII). Other parameters, such as `level=1`, are ignored by both and the read is kept | Another answer form, or a step Python owns |
| An `Accept` that names a form the endpoint does not write, or an ASK whose form differs from a SELECT's under the same `Accept` | Python refuses it, or writes the other form |
| A query whose answer is in part no statement's (`compiled.empty`, an aggregate over no row), a `SERVICE` call, a session term | Not one statement's rows |
| A term the writer refuses by name: a language tag that is none, an IRI N3 cannot hold in TSV | The endpoint answers the refusal |
| A list of rows cut at the role's limit | Python warns of it |
| An answer of the response cache (`# @provisa cache=true`) | The endpoint keeps no encoded form of it |

What a SELECT of two variables over two rows, sent by GET, costs, server process only, on a macOS development host (2026-12-26), `audit.query_log` off `[measured]`. `test_the_processors_time_a_kept_read_takes` prints it:

| Its answer's form | CPU by Python | CPU, kept | Requests a second by Python | Kept |
|---|---|---|---|---|
| JSON | 2.14 ms | 0.31 ms | 396 | 10572 |
| XML | 2.58 ms | 0.24 ms | 337 | 10417 |
| CSV | 2.24 ms | 0.23 ms | 400 | 11060 |
| TSV | 2.22 ms | 0.28 ms | 393 | 10321 |

One run, on one connection, on a host other jobs share. The figures by Python are of the same request sent so that Python answers it, on the same server.

### The REST front

`GET /data/rest/{domain}/{table}` is read by `rust/ops/http_graphql/src/rest.rs` and served by the statement path SQL's, Cypher's and SPARQL's use (`sql.rs`). `provisa/api/http_rest.py` keeps a read, through the `ObservedStatement` they share `[code]`. `tests/unit/test_http_rest_adapter.py` sends each request to both paths and compares the answers and the audit records.

**What is kept.** A table's rows, its groups (`groupBy`) or its aggregate (`aggregate`), when it is one statement on one PostgreSQL source by the DIRECT route, under the rules of the SQL front for its role, its session values and its row bound.

- **Its name** is its path and its query string as it was sent, with the `filter` apart: that is named by its text without the values the read binds. So where the `filter` stands, and how it is escaped, name no other read.
- **Its values.** A filter's value under `eq`, `neq`, `gt`, `gte`, `lt` or `lte` is bound when it reaches the statement as a parameter and nowhere else. Python finds out as it does for a value written in a GraphQL text: it lowers and compiles the request again with two other values in its place, by the endpoint's own lowering (`rest.generator.rest_read_graphql`). Both sides number the values by one reader, `rest_filter`. The values of `like` and `in`, `limit`, `offset`, `orderBy`, `fields` and `params` stay in the name.
- **Its answer** is `{"data": ...}`: the rows as objects, or the aggregate's own object, by the writer Python calls (`json_encoder::surfaces`).
- **Its span** names the query string of the request itself. The plan is kept from one caller's request, and holds none of that caller's values.

**What stays Python's**, beyond the lists of section 7 and of the SQL front:

| Request or read | Why |
|---|---|
| A write, a command under `/commands/`, HEAD | Not a table's read by GET |
| An `Accept` of CSV, Parquet or Arrow, and a redirect | Another answer form |
| `as_of` and `as_recorded` | Time travel is planned at each request |
| A parameter the endpoint does not read (`domains`, `role`), or one sent twice | The middleware may read it, or Python takes the last |
| A path or a parameter's name that is escaped, a byte that should have been, a `filter` that is not a JSON list of objects | Python reads it by rules of its own |
| A read of a federated or an API source | Not one statement of PostgreSQL's |
| An answer nesting a list as long as the role's row limit lets one be: a to-many relationship's rows, a group's (`includeNodes`) | It may have been cut (REQ-005), which Python says |
| An answer of the response cache | The endpoint keeps no encoded form of it |

What a read costs, server process only, on a macOS development host (2026-12-28), `audit.query_log` off `[measured]`. `test_the_processors_time_a_kept_read_takes` prints it:

| What it reads | CPU by Python | CPU, kept | Requests a second by Python | Kept |
|---|---|---|---|---|
| Rows | 1.44 ms | 0.19 ms | 625 | 9522 |
| Rows, a bound number in the filter | 1.62 ms | 0.21 ms | 574 | 10570 |
| An aggregate | 1.05 ms | 0.14 ms | 843 | 11906 |

One run, on one connection, on a host other jobs share. The figures by Python are of the same request sent so that Python answers it, on the same server.

### The JSON:API and OData fronts

`GET /data/jsonapi/{domain}/{table}` (and one resource, `/{id}` after it), and `GET /data/odata/{set}` (and a navigation, `{set}({key})/{name}`), are read by `rust/ops/http_graphql/src/whole.rs` and served by the same statement path. `provisa/api/http_documents.py` keeps a read, as `http_rest.py` does `[code]`. `tests/unit/test_http_documents_adapter.py` compares both paths.

**What is kept.** A read of one statement, under the rules of the REST front: a page of resources with those it includes, one resource, an aggregate or groups; a page of an entity set with its expansions, or a navigation.

- **Its name** is its target as it was sent, its path still escaped, and for OData the scheme and the `Host` too. The document's links repeat the query string, and OData's name the service by its scheme and host. So these reads bind no value: one that differs in a filter's value is kept apart.
- **Its answer** is written by the document its router wrote it by (`json_encoder::Document`), which holds everything but the rows. Python's own answer is the same object given its batches, so there is one writer. It is written of all the rows at once, off the event loop when they hold more than 20,000 cells or 128 KB.

**What stays Python's**, beyond the REST front's list:

| Request or read | Why |
|---|---|
| `page[total]=true`, `$count` | Two statements |
| `$top=0`, `$metadata`, the service document, `openapi.json` | No statement |
| One resource, or a navigation, whose row is gone | Python answers 404 |
| A read a replica's old copy may answer | The document says so before its rows |
| An `Accept` or `Content-Type` of JSON:API's own type with a parameter, or an `Accept` that names any other type but `*/*` and `application/*` | Python negotiates it |

What a read costs, server process only, on a macOS development host (2026-12-28), `audit.query_log` off `[measured]`. `test_the_processors_time_a_kept_read_takes` prints it:

| What it reads | CPU by Python | CPU, kept | Requests a second by Python | Kept |
|---|---|---|---|---|
| JSON:API, a page with an included to-one resource | 1.55 ms | 0.15 ms | 538 | 7112 |
| OData, a page with an expanded to-one row | 1.79 ms | 0.16 ms | 512 | 5877 |

One run, on one connection, on a host other jobs share. The figures by Python are of the same request sent so that Python answers it, on the same server.

## 9. What each job can rely on

| Job | Needs from another crate | Can start |
|---|---|---|
| rust-ops-token | nothing | now |
| rust-ops-bind | nothing | now |
| rust-ops-pgexec | nothing; adds a `RawResult` constructor in `rust/encoders/json/src/pgraw.rs` | now |
| rust-ops-audit | nothing | now |
| rust-ops-plans | `bind::Template` and `pgexec::Statement` are opaque to it, in `S` | after the two plan branches land |
| rust-ops-http-graphql | all five | after the five |

Two pairs share files. Token and audit both touch `api/admin/engine_auth.py`. Bind and pgexec both touch `executor/drivers/postgresql.py`, where bind changes how a `BoundStatement` is made and pgexec how it is run.

## 10. Open questions

None is open.

1. **How soon must a revoked grant, account or token stop working on the compiled path?** Decided 2026-12-14 (REQ-2404, REQ-1263, REQ-2266): within 5 seconds of the save, for every new request on every protocol, with no database read per request. Section 2 says how. It replaces the decision of 2026-12-12, the next request, whose read on every authenticated request cost 0.23 ms elapsed and 0.08 ms of processor time (CI run 49017118722, mean of 2,000). `tests/integration/test_access_within_five_seconds_e2e.py` revokes a grant, an account and a token while every protocol is under load, with the watcher stalled, and takes the control plane away. `tests/integration/test_kept_principals_e2e.py` makes each kind of write from another process, and repeats each with the triggers off.
