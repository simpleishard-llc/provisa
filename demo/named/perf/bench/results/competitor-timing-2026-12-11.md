# Competitor timing: latency and throughput over the TLC volume ladder (2026-12-11)

Requirement REQ-2396, claim 1 ("Provisa is faster"). Provisa, Hasura v2 Community Edition, PostGraphile v5 and Apollo Server + Prisma, all reading one bench PostgreSQL database loaded with the NYC TLC yellow-cab trips for 2024-01. Internal analysis.

## What the data says about claim 1

The data does not support "Provisa is faster" as a general statement. It supports a narrower one: with its response cache, Provisa answers large results faster than the other three products.

- Uncached, Provisa is the slowest of the four at 1 to 100 rows: 5 to 9 ms at p50 against 1 to 6 ms for the others. The fastest uncached product is PostGraphile or Hasura at 1 and 10 rows, and Hasura from 100 rows up.
- Uncached at 1,000 rows and above, Provisa is ahead of Apollo + Prisma everywhere, ahead of PostGraphile on `trips_10000`, `trips_100000` and `zone_trips_100000`, and behind Hasura at every size.
- Cached (`@cached`), Provisa is the fastest product at 1,000 rows and above: at 100,000 trips its p50 is 139 ms against Hasura's 400 ms uncached. At 100 rows and below the cached figure (4 to 5 ms) is still slower than Hasura and PostGraphile uncached. The other three products have no response cache in the editions tested, so their cached figure is NA.
- Throughput follows the same pattern. Uncached at 1 to 100 rows Provisa serves 320 to 480 requests a second at its best step, against 2,100 to 3,600 for Hasura. Cached at 1,000 rows and above it serves the most, except on `trips_1000`, where Hasura (789/s) is ahead of cached Provisa (545/s).
- Cold: Provisa's first request after a restart takes 275 to 1,182 ms, and a restart takes about 25 s until every worker is ready. Hasura's first request after its restart takes 3 to 572 ms (about its warm time); PostGraphile's 31 to 1,021 ms; Apollo + Prisma's 141 to 5,665 ms.

The four TLC query forms (point lookup, filtered list, nested one-to-many, aggregate) were not timed. They are on branch `feat/bench-orders-forms-tlc`, which has not landed, and has no Apollo spelling yet. Only the volume ladder (`trips_N`, the first N trips; `zone_trips_N`, the busiest zone with its first N trips) was timed.

## Setup

| | |
|---|---|
| Host | GCP Spot `n2-standard-16`, Intel Cascade Lake (`Intel(R) Xeon(R) CPU @ 2.80GHz`), 8 physical cores (16 hyperthreads), Ubuntu 24.04, cgroup v2 |
| Commit | `665529504b24ea2bdf4cbe7afe102a8ad5bc11fe` (branch `feat/bench-timed-vm`) |
| VM | `provisa-bench-timing-20261211-082949`, us-east1-b, 2026-12-11, timed 08:42 to 10:29 US Eastern; deleted at the end of the run |
| Data | TLC yellow-cab trips 2024-01, 2,964,624 rows; busiest zone 132 |
| PostgreSQL | 16.16, `shared_buffers` 2GB, `work_mem` 4MB, `max_connections` 200, no memory limit |
| Products | Hasura `v2.51.9`; PostGraphile 5.2.2 (Amber preset, pg-aggregates); Apollo Server 5.5.4 + Prisma 7.10.1; Provisa at the commit above, DuckDB engine, direct path to PostgreSQL, 4 worker processes |
| Memory | 16 GiB for each product, no swap (Docker `mem_limit`/`memswap_limit`; Provisa in a cgroup with `memory.max` 16 GiB, `memory.swap.max` 0) |

### The split

METHODOLOGY.md requires the products and PostgreSQL apart for a fair figure. This run split one host into whole physical cores that share nothing, set before anything was timed and read back from the kernel and Docker (`facts.json`, `placement`):

| Part | Logical CPUs | Physical cores |
|---|---|---|
| System (Docker, sshd) | 0, 8 | 1 |
| PostgreSQL | 1, 2, 9, 10 | 2 |
| Product under test | 3, 4, 11, 12 | 2 |
| Load generator | 5, 6, 7, 13, 14, 15 | 3 |

