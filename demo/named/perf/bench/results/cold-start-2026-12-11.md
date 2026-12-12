# Cold start: process start to the first answered GraphQL query (2026-12-11)

Requirement REQ-2403 (`08c20535b9`): cold start, from process start to the first answered query, is measured beside the compared GraphQL engines and gets its own target from this analysis. No product change. Internal analysis.

## Summary

Provisa takes 17.7 s from process start to its first answered query on a restart with one worker. With four workers the first answer comes at 18.8 s and the last worker is ready at 23.8 s. A first start against an empty control plane takes 26.4 s. Hasura answers 0.20 s after `docker start`, PostGraphile 0.47 s and Apollo + Prisma 1.58 s, so the competitors' median is 0.47 s.

Of Provisa's 17.7 s, 5.6 s goes to importing Python modules and 3.5 s to `create_app()`. The lifespan takes the other 8.2 s, and its largest single cost is seeding the built-in sources again on every launch (2.1 s). With four workers, three of them wait on the boot lock until the first finishes the once-per-launch work, and only then build their own state. That wait is the 5 s between the first answer and the last ready worker.

The first request after ready takes 194 to 262 ms here against 15 ms warm (the timed bench saw 275 to 345 ms against 5 to 9 ms). About 140 ms of it is lazy initialization the readiness warm-up never reaches, and 26 ms compiles that query's plan. Every worker pays the 140 ms again on its own first request.

The proposed REQ-2403 cold-start target is 10 s or less from process start to the first answer on a restart, every worker ready within 1 s of the first, and a first request after ready no more than 30 ms over warm p50. The ranked jobs below save about 7.5 s and 140 ms per worker.

## Setup

| | |
|---|---|
| Instance | test: compose project `provisa-coldstart-<pid>` on leased ports, the server's own control-plane database (`control_plane="own"`), the bench PostgreSQL in that project. local-dev not touched |
| Host | Apple M3 Pro, 12 cores, 18 GiB, macOS (Darwin 25.6); Docker 29.9.3, 12 CPUs and 7.7 GiB for the Docker VM |
| Commit | `08c20535b95ca43b1d441594e86e426b3302e038` (origin/main) |
| Data | TLC yellow-cab trips 2024-01 (2,964,624 rows) and the zones, loaded by `tlc.load` |
| Provisa | the timed bench's config (`competitor_volume.provisa_tlc_config` over `demo/named/perf/config.yaml`), DuckDB engine, direct path to PostgreSQL, started as `competitor_timing.py` starts it (`IsolatedServer`, uvicorn `main:app`, a new `PROVISA_LAUNCH_ID` each start). Python 3.12.0, the worktree's venv |
| Competitors | Hasura `v2.51.9`, PostGraphile 5.2.2, Apollo Server 5.5.4 + Prisma 7.10.1, the bench's images and compose services (`competitor_limits.compose_services`), no CPU pinning, 8 GiB memory limit each |
| Time | 14:01 to 15:01 US Eastern |

The host is not the bench VM: no CPU split, no freezing of the other products. Provisa's restart with four workers (23.4 to 24.0 s until every worker is ready) is close to what the bench VM recorded (24.5 to 26.9 s, `facts.provisa_start_s` of run 2), so these timings carry over to the VM.

## Method

The clock starts just before the server process is spawned. For Provisa that is the `subprocess.Popen` of uvicorn; for a competitor it is `docker start` of its stopped container, so the competitors' figures include Docker's own start overhead. A poller then sends the bench's `trips_1` query (1 row) every 5 ms on a new connection until an answer comes back with HTTP 200 and no GraphQL `errors`. Each competitor was started five times, Provisa restarted three times at each worker count, and Provisa started once against an empty control plane.

Every request here is timed from the send to the last byte over a new `httpx` connection. That adds about 10 ms on this host, which is why a warm request reads 13 to 15 ms for every product.

For the first-request split, Provisa restarted with one worker and received no query until `/health` answered. It then got `trips_1` twice, `zone_trips_1` (a shape not compiled yet) twice, `trips_100` once and `zone_trips_100` twice, over three restarts.

Attribution comes from four sources. `python -X importtime -c "import provisa.api.app"` gives the import tree, and two plain timers give the import and `create_app()` without instrumentation. The server logs its own `startup phase` lines. py-spy cannot attach to the hardened-runtime interpreter on macOS, even as root (`main.py`), so an in-process sampler thread recorded every thread's Python stack (`sys._current_frames()`) every 5 ms, from process start through the first request, over six restarts. Sampled restarts reached ready in 16.5 to 18.7 s, unsampled ones in 17.5 to 18.4 s.

## Process start to first answer

