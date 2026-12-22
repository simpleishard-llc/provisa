# Nested GraphQL reads with and without an index on the child keys: Provisa against Hasura, PostGraphile and Apollo Server with Prisma, 2026-12-22 (REQ-2396, REQ-2404)

The nested comparison of [2026-12-14](nested-hasura-2026-12-14-index.md) was run again on Provisa of `v0.1.0-alpha.518`, which holds the values-in-text, unordered-list and PostGraphile-bench changes, against three products. Every case has three rounds or more, so each difference carries its 95% interval and a verdict.

Every number below comes from `nested-hasura/2026-12-22/tables.md`, which `nested_rounds.py` writes from the rounds in that directory (each part kept as `.json.xz`).

## What was run

- Provisa of `v0.1.0-alpha.518` (0f4f53b914). Each VM cloned a bench commit of `perf/nested-bench-rerun` and checked out `provisa/`, `rust/`, `pyproject.toml` and `uv.lock` of the tag over it (`timing.sh --product-ref`), with every product file the bench commit alone holds removed first. The bench commit was c6ba61ae90 for the first two VMs and 22005dbcd2 for the rest. Between them only `timing-job.sh`, `timing.sh`, `nested_rounds.py`, the README and their tests changed; `nested_bench.py` and the forms are the same.
- Hasura v2.51.9, PostGraphile 5.2.2, Apollo Server 5.5.4 with Prisma 7.10.1. PostgreSQL 16.
- n2-standard-32 Spot VMs in us-east1-b, every one Intel Cascade Lake (2.80 GHz). PostgreSQL has 2 cores (4 threads), the product under test 2 cores (4 threads) and 16 GB, the load generator 3 cores. The cores lines under each table give each product's CPUs and how it uses them.
- Data: 265 zones and 2,964,624 trips (TLC, January 2024); for the many-parents table, 200,000 parents with 3 children each.
- With the indexes: `taxi_trips_pickup_zone_id_idx`, `bench_zone_time`, `bench_dropoff` and `bench_children_of_parent_idx`, beside the primary keys. Without them, those four are dropped after the load and statistics are taken again. No product is told which indexes exist or that any were dropped.
- A request has 30 seconds. Before each table the products' answers to a sample of draws of every form are compared.
- Each statement the products sent for one draw of each form, run once alone with `EXPLAIN (ANALYZE, BUFFERS)`, is in `nested-hasura/2026-12-22/plans/` beside its SQL and values.
- The interval (`margin.py`) is a bootstrap over the rounds, each round's requests resampled within it. A difference is ahead or behind only when its interval excludes zero, and a tie only when the interval holds zero and lies within 5% of the other product's figure. Fewer than 3 rounds are undecided.

### Rounds

| Round | VM (instance) | Database | What |
|---|---|---|---|
| indexed-a1, indexed-a2 | A (5094749544533735355) | indexed | every form, size and client count |
| no-index-1 | B (6987477057047657863) | no index | every form, size and client count, the plans, the read-only role |
| no-index-wide | B | no index | the many parents and their plans |
| indexed-c1 | C (1902164327507933712) | indexed | every form, size and client count, the plans, the read-only role |
| indexed-c2 | C | indexed | every form, size and client count |
| indexed-wide | D (4479634004962149058) | indexed | the many parents and their plans, `zone_aggregate_1` five times, pool sizes |
| scaling-1 to 3 | D | indexed | the table by CPUs |
| no-index-2 | E (9191517577430948641) | no index | every form, size and client count |
| no-index-3 | F (3654168074086987759) | no index | every form, size and client count |

Each VM lives four hours at most: the cost guard of the cloud project stops a bench VM after four hours, whatever its own limit says. A round of every form takes about 70 minutes with the indexes and about two hours without them, so the rounds are spread over six VMs. Each round compares the products on one VM, but each case's interval pools the rounds of two VMs (indexed: A and C) or three (no index: B, E and F). Timings from different VMs are otherwise never compared here.

