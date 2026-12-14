# Competitor timing: the compiled request path against four GraphQL engines (2026-12-13)

Requirements REQ-2403, REQ-2404 and REQ-2396. The earlier run is `competitor-timing-2026-12-11.md`. Internal analysis.

## Answers

- **REQ-2403 is met for flat reads and missed for nested ones.** On `trips_1`, `trips_10` and `trips_100`, uncached, Provisa beats the median of Hasura, PostGraphile and Apollo + Prisma in both p50 and requests a second, and it has the lowest p50 of all five products. On `zone_trips_1`, `zone_trips_10` and `zone_trips_100` it is 3 to 4 times slower than that median and serves a quarter to a half of its requests.
- **REQ-2404's target (under 1 ms of CPU a request on `trips_1`) is met.** Provisa uses 0.16 ms with the audit log off and 0.29 ms with it on, plus 0.06 and 0.14 ms in PostgreSQL. Only HTTP GraphQL was timed here.
- **Against 2026-12-11**, Provisa's `trips_1` p50 went from 5.1 to 0.7 ms and its best step from 478 to 8,457 requests a second, where the load generator was the limit. Hasura, which did not change, moved from 1.1 to 1.5 ms and from 3,557 to 3,374.
- **Why nested reads miss.** The compiled path refuses every nested read with "its rows may not fit one batch" (`_check_plan`, `provisa/api/http_graphql.py`), so Python serves it. A limit on the root list does not change that. A role with a row cap gets an outer LIMIT and is compiled: in a small trial such a role read the one-row nested form in 0.42 ms.
- **At 100,000 rows** Provisa is behind Hasura and Constellation. Those reads exceed the compiled path's 65,536-row batch and are also served by Python.
- **Constellation** is faster than Hasura on almost every read, and leads Provisa on every nested one and on `trips_100000`.

## How to read this

- Every product had the same 4 logical CPUs (2 physical cores), the same 16 GiB limit and the same database. Provisa ran 4 workers in every run here, one a logical CPU.
- "Lean" turns off what can be turned off. For Provisa that is the query audit log (`audit.query_log`) and telemetry. The other products keep no audit log, so audit off is the like-for-like figure and audit on is the default install. Each table says which it was.
- A star marks a step limited by the load generator: the product could have served more.
- Figures from two VMs are compared only where Hasura is the control: before and after, and lean beside observed.

| Run | Commit | Provisa audit log | VM |
|---|---|---|---|
| Lean timing and mix | `98024e2bd4` | off | `provisa-bench-timing-20261212-231703` |
| Observed timing and mix | `f94081a63b` | on, telemetry exported | `provisa-bench-timing-20261213-060912` |
| Both roles | `75962d22a5` | off and on | `provisa-bench-timing-20261213-020349` |
| PostgreSQL-built JSON | `e5305a30a9` | off | `provisa-bench-timing-20261213-003202` |
| Feature costs: Provisa, Hasura, Constellation | `75962d22a5` | by configuration | `provisa-bench-timing-20261213-040836` |
| Feature costs: PostGraphile, Apollo | `f94081a63b` | - | `provisa-bench-timing-20261213-060104` |

The commits differ only in the benchmark's own code; the product is main at `ed0a36daee`. Every VM was a Spot `n2-standard-16` (Intel Cascade Lake, us-east1-b), as on 2026-12-11, deleted by its run. Data: the TLC yellow-cab trips of 2024-01, 2,964,624 rows. Raw results are in `competitor-timing/2026-12-13/`.

Versions: Hasura `v2.51.9`, PostGraphile `5.2.2`, Apollo Server `5.5.4` with Prisma `7.10.1`, PostgreSQL `16.16`, and Constellation `0.8.2` (`nhost/constellation:0.8.2@sha256:bcd69e028a8eb1c889019ebb02db27f837c6a4cb5553b84beac678418235854c`), which reads the Hasura metadata already in the bench.

**Same rows.** Before timing, every form's answer was compared across the five products, and all were equal. Constellation served every case; there is none to list. Its edition has no query log and no OpenTelemetry settings, so "observed" adds nothing to it.

## Before and after, lean

Uncached, warm p50 in ms and requests a second at the best step. Provisa: audit off, 4 workers.

| Form | Provisa p50 before | Provisa p50 now | Hasura p50 before | Hasura p50 now | Provisa req/s before | Provisa req/s now | Hasura req/s before | Hasura req/s now |
|---|---|---|---|---|---|---|---|---|
| trips_1 | 5.1 | 0.7 | 1.1 | 1.5 | 478.2 | 8,456.6* | 3,557.2 | 3,373.9 |
| zone_trips_1 | 7.0 | 6.0 | 1.3 | 1.5 | 363.0 | 511.5 | 2,338.5 | 2,110.9 |
| trips_10 | 5.6 | 0.7 | 1.2 | 1.4 | 473.6 | 8,241.2* | 3,380.5 | 3,076.6 |
| zone_trips_10 | 6.9 | 5.8 | 1.4 | 1.6 | 357.1 | 487.8 | 2,145.2 | 1,975.4 |
| trips_100 | 6.3 | 1.0 | 1.6 | 1.7 | 398.0 | 7,665.2* | 3,356.2 | 3,191.8 |
| zone_trips_100 | 8.5 | 7.6 | 2.1 | 2.4 | 320.5 | 433.4 | 2,234.1 | 2,208.2 |
| trips_1000 | 12.2 | 2.2 | 5.4 | 5.9 | 185.0 | 2,206.9 | 789.0 | 774.9 |
| zone_trips_1000 | 18.4 | 16.6 | 9.6 | 10.0 | 155.8 | 194.8 | 310.5 | 307.5 |
| trips_10000 | 69.3 | 15.9 | 42.2 | 41.7 | 31.1 | 227.4 | 83.4 | 81.9 |
| zone_trips_10000 | 175.0 | 173.8 | 146.3 | 147.0 | 20.4 | 20.0 | 18.5 | 17.8 |
| trips_100000 | 649.9 | 561.0 | 399.6 | 395.3 | 3.2 | 4.0 | 8.4 | 8.2 |
| zone_trips_100000 | 823.4 | 809.6 | 541.8 | 545.5 | 3.1 | 2.9 | 5.5 | 5.4 |

### The REQ-2403 target

The median is of Hasura, PostGraphile and Apollo + Prisma in the same run.

| Form | Median p50 | Provisa p50 | Median req/s | Provisa req/s | p50 met | req/s met |
|---|---|---|---|---|---|---|
| trips_1 | 1.50 | 0.74 | 2,761 | 8,457* | yes | yes |
| trips_10 | 1.42 | 0.74 | 2,392 | 8,241* | yes | yes |
| trips_100 | 1.91 | 1.00 | 964 | 7,665* | yes | yes |
| zone_trips_1 | 1.54 | 6.01 | 2,238 | 512 | no | no |
| zone_trips_10 | 1.56 | 5.83 | 1,975 | 488 | no | no |
| zone_trips_100 | 2.42 | 7.63 | 966 | 433 | no | no |

## Lean: latency

Uncached, one client, p50 / p95 / p99 in ms. Provisa: audit off, 4 workers.

