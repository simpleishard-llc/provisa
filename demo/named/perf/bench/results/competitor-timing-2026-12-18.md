# Competitor timing rerun on current main: nested reads, 100,000 rows, CPU a request (2026-12-18)

Requirements REQ-2403, REQ-2404 and REQ-2396. The run before is `competitor-timing-2026-12-13.md`. Internal analysis: not for publication.

## Answers

- **REQ-2403 is met on every form in the lean run, nested ones included.** Uncached, Provisa beats the median of Hasura, PostGraphile and Apollo + Prisma in both p50 and requests a second on all 12 forms, `trips_N` and `zone_trips_N` for N = 1 to 100,000. On 2026-12-13 every nested form of 1 to 100 rows missed by a factor of 3 to 4.
- **The nested reads moved most.** `zone_trips_1` went from 6.0 to 0.7 ms at p50 and from 512 to 8,128 requests a second, where the load generator was the limit. `zone_trips_10000` went from 173.8 to 29.5 ms, and `zone_trips_100000` from 809.6 to 360.2 ms. Hasura, the control, moved by 0.7 ms or less on every small form.
- **At 100,000 rows Provisa now leads.** `trips_100000` went from 561.0 to 91.5 ms (Hasura 409.8, Constellation 279.3) and serves 23.1 requests a second against Hasura's 8.1.
- **REQ-2404's target (under 1 ms of CPU a request on `trips_1`) is met.** Provisa uses 0.27 ms with 1 client and 0.31 ms at its best step, plus 0.11 ms in PostgreSQL. With the audit log and telemetry on it uses 0.79 and 0.62 ms.
- **Without the index on the child key** (`taxi_trips_pickup_zone_id_idx` dropped before any product started) Provisa's nested reads keep their p50 within 10% of the indexed ones at every size and their requests a second up to 10,000 rows (6.0 against 10.1 at 100,000), and Provisa still beats the median on every nested form. Hasura, PostGraphile and Constellation slow down from 10,000 rows (`zone_trips_10000`: 152.5 to 280.1 ms in Hasura).
- **The observed run misses some forms, and the cause looks like a backlog in Provisa.** With the audit log and telemetry on, Provisa misses the median p50 on `zone_trips_1`, `trips_10`, `trips_1000`, `zone_trips_1000` and `trips_100000`, and the median requests a second on `zone_trips_100`. Its CPU a request at 1 client is 5 to 1,846 ms on every form after the first, against 0.3 to 90 ms in the lean run. Each 1-client step follows the previous form's 64-client step, so the extra CPU is probably queued audit or telemetry work from that step being finished during the next one. This is inferred from the order of the steps; Provisa's log was not kept. See "Observed".
- **PostGraphile and Apollo + Prisma now serve about twice the requests they did on 2026-12-13** on the small forms (`trips_1`: 2,761 to 6,013 and 2,538 to 5,937). The bench now runs each Node server as 4 PM2 cluster processes, one a CPU (13a87bb964); on 2026-12-13 each was one process. This raises the median Provisa is compared with.

## What was run

| Run | Bench commit | Provisa audit log | VM |
|---|---|---|---|
| Lean timing, mix, first-compile stream | `8505beff5f` | off | `provisa-bench-timing-20261218-155225` |
| Nested forms without the child key's index | `8505beff5f` | off | `provisa-bench-timing-20261218-155225` (after the lean run) |
| Observed timing, mix, first-compile stream | `8505beff5f` | on, telemetry exported | `provisa-bench-timing-20261218-155245` |

- The product is main at `fa27340b82`. The bench commit `8505beff5f` is that commit plus changes under `demo/named/perf/bench/` only.
- Two Spot `n2-standard-16` VMs (Intel Cascade Lake, 2.80 GHz, us-east1-b), the same shape as on 2026-12-13. Each was created by its run and deleted at its end; the instance and disk lists read after each run (`lean/vm-list-after.txt`, `lean/disk-list-after.txt` and the same under `observed/`) do not name it.
- Every product had the same 4 logical CPUs (2 physical cores) and 16 GiB. PostgreSQL had 2 cores of its own and the load generator 3. Provisa ran 4 workers, PostGraphile and Apollo 4 PM2 processes each, and each product was proven to use all 4 CPUs before it was timed.
- Data: the TLC yellow-cab trips of 2024-01, 2,964,624 rows, and 265 zones. `zone_trips_N` reads the busiest zone (132) with its first N trips by `trip_id`.
- Versions: Hasura `v2.51.9`, PostGraphile `5.2.2`, Apollo Server `5.5.4` with Prisma `7.10.1`, PostgreSQL 16, Constellation `0.8.2`, the same images as on 2026-12-13.
- Uncached only. Cold start was not measured (REQ-2403, amended 2026-12-18): the run did not restart a product between forms. The first-compile stream of 200 distinct shapes was still played.
- The database had an index on each child key, as Hasura's documentation advises: `taxi_trips_pickup_zone_id_idx` on `taxi_trips (pickup_zone_id)`, beside the primary keys. It was there on 2026-12-13 too. For the no-index run it was dropped and statistics taken again before any product started. No product is told which.
- Same rows: every form's answer was compared across the five products before timing, on both databases, and all were equal. No timed step of any run had an error.
- CPU a request is new in this run: each throughput step reads the product's and PostgreSQL's cgroup CPU before the step starts and after it ends, and divides by every answer finished in that time, warm-up included. PostgreSQL's figure in the observed run includes the audit writes, because the control plane is a second database on the same server.
- A star marks a step limited by the load generator: the product could have served more.

