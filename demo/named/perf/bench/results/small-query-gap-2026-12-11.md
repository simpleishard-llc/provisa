# Small uncached reads: where Provisa's time goes (2026-12-11)

Requirement REQ-2403 (08c20535b9). Internal analysis, no product change. Provisa at `e793b405a9` (branch `perf/small-request-overhead`, the pending small-request pass), measured against Hasura v2, PostGraphile v5 and Apollo Server + Prisma on the bench's `trips_1`, `trips_10` and `trips_100` GraphQL reads, uncached, Provisa with 4 worker processes.

## Result

At 1 to 100 rows Provisa spends 4.4 to 5.3 ms of CPU per request on one connection. Hasura spends 0.57 to 0.67 ms, PostGraphile 0.53 to 1.21 ms, Apollo + Prisma 0.79 to 3.5 ms. Under load Provisa's CPU per request rises to 6.5 to 8.0 ms, so its four product CPUs serve about 4 / 6.5 ms = 610 requests a second, which is what it serves. PostGraphile and Apollo each run one Node process and serve 2,700 to 3,100 requests a second on about one core.

So the throughput gap is CPU per request, 7 to 11 times the others' at 1 and 10 rows. At one connection the same CPU sits on the request's critical path, and the database round trip is about 0.36 ms of Provisa's 4.2 ms.

No single cost dominates. The front event loop and the hand-off to the request thread take about 1.2 ms. The audit write takes 0.43 ms, the per-request middleware about 0.43 ms, and the route and execute pipeline about 0.53 ms. Eight further checks between 50 and 280 µs each make up most of the rest. The PostgreSQL pool is not a limit (see "Pool").

The fixes ranked below remove an estimated 3.1 ms of the 4.4 ms at one connection. That meets the latency target within about 0.3 ms. Throughput needs more. CPU per request also grows by half under load (4.4 to 6.6 ms), and that growth has its own job (fix 1).

## The target (REQ-2403)

The median of Hasura, PostGraphile and Apollo + Prisma in the same run, in both p50 latency and requests a second. Two runs on two VMs give it; they agree within 0.1 ms and 4%.

| Form | Target p50 (ms), timing run / profile run | Target req/s, timing run / profile run | Provisa p50 (ms) | Provisa req/s (best step) |
|---|---|---|---|---|
| trips_1 | 1.3 / 1.32 | 3,192 / 3,087 | 3.9 / 4.51 | 643 / 609 |
| trips_10 | 1.2 / 1.29 | 2,548 / 2,581 | 4.0 / 4.34 | 626 / 592 |
| trips_100 | 1.6 / 1.76 | 1,076 / 992 | 4.8 / 5.12 | 536 / 497 |

On the 4 product CPUs, 3,100 requests a second leaves at most 1.3 ms of CPU per request under load. Provisa is at 6.5 ms. `trips_100`'s target (about 1,000 req/s, 4 ms) is the nearest.

## Setup