| Product | Start to first answer, s (median, range) | First answer, ms | Second answer, ms |
|---|---|---|---|
| Hasura | 0.20 (0.19 to 0.25) | 14.5 | 13.1 |
| PostGraphile | 0.47 (0.44 to 0.49) | 164 | 14.9 |
| Apollo + Prisma | 1.58 (1.46 to 1.62) | 104 | 15.0 |
| Provisa, 1 worker, restart | 17.75 (17.55 to 18.43) | 194 | 19.4 |
| Provisa, 4 workers, restart | 18.78 (18.64 to 18.90); every worker ready 23.82 (23.37 to 24.02) | 261 | 194 |
| Provisa, 1 worker, first start (empty control plane) | 26.43 (one start) | 215 | |

With four workers, the second request lands on another worker, which pays its own first-request cost (194 ms).

For the bench's "cold" figure, the first request once the product is up, the first `zone_trips_100` after the health check took Hasura 27 ms, PostGraphile 50 ms and Apollo + Prisma 55 ms. For Provisa it is the first-request split below.

## Where Provisa's 17.7 s go (restart, 1 worker)

Medians over six sampled restarts, in ms, with the range in brackets.

| Stage | ms | What |
|---|---|---|
| Interpreter, uvicorn, `import provisa.api.app` | 4,860 (4,292 to 5,222) | The import of `main.py`. Measured without the sampler: 4.83 s and 4.68 s |
| Imports outside that import | 745 (648 to 872) | Modules first imported later, before and during `create_app()` (`federation/trino_types.py`, `core/deployment_settings.py`, `api/data/action_exec.py`) |
| `create_app()` | 3,526 (3,260 to 3,885) | Measured without the sampler: 3.26 s and 3.67 s. About 1.9 s is modules imported inside it; 0.64 s builds the shared DuckDB engine, 0.57 s of which `executor/drivers/registry.py` spends importing every driver module to learn whether it is installed (`has_driver` through `resolve`); 0.6 s is `api/otel_setup.py:setup_otel` importing the OpenTelemetry instrumentations, pymongo and httpx2 although `OTEL_SDK_DISABLED=true` |
| Lifespan: `_seed_built_in_sources` | 2,146 (2,037 to 2,242) | The built-in sources seeded again on every launch: `_seed_meta_domain` 1.2 s, `_seed_meta_relationships` 0.65 s |
| Lifespan: the loop waits on other threads | 1,611 (1,488 to 1,785) | Mostly pyarrow importing pandas (1.2 to 2.0 s) the first time a DuckDB result becomes Arrow rows (`executor/drivers/duckdb_arrow.py:_plain`). It lands in whichever boot step reads DuckDB first: `init_hot_tables` (`count_table_rows`) in the sampled runs, `reconcile landed tables` in the unsampled ones (1.2 to 1.5 s in its phase line) |
| Lifespan: `_rebuild_schemas` | 1,202 (1,175 to 1,343) | The schema build; 0.32 s of it is `build_after_answer.run` (lineage, owners, the names table) |
| Lifespan: the boot's model-change commit | 671 (607 to 811) | `model_change.scope` exit: `env_repo.write_through` rewrites the environment files (`env_files.dump_reusing`, 0.4 s) on every boot |
| Lifespan: scheduler | 457 | `_start_scheduler` (0.36 s, mostly importing `scheduler/jobs.py`) and `register_org_triggers` (0.1 s) |
| Lifespan: protocol servers | 286 (225 to 316) | `_start_servers` (Flight, gRPC) |
| Lifespan: control planes | 280 (268 to 333) | `_init_control_planes` |
| Lifespan: config apply | 251 + 137 | `_apply_server_and_engine_config`, `store_raw` |
| Lifespan: reconcile, keys, kept sources | 243 + 161 + 107 | `reconcile_landed_tables`, `_resolve_pk_from_sources`, `kept_sources` |
| Everything under 40 ms a step | 844 | |

The server's own phase lines for the same restarts read `pg+schema+seed` 1.4 to 2.6 s, `load_config` 0.17 s, `reconcile landed tables` 0.2 to 1.5 s, `rebuild_schemas` 1.4 to 1.5 s, `hot_tables` 0.3 to 2.1 s, `prod-baseline` under 0.05 s.

### Imports

Under `-X importtime`, `provisa.api.app` takes 5.85 s of self time, 2.62 s of it in provisa modules. The largest are these.

| Module | Self, ms | Cumulative, ms | Cause |
|---|---|---|---|
| `provisa.transpiler.pg_zones` | 649 | 650 | `_readings()` samples every pinned zone's offsets two years ahead at import, for the `NAMES` SQL constant |
| `provisa.transpiler.polyfill` | 396 | 1,539 | `GRID` is built at import: every family module imported and every rule parsed (`grid.py:Grid.__init__`, `notation.py:_parsed`) |
| `provisa.pgcatalog_core.pg17_procs` | 102 | 102 | catalog constants |
| `provisa.api._meta_views` | 84 | 177 | |
| `sqlglot` (all) | 476 | | |
| `numpy` (all) | 368 | | |
| `sqlalchemy` (all) | 348 | | |