A first try at no-index-3 stopped before its first timed form of `trip_zone`: in Provisa's warm-up, 5,042 of 11,678 answers were 5 bytes longer than the answer that was checked (238 bytes against 233). It is kept in the logs, not here, and the round was run again on VM F. See the open questions.

To repeat it:

```bash
demo/named/perf/bench/timing.sh --ref SHA --product-ref 0f4f53b914 --stages nested-index --machine n2-standard-32 \
  --product hasura --product postgraphile --product apollo
```

and the same with `--stages nested-index-wide`, `--stages nested-no-index` (with `--rounds` to give each round a VM of its own) and `--stages nested-no-index-wide`.

## Cases in which Provisa is level with or ahead on both figures

A case is a form, a size and a client count; both figures are p50 and requests a second. "Level or ahead" means each figure is ahead or a tie by its interval.

| Against | Database | Clients | Level or ahead | Undecided | Behind | Cases |
|---|---|---|---|---|---|---|
| Hasura | indexed | 1 | 30 | 4 | 0 | 34 |
| Hasura | indexed | 16 | 28 | 5 | 1 | 34 |
| Hasura | indexed | 64 | 29 | 4 | 1 | 34 |
| Hasura | no index | 1 | 19 | 13 | 2 | 34 |
| Hasura | no index | 16 | 16 | 15 | 3 | 34 |
| Hasura | no index | 64 | 17 | 14 | 3 | 34 |
| PostGraphile | indexed | 1 | 32 | 2 | 0 | 34 |
| PostGraphile | indexed | 16 | 24 | 9 | 1 | 34 |
| PostGraphile | indexed | 64 | 26 | 7 | 1 | 34 |
| PostGraphile | no index | 1 | 23 | 9 | 2 | 34 |
| PostGraphile | no index | 16 | 14 | 18 | 2 | 34 |
| PostGraphile | no index | 64 | 16 | 16 | 2 | 34 |
| Apollo Server + Prisma | indexed | 1 | 34 | 0 | 0 | 34 |
| Apollo Server + Prisma | indexed | 16 | 32 | 2 | 0 | 34 |
| Apollo Server + Prisma | indexed | 64 | 33 | 1 | 0 | 34 |
| Apollo Server + Prisma | no index | 1 | 21 | 8 | 5 | 34 |
| Apollo Server + Prisma | no index | 16 | 21 | 11 | 2 | 34 |
| Apollo Server + Prisma | no index | 64 | 19 | 12 | 3 | 34 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

## What it shows

- **With the indexes.** Against Hasura, Provisa is level or ahead on both figures in 30 of 34 cases with 1 client, 28 with 16 and 29 with 64. Against PostGraphile, 32, 24 and 26. Against Apollo Server with Prisma, 34, 32 and 33. Four cases are behind, all of them `zone_aggregate`: `zone_aggregate_1000` with 16 clients behind Hasura and PostGraphile on p50, with 64 clients behind PostGraphile on p50, and `zone_aggregate_10000` with 64 clients behind Hasura on p50. On requests a second each of the four is undecided or a tie.
- **Without the indexes.** Against Hasura, Provisa is level or ahead in 19, 16 and 17 of 34 cases (1, 16 and 64 clients); against PostGraphile in 23, 14 and 16; against Apollo Server with Prisma in 21, 21 and 19. The cases behind are `two_lists_2` and `two_lists_100` against all three products at every client count, `zone_trips_unordered` against Apollo Server with Prisma with 1 client at 1, 100 and 1,000 rows and with 64 clients at 1 row, and at 100 rows with 16 clients against Hasura, and `zone_trips_100` with 64 clients against Hasura.
- **`two_lists` without the index.** Provisa answers `two_lists_100` in 538 ms at the median with 1 client, against 2.08 ms for Hasura, 2.04 ms for PostGraphile and 4.27 ms for Apollo Server with Prisma; `two_lists_2` takes 523 ms. PostgreSQL spends 487 ms of CPU on each of Provisa's requests and 4.47 ms on Hasura's. The SQL that Provisa sent for the one draw that was planned (zone 236) is the same on both databases and ran in 0.67 ms alone, reading the primary key in order with 68 shared buffers, the same plan and buffers as Hasura's. So the single plan does not show where the time goes in the timed requests. That is an open question.
- **`zone_trips_unordered` without the index.** Provisa takes 186 to 191 ms at the median with 1 client, against 112 to 134 ms for Apollo Server with Prisma, and is behind it on both figures at 1, 100 and 1,000 rows with 1 client.
- **Failures.** Provisa answered every request with the indexes within 30 seconds. Without them, with 64 clients, `zones_few_2500` timed out in every round (61 to 64 requests) with 6 and 9 HTTP 500 answers in rounds 2 and 3, `two_lists_100` had 3 to 13 timeouts a round and one HTTP 500 in round 3, `two_lists_2` one timeout in round 2, and the mix 8 or 9 timeouts a round. With 16 clients `zones_few_2500` had 2 timeouts in round 3. The other products' timeouts and failures are in `tables.md`.
- **The many parents** have one round on each database, so every one of their cases is undecided. With the indexes Provisa's median is the lowest of the four products at every size and client count: 0.25 ms for one parent with 1 client against 1.00 (Hasura), 0.67 (PostGraphile) and 1.35 (Apollo Server with Prisma). Apollo Server with Prisma gave no answer for 200,000 parents within 30 seconds. Without the index Provisa answered every size, 200,000 parents in 1,416 ms with 1 client; Hasura and PostGraphile gave no answer from 2,000 parents up and Apollo Server with Prisma none at 200,000. Without the index Provisa is the slowest of the four for one parent (35.0 ms with 1 client against 26.0 to 27.7 ms).

