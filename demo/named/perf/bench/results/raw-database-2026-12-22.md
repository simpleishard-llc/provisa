# Provisa against the same statement sent straight to PostgreSQL, 2026-12-22 (REQ-2396)

This run asks what Provisa adds when a client sends a repeated HTTP GraphQL read instead of sending the same SQL to PostgreSQL itself. Every number below comes from `raw-database/2026-12-22/raw.json.xz`, which `raw_bench.py tables` turns into these tables. The file keeps every request's time, so each difference carries its 95% interval and verdict. It replaces the run of 2026-12-15, whose file kept no per-request times.

## Which claims the numbers carry

"Close to passthrough" means the latency Provisa adds is not perceptible: less than 1 ms a request. It is a claim about the time one request takes, not a throughput claim, so it rests on the one-client rows of the tables.

- **"Close to passthrough, with your access rules still applied": yes.** Provisa added less than 1 ms at the median in all 6 cases (3 sizes, 2 roles), from 0.06 to 0.83 ms. It added less than 1 ms at the 95th percentile in 4 of 6. The two cases over 1 ms are the 1,000-row reads, at 1.21 and 1.27 ms. Every one-client difference is "behind" by its interval: the addition is small, and it is measured, not zero. The role with a row rule and a mask got exactly its rows on both sides, and cost no more than the role without rules.
- **Throughput and CPU, a separate finding.** These figures matter only for high-throughput deployments. With the same 4 CPUs as PostgreSQL, Provisa served 49% to 80% of the raw requests a second under load (16 and 64 clients). In 11 of the 12 loaded cases the Provisa side is limited by Provisa's own CPU. Provisa's own CPU per request is 1.2 to 4.2 times PostgreSQL's on the raw side (at 1 row and one client, 0.22 ms against 0.05 to 0.06 ms). At one client Provisa's median is 1.7 to 2.2 times the raw median: the raw median is itself only 0.08 to 0.73 ms, so an addition under 1 ms is still a large multiple of it.
- **Verdicts.** Of the 18 cases, Provisa's p50 is behind in 16 and ahead in 2 (1 row at 64 clients, both roles); its requests a second are behind in all 18.
- Both sides returned the same rows as PostgreSQL's own rows for the role, in every case. No request failed on either side.

## What was run

- Provisa of `v0.1.0-alpha.518` (0f4f53b914), the release tag that holds the values-in-text and unordered-list fixes. The VM cloned bench commit c6ba61ae90 of `perf/nested-bench-rerun` and checked out `provisa/`, `rust/`, `pyproject.toml` and `uv.lock` of the tag over it (`timing.sh --product-ref`), with every product file the bench commit alone holds removed first.
- One n2-standard-32 Spot VM in us-east1-b (Intel Cascade Lake, 2.80 GHz, instance 5949033975820600307), split as in the nested runs: PostgreSQL 16 on 2 cores (4 threads), Provisa on 2 cores (4 threads, 4 workers, pool 10 each, 40 in all, 16 GB), the clients on 3 cores (6 threads), and one core for the system. The VM was deleted afterwards; the instance and disk lists read back after the run hold no VM or disk of this run.
- Data: 265 zones and 2,964,624 trips (TLC, January 2024).
- The read: `pb__taxiTrips(order_by: {tripId: asc}, limit: $n)` with eight columns, for 1, 100 and 1,000 rows. Uncached: no request asks for the response cache. Audit log and tracing are off.
- Two roles on Provisa's governed configuration. `org_admin` has no row rule and no mask. `card_analyst` has a row rule (card-paid trips, `payment_type = 1`) and a mask (the fare as null).
- **Raw side.** After Provisa's workers were warm, the bench turned on PostgreSQL's statement log and sent the GraphQL request again. Every request sent the same one statement, as a named prepared statement with one value (the limit). That statement and its value run through pgbench 16 (`-M prepared`, from the bench PostgreSQL's own image), one connection a client, on the clients' cores. pgbench reads each whole result before it sends again. Nothing in the statement was written by hand. For `card_analyst` Provisa's statement holds the rule and the mask, so the raw side carries them too:

  ```sql
  SELECT "trip_id", ..., NULL AS "fare_amount", "total_amount" FROM (SELECT ... FROM "public"."taxi_trips" AS "_provisa_source" WHERE "_provisa_source"."payment_type" = 1) AS "taxi_trips" ORDER BY "trip_id" ASC LIMIT $1
  ```

  Every captured statement and the pgbench script made from it are in the result under `statements`.
- **Provisa side.** The bench's compiled load generator (`loadgen.rs`) sends the GraphQL request over HTTP/1.1 keep-alive, one connection a client.
- **Same rows.** Before any timing, each side's rows for each role and size were compared with PostgreSQL's own rows for that role (`configurations.truth_sql`). All 6 checks passed.
- Each step: 2 s warm-up, then a 5 s window. 3 rounds of every case. A figure is the median of the 3 rounds. CPU is read from each part's cgroup over the window: the client (pgbench's container or the load generator), Provisa and PostgreSQL.
- The interval (`margin.py`) is a bootstrap over the 3 rounds, each round's requests resampled within it. A difference is ahead or behind only when its interval excludes zero, and a tie only when the interval holds zero and lies within 5% of the raw figure.

