# What Provisa adds on the direct path with kept plans: the source and Provisa on the same data, TPC-H at scale factor 1, 2026-12-19 (REQ-2396, REQ-2404)

The 2026-12-18 routing run (`routing-2026-12-18.md`) found that Provisa added 4.3 to 5.1 ms at the median to a single-source query, against a claim of under 1 ms. Two changes followed. The first cut the work a warm direct pgwire read repeats on every request. The second serves a repeated pgwire statement from its kept plan, so a hit skips governance and routing and is audited the same. This run repeats the single-source group of the 2026-12-18 run on the same kind of host, at a commit that holds both changes. Every number below comes from `routing/2026-12-19/routing-sf1.json.xz`, which `routing_bench.py tables` turns into these tables.

## Which claims the numbers carry

On the three point lookups (S1 to S3) the claim now holds. At one client Provisa added 0.78 to 0.80 ms over the source, and every 95% interval sits below 0.84 ms. S5, a 25-group aggregate, came in at 0.95 ms [+0.80, +1.10].

The two scans of 150,000 customers still miss it. Provisa added 1.26 ms [+1.01, +1.83] on S4 and 1.55 ms [+0.90, +1.68] on S6, which is 5% and 8% of the query's time through Provisa.

Over the six queries the median added time was +0.87 ms at one client, against +4.83 ms on 2026-12-18. At 8 clients it was +4.69 ms, against +30.43 ms.

Routing did not change. Provisa's EXPLAIN named the direct route for all six queries and the run found no route problem. During Provisa's steps the other source ran no statement for the query, with one exception: three statements on sales during S5's steps, the same count seen on supply during S6 on 2026-12-18. All 12 answer checks matched. No request failed.

## The run against 2026-12-18

Both runs used an n2-standard-16 Spot VM (Intel Cascade Lake, 2.80 GHz, 8 physical cores) with the same split of cores. They were two different VMs.

| Query | Clients | Source p50 ms, 12-18 | Source p50 ms, 12-19 | Provisa p50 ms, 12-18 | Provisa p50 ms, 12-19 | Added p50 ms, 12-18 | Added p50 ms [95%], 12-19 |
|---|---|---|---|---|---|---|---|
| S1 | 1 | 0.18 | 0.12 | 5.04 | 0.91 | +4.86 | +0.79 [+0.74, +0.83] |
| S2 | 1 | 0.17 | 0.12 | 4.45 | 0.90 | +4.28 | +0.78 [+0.76, +0.81] |
| S3 | 1 | 0.24 | 0.13 | 5.08 | 0.93 | +4.84 | +0.80 [+0.74, +0.83] |
| S4 | 1 | 30.97 | 22.75 | 35.57 | 24.02 | +4.59 | +1.26 [+1.01, +1.83] |
| S5 | 1 | 3.30 | 2.11 | 8.12 | 3.06 | +4.82 | +0.95 [+0.80, +1.10] |
| S6 | 1 | 24.05 | 17.35 | 29.14 | 18.91 | +5.08 | +1.55 [+0.90, +1.68] |
| S1 | 8 | 0.46 | 0.32 | 38.07 | 7.33 | +37.61 | +7.00 [+6.84, +7.09] |
| S2 | 8 | 0.45 | 0.33 | 35.60 | 7.38 | +35.15 | +7.05 [+6.81, +7.13] |
| S3 | 8 | 0.51 | 0.38 | 45.08 | 7.48 | +44.57 | +7.10 [+6.97, +7.21] |
| S4 | 8 | 196 | 142 | 188 | 144 | -7.78 | +2.38 [-3.64, +7.52] undecided |
| S5 | 8 | 19.26 | 16.49 | 44.97 | 16.63 | +25.71 | +0.14 [+0.03, +0.28] |
| S6 | 8 | 155 | 107 | 144 | 107 | -10.59 | +0.38 [-4.18, +4.51] tie |

Every 2026-12-19 difference without a verdict is "behind": Provisa is slower than the source by an amount its interval excludes from zero.

### Provisa's CPU a request

