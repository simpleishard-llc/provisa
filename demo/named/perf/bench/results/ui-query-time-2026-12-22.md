# Where the GraphQL explorer's 18 ms goes, 2026-12-22 (REQ-2441, REQ-2404)

Asked for by the maintainer on 2026-12-22. Question: the GraphQL explorer shows about 18 ms for
`query { ps__pets { name price species } }` (source `pet-store-sqlite`) while the benchmarks report
0.69 ms at p50. Audit and OTel were already ruled out. Where does the time go?

## Answer

- **The explorer's query never reaches the compiled adapter.** `ps__pets` is a SQLite table read
  through the DuckDB engine (route `engine`). The adapter keeps only a read whose columns it reads
  from libpq: a PostgreSQL source, or the PostgreSQL engine on a lent connection
  (`kept_reads.check_route`). Every request logged "a GraphQL read is not kept: the encoder does
  not read one of its columns from libpq", and 0 of 250 warm SQLite requests were answered by the
  adapter. Each one runs the whole Python pipeline and a DuckDB statement over the SQLite file.
- **The 0.69 ms is the adapter answering a PostgreSQL read.** The same shape on a PostgreSQL table
  (`ps__petsPg`, 3 columns, 7 rows) was answered by the adapter on 50 of 50 warm requests: 0.62 ms
  p50 to headers with the bench's headers and 0.69 ms with the explorer's, sent straight to the
  API. Through the Vite proxy it is 2.17 ms.
- **The SQLite query's time, warm, through the explorer's path** (Vite proxy, Query Stats off,
  p50, CI runner): 20.0 ms to headers. Its parts, each at its own p50 (so they do not add
  exactly):

  | Part | ms (p50) |
  |---|---|
  | DuckDB executing over SQLite: open cursor | 9.2 |
  | DuckDB executing over SQLite: fetch batches | 2.8 |
  | Python ASGI middleware and send, outside the route | 4.1 |
  | governance, SQL generation and routing (plan kept) | 0.8 |
  | audit (field and request records, enqueue only) | 0.3 |
  | encode (Rust field writer), landing, plan lookup, trace scope, keep check | 0.6 |
  | network, the Vite proxy and the client (client time to headers less the server's) | 2.7 |

  Straight to the API it is 15.2 ms to headers: the same server parts (execution 8.2, middleware
  5.3) and 1.1 ms of network and client, so the Vite dev proxy adds about 1.5 ms. Parse and
  compile are 0: the plan cache answers them (REQ-1877).
- **Query Stats on keeps every read off the adapter**, PostgreSQL included: with
  `X-Provisa-Stats: true` the PostgreSQL read is answered by Python at 5.5 ms direct and 7.3 ms
  through Vite, of which 4.1 to 5.5 ms is the middleware and send outside the route and 2 ms the
  route ("the adapter does not read such a request"). The SQLite read moves by about 2 ms.
- **So the 18 ms is 8 to 12 ms of DuckDB reading SQLite, 4 to 5 ms of Python middleware, about
  2 ms of everything else in the pipeline, and 1 to 3 ms of network and proxy.** None of it is a
  phase the benchmark's 0.69 ms passes through except the network: the benchmark's read is a
  PostgreSQL read the adapter answers without Python.
- **First runs.** On a settled server the explorer's first SQLite request took 114.6 ms to headers:
  DuckDB's first open of the file 43.4 ms, first governance of the shape 19.6 ms, middleware 18.4
  ms, parse 1.0 ms and compile 0.3 ms. The first PostgreSQL request took 45.3 ms and handed the read
  to the adapter in 1.0 ms; the next one of the same text, with other headers, was the adapter's
  (0.94 ms). In the run that started measuring right at /ready (run 51087678126) nine of the ten
  first requests took 159 to 970 ms and the adapter refused reads with "the model is being rebuilt": the boot's
  background work rebuilds the model after /ready. The measured run waited for that to end (8.5 s
  after /ready and Vite).

## What was run

- Branch `perf/measure-ui-query-time` at b26647b053 (main e87824c85e plus the harness), CI run
  51093237721, isolated lane: `tests/integration/test_ui_query_time_measure.py`.
- The instance is the smoke check's (`tests/smoke/test_main_is_startable.py`): the default demo
  (`config/provisa-install.yaml`) on the native DuckDB engine, an embedded PostgreSQL control
  plane, one uvicorn process with the compiled listener in front, fakeredis, auth provider none.
  Its config, `demo/named/perf/bench/ui_query_time.yaml`, includes the smoke config and adds
  `pets_pg` on the smoke check's embedded PostgreSQL source, seeded with the pet store's seven pets.
- The backend is `demo/named/perf/bench/ui_query_time_server.py`: `main:app` with `perf_counter`
  marks on the GraphQL path's functions, set on the modules the call sites read them from. Nothing
  under `provisa/` was changed. A read the adapter answers never reaches Python, so it has client
  times only; `http_graphql.served()` says which requests those were.
- The UI's Vite dev server (`provisa-ui`, Vite 8, Node 24.24) proxies `/data/` to the backend as
  `vite.config.ts` sets it, and as `start-ui-install.sh --demo` starts it.
- `demo/named/perf/bench/ui_query_time.py` sends the query with the explorer's headers
  (`QueryPage.tsx`: `Accept`, `Content-Type`, `X-Provisa-Role: org_admin`, plus `Origin`,
  `Referer` and a browser `User-Agent`), and once with only the bench's two headers. Ten series:
  two sources, Vite or direct, Query Stats off or on, and the bench headers. Each series is one
  first request and 50 warm ones on a kept-alive client; the series are interleaved one request at
  a time, so background work falls on all of them alike. Times are to the response's headers (what
  the toolbar shows: `fetch` resolves on headers) and to the body's end.
