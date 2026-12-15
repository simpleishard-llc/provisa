# Provisa against the same statement sent straight to PostgreSQL, 2026-12-15 (REQ-2396)

This run asks what Provisa adds when a client sends a repeated HTTP GraphQL read instead of sending the same SQL to PostgreSQL itself. Every number below comes from `raw-database/2026-12-15/raw.json`, which `raw_bench.py tables` turns into these tables.

## Which claims the numbers carry

"Close to passthrough" means the latency Provisa adds is not perceptible: less than 1 ms a request. It is a claim about the time one request takes, not a throughput claim, so it rests on the one-client rows of the tables.

- **"Close to passthrough, with your access rules still applied": yes.** Provisa added less than 1 ms at the median in all 6 cases (3 sizes, 2 roles), from 0.07 to 0.90 ms. It added less than 1 ms at the 95th percentile in 4 of 6. The two cases over 1 ms are the 1,000-row reads, at 1.22 and 1.32 ms. The role with a row rule and a mask got exactly its rows on both sides, and cost no more than the role without rules.
- **Throughput and CPU, a separate finding.** These figures matter only for high-throughput deployments. With the same 4 CPUs as PostgreSQL, Provisa served 54% to 79% of the raw requests a second under load (16 and 64 clients). In 11 of the 12 loaded cases the Provisa side is limited by Provisa's own CPU, and Provisa's own CPU per request is 1.2 to 3.2 times PostgreSQL's on the raw side (at 1 row and one client, 0.21 ms against 0.07 to 0.08 ms). At one client Provisa's median is 1.6 to 2.1 times the raw median: the raw median is itself only 0.10 to 0.91 ms, so an addition under 1 ms is still a large multiple of it.
- Both sides returned the same rows as PostgreSQL's own rows for the role, in every case. No request failed on either side.

## What was run

- Provisa at 51d6d14a70, the tip of `release/v0.1.0-alpha.518` on 2026-12-15. The VM cloned bench commit 33577d13b8: that tip plus the bench's own files, with no change under `provisa/`, `rust/`, `pyproject.toml` or `uv.lock`.
- One n2-standard-32 Spot VM in us-east1-b (Intel Cascade Lake, 2.80 GHz), split as in the nested runs of 2026-12-14: PostgreSQL 16 on 2 cores (4 threads), Provisa on 2 cores (4 threads, 4 workers, 16 GB), the clients on 3 cores (6 threads), and one core for the system. The VM was deleted afterwards; the instance and disk lists read back after the run hold no VM or disk of this run. An earlier VM of the same day stopped at 64 clients because PostgreSQL's 200 connections ran out; it was deleted the same way, and its figures are not used.
- Data: 265 zones and 2,964,624 trips (TLC, January 2024).
- The read: `pb__taxiTrips(order_by: {tripId: asc}, limit: $n)` with eight columns, for 1, 100 and 1,000 rows. Uncached: no request asks for the response cache. Audit log and tracing are off.
- Two roles on Provisa's governed configuration. `org_admin` has no row rule and no mask. `card_analyst` has a row rule (card-paid trips, `payment_type = 1`) and a mask (the fare as null).
- **Raw side.** After Provisa's workers were warm, the bench turned on PostgreSQL's statement log and sent the GraphQL request 16 times, each on a new connection. Every request sent the same one statement, as a named prepared statement with one value (the limit). That statement and its value run through pgbench 16 (`-M prepared`, from the bench PostgreSQL's own image), one connection a client, on the clients' cores. pgbench reads each whole result before it sends again. Nothing in the statement was written by hand. For `card_analyst` Provisa's statement holds the rule and the mask, so the raw side carries them too:

  ```sql
  SELECT "trip_id", ..., NULL AS "fare_amount", "total_amount" FROM (SELECT ... FROM "public"."taxi_trips" AS "_provisa_source" WHERE "_provisa_source"."payment_type" = 1) AS "taxi_trips" ORDER BY "trip_id" ASC LIMIT $1
  ```

  Every captured statement and the pgbench script made from it are in `raw.json` under `statements`.
- **Provisa side.** The bench's compiled load generator (`loadgen.rs`) sends the GraphQL request over HTTP/1.1 keep-alive, one connection a client.
- **Same rows.** Before any timing, each side's rows for each role and size were compared with PostgreSQL's own rows for that role (`configurations.truth_sql`). The raw side's rows were read through the captured statement, Provisa's through its answer. All 6 checks passed.
- Each step: 2 s warm-up, then a 5 s window. 3 rounds of every case. A figure is the median of the 3 rounds. CPU is read from each part's cgroup over the window: the client (pgbench's container or the load generator), Provisa and PostgreSQL.