## Every case still behind, with both figures

"Its" is the product named in the row. Each figure is the median over the rounds with their range; each difference is Provisa's figure less the other's, with its 95% interval and verdict.

| Database | Form | Clients | Against | Provisa p50 ms | Its p50 ms | Difference [95%] | Provisa req/s | Its req/s | Difference [95%] |
|---|---|---|---|---|---|---|---|---|---|
| indexed | zone_aggregate_1000 | 16 | Hasura | 6.13 (5.84 to 6.34) | 5.62 (5.41 to 5.72) | +0.50 [+0.18, +0.86] behind | 2,474 (2,400 to 2,619) | 2,451 (2,415 to 2,538) | +23.4 [-108, +160] undecided |
| indexed | zone_aggregate_1000 | 16 | PostGraphile | 6.13 (5.84 to 6.34) | 5.33 (5.20 to 5.47) | +0.80 [+0.45, +1.11] behind | 2,474 (2,400 to 2,619) | 2,563 (2,499 to 2,623) | -88.8 [-209, +79.2] undecided |
| indexed | zone_aggregate_1000 | 64 | PostGraphile | 25.7 (24.3 to 26.2) | 23.2 (22.0 to 23.6) | +2.44 [+1.22, +3.65] behind | 2,399 (2,325 to 2,504) | 2,459 (2,418 to 2,572) | -59.6 [-187, +43.3] undecided |
| indexed | zone_aggregate_10000 | 64 | Hasura | 294 (292 to 300) | 257 (250 to 293) | +36.5 [+7.75, +45.4] behind | 219 (216 to 225) | 221 (216 to 225) | -1.63 [-7.99, +6.97] tie |
| no index | zone_trips_100 | 64 | Hasura | 49.5 (46.6 to 51.0) | 44.9 (43.2 to 45.9) | +4.56 [+0.59, +7.52] behind | 771 (738 to 813) | 758 (758 to 759) | +12.4 [-49.0, +92.7] undecided |
| no index | zone_trips_unordered_1 | 1 | Apollo Server + Prisma | 186 (183 to 204) | 112 (110 to 116) | +73.3 [+67.8, +93.4] behind | 5.20 (4.80 to 5.60) | 8.80 (8.40 to 8.80) | -3.60 [-4.01, -2.84] behind |
| no index | zone_trips_unordered_1 | 64 | Apollo Server + Prisma | 5,294 (5,194 to 5,889) | 4,709 (4,641 to 4,934) | +585 [+123, +1,406] behind | 8.56 (7.85 to 9.16) | 8.52 (7.97 to 8.81) | +0.04 [-1.06, +1.21] undecided |
| no index | zone_trips_unordered_100 | 1 | Apollo Server + Prisma | 188 (183 to 200) | 114 (114 to 119) | +73.2 [+64.3, +87.0] behind | 5.20 (4.80 to 5.60) | 8.40 (8.40 to 8.80) | -3.20 [-3.97, -2.77] behind |
| no index | zone_trips_unordered_100 | 16 | Hasura | 1,654 (1,053 to 1,947) | 831 (808 to 858) | +823 [+176, +1,141] behind | 9.33 (8.74 to 10.2) | 8.51 (8.03 to 8.55) | +0.82 [-0.55, +2.54] undecided |
| no index | zone_trips_unordered_1000 | 1 | Apollo Server + Prisma | 191 (189 to 210) | 134 (132 to 138) | +57.6 [+49.6, +77.3] behind | 5.20 (4.80 to 5.20) | 7.20 (7.20 to 7.60) | -2.00 [-2.77, -1.85] behind |
| no index | two_lists_2 | 1 | Hasura | 523 (522 to 538) | 1.13 (1.10 to 1.26) | +522 [+495, +544] behind | 2.10 (1.95 to 2.13) | 742 (670 to 758) | -740 [-764, -663] behind |
| no index | two_lists_2 | 1 | PostGraphile | 523 (522 to 538) | 0.68 (0.67 to 0.80) | +522 [+495, +544] behind | 2.10 (1.95 to 2.13) | 1,144 (982 to 1,158) | -1,142 [-1,166, -970] behind |
| no index | two_lists_2 | 1 | Apollo Server + Prisma | 523 (522 to 538) | 1.83 (1.44 to 2.12) | +521 [+495, +544] behind | 2.10 (1.95 to 2.13) | 428 (326 to 566) | -425 [-567, -318] behind |
| no index | two_lists_2 | 16 | Hasura | 3,822 (3,772 to 5,202) | 7.62 (6.61 to 9.75) | +3,814 [+3,594, +5,469] behind | 3.02 (2.98 to 3.09) | 2,061 (1,594 to 2,257) | -2,058 [-2,260, -1,589] behind |
| no index | two_lists_2 | 16 | PostGraphile | 3,822 (3,772 to 5,202) | 3.08 (2.80 to 3.49) | +3,819 [+3,626, +5,475] behind | 3.02 (2.98 to 3.09) | 4,521 (3,994 to 4,655) | -4,518 [-4,670, -3,980] behind |
| no index | two_lists_2 | 16 | Apollo Server + Prisma | 3,822 (3,772 to 5,202) | 9.76 (7.26 to 12.0) | +3,812 [+3,618, +5,435] behind | 3.02 (2.98 to 3.09) | 1,547 (1,407 to 1,962) | -1,544 [-1,960, -1,358] behind |
| no index | two_lists_2 | 64 | Hasura | 15,981 (15,012 to 17,088) | 40.4 (38.4 to 41.8) | +15,941 [+14,823, +17,645] behind | 3.00 (2.72 to 3.07) | 1,706 (1,559 to 1,713) | -1,703 [-1,717, -1,553] behind |
| no index | two_lists_2 | 64 | PostGraphile | 15,981 (15,012 to 17,088) | 12.8 (12.3 to 14.6) | +15,968 [+14,947, +17,386] behind | 3.00 (2.72 to 3.07) | 4,771 (4,094 to 4,903) | -4,768 [-4,908, -4,082] behind |
| no index | two_lists_2 | 64 | Apollo Server + Prisma | 15,981 (15,012 to 17,088) | 32.5 (29.2 to 36.5) | +15,948 [+14,576, +17,578] behind | 3.00 (2.72 to 3.07) | 1,906 (1,668 to 1,973) | -1,903 [-1,972, -1,663] behind |
| no index | two_lists_100 | 1 | Hasura | 538 (530 to 539) | 2.08 (2.01 to 2.35) | +536 [+508, +545] behind | 2.06 (2.06 to 2.08) | 241 (203 to 246) | -239 [-294, -187] behind |
| no index | two_lists_100 | 1 | PostGraphile | 538 (530 to 539) | 2.04 (1.97 to 2.62) | +536 [+508, +544] behind | 2.06 (2.06 to 2.08) | 235 (190 to 241) | -233 [-291, -170] behind |
| no index | two_lists_100 | 1 | Apollo Server + Prisma | 538 (530 to 539) | 4.27 (4.11 to 5.02) | +533 [+506, +542] behind | 2.06 (2.06 to 2.08) | 113 (97.2 to 115) | -111 [-135, -82.4] behind |
| no index | two_lists_100 | 16 | Hasura | 4,342 (3,813 to 4,419) | 9.17 (9.02 to 9.34) | +4,333 [+3,649, +5,266] behind | 3.09 (3.08 to 3.20) | 608 (590 to 614) | -604 [-710, -516] behind |
| no index | two_lists_100 | 16 | PostGraphile | 4,342 (3,813 to 4,419) | 8.10 (7.66 to 8.75) | +4,334 [+3,782, +5,279] behind | 3.09 (3.08 to 3.20) | 616 (609 to 634) | -613 [-734, -533] behind |
| no index | two_lists_100 | 16 | Apollo Server + Prisma | 4,342 (3,813 to 4,419) | 27.0 (24.5 to 30.1) | +4,315 [+3,761, +5,298] behind | 3.09 (3.08 to 3.20) | 409 (382 to 442) | -406 [-462, -360] behind |
| no index | two_lists_100 | 64 | Hasura | 15,542 (14,880 to 15,599) | 57.7 (56.9 to 58.0) | +15,485 [+14,310, +16,106] behind | 2.87 (2.72 to 3.00) | 651 (648 to 691) | -648 [-704, -623] behind |
| no index | two_lists_100 | 64 | PostGraphile | 15,542 (14,880 to 15,599) | 54.6 (52.5 to 57.1) | +15,488 [+14,379, +16,108] behind | 2.87 (2.72 to 3.00) | 732 (707 to 738) | -729 [-764, -684] behind |
| no index | two_lists_100 | 64 | Apollo Server + Prisma | 15,542 (14,880 to 15,599) | 125 (123 to 139) | +15,417 [+14,340, +16,225] behind | 2.87 (2.72 to 3.00) | 467 (416 to 476) | -464 [-482, -406] behind |