- Host: GitHub `ubuntu-latest`, Linux x86_64, 4 CPUs, Python 3.12.16. The lane's own compose
  stack (Trino, PostgreSQL, Redis, MinIO and others) was up and idle beside the instance.

To repeat it: `bash ~/.provisa-agent/lead/ci-test.sh <branch> integration
tests/integration/test_ui_query_time_measure.py`, or against a running test instance started from
`ui_query_time_server.py`: `.venv/bin/python demo/named/perf/bench/ui_query_time.py --api URL --ui
URL --out FILE`.

## Limits

- CI is Linux on 4 shared CPUs; the explorer ran on macOS under `uvicorn --reload`. The parts and
  their ratio are what this run shows; their absolute sizes on the maintainer's machine are not
  measured here.
- The browser is not measured. The toolbar's number also holds the browser's own `fetch` overhead
  and any main-thread delay before the timer stops.
- The p95 figures include the idle compose stack and the runner's other load.
- "Middleware and send" is the server's time outside the route handler: every ASGI middleware
  (the request-thread hop, authentication, CORS, error redaction and the others), routing and
  writing the body. It was not divided further.
- Where a phase is called more than once in a request its calls are summed. A phase's time
  includes its children's (indented in the tables).

## Run 51093237721, as the harness wrote it

