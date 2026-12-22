# Where the GraphQL explorer's 18 ms goes, 2026-12-22 (REQ-2441, REQ-2404)

Asked for by the maintainer on 2026-12-22. Question: the GraphQL explorer shows about 18 ms for
`query { ps__pets { name price species } }` (source `pet-store-sqlite`) while the benchmarks report
0.69 ms at p50. Audit and OTel were already ruled out. Where does the time go?

## Answer

- **The explorer's query never reaches the compiled adapter.** `ps__pets` is a SQLite table read
  through the DuckDB engine (route `engine`). The adapter keeps only a read whose columns it reads
  from libpq: a PostgreSQL source, or the PostgreSQL engine on a lent connection
  (`provisa/api/kept_reads.py`, `check_route`). Every SQLite request logged "a GraphQL read is not
  kept: the encoder does not read one of its columns from libpq", and none of the 270 warm SQLite
  requests of the run was answered by the adapter. Each one runs the whole Python pipeline and a
  DuckDB statement over the SQLite file.
- **The 0.69 ms is the adapter answering a PostgreSQL read.** It is Provisa's p50 for `trips_1`
  and `zone_trips_1` in `competitor-timing-2026-12-18.md` (lean stage: audit off, 4 workers,
  n2-standard-16, a PostgreSQL source, the bench's load generator). The same code path here, on
  another host: the same shape on a PostgreSQL table (`ps__petsPg`, 3 columns, 7 rows) answered by
  the adapter took 0.94 to 0.96 ms p50 to headers straight to the API (0.62 to 0.69 ms in the
  quieter run 51093237721), and 2.4 to 2.6 ms through the Vite proxy.
- **The SQLite query as a person sends it** (Vite proxy, Query Stats off, one request a second,
  p50 of 20): **10.9 ms to headers**. Its parts, each at its own p50 (they do not add exactly):

  | Part | ms |
  |---|---|
  | DuckDB executing over SQLite: open cursor | 3.4 |
  | DuckDB executing over SQLite: fetch batches | 0.9 |
  | Python ASGI middleware before the headers (outside the route) | 1.9 |
  | governance, SQL generation and routing (plan kept, REQ-1877) | 1.0 |
  | audit (field and request records, enqueue only) | 0.4 |
  | encode (Rust field writer), landing, plan lookup, trace scope | 0.4 |
  | server time to response start, all of the above | 8.2 |
  | network, the Vite proxy and the client (to headers less the server's response start) | 2.8 |

  After the headers the server spends another 2.9 ms (sending the body, the request's audit
  record, the adapter's keep check). The toolbar does not count it.
- **Back to back the same query is slower.** Sent in rounds with no pause, it took 27.0 ms p50 to
  headers through Vite and 20.0 ms direct (20.0 and 15.2 ms in run 51093237721). The extra is in
  the DuckDB statement: open cursor 9.7 ms and fetch 3.2 ms against 3.4 and 0.9 when spaced. The
  rest of the pipeline is the same: middleware before headers 2.3 ms, governance 1.0 ms. The
  previous request's after-headers work (2.9 to 5.8 ms) and a model rebuild during the rounds
  (below) overlap it.
- **The Vite dev proxy adds about 1.5 ms**: network and client time is 3.7 ms through Vite and
  2.1 ms direct (2.7 and 1.1 ms in run 51093237721).
- **Query Stats on keeps every read off the adapter**, PostgreSQL included ("the adapter does not
  read such a request"). The PostgreSQL read then takes 8.3 ms direct and 9.8 ms through Vite, of
  which the route is 2.9 ms and the middleware before headers 2.0 to 2.2 ms. The SQLite read moves
  by 2 to 3 ms.
- **So the explorer's 18 ms is a DuckDB statement over SQLite (4 to 13 ms, longest when requests
  come back to back), the Python pipeline around it (about 4 ms before the headers: middleware 2,
  governance 1, audit, encoding and the rest 1), and 2 to 4 ms of network, client and the Vite
  proxy.** The benchmark's 0.69 ms passes through none of the Python or DuckDB parts: it is a
  PostgreSQL read the adapter answers without Python.
- **First requests.** The run's first request, the explorer's SQLite query through Vite on a
  settled server, took 177.5 ms to headers: DuckDB's first open of the file 102.1 ms, the first
  governance of the shape 54.8 ms. The first PostgreSQL request took 35.8 ms and handed the read to
  the adapter; the next one of the same text, with other headers, was the adapter's (1.42 ms).
  Other series' first requests reuse the kept plan and are not first reads. One, the direct SQLite
  read, took 738.9 ms with 652.4 ms in opening the DuckDB cursor; it was seen once and is not
  explained here. In a run that measured right at /ready (51087678126) nine of the ten first
  requests took 159 to 970 ms, and the adapter refused reads with "the model is being rebuilt":
  the boot's background work rebuilds the model after /ready. The measured runs first waited for
  the adapter to answer a read (11.3 s after /ready and Vite here). A rebuild still came during
  the rounds: 11 or 12 of 50 PostgreSQL reads in each stats-off series were Python's, with the
  same reason.

## What was run

- Branch `perf/measure-ui-query-time` at db14c6de72 (main e87824c85e plus the harness). CI run
  51104665351, isolated lane, `tests/integration/test_ui_query_time_measure.py`: every job green.
  Run 51093237721 (b26647b053, the same measurement without rotation, spacing or the split at the
  headers) is cited for comparison; its "results by lane" job failed on where the test wrote its
  tables, since fixed.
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
  two sources, Vite or direct, Query Stats off or on, and the bench headers. Each is one first
  request and 50 warm ones on a kept-alive client. The series are interleaved one request at a
  time; round 0 runs in a fixed order so the run's first request is the explorer's, and each later
  round starts one series further on. Then the explorer's default is sent 20 times a second apart
  for each source. Times are to the response's headers (what the toolbar shows: `fetch` resolves
  on headers) and to the body's end.
- Host: GitHub `ubuntu-latest`, Linux x86_64, 4 CPUs, Python 3.12.16. The lane's own compose
  stack (Trino, PostgreSQL, Redis, MinIO and others) was up and idle beside the instance.

To repeat it: `bash ~/.provisa-agent/lead/ci-test.sh <branch> integration
tests/integration/test_ui_query_time_measure.py`, or against a running test instance started from
`ui_query_time_server.py`: `.venv/bin/python demo/named/perf/bench/ui_query_time.py --api URL --ui
URL --out FILE`.

## Limits

- CI is Linux on 4 shared CPUs; the explorer ran on macOS under `uvicorn --reload`. Two CI runs of
  the same harness differed by up to 7 ms at p50 on the SQLite series. The parts and their order
  are what the runs show; their sizes on the maintainer's machine are not measured here.
- The browser is not measured. The toolbar's number also holds the browser's own `fetch` overhead
  and any main-thread delay before the timer stops.
- The harness acts as `org_admin`. The explorer sends its acting-role set; under the demo's
  assignments ("Role: All", one assignment) that is `org_admin` too, but another set was not
  measured.
- The timing marks and the DEBUG logger on `provisa.api.http_graphql` cost only requests Python
  answers, and add to their times.
- The p95 figures include the idle compose stack, the runner's other load and the model rebuild.
- "Middleware" is the server's time outside the route handler: every ASGI middleware (the
  request-thread hop, authentication, CORS, error redaction and the others) and routing. It was
  not divided further.
- Where a phase is called more than once in a request its calls are summed. A phase's time
  includes its children's (indented in the tables).

## Run 51104665351, as the harness wrote it

- commit: db14c6de72
- host: Linux x86_64, 4 CPUs
- python: 3.12.16
- node: v24.24.0
- engine: duckdb (PROVISA_ENGINE), one uvicorn process, compiled listener in front
- warm requests a series: 50
- settled after /ready and Vite (s): 11.3
### Client timings (ms)
To headers is what the explorer's toolbar shows. Warm is the requests after the first; a series sent a second apart has no first.
| Source | Variant | First: to headers | First: to body end | First answered by | Warm to headers p50 / p95 | Warm to body end p50 / p95 | Warm answered by adapter |
|---|---|---|---|---|---|---|---|
| sqlite | vite, stats off | 177.49 | 180.87 | python | 27.03 / 198.13 | 32.18 / 279.62 | 0 of 50 |
| sqlite | vite, stats on | 120.94 | 158.16 | python | 29.10 / 332.19 | 32.18 / 408.08 | 0 of 50 |
| sqlite | direct, stats off | 738.92 | 741.19 | python | 19.97 / 143.05 | 26.47 / 187.36 | 0 of 50 |
| sqlite | direct, stats on | 14.77 | 17.01 | python | 22.40 / 496.75 | 25.28 / 524.84 | 0 of 50 |
| sqlite | direct, bench headers | 169.13 | 171.94 | python | 21.04 / 162.90 | 24.20 / 183.43 | 0 of 50 |
| postgresql | vite, stats off | 35.79 | 44.02 | python | 2.63 / 67.77 | 2.79 / 106.58 | 38 of 50 |
| postgresql | vite, stats on | 81.52 | 120.25 | python | 9.76 / 56.82 | 13.38 / 126.86 | 0 of 50 |
| postgresql | direct, stats off | 1.42 | 1.55 | adapter | 0.96 / 23.97 | 1.07 / 50.45 | 38 of 50 |
| postgresql | direct, stats on | 58.36 | 86.91 | python | 8.32 / 58.58 | 12.98 / 67.12 | 0 of 50 |
| postgresql | direct, bench headers | 1.15 | 1.27 | adapter | 0.94 / 12.90 | 1.07 / 23.07 | 39 of 50 |
| sqlite | vite, stats off, 1 s apart | - | - | - | 10.85 / 42.18 | 12.47 / 43.30 | 0 of 20 |
| postgresql | vite, stats off, 1 s apart | - | - | - | 2.44 / 3.09 | 2.64 / 3.23 | 20 of 20 |
### Why a read was not kept for the adapter
- sqlite, vite, stats off: a GraphQL read is not kept: the encoder does not read one of its columns from libpq; a GraphQL read is not kept: the model is being rebuilt
- sqlite, vite, stats on: a GraphQL read is not kept: a debug-trace window is open, or they were not read lately; a GraphQL read is not kept: the encoder does not read one of its columns from libpq; a GraphQL read is not kept: the model is being rebuilt
- sqlite, direct, stats off: a GraphQL read is not kept: a debug-trace window is open, or they were not read lately; a GraphQL read is not kept: the encoder does not read one of its columns from libpq; a GraphQL read is not kept: the model is being rebuilt
- sqlite, direct, stats on: a GraphQL read is not kept: a debug-trace window is open, or they were not read lately; a GraphQL read is not kept: the encoder does not read one of its columns from libpq; a GraphQL read is not kept: the model is being rebuilt
- sqlite, direct, bench headers: a GraphQL read is not kept: the encoder does not read one of its columns from libpq; a GraphQL read is not kept: the model is being rebuilt
- postgresql, vite, stats off: a GraphQL read is not kept: the model is being rebuilt
- postgresql, vite, stats on: a GraphQL read is not kept: a debug-trace window is open, or they were not read lately; a GraphQL read is not kept: the adapter does not read such a request, or a change overtook it; a GraphQL read is not kept: the model is being rebuilt
- postgresql, direct, stats off: a GraphQL read is not kept: the model is being rebuilt
- postgresql, direct, stats on: a GraphQL read is not kept: the adapter does not read such a request, or a change overtook it; a GraphQL read is not kept: the model is being rebuilt
- postgresql, direct, bench headers: a GraphQL read is not kept: the model is being rebuilt
- sqlite, vite, stats off, 1 s apart: a GraphQL read is not kept: the encoder does not read one of its columns from libpq
- postgresql, vite, stats off, 1 s apart: none logged
### Server phases: sqlite, vite, stats off (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 171.36 | 29.91 | 281.98 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 165.87 | 20.86 | 181.75 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 2.25 | 2.27 | 14.88 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 5.49 | 5.76 | 74.10 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 6.89 | 7.92 | 85.88 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.04 | 0.03 | 0.04 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.03 | 0.05 |
| &nbsp;&nbsp;route handler | 163.55 | 17.90 | 174.24 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.01 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 1.36 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.38 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.09 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 161.79 | 17.44 | 173.91 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 54.77 | 1.04 | 3.72 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.38 | 0.05 | 0.08 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 106.30 | 16.30 | 172.67 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 102.14 | 9.73 | 78.25 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 3.46 | 3.18 | 63.56 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.54 | 0.26 | 5.62 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.16 | 0.14 | 0.19 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.31 | 0.25 | 0.33 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.19 | 0.18 | 0.27 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.01 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.85 | 0.34 | 0.59 |
| client to headers less server's response start (network, proxy, client) | - | 3.66 | 13.33 |
### Server phases: sqlite, vite, stats on (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 167.45 | 30.52 | 416.89 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 117.05 | 23.00 | 299.74 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 38.94 | 2.43 | 30.61 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 50.40 | 5.24 | 37.56 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 88.97 | 8.01 | 62.06 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.03 | 0.06 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | 78.05 | 19.00 | 287.36 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.04 | 0.04 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.04 | 0.04 | 0.08 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 77.63 | 18.51 | 287.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 1.84 | 1.02 | 1.89 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.05 | 0.05 | 0.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.01 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 75.57 | 16.19 | 285.73 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 7.01 | 11.76 | 108.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 67.08 | 3.17 | 89.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 1.24 | 0.25 | 6.53 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.25 | 0.27 | 0.33 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.25 | 0.25 | 0.37 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.19 | 0.18 | 0.25 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.36 | 0.33 | 0.53 |
| client to headers less server's response start (network, proxy, client) | - | 4.18 | 22.04 |
### Server phases: sqlite, direct, stats off (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 705.59 | 26.59 | 203.00 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 700.87 | 16.36 | 122.59 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 2.91 | 2.30 | 14.01 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 4.72 | 5.28 | 71.78 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 7.27 | 7.62 | 79.41 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.03 | 0.05 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | 697.90 | 14.15 | 118.62 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.06 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.05 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 697.52 | 13.84 | 118.13 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 1.20 | 1.01 | 1.80 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.05 | 0.05 | 0.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 696.11 | 12.14 | 116.71 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 652.40 | 9.20 | 72.11 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 38.18 | 2.72 | 43.85 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 5.34 | 0.25 | 1.87 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.19 | 0.14 | 0.20 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.25 | 0.23 | 0.39 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.15 | 0.15 | 0.23 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.36 | 0.31 | 0.53 |
| client to headers less server's response start (network, proxy, client) | - | 2.08 | 23.70 |
### Server phases: sqlite, direct, stats on (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 17.51 | 23.41 | 547.63 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 12.68 | 18.54 | 495.34 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 1.86 | 1.96 | 21.61 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 4.83 | 5.60 | 61.53 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 6.41 | 7.30 | 118.52 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.03 | 0.05 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | 10.76 | 16.27 | 492.70 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.04 | 0.03 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.04 | 0.04 | 0.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 10.37 | 15.93 | 492.37 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 0.96 | 1.00 | 1.47 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.05 | 0.05 | 0.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.01 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 9.20 | 14.52 | 491.18 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 6.04 | 9.02 | 106.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 2.74 | 3.70 | 86.68 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.19 | 0.25 | 5.34 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.23 | 0.25 | 0.32 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.22 | 0.23 | 0.38 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.14 | 0.17 | 0.25 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.28 | 0.30 | 0.45 |
| client to headers less server's response start (network, proxy, client) | - | 1.91 | 20.68 |
### Server phases: sqlite, direct, bench headers (ms)
Routes: engine:-. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 143.21 | 23.27 | 173.70 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 136.94 | 17.39 | 151.13 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 2.90 | 2.05 | 19.18 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 6.28 | 5.39 | 45.83 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 8.85 | 7.77 | 59.29 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.03 | 0.03 | 0.05 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | 133.98 | 15.78 | 127.58 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.04 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.04 | 0.04 | 0.08 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 133.61 | 15.35 | 127.03 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 1.02 | 0.99 | 2.38 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.05 | 0.05 | 0.09 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 132.35 | 13.90 | 110.47 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 98.87 | 8.10 | 84.52 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 32.87 | 3.41 | 33.81 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.45 | 0.24 | 5.39 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.16 | 0.14 | 0.21 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.25 | 0.25 | 0.32 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.16 | 0.16 | 0.25 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.32 | 0.32 | 0.50 |
| client to headers less server's response start (network, proxy, client) | - | 1.94 | 11.77 |
### Server phases: postgresql, vite, stats off (ms)
Routes: direct:smoke-pg. Warm: the 12 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 83.70 | 19.74 | 138.33 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 30.78 | 10.23 | 120.03 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 2.74 | 2.64 | 81.37 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 52.93 | 14.56 | 67.68 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 54.63 | 15.48 | 129.41 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.20 | 0.03 | 0.06 |
| &nbsp;&nbsp;request body read and JSON parse | 0.03 | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | 27.81 | 5.56 | 116.45 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.01 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 1.07 | 0.00 | 1.03 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.37 | 0.00 | 0.38 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.04 | 0.04 | 0.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 26.42 | 5.16 | 114.96 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 23.47 | 1.03 | 112.29 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.02 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 2.23 | 1.96 | 29.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 1.04 | 1.12 | 27.66 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 0.28 | 0.26 | 0.30 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.78 | 0.27 | 0.95 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.14 | 0.14 | 0.17 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.24 | 0.22 | 0.26 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.18 | 0.18 | 0.35 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 1.03 | 0.26 | 1.14 |
| client to headers less server's response start (network, proxy, client) | - | 5.38 | 32.90 |
### Server phases: postgresql, vite, stats on (ms)
Routes: direct:smoke-pg. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 105.33 | 12.12 | 140.91 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 65.11 | 5.42 | 44.30 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 56.45 | 2.16 | 24.71 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 40.22 | 5.26 | 87.10 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 95.72 | 7.76 | 122.30 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.04 | 0.03 | 0.04 |
| &nbsp;&nbsp;request body read and JSON parse | 0.04 | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | 8.59 | 2.86 | 18.43 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.04 | 0.04 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.04 | 0.04 | 0.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 8.21 | 2.49 | 18.10 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 1.50 | 0.85 | 1.46 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.02 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 6.48 | 1.45 | 17.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 5.52 | 0.67 | 12.60 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 0.28 | 0.25 | 0.34 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 0.44 | 0.26 | 1.52 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 0.24 | 0.23 | 0.39 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.24 | 0.20 | 0.30 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.22 | 0.16 | 0.25 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.95 | 0.12 | 0.90 |
| client to headers less server's response start (network, proxy, client) | - | 3.61 | 18.82 |
### Server phases: postgresql, direct, stats off (ms)
Routes: direct:smoke-pg. Warm: the 12 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | - | 15.11 | 113.59 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | - | 7.21 | 109.21 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | - | 2.10 | 13.64 |
| &nbsp;&nbsp;after response start (body send, after-body work) | - | 6.43 | 47.77 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | - | 9.88 | 49.46 |
| &nbsp;&nbsp;observe (adapter's look at the request) | - | 0.03 | 0.04 |
| &nbsp;&nbsp;request body read and JSON parse | - | 0.03 | 0.06 |
| &nbsp;&nbsp;route handler | - | 3.01 | 107.10 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | - | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | - | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | - | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | - | 2.71 | 106.80 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | - | 0.95 | 104.23 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | - | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | - | 1.27 | 19.66 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | - | 0.57 | 3.86 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | - | 0.24 | 0.41 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | - | 0.27 | 15.79 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | - | 0.13 | 0.52 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | - | 0.20 | 0.36 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | - | 0.14 | 0.23 |
| &nbsp;&nbsp;answer finish (after send) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | - | 0.25 | 0.71 |
| client to headers less server's response start (network, proxy, client) | - | 2.12 | 12.63 |
### Server phases: postgresql, direct, stats on (ms)
Routes: direct:smoke-pg. Warm: the 50 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | 64.99 | 10.50 | 51.39 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | 29.75 | 5.68 | 41.38 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | 14.31 | 2.02 | 27.18 |
| &nbsp;&nbsp;after response start (body send, after-body work) | 35.24 | 4.93 | 18.08 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | 49.42 | 7.16 | 34.06 |
| &nbsp;&nbsp;observe (adapter's look at the request) | 0.04 | 0.03 | 0.04 |
| &nbsp;&nbsp;request body read and JSON parse | 0.04 | 0.03 | 0.05 |
| &nbsp;&nbsp;route handler | 15.35 | 2.94 | 19.35 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | 0.01 | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | 0.05 | 0.03 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | 0.05 | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | 14.83 | 2.55 | 18.82 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | 1.15 | 0.80 | 1.21 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | 0.02 | 0.01 | 0.02 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | 13.39 | 1.43 | 13.29 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | 0.93 | 0.57 | 5.46 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | 0.35 | 0.23 | 0.35 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | 5.40 | 0.29 | 6.88 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | 6.71 | 0.23 | 0.30 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | 0.31 | 0.20 | 0.30 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | 0.23 | 0.14 | 0.23 |
| &nbsp;&nbsp;answer finish (after send) | 0.00 | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | 0.13 | 0.12 | 0.39 |
| client to headers less server's response start (network, proxy, client) | - | 1.74 | 17.20 |
### Server phases: postgresql, direct, bench headers (ms)
Routes: direct:smoke-pg. Warm: the 11 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | - | 16.79 | 89.30 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | - | 5.13 | 19.67 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | - | 2.12 | 17.02 |
| &nbsp;&nbsp;after response start (body send, after-body work) | - | 8.56 | 69.63 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | - | 13.07 | 86.33 |
| &nbsp;&nbsp;observe (adapter's look at the request) | - | 0.03 | 0.05 |
| &nbsp;&nbsp;request body read and JSON parse | - | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | - | 2.96 | 4.25 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | - | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | - | 0.04 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | - | 0.04 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | - | 2.62 | 3.90 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | - | 0.97 | 2.44 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | - | 0.02 | 0.04 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | - | 1.25 | 1.83 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | - | 0.61 | 1.24 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | - | 0.24 | 0.31 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | - | 0.23 | 0.51 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | - | 0.14 | 0.16 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | - | 0.20 | 0.25 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | - | 0.16 | 0.28 |
| &nbsp;&nbsp;answer finish (after send) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | - | 0.29 | 0.64 |
| client to headers less server's response start (network, proxy, client) | - | 2.85 | 10.29 |
### Server phases: sqlite, vite, stats off, 1 s apart (ms)
Routes: engine:-. Warm: the 20 warm requests Python answered.
| Phase | First | Warm p50 | Warm p95 |
|---|---|---|---|
| server total (first ASGI call to body end) | - | 11.12 | 35.32 |
| &nbsp;&nbsp;to response start (what the toolbar's headers wait for) | - | 8.18 | 32.81 |
| &nbsp;&nbsp;&nbsp;&nbsp;outside the route before headers (middleware) | - | 1.90 | 5.53 |
| &nbsp;&nbsp;after response start (body send, after-body work) | - | 2.87 | 5.00 |
| &nbsp;&nbsp;middleware and send (outside the route, to body end) | - | 4.42 | 13.16 |
| &nbsp;&nbsp;observe (adapter's look at the request) | - | 0.03 | 0.04 |
| &nbsp;&nbsp;request body read and JSON parse | - | 0.03 | 0.04 |
| &nbsp;&nbsp;route handler | - | 6.28 | 29.27 |
| &nbsp;&nbsp;&nbsp;&nbsp;role surface | - | 0.01 | 0.01 |
| &nbsp;&nbsp;&nbsp;&nbsp;APQ | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;plan cache lookup | - | 0.04 | 0.05 |
| &nbsp;&nbsp;&nbsp;&nbsp;parse and validate | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;compile (GraphQL to SQL) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;trace scope | - | 0.04 | 0.07 |
| &nbsp;&nbsp;&nbsp;&nbsp;query (handle_query) | - | 5.92 | 28.36 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;govern (governance, SQL, routing) | - | 1.03 | 1.83 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;engine statement (SQL for the engine) | - | 0.05 | 0.06 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;route held plan | - | 0.00 | 0.00 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;response cache: store, key, lookup | - | 0.02 | 0.03 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;land answer (execute, fetch, encode) | - | 4.64 | 19.74 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: open cursor | - | 3.43 | 14.86 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;execute: fetch batches | - | 0.88 | 2.22 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;encode (Rust field writer) | - | 0.19 | 0.53 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;landing itself (land less the three above) | - | 0.14 | 0.17 |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;audit (per field) | - | 0.24 | 0.42 |
| &nbsp;&nbsp;&nbsp;&nbsp;audit (request record enqueue) | - | 0.17 | 0.23 |
| &nbsp;&nbsp;answer finish (after send) | - | 0.00 | 0.00 |
| &nbsp;&nbsp;adapter keep (hand-off to Rust) | - | 0.35 | 0.48 |
| client to headers less server's response start (network, proxy, client) | - | 2.77 | 12.74 |