## Tables

"Difference" is Provisa less raw. At one client it is the time Provisa adds to a request. At 16 and 64 clients it also includes time requests spend waiting for each other, so it is labelled as including queueing and is not added time. "Provisa share" is Provisa's requests a second as a share of the raw side's. CPU is in ms per request. "Limited by" names a part that used 90% or more of its CPUs in the window.

### Role without rules (`org_admin`)

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Raw req/s | Provisa req/s | Provisa share | Errors raw / Provisa | Raw CPU ms: client, PostgreSQL | Provisa CPU ms: client, Provisa, PostgreSQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.10 / 0.14 | 0.19 / 0.27 | +0.08 / +0.13 (added) | 8,846 | 5,182 | 59% | 0 / 0 | 0.018, 0.067 | 0.017, 0.212, 0.074 | -; - |
| 1 | 16 | 0.47 / 0.70 | 0.58 / 3.59 | +0.11 / +2.89 (under load, queueing included) | 33,515 | 18,150 | 54% | 0 / 0 | 0.024, 0.119 | 0.021, 0.220, 0.116 | postgresql; provisa |
| 1 | 64 | 1.88 / 2.67 | 1.75 / 7.85 | -0.14 / +5.19 (under load, queueing included) | 33,402 | 20,617 | 62% | 0 / 0 | 0.027, 0.120 | 0.021, 0.194, 0.123 | postgresql; provisa |
| 100 | 1 | 0.19 / 0.27 | 0.39 / 0.57 | +0.21 / +0.30 (added) | 4,819 | 2,354 | 49% | 0 / 0 | 0.033, 0.147 | 0.026, 0.338, 0.167 | -; - |
| 100 | 16 | 1.06 / 1.61 | 1.60 / 3.46 | +0.54 / +1.85 (under load, queueing included) | 14,922 | 8,507 | 57% | 0 / 0 | 0.045, 0.268 | 0.032, 0.450, 0.245 | postgresql; provisa |
| 100 | 64 | 4.27 / 7.37 | 6.51 / 14.34 | +2.23 / +6.97 (under load, queueing included) | 14,798 | 8,797 | 59% | 0 / 0 | 0.048, 0.270 | 0.034, 0.454, 0.258 | postgresql; provisa |
| 1,000 | 1 | 0.91 / 1.07 | 1.81 / 2.29 | +0.90 / +1.22 (added) | 1,054 | 534 | 51% | 0 / 0 | 0.283, 0.853 | 0.055, 1.379, 0.890 | -; - |
| 1,000 | 16 | 6.23 / 11.40 | 8.54 / 14.22 | +2.31 / +2.82 (under load, queueing included) | 2,513 | 1,663 | 66% | 0 / 0 | 0.302, 1.592 | 0.074, 2.113, 1.472 | postgresql; provisa |
| 1,000 | 64 | 16.53 / 54.58 | 33.37 / 52.26 | +16.84 / -2.32 (under load, queueing included) | 2,488 | 1,821 | 73% | 0 / 0 | 0.314, 1.608 | 0.089, 2.196, 1.539 | postgresql; provisa |