## Tables

"Difference" is Provisa less raw. At one client it is the time Provisa adds to a request. At 16 and 64 clients it also includes time requests spend waiting for each other, so it is labelled as including queueing and is not added time. "Provisa share" is Provisa's requests a second as a share of the raw side's. CPU is in ms per request. "Limited by" names a part that used 90% or more of its CPUs in the window.

### Role without rules (`org_admin`)

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Provisa less raw p50 ms [95%] | Raw req/s | Provisa req/s | Provisa share | Provisa less raw req/s [95%] | Errors raw / Provisa | Raw CPU ms: client, PostgreSQL | Provisa CPU ms: client, Provisa, PostgreSQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.08 / 0.11 | 0.15 / 0.22 | +0.07 / +0.11 (added) | +0.07 [+0.06, +0.08] behind | 11,479 | 5,902 | 51% | -5,577 [-5,893, -4,910] behind | 0 / 0 | 0.014, 0.053 | 0.013, 0.223, 0.059 | -; - |
| 1 | 16 | 0.37 / 0.55 | 0.47 / 3.17 | +0.10 / +2.62 (under load, queueing included) | +0.10 [+0.01, +0.11] behind | 42,840 | 21,417 | 50% | -21,423 [-22,001, -20,377] behind | 0 / 0 | 0.018, 0.093 | 0.015, 0.187, 0.092 | postgresql; provisa |
| 1 | 64 | 1.52 / 2.11 | 1.28 / 7.52 | -0.24 / +5.41 (under load, queueing included) | -0.24 [-0.44, -0.16] ahead | 41,202 | 22,762 | 55% | -18,440 [-19,518, -17,031] behind | 0 / 0 | 0.021, 0.097 | 0.016, 0.176, 0.101 | postgresql; provisa |
| 100 | 1 | 0.15 / 0.19 | 0.30 / 0.46 | +0.14 / +0.27 (added) | +0.14 [+0.13, +0.15] behind | 6,175 | 3,123 | 51% | -3,053 [-3,297, -2,962] behind | 0 / 0 | 0.029, 0.110 | 0.019, 0.325, 0.122 | -; - |
| 100 | 16 | 0.86 / 1.31 | 1.49 / 3.97 | +0.62 / +2.66 (under load, queueing included) | +0.62 [+0.49, +0.67] behind | 18,186 | 8,970 | 49% | -9,216 [-9,360, -9,169] behind | 0 / 0 | 0.036, 0.220 | 0.023, 0.444, 0.209 | postgresql; provisa |
| 100 | 64 | 3.59 / 5.72 | 6.30 / 12.72 | +2.71 / +7.00 (under load, queueing included) | +2.71 [+2.58, +3.03] behind | 17,526 | 9,427 | 54% | -8,100 [-8,261, -7,639] behind | 0 / 0 | 0.038, 0.228 | 0.027, 0.424, 0.228 | postgresql; provisa |
| 1,000 | 1 | 0.70 / 0.77 | 1.53 / 2.04 | +0.83 / +1.27 (added) | +0.83 [+0.81, +0.84] behind | 1,389 | 625 | 45% | -764 [-793, -718] behind | 0 / 0 | 0.207, 0.646 | 0.041, 1.139, 0.835 | -; - |
| 1,000 | 16 | 4.38 / 11.83 | 7.77 / 11.90 | +3.39 / +0.07 (under load, queueing included) | +3.39 [+3.08, +3.96] behind | 2,972 | 1,985 | 67% | -987 [-1,060, -963] behind | 0 / 0 | 0.247, 1.346 | 0.062, 1.850, 1.286 | postgresql; provisa |
| 1,000 | 64 | 12.30 / 53.59 | 31.29 / 49.50 | +18.99 / -4.09 (under load, queueing included) | +19.0 [+13.9, +20.3] behind | 2,908 | 2,094 | 72% | -814 [-845, -780] behind | 0 / 0 | 0.252, 1.375 | 0.066, 1.909, 1.278 | postgresql; provisa |

