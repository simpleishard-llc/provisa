# Nested GraphQL reads with and without an index on the child keys: Provisa against Hasura, 2026-12-14 (REQ-2396, REQ-2404)

The nested comparison of [2026-12-13](nested-hasura-2026-12-13-after.md) was run again on one VM, twice over. The first half has an index on each column a relationship reads its children by. The second half runs on the same database with those indexes dropped. Hasura's documentation advises adding them. Many users read a database they may not change, so the second half is the database they are given.

Every number below comes from `nested-hasura/2026-12-14-index/tables.md`, which `nested_rounds.py` writes from the JSON files in that directory.

## What was run

- Provisa at a34fa77d44, the tip of `release/v0.1.0-alpha.518` on 2026-12-14. It holds every change this run depends on: e254a25f5d, 803315edb0, 0bf4c2d7ac, 262d56fba5, eeec3ebfbd, 138206c723 and a88fbfef7a (each checked with `git merge-base --is-ancestor`). Hasura v2.51.9. PostgreSQL 16.
- The VM cloned bench commit 51d4e24155: the release tip plus the bench's own files, with no change under `provisa/`, `rust/`, `pyproject.toml` or `uv.lock`. Before the first timed round two bench files were replaced on the VM with their versions in caec95a770 and 6a42fcf03e: the warm-up of a form without an index runs once, and a row is counted with or without a space before the colon. The smoke runs used the earlier files.
- One n2-standard-32 Spot VM in us-east1-b (Intel Cascade Lake, 2.80 GHz, 32 threads, 135 GB). PostgreSQL has 2 cores (4 threads), the product under test 2 cores (4 threads) and 16 GB, the load generator 3 cores. Provisa runs 4 workers. The table by CPUs gives the product 1 to 8 threads, PostgreSQL 14 and the load generator 8.
- Data: 265 zones and 2,964,624 trips (TLC, January 2024). For the many-parents table, 200,000 parents with 3 children each (600,000 children), read by a range of an indexed `rank` column.
- Both products run on their normal settings. These bench settings differ from the defaults: Provisa's audit log and tracing are off, its default row limit is 1,000,000, the bench tables are not replicated, and the caller has no restrictions. Hasura keeps its default logs.
- Provisa reads the indexes from PostgreSQL's catalog, as it does for any source. Nobody tells it which indexes exist. Neither product is told that any were dropped.
- With the indexes: `taxi_trips_pickup_zone_id_idx`, `bench_zone_time` (pickup zone, pickup time, trip), `bench_dropoff` and `bench_children_of_parent_idx`, beside the primary keys. Without them, those four are dropped after the load and statistics are taken again. The primary keys and `bench_parents (rank)` stay.
- A request has 30 seconds. A request still open after 30 seconds is a timeout and counts in its step. A percentile that falls among the timeouts is shown as "over 30 s". Before the next step starts, PostgreSQL is told to stop the requests that were given up.
- Before each table, both products' answers to a sample of draws of every form and size are compared. Every form was compared on both databases except `parents_children_200000` without the index, where Hasura gave no answer in 120 seconds. In the timed windows each request's row count is compared between the products.
- The plan of each statement both products sent, run once alone with `EXPLAIN (ANALYZE, BUFFERS)`, is in `nested-hasura/2026-12-14-index/plans/`. A statement that ran past 30 seconds has its plan without times.

### Rounds

| Run | Database | What | Window |
|---|---|---|---|
| indexed-1 | indexed | every form, size and client count, the plans, the read-only role | 2.5 s, warm-up 1.5 s |
| no-index-1 | no index | the same | sized to the request, warm-up 1.5 s |
| indexed-wide | indexed | the many parents and their plans, `zone_aggregate_1` five times, pool sizes | 2.5 s |
| no-index-wide | no index | the many parents and their plans | sized to the request |
| indexed-2, indexed-3 | indexed | every form, size and client count | 1.5 s, warm-up 1 s |
| scaling-1 | indexed | the table by CPUs | 1.5 s, warm-up 1 s |

The VM stops after four hours, so not everything planned fit. The database without the index has one round, and the table by CPUs has one round. A second table by CPUs started and was cut off. The spread shown for the indexed forms covers rounds with two different windows.