Through `endpoint_dev` and `transpiler.function_macros`, importing `provisa.api.data.endpoint` pulls in `polyfill` and `pg_zones`, 3.1 s cumulative.

### First start

The first start against an empty control plane took 26.4 s: 8.7 s more than a restart, in `pg+schema+seed` (3.0 s against 1.5 s), `load_config` (5.0 s against 0.18 s: the config applied for the first time) and `prod-baseline` (1.9 s against 0.05 s).

### Four workers

Under `PROVISA_WORKERS=4` the four processes import and run `create_app()` in parallel. The first to take the boot lock (`core/boot_lock.py`) does the once-per-launch work (about 5.4 s of phases); a new `PROVISA_LAUNCH_ID` makes every restart a new launch, so this runs on every restart. The other three block on the lock and log `lifespan begin` only after the first logs `once-per-launch applied`, then build their own state (`_load_and_build(apply=False)`, about 5 s). The first worker answers at 18.8 s; the last is ready at 23.8 s.

## The first request after ready

The timed bench's cold figure (275 to 345 ms at 1 to 1,000 rows, against 5 to 9 ms warm) is the first request after every worker reported ready. Here, with one worker, the first `trips_1` after `/health` took 262 ms (199 to 327). The table gives milliseconds.

| Request | Median (range) |
|---|---|
| `trips_1`, first | 262 (199 to 327) |
| `trips_1`, second | 15.0 (15.0 to 17.3) |
| `zone_trips_1`, first (new query shape) | 41.4 (39.1 to 100.9) |
| `zone_trips_1`, second | 15.4 (14.7 to 21.7) |
| `trips_100`, first | 17.8 (15.7 to 21.8) |
| `zone_trips_100`, first | 18.7 (18.3 to 20.3) |

Over three sampled restarts the request thread was busy 161 ms on average, and the sampler resolves about 7 ms. The first request splits as follows.

| Part | ms | What | Move into startup, before the worker reports ready? |
|---|---|---|---|
| (a) lazy imports | 74 | Modules first imported inside the request path: `api/data/materialization.py` (`api_source.fill_cache`), `quickbooks.pushdown`, `mv.load_window`, `api.data.federation`, `federation.query_residency`, and imports inside `entitlements.runtime.govern_for_request`, `audit.pipeline.begin_audit`, `pgwire/_pipeline.py:_plan_span_attrs` | Yes: run one data query through `_govern_and_route` in the readiness warm-up, or import these modules at boot |
| (a) names table | 32 | `compiler/names_table.py:context_names` builds the derived names on first use | Yes: build it with the schemas |
| (a) control-plane reads on first use | 32 | `core/trace_scope.py:load_snapshot` (16) and `federation/registry_view.py:registered_tables` through `query_residency.read_home_views` (16) | Yes: read them in the readiness warm-up |
| (b) compiling this query's plan | 26 | Measured: the first `zone_trips_1` (new shape, everything else warm) minus its second (41.4 - 15.4). The sampler shows 16 ms of compile, govern and route plus 5 ms of GraphQL parse and validate | No: it depends on the query. A later query of a compiled shape skips it (`trips_100` after `trips_1`: 17.8 ms) |
| (c) everything else | about 83 | 262 - 138 (a) - 26 (b) - 15 (a warm request). Not in Python stacks: the request thread pool starting a new thread for the request (`RequestThreadPool.acquire`, seen once on the main thread) with its own connection loop, and the first direct-path connection (inferred) | Partly: start a request thread and open the source pool in the warm-up (inferred) |

The readiness warm-up (`api/app_startup.py:_warmup_readiness`) runs `SELECT 1` on the engine and three admin GraphQL queries. It does not send a data query through the pipeline, so (a) is left to the first user. Each worker runs its own warm-up and keeps its own caches, so with four workers the first request on each one pays (a) again.

## Proposed target for REQ-2403 cold start

On the bench VM, with the bench config, the proposal is four numbers.

1. A restart of an unchanged deployment answers its first query in 10 s or less from process start (17.7 s here today, about 18 s on the VM).
2. With `PROVISA_WORKERS=N`, every worker is ready within 1 s of the first answer (5 s today).
3. The first request on each worker after it reports ready takes no more than 30 ms longer than warm p50 at 1 to 100 rows: lazy initialization in startup, only (b) left.
4. A first start against an empty control plane answers in 15 s or less (26.4 s today).