| | |
|---|---|
| Host | GCP Spot `n2-standard-16`, Intel Cascade Lake, us-east1-b, Ubuntu 24.04, kernel 7.0.0-1021-gcp |
| Split | Same whole-core split as the published timing run: system CPUs 0,8; PostgreSQL 1,2,9,10; product 3,4,11,12; load generator 5,6,7,13,14,15. Every product not under test frozen (`cgroup.freeze`) |
| Provisa | `e793b405a9`, DuckDB engine, direct path to PostgreSQL, 4 workers (`UVICORN_WORKERS=4`, `SO_REUSEPORT`), in its own cgroup pinned to the product CPUs |
| Harness | `competitor_timing.py` and the competitor configs of `665529504b` (the published run's harness), checked out over the analysed commit on the VM, not committed |
| Data | TLC yellow-cab trips 2024-01, 2,964,624 rows; same-rows gate passed on all four products for all three forms |
| Timing run | VM `provisa-bench-gap-140337`: `competitor_timing.py run --sizes 1 10 100 --restarts 1`, unchanged |
| Profile run | VM `provisa-bench-gap5-144042`: the same stack, then per product and form: c1 warm latency (300 requests), and 8 s throughput windows at 1, 16 and 64 connections with the product's CPU read from its cgroup `cpu.stat` at the window's start and end; for Provisa also cProfile and py-spy (below) and psycopg_pool `get_stats()` in every worker before and after each window |

Both VMs were deleted at the end of their runs. As in the published report, figures from two VMs are not compared beyond the target table.

### How the time was attributed

- **CPU per request**: the product cgroup's `usage_usec` over the window divided by the answers finished in it. For Provisa this covers every thread of every worker, including the audit writer.
- **py-spy**: `py-spy record --nonblocking --threads` at 1,000 Hz for 15 s on the worker serving one kept-alive connection (c1), and with `--subprocesses` on all workers at c64. About 2,700 on-CPU samples per form at c1, 16,000 to 18,000 at c64. Each sample goes to the stage of the leaf-most frame a stage rule names (library helpers such as sqlglot and `copy` count for their caller). A sample whose leaf is psycopg `Connection.wait` counts as waiting for PostgreSQL. Stage µs = stage share of on-CPU samples × measured CPU per request.
- **py-spy `--native`** was run too (rate 500, the serving worker). Each native sample pauses the process to unwind 30-odd threads, so a 15 s recording finished only 113 to 126 requests, and the request thread was almost never caught on CPU. Those recordings are unusable for attribution, so the front loop's C time (uvloop, httptools) appears below as one stage.
- **cProfile**: one `cProfile.Profile` enabled around each request's run on its request thread (`request_thread._serve`), 15 s at c1. On Python 3.12 the profiler is process-wide while enabled. It inflates the request to 8.4 ms (from 4.4 ms CPU) and charges about 1.5 µs a call, so functions called 100 times a request read 10 to 40 times too high. It is used here for call counts and for the costs of single calls, scaled by 4.40 / 8.41.

The scripts (`gap_profile.py`, `hook/sitecustomize.py`, `analyze.py`) and every raw file are kept with the run outputs in `~/provisa-agent-logs/gap-vm/` on the lead's machine. They are analysis tools and are not committed.

## CPU per request, every product

Product CPU per answered request (ms), from the product's cgroup, profile run.

| Form | Connections | Provisa | Hasura | PostGraphile | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 1 | 4.40 | 0.57 | 0.62 | 0.79 |
| trips_1 | 16 | 6.46 | 0.74 | 0.35 | 0.40 |
| trips_1 | 64 | 6.64 | 0.93 | 0.37 | 0.41 |
| trips_10 | 1 | 4.49 | 0.60 | 0.53 | 0.79 |
| trips_10 | 16 | 6.54 | 0.84 | 0.42 | 0.70 |
| trips_100 | 1 | 5.33 | 0.67 | 1.21 | 3.52 |
| trips_100 | 16 | 7.88 | 0.92 | 1.12 | 3.60 |

Requests a second at the same steps:

| Form | Connections | Provisa | Hasura | PostGraphile | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 1 | 217 | 855 | 972 | 820 |
| trips_1 | 16 | 609 | 4,193 | 3,087 | 2,691 |
| trips_1 | 64 | 602 | 2,544 | 2,928 | 2,651 |
| trips_10 | 16 | 463 | 3,482 | 2,581 | 1,613 |
| trips_100 | 16 | 497 | 3,363 | 992 | 365 |

Provisa's figure at 16 and 64 connections is CPU-bound: 609 × 6.46 ms = 3.9 of its 4 CPUs. PostGraphile at 3,087 × 0.35 ms uses 1.1 CPUs, and Apollo at 2,691 × 0.40 ms uses 1.1: each is one Node process. Hasura uses 3.1 CPUs at 4,193 requests a second.

At one connection Provisa's CPU (4.40 ms) is a little more than its wall time (4.2 ms p50): the audit writer thread works beside the request. Under load the CPU per request grows by half (4.40 to 6.46 ms) with the same work per request. Each worker then runs its front loop and up to 16 request threads on one GIL, on CPUs that are hyperthread pairs. The growth shows in py-spy as more samples in the driver and pipeline frames at c64, where threads wait to run Python again after a socket read.

### What the others do instead

`[inferred]` from the products' documented designs. This run measured their time and CPU only.

- **Hasura** compiles the GraphQL document to one SQL statement per root field that builds the response JSON inside PostgreSQL (`json_agg`, `row_to_json`) and caches that plan per query text and role. It writes the bytes PostgreSQL returns into the HTTP response without decoding rows. Its Haskell runtime serves requests on green threads over all cores, with no global lock.
- **PostGraphile v5** plans an operation once (Grafast), keeps the plan by document, and runs one SQL statement. It shapes the rows into JSON in one Node process; at 1 to 10 rows that costs 0.35 to 0.42 ms of CPU.
- **Apollo Server + Prisma** resolves fields in JavaScript and asks Prisma for the rows. It is cheap at 1 row (0.40 ms) and grows with rows (3.6 ms at 100).

None of the three runs a governance pass, an audit write, a materialization or residency check, or a deadline per request. Provisa does all of those on every read, and each is attributed below.

## Attribution, Provisa

Per request, at one connection unless the column says c64. The py-spy columns add up to the measured CPU per request (4.40, 4.49, 5.33 ms at c1; 6.76 and 8.11 ms during the c64 recordings). cProfile figures are scaled (see the method) and given with call counts for `trips_1`.

### Wall time at one connection, `trips_1`

| Part | ms |
|---|---|
| Client-measured p50 | 4.20 |
| Waiting for PostgreSQL (psycopg `Connection.wait`, 8.1% of all samples on the request's threads) | about 0.36 |
| Provisa CPU on the request's path (front loop and request thread) | about 3.8 |
| Provisa CPU off the path (audit writer thread) | 0.33 |

### CPU by stage

| Stage | trips_1 c1 (µs) | trips_10 c1 | trips_100 c1 | trips_1 c64 | trips_100 c64 | cProfile trips_1, scaled µs (calls) |
|---|---|---|---|---|---|---|
| Front loop: uvicorn, uvloop, httptools, cross-thread wake-ups (C, no Python frame below `asyncio.Runner.run`) | 903 | 849 | 885 | 1,289 | 1,438 | not on the request thread |
| Request thread hand-off: thread pool queue, connection-loop checkout, relay | 294 | 245 | 233 | 251 | 504 | 54 + 101 + 38 (`connection_loop`, `_request`, `_flush`) |
| Pipeline route and execute, other frames (`_route_compiled`, `_bound_statement`, `resolve_trace_scope`, `RegisteredTablesCache.get`, `replica_hot.count_scope`, `SourcePool.execute`) | 364 | 415 | 539 | 1,424 | 1,751 | - |
| Audit writer thread (psycopg `executemany` pipeline into the control plane, `qualified_table_names`) | 331 | 327 | 358 | 432 | 497 | off the request thread |
| Audit on the request thread (`audit_graphql_request`, `enforced_for_request`, `enqueue_audit`) | 96 | 111 | 88 | 25 | 32 | 156 (1) + 100 (1) + 103 (2) |
| Load window, residency, engine wake (`refuse_named_outside_window`, `readable_now`, `_window`, `ensure_resident`, `ensure_engine_awake`, `provisioning_available`) | 252 | 237 | 315 | 113 | 128 | 73 + 95 + 160 + 63 + 57; `_window` 289 calls |
| PostgreSQL driver CPU (psycopg prepare, send, description) | 240 | 239 | 233 | 1,905 | 1,974 | `drivers/postgresql.execute` 333 (1) |
| Result decode | 28 | 32 | 17 | 48 | 60 | `_result` 45 (1) |
| Pool checkout and return | 21 | 8 | 10 | 3 | 6 | `getconn` 10 + `putconn` 8 |
| `would_materialize_optimize` (incl. `find_api_table_names` sqlglot walk, `_statement_endpoints`, `_pipeline_tables`, `_StatementHot`) | 232 | 274 | 281 | 122 | 145 | 459 (1); `find_api_table_names` 190; sqlglot `walk` 106 calls |
| Unattributed (sqlglot `iter_expressions` with no Provisa caller in the sample, `os.environ` reads, `TraceScopeSnapshot.debug_for`) | 240 | 232 | 233 | 120 | 118 | - |
| JSON encode and response body (`_format_response`, `graphql_field` per-row lambda) | 180 | 268 | 707 | 69 | 467 | 156 (1) at 1 row, 332 at 100 rows |
| Provisa ASGI middleware (rate limit, high security, org routing, egress meter, OData headers, response headers, model change, transport, coordinator gate, query gate, error redaction) | 174 | 128 | 189 | 172 | 202 | 16 to 239 each (1) |
| Endpoint, other frames (`graphql_endpoint`, `_handle_query`, `_execute_one_field`, `_build_redirect_params`) | 166 | 143 | 159 | 70 | 69 | - |
| FastAPI parameter resolution (`solve_dependencies`, 8 `Header()` parameters and the body dependency) | 156 | 152 | 252 | 96 | 93 | 476 (3); `request_params_to_args` 374 (12) |
| Plan copy (`prepared_copies`, `copy.deepcopy` of the kept fields) | 104 | 103 | 119 | 61 | 61 | 336 (1); `deepcopy` 280 calls |
| Governed plan (`GovernedPlan.__init__`, `governance_anchors`, `plan_key`, `governance_settings`) | 94 | 130 | 82 | 54 | 52 | 219 (3) |
| Starlette (`ServerErrorMiddleware`, `ExceptionMiddleware`) | 86 | 70 | 103 | 36 | 42 | 80 (1) |
| Auth middleware | 73 | 85 | 86 | 34 | 35 | 61 (1) |
| Deadline and limits (`open_request`, `request_timeout_for`, `default_row_limit`) | 62 | 75 | 69 | 21 | 20 | 76 (1) + 76 (2) + 52 (3) |
| FastAPI and Starlette routing | 60 | 78 | 61 | 30 | 28 | - |
| asyncio, uvloop and socket Python frames | 52 | 56 | 57 | 41 | 45 | - |
| Compile (kept lowering, parameter binding) | 47 | 56 | 71 | 22 | 30 | - |
| `settings_registry.value` | 42 | 59 | 50 | 23 | 24 | 206 (13.1) |
| OpenTelemetry and logging | 32 | 37 | 36 | 48 | 34 | `otel_send` 37 |
| Write admission (`is_write` on a kept read) | 29 | 32 | 10 | 13 | 17 | 88 (1) |
| GraphQL plan lookup (`PlanRequest`, `PlanSlot`) | 10 | 11 | 23 | 6 | 2 | 92 (1) |
| GraphQL parse and validate | 0 | 0 | 0 | 0 | 0 | not called: the kept document is reused |
| `_active_runtime` and the org registry | 5 | 6 | 9 | 3 | 3 | 188 (108.9) |
| Analysis hook thread (pool snapshots; not product cost) | 23 | 24 | 44 | 106 | 164 | - |

Reading the table:

- GraphQL parse, validate and compile are already kept (REQ-1897) and cost under 0.1 ms together. The small-request time is spent around the kept plan.
- The c64 columns move CPU into the driver and pipeline frames: per request the work is the same, and the extra samples are threads waiting to run again after a socket read (see "CPU per request").
- cProfile overstates functions that are called many times. `_active_runtime` reads 188 µs in cProfile and 5 µs in py-spy; `settings_registry.value` 206 and 42; FastAPI parameters 476 and 156. The estimates in queue row `small-request-overhead-2` came from cProfile and are corrected in the fix list.

## Pool

The bench config's PostgreSQL source sets neither `pool_min` nor `pool_max` (the generated `provisa-gap.yaml` has no pool keys), so each worker runs the defaults of `provisa/core/models.py:406-407`: 1 and 5. Pool counters summed over the 4 workers for each throughput window:

| Form | Connections | Pool requests | Queued | Wait total (ms) | Mean wait (µs) | Connections opened | Pool size per worker at the end (max 5) |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 2,166 | 0 | 0 | 0 | 0 | 1, 1, 1, 1 |
| trips_1 | 16 | 5,400 | 20 | 211 | 39 | 9 | 4, 3, 4, 2 |
| trips_1 | 64 | 5,942 | 6 | 52 | 9 | 3 | 4, 4, 4, 4 |
| trips_10 | 16 and 64 | 4,576 and 5,858 | 0 | 0 | 0 | 0 | 4, 4, 4, 4 |
| trips_100 | 1, 16, 64 | 1,810 to 4,960 | 0 | 0 | 0 | 0 | 4, 4, 4, 4 |

`requests_waiting` was 0 in every snapshot and no worker reached its maximum. Each worker grew to at most 4 connections, opened on demand during the first loaded window (12 opens, about 40 ms each), and afterwards no request waited. The pool's share of CPU is 3 to 21 µs a request. Neither the pool size nor on-demand opening limits requests a second or p50, so the pool gets no fix job. A worker never has more than 4 statements in flight because its request threads take turns on one GIL; a larger pool would not change that.

## Ranked fixes

Each is one bounded job with a micro-benchmark that fails before the change. Savings are for `trips_1` at one connection, from the py-spy column, and assume the stage's cost goes to near zero where the fix caches a per-plan or per-version answer.

| # | Job | Files | Expected saving (trips_1 c1 CPU) | Micro-benchmark, red then green |
|---|---|---|---|---|
| 1 | **Front loop and request-thread hand-off.** First attribute the 0.9 ms of C time with Linux `perf record -g` on one pinned worker (py-spy `--native` cannot sample it here). Then cut it: one wake-up per request each way, no per-request `call_soon_threadsafe` chain, and the GIL hand-offs that make CPU per request grow 4.4 to 6.6 ms under load. Running a small buffered request on the front loop itself would change REQ-1882 ("the request runs on its own request thread"): that option needs the maintainer's decision before it is built. | `provisa/core/request_thread.py`, `provisa/core/connection_loop.py`, uvicorn setup in `provisa/api/app.py` | 0.5 to 1.0 ms at c1; under load the 2 ms growth | ASGI round trip of a no-op route through `RequestThreadMiddleware`: µs and wake-ups per request, and CPU per request at 16 connections on one worker |
| 2 | **Kept-plan route decision.** A kept GraphQL plan answered on the direct route keeps the decisions `_route_compiled`, `_govern_and_route_compiled_planned` and `_optimize_and_route_cached` reach (route, no materialization, no window, no wake, trace scope), keyed by the registry and settings versions, and the next request with that plan goes from bound statement to driver. | `provisa/pgwire/_pipeline.py`, `provisa/pgwire/governed_plan.py`, `provisa/api/data/graphql_plan.py` | about 0.5 ms (pipeline and endpoint frames) | the second identical GraphQL read through `_govern_and_route_compiled`: µs per call, and a test that a registry or settings change drops the kept decision |
| 3 | **Audit write batching.** The writer thread spends 331 µs a request inserting one record through `executemany`; write the queue in batches (one `COPY` or one multi-row insert per flush), and compute `qualified_table_names` once per kept plan. Every request is still audited. | `provisa/audit/writer.py`, `provisa/audit/pipeline.py`, `provisa/audit/query_log.py` | about 0.3 ms | 1,000 queued audit records flushed: CPU µs per record, and every record present in the control plane |
| 4 | **Data-path middleware.** Eleven Provisa ASGI middlewares, two Starlette ones and the OpenTelemetry one each wrap `send` per request (174 + 86 + 73 + 32 µs). Fold the per-request ones on `/data/*` into one ASGI callable that does the same checks in order; skip the OTel ASGI wrapper while tracing is off. | `provisa/api/app.py` (middleware registration), `provisa/auth/middleware.py`, `provisa/api/middleware/*` | about 0.25 ms | one `/data/graphql` request through the stack with a stub endpoint: µs per request, and the existing middleware tests unchanged |
| 5 | **Load window, residency and engine wake per plan.** `_window` runs 289 times a request; `ensure_resident`, `ensure_engine_awake` (3 calls) and `provisioning_available` (3 calls) re-read state that changes only with the registry or settings. Answer them once per kept plan and version. | `provisa/mv/load_window.py`, `provisa/federation/query_residency.py`, `provisa/federation/engine_wake.py`, `provisa/federation/k8s_provisioner.py` | about 0.2 ms | `refuse_named_outside_window` + `ensure_resident` for a kept plan: µs per call, and a window change refused at once |
| 6 | **`would_materialize_optimize` per plan** (queue `small-request-overhead-2` item 2). Keep `find_api_table_names` per kept tree; index `state.tables` and the endpoints by table id. | `provisa/api/data/materialization.py`, `provisa/compiler/nf_extractor.py` | about 0.2 ms (the queue's 315 µs is cProfile) | the existing would-materialize tests plus µs per call on a 290-table state |
| 7 | **Row JSON without a Python call per row.** `graphql_field`'s per-row lambda (`provisa/executor/json_encoders.py:219`) costs 180 µs at 1 row and 707 µs at 100. Encode the rows in the Rust encoder (`provisa._encoders`) from the driver's tuples. | `provisa/executor/json_encoders.py`, `rust/` encoder, `provisa/api/data/endpoint_helpers.py` | about 0.1 ms at 1 row, 0.5 ms at 100 rows | encode 1, 10 and 100 trips rows to the GraphQL answer: µs per call, bytes identical to today's answer |
| 8 | **Header parameters read from the request** (queue item 1). Register `/data/graphql` POST/GET through a handler that reads the 8 headers from the raw request, keeps them in OpenAPI via `openapi_extra`, and returns the same refusal for a bad `X-Provisa-Redirect-Threshold`. | `provisa/api/data/endpoint.py` | about 0.15 ms (the queue's 420 µs is cProfile) | FastAPI dependency solving for the route: µs per request; the 422-equivalent refusal unchanged |
| 9 | **Per-request resolution memo** (queue items 3 and 4). Resolve `settings_registry.value` once per request (13 calls) and the `GovernedPlan` keys and anchors once per plan (3 constructions); keep the request's runtime in its context (109 `_active_runtime` calls, 5 µs by py-spy, so small). Also the 3 `default_row_limit` and 2 `request_timeout_for` calls. | `provisa/core/settings_registry.py`, `provisa/pgwire/governed_plan.py`, `provisa/api/app.py`, `provisa/core/limits.py` | about 0.15 ms | µs per request for the settings reads and plan construction; a settings change seen by the next request |
| 10 | **Driver CPU on a kept statement.** psycopg's prepare and send path (`_maybe_prepare_gen`, `_send_query_prepared`, `description`) costs 240 µs; execute a kept plan's statement prepared once per connection with a tuple row factory. | `provisa/executor/drivers/postgresql.py`, `provisa/executor/pool.py` | about 0.1 ms | 1,000 executions of the `trips_1` statement through the driver: µs per call |
| 11 | **Plan copy without `deepcopy`.** `prepared_copies` deep-copies the kept fields (280 `deepcopy` calls). Copy only the fields execution rewrites. | `provisa/api/data/graphql_plan.py`, `provisa/compiler/sql_types.py` | about 0.09 ms | `prepared_copies()` µs per call; the plan-cache tests that check a request cannot change the kept plan |

Together these come to about 3.1 ms of the 4.4 ms at one connection. That leaves about 1.3 ms of CPU and about 1.7 ms p50 with the database wait, against a 1.3 ms target. The throughput target (1.3 ms of CPU per request under load) also needs fix 1's growth under load removed. After fixes 1 to 4 land, the profile run here should be repeated before the remaining jobs are briefed, since the stages below 100 µs move as the large ones go.

Not ranked:

- **Pool size**: no job (see "Pool").
- **GraphQL parse, validate and compile**: already kept, under 0.1 ms.