To repeat it:

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages 'lean no-index' --timing-args '--restarts 0 --modes uncached'
demo/named/perf/bench/timing.sh --ref SHA --stages observed --timing-args '--restarts 0 --modes uncached'
```

Raw files are in `competitor-timing/2026-12-18/`: `lean/`, `no-index/` and `observed/`, each with `timing.json`, the tables `competitor_timing.py tables` writes (`tables.md`), the gate, the facts, the cores proof and the compose file.

## The REQ-2403 target, lean

The median is of Hasura, PostGraphile and Apollo + Prisma in the same run. Uncached warm p50 in ms; requests a second at the best of 1, 4, 16 and 64 clients. Provisa: audit off, 4 workers.

| Form | Median p50 | Provisa p50 | Median req/s | Provisa req/s | p50 met | req/s met |
|---|---|---|---|---|---|---|
| trips_1 | 1.48 | 0.69 | 5,937 | 8,084.6* | yes | yes |
| zone_trips_1 | 1.64 | 0.69 | 3,073 | 8,127.6* | yes | yes |
| trips_10 | 1.35 | 0.70 | 3,636 | 7,739.6* | yes | yes |
| zone_trips_10 | 1.84 | 0.79 | 2,223 | 7,986.9* | yes | yes |
| trips_100 | 2.11 | 0.96 | 2,084 | 6,515.9* | yes | yes |
| zone_trips_100 | 3.14 | 1.45 | 2,127 | 2,822.6 | yes | yes |
| trips_1000 | 8.74 | 2.20 | 277 | 2,012.1 | yes | yes |
| zone_trips_1000 | 11.92 | 5.80 | 302 | 435.2 | yes | yes |
| trips_10000 | 72.96 | 11.41 | 28 | 230.1 | yes | yes |
| zone_trips_10000 | 163.78 | 29.48 | 17 | 78.0 | yes | yes |
| trips_100000 | 784.42 | 91.48 | 3 | 23.1 | yes | yes |
| zone_trips_100000 | 856.52 | 360.16 | 3 | 10.1 | yes | yes |

## Before and after, lean

Before is 2026-12-13 (product `ed0a36daee`), now is this run (product `fa27340b82`). The two are on different VMs; Hasura did not change and is the control.

| Form | Provisa p50 before | Provisa p50 now | Hasura p50 before | Hasura p50 now | Provisa req/s before | Provisa req/s now | Hasura req/s before | Hasura req/s now |
|---|---|---|---|---|---|---|---|---|
| trips_1 | 0.7 | 0.7 | 1.5 | 1.5 | 8,456.6* | 8,084.6* | 3,373.9 | 3,467.0 |
| zone_trips_1 | 6.0 | 0.7 | 1.5 | 1.6 | 511.5 | 8,127.6* | 2,110.9 | 2,062.0 |
| trips_10 | 0.7 | 0.7 | 1.4 | 1.5 | 8,241.2* | 7,739.6* | 3,076.6 | 3,567.0 |
| zone_trips_10 | 5.8 | 0.8 | 1.6 | 1.8 | 487.8 | 7,986.9* | 1,975.4 | 1,951.8 |
| trips_100 | 1.0 | 1.0 | 1.7 | 2.1 | 7,665.2* | 6,515.9* | 3,191.8 | 3,097.1 |
| zone_trips_100 | 7.6 | 1.4 | 2.4 | 3.1 | 433.4 | 2,822.6 | 2,208.2 | 2,126.9 |
| trips_1000 | 2.2 | 2.2 | 5.9 | 6.4 | 2,206.9 | 2,012.1 | 774.9 | 765.5 |
| zone_trips_1000 | 16.6 | 5.8 | 10.0 | 10.4 | 194.8 | 435.2 | 307.5 | 301.9 |
| trips_10000 | 15.9 | 11.4 | 41.7 | 43.1 | 227.4 | 230.1 | 81.9 | 80.9 |
| zone_trips_10000 | 173.8 | 29.5 | 147.0 | 152.5 | 20.0 | 78.0 | 17.8 | 17.2 |
| trips_100000 | 561.0 | 91.5 | 395.3 | 409.8 | 4.0 | 23.1 | 8.2 | 8.1 |
| zone_trips_100000 | 809.6 | 360.2 | 545.5 | 565.9 | 2.9 | 10.1 | 5.4 | 5.5 |

## Lean: latency

Uncached, one client, p50 / p95 / p99 in ms.

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.7 / 1.0 / 1.1 | 1.5 / 1.9 / 2.1 | 1.5 / 2.3 / 3.7 | 0.9 / 1.3 / 1.3 | 1.7 / 2.2 / 2.4 |
| zone_trips_1 | 0.7 / 1.0 / 1.1 | 1.6 / 2.2 / 2.3 | 1.3 / 2.3 / 4.1 | 1.0 / 1.2 / 1.4 | 1.9 / 2.5 / 3.3 |
| trips_10 | 0.7 / 1.0 / 1.1 | 1.5 / 2.0 / 2.3 | 1.0 / 1.3 / 2.2 | 0.9 / 1.2 / 1.3 | 1.3 / 1.7 / 2.6 |
| zone_trips_10 | 0.8 / 1.1 / 1.2 | 1.8 / 2.2 / 2.6 | 1.2 / 1.6 / 2.3 | 1.0 / 1.4 / 1.7 | 2.3 / 2.9 / 4.0 |
| trips_100 | 1.0 / 1.2 / 1.5 | 2.1 / 2.7 / 2.8 | 1.8 / 2.7 / 3.3 | 1.1 / 1.6 / 2.9 | 3.7 / 5.1 / 7.5 |
| zone_trips_100 | 1.4 / 1.7 / 1.9 | 3.1 / 3.6 / 3.8 | 2.4 / 2.9 / 3.5 | 1.7 / 2.1 / 2.2 | 5.0 / 6.5 / 8.6 |
| trips_1000 | 2.2 / 2.7 / 3.5 | 6.4 / 6.8 / 7.1 | 8.7 / 10.7 / 20.2 | 3.8 / 4.2 / 5.1 | 25.8 / 27.5 / 51.0 |
| zone_trips_1000 | 5.8 / 6.5 / 6.8 | 10.4 / 10.8 / 10.9 | 11.9 / 12.5 / 14.1 | 7.7 / 8.4 / 9.3 | 29.4 / 31.1 / 52.1 |
| trips_10000 | 11.4 / 12.8 / 13.8 | 43.1 / 44.6 / 45.0 | 73.0 / 99.1 / 104.7 | 29.8 / 30.5 / 30.8 | 249.8 / 282.2 / 283.1 |
| zone_trips_10000 | 29.5 / 109.0 / 110.4 | 152.5 / 156.9 / 157.3 | 163.8 / 166.7 / 175.4 | 134.9 / 136.4 / 138.0 | 266.8 / 316.3 / 321.2 |
| trips_100000 | 91.5 / 114.2 / 114.2 | 409.8 / 425.1 / 425.1 | 784.4 / 811.1 / 811.1 | 279.3 / 301.9 / 301.9 | 2,637.6 / 2,807.9 / 2,807.9 |
| zone_trips_100000 | 360.2 / 404.9 / 404.9 | 565.9 / 604.8 / 604.8 | 856.5 / 894.9 / 894.9 | 447.1 / 456.9 / 456.9 | 2,758.5 / 3,014.4 / 3,014.4 |

Provisa's `zone_trips_10000` has a p95 of 109.0 ms against a p50 of 29.5 ms: about one request in ten takes the longer time. The cause was not looked for.

## Lean: throughput

Uncached, requests a second at the best step (clients in brackets).

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 8,084.6* (16) | 3,467.0 (16) | 6,012.8 (64) | 7,939.1* (64) | 5,937.0 (64) |
| zone_trips_1 | 8,127.6* (64) | 2,062.0 (4) | 5,504.2 (64) | 7,292.0* (64) | 3,073.0 (16) |
| trips_10 | 7,739.6* (64) | 3,567.0 (16) | 5,583.0 (64) | 7,832.5* (64) | 3,635.6 (64) |
| zone_trips_10 | 7,986.9* (64) | 1,951.8 (16) | 4,854.9 (64) | 7,322.4* (64) | 2,222.8 (64) |
| trips_100 | 6,515.9* (64) | 3,097.1 (16) | 2,084.4 (64) | 5,714.0 (64) | 728.4 (16) |
| zone_trips_100 | 2,822.6 (16) | 2,126.9 (16) | 2,216.9 (16) | 2,214.0 (64) | 595.0 (16) |
| trips_1000 | 2,012.1 (64) | 765.5 (16) | 277.1 (16) | 779.1 (64) | 80.1 (4) |
| zone_trips_1000 | 435.2 (16) | 301.9 (64) | 309.8 (16) | 308.9 (64) | 71.2 (4) |
| trips_10000 | 230.1 (64) | 80.9 (64) | 27.6 (64) | 79.5 (16) | 7.1 (64) |
| zone_trips_10000 | 78.0 (4) | 17.2 (16) | 25.4 (64) | 18.2 (64) | 7.6 (16) |
| trips_100000 | 23.1 (16) | 8.1 (16) | 2.8 (4) | 7.9 (16) | 0.5 (4) |
| zone_trips_100000 | 10.1 (64) | 5.5 (16) | 3.0 (4) | 5.0 (4) | 0.5 (4) |

## CPU a request (REQ-2404)

Product CPU ms / PostgreSQL CPU ms a request, lean. At 1 client:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.27 / 0.11 | 0.78 / 0.12 | 0.73 / 0.08 | 0.41 / 0.11 | 1.01 / 0.17 |
| zone_trips_1 | 0.27 / 0.09 | 0.91 / 0.15 | 0.67 / 0.11 | 0.46 / 0.14 | 1.16 / 0.37 |
| trips_10 | 0.28 / 0.11 | 0.75 / 0.14 | 0.57 / 0.09 | 0.42 / 0.14 | 0.83 / 0.21 |
| zone_trips_10 | 0.28 / 0.16 | 0.98 / 0.25 | 0.63 / 0.17 | 0.48 / 0.23 | 1.41 / 0.49 |
| trips_100 | 0.38 / 0.19 | 0.91 / 0.39 | 1.31 / 0.22 | 0.51 / 0.38 | 3.84 / 0.44 |
| zone_trips_100 | 0.34 / 0.68 | 1.27 / 1.03 | 1.39 / 0.75 | 0.60 / 0.93 | 4.83 / 1.22 |
| trips_1000 | 1.21 / 0.83 | 2.52 / 2.84 | 9.24 / 1.19 | 0.97 / 2.69 | 33.82 / 2.11 |
| zone_trips_1000 | 0.85 / 4.53 | 2.91 / 6.84 | 7.08 / 4.81 | 1.17 / 6.60 | 37.59 / 5.63 |
| trips_10000 | 8.97 / 6.36 | 16.15 / 24.82 | 94.43 / 10.01 | 5.52 / 25.96 | 403.22 / 18.01 |
| zone_trips_10000 | 4.96 / 24.58 | 15.57 / 137.57 | 85.02 / 105.05 | 4.78 / 133.70 | 410.41 / 32.30 |
| trips_100000 | 89.97 / 63.07 | 150.49 / 248.71 | 1,028.21 / 91.36 | 30.15 / 255.87 | 4,354.41 / 140.13 |
| zone_trips_100000 | 72.51 / 299.86 | 132.67 / 431.14 | 903.84 / 214.14 | 30.49 / 418.05 | 4,061.40 / 363.51 |

At each product's best step:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.31 / 0.11 | 0.90 / 0.12 | 0.65 / 0.09 | 0.28 / 0.13 | 0.67 / 0.20 |
| zone_trips_1 | 0.32 / 0.11 | 0.96 / 0.13 | 0.74 / 0.13 | 0.32 / 0.18 | 1.31 / 0.43 |
| trips_10 | 0.34 / 0.13 | 0.92 / 0.15 | 0.73 / 0.10 | 0.29 / 0.17 | 1.11 / 0.23 |
| zone_trips_10 | 0.32 / 0.22 | 1.27 / 0.27 | 0.83 / 0.22 | 0.34 / 0.35 | 1.81 / 0.60 |
| trips_100 | 0.46 / 0.22 | 1.04 / 0.49 | 1.94 / 0.21 | 0.40 / 0.59 | 5.50 / 0.40 |
| zone_trips_100 | 0.34 / 1.42 | 1.35 / 1.76 | 1.79 / 1.15 | 0.50 / 1.81 | 6.68 / 1.53 |
| trips_1000 | 1.99 / 1.36 | 2.96 / 5.15 | 14.47 / 1.40 | 1.07 / 5.14 | 49.46 / 1.84 |
| zone_trips_1000 | 0.77 / 9.19 | 3.73 / 13.24 | 11.07 / 8.52 | 1.17 / 12.95 | 53.64 / 5.97 |
| trips_10000 | 17.44 / 12.09 | 22.21 / 49.79 | 148.88 / 14.53 | 5.35 / 50.38 | 551.85 / 20.75 |
| zone_trips_10000 | 5.07 / 48.65 | 17.73 / 243.54 | 119.05 / 177.29 | 5.50 / 233.63 | 560.85 / 44.09 |
| trips_100000 | 173.01 / 117.86 | 203.27 / 506.41 | 1,598.51 / 94.10 | 34.97 / 508.32 | 5,685.41 / 163.57 |
| zone_trips_100000 | 72.46 / 451.55 | 169.82 / 765.06 | 1,315.01 / 260.77 | 32.92 / 753.87 | 5,863.27 / 386.78 |

- Provisa's own CPU is under 1 ms a request on every form up to 100 rows, flat and nested, at every client count in the lean run.
- On nested reads Provisa's CPU barely grows with the rows (0.34 ms at 100 rows, 5.07 ms at 10,000) while PostgreSQL's does: PostgreSQL builds the nested answer.
- At 100,000 flat rows Provisa uses 90 to 173 ms a request, Constellation 30 to 35 ms and Hasura 150 to 203 ms; PostgreSQL uses 63 to 118 ms for Provisa's statement and 249 to 508 ms for Hasura's and Constellation's, which build the JSON in PostgreSQL.

## Without the child key's index

The nested forms on the same VM after the lean run, with `taxi_trips_pickup_zone_id_idx` dropped. Uncached p50 in ms and requests a second at the best step.

| Form | Product | p50 indexed | p50 no index | req/s indexed | req/s no index |
|---|---|---|---|---|---|
| zone_trips_1 | Provisa | 0.7 | 0.8 | 8,127.6* (64) | 8,287.6* (64) |
| zone_trips_1 | Hasura | 1.6 | 1.4 | 2,062.0 (4) | 2,181.1 (4) |
| zone_trips_1 | PostGraphile | 1.3 | 1.4 | 5,504.2 (64) | 5,386.5 (64) |
| zone_trips_1 | Constellation | 1.0 | 0.9 | 7,292.0* (64) | 7,578.6* (64) |
| zone_trips_1 | Apollo + Prisma | 1.9 | 2.7 | 3,073.0 (16) | 2,698.4 (64) |
| zone_trips_10 | Provisa | 0.8 | 0.8 | 7,986.9* (64) | 8,078.0* (64) |
| zone_trips_10 | Hasura | 1.8 | 1.6 | 1,951.8 (16) | 2,003.6 (4) |
| zone_trips_10 | PostGraphile | 1.2 | 1.3 | 4,854.9 (64) | 4,533.9 (64) |
| zone_trips_10 | Constellation | 1.0 | 1.1 | 7,322.4* (64) | 7,152.2* (64) |
| zone_trips_10 | Apollo + Prisma | 2.3 | 2.3 | 2,222.8 (64) | 2,005.2 (64) |
| zone_trips_100 | Provisa | 1.4 | 1.4 | 2,822.6 (16) | 2,825.1 (16) |
| zone_trips_100 | Hasura | 3.1 | 2.4 | 2,126.9 (16) | 2,220.9 (16) |
| zone_trips_100 | PostGraphile | 2.4 | 2.7 | 2,216.9 (16) | 2,193.1 (16) |
| zone_trips_100 | Constellation | 1.7 | 1.8 | 2,214.0 (64) | 2,150.8 (64) |
| zone_trips_100 | Apollo + Prisma | 5.0 | 5.2 | 595.0 (16) | 588.1 (16) |
| zone_trips_1000 | Provisa | 5.8 | 5.3 | 435.2 (16) | 434.0 (16) |
| zone_trips_1000 | Hasura | 10.4 | 9.8 | 301.9 (64) | 304.6 (16) |
| zone_trips_1000 | PostGraphile | 11.9 | 12.3 | 309.8 (16) | 291.5 (16) |
| zone_trips_1000 | Constellation | 7.7 | 8.6 | 308.9 (64) | 299.9 (64) |
| zone_trips_1000 | Apollo + Prisma | 29.4 | 29.4 | 71.2 (4) | 71.8 (4) |
| zone_trips_10000 | Provisa | 29.5 | 29.9 | 78.0 (4) | 74.6 (4) |
| zone_trips_10000 | Hasura | 152.5 | 280.1 | 17.2 (16) | 7.2 (4) |
| zone_trips_10000 | PostGraphile | 163.8 | 295.8 | 25.4 (64) | 8.2 (4) |
| zone_trips_10000 | Constellation | 134.9 | 274.2 | 18.2 (64) | 8.2 (16) |
| zone_trips_10000 | Apollo + Prisma | 266.8 | 251.1 | 7.6 (16) | 7.9 (16) |
| zone_trips_100000 | Provisa | 360.2 | 376.3 | 10.1 (64) | 6.0 (4) |
| zone_trips_100000 | Hasura | 565.9 | 702.9 | 5.5 (16) | 3.5 (4) |
| zone_trips_100000 | PostGraphile | 856.5 | 1,013.6 | 3.0 (4) | 2.9 (4) |
| zone_trips_100000 | Constellation | 447.1 | 590.7 | 5.0 (4) | 3.8 (4) |
| zone_trips_100000 | Apollo + Prisma | 2,758.5 | 2,876.4 | 0.5 (4) | 0.5 (4) |

The REQ-2403 target on the database without the index:

| Form | Median p50 | Provisa p50 | Median req/s | Provisa req/s | p50 met | req/s met |
|---|---|---|---|---|---|---|
| zone_trips_1 | 1.41 | 0.75 | 2,698 | 8,287.6* | yes | yes |
| zone_trips_10 | 1.56 | 0.78 | 2,005 | 8,078.0* | yes | yes |
| zone_trips_100 | 2.73 | 1.35 | 2,193 | 2,825.1 | yes | yes |
| zone_trips_1000 | 12.34 | 5.34 | 292 | 434.0 | yes | yes |
| zone_trips_10000 | 280.09 | 29.87 | 8 | 74.6 | yes | yes |
| zone_trips_100000 | 1013.65 | 376.28 | 3 | 6.0 | yes | yes |

Product CPU ms / PostgreSQL CPU ms a request at the best step, without the index:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| zone_trips_1 | 0.33 / 0.10 | 0.94 / 0.11 | 0.75 / 0.13 | 0.32 / 0.18 | 1.50 / 0.53 |
| zone_trips_10 | 0.34 / 0.22 | 0.98 / 0.21 | 0.89 / 0.23 | 0.35 / 0.34 | 2.02 / 0.61 |
| zone_trips_100 | 0.34 / 1.41 | 1.29 / 1.69 | 1.81 / 1.16 | 0.52 / 1.86 | 6.80 / 1.44 |
| zone_trips_1000 | 0.80 / 9.21 | 2.90 / 13.09 | 11.18 / 8.61 | 1.30 / 13.37 | 53.37 / 5.97 |
| zone_trips_10000 | 5.11 / 55.72 | 15.56 / 537.62 | 108.81 / 415.13 | 5.89 / 553.94 | 545.16 / 45.66 |
| zone_trips_100000 | 64.45 / 600.01 | 161.01 / 1,009.63 | 1,267.10 / 451.44 | 37.09 / 1,041.65 | 6,042.63 / 659.56 |

- On 2026-12-14 (`nested-hasura-2026-12-14-index.md`) Provisa took 274 ms for `zone_trips_1` without the index, because it read every trip of the zone grouped and kept the first. On current main it takes 0.8 ms, the same as with the index. Its statement was not captured in this run.
- From 10,000 rows Hasura, PostGraphile and Constellation lose about half their requests a second and PostgreSQL's CPU a request doubles or more (Hasura: 243.5 to 537.6 ms at `zone_trips_10000`). Apollo + Prisma does not change.

## Observed

Query log on and OpenTelemetry exported, for each product that has them (Hasura v2 Community Edition has no OpenTelemetry export; Constellation has neither). Provisa: audit on, 4 workers. Uncached.

The REQ-2403 target:

| Form | Median p50 | Provisa p50 | Median req/s | Provisa req/s | p50 met | req/s met |
|---|---|---|---|---|---|---|
| trips_1 | 1.72 | 0.68 | 2,724 | 6,864.4* | yes | yes |
| zone_trips_1 | 1.48 | 1.74 | 2,071 | 5,280.1 | no | yes |
| trips_10 | 1.37 | 1.86 | 2,648 | 5,459.8 | no | yes |
| zone_trips_10 | 1.62 | 1.13 | 1,975 | 2,571.1 | yes | yes |
| trips_100 | 2.09 | 1.99 | 1,615 | 3,164.8 | yes | yes |
| zone_trips_100 | 2.46 | 1.99 | 1,605 | 1,422.9 | yes | no |
| trips_1000 | 8.34 | 67.76 | 266 | 471.0 | no | yes |
| zone_trips_1000 | 11.29 | 51.97 | 287 | 429.2 | no | yes |
| trips_10000 | 71.28 | 32.05 | 27 | 61.8 | yes | yes |
| zone_trips_10000 | 160.48 | 124.76 | 19 | 73.1 | yes | yes |
| trips_100000 | 741.09 | 1526.64 | 2 | 10.8 | no | yes |
| zone_trips_100000 | 855.93 | 423.42 | 3 | 8.8 | yes | yes |

Latency, p50 / p95 / p99 in ms:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.7 / 0.8 / 1.0 | 1.4 / 1.6 / 1.7 | 1.7 / 2.5 / 2.9 | 0.9 / 1.1 / 1.2 | 2.2 / 4.0 / 6.8 |
| zone_trips_1 | 1.7 / 4.1 / 5.0 | 1.5 / 1.9 / 2.2 | 1.4 / 1.9 / 3.8 | 0.9 / 1.2 / 1.4 | 2.3 / 4.6 / 5.4 |
| trips_10 | 1.9 / 4.1 / 6.0 | 1.4 / 1.7 / 2.0 | 1.3 / 1.6 / 4.2 | 0.9 / 1.1 / 1.3 | 2.2 / 4.8 / 6.1 |
| zone_trips_10 | 1.1 / 2.8 / 4.5 | 1.6 / 2.0 / 2.1 | 1.5 / 1.8 / 4.4 | 1.0 / 1.2 / 1.4 | 3.2 / 5.8 / 6.9 |
| trips_100 | 2.0 / 4.4 / 5.4 | 1.7 / 2.1 / 2.2 | 2.1 / 3.5 / 4.9 | 1.1 / 1.4 / 2.1 | 12.4 / 14.2 / 14.4 |
| zone_trips_100 | 2.0 / 3.9 / 5.1 | 2.4 / 2.9 / 3.2 | 2.5 / 3.8 / 4.3 | 1.7 / 2.1 / 2.2 | 15.0 / 17.4 / 21.3 |
| trips_1000 | 67.8 / 123.6 / 196.5 | 5.4 / 5.7 / 5.9 | 8.3 / 9.3 / 9.6 | 3.7 / 4.1 / 5.8 | 87.6 / 121.5 / 126.3 |
| zone_trips_1000 | 52.0 / 98.5 / 149.2 | 9.9 / 10.8 / 11.6 | 11.3 / 11.9 / 13.4 | 7.4 / 8.0 / 8.2 | 98.1 / 130.6 / 136.1 |
| trips_10000 | 32.0 / 48.6 / 49.1 | 41.8 / 42.4 / 42.4 | 71.3 / 102.7 / 103.1 | 28.1 / 29.5 / 30.6 | 893.3 / 941.9 / 957.1 |
| zone_trips_10000 | 124.8 / 257.8 / 290.4 | 146.4 / 149.4 / 150.9 | 160.5 / 162.9 / 163.1 | 131.6 / 133.7 / 143.5 | 953.2 / 1,008.3 / 1,023.3 |
| trips_100000 | 1,526.6 / 1,775.5 / 1,775.5 | 396.3 / 408.5 / 408.5 | 741.1 / 777.4 / 777.4 | 274.3 / 284.0 / 284.0 | 10,282.6 / 11,100.4 / 11,100.4 |
| zone_trips_100000 | 423.4 / 460.5 / 460.5 | 545.4 / 569.3 / 569.3 | 855.9 / 893.6 / 893.6 | 423.6 / 442.1 / 442.1 | 11,396.0 / 11,997.5 / 11,997.5 |

Throughput:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 6,864.4* (64) | 2,723.6 (16) | 3,380.4 (64) | 8,361.5* (64) | 2,652.9 (64) |
| zone_trips_1 | 5,280.1 (16) | 2,070.9 (4) | 3,002.5 (64) | 8,339.0* (64) | 1,551.9 (16) |
| trips_10 | 5,459.8 (16) | 2,647.8 (16) | 3,133.9 (64) | 8,529.6* (64) | 1,103.8 (16) |
| zone_trips_10 | 2,571.1 (16) | 1,975.0 (4) | 2,753.9 (64) | 7,643.1* (64) | 842.0 (16) |
| trips_100 | 3,164.8 (64) | 2,544.6 (16) | 1,615.4 (64) | 5,886.6 (64) | 194.9 (64) |
| zone_trips_100 | 1,422.9 (16) | 2,184.2 (16) | 1,604.6 (64) | 2,271.1 (16) | 169.6 (64) |
| trips_1000 | 471.0 (64) | 782.5 (64) | 266.5 (16) | 788.8 (16) | 21.5 (16) |
| zone_trips_1000 | 429.2 (64) | 309.5 (16) | 287.4 (16) | 310.6 (64) | 20.4 (64) |
| trips_10000 | 61.8 (64) | 82.0 (64) | 27.0 (4) | 79.9 (64) | 2.4 (4) |
| zone_trips_10000 | 73.1 (16) | 18.8 (64) | 25.5 (64) | 18.2 (64) | 2.0 (4) |
| trips_100000 | 10.8 (64) | 8.6 (16) | 2.5 (4) | 8.0 (4) | 0.0 (1) |
| zone_trips_100000 | 8.8 (64) | 5.6 (16) | 2.9 (4) | 5.0 (4) | 0.0 (1) |

Before and after, observed (2026-12-13 against this run, different VMs):

| Form | Provisa p50 before | Provisa p50 now | Hasura p50 before | Hasura p50 now | Provisa req/s before | Provisa req/s now | Hasura req/s before | Hasura req/s now |
|---|---|---|---|---|---|---|---|---|
| trips_1 | 0.8 | 0.7 | 1.3 | 1.4 | 4,437.5 | 6,864.4* | 2,929.5 | 2,723.6 |
| zone_trips_1 | 8.2 | 1.7 | 1.5 | 1.5 | 344.5 | 5,280.1 | 2,203.1 | 2,070.9 |
| trips_10 | 0.7 | 1.9 | 1.4 | 1.4 | 5,180.5 | 5,459.8 | 2,563.8 | 2,647.8 |
| zone_trips_10 | 7.6 | 1.1 | 1.7 | 1.6 | 341.1 | 2,571.1 | 2,038.4 | 1,975.0 |
| trips_100 | 1.0 | 2.0 | 1.7 | 1.7 | 4,326.5 | 3,164.8 | 2,554.1 | 2,544.6 |
| zone_trips_100 | 9.4 | 2.0 | 2.6 | 2.4 | 281.5 | 1,422.9 | 2,138.2 | 2,184.2 |
| trips_1000 | 2.2 | 67.8 | 6.0 | 5.4 | 1,298.5 | 471.0 | 783.9 | 782.5 |
| zone_trips_1000 | 18.9 | 52.0 | 10.0 | 9.9 | 155.1 | 429.2 | 307.0 | 309.5 |
| trips_10000 | 21.0 | 32.0 | 42.3 | 41.8 | 202.9 | 61.8 | 81.1 | 82.0 |
| zone_trips_10000 | 180.7 | 124.8 | 148.2 | 146.4 | 19.5 | 73.1 | 18.2 | 18.8 |
| trips_100000 | 575.7 | 1,526.6 | 404.8 | 396.3 | 4.2 | 10.8 | 8.6 | 8.6 |
| zone_trips_100000 | 848.2 | 423.4 | 549.5 | 545.4 | 3.2 | 8.8 | 5.5 | 5.6 |

Product CPU ms / PostgreSQL CPU ms a request at 1 client:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.79 / 0.16 | 0.71 / 0.09 | 1.42 / 0.08 | 0.40 / 0.10 | 2.04 / 0.16 |
| zone_trips_1 | 7.01 / 0.44 | 0.87 / 0.13 | 1.20 / 0.11 | 0.36 / 0.12 | 2.13 / 0.34 |
| trips_10 | 5.51 / 0.41 | 0.73 / 0.12 | 1.15 / 0.09 | 0.37 / 0.12 | 2.72 / 0.22 |
| zone_trips_10 | 159.60 / 6.40 | 0.89 / 0.21 | 1.22 / 0.17 | 0.36 / 0.20 | 3.69 / 0.45 |
| trips_100 | 8.18 / 0.47 | 0.79 / 0.36 | 1.91 / 0.21 | 0.46 / 0.36 | 16.85 / 0.59 |
| zone_trips_100 | 8.56 / 0.95 | 1.00 / 0.92 | 1.80 / 0.70 | 0.49 / 0.88 | 19.02 / 1.40 |
| trips_1000 | 45.70 / 1.15 | 2.31 / 2.64 | 9.44 / 1.13 | 0.93 / 2.62 | 137.93 / 3.68 |
| zone_trips_1000 | 258.75 / 5.85 | 2.51 / 6.48 | 7.59 / 4.58 | 1.04 / 6.29 | 135.37 / 6.75 |
| trips_10000 | 1,071.87 / 11.72 | 15.68 / 24.33 | 92.35 / 9.57 | 5.31 / 25.05 | 1,444.64 / 24.52 |
| zone_trips_10000 | 152.22 / 26.31 | 14.79 / 132.34 | 87.31 / 101.84 | 4.32 / 128.86 | 1,387.47 / 38.56 |
| trips_100000 | 1,268.64 / 64.81 | 147.86 / 244.55 | 996.29 / 92.58 | 28.59 / 252.85 | 17,523.40 / 213.67 |
| zone_trips_100000 | 1,845.52 / 321.06 | 127.04 / 414.45 | 898.12 / 210.08 | 28.50 / 404.26 | 19,216.73 / 472.12 |

At the best step:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.62 / 0.22 | 0.97 / 0.10 | 1.19 / 0.09 | 0.27 / 0.13 | 1.52 / 0.20 |
| zone_trips_1 | 0.79 / 0.25 | 0.99 / 0.12 | 1.34 / 0.13 | 0.30 / 0.17 | 2.59 / 0.43 |
| trips_10 | 0.76 / 0.22 | 1.02 / 0.13 | 1.28 / 0.10 | 0.28 / 0.17 | 3.62 / 0.23 |
| zone_trips_10 | 1.53 / 0.32 | 1.00 / 0.21 | 1.46 / 0.21 | 0.32 / 0.33 | 4.74 / 0.54 |
| trips_100 | 1.27 / 0.31 | 1.09 / 0.44 | 2.51 / 0.21 | 0.38 / 0.57 | 20.60 / 0.48 |
| zone_trips_100 | 2.75 / 1.36 | 1.31 / 1.70 | 2.49 / 1.10 | 0.45 / 1.71 | 23.85 / 1.45 |
| trips_1000 | 8.98 / 1.33 | 3.81 / 5.10 | 15.01 / 1.24 | 0.99 / 5.03 | 186.76 / 2.39 |
| zone_trips_1000 | 9.68 / 9.27 | 2.82 / 12.89 | 12.60 / 8.05 | 1.10 / 12.87 | 193.84 / 7.60 |
| trips_10000 | 71.54 / 8.12 | 22.29 / 48.88 | 146.33 / 9.67 | 4.85 / 50.29 | 1,925.66 / 16.38 |
| zone_trips_10000 | 61.23 / 59.68 | 18.49 / 230.82 | 117.02 / 171.26 | 5.00 / 224.86 | 2,056.25 / 35.76 |
| trips_100000 | 664.53 / 119.13 | 197.18 / 486.67 | 1,527.89 / 97.76 | 34.23 / 476.88 | 17,523.40 / 213.67 |
| zone_trips_100000 | 454.45 / 440.72 | 173.15 / 753.93 | 1,293.62 / 228.97 | 32.37 / 740.86 | 19,216.73 / 472.12 |

- The first form, `trips_1`, is normal: 0.7 ms at p50 and 0.79 ms of CPU a request. Every later form's 1-client step costs Provisa 5 to 1,846 ms of CPU a request (`zone_trips_10`: 159.6 ms, 27 requests a second). The steps of a form run 1, 4, 16, then 64 clients, and the next form starts at 1 client. Higher client counts of the same form cost much less CPU a request, which is what a backlog from the 64-client step being finished in the next step would look like.
- Measured after the mix had settled, Provisa's idle CPU was 4% of its cpuset, the same as in the lean run (6%). So the extra work ends; it is not a constant load.
- This is inferred from the order of the steps and the CPU figures. Provisa's server log was not kept, so whether the work is the audit writer, the span exporter or something else was not seen. A rerun that keeps Provisa's log, or that settles between forms, would show it.
- Provisa's stop hung once in this run and was killed (`provisa_hung_stops` 1 in `observed/timing.json`); it was outside every timed window.
- Apollo + Prisma finished no 100,000-row request inside the 8 s window at any client count, so its requests a second is 0.0; its warm latency for those forms is 10.3 and 11.4 s. Its CPU a request there is over the one to 64 answers that finished after the window.

## First compile, a stream of 200 distinct shapes

Lean. Not a target of this run; shown because the bench plays it.

| Product | p50 ms | p95 ms | p99 ms | Requests/s |
|---|---|---|---|---|
| Provisa | 58.5 | 172.6 | 301.9 | 15.0 |
| Hasura | 1.9 | 2.6 | 5.7 | 493.0 |
| PostGraphile | 4.8 | 8.2 | 11.2 | 186.7 |
| Constellation | 1.5 | 1.9 | 2.7 | 637.0 |
| Apollo + Prisma | 3.5 | 6.2 | 9.5 | 213.5 |

Provisa's p50 was 49.1 ms on 2026-12-13.

## Mixed workload (internal: not for publication)

A seeded mix of flat, filtered and nested reads of 1 to 10,000 rows on 4 connections; the ratio is the small reads' p50 in the mix over their p50 alone. Lean:

| Product | Small p50 alone | In the mix | Ratio | CPU ms a request in the mix | Req/s |
|---|---|---|---|---|---|
| Provisa | 1.03 | 1.03 | 1.00 | 2.28 | 478.7 |
| Hasura | 1.83 | 1.87 | 1.02 | 2.53 | 248.4 |
| PostGraphile | 2.57 | 2.45 | 0.95 | 16.84 | 175.6 |
| Constellation | 1.21 | 1.32 | 1.09 | 1.22 | 263.6 |
| Apollo + Prisma | 3.08 | 4.69 | 1.52 | 60.93 | 62.8 |

Observed:

| Product | Small p50 alone | In the mix | Ratio | CPU ms a request in the mix | Req/s |
|---|---|---|---|---|---|
| Provisa | 0.88 | 0.88 | 0.99 | 5.28 | 451.8 |
| Hasura | 1.86 | 1.93 | 1.04 | 2.64 | 246.8 |
| PostGraphile | 3.41 | 3.02 | 0.89 | 17.96 | 170.8 |
| Constellation | 1.11 | 1.18 | 1.07 | 1.17 | 274.3 |
| Apollo + Prisma | 4.70 | 9.26 | 1.97 | 198.96 | 19.6 |

## Open questions

- The observed run's backlog: what Provisa does after a 64-client step with the audit log and telemetry on, and why it costs up to 1.8 s of CPU a request in the next step. Not filed as an issue: the cause is not confirmed.
- Provisa's `zone_trips_10000` p95, about 3.7 times its p50, in the lean run.