- commit: b26647b053
- host: Linux x86_64, 4 CPUs
- python: 3.12.16
- node: v24.24.0
- engine: duckdb (PROVISA_ENGINE), one uvicorn process, compiled listener in front
- warm requests a series: 50
- settled after /ready and Vite (s): 8.5
### Client timings (ms)
To headers is what the explorer's toolbar shows. Warm is the requests after the first.
| Source | Variant | First: to headers | First: to body end | First answered by | Warm to headers p50 / p95 | Warm to body end p50 / p95 | Warm answered by adapter |
|---|---|---|---|---|---|---|---|
| sqlite | vite, stats off | 114.61 | 118.62 | python | 20.04 / 55.68 | 23.56 / 64.12 | 0 of 50 |
| sqlite | vite, stats on | 1045.17 | 1099.98 | python | 18.13 / 48.82 | 19.35 / 52.29 | 0 of 50 |
| sqlite | direct, stats off | 187.73 | 253.07 | python | 15.18 / 36.27 | 17.98 / 49.71 | 0 of 50 |
| sqlite | direct, stats on | 12.26 | 13.97 | python | 17.55 / 51.14 | 19.36 / 68.44 | 0 of 50 |
| sqlite | direct, bench headers | 11.71 | 13.47 | python | 15.30 / 39.42 | 17.01 / 48.39 | 0 of 50 |
| postgresql | vite, stats off | 45.27 | 105.15 | python | 2.17 / 2.91 | 2.28 / 3.03 | 50 of 50 |
| postgresql | vite, stats on | 17.36 | 19.00 | python | 7.27 / 19.64 | 9.94 / 30.79 | 0 of 50 |
| postgresql | direct, stats off | 0.94 | 1.03 | adapter | 0.69 / 1.03 | 0.76 / 1.12 | 50 of 50 |
| postgresql | direct, stats on | 4.81 | 6.51 | python | 5.50 / 17.62 | 7.60 / 25.53 | 0 of 50 |
| postgresql | direct, bench headers | 0.76 | 0.84 | adapter | 0.62 / 0.86 | 0.69 / 0.97 | 50 of 50 |
### Why a read was not kept for the adapter
- sqlite, vite, stats off: a GraphQL read is not kept: a debug-trace window is open, or they were not read lately; a GraphQL read is not kept: the encoder does not read one of its columns from libpq
- sqlite, vite, stats on: a GraphQL read is not kept: the encoder does not read one of its columns from libpq
- sqlite, direct, stats off: a GraphQL read is not kept: the encoder does not read one of its columns from libpq
- sqlite, direct, stats on: a GraphQL read is not kept: the encoder does not read one of its columns from libpq
- sqlite, direct, bench headers: a GraphQL read is not kept: the encoder does not read one of its columns from libpq
- postgresql, vite, stats off: none logged
- postgresql, vite, stats on: a GraphQL read is not kept: the adapter does not read such a request, or a change overtook it
- postgresql, direct, stats off: none logged
- postgresql, direct, stats on: a GraphQL read is not kept: a debug-trace window is open, or they were not read lately
- postgresql, direct, bench headers: none logged
### Server phases: sqlite, vite, stats off (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 88.33 | 19.68 | 60.16 |
| &nbsp;&nbsp;middleware and send (outside the route) | 18.43 | 4.12 | 15.72 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.02 | 0.03 |
| &nbsp;&nbsp;request body read and JSON parse | 0.04 | 0.02 | 0.03 |
| &nbsp;&nbsp;route handler | 69.32 | 14.37 | 44.65 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.00 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.01 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.99 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.34 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.06 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 67.98 | 14.13 | 44.34 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 19.55 | 0.80 | 1.47 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.26 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 47.76 | 13.15 | 43.17 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 43.35 | 9.17 | 24.81 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 4.04 | 2.75 | 33.15 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.23 | 0.18 | 1.89 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.15 | 0.10 | 0.15 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.47 | 0.20 | 0.29 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.21 | 0.14 | 0.19 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.51 | 0.28 | 0.49 |
| client to headers less server's response start (network, proxy, client) | - | 2.66 | 8.07 |
### Server phases: sqlite, vite, stats on (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 1069.13 | 18.27 | 53.49 |
| &nbsp;&nbsp;middleware and send (outside the route) | 87.82 | 4.41 | 13.54 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.02 | 0.03 |
| &nbsp;&nbsp;request body read and JSON parse | 0.04 | 0.03 | 0.03 |
| &nbsp;&nbsp;route handler | 980.89 | 12.47 | 43.38 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.00 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.05 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.05 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 980.43 | 12.17 | 43.12 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 3.37 | 0.79 | 1.28 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.09 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 976.80 | 11.29 | 42.18 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 87.97 | 7.36 | 24.13 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 882.89 | 2.19 | 21.83 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 5.65 | 0.17 | 0.73 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.29 | 0.21 | 0.25 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.32 | 0.19 | 0.26 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.19 | 0.14 | 0.21 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.35 | 0.28 | 0.47 |
| client to headers less server's response start (network, proxy, client) | - | 2.70 | 8.86 |
### Server phases: sqlite, direct, stats off (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 253.95 | 18.38 | 51.01 |
| &nbsp;&nbsp;middleware and send (outside the route) | 82.68 | 5.25 | 27.69 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.02 | 0.03 |
| &nbsp;&nbsp;request body read and JSON parse | 0.04 | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | 170.86 | 11.67 | 26.14 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.00 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.05 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 170.51 | 11.42 | 25.88 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 1.42 | 0.78 | 1.03 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.06 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 168.86 | 10.34 | 24.90 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 25.93 | 5.98 | 21.29 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 110.95 | 2.26 | 8.62 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 31.82 | 0.18 | 1.34 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.16 | 0.10 | 0.15 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.34 | 0.19 | 0.27 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.20 | 0.13 | 0.19 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.34 | 0.26 | 0.34 |
| client to headers less server's response start (network, proxy, client) | - | 1.14 | 15.06 |
### Server phases: sqlite, direct, stats on (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 15.96 | 19.23 | 43.69 |
| &nbsp;&nbsp;middleware and send (outside the route) | 6.74 | 4.32 | 24.90 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.02 | 0.03 |
| &nbsp;&nbsp;request body read and JSON parse | 0.04 | 0.02 | 0.04 |
| &nbsp;&nbsp;route handler | 8.63 | 12.92 | 36.58 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.00 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.05 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 8.27 | 12.67 | 36.34 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 0.86 | 0.74 | 1.12 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.06 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 7.17 | 11.49 | 35.48 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 4.75 | 7.30 | 22.03 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 1.91 | 2.32 | 12.24 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.26 | 0.18 | 2.74 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.25 | 0.21 | 0.26 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.25 | 0.19 | 0.28 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.15 | 0.14 | 0.19 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.53 | 0.27 | 0.36 |
| client to headers less server's response start (network, proxy, client) | - | 1.44 | 8.39 |
### Server phases: sqlite, direct, bench headers (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 13.18 | 17.04 | 44.73 |
| &nbsp;&nbsp;middleware and send (outside the route) | 3.85 | 4.72 | 22.60 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.02 | 0.02 | 0.03 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.02 | 0.04 |
| &nbsp;&nbsp;route handler | 9.00 | 11.43 | 31.12 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.00 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.04 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 8.72 | 11.19 | 30.85 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 0.82 | 0.75 | 1.16 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.05 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 7.72 | 10.25 | 29.80 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 6.25 | 6.17 | 18.98 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 1.03 | 2.32 | 7.48 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.32 | 0.17 | 3.10 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.12 | 0.10 | 0.15 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.23 | 0.18 | 0.24 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.16 | 0.14 | 0.18 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.28 | 0.27 | 0.38 |
| client to headers less server's response start (network, proxy, client) | - | 1.12 | 3.89 |
### Server phases: postgresql, vite, stats off (ms)
Routes: direct:smoke-pg. Warm: the 0 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 113.55 | - | - |
| &nbsp;&nbsp;middleware and send (outside the route) | 77.09 | - | - |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.02 | - | - |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | - | - |
| &nbsp;&nbsp;route handler | 35.42 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.01 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 1.02 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.30 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.04 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 34.13 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 11.81 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.00 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 21.76 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 16.13 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 0.26 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 5.26 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.11 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.20 | - | - |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.18 | - | - |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | - | - |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.99 | - | - |
| client to headers less server's response start (network, proxy, client) | - | - | - |
### Server phases: postgresql, vite, stats on (ms)
Routes: direct:smoke-pg. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 10.74 | 8.35 | 20.86 |
| &nbsp;&nbsp;middleware and send (outside the route) | 6.12 | 5.48 | 18.57 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.02 | 0.02 | 0.03 |
| &nbsp;&nbsp;request body read and JSON parse | 0.04 | 0.02 | 0.04 |
| &nbsp;&nbsp;route handler | 3.73 | 2.27 | 6.20 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.00 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.06 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.03 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 3.38 | 1.98 | 5.70 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 1.24 | 0.67 | 0.97 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 1.94 | 1.07 | 4.71 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 0.96 | 0.40 | 3.38 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 0.23 | 0.19 | 0.27 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.54 | 0.16 | 0.69 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.21 | 0.19 | 0.25 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.19 | 0.16 | 0.23 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.18 | 0.14 | 0.18 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.84 | 0.10 | 0.13 |
| client to headers less server's response start (network, proxy, client) | - | 2.86 | 7.89 |
### Server phases: postgresql, direct, stats on (ms)
Routes: direct:smoke-pg. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 6.16 | 6.92 | 19.36 |
| &nbsp;&nbsp;middleware and send (outside the route) | 3.68 | 4.10 | 13.11 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.02 | 0.02 | 0.03 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.02 | 0.05 |
| &nbsp;&nbsp;route handler | 2.34 | 2.13 | 10.99 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.00 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.03 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 2.05 | 1.86 | 10.72 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 0.88 | 0.67 | 0.96 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.01 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 0.99 | 0.93 | 9.90 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 0.30 | 0.39 | 5.40 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 0.21 | 0.18 | 0.27 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.27 | 0.15 | 0.75 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.21 | 0.18 | 0.23 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.18 | 0.16 | 0.23 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.15 | 0.13 | 0.17 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.09 | 0.09 | 0.12 |
| client to headers less server's response start (network, proxy, client) | - | 1.09 | 6.89 |