## PostgreSQL a request, side by side

PostgreSQL's CPU a request is read from its cgroup over each timed window and divided by the requests answered; it is a figure of the timed rounds with its range. Statements, time of one run and shared buffers come from the plan of one draw run once alone with `EXPLAIN (ANALYZE, BUFFERS)` (zone 236 for `two_lists_100`): they describe that draw only. Hit and read count the top node's buffers, not the planning.

| Database | Form | Clients | Product | PostgreSQL CPU ms a request | Statements | Time of one run ms | Shared buffers hit | Shared buffers read |
|---|---|---|---|---|---|---|---|---|
| indexed | two_lists_100 | 1 | Provisa | 3.44 (3.28 to 3.59) | 1 | 0.67 | 68 | 0 |
| indexed | two_lists_100 | 1 | Hasura | 3.02 (2.94 to 3.20) | 1 | 0.96 | 68 | 0 |
| indexed | two_lists_100 | 1 | PostGraphile | 2.91 (2.89 to 2.95) | 1 | 0.64 | 68 | 0 |
| indexed | two_lists_100 | 1 | Apollo Server + Prisma | 2.01 (1.85 to 2.17) | 5 | 0.54 | 72 | 0 |
| indexed | two_lists_100 | 16 | Provisa | 6.17 (6.08 to 6.27) | 1 | 0.67 | 68 | 0 |
| indexed | two_lists_100 | 16 | Hasura | 6.70 (6.57 to 6.86) | 1 | 0.96 | 68 | 0 |
| indexed | two_lists_100 | 16 | PostGraphile | 6.36 (6.33 to 6.39) | 1 | 0.64 | 68 | 0 |
| indexed | two_lists_100 | 16 | Apollo Server + Prisma | 3.11 (3.06 to 3.21) | 5 | 0.54 | 72 | 0 |
| indexed | two_lists_100 | 64 | Provisa | 5.42 (5.39 to 5.44) | 1 | 0.67 | 68 | 0 |
| indexed | two_lists_100 | 64 | Hasura | 5.78 (5.73 to 5.81) | 1 | 0.96 | 68 | 0 |
| indexed | two_lists_100 | 64 | PostGraphile | 5.55 (5.46 to 5.76) | 1 | 0.64 | 68 | 0 |
| indexed | two_lists_100 | 64 | Apollo Server + Prisma | 2.98 (2.96 to 3.04) | 5 | 0.54 | 72 | 0 |
| indexed | three_levels_100 | 1 | Provisa | 2.82 (2.76 to 2.87) | 1 | 1.00 | 95 | 0 |
| indexed | three_levels_100 | 1 | Hasura | 3.91 (3.83 to 3.94) | 1 | 1.87 | 260 | 0 |
| indexed | three_levels_100 | 1 | PostGraphile | 2.89 (2.84 to 2.96) | 1 | 1.00 | 225 | 0 |
| indexed | three_levels_100 | 1 | Apollo Server + Prisma | 1.52 (1.42 to 1.73) | 4 | 0.76 | 94 | 0 |
| indexed | three_levels_100 | 16 | Provisa | 5.84 (5.61 to 5.89) | 1 | 1.00 | 95 | 0 |
| indexed | three_levels_100 | 16 | Hasura | 7.70 (7.45 to 7.76) | 1 | 1.87 | 260 | 0 |
| indexed | three_levels_100 | 16 | PostGraphile | 5.81 (5.77 to 5.86) | 1 | 1.00 | 225 | 0 |
| indexed | three_levels_100 | 16 | Apollo Server + Prisma | 2.17 (2.11 to 2.19) | 4 | 0.76 | 94 | 0 |
| indexed | three_levels_100 | 64 | Provisa | 4.81 (4.67 to 4.97) | 1 | 1.00 | 95 | 0 |
| indexed | three_levels_100 | 64 | Hasura | 6.73 (6.65 to 6.77) | 1 | 1.87 | 260 | 0 |
| indexed | three_levels_100 | 64 | PostGraphile | 4.83 (4.77 to 4.85) | 1 | 1.00 | 225 | 0 |
| indexed | three_levels_100 | 64 | Apollo Server + Prisma | 2.13 (2.06 to 2.16) | 4 | 0.76 | 94 | 0 |
| no index | two_lists_100 | 1 | Provisa | 488 (487 to 492) | 1 | 0.67 | 68 | 0 |
| no index | two_lists_100 | 1 | Hasura | 3.00 (2.99 to 4.47) | 1 | 0.98 | 68 | 0 |
| no index | two_lists_100 | 1 | PostGraphile | 2.96 (2.88 to 3.49) | 1 | 0.70 | 68 | 0 |
| no index | two_lists_100 | 1 | Apollo Server + Prisma | 9.79 (9.52 to 11.3) | 5 | 0.62 | 72 | 0 |
| no index | two_lists_100 | 16 | Provisa | 1,296 (1,248 to 1,297) | 1 | 0.67 | 68 | 0 |
| no index | two_lists_100 | 16 | Hasura | 6.58 (6.51 to 6.77) | 1 | 0.98 | 68 | 0 |
| no index | two_lists_100 | 16 | PostGraphile | 6.49 (6.30 to 6.57) | 1 | 0.70 | 68 | 0 |
| no index | two_lists_100 | 16 | Apollo Server + Prisma | 8.90 (8.70 to 9.96) | 5 | 0.62 | 72 | 0 |
| no index | two_lists_100 | 64 | Provisa | 1,311 (1,290 to 1,344) | 1 | 0.67 | 68 | 0 |
| no index | two_lists_100 | 64 | Hasura | 6.14 (5.79 to 6.18) | 1 | 0.98 | 68 | 0 |
| no index | two_lists_100 | 64 | PostGraphile | 5.47 (5.42 to 5.66) | 1 | 0.70 | 68 | 0 |
| no index | two_lists_100 | 64 | Apollo Server + Prisma | 8.53 (8.35 to 9.10) | 5 | 0.62 | 72 | 0 |
| no index | three_levels_100 | 1 | Provisa | 2.87 (2.78 to 3.00) | 1 | 1.07 | 95 | 0 |
| no index | three_levels_100 | 1 | Hasura | 3.92 (3.72 to 4.00) | 1 | 2.02 | 260 | 0 |
| no index | three_levels_100 | 1 | PostGraphile | 2.79 (2.74 to 3.09) | 1 | 1.02 | 225 | 0 |
| no index | three_levels_100 | 1 | Apollo Server + Prisma | 7.68 (6.53 to 8.52) | 4 | 0.79 | 94 | 0 |
| no index | three_levels_100 | 16 | Provisa | 5.71 (5.57 to 6.01) | 1 | 1.07 | 95 | 0 |
| no index | three_levels_100 | 16 | Hasura | 7.85 (7.77 to 7.94) | 1 | 2.02 | 260 | 0 |
| no index | three_levels_100 | 16 | PostGraphile | 5.82 (5.69 to 5.97) | 1 | 1.02 | 225 | 0 |
| no index | three_levels_100 | 16 | Apollo Server + Prisma | 8.40 (7.91 to 9.83) | 4 | 0.79 | 94 | 0 |
| no index | three_levels_100 | 64 | Provisa | 4.87 (4.77 to 4.88) | 1 | 1.07 | 95 | 0 |
| no index | three_levels_100 | 64 | Hasura | 6.77 (6.70 to 6.84) | 1 | 2.02 | 260 | 0 |
| no index | three_levels_100 | 64 | PostGraphile | 4.72 (4.65 to 4.79) | 1 | 1.02 | 225 | 0 |
| no index | three_levels_100 | 64 | Apollo Server + Prisma | 8.42 (8.15 to 8.74) | 4 | 0.79 | 94 | 0 |