| Query | Requests, 12-18 | Requests, 12-19 | Provisa CPU ms a request, 12-18 | Provisa CPU ms a request, 12-19 |
|---|---|---|---|---|
| S1 | 7,839 | 40,581 | 5.93 | 1.06 |
| S2 | 8,357 | 40,805 | 5.57 | 1.04 |
| S3 | 7,045 | 39,857 | 6.61 | 1.08 |
| S4 | 1,362 | 1,951 | 10.06 | 3.16 |
| S5 | 6,257 | 16,387 | 6.50 | 1.33 |
| S6 | 1,760 | 2,631 | 9.92 | 3.03 |

Requests count warm-up, timed and failed requests over all 6 steps of a query (3 rounds, 2 client counts), and the CPU is Provisa's over those steps.

## Reading the tables

Part of the change is the host. This VM's sources took 27% to 46% less time than the 2026-12-18 VM's (S1 0.12 against 0.18 ms, S4 22.75 against 30.97 ms). Provisa's CPU a request fell by a factor of 3 to 6 (S1 5.93 to 1.06 ms), and its added time at one client by about the same factor. A host a third faster accounts for a small share of that.

At one client Provisa's CPU on a point lookup was 0.87 ms a request, close to the 0.78 to 0.80 ms it added. At 8 clients it still answered only about 960 point lookups a second, the same rate as at one client. The 7 ms at 8 clients is therefore requests waiting their turn. At 1.2 to 1.3 ms of CPU a request, that rate keeps about 1.2 to 1.3 of Provisa's 2 cores busy; where the rest of the second core goes was not measured.

On the scans (S4, S6) and the aggregate (S5), the source is the limit at 8 clients and the two sides are within 2.4 ms of each other.

Both changes went into this run together, so it cannot say how much of the drop each one gives.

## What was run

Provisa ran at 7cbc21b45b, which serves a repeated pgwire statement from its kept plan and includes the direct-path CPU change (0d4005e1e0). The 2026-12-18 run was at 64aeefb00e, which holds neither.

The host was one n2-standard-16 Spot VM in us-east1-b, split into whole cores as on 2026-12-18:

| Part | Cores | Memory |
|---|---|---|
| system | 1 | |
| sales (PostgreSQL) | 1 | 8 GB |
| supply (PostgreSQL) | 1 | 8 GB |
| Trino and its Flight proxy | 2 | 20 GB |
| Provisa | 2 | 8 GB |
| clients | 1 | |

The VM was deleted after the run. The instance and disk lists read back afterwards hold no VM or disk of it.

The data was TPC-H at scale factor 1 from DuckDB's dbgen, split across the two PostgreSQL databases with primary keys only. `routing_bench.py run` played only the single-source group, on two arms. The source arm sent each query straight to its database with psycopg. The Provisa arm sent it to Provisa on the Trino engine, with nation and region `hot: false`, over pgwire with psycopg. Both send every statement unprepared in the extended protocol. Replicas and materialized views were off.

Each step was 2 s untimed, then 5 s timed, at 1 and 8 clients for 3 rounds. A client is its own process with one connection. A figure is the median of the 3 rounds, and each difference carries its 95% interval and verdict from `margin.py`.

## Not in this run

The Trino arm, the cross-source group and the hot-table group were not run, and the second Provisa server (hot tables on) was not started. Their latest figures are in `routing-2026-12-18.md`. The run did not split the drop between the two changes, and did not profile where Provisa's CPU goes on a kept-plan hit. No run on the 16-core split of `engine_bench.py`.

## Repeating it

The command below runs all three groups with this run's split of cores. This run used a short wrapper around `routing_bench.py` that set `ARMS_OFF` to the single-source group on the source and Provisa arms and skipped the hot-tables server. The second command prints this run's tables.

```bash
PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/routing_bench.py run --out ~/out/direct-sf1 --scale 1 \
  --sales-cores 1 --supply-cores 1 --engine-cores 2 --provisa-cores 2 --harness-cores 1 \
  --engine-mem 20g --source-mem 8g --provisa-mem 8g
.venv/bin/python demo/named/perf/bench/routing_bench.py tables demo/named/perf/bench/results/routing/2026-12-19/routing-sf1.json.xz
```