### Role with a row rule and a mask (`card_analyst`)

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Raw req/s | Provisa req/s | Provisa share | Errors raw / Provisa | Raw CPU ms: client, PostgreSQL | Provisa CPU ms: client, Provisa, PostgreSQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.11 / 0.15 | 0.18 / 0.27 | +0.07 / +0.13 (added) | 8,240 | 5,162 | 63% | 0 / 0 | 0.017, 0.075 | 0.016, 0.212, 0.078 | -; - |
| 1 | 16 | 0.51 / 0.76 | 0.55 / 3.49 | +0.04 / +2.73 (under load, queueing included) | 30,734 | 17,784 | 58% | 0 / 0 | 0.024, 0.130 | 0.021, 0.225, 0.126 | postgresql; provisa |
| 1 | 64 | 2.10 / 2.96 | 1.87 / 8.02 | -0.23 / +5.06 (under load, queueing included) | 30,053 | 19,638 | 65% | 0 / 0 | 0.027, 0.133 | 0.021, 0.204, 0.133 | postgresql; provisa |
| 100 | 1 | 0.19 / 0.28 | 0.38 / 0.54 | +0.19 / +0.27 (added) | 4,922 | 2,473 | 50% | 0 / 0 | 0.030, 0.151 | 0.025, 0.320, 0.171 | -; - |
| 100 | 16 | 1.10 / 1.69 | 1.53 / 3.96 | +0.43 / +2.27 (under load, queueing included) | 14,387 | 8,922 | 62% | 0 / 0 | 0.043, 0.278 | 0.031, 0.435, 0.255 | postgresql; provisa |
| 100 | 64 | 4.40 / 7.28 | 6.03 / 13.36 | +1.63 / +6.08 (under load, queueing included) | 14,337 | 9,292 | 65% | 0 / 0 | 0.046, 0.279 | 0.034, 0.437, 0.268 | postgresql; provisa |
| 1,000 | 1 | 0.90 / 0.97 | 1.73 / 2.29 | +0.83 / +1.32 (added) | 1,079 | 556 | 52% | 0 / 0 | 0.249, 0.854 | 0.057, 1.281, 0.903 | -; - |
| 1,000 | 16 | 6.06 / 12.81 | 9.29 / 13.55 | +3.23 / +0.74 (under load, queueing included) | 2,515 | 1,766 | 70% | 0 / 0 | 0.294, 1.590 | 0.072, 1.950, 1.487 | postgresql; - |
| 1,000 | 64 | 16.84 / 54.85 | 30.97 / 50.09 | +14.13 / -4.77 (under load, queueing included) | 2,483 | 1,950 | 79% | 0 / 0 | 0.302, 1.611 | 0.087, 2.045, 1.540 | postgresql; provisa |

## Reading the tables

- **At one client** Provisa adds 0.07 to 0.08 ms at 1 row, 0.19 to 0.21 ms at 100 rows and 0.83 to 0.90 ms at 1,000 rows. That is HTTP, the GraphQL request, the access checks and writing the JSON answer. Nothing limited either side: the raw client used at most a third of a CPU, PostgreSQL under one CPU, and Provisa at most 1.2 CPUs.
- **Under load** the two sides hit different limits on the same number of CPUs. The raw side is limited by PostgreSQL's 4 threads. The Provisa side is limited by Provisa's own 4 threads, with PostgreSQL at 2.1 to 2.8 of its 4. So the share under load compares Provisa's CPU per request with PostgreSQL's, not the time Provisa adds.
- **Medians under load** can be lower on the Provisa side (1 row at 64 clients). Probably because Provisa sends PostgreSQL fewer statements at once than the 64 raw connections do, so each waits less inside PostgreSQL (inferred: PostgreSQL used 2.6 of its 4 threads on the Provisa side and all 4 on the raw side; the statements running at once were not counted). Its 95th percentile is higher, which fits requests queueing in Provisa instead. At 1,000 rows and 64 clients the raw 95th percentile is the higher of the two.
- **The row rule and the mask cost nothing measurable.** At one client `card_analyst`'s added time is no higher than the role without rules' at every size. Its requests a second are within 3% of that role's at 1 and 100 rows, and 4% to 7% higher at 1,000 rows.

## Differences between the two sides

- **Connections to PostgreSQL.** Each raw client holds one connection. Provisa's four workers held 132, 144 and 168 connections to the bench database during the first round of the 1-row reads (at 1, 16 and 64 clients) and 40 in every later window, whatever the client count. These counts include idle pool connections; why the first round held more was not looked into. The bench PostgreSQL allows 1,000 connections, so neither side was refused one.
- **Client work.** pgbench parses each result into libpq's structures; the load generator only reads the bytes. At 1,000 rows pgbench used about 0.3 ms of CPU a request against the load generator's 0.06 to 0.09 ms. Neither client was near its 6 threads.
- **Value types.** pgbench binds the value as text and PostgreSQL infers its type. Provisa's driver may send it typed. The plans of the two sides were not compared.
- **One machine.** Both sides ran on the same VM, data and PostgreSQL, one after the other for each case, so the cache was warm for both.

## Not in this run

The second part of the job, MySQL, SQL Server and Oracle as direct sources and PostgreSQL as the engine, needs `perf/direct-sources-through-rust`, which is not on `release/v0.1.0-alpha.518` yet.

## Repeating it

```bash
demo/named/perf/bench/timing.sh --ref 33577d13b8f582c955f8cb88b12fdb44e354671f --stages raw --machine n2-standard-32
python demo/named/perf/bench/raw_bench.py tables RESULTS/fetched/out/raw/raw.json
```