### Role with a row rule and a mask (`card_analyst`)

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Provisa less raw p50 ms [95%] | Raw req/s | Provisa req/s | Provisa share | Provisa less raw req/s [95%] | Errors raw / Provisa | Raw CPU ms: client, PostgreSQL | Provisa CPU ms: client, Provisa, PostgreSQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.09 / 0.13 | 0.15 / 0.22 | +0.06 / +0.09 (added) | +0.06 [+0.05, +0.08] behind | 10,208 | 5,959 | 58% | -4,249 [-4,507, -3,645] behind | 0 / 0 | 0.014, 0.061 | 0.012, 0.224, 0.065 | -; - |
| 1 | 16 | 0.41 / 0.55 | 0.46 / 3.30 | +0.05 / +2.75 (under load, queueing included) | +0.05 [+0.01, +0.05] behind | 38,157 | 21,265 | 56% | -16,892 [-17,343, -16,060] behind | 0 / 0 | 0.018, 0.105 | 0.015, 0.188, 0.102 | postgresql; provisa |
| 1 | 64 | 1.71 / 2.37 | 1.33 / 7.55 | -0.38 / +5.18 (under load, queueing included) | -0.38 [-0.47, -0.18] ahead | 36,546 | 23,518 | 64% | -13,028 [-14,055, -12,660] behind | 0 / 0 | 0.021, 0.109 | 0.016, 0.170, 0.110 | postgresql; provisa |
| 100 | 1 | 0.16 / 0.21 | 0.29 / 0.45 | +0.13 / +0.24 (added) | +0.13 [+0.13, +0.14] behind | 5,967 | 3,166 | 53% | -2,801 [-3,010, -2,678] behind | 0 / 0 | 0.027, 0.122 | 0.021, 0.314, 0.126 | -; - |
| 100 | 16 | 0.93 / 1.38 | 1.38 / 3.97 | +0.45 / +2.59 (under load, queueing included) | +0.45 [+0.42, +0.61] behind | 17,071 | 9,468 | 55% | -7,603 [-8,019, -7,303] behind | 0 / 0 | 0.035, 0.234 | 0.023, 0.418, 0.215 | postgresql; provisa |
| 100 | 64 | 3.82 / 6.44 | 5.92 / 12.31 | +2.10 / +5.87 (under load, queueing included) | +2.10 [+1.95, +2.70] behind | 16,405 | 9,800 | 60% | -6,605 [-6,821, -5,891] behind | 0 / 0 | 0.037, 0.244 | 0.027, 0.408, 0.236 | postgresql; provisa |
| 1,000 | 1 | 0.73 / 0.80 | 1.48 / 2.01 | +0.75 / +1.21 (added) | +0.75 [+0.25, +0.78] behind | 1,341 | 661 | 49% | -679 [-710, -309] behind | 0 / 0 | 0.231, 0.663 | 0.046, 1.083, 0.782 | -; - |
| 1,000 | 16 | 4.69 / 10.97 | 7.71 / 12.32 | +3.02 / +1.34 (under load, queueing included) | +3.02 [+1.08, +3.33] behind | 2,858 | 2,052 | 72% | -805 [-824, -729] behind | 0 / 0 | 0.227, 1.399 | 0.060, 1.704, 1.311 | postgresql; - |
| 1,000 | 64 | 14.29 / 47.98 | 26.31 / 49.15 | +12.02 / +1.17 (under load, queueing included) | +12.0 [+11.9, +12.5] behind | 2,806 | 2,242 | 80% | -564 [-593, -540] behind | 0 / 0 | 0.238, 1.426 | 0.065, 1.784, 1.339 | postgresql; provisa |

## Reading the tables

- **At one client** Provisa adds 0.06 to 0.07 ms at 1 row, 0.13 to 0.14 ms at 100 rows and 0.75 to 0.83 ms at 1,000 rows. That is HTTP, the GraphQL request, the access checks and writing the JSON answer.
- **Under load** the two sides hit different limits on the same number of CPUs. The raw side is limited by PostgreSQL's 4 threads, and the Provisa side by Provisa's own 4 threads. So the share under load compares Provisa's CPU per request with PostgreSQL's, not the time Provisa adds.
- **Medians under load** are lower on the Provisa side at 1 row and 64 clients (1.28 against 1.52 ms, and 1.33 against 1.71 ms), and their intervals say ahead; the 95th percentiles there are higher on the Provisa side. Why is inferred, not measured: Provisa sends PostgreSQL at most its 40 pooled connections' statements at once, against the raw side's 64, so each waits less inside PostgreSQL and requests queue in Provisa instead. At 1,000 rows and 64 clients the raw 95th percentile is the higher of the two for the role without rules.
- **The row rule and the mask cost nothing measurable.** At one client `card_analyst`'s added time is no higher than the role without rules' at every size. Its requests a second are within 1% of that role's at 1 and 100 rows, and 6% higher at 1,000 rows.

## Differences between the two sides

- **Client work.** pgbench parses each result into libpq's structures; the load generator only reads the bytes. At 1,000 rows pgbench used about 0.21 to 0.25 ms of CPU a request against the load generator's 0.04 to 0.07 ms. Neither client was near its 6 threads.
- **Value types.** pgbench binds the value as text and PostgreSQL infers its type. Provisa's driver may send it typed. The plans of the two sides were not compared.
- **One machine.** Both sides ran on the same VM, data and PostgreSQL, one after the other for each case, so the cache was warm for both.

## Repeat

```bash
demo/named/perf/bench/timing.sh --ref c6ba61ae90 --product-ref 0f4f53b914 --stages raw --machine n2-standard-32
demo/named/perf/bench/raw_bench.py tables demo/named/perf/bench/results/raw-database/2026-12-22/raw.json.xz
```