To repeat it:

```bash
demo/named/perf/bench/timing.sh --ref SHA --stages nested-index --machine n2-standard-32
```

## What it shows

- **With the indexes.** Provisa is level with or ahead of Hasura on both p50 and requests a second in 33 of 34 cases with 1 client, 32 with 16 and 31 with 64. The cases behind are `zone_trips_100` and `two_lists_100` with 64 clients, `zone_aggregate_1000` with 16, and the mix with values written in the query text.
- **Without the indexes.** Provisa is level or ahead in 12 of 34 cases with 1 client, 8 with 16 and 9 with 64.
- **Why Provisa loses without the index.** When Provisa does not find an index on the child key, it reads all the children in one statement, sorts them by parent and keeps the first rows of each. That reads the whole trips table even for one zone. For `zone_trips_1` the statement takes 474 ms alone. Hasura reads per parent row. With the order on the trips' primary key, PostgreSQL walks that key until it finds the zone's first trip, in 0.18 ms. So `zone_trips_1` takes 274 ms in Provisa and 0.93 ms in Hasura. The same holds for `two_lists`, `three_levels` and the ordered `zone_trips` sizes.
- **Where Hasura gives no answer.** When the order is not the primary key, Hasura's per-row read scans the trips table once for each parent. `zones_few_2500` and `zones_page_200` with 16 and 64 clients, and the many parents from 2,000 up, time out at 30 seconds in Hasura. Provisa answers `zones_few_2500` in 2,240 ms with 1 client, `zones_page_200` in 313 ms and all 200,000 parents in 1,337 ms.
- **Forms that do not read children by those keys.** `trip_zone` (child to parent) and `parent_filter` are the same on both databases.
- **Provisa's failures without the index.** With 64 clients, Provisa answered 13 requests with HTTP 500 across `two_lists_1000`, `child_filter_1000`, `child_filter_10000` and the mix. All of them came from a step in which other requests also reached 30 seconds. The server's wait for a pooled connection is also 30 seconds, so these are probably requests that waited that long for a connection. Provisa's log was not kept, so the cause is inferred.
- **The many parents, indexed.** Provisa answers 1 parent in 0.25 ms and Hasura in 10.8 ms with 1 client, while Hasura takes 1.73 ms for 20 parents. The 10.8 ms is the first step Hasura played after it started, and in the smoke run it was 9.4 ms with PostgreSQL using 15 ms of CPU a request. The statement alone takes 0.25 ms. The cause was not found.
- **The 18 cases slower on 2026-12-13.** Provisa's requests a second are now above the 2026-12-13 figure in 17 of the 18 cases and above the earlier "before" in 15. The cases below "before" are `zone_trips_10000` with 16 and 64 clients (26.7 and 26.0 against 28) and `child_filter_1` with 16 clients (917 against 1,073, with rounds from 710 to 1,028).
- **`zone_aggregate_1` five times.** With 16 clients, 16,382 requests a second (15,392 to 17,128). On 2026-12-13 it was 13,993, and before that 15,732.
- **Pool size, PostgreSQL on 4 threads.** With 16 clients a pool of 5, 10 or 20 connections a worker makes no difference outside the spread. With 64 clients a pool of 20 raises `two_lists_100` from 654 (pool 5) to 814 requests a second and `zone_trips_1000` from 183 to 208, and lowers their p50. The requests a second of `zone_trips_1` and `zones_few_2500` do not change. The default is 10.
- **A role that may only read.** The role `bench_reader` is not a superuser, owns no table, belongs to no role and has only SELECT on the tables. Provisa sent the same SQL as that role as it sends as the tables' owner, for `zone_trips_100`, `two_lists_100` and `zones_few_2500`, on both databases. With the indexes the SQL reads children per parent row; without them it reads them grouped. Provisa therefore reads the index facts as a role that may only read.

## Open questions

- Hasura's 10.8 ms for one parent in the first step after its start.
- Whether the HTTP 500 answers are pool waits. A run that keeps Provisa's log would show it.
- Without the index Provisa reads every child to answer one parent. A per-row read with the order on the primary key, as Hasura does, would answer the ordered single-parent forms in under a millisecond. Whether Provisa should choose that form when the order is on an indexed column of the child is a product decision.