The jobs below save about 7.5 s of item 1 and remove the wait behind item 2. The competitors' 0.2 to 1.6 s is not in reach of a process that imports 5 s of Python before it serves. Below 10 s the next costs are the remaining imports (about 3.5 s) and `create_app()` (about 2 s).

## Fix jobs, ranked by expected saving

| # | Job | Files | Expected saving | Test (red before, green after) |
|---|---|---|---|---|
| 1 | Skip the once-per-launch work when the generation's inputs (schema, config, engine, built-in seed) are unchanged since the last completed launch. Today the launch id is part of the generation, so every restart redoes it. Needs a REQ-1900 amendment: it states that a restart re-applies the config | `core/boot_lock.py`, `api/app.py` (`_boot_generation`, `_boot`) | 3.2 s to first answer (seed 2.1, config apply 0.4, model-change commit 0.7); with N workers, every worker ready about 5 s sooner | A boot-lock unit test: a second launch with unchanged inputs finds the generation complete; a micro-benchmark of a restart's boot that fails above its budget |
| 2 | Seed the built-in sources only when their content changed (a fingerprint of the built-in seed stored with it), if job 1 is not taken | `api/startup_seed.py` (`_seed_built_in_sources`, `_seed_meta_domain`, `_seed_meta_relationships`) | 2.1 s | Unit: a second seed with the same built-ins issues no writes |
| 3 | Keep pandas out of the boot path: read the boot's small DuckDB results (hot-table row counts, landed-table reconcile) as Python rows, not through Arrow. pyarrow imports pandas on first conversion | `federation/replica_hot.py` / `count_table_rows`, `federation/runtime.py:reconcile_landed_tables`, `executor/drivers/duckdb_arrow.py` | 1.2 to 2.0 s to first answer; the import moves to the first query that reads DuckDB through Arrow, which the bench's direct-path reads do not | Unit: after boot, `pandas` is not in `sys.modules` |
| 4 | Stop computing at import: `pg_zones._readings()` on first use of `NAMES`, and the polyfill `GRID` built on first use; `endpoint_dev` imported where it is used, not by `endpoint` | `transpiler/pg_zones.py`, `transpiler/polyfill/__init__.py`, `api/data/endpoint.py` | 1.5 to 2.0 s of import (pg_zones 0.65, polyfill 1.1 to 1.5) | Unit: `import provisa.api.app` leaves `provisa.transpiler.pg_zones` and `provisa.transpiler.polyfill` out of `sys.modules`; an import-time budget test |
| 5 | Warm the data path before ready: the readiness warm-up sends one GraphQL data query through `_govern_and_route` for each worker, builds the names table with the schemas, and reads the trace-scope snapshot and the registry's home views | `api/app_startup.py:_warmup_readiness`, `compiler/names_table.py` | 140 ms on every worker's first request (part (a)); with the request thread and pool started too, up to about 220 ms (inferred) | Integration: the first request after ready is within 30 ms of the second at 1 row |
| 6 | Learn whether a driver is installed without importing it (`importlib.util.find_spec`) | `executor/drivers/registry.py` (`has_driver`, `_native`), `core/source_type_descriptor.py:resolve` | 0.57 s | Unit: building the DuckDB engine imports no driver module |
| 7 | With `OTEL_SDK_DISABLED=true`, import no OpenTelemetry instrumentation | `api/otel_setup.py:setup_otel` | 0.6 s where tracing is off (the bench and the test servers run with it off) | Unit: `create_app()` with the SDK disabled leaves `opentelemetry.instrumentation` out of `sys.modules` |
| 8 | Rewrite the environment files only when their content changed | `core/env_repo.py:write_through`, `core/env_files.py:dump_reusing` | 0.4 s (included in job 1 when job 1 is taken) | Unit: a boot with unchanged environments writes no file |
| 9 | Start the scheduler and its live-query engine after the worker reports ready | `api/app.py` (lifespan), `api/app_startup.py:_start_scheduler` | 0.45 s | Integration: triggers registered at boot still fire; time to ready drops |

Jobs 1, 3, 4, 5 and 6 to 9 add up to about 7.5 s from item 1 of the target, and job 1 removes the multi-worker wait. Job 2 is the smaller alternative to job 1's seed part.

## Raw data

The raw data stays on the machine that ran it, under `~/provisa-agent-logs/cold-start/`. It holds `run1/coldstart.json` (every competitor and Provisa start, the first-request split, the import and `create_app()` timings), `run1/importtime.txt`, `run1/serverlogs/` (each Provisa start's stderr with its phase lines), and `run2/`, `run3/` (`sample*.jsonl`, the sampled stacks of six restarts). The measurement and sampler scripts are not committed.