- With the indexes the four products' statements for `two_lists_100` find the same 68 buffers (72 for Apollo Server with Prisma, over 5 statements). For `three_levels_100` Provisa's one statement finds 95, against 260 for Hasura, 225 for PostGraphile and 94 for Apollo Server with Prisma over 4 statements.
- The two columns do not agree for `two_lists_100` with 1 client: Provisa's statement takes 0.67 ms alone against Hasura's 0.96 ms, yet PostgreSQL spends 3.44 ms of CPU on a Provisa request against 3.02 ms on Hasura's. The time of one run says nothing of PostgreSQL's work on the rest of each request.
- Apollo Server with Prisma sends 4 or 5 statements a request and costs PostgreSQL the least CPU with the indexes (2.01 ms with 1 client).

Each product's SQL and plan for `two_lists_100` and `three_levels_100`, and for every other form, are in `nested-hasura/2026-12-22/plans/plans-indexed.txt` and `plans-no-index.txt` (the many parents in the `-wide` files).

## Open questions

- Where Provisa's 487 ms of PostgreSQL CPU a request goes for `two_lists` without the index, when the planned draw takes 0.67 ms. The plan of one draw, run alone with its value written in, may not be the plan PostgreSQL uses for the prepared statement in the timed rounds; a run that logs the plans of the timed requests (`auto_explain`) would show it.
- The first no-index-3: Provisa's answers to the same `trip_zone` request came in two lengths, 5 bytes apart, in 43% of the warm-up. It came after `zones_page_200` with 64 clients, in which 13 requests timed out. It did not happen in the other six rounds or in the rerun. The VM is gone; the answers themselves were not kept.
- The HTTP 500 answers for `zones_few_2500` and `two_lists_100` without the index, each in a step in which other requests reached 30 seconds.