Every product had the same four logical CPUs (Docker `cpuset`; Provisa's cgroup `cpuset.cpus`, every Provisa process checked). While one product was measured, the other three were frozen (`cgroup.freeze`), so each ran alone on those CPUs. Separate hosts were not used; the host's memory bus, caches above L2 and network stack stay shared.

Provisa ran as its load-test deployment runs it (`start-ui-install.sh` with `PROVISA_WORKERS`): one worker process a product CPU, 4, each on its own `SO_REUSEPORT` socket (REQ-1900). PostGraphile and Apollo + Prisma ran as one Node process each, their default. Hasura used its default runtime settings.

### Method

- Same-rows gate first (`gate.txt`): every form at every size returned the same rows on all four products, and exactly N of them. Nothing was timed before it passed.
- Warm latency: each form alone on one connection, 2 requests discarded, then 200 (1 and 10 rows), 100, 50, 20 or 10 (100,000 rows) requests; nearest-rank p50/p95/p99, timed from the send to the last byte.
- Throughput: 1, 4, 16 and 64 concurrent connections, each sending one request after another, 2 s discarded then an 8 s window; only answers finished inside the window count. Each answer is checked for a 200 status, no GraphQL `errors` and the byte length the gate saw. No step had an error, no product failed a step, and no step was client-limited (load generator at or above 90% of its CPUs).
- Cold latency: the product restarted (Docker restart and its health check; Provisa's server restarted and every worker ready), then one request on a new connection; 3 restarts a form. PostgreSQL stayed up and warm. Cold is measured uncached only: the first request after a restart fills the cache.

## Warm latency, p50 / p99 (ms)

| Form | Rows | Provisa | Provisa cached | Hasura | PostGraphile | Apollo + Prisma |
|---|---|---|---|---|---|---|
| trips_1 | 1 | 5.1 / 9.6 | 4.0 / 7.9 | 1.1 / 1.4 | 1.4 / 2.6 | 1.6 / 3.1 |
| zone_trips_1 | 1 | 7.0 / 11.3 | 4.4 / 9.8 | 1.3 / 1.9 | 1.1 / 2.3 | 1.4 / 2.0 |
| trips_10 | 10 | 5.6 / 9.8 | 4.4 / 7.8 | 1.2 / 1.6 | 1.0 / 2.0 | 1.3 / 2.2 |
| zone_trips_10 | 10 | 6.9 / 11.8 | 4.5 / 9.9 | 1.4 / 1.9 | 1.2 / 2.5 | 1.8 / 2.8 |
| trips_100 | 100 | 6.3 / 10.3 | 4.1 / 8.7 | 1.6 / 2.1 | 1.7 / 3.0 | 3.4 / 4.8 |
| zone_trips_100 | 100 | 8.5 / 11.9 | 5.0 / 10.9 | 2.1 / 2.9 | 2.3 / 5.4 | 5.8 / 7.4 |
| trips_1000 | 1,000 | 12.2 / 15.8 | 4.9 / 8.9 | 5.4 / 5.7 | 8.0 / 10.5 | 25.4 / 48.0 |
| zone_trips_1000 | 1,000 | 18.4 / 21.3 | 5.2 / 10.3 | 9.6 / 10.1 | 11.4 / 18.1 | 46.8 / 49.4 |
| trips_10000 | 10,000 | 69.3 / 82.5 | 16.5 / 19.5 | 42.2 / 43.0 | 72.7 / 101.1 | 250.9 / 280.6 |
| zone_trips_10000 | 10,000 | 175.0 / 189.9 | 17.7 / 22.3 | 146.3 / 147.2 | 163.4 / 166.6 | 1,859.5 / 1,871.9 |
| trips_100000 | 100,000 | 649.9 / 690.1 | 139.0 / 141.3 | 399.6 / 414.8 | 752.3 / 795.9 | 2,624.8 / 2,853.2 |
| zone_trips_100000 | 100,000 | 823.4 / 864.1 | 162.4 / 166.5 | 541.8 / 544.2 | 863.7 / 890.9 | 4,923.6 / 5,050.8 |

## Throughput, best step (requests a second, and the concurrency it was reached at)

| Form | Rows | Provisa | Provisa cached | Hasura | PostGraphile | Apollo + Prisma |
|---|---|---|---|---|---|---|
| trips_1 | 1 | 478.2 (c64) | 655.9 (c16) | 3,557.2 (c16) | 2,949.1 (c16) | 2,465.0 (c16) |
| zone_trips_1 | 1 | 363.0 (c64) | 530.2 (c16) | 2,338.5 (c4) | 2,360.6 (c16) | 2,207.6 (c16) |
| trips_10 | 10 | 473.6 (c64) | 659.2 (c16) | 3,380.5 (c16) | 2,335.5 (c64) | 1,530.2 (c4) |
| zone_trips_10 | 10 | 357.1 (c64) | 523.6 (c64) | 2,145.2 (c4) | 2,008.8 (c16) | 1,461.9 (c16) |
| trips_100 | 100 | 398.0 (c64) | 659.1 (c16) | 3,356.2 (c16) | 947.1 (c16) | 349.0 (c4) |
| zone_trips_100 | 100 | 320.5 (c64) | 541.5 (c64) | 2,234.1 (c16) | 963.9 (c16) | 348.8 (c16) |
| trips_1000 | 1,000 | 185.0 (c64) | 545.2 (c64) | 789.0 (c64) | 136.4 (c4) | 38.0 (c1) |
| zone_trips_1000 | 1,000 | 155.8 (c64) | 475.1 (c64) | 310.5 (c64) | 143.8 (c64) | 41.1 (c64) |
| trips_10000 | 10,000 | 31.1 (c64) | 125.9 (c64) | 83.4 (c64) | 14.2 (c64) | 4.2 (c16) |
| zone_trips_10000 | 10,000 | 20.4 (c64) | 110.6 (c4) | 18.5 (c64) | 18.0 (c64) | 1.0 (c4) |
| trips_100000 | 100,000 | 3.2 (c4) | 15.1 (c64) | 8.4 (c16) | 1.5 (c4) | 0.4 (c1) |
| zone_trips_100000 | 100,000 | 3.1 (c4) | 13.8 (c16) | 5.5 (c16) | 1.5 (c4) | 0.2 (c1) |

## Cold latency, p50 / max over 3 restarts (ms)

| Form | Rows | Provisa | Hasura | PostGraphile | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 1 | 274.6 / 356.9 | 3.3 / 6.8 | 31.3 / 35.4 | 143.0 / 144.3 |
| zone_trips_1 | 1 | 338.0 / 348.9 | 3.8 / 3.8 | 38.1 / 38.3 | 160.2 / 163.7 |
| trips_10 | 10 | 304.6 / 307.1 | 3.4 / 4.0 | 32.5 / 33.1 | 141.0 / 141.2 |
| zone_trips_10 | 10 | 341.0 / 347.4 | 3.8 / 4.0 | 41.3 / 44.9 | 161.7 / 163.2 |
| trips_100 | 100 | 300.6 / 309.8 | 3.8 / 14.1 | 35.5 / 44.8 | 149.1 / 160.0 |
| zone_trips_100 | 100 | 322.1 / 327.2 | 4.8 / 5.2 | 42.1 / 44.1 | 168.5 / 168.9 |
| trips_1000 | 1,000 | 274.9 / 275.4 | 7.5 / 7.6 | 61.0 / 63.3 | 249.3 / 252.9 |
| zone_trips_1000 | 1,000 | 345.4 / 347.5 | 11.2 / 11.6 | 69.0 / 70.5 | 273.7 / 285.4 |
| trips_10000 | 10,000 | 335.2 / 359.6 | 43.3 / 43.5 | 152.2 / 153.3 | 525.7 / 539.9 |
| zone_trips_10000 | 10,000 | 514.5 / 525.5 | 160.5 / 168.2 | 255.5 / 259.7 | 2,241.2 / 2,289.2 |
| trips_100000 | 100,000 | 965.0 / 991.9 | 410.2 / 416.2 | 863.4 / 866.2 | 2,788.1 / 2,872.9 |
| zone_trips_100000 | 100,000 | 1,182.2 / 1,234.2 | 572.1 / 574.8 | 1,021.1 / 1,024.7 | 5,665.3 / 5,710.1 |

## Provisa with one process (run 1)

Run 1 (VM `provisa-bench-timing-20261211-081013`, commit `8a497712daf65ceef0f237df40e57ea4a58fca61`, same machine type, split and data) served Provisa as one process. Its throughput did not rise with concurrency: `trips_1` uncached peaked at 186 requests a second, against 478 with 4 workers in run 2. Its warm latency at concurrency 1 was within 10% of run 2's. Figures from the two VMs are not compared beyond this. Raw data: `competitor-timing/2026-12-11/run1/`.

## Raw data

`competitor-timing/2026-12-11/run2/` (published run) and `run1/`: `timing.json` (every figure), `facts.json` (host, placement, limits, images, PostgreSQL settings, Provisa start times), `gate.txt`, `progress.jsonl` (each step as it finished), `load.json`, `host.txt`, `docker-compose.timing.yml`, `cpu-platform.txt`. `competitor_timing.py tables <timing.json>` prints every row; the full tables of run 2 follow.

## Reproducing

```bash
demo/named/perf/bench/timing.sh --ref <pushed sha> [--machine n2-standard-16] [--mem-limit 16g] [--months '2024-01']
```

`timing.sh` creates a Spot VM through `spot-bench.sh`, runs `timing-job.sh` on it (setup, a smoke run of the whole path at 1 and 10 rows, the timed run), fetches each finished step and deletes the VM.

## Every row, run 2

| Form | Rows | Product | Mode | Warm p50 | Warm p95 | Warm p99 | Warm n | Cold p50 | Cold max | Cold n |
|---|---|---|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 5.1 | 8.0 | 9.6 | 200 | 274.6 | 356.9 | 3 |
| trips_1 | 1 | Provisa | cached | 4.0 | 7.2 | 7.9 | 200 | NA | NA | - |
| zone_trips_1 | 1 | Provisa | uncached | 7.0 | 10.1 | 11.3 | 200 | 338.0 | 348.9 | 3 |
| zone_trips_1 | 1 | Provisa | cached | 4.4 | 8.9 | 9.8 | 200 | NA | NA | - |
| trips_10 | 10 | Provisa | uncached | 5.6 | 8.2 | 9.8 | 200 | 304.6 | 307.1 | 3 |
| trips_10 | 10 | Provisa | cached | 4.4 | 6.9 | 7.8 | 200 | NA | NA | - |
| zone_trips_10 | 10 | Provisa | uncached | 6.9 | 10.0 | 11.8 | 200 | 341.0 | 347.4 | 3 |
| zone_trips_10 | 10 | Provisa | cached | 4.5 | 8.4 | 9.9 | 200 | NA | NA | - |
| trips_100 | 100 | Provisa | uncached | 6.3 | 8.7 | 10.3 | 100 | 300.6 | 309.8 | 3 |
| trips_100 | 100 | Provisa | cached | 4.1 | 7.0 | 8.7 | 100 | NA | NA | - |
| zone_trips_100 | 100 | Provisa | uncached | 8.5 | 11.3 | 11.9 | 100 | 322.1 | 327.2 | 3 |
| zone_trips_100 | 100 | Provisa | cached | 5.0 | 9.2 | 10.9 | 100 | NA | NA | - |
| trips_1000 | 1,000 | Provisa | uncached | 12.2 | 13.9 | 15.8 | 50 | 274.9 | 275.4 | 3 |
| trips_1000 | 1,000 | Provisa | cached | 4.9 | 7.1 | 8.9 | 50 | NA | NA | - |
| zone_trips_1000 | 1,000 | Provisa | uncached | 18.4 | 20.7 | 21.3 | 50 | 345.4 | 347.5 | 3 |
| zone_trips_1000 | 1,000 | Provisa | cached | 5.2 | 9.1 | 10.3 | 50 | NA | NA | - |
| trips_10000 | 10,000 | Provisa | uncached | 69.3 | 77.8 | 82.5 | 20 | 335.2 | 359.6 | 3 |
| trips_10000 | 10,000 | Provisa | cached | 16.5 | 19.3 | 19.5 | 20 | NA | NA | - |
| zone_trips_10000 | 10,000 | Provisa | uncached | 175.0 | 180.2 | 189.9 | 20 | 514.5 | 525.5 | 3 |
| zone_trips_10000 | 10,000 | Provisa | cached | 17.7 | 21.4 | 22.3 | 20 | NA | NA | - |
| trips_100000 | 100,000 | Provisa | uncached | 649.9 | 690.1 | 690.1 | 10 | 965.0 | 991.9 | 3 |
| trips_100000 | 100,000 | Provisa | cached | 139.0 | 141.3 | 141.3 | 10 | NA | NA | - |
| zone_trips_100000 | 100,000 | Provisa | uncached | 823.4 | 864.1 | 864.1 | 10 | 1,182.2 | 1,234.2 | 3 |
| zone_trips_100000 | 100,000 | Provisa | cached | 162.4 | 166.5 | 166.5 | 10 | NA | NA | - |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.1 | 1.3 | 1.4 | 200 | 3.3 | 6.8 | 3 |
| trips_1 | 1 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.3 | 1.5 | 1.9 | 200 | 3.8 | 3.8 | 3 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.2 | 1.5 | 1.6 | 200 | 3.4 | 4.0 | 3 |
| trips_10 | 10 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.4 | 1.7 | 1.9 | 200 | 3.8 | 4.0 | 3 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1.6 | 1.9 | 2.1 | 100 | 3.8 | 14.1 | 3 |
| trips_100 | 100 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 2.1 | 2.5 | 2.9 | 100 | 4.8 | 5.2 | 3 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 5.4 | 5.7 | 5.7 | 50 | 7.5 | 7.6 | 3 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 9.6 | 10.0 | 10.1 | 50 | 11.2 | 11.6 | 3 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 42.2 | 43.0 | 43.0 | 20 | 43.3 | 43.5 | 3 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 146.3 | 146.9 | 147.2 | 20 | 160.5 | 168.2 | 3 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 399.6 | 414.8 | 414.8 | 10 | 410.2 | 416.2 | 3 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 541.8 | 544.2 | 544.2 | 10 | 572.1 | 574.8 | 3 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |
| trips_1 | 1 | PostGraphile v5 | uncached | 1.4 | 2.0 | 2.6 | 200 | 31.3 | 35.4 | 3 |
| trips_1 | 1 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1.1 | 1.5 | 2.3 | 200 | 38.1 | 38.3 | 3 |
| zone_trips_1 | 1 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| trips_10 | 10 | PostGraphile v5 | uncached | 1.0 | 1.2 | 2.0 | 200 | 32.5 | 33.1 | 3 |
| trips_10 | 10 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1.2 | 1.4 | 2.5 | 200 | 41.3 | 44.9 | 3 |
| zone_trips_10 | 10 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| trips_100 | 100 | PostGraphile v5 | uncached | 1.7 | 2.1 | 3.0 | 100 | 35.5 | 44.8 | 3 |
| trips_100 | 100 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 2.3 | 2.9 | 5.4 | 100 | 42.1 | 44.1 | 3 |
| zone_trips_100 | 100 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 8.0 | 9.0 | 10.5 | 50 | 61.0 | 63.3 | 3 |
| trips_1000 | 1,000 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 11.4 | 13.8 | 18.1 | 50 | 69.0 | 70.5 | 3 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 72.7 | 98.7 | 101.1 | 20 | 152.2 | 153.3 | 3 |
| trips_10000 | 10,000 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 163.4 | 166.2 | 166.6 | 20 | 255.5 | 259.7 | 3 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 752.3 | 795.9 | 795.9 | 10 | 863.4 | 866.2 | 3 |
| trips_100000 | 100,000 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 863.7 | 890.9 | 890.9 | 10 | 1,021.1 | 1,024.7 | 3 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | cached | NA | NA | NA | - | NA | NA | - |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 1.6 | 2.3 | 3.1 | 200 | 143.0 | 144.3 | 3 |
| trips_1 | 1 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1.4 | 1.7 | 2.0 | 200 | 160.2 | 163.7 | 3 |
| zone_trips_1 | 1 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 1.3 | 1.6 | 2.2 | 200 | 141.0 | 141.2 | 3 |
| trips_10 | 10 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1.8 | 2.1 | 2.8 | 200 | 161.7 | 163.2 | 3 |
| zone_trips_10 | 10 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 3.4 | 4.6 | 4.8 | 100 | 149.1 | 160.0 | 3 |
| trips_100 | 100 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 5.8 | 6.9 | 7.4 | 100 | 168.5 | 168.9 | 3 |
| zone_trips_100 | 100 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 25.4 | 30.5 | 48.0 | 50 | 249.3 | 252.9 | 3 |
| trips_1000 | 1,000 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 46.8 | 49.0 | 49.4 | 50 | 273.7 | 285.4 | 3 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 250.9 | 279.7 | 280.6 | 20 | 525.7 | 539.9 | 3 |
| trips_10000 | 10,000 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1,859.5 | 1,867.3 | 1,871.9 | 20 | 2,241.2 | 2,289.2 | 3 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 2,624.8 | 2,853.2 | 2,853.2 | 10 | 2,788.1 | 2,872.9 | 3 |
| trips_100000 | 100,000 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4,923.6 | 5,050.8 | 5,050.8 | 10 | 5,665.3 | 5,710.1 | 3 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | cached | NA | NA | NA | - | NA | NA | - |

| Form | Rows | Product | Mode | Concurrency | Requests/s | p50 | p99 | Errors | Client-limited |
|---|---|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 1 | 177.5 | 5.3 | 9.5 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 4 | 365.4 | 8.8 | 26.7 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 16 | 459.4 | 30.3 | 82.5 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 64 | 478.2 | 118.6 | 386.7 | 0 | no |
| trips_1 | 1 | Provisa | cached | 1 | 235.2 | 3.9 | 8.4 | 0 | no |
| trips_1 | 1 | Provisa | cached | 4 | 500.9 | 6.3 | 20.2 | 0 | no |
| trips_1 | 1 | Provisa | cached | 16 | 655.9 | 22.4 | 56.8 | 0 | no |
| trips_1 | 1 | Provisa | cached | 64 | 643.5 | 96.4 | 185.7 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 1 | 135.8 | 7.0 | 11.9 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 247.2 | 15.4 | 31.0 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 355.6 | 35.6 | 129.4 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 363.0 | 173.5 | 423.4 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 1 | 198.8 | 4.6 | 10.3 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 4 | 429.8 | 7.2 | 26.5 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 16 | 530.2 | 18.8 | 96.4 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 64 | 527.4 | 123.0 | 173.7 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 1 | 167.4 | 5.7 | 9.7 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 4 | 355.4 | 9.0 | 26.3 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 16 | 469.2 | 32.4 | 87.3 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 64 | 473.6 | 130.5 | 365.5 | 0 | no |
| trips_10 | 10 | Provisa | cached | 1 | 221.2 | 4.2 | 8.4 | 0 | no |
| trips_10 | 10 | Provisa | cached | 4 | 488.0 | 6.5 | 21.8 | 0 | no |
| trips_10 | 10 | Provisa | cached | 16 | 659.2 | 22.6 | 53.3 | 0 | no |
| trips_10 | 10 | Provisa | cached | 64 | 631.6 | 97.1 | 249.2 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 135.1 | 7.0 | 12.0 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 210.9 | 16.4 | 50.4 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 346.8 | 39.5 | 117.6 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 357.1 | 175.7 | 448.6 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 1 | 196.2 | 4.6 | 10.4 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 4 | 317.5 | 11.8 | 28.6 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 16 | 522.0 | 27.2 | 78.2 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 64 | 523.6 | 127.7 | 185.1 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 1 | 148.1 | 6.4 | 10.4 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 4 | 328.0 | 10.0 | 27.8 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 16 | 382.4 | 37.8 | 98.7 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 64 | 398.0 | 163.4 | 437.4 | 0 | no |
| trips_100 | 100 | Provisa | cached | 1 | 222.2 | 4.1 | 8.6 | 0 | no |
| trips_100 | 100 | Provisa | cached | 4 | 572.1 | 6.3 | 14.7 | 0 | no |
| trips_100 | 100 | Provisa | cached | 16 | 659.1 | 22.4 | 53.7 | 0 | no |
| trips_100 | 100 | Provisa | cached | 64 | 626.9 | 93.2 | 194.5 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 110.8 | 8.6 | 13.1 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 297.1 | 12.7 | 20.8 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 263.2 | 54.7 | 155.8 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 320.5 | 205.1 | 455.9 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 1 | 189.8 | 4.8 | 10.4 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 4 | 324.5 | 11.5 | 28.3 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 16 | 527.9 | 23.9 | 81.9 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 64 | 541.5 | 117.8 | 168.4 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 1 | 79.5 | 12.3 | 15.5 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 4 | 163.1 | 21.1 | 47.7 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 16 | 170.8 | 90.7 | 243.8 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 64 | 185.0 | 312.9 | 696.6 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 1 | 192.6 | 4.9 | 8.6 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 4 | 422.5 | 7.8 | 22.0 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 16 | 538.6 | 28.3 | 62.0 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 64 | 545.2 | 111.0 | 178.9 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 53.4 | 18.4 | 25.3 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 133.2 | 27.4 | 50.4 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 155.5 | 87.7 | 230.2 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 155.8 | 400.2 | 700.2 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 1 | 167.1 | 5.5 | 10.9 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 4 | 368.8 | 8.9 | 28.3 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 16 | 470.5 | 32.4 | 71.3 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 64 | 475.1 | 133.1 | 187.6 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 1 | 13.5 | 72.8 | 87.7 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 4 | 27.4 | 142.8 | 209.4 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 16 | 30.8 | 497.4 | 1,068.8 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 64 | 31.1 | 2,071.5 | 3,077.2 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 1 | 52.2 | 18.6 | 23.1 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 4 | 122.8 | 32.1 | 43.1 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 16 | 123.6 | 108.6 | 266.1 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 64 | 125.9 | 500.7 | 673.9 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 5.8 | 175.5 | 206.3 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 15.5 | 252.1 | 351.0 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 19.6 | 801.2 | 1,364.3 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 20.4 | 3,080.2 | 4,063.3 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 1 | 50.9 | 18.3 | 33.1 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 4 | 110.6 | 35.3 | 49.8 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 16 | 108.8 | 125.7 | 330.2 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 64 | 107.4 | 589.3 | 779.1 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 1 | 1.5 | 651.0 | 708.2 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 4 | 3.2 | 1,188.3 | 1,405.4 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 16 | 2.6 | 5,199.3 | 8,212.1 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 64 | 3.2 | 5,627.3 | 9,710.6 | 0 | no |
| trips_100000 | 100,000 | Provisa | cached | 1 | 6.8 | 147.6 | 2,154.7 | 0 | no |
| trips_100000 | 100,000 | Provisa | cached | 4 | 13.0 | 262.1 | 4,369.7 | 0 | no |
| trips_100000 | 100,000 | Provisa | cached | 16 | 14.8 | 1,014.6 | 1,568.5 | 0 | no |
| trips_100000 | 100,000 | Provisa | cached | 64 | 15.1 | 3,351.5 | 6,617.4 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 1.1 | 845.7 | 958.0 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 3.1 | 1,348.7 | 2,194.4 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 3.0 | 3,961.2 | 9,560.2 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 2.6 | 7,016.7 | 9,342.1 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 1 | 5.5 | 166.4 | 2,735.9 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 4 | 10.9 | 296.8 | 5,150.5 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 16 | 13.8 | 1,116.8 | 1,864.0 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 64 | 13.5 | 4,433.5 | 6,397.7 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 932.6 | 1.0 | 1.4 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,922.5 | 1.3 | 2.0 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 3,557.2 | 4.8 | 7.3 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 2,661.0 | 23.5 | 30.9 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 790.5 | 1.2 | 1.6 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,338.5 | 1.6 | 2.7 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,196.8 | 7.3 | 9.4 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 2,093.6 | 29.9 | 38.0 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 837.2 | 1.2 | 1.5 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,701.4 | 1.4 | 2.2 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 3,380.5 | 4.9 | 7.7 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 2,525.8 | 24.8 | 32.5 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 689.1 | 1.4 | 1.8 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,145.2 | 1.8 | 2.7 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 2,100.1 | 7.7 | 9.9 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,965.8 | 31.9 | 39.7 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 658.8 | 1.5 | 1.8 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 2,140.0 | 1.8 | 2.6 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 3,356.2 | 4.6 | 8.2 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 2,174.6 | 28.8 | 36.8 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 453.9 | 2.2 | 2.6 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,417.5 | 2.8 | 3.9 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,234.1 | 6.6 | 15.0 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,677.2 | 37.5 | 47.0 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 181.4 | 5.5 | 6.1 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 545.0 | 7.3 | 9.8 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 786.6 | 20.2 | 34.2 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 789.0 | 79.5 | 135.3 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 103.1 | 9.6 | 10.7 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 289.1 | 13.8 | 18.3 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 308.9 | 52.3 | 75.0 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 310.5 | 210.4 | 390.4 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 23.6 | 42.0 | 44.0 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 68.5 | 57.9 | 76.6 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 82.0 | 195.8 | 273.3 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 83.4 | 765.5 | 1,270.3 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 6.8 | 147.0 | 152.5 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 16.8 | 233.0 | 264.4 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 17.8 | 747.6 | 1,201.0 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 18.5 | 4,342.2 | 6,021.6 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 2.5 | 403.5 | 408.5 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 7.0 | 589.4 | 720.5 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 8.4 | 2,030.9 | 2,616.4 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 7.6 | 7,685.6 | 9,749.9 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.9 | 553.5 | 561.9 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 4.6 | 834.4 | 985.4 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 5.5 | 2,956.1 | 3,933.9 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 2.0 | 5,445.5 | 9,108.4 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_1 | 1 | PostGraphile v5 | uncached | 1 | 1,035.6 | 0.9 | 2.0 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,728.0 | 1.4 | 3.2 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 16 | 2,949.1 | 5.2 | 9.2 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 64 | 2,865.2 | 22.2 | 28.7 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 966.8 | 1.0 | 2.0 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,230.2 | 1.7 | 3.4 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 2,360.6 | 6.6 | 10.3 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 2,222.5 | 28.5 | 35.5 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_10 | 10 | PostGraphile v5 | uncached | 1 | 1,003.5 | 0.9 | 2.0 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 4 | 2,269.2 | 1.7 | 3.7 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,254.9 | 6.9 | 11.2 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 64 | 2,335.5 | 27.2 | 34.8 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 874.0 | 1.1 | 2.0 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 1,944.0 | 1.9 | 3.9 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,008.8 | 7.6 | 12.8 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 1,960.0 | 32.2 | 39.4 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_100 | 100 | PostGraphile v5 | uncached | 1 | 572.5 | 1.7 | 2.8 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 4 | 926.6 | 4.0 | 6.8 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 16 | 947.1 | 16.6 | 25.3 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 64 | 875.2 | 72.2 | 89.7 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 445.1 | 2.2 | 3.3 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 914.2 | 4.2 | 6.0 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 963.9 | 17.1 | 24.2 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 883.0 | 71.0 | 91.6 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 121.6 | 8.0 | 9.8 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 136.4 | 28.9 | 42.2 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 130.9 | 120.0 | 179.4 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 128.2 | 495.5 | 3,463.0 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 86.0 | 11.4 | 14.5 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 117.5 | 33.7 | 42.0 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 143.6 | 109.1 | 176.7 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 143.8 | 445.2 | 479.0 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 13.4 | 71.7 | 101.1 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 14.0 | 294.1 | 442.5 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 14.0 | 992.6 | 5,353.3 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 14.2 | 1,494.8 | 9,672.5 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 6.1 | 162.2 | 176.1 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 9.4 | 428.5 | 607.4 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 14.6 | 1,028.6 | 1,995.6 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 18.0 | 3,347.1 | 5,662.6 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.4 | 764.2 | 793.9 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 1.5 | 2,918.4 | 3,762.2 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 1.2 | 5,097.3 | 9,278.8 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.9 | 7,825.7 | 9,288.8 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.1 | 861.4 | 926.0 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 1.5 | 2,956.3 | 3,008.7 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 0.9 | 7,591.1 | 8,256.0 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.1 | 7,911.4 | 7,911.4 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 803.6 | 1.2 | 2.3 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 2,387.0 | 1.6 | 3.3 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,465.0 | 6.2 | 10.6 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,417.6 | 26.4 | 32.7 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 693.1 | 1.4 | 2.2 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 2,151.4 | 1.8 | 3.4 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,207.6 | 6.8 | 11.6 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,203.2 | 28.6 | 35.3 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 736.6 | 1.3 | 2.3 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 1,530.2 | 2.4 | 4.6 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,466.4 | 10.5 | 18.2 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 1,488.8 | 42.6 | 55.5 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 565.2 | 1.7 | 2.7 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 1,427.6 | 2.6 | 4.4 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,461.9 | 11.0 | 16.4 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 1,416.4 | 44.8 | 56.5 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 276.6 | 3.4 | 5.3 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 349.0 | 11.5 | 19.3 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 343.1 | 46.1 | 79.9 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 322.1 | 191.9 | 222.0 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 166.5 | 5.8 | 7.5 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 275.1 | 14.5 | 21.0 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 348.8 | 45.2 | 73.6 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 341.6 | 181.1 | 213.7 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 38.0 | 25.6 | 46.9 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 36.9 | 104.1 | 137.0 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 37.4 | 418.5 | 596.5 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 37.0 | 915.1 | 9,341.5 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 21.4 | 46.9 | 52.6 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 29.4 | 136.7 | 212.8 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 38.9 | 396.7 | 646.5 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 41.1 | 1,555.9 | 1,578.4 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 3.9 | 251.6 | 278.4 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 4.0 | 1,020.5 | 1,817.2 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 4.2 | 1,808.1 | 8,954.3 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 4.1 | 2,618.0 | 8,874.1 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 0.5 | 1,858.9 | 1,868.2 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 1.0 | 4,062.6 | 4,954.1 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 0.2 | 8,162.7 | 8,593.1 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 0.6 | 7,745.6 | 9,068.3 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.4 | 2,607.3 | 2,730.1 | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.4 | 8,393.5 | 8,396.8 | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.4 | 8,377.1 | 8,380.3 | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.4 | 8,621.8 | 9,218.0 | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.2 | 4,878.4 | 4,931.2 | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.1 | 7,582.6 | 7,582.6 | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
