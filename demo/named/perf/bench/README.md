# Perf benchmark

`run_benchmark.py` sends the query matrix in `queries.py` to a Provisa server that is already running. Each query goes over every transport that can express it. The script writes one JSON report per engine and prints a summary table. It never starts or stops Provisa.

## Cells

A cell is one query over one transport in one dialect. The table labels each cell `transport(dialect)`:

| Label | Wire | Request |
|---|---|---|
| `sql(sql)` | pgwire | SQL |
| `flight(sql)` | Arrow Flight (gRPC) | SQL in the ticket |
| `cypher(cypher)` | Bolt | Cypher |
| `http(cypher)` | HTTP, `POST /data/cypher` | Cypher |
| `graphql(graphql)` | HTTP, `POST /data/graphql` | GraphQL |
| `grpc(grpc)` | native gRPC service | typed per-table RPC |

`flight(sql)` carries SQL. The matrix sends no Cypher over Flight.

The matrix runs twice. The `nocache` pass asks for no response cache and measures every iteration. The `cache` pass opts each request into the cache and drops its first iteration before computing percentiles.

## Trial run on your machine

A trial checks that the benchmark code works. Every cell should answer, and row counts should agree across transports. The report should also parse. A trial's latencies come from a laptop and small data, so don't publish them.

```bash
~/.provisa-agent/heavy.sh .venv/bin/python demo/named/perf/bench/harness_trial.py \
    --engine duckdb --output-dir ~/bench_trial
```

Run it from the repository root. `harness_trial.py` brings up a compose project of its own (`provisa-benchtrial-<pid>`) with the four bench sources on leased loopback ports. It seeds them with 40,000 orders, the smallest data at which every query in the matrix returns rows. It then starts an isolated Provisa server on `demo/named/perf/config.yaml` and runs `run_benchmark.py --skip-saturation` against it. On exit it removes the server and runs `docker compose down -v`.

Repeat `--engine` to run several engines on one stack. `--engine pg` builds the perf Postgres image (`Dockerfile.postgres`) and federates through it. `--engine trino` adds a Trino coordinator, a Zaychik proxy built from `zaychik/` and a MinIO for the OTel store. Both engines run in containers on the host's network, so they need a Linux host with Docker and its compose plugin; on any other platform the trial refuses them. `--engine duckdb` runs anywhere.

`--optimistic` runs the optimistic ramp on all 11 transports in place of the matrix.

Results land in `<output-dir>/<engine>/<timestamp>.json`, with the server's log beside them as `<engine>-server.stderr`.

The trial fails an engine when any cell errored, even once, when two transports answered a query with different row counts, or when a transport was unavailable. `<output-dir>/trial-summary.json` lists each one, and the command exits 1. `run_benchmark.py` itself still exits 0 on failed cells, because a sweep goes on past them.

## Full run on the perf VM

On the VM, the data stack in `demo/named/perf/docker-compose.yml` is brought up and seeded at full scale first. Then run:

```bash
demo/named/perf/bench/orchestrate.sh duckdb pg trino
```

For each engine, `orchestrate.sh` starts Provisa with `start-ui-install.sh --demo perf`, runs `run_benchmark.py` and the Artillery ramps, then stops Provisa. Results land in `demo/named/perf/bench/results/<engine>/`. `METHODOLOGY.md` one directory up describes the three-device mechanics and what each number means.

The publishable run's design, what makes a result valid and its cost are in `METHODOLOGY.md` in this directory. `bench_units.py` holds its unit of work (one transport, one repetition), the order units run in, the check after each one and the run's ledger. A run names its VM and CPU platform in its report, and timings from two VMs are never compared.

## Mini benchmark on a Spot VM