| Form | Provisa (4 workers) | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.7 / 1.0 / 1.0 | 1.5 / 1.8 / 2.0 | 1.5 / 2.1 / 2.5 | 1.0 / 1.2 / 1.3 | 1.8 / 2.2 / 2.5 |
| zone_trips_1 | 6.0 / 7.2 / 8.1 | 1.5 / 1.9 / 2.0 | 1.2 / 1.5 / 2.4 | 1.0 / 1.3 / 1.4 | 1.6 / 1.8 / 2.3 |
| trips_10 | 0.7 / 1.0 / 1.4 | 1.4 / 1.7 / 1.9 | 1.2 / 1.5 / 2.3 | 1.0 / 1.2 / 1.3 | 1.5 / 1.8 / 2.6 |
| zone_trips_10 | 5.8 / 7.0 / 8.1 | 1.6 / 1.9 / 2.1 | 1.3 / 1.5 / 2.8 | 1.2 / 1.5 / 1.6 | 2.0 / 2.3 / 2.9 |
| trips_100 | 1.0 / 1.2 / 1.3 | 1.7 / 2.0 / 2.3 | 1.9 / 2.3 / 3.5 | 1.3 / 1.5 / 2.5 | 3.6 / 4.6 / 5.0 |
| zone_trips_100 | 7.6 / 9.1 / 10.5 | 2.4 / 2.8 / 2.9 | 2.3 / 2.7 / 3.9 | 1.9 / 2.2 / 2.7 | 6.4 / 7.3 / 7.4 |
| trips_1000 | 2.2 / 2.7 / 2.9 | 5.9 / 6.5 / 6.8 | 8.1 / 9.3 / 9.8 | 4.1 / 4.5 / 5.4 | 25.7 / 29.7 / 47.5 |
| zone_trips_1000 | 16.6 / 17.7 / 19.3 | 10.0 / 10.4 / 10.8 | 11.9 / 12.8 / 14.3 | 8.2 / 8.8 / 9.7 | 47.6 / 50.6 / 51.5 |
| trips_10000 | 15.9 / 16.3 / 16.6 | 41.7 / 43.0 / 44.6 | 70.6 / 73.1 / 103.1 | 29.5 / 31.3 / 31.4 | 254.0 / 290.5 / 294.2 |
| zone_trips_10000 | 173.8 / 177.1 / 179.4 | 147.0 / 149.6 / 150.1 | 162.3 / 165.7 / 167.6 | 134.6 / 136.1 / 137.1 | 1,897.3 / 1,929.7 / 1,936.0 |
| trips_100000 | 561.0 / 616.5 / 616.5 | 395.3 / 400.4 / 400.4 | 720.4 / 773.7 / 773.7 | 276.0 / 285.8 / 285.8 | 2,683.8 / 2,890.2 / 2,890.2 |
| zone_trips_100000 | 809.6 / 833.4 / 833.4 | 545.5 / 565.2 / 565.2 | 845.5 / 901.6 / 901.6 | 438.1 / 440.6 / 440.6 | 4,976.8 / 5,160.8 / 5,160.8 |

## Lean: throughput

Uncached, requests a second at the best of 1, 4, 16 and 64 clients (the client count in brackets). No step of this run had an error. Provisa: audit off, 4 workers.

| Form | Provisa (4 workers) | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 8,456.6 (64)* | 3,373.9 (16) | 2,760.6 (64) | 8,155.5 (64)* | 2,537.9 (16) |
| zone_trips_1 | 511.5 (16) | 2,110.9 (4) | 2,269.4 (16) | 7,752.8 (64)* | 2,237.5 (16) |
| trips_10 | 8,241.2 (16)* | 3,076.6 (16) | 2,391.8 (16) | 8,058.9 (64)* | 1,561.0 (16) |
| zone_trips_10 | 487.8 (16) | 1,975.4 (4) | 2,052.2 (16) | 6,163.6 (16) | 1,465.0 (16) |
| trips_100 | 7,665.2 (64)* | 3,191.8 (16) | 963.9 (16) | 4,684.0 (16) | 343.1 (4) |
| zone_trips_100 | 433.4 (16) | 2,208.2 (16) | 966.0 (16) | 2,051.5 (64) | 345.5 (16) |
| trips_1000 | 2,206.9 (64) | 774.9 (16) | 139.0 (4) | 742.4 (16) | 38.5 (1) |
| zone_trips_1000 | 194.8 (16) | 307.5 (16) | 144.6 (64) | 297.6 (64) | 41.4 (64) |
| trips_10000 | 227.4 (64) | 81.9 (16) | 14.4 (4) | 77.9 (16) | 4.0 (4) |
| zone_trips_10000 | 20.0 (16) | 17.8 (16) | 17.6 (64) | 17.0 (4) | 1.0 (4) |
| trips_100000 | 4.0 (16) | 8.2 (16) | 1.5 (4) | 8.0 (16) | 0.4 (1) |
| zone_trips_100000 | 2.9 (16) | 5.4 (16) | 1.5 (4) | 5.2 (16) | 0.1 (1) |

## Provisa's response cache

Audit off, 4 workers. No other product here has a response cache.