`mini.sh` runs `harness_trial.py` on DuckDB, PostgreSQL and Trino on one small Spot VM, for two or more rounds at one commit, and deletes the VM afterwards (`mini-job.sh` is the VM's side). The committed baseline is `results/<engine>/baseline-<date>-<sha10>.json`, one file per engine. Compare a later report with it as `bench_sanity.py --report <new>.json --baseline results/<engine>/baseline-<date>-<sha10>.json`, or pass `--baseline` to `harness_trial.py`. The baseline's host facts name its VM: `bench_sanity.py` compares 2x moves only against a report from the same instance and CPU platform, and against any other it reports the within-run flags alone.

The 2026-11-23 baseline is round 2 of two at `282097af2d`, on an n2-standard-8 Spot VM in us-east1-b (Intel Cascade Lake, instance 1575686829500895913, since deleted). Each Spot VM is a new instance, so a later run's 2x check against it is refused; compare its figures by hand, on the same machine type and CPU platform.

## Competitor run: configurations, feature costs, governance

`timing.sh --ref SHA` times Provisa, Hasura, PostGraphile and Apollo on one Spot VM, once in each published configuration. `configurations.py` defines both:

| Configuration | Provisa | Hasura | PostGraphile, Apollo |
|---|---|---|---|
| `lean` | audit log off, OpenTelemetry off | its default logs | no query log, no OpenTelemetry |
| `observed` | audit log on, OpenTelemetry on | plus `query-log` | query log on, OpenTelemetry on |

Hasura v2 Community Edition has no OpenTelemetry export, so that part of its `observed` row is NA. Every result file and table names its configuration.

Every Hasura the bench starts runs the Community Edition image, tag `v2.51.9-ce`: the compose file, the setup-effort steps and the limits probe, which records the image of the container it reads. Runs up to and including 2026-12-18 used the non-CE `v2.51.9` image; their result files under `results/` name the image they ran and are left as recorded.

`timing.sh --ref SHA --stages features` runs `feature_cost.py`. It starts each product afresh with one feature on at a time and reports the added CPU and p50 per request over `lean`. It then compares a restricted role with the unrestricted one on the same setup, which gives the cost of governance. The restricted role sees card-paid trips and no fares. Provisa and Apollo return the fare as null. Hasura and PostGraphile refuse the column, so their requests leave it out for both roles.

`lean` runs twice, first and near the end. A cost no larger than the difference between those two runs is marked `~`. These figures come from the mixed workload and are internal.

## Nested reads against Hasura and PostGraphile

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages nested --product hasura --machine n2-standard-32
```

Every nested stage takes `--product hasura`, `--product postgraphile`, or both, to name the products Provisa is compared with. The stages `nested` and `nested-detail` are of Hasura alone, because their restricted role, flags, carried cases and breakdowns are read against Hasura.

This is the whole nested comparison in one command. It uses two Spot VMs, one after the other, and deletes each: the first makes the tables, the second takes the slower cases apart and varies the CPUs. `TABLES=DIR ... --stages nested-detail` runs the second half alone over fetched tables. `--stages 'nested nested-detail' --parts 'lean statements'` does both halves on one VM for the unrestricted caller, without the earlier run's cases. `--stages nested-scaling` makes only the table by CPUs. Add `--product-ref OTHER` to time the product of another commit with the same bench, for the figures before a change. `--parts sent` sends one draw of each form through Provisa alone and replays the statements PostgreSQL ran for it, unnamed and prepared. It records PostgreSQL's CPU per request for each of the three, plus the statements begun and ended and the plan of each. `results/nested-hasura/2026-12-21-sent/` holds its run on `two_lists`. With `--nested-args '--forms two_lists --sparse-zone'` the draw is a zone with few rows (see "Parents with few rows"). `results/nested-hasura/2026-12-24-sent-sparse/` holds that run, with 100 requests a measure. Each request through Provisa cost PostgreSQL 693 to 696 ms at all four sizes, because both lists read the whole trips table in `trip_id` order. Parsed at each run the statement cost the same at sizes 2, 100 and 1,000, and 1.4 ms at 10,000. Only there does PostgreSQL's plan for the values differ from the one it keeps. `results/nested-hasura/2026-12-28-sparse-key/` compares that statement with the one that counts a zone's trips before it picks a read. Both ran on one VM in alternating steps, `old` and `new` in the folder names. `facts.commit` names the bench's commit in both. `nested_reads.sha256` tells which statement a step had: the `old` steps ran `provisa/transpiler/nested_reads.py` of `fa664b3913`. For sparse zones PostgreSQL's CPU a prepared request fell from 587 to 709 ms down to 0.14 to 1.5 ms. For busy zones it rose by 0.03 ms at size 2, by 0.05 to 0.06 ms at 100 and by 1.2 ms (2%) at 10,000, and did not change measurably at 1,000.

`nested_forms.py` holds the eight forms and draws every request's values from the keys in the data. Every product gets the same sequence. PostGraphile is sent each form as a connection (`nodes`), with the filter of `postgraphile-plugin-connection-filter`. Its core `condition` argument tests equality only, and the forms ask for ranges. `nested_bench.py` compares the answers of sampled draws before it times anything, and afterwards the row count of every timed request. Provisa's workers report whether the compiled path, a plan kept in Python, or a compile answered each request.

| Command | What it gives |
|---|---|
| `nested_report.py RESULTS` | the tables, the cases where Provisa is slower first |
| `nested_slower.py RESULTS --earlier TIMING_DIR` | every slower case with its breakdown; exits 1 while one has none |

A breakdown (`nested_paths.py`) shares out a request's time to the steps from the socket to the database and back, each with its language. A Python step also needs a verdict in `PYTHON_STEPS`: what it can be compiled to, and which way is cheaper. Python that no row names counts as a missing breakdown.

### With and without an index on the child keys

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages nested-index --product postgraphile --machine n2-standard-32
```

This plays three rounds on one VM with an index on the columns each relationship reads its children by, the first with every statement's plan. `--stages nested-no-index` plays three rounds on a VM of its own without those indexes: `nested_index.py` drops them after the load and before any product starts, and tells none of them. `--rounds '2 3'` plays only those rounds. A VM lives four hours at most, so each of these stages is a VM of its own. PostGraphile leaves the order and the filter of a column that no index holds out of its schema. One such column, `pickup_datetime`, is held only by a dropped index. Its smart tag in `postgraphile.tags.json5` keeps the same schema on both databases, so the same requests are sent. The tag does not change the SQL PostGraphile writes. `--stages nested-index-wide` times one, twenty, one in a hundred and all of 200,000 parents with their 600,000 children and reads their plans, tries three pool sizes, and makes the table by CPUs three times. `--stages nested-no-index-wide` times the many parents without the indexes.

A request has 30 seconds. One that takes longer is a timeout, counted in its step. A percentile that falls among the timeouts is printed as over the limit. PostgreSQL is told to stop what was given up before the next step starts.

`nested_rounds.py --indexed DIR ... --no-index DIR ...` makes the tables: the median of the rounds with the lowest and highest beside it. For `two_lists_100` and `three_levels_100` it also sets each product's PostgreSQL CPU a request beside the statements it sent for one request, their time of one run and the shared buffers they found in memory and read, from the plans.

Beside each p50 and req/s figure is Provisa's difference from each other product with its 95% confidence interval and verdict (`margin.py`). The interval is a bootstrap over the rounds, each round's requests resampled within it. A difference is ahead or behind only when its interval excludes zero. It is a tie only when the interval includes zero and lies within 5% of the other product's figure. Anything else is undecided, as is any comparison of fewer than 3 rounds. A case counts as level or ahead when both its verdicts are ahead or tie.

### Parents with few rows

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages nested-few-rows --product hasura --machine n2-standard-32
```

The other nested runs draw a zone as often as it has trips, so nearly every zone drawn has thousands more trips than the request's limit. This stage plays the ordered forms, `zone_trips` and `two_lists`, at `LIMIT 10` and `LIMIT 50` with two draws: that one (`busy`), and zones with few rows (`few`).

The rule for a zone with few rows is a count of its trips: at least 1 and fewer than the request's limit, in every list the form reads. For `zone_trips` that is the trips begun in the zone. For `two_lists` it is those begun there and those ended there, each on its own. Every zone that meets the rule is as likely as another. At a limit of 1, which only `--parts sent` plays, the zones are those with no trips. The rule was fixed before the run, and each result file lists the zones it gave under `sparse_zones`. Zones with somewhat more trips than the limit are in neither draw.

`--sparse-zone` asks for this draw in any part that plays the run's own forms (`lean`, `restricted`, `audited`, `compile`, `statements`, `paths`, `plans`, `sent`). `--limits 10 50` sets the limit of each list. A cell is named by the rows of all its lists, so `two_lists_20` has a limit of 10 in each. Both products get the same tables, indexes, statistics, CPUs, connections and sequence of requests. Before each timing 48 drawn requests are compared row for row across the products, and afterwards the row count of every timed request that both products answered.

A round is a step for each draw, and the draw that goes first alternates. Each step loads PostgreSQL and starts both products anew, so neither draw runs on plans the other left. Every round also sends one request twice and logs the statements PostgreSQL ran for the second, which shows whether a product answered from a cache. The last two steps restart a product before each form and limit and time its first request, with its CPU and PostgreSQL's. PostgreSQL itself is not restarted there, so its buffers are warm. `nested_rounds.py --busy DIR ... --few DIR ...` makes the tables.

`results/nested-hasura/2026-12-28-few-rows/` holds the run of 2026-12-28 at `3d73ff7a39`, against Hasura v2.51.9-ce: four rounds of each draw on one VM, and `tables.md`. The figures here are medians of the rounds.

| Form, `LIMIT` | Clients | Few rows: p50 ms, Provisa / Hasura | Few rows: req/s | Few rows: PostgreSQL CPU ms | Busy: p50 ms, Provisa / Hasura | Busy: req/s | Busy: PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| `zone_trips`, 10 | 1 | 0.26 / 365 | 3,365 / 2.60 | 0.11 / 395 | 0.29 / 1.17 | 1,696 / 645 | 0.44 / 0.56 |
| `zone_trips`, 10 | 16 | 0.67 / 3,141 | 17,929 / 4.62 | 0.16 / 866 | 1.12 / 5.04 | 4,132 / 2,658 | 0.97 / 0.91 |
| `zone_trips`, 10 | 64 | 2.93 / 9,773 | 18,995 / 4.32 | 0.19 / 923 | 9.80 / 39.0 | 4,141 / 1,639 | 0.97 / 0.78 |
| `zone_trips`, 50 | 1 | 0.48 / 344 | 1,914 / 2.80 | 0.15 / 360 | 0.60 / 1.66 | 650 / 379 | 1.33 / 1.48 |
| `zone_trips`, 50 | 16 | 0.81 / 3,300 | 15,248 / 4.71 | 0.20 / 852 | 4.16 / 5.13 | 1,278 / 1,161 | 3.13 / 3.44 |
| `zone_trips`, 50 | 64 | 3.62 / 10,478 | 16,008 / 4.59 | 0.23 / 859 | 26.9 / 30.4 | 1,368 / 1,324 | 2.92 / 3.01 |
| `two_lists`, 10 | 1 | 0.48 / 684 | 1,880 / 1.60 | 0.16 / 630 | 0.46 / 1.57 | 1,012 / 449 | 0.80 / 0.97 |
| `two_lists`, 10 | 16 | 0.95 / 5,984 | 13,854 / 2.34 | 0.23 / 1,711 | 3.41 / 5.81 | 2,311 / 1,822 | 1.73 / 1.98 |
| `two_lists`, 10 | 64 | 4.53 / 19,267 | 13,299 / 1.75 | 0.29 / 1,895 | 18.7 / 50.7 | 2,284 / 1,240 | 1.75 / 1.71 |
| `two_lists`, 50 | 1 | 0.58 / 689 | 1,435 / 1.60 | 0.25 / 637 | 1.10 / 2.50 | 335 / 199 | 2.71 / 3.56 |
| `two_lists`, 50 | 16 | 1.30 / 3,679 | 10,477 / 2.35 | 0.34 / 1,701 | 8.05 / 9.70 | 690 / 593 | 5.80 / 6.74 |
| `two_lists`, 50 | 64 | 6.64 / 19,912 | 9,369 / 1.66 | 0.42 / 1,855 | 57.9 / 57.8 | 743 / 676 | 5.39 / 5.92 |

**Where the difference with few rows comes from.** It is PostgreSQL's plan for one zone's list. The planner does not know which zone is asked for, so it plans for an average one of about 15,000 trips. It walks the primary key in order until the limit is filled. A zone with fewer trips than the limit never fills it, so Hasura's statement reads all 2.96 million trips for each list. Provisa's statement first counts the zone's trips on the key's index and reads a small zone by that index.

**What the result does not cover.** Three limits apply:

- The table is skewed: 40 of its 260 zones hold 92% of the trips. Where every parent has few rows, the planner should expect few and have no reason to walk the table, so these figures should not be carried over to such a table. That was not measured.
- The database has an index on each child key, and none on that key followed by `trip_id`. Such an index would let either product read a zone's trips in order. It was not measured.
- Zones between the two draws were not measured, and they include Provisa's weak case. Its statement reads a zone by the key's index only up to 100 trips past the limit, and walks the table above that. The median zone has 266 trips. A local timing of the same statement took about 49 ms for a zone of 245 trips at `LIMIT 50`. At that limit, 117 zones have more than 150 trips and fewer than 6,000, the count at which that timing found the walk the faster read.

**Where Provisa is behind or undecided.** All of these are in the busy draw:

- Four of its 12 cases are undecided on p50 or req/s: `zone_trips` at 50 and `two_lists` at 50, each at 16 and 64 clients, though at 64 clients the req/s of `two_lists` at 50 is ahead.
- Hasura has the lower p95 in four cases. At 16 clients: 10.7 against 12.4 ms (`zone_trips`, 10), 21.3 against 24.9 (`two_lists`, 10) and 45.8 against 47.5 (`two_lists`, 50). At 64 clients: 61.3 against 75.1 (`two_lists`, 10).
- Hasura uses less PostgreSQL CPU a request in three cases: `zone_trips` at 10 with 16 and 64 clients, and `two_lists` at 10 with 64.

**With nothing cached.** Neither product answered from a cache: each sent its statement to PostgreSQL again for a request repeated with the same values. The first request after a restart also has no plan kept in the product. For busy zones Provisa took 98 to 152 ms and Hasura 4 to 6 ms. Nearly all of Provisa's time was its own CPU: it compiles the query then. For zones with few rows Provisa took 95 to 148 ms and Hasura 356 to 700 ms. Provisa's PostgreSQL CPU for that request was 2 to 4 ms in both draws. Hasura's was 1 to 3 ms for busy zones and 353 to 697 ms for few rows. PostgreSQL's buffers were warm.

**About the data.** The rule gave 27 zones for `zone_trips` at 10 and 41 at 50, and 3 for `two_lists` at 10 and 20 at 50. The 48 answers compared row for row reached 23, 25, 3 and 16 of them. Hasura answered 4 to 202 requests a step with few rows, and only those have their row counts compared with Provisa's. At 64 clients 1 to 24 of Hasura's requests a step passed the 30-second limit, in 15 of the 16 steps with few rows. The timed steps of `few-2` and `few-4` are complete, but the steps then ended with an error and their `plans` hold `zone_trips` alone: the log held a `DISCARD ALL`, which has no plan. Which product sent it was not established. The harness now leaves it out. With few rows Provisa's server CPU at 1 client was 0.6 to 2.7 ms a request against 0.2 to 0.4 at 16, and it kept two to four CPUs busy for one client. Each of these steps follows a warm-up over 64 connections, whose remaining work may be in the figure. It is not the cost of one request, and the cause is not established.

`nested_flags.py` reads the defaults in which the two products differ. It asks each product, as shipped, and Provisa again with the settings that should make them match.

## Provisa against the raw database

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages raw --machine n2-standard-32
```

`raw_bench.py` asks what Provisa adds over sending the same statement straight to PostgreSQL. It reads the first 1, 100 and 1,000 trips over HTTP GraphQL, uncached, at 1, 16 and 64 clients, as a role without rules and as `card_analyst`, whose row rule (card-paid trips) and mask (the fare as null) are in the SQL Provisa sends. For each read it takes from PostgreSQL's log the statements Provisa sent after its warm-up, and runs them with Provisa's values through pgbench in prepared mode, from the bench PostgreSQL's own image, on the harness's cores. pgbench reads every result whole. Both sides use one connection a client. Before timing, both sides' rows are checked against PostgreSQL's own rows for the role.

Each step reads the CPU of the client, Provisa and PostgreSQL over its window. At one client the difference between the two sides is the time Provisa adds. At more clients it includes queueing, and the tables label it that way. `raw_bench.py tables DIR/raw.json` prints the tables and the figures behind the two claims. Its tables give each p50 and req/s difference from the raw side with its interval and verdict, and it counts the verdicts.

### MySQL, SQL Server, Oracle and PostgreSQL as the engine

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages raw-sources --machine n2-standard-32
demo/named/perf/bench/timing.sh --ref SHA --stages raw-sources --targets 'pg-engine oracle' --machine n2-standard-32
```

`raw_sources.py` measures the same reads the same way on three direct sources and on PostgreSQL as the engine, with Provisa running on the PostgreSQL engine. Each target is a table of the first 100,000 trips. A source runs on PostgreSQL's cores, and only while it is measured. The engine's table is replicated to the engine and read there.

The raw side sends what the database logged while Provisa answered: MySQL's general log, SQL Server's Extended Events (`rpc_completed`, `sql_batch_completed`), Oracle's unified audit trail (each bind's type from `V$SQL_BIND_METADATA`), and the engine's PostgreSQL statement log. On the sources it runs through `source_client.py`, which uses the same driver Provisa uses for that source, one process a client, on the harness's cores. On the engine it runs through pgbench, in the protocol the engine was sent. Every statement the engine was sent for a request is sent again, the cursor's fetches and the pool's reset included, and the answer is the rows of every fetch. `--targets` runs only the targets named. `raw_sources.py tables DIR/TARGET/raw.json` prints a target's tables; it also reads the `raw.json.xz` a results page keeps. SQL Server's and Oracle's licences restrict publishing benchmark results, so their figures stay internal.

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages mixed --scale 1 --machine n2-standard-32
```

`mixed_analytic.py` times a 1-row read at 1, 16 and 64 clients, quiet and beside a fixed analytic load (4 clients looping over TPC-H joins of both sources), on `engine_bench.py`'s stack. The products are Provisa direct, Provisa federated (Trino), plain Trino over its HTTP protocol and plain PostgreSQL with postgres_fdw, with PostgreSQL itself as the floor. Each product carries the same load sent through itself. Each step reads every part's CPU from its cgroup, less what it used idle (quiet steps) or under the load alone (loaded steps). `mixed_analytic.py tables DIR/mixed-workload-sf1.json` prints the tables; it also reads the `.json.xz` a results page keeps.

### Routing: the source, Trino and Provisa on the same data

```bash
PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/routing_bench.py run --out ~/out/routing --scale 1
.venv/bin/python demo/named/perf/bench/routing_bench.py tables ~/out/routing/routing-sf1.json --chart chart.json
```

`routing_bench.py` asks what Provisa adds on each route a query takes. It reuses `engine_bench.py`'s stack with Trino as the only engine, and TPC-H split across two live PostgreSQL databases.

Each query goes to up to three places. The floor sends it straight to its source. The Trino side sends it straight to Trino, which reads the sources through the catalogs Provisa made. The Provisa side sends it to Provisa on the Trino engine over pgwire.

Single-source queries go straight to their source through Provisa, so Provisa's added time is Provisa less the source. Cross-source joins are federated, so it is Provisa less Trino. A third group joins a fact table in one source with nation and region in the other. It runs once with those two tables `hot: false` and once with them `hot: true`. With hot tables on, Provisa writes their rows into the query as literal values and sends it straight to the fact table's source. The floor for that case is the statement Provisa sends. Provisa's EXPLAIN shows that statement, and the floor runs it on the source.

Provisa's route for each query comes from `POST /data/explain`. The run checks it against the statements Trino and each source ran while Provisa answered. Every step also records the CPU each part used. Clients are processes with one connection each, at 1 and 8 clients over 3 rounds, and each client sends at least 3 timed requests however slow the query.

`routing_bench.py tables` also reads the `.json.xz` a results page keeps. The results are in `results/routing-2026-12-18.md` (all three groups) and `results/routing-direct-2026-12-19.md` (the single-source group with kept-plan serving on pgwire).

`load_sweep.py` asks how much load the direct path's added time holds to. It sends a point lookup to the source and to Provisa at fixed arrival rates a Provisa core, Provisa pinned to a known core count with one uvicorn worker a CPU, and reports the highest rate a core at which Provisa adds under 1 ms at the p50 and under 2 ms at the p95. The results are in `results/direct-load-sweep-2026-12-19.md`.

## Sanity and chaos

`bench_sanity.py` flags cells that moved 2x or more against the last run on the same VM, and relationships that went the wrong way within a run. `harness_trial.py` writes its report as `<engine>-sanity.json`. A flag needs an explanation and fails nothing by itself.

`harness_trial.py --engine duckdb --chaos` runs the kill-a-node check on two local nodes behind HAProxy (`chaos_check.py`). It needs a Linux host with Docker.

## Reading the report

Each entry in the report's `results` list is one cell in one pass. It has `query_id`, `transport`, `dialect` and `cache_pass`. A cell that answered carries `n`, `total_rows`, `qps`, `bytes_per_sec` and the `latency_ms_p50`, `latency_ms_p95` and `latency_ms_p99` percentiles. Percentiles use the nearest rank. A cell whose every iteration failed has `"status": "all_failed"`. Every cell carries `errors` and `first_error`, the text of its first failure.

Compare latency only for the same query across engines or transports. `bytes_per_sec` is comparable across queries.