**Corrected 2026-12-13.** This table did not use a Redis server. Each worker kept its own cache in process (`PROVISA_REDIS_EMBEDDED=1` in the bench's test server), which is not shared between workers. It was also measured before cached reads were compiled, so its finding that a cached flat read of up to 1,000 rows is slower than reading the database no longer holds at one row. `trips_1` and `trips_100000` were measured again on Redis and are in the next table. The other rows are the first measurement and were not measured again.

| Form | p50 / p99, ms | Req/s (clients) |
|---|---|---|
| zone_trips_1 | 3.6 / 5.6 | 682.5 (16) |
| trips_10 | 3.6 / 6.3 | 682.8 (16) |
| zone_trips_10 | 3.6 / 5.6 | 670.1 (16) |
| trips_100 | 3.5 / 4.6 | 666.8 (16) |
| zone_trips_100 | 3.8 / 5.7 | 648.8 (16) |
| trips_1000 | 3.7 / 11.5 | 665.6 (16) |
| zone_trips_1000 | 3.6 / 4.8 | 623.8 (16) |
| trips_10000 | 5.6 / 7.3 | 511.2 (16) |
| zone_trips_10000 | 5.1 / 11.5 | 504.0 (16) |
| zone_trips_100000 | 17.7 / 18.8 | 157.6 (4) |

### Measured again on Redis

Redis 7.4.12 on the same host over loopback, a Spot `n2-standard-16`, 4 workers on 4 logical CPUs, audit off. "Before" is `59179bb3b9` and "after" is `26365f8f2b`, the same main with cached reads compiled. Each cell is p50 in ms / requests a second.

With this report's own load generator, to compare with its other tables:

| Form | Clients | First measurement, in-process cache | Before, in-process cache | Before, Redis | After, Redis |
|---|---|---|---|---|---|
| trips_1 | 1 | 3.58 / 270 | 3.24 / 301 | 3.16 / 308 | 0.49 / 1,967 |
| trips_1 | 16 | 20.2 / 688 | 18.0 / 787 | 16.9 / 800 | 1.72 / 8,761* |
| trips_100000 | 1 | 23.9 / 40 | 21.6 / 46 | 32.3 / 31 | 21.0 / 47 |
| trips_100000 | 16 | 109 / 135 | 91.9 / 147 | 165 / 93 | 144 / 110 |

With a compiled load generator, which is not the limit at one client and reaches further at 16:

| Form | Clients | Cached, before | Cached, after | Uncached, after |
|---|---|---|---|---|
| trips_1 | 1 | 3.13 / 311 | 0.096 / 7,366 | 0.14 / 6,697 |
| trips_1 | 16 | 17.9 / 802 | 0.22 / 27,013 | 0.39 / 22,473 |
| trips_100000 | 1 | 23.5 / 39 | 8.9 / 92 | 78 / 12 |
| trips_100000 | 16 | 166 / 93 | 149 / 104 | 530 / 23 |

- At 100,000 rows and 16 clients Redis is the limit: one answer is 15 MB and costs its single command thread about 9.6 ms. There the shared cache on Redis serves fewer requests (110 a second) than the in-process one did (135).
- The uncached `trips_100000` p50 of 561 ms in the tables above is out of date as well: both commits here read it in about 85 ms with the same load generator. The cause was not looked for, and the other products were not measured again.
- Redis over a network was not measured.
- 3,417,481 answers were each compared byte for byte with a copy whose rows were checked against PostgreSQL. None differed. The figures are in `competitor-timing/2026-12-13/cached-redis-tables.txt`.

## Cold

First request after a restart / the form's first compile after that, medians of 3, in ms. Provisa: audit off, 4 workers.

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 1,597.4 / 989.3 | 3.4 / 3.1 | 29.1 / 12.6 | 2.9 / 2.5 | 142.3 / 8.4 |
| zone_trips_1 | 1,792.5 / 1,008.8 | 3.4 / 3.4 | 29.4 / 20.5 | 3.0 / 3.1 | 144.4 / 23.9 |
| trips_10 | 2,104.1 / 189.4 | 3.5 / 3.1 | 29.1 / 12.9 | 3.0 / 2.7 | 143.4 / 8.0 |
| zone_trips_10 | 1,333.6 / 484.0 | 3.4 / 3.9 | 29.7 / 22.5 | 3.2 / 3.3 | 141.3 / 26.7 |
| trips_100 | 1,809.5 / 130.8 | 3.5 / 4.2 | 29.6 / 15.3 | 3.0 / 3.5 | 143.2 / 19.9 |
| zone_trips_100 | 1,193.0 / 464.0 | 3.5 / 4.7 | 29.1 / 23.6 | 3.0 / 3.8 | 143.0 / 34.0 |
| trips_1000 | 1,540.4 / 165.4 | 3.5 / 7.3 | 29.1 / 42.7 | 2.9 / 5.5 | 145.8 / 123.9 |
| zone_trips_1000 | 2,186.3 / 298.2 | 3.4 / 11.2 | 29.3 / 51.1 | 3.0 / 10.0 | 145.6 / 146.3 |
| trips_10000 | 2,271.0 / 405.5 | 3.4 / 44.1 | 29.0 / 130.3 | 2.8 / 32.1 | 142.2 / 407.2 |
| zone_trips_10000 | 2,350.0 / 601.2 | 3.3 / 161.9 | 28.7 / 234.3 | 2.8 / 155.6 | 143.1 / 2,094.3 |
| trips_100000 | 1,282.4 / 1,784.4 | 3.4 / 412.6 | 28.9 / 851.8 | 2.8 / 297.7 | 140.9 / 2,660.5 |
| zone_trips_100000 | 2,074.6 / 2,285.9 | 3.6 / 573.6 | 29.4 / 990.3 | 2.8 / 476.6 | 142.6 / 5,169.4 |

A stream of 200 distinct query shapes on one connection, so that each one is compiled:

| Product | p50, ms | p95, ms | p99, ms | Requests/s |
|---|---|---|---|---|
| Provisa | 49.1 | 167.0 | 271.5 | 20.2 |
| Hasura | 1.8 | 2.3 | 3.0 | 533.2 |
| PostGraphile | 4.8 | 8.6 | 10.5 | 191.5 |
| Constellation | 1.6 | 2.1 | 2.8 | 597.5 |
| Apollo + Prisma | 3.1 | 5.3 | 7.2 | 292.1 |

Provisa's first compile is the largest gap to the others in this report: 49 ms at p50 against 1.6 to 4.8 ms.

## Observed

Query log on and OpenTelemetry exported, for each product that has them. Uncached warm p50 / p99 in ms; requests a second at the best step. Provisa: audit on, 4 workers.

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.8 / 1.1; 4,438 | 1.3 / 1.6; 2,930 | 1.9 / 3.4; 1,625 | 1.0 / 1.3; 8,239* | 2.1 / 6.1; 1,329 |
| zone_trips_1 | 8.2 / 21.0; 344 | 1.5 / 2.1; 2,203 | 1.4 / 4.1; 1,440 | 1.1 / 1.6; 6,849 | 1.9 / 4.0; 1,156 |
| trips_10 | 0.7 / 1.1; 5,180 | 1.4 / 1.9; 2,564 | 1.4 / 3.8; 1,466 | 1.0 / 1.5; 8,248* | 2.1 / 4.1; 604 |
| zone_trips_10 | 7.6 / 14.0; 341 | 1.7 / 2.3; 2,038 | 1.5 / 3.9; 1,351 | 1.1 / 1.7; 6,279 | 2.9 / 5.7; 549 |
| trips_100 | 1.0 / 2.5; 4,326 | 1.7 / 2.4; 2,554 | 2.0 / 4.9; 778 | 1.3 / 2.3; 4,776 | 11.5 / 14.3; 114 |
| zone_trips_100 | 9.4 / 22.2; 282 | 2.6 / 3.2; 2,138 | 2.4 / 4.6; 764 | 1.8 / 2.8; 2,070 | 14.6 / 17.6; 109 |
| trips_1000 | 2.2 / 2.8; 1,298 | 6.0 / 6.7; 784 | 8.3 / 11.0; 131 | 3.9 / 4.5; 764 | 80.9 / 116.3; 12 |
| zone_trips_1000 | 18.9 / 32.1; 155 | 10.0 / 10.8; 307 | 12.0 / 13.2; 133 | 7.7 / 8.2; 305 | 109.7 / 126.8; 12 |
| trips_10000 | 21.0 / 23.6; 203 | 42.3 / 43.9; 81 | 72.1 / 109.7; 14 | 29.1 / 30.7; 80 | 816.6 / 870.0; 1 |
| zone_trips_10000 | 180.7 / 192.7; 20 | 148.2 / 149.8; 18 | 165.6 / 168.9; 18 | 132.9 / 135.6; 17 | 2,505.2 / 2,526.7; 1 |
| trips_100000 | 575.7 / 622.2; 4 | 404.8 / 413.6; 9 | 738.8 / 788.5; 1 | 275.2 / 284.5; 8 | 9,389.1 / 10,708.6; 0 |
| zone_trips_100000 | 848.2 / 890.4; 3 | 549.5 / 570.8; 6 | 849.8 / 895.7; 2 | 425.8 / 433.9; 6 | 12,330.1 / 12,785.8; 0 |

- Flat reads of 1 to 100 rows still beat the median of Hasura, PostGraphile and Apollo + Prisma; nested ones still miss it.
- The lean run was on another VM, so the two are compared only loosely: Hasura's p50 is within about 15% of its lean one. Provisa's small flat reads keep their p50 and serve roughly half to two thirds of the requests. Its small nested reads are 20 to 40% slower at p50, with a p99 of 14 to 22 ms.
- Apollo + Prisma finished no 100,000-row nested read inside the 8 s window, and only one client's flat ones, so its 0 means "fewer than one in two seconds". It did not answer the check that follows the 64-client step on `trips_100000`.
- One of Provisa's cached `trips_100000` answers at 16 clients ended before its last byte. The cause is not known. It is the only error in any step of either timing run.
- Three of Provisa's restarts hung on stop and were killed (issue #409, below); they were outside every timed window, and the starts after them were normal.

## Both roles, unrestricted beside restricted

The restricted role sees only some rows and is denied a column. How each product enforces that:

- **Provisa and Hasura**: built in and declared. Constellation reads Hasura's declaration.
- **PostGraphile**: PostgreSQL's own row policy and column grant.
- **Apollo + Prisma**: it has no access rules. Its figure is resolver code written by hand for this test.

In the unrestricted tables Hasura and Constellation run as admin, which bypasses their permission rules, while Provisa still runs its checks. Where a product drops a denied column from the schema instead of answering null, the request leaves it out; both roles of a product select the same columns. Provisa's restricted role has `full_results`, because a role without it is capped at 100 rows and no other product caps rows.

These figures come from a compiled load generator, so they are lower than the lean tables' and are not compared with them. CPU is per request.

### Flat reads, unrestricted

| Product | Access rules | Rows | p50 ms | p95 ms | Requests/s (clients) | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| Provisa, audit log off, 4 workers | its checks run | 1 | 0.14 | 0.19 | 25,255.8 (64) | 0.16 | 0.06 |
| Provisa, audit log off, 4 workers | its checks run | 10 | 0.19 | 0.28 | 19,952.5 (16) | 0.48 | 0.07 |
| Provisa, audit log off, 4 workers | its checks run | 100 | 0.28 | 0.44 | 11,602.0 (64) | 0.37 | 0.12 |
| Provisa, audit log off, 4 workers | its checks run | 1,000 | 1.49 | 1.96 | 2,236.6 (64) | 1.03 | 0.80 |
| Provisa, audit log off, 4 workers | its checks run | 10,000 | 12.49 | 13.93 | 225.5 (16) | 9.12 | 6.10 |
| Provisa, audit log off, 4 workers | its checks run | 100,000 | 532.03 | 542.71 | 4.0 (16) | 489.56 | 84.54 |
| Provisa, audit log on, 4 workers | its checks run | 1 | 0.16 | 0.21 | 9,322.3 (64) | 0.29 | 0.14 |
| Provisa, audit log on, 4 workers | its checks run | 10 | 0.18 | 0.25 | 9,186.8 (16) | 0.36 | 0.18 |
| Provisa, audit log on, 4 workers | its checks run | 100 | 0.35 | 0.47 | 7,332.5 (16) | 0.47 | 0.28 |
| Provisa, audit log on, 4 workers | its checks run | 1,000 | 1.49 | 2.19 | 1,979.1 (64) | 1.49 | 1.04 |
| Provisa, audit log on, 4 workers | its checks run | 10,000 | 12.69 | 14.05 | 215.9 (16) | 9.98 | 6.57 |
| Provisa, audit log on, 4 workers | its checks run | 100,000 | 534.90 | 563.52 | 4.0 (4) | 502.36 | 86.93 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 1 | 0.69 | 0.83 | 3,961.3 (4) | 0.58 | 0.06 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 10 | 0.72 | 0.88 | 3,880.9 (4) | 0.59 | 0.08 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 100 | 0.94 | 1.10 | 3,048.6 (4) | 0.61 | 0.29 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 1,000 | 3.06 | 3.38 | 910.5 (16) | 0.79 | 2.36 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 10,000 | 24.14 | 24.84 | 92.2 (16) | 2.76 | 22.57 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 100,000 | 238.01 | 244.30 | 9.2 (4) | 20.31 | 231.26 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 1 | 0.52 | 0.75 | 3,212.3 (64) | 0.59 | 0.05 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 10 | 0.49 | 0.57 | 2,703.4 (64) | 0.46 | 0.05 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 100 | 1.12 | 1.33 | 1,083.8 (16) | 1.11 | 0.16 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 1,000 | 6.30 | 7.79 | 162.0 (4) | 7.29 | 0.91 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 10,000 | 60.79 | 86.73 | 16.1 (4) | 80.95 | 8.11 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 100,000 | 669.03 | 679.05 | 1.5 (4) | 849.95 | 77.89 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 1 | 0.34 | 0.40 | 13,460.2 (64) | 0.35 | 0.08 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 10 | 0.37 | 0.43 | 12,066.2 (16) | 0.35 | 0.10 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 100 | 0.57 | 0.70 | 5,665.7 (64) | 0.44 | 0.29 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 1,000 | 2.58 | 2.97 | 876.0 (64) | 0.98 | 2.21 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 10,000 | 25.72 | 26.93 | 88.6 (16) | 5.05 | 23.93 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 100,000 | 248.95 | 256.33 | 8.8 (16) | 27.48 | 238.89 |
| Apollo Server + Prisma | its resolver adds no condition | 1 | 0.63 | 1.02 | 2,895.1 (64) | 0.79 | 0.11 |
| Apollo Server + Prisma | its resolver adds no condition | 10 | 0.77 | 0.91 | 1,725.4 (16) | 0.73 | 0.13 |
| Apollo Server + Prisma | its resolver adds no condition | 100 | 2.64 | 4.07 | 373.8 (4) | 3.32 | 0.30 |
| Apollo Server + Prisma | its resolver adds no condition | 1,000 | 23.32 | 27.04 | 41.7 (1) | 30.96 | 1.71 |
| Apollo Server + Prisma | its resolver adds no condition | 10,000 | 232.43 | 263.73 | 4.7 (16) | 363.75 | 14.26 |
| Apollo Server + Prisma | its resolver adds no condition | 100,000 | 2420.79 | 2564.92 | 0.4 (4) | 3729.97 | 142.84 |

### Flat reads, restricted

| Product | Access rules | Rows | p50 ms | p95 ms | Requests/s (clients) | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 1 | 0.15 | 0.21 | 23,983.5 (64) | 0.17 | 0.06 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 10 | 0.19 | 0.26 | 21,451.0 (64) | 0.37 | 0.07 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 100 | 0.31 | 0.45 | 11,983.4 (64) | 0.32 | 0.14 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 1,000 | 1.46 | 1.78 | 2,427.0 (64) | 0.97 | 0.81 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 10,000 | 12.08 | 13.01 | 245.4 (16) | 8.38 | 6.26 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 100,000 | 458.07 | 477.80 | 5.2 (16) | 418.73 | 87.27 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 1 | 0.17 | 0.23 | 8,871.1 (4) | 0.29 | 0.16 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 10 | 0.20 | 0.28 | 8,789.3 (16) | 0.38 | 0.25 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 100 | 0.31 | 0.47 | 7,701.1 (16) | 0.45 | 0.30 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 1,000 | 1.46 | 2.13 | 2,125.1 (64) | 1.43 | 1.06 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 10,000 | 12.25 | 13.87 | 234.1 (16) | 9.29 | 6.64 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 100,000 | 448.25 | 462.49 | 5.0 (16) | 407.01 | 88.95 |
| Hasura v2 Community Edition | built in, declared in its metadata | 1 | 0.74 | 0.95 | 3,796.5 (4) | 0.63 | 0.07 |
| Hasura v2 Community Edition | built in, declared in its metadata | 10 | 0.78 | 0.98 | 3,603.5 (4) | 0.63 | 0.09 |
| Hasura v2 Community Edition | built in, declared in its metadata | 100 | 1.01 | 1.24 | 2,881.8 (4) | 0.66 | 0.31 |
| Hasura v2 Community Edition | built in, declared in its metadata | 1,000 | 3.18 | 3.49 | 876.2 (16) | 0.84 | 2.41 |
| Hasura v2 Community Edition | built in, declared in its metadata | 10,000 | 24.95 | 25.64 | 88.9 (4) | 2.81 | 23.37 |
| Hasura v2 Community Edition | built in, declared in its metadata | 100,000 | 244.07 | 248.01 | 8.8 (4) | 20.69 | 236.97 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 1 | 0.75 | 1.00 | 2,027.6 (16) | 0.86 | 0.14 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 10 | 0.75 | 0.87 | 1,790.4 (16) | 0.70 | 0.15 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 100 | 1.36 | 1.65 | 890.8 (16) | 1.34 | 0.26 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 1,000 | 6.72 | 8.25 | 150.5 (4) | 7.72 | 1.04 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 10,000 | 63.05 | 91.51 | 15.6 (16) | 85.07 | 9.10 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 100,000 | 668.61 | 704.53 | 1.5 (4) | 854.56 | 86.16 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 1 | 0.35 | 0.41 | 13,367.7 (16) | 0.35 | 0.08 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 10 | 0.38 | 0.44 | 11,710.6 (16) | 0.35 | 0.10 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 100 | 0.69 | 0.82 | 4,676.1 (16) | 0.45 | 0.40 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 1,000 | 2.95 | 3.30 | 825.3 (64) | 1.01 | 2.53 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 10,000 | 26.42 | 27.62 | 86.1 (16) | 5.04 | 24.68 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 100,000 | 257.39 | 263.01 | 8.6 (16) | 26.50 | 245.71 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 1 | 0.67 | 1.08 | 2,737.2 (64) | 0.81 | 0.12 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 10 | 0.80 | 0.96 | 1,623.8 (64) | 0.76 | 0.15 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 100 | 2.67 | 4.08 | 383.2 (4) | 3.31 | 0.32 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 1,000 | 23.19 | 26.32 | 41.8 (1) | 30.78 | 1.72 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 10,000 | 232.05 | 266.97 | 4.7 (16) | 360.34 | 16.00 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 100,000 | 2483.73 | 2645.40 | 0.4 (1) | 3689.31 | 148.82 |

### Nested reads, unrestricted

| Product | Access rules | Rows | p50 ms | p95 ms | Requests/s (clients) | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| Provisa, audit log off, 4 workers | its checks run | 1 | 4.98 | 6.00 | 545.2 (16) | 4.99 | 0.51 |
| Provisa, audit log off, 4 workers | its checks run | 10 | 5.02 | 6.13 | 520.2 (16) | 4.99 | 0.54 |
| Provisa, audit log off, 4 workers | its checks run | 100 | 6.40 | 7.80 | 442.8 (16) | 5.95 | 1.21 |
| Provisa, audit log off, 4 workers | its checks run | 1,000 | 14.92 | 16.58 | 203.2 (16) | 11.13 | 5.04 |
| Provisa, audit log off, 4 workers | its checks run | 10,000 | 169.85 | 175.15 | 19.5 (16) | 67.00 | 116.75 |
| Provisa, audit log off, 4 workers | its checks run | 100,000 | 792.06 | 804.63 | 3.2 (16) | 607.16 | 254.79 |
| Provisa, audit log on, 4 workers | its checks run | 1 | 4.68 | 8.71 | 496.2 (16) | 5.29 | 0.61 |
| Provisa, audit log on, 4 workers | its checks run | 10 | 5.05 | 9.24 | 450.2 (16) | 5.59 | 0.71 |
| Provisa, audit log on, 4 workers | its checks run | 100 | 6.49 | 10.85 | 436.2 (16) | 12.43 | 3.26 |
| Provisa, audit log on, 4 workers | its checks run | 1,000 | 15.39 | 18.07 | 191.7 (16) | 12.40 | 5.46 |
| Provisa, audit log on, 4 workers | its checks run | 10,000 | 170.91 | 173.93 | 19.1 (16) | 69.92 | 117.29 |
| Provisa, audit log on, 4 workers | its checks run | 100,000 | 785.40 | 847.16 | 3.2 (16) | 604.43 | 263.92 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 1 | 0.88 | 1.10 | 3,120.4 (4) | 0.75 | 0.09 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 10 | 0.98 | 1.20 | 2,789.0 (4) | 0.76 | 0.18 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 100 | 1.62 | 1.88 | 2,372.8 (16) | 0.80 | 0.82 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 1,000 | 7.13 | 7.48 | 339.0 (4) | 1.23 | 5.98 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 10,000 | 128.02 | 130.45 | 19.0 (16) | 3.62 | 126.57 |
| Hasura v2 Community Edition | as admin: permission rules are bypassed | 100,000 | 385.31 | 396.11 | 5.7 (16) | 23.07 | 378.67 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 1 | 0.54 | 0.63 | 2,686.0 (64) | 0.49 | 0.07 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 10 | 0.64 | 0.71 | 2,345.6 (64) | 0.50 | 0.12 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 100 | 1.60 | 1.97 | 1,124.0 (16) | 0.99 | 0.63 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 1,000 | 9.24 | 10.37 | 164.7 (16) | 5.61 | 4.09 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 10,000 | 148.58 | 152.27 | 17.5 (16) | 72.14 | 97.11 |
| PostGraphile v5 | as the tables' owner: the row policy does not apply | 100,000 | 776.05 | 815.00 | 1.7 (4) | 772.79 | 197.91 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 1 | 0.39 | 0.45 | 10,970.8 (64) | 0.35 | 0.11 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 10 | 0.49 | 0.58 | 8,039.9 (64) | 0.41 | 0.18 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 100 | 1.14 | 1.27 | 2,172.6 (16) | 0.51 | 0.82 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 1,000 | 5.93 | 6.48 | 340.0 (16) | 1.10 | 5.47 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 10,000 | 121.35 | 123.03 | 19.0 (4) | 5.80 | 121.94 |
| Constellation (Nhost) | as admin: permission rules are bypassed | 100,000 | 382.05 | 390.46 | 5.8 (4) | 27.93 | 369.44 |
| Apollo Server + Prisma | its resolver adds no condition | 1 | 0.79 | 0.96 | 2,397.2 (64) | 0.59 | 0.27 |
| Apollo Server + Prisma | its resolver adds no condition | 10 | 1.26 | 1.39 | 1,405.0 (64) | 0.82 | 0.55 |
| Apollo Server + Prisma | its resolver adds no condition | 100 | 5.03 | 9.28 | 373.4 (4) | 3.82 | 2.65 |
| Apollo Server + Prisma | its resolver adds no condition | 1,000 | 44.91 | 46.90 | 43.0 (64) | 29.52 | 23.68 |
| Apollo Server + Prisma | its resolver adds no condition | 10,000 | 1874.55 | 1893.59 | 1.0 (4) | 361.15 | 1798.12 |
| Apollo Server + Prisma | its resolver adds no condition | 100,000 | 4874.57 | 4922.05 | 0.3 (4) | 4038.41 | 2663.69 |

### Nested reads, restricted

| Product | Access rules | Rows | p50 ms | p95 ms | Requests/s (clients) | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 1 | 4.74 | 5.80 | 542.6 (16) | 4.82 | 0.42 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 10 | 4.90 | 5.85 | 531.6 (16) | 4.84 | 0.51 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 100 | 6.36 | 8.08 | 481.2 (16) | 5.79 | 1.44 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 1,000 | 14.04 | 15.83 | 226.5 (64) | 9.71 | 5.68 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 10,000 | 150.57 | 155.28 | 21.1 (16) | 55.36 | 106.44 |
| Provisa, audit log off, 4 workers | built in, declared in its configuration | 100,000 | 657.09 | 676.46 | 4.1 (16) | 479.06 | 232.57 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 1 | 5.01 | 9.24 | 488.8 (16) | 5.57 | 0.71 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 10 | 5.12 | 9.15 | 491.8 (16) | 5.70 | 0.77 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 100 | 6.38 | 9.84 | 374.4 (64) | 6.13 | 1.54 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 1,000 | 14.97 | 17.91 | 214.7 (64) | 11.13 | 6.46 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 10,000 | 155.86 | 159.79 | 21.2 (16) | 58.67 | 114.76 |
| Provisa, audit log on, 4 workers | built in, declared in its configuration | 100,000 | 666.13 | 677.51 | 4.0 (16) | 490.05 | 246.38 |
| Hasura v2 Community Edition | built in, declared in its metadata | 1 | 0.92 | 1.11 | 2,964.8 (4) | 0.77 | 0.10 |
| Hasura v2 Community Edition | built in, declared in its metadata | 10 | 0.99 | 1.19 | 2,716.2 (4) | 0.77 | 0.19 |
| Hasura v2 Community Edition | built in, declared in its metadata | 100 | 1.84 | 2.04 | 1,825.4 (16) | 0.81 | 1.02 |
| Hasura v2 Community Edition | built in, declared in its metadata | 1,000 | 7.03 | 7.41 | 298.8 (4) | 1.08 | 6.09 |
| Hasura v2 Community Edition | built in, declared in its metadata | 10,000 | 114.27 | 115.61 | 20.0 (4) | 3.51 | 113.68 |
| Hasura v2 Community Edition | built in, declared in its metadata | 100,000 | 380.25 | 389.74 | 5.8 (16) | 23.65 | 373.28 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 1 | 0.79 | 0.94 | 1,688.0 (16) | 0.72 | 0.18 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 10 | 0.89 | 0.99 | 1,620.4 (16) | 0.73 | 0.25 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 100 | 2.12 | 2.35 | 891.8 (16) | 1.21 | 1.01 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 1,000 | 10.74 | 11.79 | 138.3 (16) | 5.99 | 5.25 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 10,000 | 146.37 | 149.40 | 13.9 (16) | 73.44 | 93.90 |
| PostGraphile v5 | PostgreSQL's own row policy and column grant | 100,000 | 761.17 | 807.21 | 1.5 (16) | 778.09 | 192.58 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 1 | 0.58 | 0.64 | 6,746.3 (64) | 0.37 | 0.27 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 10 | 0.67 | 0.76 | 5,040.1 (64) | 0.44 | 0.36 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 100 | 1.54 | 1.71 | 1,538.6 (64) | 0.55 | 1.19 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 1,000 | 6.86 | 7.41 | 293.8 (64) | 1.24 | 6.33 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 10,000 | 113.85 | 116.55 | 20.0 (4) | 6.16 | 112.24 |
| Constellation (Nhost) | built in, declared in Hasura's metadata | 100,000 | 371.31 | 379.39 | 5.9 (4) | 28.17 | 359.97 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 1 | 0.88 | 1.04 | 2,237.2 (16) | 0.61 | 0.33 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 10 | 1.31 | 1.44 | 1,408.6 (16) | 0.83 | 0.58 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 100 | 5.17 | 9.46 | 374.2 (16) | 3.62 | 2.83 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 1,000 | 45.03 | 48.02 | 43.8 (64) | 29.56 | 24.17 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 10,000 | 1447.32 | 1462.30 | 1.2 (16) | 350.18 | 1136.97 |
| Apollo Server + Prisma | none of its own: hand-written resolver code | 100,000 | 4460.56 | 4500.41 | 0.4 (4) | 4629.96 | 2323.14 |

Restricting the role costs Provisa almost nothing. The audit log adds about 0.12 ms of Provisa CPU and 0.08 ms of PostgreSQL CPU to a small flat read, and cuts the best step from about 25,000 to 9,000 requests a second. PostgreSQL's CPU includes the audit writes, because the control plane is a second database on the same server.

## Mixed workload (internal: not for publication)

A seeded mix of flat, filtered and nested reads of 1 to 10,000 rows on 4 connections. The ratio is the small reads' p50 in the mix over their p50 alone; 1.00 is no interference. Provisa: audit off, 4 workers.

| Product | Small reads p50 alone, ms | In the mix, ms | Interference ratio | CPU a request in the mix, ms | Requests/s |
|---|---|---|---|---|---|
| Provisa | 1.13 | 1.25 | 1.10 | 7.54 | 248.8 |
| Hasura | 1.89 | 1.89 | 1.00 | 2.55 | 245.1 |
| PostGraphile | 2.83 | 3.84 | 1.36 | 11.37 | 110.4 |
| Constellation | 1.22 | 1.40 | 1.15 | 1.24 | 262.5 |
| Apollo + Prisma | 3.67 | 3.77 | 1.03 | 42.84 | 23.3 |

Observed, with Provisa's audit log on:

| Product | Small reads p50 alone, ms | In the mix, ms | Interference ratio | CPU a request in the mix, ms | Requests/s |
|---|---|---|---|---|---|
| Provisa | 1.08 | 1.30 | 1.20 | 9.56 | 201.3 |
| Hasura | 1.90 | 1.95 | 1.03 | 2.61 | 251.1 |
| PostGraphile | 4.10 | 5.28 | 1.29 | 11.72 | 110.8 |
| Constellation | 1.18 | 1.25 | 1.05 | 1.13 | 272.8 |
| Apollo + Prisma | 5.95 | 18.38 | 3.09 | 149.90 | 10.0 |

## What each feature costs (internal: not for publication)

On the same mix. `~` marks a difference inside the run's own drift. "drift" is the lean run repeated at the end.

| Product | Feature | Over | Added CPU a request, ms | Added small-read p50 alone, ms | Added small-read p50 in the mix, ms |
|---|---|---|---|---|---|
| Provisa | query_log | lean | -0.58 ~ | -0.04 | -0.11 |
| Provisa | otel | lean | +1.35 | -0.01 ~ | -0.04 |
| Provisa | second_source | lean | -0.57 ~ | -0.10 | -0.09 |
| Provisa | replica | lean | -0.56 ~ | -0.02 ~ | -0.10 |
| Provisa | materialized_view | lean | -0.28 ~ | +0.01 ~ | -0.04 |
| Provisa | load_window | materialized_view | +8.00 | +10.93 | +7.19 |
| Provisa | observed | lean | +1.51 | +0.02 | +0.01 ~ |
| Provisa | governance | unrestricted | -0.48 ~ | -0.02 ~ | +0.12 |
| Provisa | drift | lean | -0.72 ~ | +0.02 ~ | -0.04 ~ |
| Hasura v2 Community Edition | query_log | lean | +0.15 | +0.07 ~ | +0.17 ~ |
| Hasura v2 Community Edition | observed | lean | -0.01 ~ | -0.16 ~ | -0.09 ~ |
| Hasura v2 Community Edition | governance | unrestricted | +0.02 ~ | +0.10 ~ | +0.17 ~ |
| Hasura v2 Community Edition | drift | lean | -0.07 ~ | -0.23 ~ | -0.19 ~ |
| Constellation (Nhost) | observed | lean | -0.01 ~ | +0.02 | +0.01 |
| Constellation (Nhost) | governance | unrestricted | +0.01 ~ | +0.16 | +0.23 |
| Constellation (Nhost) | drift | lean | -0.04 ~ | -0.01 ~ | -0.01 ~ |
| PostGraphile v5 | query_log | lean | +0.02 ~ | +0.18 | +0.04 ~ |
| PostGraphile v5 | otel | lean | +0.45 | +0.71 | +1.13 |
| PostGraphile v5 | observed | lean | +0.83 | +1.03 | +1.84 |
| PostGraphile v5 | governance | unrestricted | +0.21 | +1.35 | +0.34 |
| PostGraphile v5 | drift | lean | -0.17 ~ | +0.05 ~ | +0.14 ~ |
| Apollo Server + Prisma | query_log | lean | -0.72 ~ | +0.47 | +0.29 |
| Apollo Server + Prisma | otel | lean | +104.23 | +2.04 | +13.72 |
| Apollo Server + Prisma | observed | lean | +97.10 | +1.99 | +13.64 |
| Apollo Server + Prisma | governance | unrestricted | +0.38 ~ | +0.03 ~ | +0.52 |
| Apollo Server + Prisma | drift | lean | -0.81 ~ | -0.10 ~ | -0.01 ~ |

## PostgreSQL writing the JSON

One PostgreSQL, read directly, 4 CPUs for PostgreSQL and 4 for the client. The question is whether PostgreSQL should build the JSON (each root row, or the whole list) or send typed columns for our Rust encoder to write. The ratio is the PostgreSQL form's p50 over the encoder's, and then its CPU in all (client and PostgreSQL) over the encoder's. "Moved" means that CPU left Provisa for PostgreSQL. The single-type rows are the cost of formatting alone; `trips`, `text_integer` and `money_time` (decimals, dates, timestamps) are whole answers.

### Each root row written by PostgreSQL

| Read | 1 rows, 1 client | 1 rows, 16 clients | 1,000 rows, 1 client | 1,000 rows, 16 clients | 100,000 rows, 1 client | 100,000 rows, 16 clients |
|---|---|---|---|---|---|---|
| text | PostgreSQL faster (0.93x), less CPU in all (0.92x) | encoder faster (1.08x), less CPU in all (0.88x) | encoder faster (1.53x), moved, and more in all (1.50x) | encoder faster (2.32x), moved, and more in all (1.78x) | encoder faster (1.23x), moved, and more in all (1.17x) | encoder faster (2.18x), moved, and more in all (1.39x) |
| integer | same latency (1.01x), CPU only moved to PostgreSQL (0.96x) | same latency (1.04x), less CPU in all (0.86x) | encoder faster (1.21x), moved, and more in all (1.31x) | encoder faster (2.47x), moved, and more in all (1.58x) | encoder faster (1.28x), moved, and more in all (1.18x) | encoder faster (1.82x), moved, and more in all (1.37x) |
| decimal | encoder faster (1.08x), CPU only moved to PostgreSQL (1.02x) | encoder faster (1.16x), less CPU in all (0.93x) | encoder faster (1.20x), moved, and more in all (1.22x) | encoder faster (2.69x), moved, and more in all (1.59x) | encoder faster (1.23x), moved, and more in all (1.15x) | encoder faster (1.87x), moved, and more in all (1.33x) |
| date | PostgreSQL faster (0.87x), less CPU in all (0.80x) | same latency (0.98x), less CPU in all (0.81x) | PostgreSQL faster (0.88x), CPU only moved to PostgreSQL (0.98x) | encoder faster (1.40x), moved, and more in all (1.05x) | PostgreSQL faster (0.94x), less CPU in all (0.90x) | encoder faster (1.61x), CPU only moved to PostgreSQL (1.04x) |
| timestamptz | same latency (0.97x), less CPU in all (0.87x) | encoder faster (1.09x), less CPU in all (0.88x) | PostgreSQL faster (0.74x), less CPU in all (0.86x) | encoder faster (1.21x), less CPU in all (0.92x) | PostgreSQL faster (0.76x), less CPU in all (0.76x) | encoder faster (1.31x), less CPU in all (0.83x) |
| float | PostgreSQL faster (0.90x), less CPU in all (0.91x) | same latency (1.04x), less CPU in all (0.85x) | PostgreSQL faster (0.76x), less CPU in all (0.78x) | encoder faster (1.31x), CPU only moved to PostgreSQL (1.04x) | PostgreSQL faster (0.85x), less CPU in all (0.81x) | encoder faster (1.45x), CPU only moved to PostgreSQL (0.95x) |
| trips | same latency (1.02x), less CPU in all (0.93x) | encoder faster (1.14x), less CPU in all (0.94x) | encoder faster (1.56x), moved, and more in all (1.67x) | encoder faster (3.35x), moved, and more in all (1.99x) | encoder faster (1.60x), moved, and more in all (1.54x) | encoder faster (2.87x), moved, and more in all (1.58x) |
| text_integer | PostgreSQL faster (0.86x), less CPU in all (0.88x) | same latency (1.04x), less CPU in all (0.85x) | encoder faster (1.37x), moved, and more in all (1.47x) | encoder faster (2.75x), moved, and more in all (1.87x) | encoder faster (1.39x), moved, and more in all (1.30x) | encoder faster (2.44x), moved, and more in all (1.44x) |
| money_time | same latency (0.95x), CPU only moved to PostgreSQL (0.95x) | encoder faster (1.14x), less CPU in all (0.90x) | encoder faster (1.12x), moved, and more in all (1.14x) | encoder faster (1.96x), moved, and more in all (1.39x) | encoder faster (1.08x), CPU only moved to PostgreSQL (1.04x) | encoder faster (1.76x), moved, and more in all (1.17x) |

### The whole list written by PostgreSQL

| Read | 1 rows, 1 client | 1 rows, 16 clients | 1,000 rows, 1 client | 1,000 rows, 16 clients | 100,000 rows, 1 client | 100,000 rows, 16 clients |
|---|---|---|---|---|---|---|
| text | same latency (1.00x), moved, and more in all (1.06x) | encoder faster (1.22x), CPU only moved to PostgreSQL (0.97x) | encoder faster (1.66x), moved, and more in all (1.41x) | encoder faster (2.24x), moved, and more in all (1.62x) | encoder faster (1.36x), moved, and more in all (1.25x) | encoder faster (1.86x), moved, and more in all (1.36x) |
| integer | same latency (0.99x), CPU only moved to PostgreSQL (0.98x) | encoder faster (1.20x), CPU only moved to PostgreSQL (0.98x) | encoder faster (1.22x), moved, and more in all (1.09x) | encoder faster (2.37x), moved, and more in all (1.48x) | encoder faster (1.22x), moved, and more in all (1.07x) | encoder faster (1.69x), moved, and more in all (1.25x) |
| decimal | encoder faster (1.11x), moved, and more in all (1.06x) | encoder faster (1.34x), moved, and more in all (1.06x) | encoder faster (1.22x), moved, and more in all (1.15x) | encoder faster (2.69x), moved, and more in all (1.53x) | encoder faster (1.21x), moved, and more in all (1.10x) | encoder faster (1.89x), moved, and more in all (1.22x) |
| date | PostgreSQL faster (0.90x), less CPU in all (0.89x) | encoder faster (1.12x), less CPU in all (0.90x) | PostgreSQL faster (0.88x), less CPU in all (0.79x) | encoder faster (1.44x), CPU only moved to PostgreSQL (0.99x) | PostgreSQL faster (0.90x), less CPU in all (0.82x) | encoder faster (1.42x), less CPU in all (0.93x) |
| timestamptz | PostgreSQL faster (0.84x), less CPU in all (0.82x) | encoder faster (1.19x), less CPU in all (0.93x) | PostgreSQL faster (0.73x), less CPU in all (0.68x) | encoder faster (1.22x), less CPU in all (0.85x) | PostgreSQL faster (0.83x), less CPU in all (0.78x) | encoder faster (1.17x), less CPU in all (0.82x) |
| float | same latency (0.96x), less CPU in all (0.95x) | encoder faster (1.18x), less CPU in all (0.93x) | PostgreSQL faster (0.81x), less CPU in all (0.75x) | encoder faster (1.24x), less CPU in all (0.94x) | PostgreSQL faster (0.89x), less CPU in all (0.83x) | encoder faster (1.37x), less CPU in all (0.92x) |
| trips | encoder faster (1.17x), CPU only moved to PostgreSQL (1.04x) | encoder faster (1.26x), CPU only moved to PostgreSQL (1.01x) | encoder faster (1.41x), moved, and more in all (1.34x) | encoder faster (3.01x), moved, and more in all (1.76x) | encoder faster (1.65x), moved, and more in all (1.53x) | encoder faster (2.80x), moved, and more in all (1.58x) |
| text_integer | same latency (0.99x), CPU only moved to PostgreSQL (0.95x) | encoder faster (1.23x), CPU only moved to PostgreSQL (0.99x) | encoder faster (1.39x), moved, and more in all (1.34x) | encoder faster (2.70x), moved, and more in all (1.74x) | encoder faster (1.43x), moved, and more in all (1.27x) | encoder faster (2.52x), moved, and more in all (1.40x) |
| money_time | encoder faster (1.07x), moved, and more in all (1.05x) | encoder faster (1.30x), CPU only moved to PostgreSQL (1.00x) | encoder faster (1.14x), moved, and more in all (1.06x) | encoder faster (2.07x), moved, and more in all (1.27x) | encoder faster (1.16x), moved, and more in all (1.06x) | encoder faster (1.78x), moved, and more in all (1.13x) |

- **Whole answers**: the encoder is faster from 1,000 rows up on all three tables, and the PostgreSQL forms use more CPU in all (the one tie is `money_time` by row at 100,000 rows and one client).
- **Dates, timestamps and floats alone**: at one client PostgreSQL is faster from 1,000 rows up. At 16 clients the encoder has the lower latency, because PostgreSQL's 4 CPUs are the limit; for timestamps PostgreSQL still uses less CPU in all.
- **One row**: the two are within about 17% at one client, and PostgreSQL's per-row form uses slightly less CPU except for decimals.
- **Decimals as text** cost PostgreSQL about 10 to 15% on the decimal column against leaving them as numbers. The encoder writes strings more cheaply than numbers.

p50, p95, bytes sent and both CPU figures for every case are in `competitor-timing/2026-12-13/pgjson/tables.md`.

### Memory of one request at 100,000 rows

| Read | Form | Rows | PostgreSQL backend, MiB | Provisa, MiB |
|---|---|---|---|---|
| trips | typed columns, encoder writes | 100,000 | 4.1 | 48.3 |
| trips | typed columns, encoder writes, decimals as numbers | 100,000 | 4.1 | 48.0 |
| trips | PostgreSQL writes each row | 100,000 | 4.4 | 23.2 |
| trips | PostgreSQL writes each row, nothing formatted | 100,000 | 4.3 | 23.2 |
| trips | PostgreSQL writes the whole list | 100,000 | 62.7 | 46.4 |
| trips | PostgreSQL writes the whole list, nothing formatted | 100,000 | 60.4 | 45.0 |
| text_integer | typed columns, encoder writes | 100,000 | 4.3 | 50.0 |
| text_integer | PostgreSQL writes each row | 100,000 | 4.3 | 30.3 |
| text_integer | PostgreSQL writes the whole list | 100,000 | 68.2 | 65.2 |
| money_time | typed columns, encoder writes | 100,000 | 4.3 | 59.1 |
| money_time | typed columns, encoder writes, decimals as numbers | 100,000 | 4.3 | 58.8 |
| money_time | PostgreSQL writes each row | 100,000 | 4.3 | 34.7 |
| money_time | PostgreSQL writes each row, nothing formatted | 100,000 | 4.3 | 37.9 |
| money_time | PostgreSQL writes the whole list | 100,000 | 88.9 | 87.2 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 100,000 | 86.6 | 83.9 |

### Types whose text differs from the encoder's

Both PostgreSQL forms differ in the same way. Every other type tested gives the same text.

| Type | Encoder | PostgreSQL | Same value |
|---|---|---|---|
| numeric | `[{"v":12.500}]` | `[{"v":"12.500"}]` | no |
| money | `[{"v":1234.50}]` | `[{"v":"$1,234.50"}]` | no |
| timetz | `[{"v":"09:05:07+02:00"}]` | `[{"v":"09:05:07+02"}]` | no |
| interval | `[{"v":"P1DT2H3M4S"}]` | `[{"v":"1 day 02:03:04"}]` | no |
| json | `[{"v":{"a":1.50,"b":[1,2]}}]` | `[{"v":{"a": 1.50, "b":[1, 2]}}]` | yes |
| jsonb | `[{"v":{"a":1.50,"b":[1,2]}}]` | `[{"v":{"a": 1.50, "b": [1, 2]}}]` | yes |
| numeric(12,2)[] | `[{"v":["1.50","2.00"]}]` | `[{"v":[1.50,2.00]}]` | no |

### Exact decimals over HTTP

| Product | Decimals as | Rows | Clients | p50 ms | p95 ms | Requests/s | Errors | Answer bytes | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|---|---|---|
| Provisa | strings | 1 | 1 | 0.17 | 0.34 | 5,326.1 | 0 | 176 | 0.18 | 0.07 |
| Provisa | strings | 1 | 16 | 0.48 | 2.83 | 20,680.6 | 0 | 176 | 0.19 | 0.11 |
| Provisa | strings | 1,000 | 1 | 1.62 | 1.94 | 603.7 | 0 | 150,243 | 1.11 | 0.83 |
| Provisa | strings | 1,000 | 16 | 8.09 | 12.86 | 1,973.2 | 0 | 150,243 | 1.77 | 1.34 |
| Provisa | strings | 100,000 | 1 | 585.25 | 599.20 | 1.7 | 0 | 15,233,197 | 541.59 | 91.71 |
| Provisa | strings | 100,000 | 16 | 4,189.25 | 7,064.66 | 3.4 | 0 | 15,233,197 | 1,137.29 | 115.21 |
| Hasura v2 Community Edition | numbers | 1 | 1 | 0.95 | 1.20 | 1,026.5 | 0 | 177 | 0.74 | 0.12 |
| Hasura v2 Community Edition | numbers | 1 | 16 | 6.67 | 7.75 | 2,385.0 | 0 | 177 | 1.01 | 0.12 |
| Hasura v2 Community Edition | numbers | 1,000 | 1 | 4.36 | 4.80 | 227.2 | 0 | 155,239 | 1.44 | 2.95 |
| Hasura v2 Community Edition | numbers | 1,000 | 16 | 20.84 | 28.96 | 759.7 | 0 | 155,239 | 1.27 | 5.25 |
| Hasura v2 Community Edition | numbers | 100,000 | 1 | 255.86 | 261.55 | 3.9 | 0 | 15,733,193 | 25.44 | 245.37 |
| Hasura v2 Community Edition | numbers | 100,000 | 16 | 1,963.17 | 2,418.57 | 7.9 | 0 | 15,733,193 | 30.19 | 507.79 |
| Hasura v2 Community Edition | strings | 1 | 1 | 0.98 | 1.27 | 995.5 | 0 | 183 | 0.74 | 0.13 |
| Hasura v2 Community Edition | strings | 1 | 16 | 7.02 | 8.57 | 2,244.5 | 0 | 183 | 1.07 | 0.14 |
| Hasura v2 Community Edition | strings | 1,000 | 1 | 4.56 | 5.01 | 218.2 | 0 | 161,239 | 1.42 | 3.15 |
| Hasura v2 Community Edition | strings | 1,000 | 16 | 22.27 | 35.13 | 680.0 | 0 | 161,239 | 1.40 | 5.87 |
| Hasura v2 Community Edition | strings | 100,000 | 1 | 287.91 | 297.08 | 3.5 | 0 | 16,333,193 | 27.71 | 276.24 |
| Hasura v2 Community Edition | strings | 100,000 | 16 | 2,405.85 | 3,267.94 | 6.8 | 0 | 16,333,193 | 33.26 | 586.99 |

Turning exact decimals on costs Hasura 3 to 13% in p50 at one client. Provisa could not be measured with them off: this commit has no such setting.

## Not measured

- **Scaling over 1, 2, 4 and 8 cores.** Stopped by the maintainer's change of scope on 2026-12-13; a separate job measures it on nested reads. The program is written and was tried on a small VM. To run it on a pushed commit:

  ```
  demo/named/perf/bench/timing.sh --ref SHA --stages scaling --machine n2-standard-32
  ```

- **Provisa over HTTP with decimals as JSON numbers**, as above.
- **Nested reads in the PostgreSQL-built forms.** The comparison covers flat rows; `pg-json-passthrough-2026-12-12.md` has a nested one made on a laptop.

## Found on the way

- **A worker can hang when it is stopped** (issue #409). The exception that ends a request at its deadline can land inside a Python import and leave the import lock held. With telemetry on, one trial hung on its seventh restart, and a timing run was lost to it. The benchmark now kills such a server and counts it.
- **Provisa's DuckDB engine keeps 16 connections a worker open** to the source, outside the pool's limit. With 16 workers that is more than PostgreSQL's 200 in this setup, so the scaling program raises the limit to 1,000.
- **Earlier memory figures for Provisa are too low** in the 2026-12-11 limits report: the process was placed in its control group only after it had started.
- **An earlier PostGraphile and Apollo feature run was withdrawn.** The benchmark's trace receiver did not read exports sent in chunks, as Node sends them, and PostGraphile ended with a broken connection. The receiver is fixed and the run repeated.
