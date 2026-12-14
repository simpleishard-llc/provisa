# Nested GraphQL reads: Provisa against Hasura, 2026-12-13 (REQ-2396, REQ-2404)

**This run is not complete.** The breakdown of each slower case, the 1 to 8 CPU table and the time of
each product's statements alone in PostgreSQL are not measured: the second VM was refused because the
project had 23 processors free and it needs 40. Each slower case below says `MISSING` where its
breakdown belongs, and `nested_slower.py` exits non-zero until every one is there.

## What was run

- Provisa 42d3c40e3b (before `feat/rust-nested-reads` landed) and Hasura v2.51.9, on the same
  PostgreSQL 16 and data: 265 zones and 2,964,624 trips (TLC, January 2024).
- n2-standard-32 Spot VMs. PostgreSQL has 2 cores (4 threads), the product under test 2 cores
  (4 threads) and 16 GB, the load generator cores of its own.
- The unrestricted tables with audit and tracing off (`lean`) come from a first VM, bench commit
  aed8010623. The restricted, audited, compile and flags tables come from a second, bench commit
  0703647025. Both products were always measured on the same VM, so compare the products within a
  table, not one table with another.
- Both products returned the same rows for a sample of the draws of every form and size but one:
  Provisa does not answer `two_lists_10000` within its 60 s limit, for any caller.
- Provisa sends decimals as strings, Hasura as numbers. No setting makes them match at this commit.
- `audited` has each product's own query log on. `restricted` is a role with a row filter and a
  masked column on the child, in both products.

## What it shows

- **Warm mix of all eight forms, values as variables.** With one client Provisa's p50 is lower
  (0.80 ms to 1.43) but it answers fewer requests a second (114 to 189), because its slow forms take
  most of the time. With 16 clients it is behind on both (5.52 ms to 4.83, 251 a second to 335).
  With 64 it is at 129 ms to 53, and 257 a second to 294.
- **Small reads.** With one client, Provisa's p50 is lower on every form at its smallest size.
- **Values written in the query text.** Provisa compiles about a third of those requests or more,
  and answers 36 a second to Hasura's 191 with one client.
- **Who answered.** Rust served every timed request of the single forms. In the mix with variables,
  under 1% compiled: a limit or date a worker had not met is part of the key of a kept plan.
- **Audit log.** At one client the small reads take up to 0.08 ms longer with it on. The two runs were on different
  VMs, so that figure is approximate.

## What to fix first

Ranked by the extra CPU one request of the form costs over Hasura's, one client, unrestricted. This
ranking comes from CPU per request, not from a breakdown, and the order may change once the
breakdowns exist. The causes of the first two were read in the SQL; those of the others are not established.

| Fix | Extra CPU per request | Where it shows |
|---|---|---|
| Two child lists under one parent are joined into a cross product ([issue 411](https://github.com/simpleishard-llc/provisa/issues/411)) | 746 ms at 1,000 rows; no answer at 10,000 | `two_lists` |
| Child to parent numbers and groups every zone before the join, where Hasura looks up one parent per row (`LATERAL`) | 94 ms at 10,000 rows, 8 ms at 1,000 | `trip_zone` |
| Long answers without an order take more CPU in the server and in PostgreSQL | 36 ms at 10,000 rows | `zone_trips_unordered` |
| Values in the query text are compiled again | 27 ms, averaged over the mix | mix, values in the text |
| Three levels take more of PostgreSQL's CPU | 11 ms at 1,000 rows | `three_levels` |

The tables that follow are written by `nested_report.py` from `nested-hasura/2026-12-13/`. A first
compile is timed in `nested-compile.json` there; it is internal and not for publication.

## Where Provisa is slower (117 cases, 117 not taken apart)

| Run | Form | Values in | Clients | Provisa p50 ms | Hasura p50 ms | Provisa req/s | Hasura req/s | Cause | Longest steps |
|---|---|---|---|---|---|---|---|---|---|
| lean | two_lists_10000 | variables | 1 | fails | 166 | 0 | 6 | no answer: provisa: HTTP 504: {"detail":"graphql request exceeded its 60s request timeout (limits.request_timeout)","code | MISSING |
| restricted | two_lists_10000 | variables | 1 | fails | 149 | 0 | 7 | no answer: provisa: HTTP 504: {"detail":"graphql request exceeded its 60s request timeout (limits.request_timeout)","code | MISSING |
| audited | two_lists_10000 | variables | 1 | fails | 166 | 0 | 6 | no answer: provisa: HTTP 504: {"detail":"graphql request exceeded its 60s request timeout (limits.request_timeout)","code | MISSING |
| audited | two_lists_1000 | variables | 1 | 471 | 9.50 | 2 | 69 | SQL: +453.50 ms of PostgreSQL's CPU; server: +398.48 ms of CPU | MISSING |
| lean | two_lists_1000 | variables | 1 | 449 | 10.00 | 2 | 66 | SQL: +404.96 ms of PostgreSQL's CPU; server: +340.82 ms of CPU | MISSING |
| audited | two_lists_1000 | variables | 64 | 8,608 | 305 | 4 | 162 | SQL: +946.29 ms of PostgreSQL's CPU; server: +676.02 ms of CPU | MISSING |
| restricted | two_lists_1000 | variables | 16 | 3,192 | 89.06 | 4 | 131 | SQL: +877.17 ms of PostgreSQL's CPU; server: +539.14 ms of CPU | MISSING |
| lean | two_lists_1000 | variables | 64 | 9,796 | 306 | 4 | 155 | SQL: +899.52 ms of PostgreSQL's CPU; server: +631.68 ms of CPU | MISSING |
| restricted | two_lists_1000 | variables | 1 | 411 | 11.85 | 2 | 60 | SQL: +399.85 ms of PostgreSQL's CPU; server: +328.12 ms of CPU | MISSING |
| lean | two_lists_1000 | variables | 16 | 2,675 | 77.73 | 4 | 133 | SQL: +879.01 ms of PostgreSQL's CPU; server: +655.41 ms of CPU | MISSING |
| audited | two_lists_1000 | variables | 16 | 2,375 | 78.00 | 4 | 139 | SQL: +869.30 ms of PostgreSQL's CPU; server: +655.22 ms of CPU | MISSING |
| restricted | two_lists_1000 | variables | 64 | 9,164 | 361 | 5 | 141 | SQL: +854.75 ms of PostgreSQL's CPU; server: +574.29 ms of CPU | MISSING |
| lean | mix | text | 1 | 6.28 | 1.41 | 36 | 191 | server: +22.86 ms of CPU; SQL: +4.48 ms of PostgreSQL's CPU; 175 of 408 requests compiled | MISSING |
| restricted | mix | text | 1 | 7.35 | 1.44 | 42 | 187 | server: +17.68 ms of CPU; SQL: +4.40 ms of PostgreSQL's CPU; 163 of 383 requests compiled | MISSING |
| audited | mix | text | 1 | 6.52 | 1.36 | 44 | 193 | server: +17.52 ms of CPU; SQL: +5.14 ms of PostgreSQL's CPU; 177 of 408 requests compiled | MISSING |
| restricted | mix | text | 16 | 11.00 | 4.38 | 116 | 529 | server: +29.30 ms of CPU; SQL: +5.94 ms of PostgreSQL's CPU; 405 of 1207 requests compiled; 2 of 1207 answered by Python | MISSING |
| audited | two_lists_100 | variables | 16 | 43.36 | 9.53 | 263 | 623 | SQL: +8.77 ms of PostgreSQL's CPU; server: +5.81 ms of CPU | MISSING |
| lean | two_lists_100 | variables | 64 | 226 | 49.70 | 277 | 660 | SQL: +8.39 ms of PostgreSQL's CPU; server: +4.39 ms of CPU | MISSING |
| audited | mix | text | 16 | 11.19 | 4.37 | 124 | 555 | server: +29.52 ms of CPU; SQL: +6.32 ms of PostgreSQL's CPU; 459 of 1288 requests compiled; 3 of 1288 answered by Python | MISSING |
| lean | mix | text | 16 | 15.61 | 4.48 | 122 | 535 | server: +29.91 ms of CPU; SQL: +6.49 ms of PostgreSQL's CPU; 582 of 1550 requests compiled; 3 of 1550 answered by Python | MISSING |
| audited | two_lists_100 | variables | 64 | 216 | 49.62 | 269 | 687 | SQL: +9.03 ms of PostgreSQL's CPU; server: +5.25 ms of CPU | MISSING |
| lean | two_lists_100 | variables | 16 | 41.17 | 9.61 | 276 | 618 | SQL: +8.02 ms of PostgreSQL's CPU; server: +4.75 ms of CPU | MISSING |
| restricted | trip_zone_10000 | variables | 16 | 1,019 | 249 | 17 | 66 | SQL: +170.19 ms of PostgreSQL's CPU; server: +19.78 ms of CPU | MISSING |
| audited | trip_zone_10000 | variables | 64 | 3,073 | 830 | 17 | 66 | SQL: +181.12 ms of PostgreSQL's CPU; server: +23.39 ms of CPU | MISSING |
| restricted | trip_zone_10000 | variables | 64 | 2,977 | 922 | 17 | 67 | SQL: +171.20 ms of PostgreSQL's CPU; server: +18.96 ms of CPU | MISSING |
| lean | trip_zone_10000 | variables | 16 | 943 | 254 | 17 | 63 | SQL: +175.67 ms of PostgreSQL's CPU; server: +20.97 ms of CPU | MISSING |
| restricted | two_lists_100 | variables | 16 | 39.82 | 10.56 | 325 | 667 | SQL: +6.29 ms of PostgreSQL's CPU; server: +4.07 ms of CPU | MISSING |
| audited | trip_zone_10000 | variables | 16 | 940 | 292 | 17 | 65 | SQL: +166.87 ms of PostgreSQL's CPU; server: +22.37 ms of CPU | MISSING |
| lean | trip_zone_10000 | variables | 64 | 3,252 | 1,081 | 17 | 62 | SQL: +172.69 ms of PostgreSQL's CPU; server: +20.29 ms of CPU | MISSING |
| restricted | trip_zone_1000 | variables | 16 | 101 | 27.79 | 163 | 527 | SQL: +16.91 ms of PostgreSQL's CPU; server: +1.37 ms of CPU | MISSING |
| restricted | two_lists_100 | variables | 64 | 190 | 52.44 | 325 | 716 | SQL: +6.72 ms of PostgreSQL's CPU; server: +3.63 ms of CPU | MISSING |
| restricted | trip_zone_1000 | variables | 64 | 385 | 106 | 163 | 527 | SQL: +16.91 ms of PostgreSQL's CPU; server: +1.05 ms of CPU | MISSING |
| audited | trip_zone_1000 | variables | 16 | 98.93 | 27.59 | 160 | 570 | SQL: +17.96 ms of PostgreSQL's CPU; server: +2.79 ms of CPU | MISSING |
| lean | trip_zone_1000 | variables | 64 | 376 | 106 | 162 | 562 | SQL: +17.62 ms of PostgreSQL's CPU; server: +1.24 ms of CPU | MISSING |
| audited | trip_zone_1000 | variables | 64 | 366 | 110 | 160 | 567 | SQL: +17.87 ms of PostgreSQL's CPU; server: +2.38 ms of CPU | MISSING |
| lean | trip_zone_1000 | variables | 16 | 97.80 | 27.93 | 162 | 564 | SQL: +17.61 ms of PostgreSQL's CPU; server: +1.58 ms of CPU | MISSING |
| lean | mix | text | 64 | 13.58 | 38.38 | 160 | 545 | server: +22.67 ms of CPU; SQL: +5.54 ms of PostgreSQL's CPU; 645 of 2005 requests compiled; 4 of 2005 answered by Python | MISSING |
| audited | two_lists_100 | variables | 1 | 7.08 | 2.18 | 98 | 217 | server: +7.33 ms of CPU; SQL: +6.58 ms of PostgreSQL's CPU | MISSING |
| audited | trip_zone_10000 | variables | 1 | 106 | 33.88 | 9 | 27 | SQL: +74.83 ms of PostgreSQL's CPU; server: +24.36 ms of CPU | MISSING |
| lean | trip_zone_10000 | variables | 1 | 104 | 33.37 | 9 | 27 | SQL: +73.49 ms of PostgreSQL's CPU; server: +20.10 ms of CPU | MISSING |
| lean | two_lists_100 | variables | 1 | 6.59 | 2.18 | 109 | 233 | SQL: +4.25 ms of PostgreSQL's CPU; server: +3.12 ms of CPU | MISSING |
| restricted | trip_zone_10000 | variables | 1 | 98.92 | 33.56 | 10 | 27 | SQL: +67.22 ms of PostgreSQL's CPU; server: +19.36 ms of CPU | MISSING |
| restricted | mix | text | 64 | 45.58 | 40.88 | 180 | 514 | server: +18.76 ms of CPU; SQL: +7.51 ms of PostgreSQL's CPU; 572 of 1807 requests compiled; 4 of 1807 answered by Python | MISSING |
| audited | mix | text | 64 | 21.87 | 38.55 | 194 | 532 | server: +18.56 ms of CPU; SQL: +6.63 ms of PostgreSQL's CPU; 617 of 1945 requests compiled; 3 of 1945 answered by Python | MISSING |
| restricted | two_lists_100 | variables | 1 | 6.46 | 2.36 | 136 | 286 | SQL: +3.34 ms of PostgreSQL's CPU; server: +2.77 ms of CPU | MISSING |
| audited | trip_zone_1000 | variables | 1 | 11.05 | 4.47 | 86 | 203 | SQL: +7.75 ms of PostgreSQL's CPU; server: +2.46 ms of CPU | MISSING |
| lean | mix | variables | 64 | 129 | 53.12 | 257 | 294 | server: +5.21 ms of CPU; SQL: +1.96 ms of PostgreSQL's CPU; 20 of 3038 requests compiled | MISSING |
| lean | trip_zone_1000 | variables | 1 | 10.82 | 4.65 | 89 | 197 | SQL: +7.07 ms of PostgreSQL's CPU; server: +1.31 ms of CPU | MISSING |
| audited | three_levels_1000 | variables | 64 | 756 | 328 | 80 | 147 | SQL: +22.60 ms of PostgreSQL's CPU; server: +3.92 ms of CPU | MISSING |
| restricted | trip_zone_1000 | variables | 1 | 10.81 | 4.72 | 89 | 187 | SQL: +6.74 ms of PostgreSQL's CPU; server: +1.28 ms of CPU | MISSING |
| audited | mix | variables | 64 | 129 | 57.89 | 258 | 279 | server: +4.72 ms of CPU; 11 of 2522 requests compiled | MISSING |
| restricted | three_levels_1000 | variables | 64 | 781 | 366 | 81 | 136 | SQL: +19.88 ms of PostgreSQL's CPU; server: +1.75 ms of CPU | MISSING |
| lean | three_levels_1000 | variables | 64 | 664 | 317 | 81 | 142 | SQL: +21.17 ms of PostgreSQL's CPU; server: +1.54 ms of CPU | MISSING |
| restricted | mix | variables | 64 | 135 | 65.78 | 259 | 257 | server: +4.12 ms of CPU; 20 of 2467 requests compiled | MISSING |
| lean | three_levels_1000 | variables | 16 | 153 | 76.31 | 82 | 129 | SQL: +17.88 ms of PostgreSQL's CPU; server: +1.98 ms of CPU | MISSING |
| audited | three_levels_100 | variables | 64 | 130 | 68.85 | 424 | 590 | SQL: +2.65 ms of PostgreSQL's CPU | MISSING |
| audited | three_levels_1000 | variables | 1 | 18.03 | 10.01 | 37 | 57 | SQL: +9.37 ms of PostgreSQL's CPU; server: +4.22 ms of CPU | MISSING |
| audited | mix | variables | 16 | 7.38 | 4.15 | 255 | 336 | server: +5.45 ms of CPU; SQL: +3.82 ms of PostgreSQL's CPU; 15 of 2444 requests compiled | MISSING |
| lean | three_levels_1000 | variables | 1 | 18.34 | 10.53 | 38 | 57 | SQL: +8.80 ms of PostgreSQL's CPU; server: +2.20 ms of CPU | MISSING |
| audited | three_levels_1000 | variables | 16 | 138 | 80.35 | 78 | 136 | SQL: +21.68 ms of PostgreSQL's CPU; server: +3.76 ms of CPU | MISSING |
| restricted | three_levels_1000 | variables | 16 | 158 | 91.91 | 81 | 129 | SQL: +18.62 ms of PostgreSQL's CPU; server: +1.62 ms of CPU | MISSING |
| lean | three_levels_100 | variables | 64 | 119 | 70.39 | 438 | 564 | SQL: +2.03 ms of PostgreSQL's CPU | MISSING |
| audited | zone_trips_100 | variables | 64 | 73.15 | 43.28 | 614 | 723 | SQL: +0.98 ms of PostgreSQL's CPU | MISSING |
| lean | zone_trips_100 | variables | 64 | 71.50 | 42.80 | 625 | 691 | SQL: +0.61 ms of PostgreSQL's CPU | MISSING |
| lean | three_levels_100 | variables | 16 | 27.65 | 16.57 | 437 | 515 | SQL: +1.38 ms of PostgreSQL's CPU | MISSING |
| lean | mix | variables | 1 | 0.80 | 1.43 | 114 | 189 | server: +3.60 ms of CPU; SQL: +3.40 ms of PostgreSQL's CPU; 7 of 1231 requests compiled | MISSING |
| restricted | three_levels_1000 | variables | 1 | 19.32 | 11.78 | 39 | 58 | SQL: +8.57 ms of PostgreSQL's CPU; server: +1.60 ms of CPU | MISSING |
| audited | mix | variables | 1 | 0.76 | 1.31 | 119 | 194 | SQL: +3.77 ms of PostgreSQL's CPU; server: +3.62 ms of CPU; 5 of 1049 requests compiled | MISSING |
| audited | zone_trips_unordered_1000 | variables | 1 | 6.91 | 4.33 | 127 | 201 | server: +2.39 ms of CPU; SQL: +1.83 ms of PostgreSQL's CPU | MISSING |
| audited | zone_trips_unordered_10000 | variables | 1 | 86.52 | 54.62 | 12 | 18 | server: +28.73 ms of CPU; SQL: +10.54 ms of PostgreSQL's CPU | MISSING |
| lean | zone_trips_unordered_10000 | variables | 1 | 86.77 | 55.33 | 11 | 18 | server: +26.45 ms of CPU; SQL: +9.57 ms of PostgreSQL's CPU | MISSING |
| audited | zone_trips_unordered_10000 | variables | 16 | 427 | 279 | 36 | 45 | server: +35.31 ms of CPU; SQL: +22.41 ms of PostgreSQL's CPU | MISSING |
| audited | zone_trips_unordered_1000 | variables | 64 | 130 | 98.59 | 401 | 610 | SQL: +3.42 ms of PostgreSQL's CPU; server: +3.05 ms of CPU | MISSING |
| audited | zone_trips_unordered_1000 | variables | 16 | 34.39 | 22.82 | 415 | 616 | SQL: +3.13 ms of PostgreSQL's CPU; server: +2.80 ms of CPU | MISSING |
| restricted | zone_trips_100 | variables | 64 | 71.20 | 47.65 | 659 | 759 | SQL: +0.80 ms of PostgreSQL's CPU | MISSING |
| restricted | mix | variables | 1 | 0.76 | 1.50 | 120 | 176 | SQL: +2.97 ms of PostgreSQL's CPU; server: +2.86 ms of CPU; 8 of 1046 requests compiled | MISSING |
| restricted | zone_trips_unordered_10000 | variables | 1 | 78.50 | 53.79 | 11 | 16 | server: +26.48 ms of CPU; SQL: +6.90 ms of PostgreSQL's CPU | MISSING |
| audited | trip_zone_100 | variables | 64 | 59.16 | 41.22 | 1,111 | 1,619 | SQL: +1.13 ms of PostgreSQL's CPU | MISSING |
| audited | trip_zone_100 | variables | 16 | 13.72 | 9.86 | 1,114 | 1,613 | SQL: +1.14 ms of PostgreSQL's CPU | MISSING |
| audited | three_levels_100 | variables | 16 | 22.35 | 15.51 | 423 | 519 | SQL: +1.74 ms of PostgreSQL's CPU; server: +0.23 ms of CPU | MISSING |
| lean | zone_trips_unordered_1000 | variables | 16 | 33.98 | 23.90 | 433 | 584 | SQL: +2.37 ms of PostgreSQL's CPU; server: +1.93 ms of CPU | MISSING |
| restricted | three_levels_100 | variables | 64 | 108 | 76.45 | 465 | 560 | SQL: +1.47 ms of PostgreSQL's CPU | MISSING |
| lean | zone_trips_unordered_1000 | variables | 1 | 6.70 | 4.73 | 130 | 184 | server: +1.47 ms of CPU; SQL: +1.19 ms of PostgreSQL's CPU | MISSING |
| lean | trip_zone_100 | variables | 16 | 13.86 | 9.88 | 1,161 | 1,608 | SQL: +0.98 ms of PostgreSQL's CPU | MISSING |
| audited | zone_trips_unordered_10000 | variables | 64 | 1,726 | 1,247 | 36 | 44 | server: +34.35 ms of CPU; SQL: +21.60 ms of PostgreSQL's CPU | MISSING |
| restricted | zone_trips_unordered_1000 | variables | 64 | 132 | 95.62 | 493 | 630 | SQL: +1.77 ms of PostgreSQL's CPU; server: +0.87 ms of CPU | MISSING |
| lean | trip_zone_100 | variables | 64 | 55.16 | 41.70 | 1,161 | 1,602 | SQL: +0.95 ms of PostgreSQL's CPU | MISSING |
| lean | zone_trips_unordered_1000 | variables | 64 | 137 | 102 | 434 | 590 | SQL: +2.44 ms of PostgreSQL's CPU; server: +1.53 ms of CPU | MISSING |
| restricted | trip_zone_100 | variables | 16 | 13.56 | 10.04 | 967 | 1,210 | SQL: +0.84 ms of PostgreSQL's CPU | MISSING |
| audited | zone_aggregate_1000 | variables | 64 | 33.41 | 24.87 | 1,907 | 2,287 | SQL: +0.35 ms of PostgreSQL's CPU | MISSING |
| lean | mix | variables | 16 | 5.52 | 4.83 | 251 | 335 | server: +6.05 ms of CPU; SQL: +4.03 ms of PostgreSQL's CPU; 22 of 2921 requests compiled | MISSING |
| restricted | trip_zone_100 | variables | 64 | 59.62 | 44.79 | 965 | 1,207 | SQL: +0.83 ms of PostgreSQL's CPU | MISSING |
| audited | zone_aggregate_1000 | variables | 16 | 7.58 | 5.73 | 1,991 | 2,403 | SQL: +0.36 ms of PostgreSQL's CPU | MISSING |
| restricted | zone_trips_unordered_10000 | variables | 16 | 478 | 367 | 34 | 40 | server: +30.69 ms of CPU; SQL: +17.44 ms of PostgreSQL's CPU | MISSING |
| restricted | zone_trips_unordered_1000 | variables | 16 | 30.30 | 23.47 | 492 | 636 | SQL: +1.83 ms of PostgreSQL's CPU; server: +1.08 ms of CPU | MISSING |
| restricted | zone_trips_unordered_1000 | variables | 1 | 6.15 | 4.86 | 150 | 187 | server: +0.87 ms of CPU; SQL: +0.81 ms of PostgreSQL's CPU | MISSING |
| restricted | three_levels_100 | variables | 16 | 21.67 | 17.25 | 457 | 513 | SQL: +0.96 ms of PostgreSQL's CPU | MISSING |
| lean | zone_trips_unordered_10000 | variables | 16 | 431 | 350 | 37 | 44 | server: +31.21 ms of CPU; SQL: +17.55 ms of PostgreSQL's CPU | MISSING |
| restricted | trip_zone_1 | variables | 16 | 3.69 | 4.20 | 2,309 | 2,836 | SQL: +0.76 ms of PostgreSQL's CPU | MISSING |
| audited | zone_aggregate_10000 | variables | 16 | 78.20 | 65.58 | 208 | 201 | server: +0.51 ms of CPU | MISSING |
| lean | zone_trips_unordered_10000 | variables | 64 | 1,637 | 1,380 | 37 | 43 | server: +30.61 ms of CPU; SQL: +15.25 ms of PostgreSQL's CPU | MISSING |
| restricted | mix | variables | 16 | 5.37 | 5.34 | 256 | 303 | server: +4.79 ms of CPU; SQL: +2.40 ms of PostgreSQL's CPU; 22 of 2381 requests compiled | MISSING |
| restricted | zone_trips_unordered_10000 | variables | 64 | 1,735 | 1,515 | 34 | 40 | server: +30.86 ms of CPU; SQL: +17.68 ms of PostgreSQL's CPU | MISSING |
| restricted | child_filter_1 | variables | 16 | 13.08 | 11.39 | 1,161 | 251 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| restricted | zone_trips_100 | variables | 16 | 9.56 | 8.43 | 654 | 680 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| audited | zone_trips_1000 | variables | 64 | 319 | 291 | 160 | 162 | server: +2.41 ms of CPU | MISSING |
| audited | child_filter_1 | variables | 16 | 14.91 | 13.68 | 1,026 | 154 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| lean | zone_aggregate_1000 | variables | 16 | 6.88 | 6.41 | 2,172 | 2,155 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| audited | zone_trips_unordered_100 | variables | 1 | 1.44 | 1.42 | 628 | 673 | server: +1.51 ms of CPU; SQL: +1.33 ms of PostgreSQL's CPU | MISSING |
| audited | zone_trips_100 | variables | 16 | 7.79 | 7.65 | 601 | 625 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| audited | zone_aggregate_10000 | variables | 64 | 310 | 299 | 208 | 204 | server: +0.21 ms of CPU | MISSING |
| lean | zone_aggregate_10000 | variables | 64 | 321 | 314 | 198 | 195 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| audited | three_levels_100 | variables | 1 | 2.69 | 2.66 | 205 | 208 | SQL: +0.91 ms of PostgreSQL's CPU; server: +0.17 ms of CPU | MISSING |
| audited | child_filter_100 | variables | 16 | 30.20 | 29.76 | 508 | 516 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| lean | zone_trips_1000 | variables | 64 | 295 | 292 | 165 | 158 | server: +0.34 ms of CPU | MISSING |
| audited | child_filter_100 | variables | 64 | 125 | 125 | 513 | 507 | both wait for PostgreSQL's CPUs, and neither uses more of them | MISSING |
| audited | child_filter_1000 | variables | 64 | 486 | 486 | 135 | 125 | server: +1.80 ms of CPU | MISSING |

## The warm mix, values as variables: audit and tracing off, unrestricted caller

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 0.80 | 13.21 | 131 | 114 | 4.71 | 7.50 |
| 1 | Hasura | 1.43 | 11.52 | 111 | 189 | 1.11 | 4.11 |
| 16 | Provisa | 5.52 | 117 | 1,066 | 251 | 7.29 | 15.96 |
| 16 | Hasura | 4.83 | 114 | 1,115 | 335 | 1.24 | 11.93 |
| 64 | Provisa | 129 | 792 | 2,010 | 257 | 6.85 | 15.58 |
| 64 | Hasura | 53.12 | 505 | 3,397 | 294 | 1.64 | 13.61 |

## The warm mix, values as variables: audit and tracing off, role with a row filter and a masked column

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 0.76 | 13.64 | 210 | 120 | 4.05 | 7.41 |
| 1 | Hasura | 1.50 | 12.95 | 103 | 176 | 1.19 | 4.43 |
| 16 | Provisa | 5.37 | 143 | 1,021 | 256 | 6.14 | 15.61 |
| 16 | Hasura | 5.34 | 136 | 1,245 | 303 | 1.35 | 13.21 |
| 64 | Provisa | 135 | 773 | 1,243 | 259 | 5.86 | 15.47 |
| 64 | Hasura | 65.78 | 512 | 3,302 | 257 | 1.74 | 15.53 |

## The warm mix, values as variables: each product's query log on, unrestricted caller

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 0.76 | 13.27 | 121 | 119 | 4.64 | 7.80 |
| 1 | Hasura | 1.31 | 11.13 | 110 | 194 | 1.03 | 4.03 |
| 16 | Provisa | 7.38 | 132 | 870 | 255 | 6.60 | 15.70 |
| 16 | Hasura | 4.15 | 108 | 1,201 | 336 | 1.14 | 11.88 |
| 64 | Provisa | 129 | 770 | 1,575 | 258 | 6.32 | 15.52 |
| 64 | Hasura | 57.89 | 478 | 3,274 | 279 | 1.60 | 14.33 |

## The warm mix, values in the text: audit and tracing off, unrestricted caller

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 6.28 | 39.59 | 189 | 36 | 23.96 | 8.55 |
| 1 | Hasura | 1.41 | 11.56 | 105 | 191 | 1.10 | 4.07 |
| 16 | Provisa | 15.61 | 326 | 896 | 122 | 31.11 | 13.96 |
| 16 | Hasura | 4.48 | 77.14 | 672 | 535 | 1.20 | 7.47 |
| 64 | Provisa | 13.58 | 1,760 | 2,428 | 160 | 24.26 | 12.88 |
| 64 | Hasura | 38.38 | 285 | 1,731 | 545 | 1.59 | 7.34 |

## The warm mix, values in the text: audit and tracing off, role with a row filter and a masked column

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 7.35 | 44.80 | 189 | 42 | 18.83 | 8.53 |
| 1 | Hasura | 1.44 | 12.94 | 102 | 187 | 1.15 | 4.14 |
| 16 | Provisa | 11.00 | 518 | 1,150 | 116 | 30.57 | 13.50 |
| 16 | Hasura | 4.38 | 97.46 | 613 | 529 | 1.27 | 7.56 |
| 64 | Provisa | 45.58 | 1,525 | 1,995 | 180 | 20.44 | 15.30 |
| 64 | Hasura | 40.88 | 320 | 1,767 | 514 | 1.68 | 7.79 |

## The warm mix, values in the text: each product's query log on, unrestricted caller

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 6.52 | 38.74 | 381 | 44 | 18.58 | 9.20 |
| 1 | Hasura | 1.36 | 11.42 | 112 | 193 | 1.06 | 4.06 |
| 16 | Provisa | 11.19 | 340 | 902 | 124 | 30.71 | 13.52 |
| 16 | Hasura | 4.37 | 79.07 | 595 | 555 | 1.19 | 7.20 |
| 64 | Provisa | 21.87 | 1,164 | 1,563 | 194 | 20.15 | 14.14 |
| 64 | Hasura | 38.55 | 295 | 1,893 | 532 | 1.60 | 7.52 |

## Who answered Provisa's timed requests

| Form | Values in | Rust, kept plan | Python, kept plan | Compiled | Served by |
|---|---|---|---|---|---|
| zone_trips_1 | variables | 92,934 | 0 | 0 | Rust |
| zone_trips_100 | variables | 9,371 | 0 | 0 | Rust |
| zone_trips_1000 | variables | 2,376 | 0 | 0 | Rust |
| zone_trips_10000 | variables | 635 | 0 | 0 | Rust |
| zone_trips_unordered_1 | variables | 198,333 | 0 | 0 | Rust |
| zone_trips_unordered_100 | variables | 36,158 | 0 | 0 | Rust |
| zone_trips_unordered_1000 | variables | 5,557 | 0 | 0 | Rust |
| zone_trips_unordered_10000 | variables | 786 | 0 | 0 | Rust |
| zones_few_2500 | variables | 8,598 | 0 | 0 | Rust |
| zones_page_200 | variables | 47,272 | 0 | 0 | Rust |
| trip_zone_1 | variables | 62,190 | 0 | 0 | Rust |
| trip_zone_100 | variables | 15,795 | 0 | 0 | Rust |
| trip_zone_1000 | variables | 2,325 | 0 | 0 | Rust |
| trip_zone_10000 | variables | 428 | 0 | 0 | Rust |
| two_lists_2 | variables | 57,723 | 0 | 0 | Rust |
| two_lists_100 | variables | 3,777 | 0 | 0 | Rust |
| two_lists_1000 | variables | 193 | 0 | 0 | Rust |
| three_levels_1 | variables | 36,710 | 0 | 0 | Rust |
| three_levels_100 | variables | 6,023 | 0 | 0 | Rust |
| three_levels_1000 | variables | 1,178 | 0 | 0 | Rust |
| three_levels_10000 | variables | 567 | 0 | 0 | Rust |
| child_filter_1 | variables | 14,180 | 0 | 0 | Rust |
| child_filter_100 | variables | 6,889 | 0 | 0 | Rust |
| child_filter_1000 | variables | 1,846 | 0 | 0 | Rust |
| child_filter_10000 | variables | 973 | 0 | 0 | Rust |
| parent_filter_1 | variables | 226,856 | 0 | 0 | Rust |
| parent_filter_100 | variables | 65,927 | 0 | 0 | Rust |
| zone_aggregate_1 | variables | 197,616 | 0 | 0 | Rust |
| zone_aggregate_100 | variables | 125,252 | 0 | 0 | Rust |
| zone_aggregate_1000 | variables | 27,819 | 0 | 0 | Rust |
| zone_aggregate_10000 | variables | 4,071 | 0 | 0 | Rust |
| mix | variables | 7,141 | 0 | 49 | Rust 99.3%, compiled 0.7% |
| mix | text | 2,554 | 7 | 1,402 | Rust 64.4%, Python, kept plan 0.2%, compiled 35.4% |

## Timed requests that compiled

| Run | Form | Reason | Compiles | Documents | One of them |
|---|---|---|---|---|---|
| lean | mix (variables) | new values of a known document | 49 | 1 | `query ($zone: Int!, $since: DateTime!, $until: DateTime!, $n: Int!) { pb__taxiZones(where: {locationId: {eq: $zone}}) { locationId zone taxiTrips( whe` |
| lean | mix (text) | a document not seen before | 88 | 57 | `{ pb__taxiZones( where: {locationId: {gt: 117}} order_by: {locationId: asc} limit: 20 ) { locationId zone taxiTrips(order_by: [{pickupDatetime: asc}, ` |
| restricted | mix (variables) | new values of a known document | 50 | 1 | `query ($zone: Int!, $since: DateTime!, $until: DateTime!, $n: Int!) { pb__taxiZones(where: {locationId: {eq: $zone}}) { locationId zone taxiTrips( whe` |
| restricted | mix (text) | a document not seen before | 79 | 57 | `{ pb__taxiZones(where: {locationId: {eq: 116}}) { locationId zone taxiTrips { tripId vendorId passengerCount tripDistance pickupZoneId dropoffZoneId f` |
| audited | mix (variables) | new values of a known document | 31 | 1 | `query ($zone: Int!, $since: DateTime!, $until: DateTime!, $n: Int!) { pb__taxiZones(where: {locationId: {eq: $zone}}) { locationId zone taxiTrips( whe` |
| audited | mix (text) | a document not seen before | 89 | 59 | `{ pb__taxiZones(where: {locationId: {eq: 16}}) { locationId zone } pb__taxiTripsAggregate(where: {pickupZoneId: {eq: 16}}) { aggregate { count sum { t` |

## Each form: audit and tracing off, unrestricted caller

| Form | Clients | Provisa p50 ms | Provisa p95 ms | Provisa req/s | Provisa server CPU ms | Provisa PostgreSQL CPU ms | Hasura p50 ms | Hasura p95 ms | Hasura req/s | Hasura server CPU ms | Hasura PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | 0.33 | 1.02 | 2,265 | 0.19 | 0.32 | 0.92 | 1.51 | 961 | 0.79 | 0.20 |
| zone_trips_1 | 16 | 1.24 | 5.99 | 7,313 | 0.22 | 0.54 | 7.72 | 9.40 | 2,183 | 1.13 | 0.25 |
| zone_trips_1 | 64 | 7.55 | 17.22 | 7,254 | 0.22 | 0.55 | 35.60 | 43.30 | 1,856 | 1.34 | 0.28 |
| zone_trips_100 | 1 | 1.04 | 4.13 | 310 | 0.46 | 2.91 | 1.75 | 5.04 | 255 | 0.94 | 2.94 |
| zone_trips_100 | 16 | 6.93 | 36.66 | 619 | 0.51 | 6.46 | 7.48 | 35.75 | 603 | 1.02 | 6.64 |
| zone_trips_100 | 64 | 71.50 | 194 | 625 | 0.54 | 6.40 | 42.80 | 139 | 691 | 1.42 | 5.79 |
| zone_trips_1000 | 1 | 7.16 | 25.26 | 80 | 2.05 | 11.13 | 9.33 | 27.16 | 69 | 1.64 | 12.95 |
| zone_trips_1000 | 16 | 62.26 | 183 | 164 | 2.23 | 24.29 | 74.06 | 215 | 144 | 1.60 | 27.81 |
| zone_trips_1000 | 64 | 295 | 660 | 165 | 2.24 | 24.18 | 292 | 732 | 158 | 1.91 | 25.28 |
| zone_trips_10000 | 1 | 92.53 | 122 | 11 | 16.27 | 84.74 | 106 | 139 | 9 | 4.05 | 104 |
| zone_trips_10000 | 16 | 538 | 999 | 28 | 16.49 | 142 | 700 | 1,211 | 22 | 4.33 | 182 |
| zone_trips_10000 | 64 | 2,127 | 2,983 | 28 | 16.71 | 142 | 2,556 | 4,578 | 20 | 4.72 | 203 |
| zone_trips_unordered_1 | 1 | 0.23 | 0.32 | 4,066 | 0.17 | 0.15 | 0.85 | 1.11 | 1,151 | 0.72 | 0.09 |
| zone_trips_unordered_1 | 16 | 0.91 | 1.78 | 15,898 | 0.21 | 0.23 | 7.29 | 8.36 | 2,233 | 1.07 | 0.12 |
| zone_trips_unordered_1 | 64 | 3.87 | 6.28 | 15,995 | 0.22 | 0.24 | 32.30 | 38.70 | 1,946 | 1.18 | 0.13 |
| zone_trips_unordered_100 | 1 | 1.20 | 1.58 | 793 | 0.50 | 0.80 | 1.45 | 1.71 | 658 | 0.79 | 0.62 |
| zone_trips_unordered_100 | 16 | 4.89 | 10.95 | 2,894 | 0.59 | 1.37 | 7.85 | 9.19 | 2,019 | 1.16 | 0.78 |
| zone_trips_unordered_100 | 64 | 21.69 | 32.24 | 2,871 | 0.58 | 1.39 | 35.20 | 41.81 | 1,789 | 1.29 | 0.86 |
| zone_trips_unordered_1000 | 1 | 6.70 | 12.52 | 130 | 2.77 | 5.15 | 4.73 | 8.01 | 184 | 1.30 | 3.96 |
| zone_trips_unordered_1000 | 16 | 33.98 | 67.51 | 433 | 3.30 | 9.21 | 23.90 | 51.82 | 584 | 1.37 | 6.84 |
| zone_trips_unordered_1000 | 64 | 137 | 238 | 434 | 3.29 | 9.22 | 102 | 186 | 590 | 1.76 | 6.79 |
| zone_trips_unordered_10000 | 1 | 86.77 | 118 | 11 | 30.56 | 60.87 | 55.33 | 73.83 | 18 | 4.11 | 51.30 |
| zone_trips_unordered_10000 | 16 | 431 | 675 | 37 | 36.13 | 109 | 350 | 570 | 44 | 4.93 | 91.66 |
| zone_trips_unordered_10000 | 64 | 1,637 | 2,436 | 37 | 35.87 | 109 | 1,380 | 2,320 | 43 | 5.25 | 93.58 |
| zones_few_2500 | 1 | 6.21 | 7.52 | 155 | 3.41 | 5.36 | 9.84 | 11.45 | 100 | 1.74 | 8.50 |
| zones_few_2500 | 16 | 36.86 | 54.61 | 427 | 4.73 | 9.34 | 59.56 | 91.65 | 259 | 1.95 | 15.44 |
| zones_few_2500 | 64 | 152 | 190 | 422 | 4.88 | 9.47 | 244 | 414 | 260 | 2.26 | 15.40 |
| zones_page_200 | 1 | 0.93 | 1.12 | 974 | 0.45 | 0.62 | 1.79 | 2.06 | 526 | 0.96 | 0.82 |
| zones_page_200 | 16 | 3.73 | 8.13 | 3,839 | 0.58 | 1.03 | 9.37 | 11.10 | 1,698 | 1.36 | 1.07 |
| zones_page_200 | 64 | 16.84 | 25.72 | 3,780 | 0.58 | 1.06 | 41.01 | 47.81 | 1,534 | 1.48 | 1.15 |
| trip_zone_1 | 1 | 0.56 | 0.71 | 1,752 | 0.19 | 0.43 | 0.88 | 1.12 | 1,105 | 0.76 | 0.09 |
| trip_zone_1 | 16 | 2.97 | 6.90 | 4,798 | 0.22 | 0.83 | 8.02 | 9.12 | 1,982 | 1.14 | 0.11 |
| trip_zone_1 | 64 | 13.12 | 19.25 | 4,756 | 0.22 | 0.84 | 33.90 | 40.24 | 1,857 | 1.23 | 0.13 |
| trip_zone_100 | 1 | 1.76 | 1.86 | 540 | 0.45 | 1.57 | 2.06 | 2.30 | 463 | 0.86 | 1.21 |
| trip_zone_100 | 16 | 13.86 | 23.26 | 1,161 | 0.55 | 3.44 | 9.88 | 16.57 | 1,608 | 1.11 | 2.46 |
| trip_zone_100 | 64 | 55.16 | 69.16 | 1,161 | 0.55 | 3.45 | 41.70 | 64.57 | 1,602 | 1.54 | 2.49 |
| trip_zone_1000 | 1 | 10.82 | 11.04 | 89 | 2.65 | 10.57 | 4.65 | 5.00 | 197 | 1.33 | 3.50 |
| trip_zone_1000 | 16 | 97.80 | 129 | 162 | 3.09 | 24.69 | 27.93 | 36.78 | 564 | 1.51 | 7.08 |
| trip_zone_1000 | 64 | 376 | 525 | 162 | 3.15 | 24.75 | 106 | 170 | 562 | 1.91 | 7.12 |
| trip_zone_10000 | 1 | 104 | 105 | 9 | 24.22 | 105 | 33.37 | 34.46 | 27 | 4.12 | 31.11 |
| trip_zone_10000 | 16 | 943 | 1,344 | 17 | 26.22 | 239 | 254 | 295 | 63 | 5.25 | 63.12 |
| trip_zone_10000 | 64 | 3,252 | 4,687 | 17 | 25.73 | 237 | 1,081 | 1,788 | 62 | 5.44 | 64.25 |
| two_lists_2 | 1 | 0.44 | 1.01 | 1,596 | 0.22 | 0.48 | 1.19 | 1.93 | 710 | 1.04 | 0.32 |
| two_lists_2 | 16 | 2.03 | 11.11 | 4,477 | 0.24 | 0.89 | 10.70 | 13.50 | 1,460 | 1.50 | 0.38 |
| two_lists_2 | 64 | 12.67 | 28.85 | 4,448 | 0.24 | 0.90 | 44.59 | 53.58 | 1,507 | 1.65 | 0.42 |
| two_lists_100 | 1 | 6.59 | 10.97 | 109 | 4.31 | 7.33 | 2.18 | 6.20 | 233 | 1.19 | 3.07 |
| two_lists_100 | 16 | 41.17 | 79.89 | 276 | 6.08 | 14.49 | 9.61 | 45.13 | 618 | 1.33 | 6.47 |
| two_lists_100 | 64 | 226 | 327 | 277 | 6.16 | 14.45 | 49.70 | 171 | 660 | 1.77 | 6.06 |
| two_lists_1000 | 1 | 449 | 464 | 2 | 343 | 418 | 10.00 | 19.83 | 66 | 1.81 | 13.44 |
| two_lists_1000 | 16 | 2,675 | 5,412 | 4 | 657 | 909 | 77.73 | 165 | 133 | 1.91 | 30.16 |
| two_lists_1000 | 64 | 9,796 | 16,655 | 4 | 634 | 925 | 306 | 695 | 155 | 2.19 | 25.87 |
| two_lists_10000 | 1 | fails |  |  |  |  | 166 | 237 | 6 | 4.60 | 160 |
| three_levels_1 | 1 | 0.78 | 1.47 | 1,101 | 0.22 | 0.75 | 1.00 | 1.66 | 880 | 0.86 | 0.23 |
| three_levels_1 | 16 | 4.75 | 12.12 | 2,805 | 0.24 | 1.42 | 8.96 | 10.71 | 1,752 | 1.28 | 0.27 |
| three_levels_1 | 64 | 20.32 | 43.38 | 2,735 | 0.24 | 1.46 | 40.59 | 47.69 | 1,549 | 1.41 | 0.29 |
| three_levels_100 | 1 | 2.65 | 5.62 | 205 | 0.73 | 4.43 | 2.88 | 5.88 | 200 | 1.13 | 3.81 |
| three_levels_100 | 16 | 27.65 | 54.57 | 437 | 0.68 | 9.14 | 16.57 | 42.83 | 515 | 1.27 | 7.77 |
| three_levels_100 | 64 | 119 | 246 | 438 | 0.80 | 9.13 | 70.39 | 172 | 564 | 1.66 | 7.10 |
| three_levels_1000 | 1 | 18.34 | 45.02 | 38 | 3.96 | 24.34 | 10.53 | 36.93 | 57 | 1.76 | 15.54 |
| three_levels_1000 | 16 | 153 | 351 | 82 | 3.81 | 48.80 | 76.31 | 242 | 129 | 1.83 | 30.92 |
| three_levels_1000 | 64 | 664 | 1,493 | 81 | 3.69 | 49.25 | 317 | 775 | 142 | 2.15 | 28.08 |
| three_levels_10000 | 1 | 105 | 141 | 9 | 29.12 | 90.70 | 119 | 150 | 8 | 5.68 | 114 |
| three_levels_10000 | 16 | 629 | 996 | 25 | 31.87 | 161 | 662 | 1,408 | 20 | 5.37 | 200 |
| three_levels_10000 | 64 | 2,300 | 3,293 | 25 | 33.23 | 158 | 2,718 | 4,911 | 18 | 6.02 | 221 |
| child_filter_1 | 1 | 2.43 | 4.02 | 412 | 0.31 | 2.27 | 3.32 | 4.88 | 301 | 1.07 | 2.22 |
| child_filter_1 | 16 | 13.99 | 32.51 | 1,073 | 0.31 | 3.73 | 14.57 | 31.19 | 348 | 1.21 | 11.48 |
| child_filter_1 | 64 | 58.36 | 81.36 | 1,087 | 0.31 | 3.68 | 84.70 | 240 | 315 | 1.65 | 12.70 |
| child_filter_100 | 1 | 4.86 | 8.10 | 203 | 0.64 | 4.56 | 6.09 | 9.45 | 163 | 1.35 | 4.79 |
| child_filter_100 | 16 | 29.06 | 57.66 | 520 | 0.61 | 7.69 | 30.91 | 58.73 | 500 | 1.29 | 8.00 |
| child_filter_100 | 64 | 123 | 181 | 518 | 0.60 | 7.72 | 124 | 223 | 499 | 1.62 | 8.02 |
| child_filter_1000 | 1 | 19.06 | 27.28 | 52 | 2.69 | 17.79 | 20.40 | 28.55 | 49 | 1.76 | 18.69 |
| child_filter_1000 | 16 | 108 | 208 | 138 | 2.36 | 28.98 | 127 | 191 | 126 | 1.75 | 31.69 |
| child_filter_1000 | 64 | 474 | 603 | 135 | 2.41 | 29.55 | 490 | 864 | 127 | 2.03 | 31.60 |
| child_filter_10000 | 1 | 55.04 | 69.73 | 17 | 15.50 | 49.73 | 72.07 | 86.37 | 13 | 3.95 | 71.34 |
| child_filter_10000 | 16 | 345 | 500 | 45 | 17.60 | 88.89 | 522 | 734 | 31 | 4.68 | 130 |
| child_filter_10000 | 64 | 1,214 | 2,006 | 45 | 16.79 | 88.41 | 1,839 | 3,159 | 30 | 4.75 | 134 |
| parent_filter_1 | 1 | 0.20 | 0.26 | 4,763 | 0.17 | 0.12 | 0.94 | 1.12 | 1,039 | 0.64 | 0.27 |
| parent_filter_1 | 16 | 0.81 | 1.49 | 18,078 | 0.20 | 0.21 | 6.51 | 7.37 | 2,456 | 0.96 | 0.32 |
| parent_filter_1 | 64 | 3.26 | 5.66 | 18,417 | 0.20 | 0.21 | 27.91 | 33.51 | 2,264 | 1.02 | 0.36 |
| parent_filter_100 | 1 | 0.55 | 0.66 | 1,763 | 0.19 | 0.42 | 1.34 | 1.55 | 728 | 0.68 | 0.63 |
| parent_filter_100 | 16 | 3.06 | 5.50 | 5,122 | 0.22 | 0.78 | 6.60 | 7.98 | 2,472 | 0.99 | 0.93 |
| parent_filter_100 | 64 | 11.49 | 19.05 | 5,096 | 0.24 | 0.78 | 29.72 | 35.53 | 2,102 | 1.08 | 0.93 |
| zone_aggregate_1 | 1 | 0.24 | 0.33 | 3,941 | 0.24 | 0.11 | 0.81 | 1.01 | 1,202 | 0.67 | 0.09 |
| zone_aggregate_1 | 16 | 0.82 | 2.04 | 15,732 | 0.25 | 0.18 | 6.87 | 7.76 | 2,317 | 1.02 | 0.11 |
| zone_aggregate_1 | 64 | 3.45 | 7.57 | 15,687 | 0.25 | 0.19 | 30.07 | 36.10 | 2,089 | 1.11 | 0.13 |
| zone_aggregate_100 | 1 | 0.45 | 0.59 | 2,188 | 0.23 | 0.29 | 1.00 | 1.21 | 991 | 0.69 | 0.26 |
| zone_aggregate_100 | 16 | 1.49 | 2.49 | 10,177 | 0.28 | 0.39 | 6.93 | 7.89 | 2,296 | 1.03 | 0.31 |
| zone_aggregate_100 | 64 | 6.38 | 9.00 | 10,383 | 0.28 | 0.38 | 29.61 | 35.52 | 2,119 | 1.10 | 0.37 |
| zone_aggregate_1000 | 1 | 1.38 | 2.44 | 666 | 0.27 | 1.32 | 1.91 | 2.95 | 489 | 0.70 | 1.30 |
| zone_aggregate_1000 | 16 | 6.88 | 13.18 | 2,172 | 0.28 | 1.84 | 6.41 | 14.98 | 2,155 | 0.91 | 1.84 |
| zone_aggregate_1000 | 64 | 28.33 | 38.79 | 2,220 | 0.29 | 1.80 | 30.72 | 43.95 | 2,021 | 1.18 | 1.81 |
| zone_aggregate_10000 | 1 | 13.85 | 18.47 | 75 | 0.92 | 13.12 | 14.79 | 19.43 | 70 | 1.22 | 13.12 |
| zone_aggregate_10000 | 16 | 74.05 | 136 | 198 | 0.75 | 20.23 | 81.78 | 126 | 196 | 1.06 | 20.37 |
| zone_aggregate_10000 | 64 | 321 | 411 | 198 | 0.76 | 20.22 | 314 | 540 | 195 | 1.45 | 20.55 |

## Each form: audit and tracing off, role with a row filter and a masked column

| Form | Clients | Provisa p50 ms | Provisa p95 ms | Provisa req/s | Provisa server CPU ms | Provisa PostgreSQL CPU ms | Hasura p50 ms | Hasura p95 ms | Hasura req/s | Hasura server CPU ms | Hasura PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | 0.31 | 0.86 | 2,372 | 0.18 | 0.29 | 1.02 | 1.81 | 863 | 0.88 | 0.22 |
| zone_trips_1 | 16 | 1.34 | 5.98 | 7,323 | 0.22 | 0.54 | 5.52 | 10.25 | 2,645 | 1.21 | 0.28 |
| zone_trips_1 | 64 | 7.66 | 17.32 | 7,226 | 0.22 | 0.55 | 37.41 | 46.84 | 1,767 | 1.49 | 0.28 |
| zone_trips_100 | 1 | 1.27 | 5.31 | 281 | 0.51 | 3.24 | 2.00 | 5.72 | 231 | 1.00 | 3.25 |
| zone_trips_100 | 16 | 9.56 | 40.36 | 654 | 0.54 | 6.12 | 8.43 | 41.15 | 680 | 1.13 | 5.88 |
| zone_trips_100 | 64 | 71.20 | 211 | 659 | 0.56 | 6.07 | 47.65 | 158 | 759 | 1.56 | 5.27 |
| zone_trips_1000 | 1 | 9.01 | 29.32 | 80 | 2.11 | 11.21 | 11.04 | 29.97 | 68 | 1.70 | 12.93 |
| zone_trips_1000 | 16 | 75.75 | 227 | 155 | 2.27 | 25.80 | 81.70 | 271 | 143 | 1.74 | 28.01 |
| zone_trips_1000 | 64 | 298 | 762 | 159 | 2.30 | 25.20 | 344 | 900 | 151 | 2.08 | 26.53 |
| zone_trips_10000 | 1 | 87.29 | 116 | 11 | 15.50 | 81.93 | 103 | 131 | 10 | 4.70 | 99.72 |
| zone_trips_10000 | 16 | 531 | 953 | 29 | 15.41 | 138 | 665 | 1,121 | 23 | 4.21 | 177 |
| zone_trips_10000 | 64 | 2,065 | 2,748 | 29 | 15.97 | 137 | 2,461 | 4,258 | 21 | 4.63 | 188 |
| zone_trips_unordered_1 | 1 | 0.25 | 0.31 | 3,956 | 0.17 | 0.14 | 0.96 | 1.27 | 1,005 | 0.82 | 0.11 |
| zone_trips_unordered_1 | 16 | 0.94 | 1.68 | 15,778 | 0.21 | 0.24 | 8.23 | 9.77 | 2,072 | 1.17 | 0.13 |
| zone_trips_unordered_1 | 64 | 3.89 | 6.19 | 16,094 | 0.21 | 0.24 | 36.06 | 42.99 | 1,745 | 1.31 | 0.14 |
| zone_trips_unordered_100 | 1 | 1.18 | 1.66 | 788 | 0.49 | 0.79 | 1.62 | 2.05 | 588 | 0.92 | 0.65 |
| zone_trips_unordered_100 | 16 | 4.95 | 11.05 | 2,874 | 0.57 | 1.38 | 6.20 | 10.11 | 2,457 | 1.21 | 0.90 |
| zone_trips_unordered_100 | 64 | 21.94 | 33.46 | 2,860 | 0.57 | 1.40 | 37.73 | 44.85 | 1,706 | 1.37 | 0.90 |
| zone_trips_unordered_1000 | 1 | 6.15 | 10.61 | 150 | 2.18 | 4.58 | 4.86 | 7.74 | 187 | 1.31 | 3.77 |
| zone_trips_unordered_1000 | 16 | 30.30 | 55.02 | 492 | 2.46 | 8.11 | 23.47 | 43.21 | 636 | 1.39 | 6.28 |
| zone_trips_unordered_1000 | 64 | 132 | 181 | 493 | 2.57 | 8.11 | 95.62 | 173 | 630 | 1.70 | 6.34 |
| zone_trips_unordered_10000 | 1 | 78.50 | 122 | 11 | 31.14 | 64.78 | 53.79 | 81.68 | 16 | 4.66 | 57.88 |
| zone_trips_unordered_10000 | 16 | 478 | 711 | 34 | 35.91 | 116 | 367 | 561 | 40 | 5.21 | 98.86 |
| zone_trips_unordered_10000 | 64 | 1,735 | 2,478 | 34 | 36.19 | 117 | 1,515 | 2,374 | 40 | 5.34 | 99.21 |
| zones_few_2500 | 1 | 7.50 | 9.06 | 128 | 3.37 | 6.79 | 11.01 | 12.78 | 89 | 1.84 | 9.47 |
| zones_few_2500 | 16 | 43.66 | 65.01 | 355 | 4.33 | 11.25 | 65.83 | 90.52 | 239 | 2.07 | 16.75 |
| zones_few_2500 | 64 | 170 | 234 | 357 | 4.37 | 11.20 | 255 | 413 | 236 | 2.38 | 16.94 |
| zones_page_200 | 1 | 1.07 | 1.34 | 852 | 0.47 | 0.74 | 1.94 | 2.23 | 489 | 1.04 | 0.90 |
| zones_page_200 | 16 | 4.12 | 9.07 | 3,443 | 0.53 | 1.15 | 9.94 | 11.91 | 1,639 | 1.44 | 1.19 |
| zones_page_200 | 64 | 18.51 | 27.32 | 3,393 | 0.53 | 1.18 | 42.94 | 50.74 | 1,462 | 1.57 | 1.25 |
| trip_zone_1 | 1 | 0.60 | 0.92 | 991 | 0.23 | 0.85 | 1.01 | 1.62 | 653 | 0.89 | 0.60 |
| trip_zone_1 | 16 | 3.69 | 11.21 | 2,309 | 0.23 | 1.73 | 4.20 | 10.41 | 2,836 | 1.16 | 0.97 |
| trip_zone_1 | 64 | 21.24 | 59.25 | 2,288 | 0.24 | 1.75 | 37.99 | 47.12 | 1,713 | 1.42 | 0.83 |
| trip_zone_100 | 1 | 1.79 | 2.26 | 449 | 0.48 | 1.95 | 2.21 | 2.75 | 371 | 0.99 | 1.60 |
| trip_zone_100 | 16 | 13.56 | 29.43 | 967 | 0.54 | 4.13 | 10.04 | 20.37 | 1,210 | 1.17 | 3.30 |
| trip_zone_100 | 64 | 59.62 | 109 | 965 | 0.54 | 4.14 | 44.79 | 88.93 | 1,207 | 1.63 | 3.31 |
| trip_zone_1000 | 1 | 10.81 | 11.17 | 89 | 2.65 | 10.47 | 4.72 | 5.29 | 187 | 1.37 | 3.74 |
| trip_zone_1000 | 16 | 101 | 138 | 163 | 2.97 | 24.47 | 27.79 | 43.96 | 527 | 1.59 | 7.56 |
| trip_zone_1000 | 64 | 385 | 545 | 163 | 2.96 | 24.49 | 106 | 203 | 527 | 1.91 | 7.59 |
| trip_zone_10000 | 1 | 98.92 | 99.91 | 10 | 23.48 | 98.29 | 33.56 | 34.90 | 27 | 4.12 | 31.07 |
| trip_zone_10000 | 16 | 1,019 | 1,403 | 17 | 24.91 | 231 | 249 | 284 | 66 | 5.13 | 60.49 |
| trip_zone_10000 | 64 | 2,977 | 5,109 | 17 | 24.57 | 231 | 922 | 1,711 | 67 | 5.61 | 59.38 |
| two_lists_2 | 1 | 0.45 | 1.03 | 1,580 | 0.22 | 0.47 | 1.32 | 2.03 | 657 | 1.15 | 0.32 |
| two_lists_2 | 16 | 2.07 | 8.95 | 4,494 | 0.25 | 0.89 | 12.34 | 15.82 | 1,267 | 1.65 | 0.36 |
| two_lists_2 | 64 | 12.56 | 27.79 | 4,443 | 0.24 | 0.90 | 17.85 | 126 | 1,726 | 1.73 | 0.42 |
| two_lists_100 | 1 | 6.46 | 10.72 | 136 | 4.04 | 5.52 | 2.36 | 6.50 | 286 | 1.27 | 2.18 |
| two_lists_100 | 16 | 39.82 | 79.26 | 325 | 5.60 | 12.28 | 10.56 | 45.44 | 667 | 1.53 | 5.99 |
| two_lists_100 | 64 | 190 | 318 | 325 | 5.61 | 12.31 | 52.44 | 171 | 716 | 1.98 | 5.58 |
| two_lists_1000 | 1 | 411 | 445 | 2 | 330 | 415 | 11.85 | 37.14 | 60 | 1.98 | 14.78 |
| two_lists_1000 | 16 | 3,192 | 4,290 | 4 | 541 | 908 | 89.06 | 216 | 131 | 2.12 | 30.54 |
| two_lists_1000 | 64 | 9,164 | 15,863 | 5 | 577 | 883 | 361 | 745 | 141 | 2.40 | 28.32 |
| two_lists_10000 | 1 | fails |  |  |  |  | 149 | 219 | 7 | 4.70 | 149 |
| three_levels_1 | 1 | 0.76 | 1.26 | 1,149 | 0.21 | 0.73 | 1.09 | 1.63 | 818 | 0.94 | 0.23 |
| three_levels_1 | 16 | 4.39 | 13.51 | 2,788 | 0.22 | 1.43 | 6.64 | 11.21 | 2,277 | 1.33 | 0.30 |
| three_levels_1 | 64 | 21.08 | 39.24 | 2,763 | 0.23 | 1.45 | 39.60 | 47.83 | 1,745 | 1.46 | 0.29 |
| three_levels_100 | 1 | 2.74 | 5.75 | 241 | 0.63 | 3.74 | 2.95 | 5.70 | 235 | 1.11 | 3.06 |
| three_levels_100 | 16 | 21.67 | 48.92 | 457 | 0.68 | 8.75 | 17.25 | 43.73 | 513 | 1.31 | 7.78 |
| three_levels_100 | 64 | 108 | 258 | 465 | 0.69 | 8.60 | 76.45 | 175 | 560 | 1.71 | 7.14 |
| three_levels_1000 | 1 | 19.32 | 47.50 | 39 | 3.50 | 23.80 | 11.78 | 38.02 | 58 | 1.89 | 15.23 |
| three_levels_1000 | 16 | 158 | 363 | 81 | 3.52 | 49.55 | 91.91 | 312 | 129 | 1.90 | 30.94 |
| three_levels_1000 | 64 | 781 | 1,111 | 81 | 3.94 | 49.23 | 366 | 932 | 136 | 2.19 | 29.35 |
| three_levels_10000 | 1 | 98.65 | 126 | 10 | 25.80 | 84.83 | 113 | 139 | 9 | 5.40 | 110 |
| three_levels_10000 | 16 | 538 | 872 | 29 | 28.07 | 140 | 723 | 1,056 | 22 | 5.41 | 179 |
| three_levels_10000 | 64 | 1,843 | 3,169 | 29 | 29.15 | 137 | 2,615 | 3,979 | 20 | 5.59 | 200 |
| child_filter_1 | 1 | 2.23 | 3.75 | 451 | 0.29 | 2.04 | 3.21 | 4.66 | 316 | 1.03 | 2.10 |
| child_filter_1 | 16 | 13.08 | 26.58 | 1,161 | 0.28 | 3.44 | 11.39 | 37.37 | 251 | 1.25 | 15.89 |
| child_filter_1 | 64 | 55.64 | 84.52 | 1,149 | 0.29 | 3.48 | 78.75 | 198 | 361 | 1.66 | 11.09 |
| child_filter_100 | 1 | 4.64 | 7.38 | 215 | 0.59 | 4.30 | 5.68 | 8.49 | 174 | 1.29 | 4.44 |
| child_filter_100 | 16 | 27.96 | 50.78 | 551 | 0.59 | 7.26 | 29.22 | 52.99 | 529 | 1.37 | 7.56 |
| child_filter_100 | 64 | 113 | 175 | 549 | 0.59 | 7.28 | 116 | 213 | 526 | 1.76 | 7.60 |
| child_filter_1000 | 1 | 17.58 | 25.43 | 56 | 2.44 | 16.52 | 19.50 | 27.05 | 51 | 1.94 | 17.81 |
| child_filter_1000 | 16 | 110 | 185 | 143 | 2.29 | 27.96 | 113 | 216 | 130 | 1.84 | 30.64 |
| child_filter_1000 | 64 | 414 | 705 | 142 | 2.23 | 28.12 | 480 | 807 | 132 | 2.14 | 29.70 |
| child_filter_10000 | 1 | 53.99 | 66.64 | 17 | 14.25 | 51.34 | 70.24 | 81.62 | 14 | 4.07 | 69.62 |
| child_filter_10000 | 16 | 340 | 483 | 46 | 15.59 | 87.38 | 484 | 629 | 33 | 4.44 | 122 |
| child_filter_10000 | 64 | 1,292 | 1,895 | 45 | 15.38 | 88.26 | 1,709 | 3,007 | 31 | 4.69 | 129 |
| parent_filter_1 | 1 | 0.21 | 0.27 | 4,622 | 0.16 | 0.12 | 1.06 | 1.27 | 927 | 0.70 | 0.30 |
| parent_filter_1 | 16 | 0.79 | 1.54 | 18,335 | 0.19 | 0.20 | 6.99 | 7.95 | 2,283 | 1.02 | 0.34 |
| parent_filter_1 | 64 | 3.15 | 5.67 | 18,850 | 0.20 | 0.21 | 29.04 | 34.95 | 2,167 | 1.09 | 0.38 |
| parent_filter_100 | 1 | 0.53 | 0.62 | 1,870 | 0.19 | 0.37 | 1.39 | 1.61 | 707 | 0.71 | 0.62 |
| parent_filter_100 | 16 | 2.85 | 5.19 | 5,457 | 0.21 | 0.73 | 4.86 | 7.76 | 3,116 | 0.97 | 0.97 |
| parent_filter_100 | 64 | 11.17 | 20.05 | 5,430 | 0.21 | 0.74 | 31.30 | 37.57 | 2,014 | 1.13 | 0.92 |
| zone_aggregate_1 | 1 | 0.24 | 0.33 | 3,884 | 0.22 | 0.12 | 0.85 | 1.14 | 1,133 | 0.73 | 0.09 |
| zone_aggregate_1 | 16 | 0.85 | 2.02 | 15,830 | 0.24 | 0.18 | 7.27 | 8.37 | 2,302 | 1.06 | 0.11 |
| zone_aggregate_1 | 64 | 3.45 | 7.91 | 16,033 | 0.25 | 0.19 | 31.55 | 37.78 | 1,990 | 1.14 | 0.12 |
| zone_aggregate_100 | 1 | 0.46 | 0.67 | 2,081 | 0.21 | 0.32 | 1.09 | 1.41 | 893 | 0.75 | 0.30 |
| zone_aggregate_100 | 16 | 1.72 | 2.95 | 8,849 | 0.26 | 0.45 | 7.63 | 8.78 | 2,086 | 1.09 | 0.37 |
| zone_aggregate_100 | 64 | 7.05 | 9.74 | 8,919 | 0.26 | 0.45 | 31.45 | 37.51 | 2,009 | 1.15 | 0.44 |
| zone_aggregate_1000 | 1 | 1.70 | 2.80 | 564 | 0.28 | 1.57 | 2.61 | 4.10 | 363 | 0.86 | 1.86 |
| zone_aggregate_1000 | 16 | 8.88 | 19.14 | 1,618 | 0.28 | 2.47 | 10.22 | 23.43 | 1,376 | 0.99 | 2.88 |
| zone_aggregate_1000 | 64 | 36.84 | 61.41 | 1,619 | 0.29 | 2.47 | 44.02 | 90.30 | 1,409 | 1.42 | 2.84 |
| zone_aggregate_10000 | 1 | 15.10 | 20.73 | 63 | 0.97 | 15.61 | 19.16 | 26.20 | 52 | 1.40 | 17.93 |
| zone_aggregate_10000 | 16 | 88.06 | 196 | 160 | 0.92 | 25.07 | 115 | 169 | 137 | 1.29 | 29.22 |
| zone_aggregate_10000 | 64 | 375 | 630 | 160 | 0.81 | 25.03 | 455 | 753 | 135 | 1.56 | 29.52 |

## Each form: each product's query log on, unrestricted caller

| Form | Clients | Provisa p50 ms | Provisa p95 ms | Provisa req/s | Provisa server CPU ms | Provisa PostgreSQL CPU ms | Hasura p50 ms | Hasura p95 ms | Hasura req/s | Hasura server CPU ms | Hasura PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | 0.35 | 1.69 | 1,867 | 0.89 | 0.62 | 0.95 | 1.82 | 925 | 0.81 | 0.22 |
| zone_trips_1 | 16 | 1.10 | 6.35 | 5,868 | 0.39 | 0.65 | 8.43 | 9.94 | 1,868 | 1.18 | 0.24 |
| zone_trips_1 | 64 | 5.53 | 25.10 | 5,577 | 0.51 | 0.68 | 37.18 | 42.98 | 1,685 | 1.30 | 0.25 |
| zone_trips_100 | 1 | 1.08 | 4.33 | 311 | 0.82 | 3.05 | 1.79 | 5.02 | 255 | 0.96 | 2.93 |
| zone_trips_100 | 16 | 7.79 | 35.69 | 601 | 1.07 | 6.66 | 7.65 | 39.84 | 625 | 1.04 | 6.39 |
| zone_trips_100 | 64 | 73.15 | 220 | 614 | 1.09 | 6.51 | 43.28 | 138 | 723 | 1.48 | 5.53 |
| zone_trips_1000 | 1 | 7.83 | 25.78 | 80 | 3.26 | 13.30 | 9.16 | 26.84 | 72 | 1.55 | 12.18 |
| zone_trips_1000 | 16 | 62.49 | 198 | 160 | 4.14 | 24.30 | 72.18 | 203 | 150 | 1.55 | 26.57 |
| zone_trips_1000 | 64 | 319 | 693 | 160 | 4.24 | 24.96 | 291 | 755 | 162 | 1.83 | 24.62 |
| zone_trips_10000 | 1 | 96.37 | 133 | 10 | 21.94 | 90.85 | 102 | 134 | 10 | 3.97 | 99.81 |
| zone_trips_10000 | 16 | 589 | 1,139 | 26 | 21.50 | 152 | 717 | 975 | 23 | 4.17 | 174 |
| zone_trips_10000 | 64 | 2,148 | 3,317 | 26 | 22.24 | 151 | 2,527 | 4,129 | 21 | 4.38 | 192 |
| zone_trips_unordered_1 | 1 | 0.31 | 0.64 | 2,149 | 0.99 | 0.46 | 0.89 | 1.11 | 1,092 | 0.74 | 0.11 |
| zone_trips_unordered_1 | 16 | 0.73 | 2.00 | 7,284 | 0.49 | 0.36 | 7.67 | 8.83 | 2,069 | 1.09 | 0.11 |
| zone_trips_unordered_1 | 64 | 2.61 | 97.11 | 6,613 | 0.54 | 0.37 | 32.97 | 38.80 | 1,939 | 1.18 | 0.12 |
| zone_trips_unordered_100 | 1 | 1.44 | 2.56 | 628 | 2.30 | 1.93 | 1.42 | 1.67 | 673 | 0.79 | 0.60 |
| zone_trips_unordered_100 | 16 | 5.55 | 12.87 | 2,530 | 0.96 | 1.56 | 6.86 | 9.00 | 2,441 | 1.11 | 0.78 |
| zone_trips_unordered_100 | 64 | 24.10 | 38.17 | 2,554 | 0.97 | 1.56 | 34.41 | 40.03 | 1,880 | 1.25 | 0.78 |
| zone_trips_unordered_1000 | 1 | 6.91 | 12.69 | 127 | 3.44 | 5.46 | 4.33 | 7.39 | 201 | 1.05 | 3.63 |
| zone_trips_unordered_1000 | 16 | 34.39 | 73.27 | 415 | 4.10 | 9.61 | 22.82 | 48.52 | 616 | 1.30 | 6.48 |
| zone_trips_unordered_1000 | 64 | 130 | 334 | 401 | 4.76 | 9.97 | 98.59 | 192 | 610 | 1.71 | 6.55 |
| zone_trips_unordered_10000 | 1 | 86.52 | 117 | 12 | 33.09 | 60.79 | 54.62 | 73.24 | 18 | 4.36 | 50.26 |
| zone_trips_unordered_10000 | 16 | 427 | 721 | 36 | 39.99 | 111 | 279 | 669 | 45 | 4.67 | 88.88 |
| zone_trips_unordered_10000 | 64 | 1,726 | 2,101 | 36 | 39.19 | 112 | 1,247 | 2,474 | 44 | 4.84 | 90.15 |
| zones_few_2500 | 1 | 6.64 | 8.02 | 142 | 4.30 | 6.05 | 9.56 | 11.23 | 102 | 1.71 | 8.19 |
| zones_few_2500 | 16 | 38.64 | 57.95 | 405 | 5.91 | 9.84 | 60.45 | 74.30 | 264 | 1.87 | 15.16 |
| zones_few_2500 | 64 | 162 | 195 | 407 | 5.88 | 9.82 | 230 | 397 | 264 | 2.19 | 15.14 |
| zones_page_200 | 1 | 0.95 | 1.33 | 917 | 0.81 | 0.79 | 1.76 | 2.05 | 532 | 0.96 | 0.79 |
| zones_page_200 | 16 | 4.36 | 9.52 | 3,273 | 1.01 | 1.15 | 6.37 | 10.25 | 2,428 | 1.29 | 1.15 |
| zones_page_200 | 64 | 19.32 | 28.64 | 3,259 | 1.02 | 1.17 | 41.36 | 47.89 | 1,520 | 1.49 | 1.11 |
| trip_zone_1 | 1 | 0.60 | 0.85 | 1,618 | 0.40 | 0.58 | 0.91 | 1.12 | 1,071 | 0.78 | 0.10 |
| trip_zone_1 | 16 | 3.25 | 8.35 | 4,186 | 0.40 | 0.95 | 7.44 | 9.13 | 2,354 | 1.10 | 0.11 |
| trip_zone_1 | 64 | 15.02 | 26.08 | 4,026 | 0.42 | 0.99 | 35.25 | 41.26 | 1,787 | 1.25 | 0.12 |
| trip_zone_100 | 1 | 1.77 | 1.96 | 529 | 0.69 | 1.75 | 2.09 | 2.36 | 457 | 0.86 | 1.24 |
| trip_zone_100 | 16 | 13.72 | 25.01 | 1,114 | 0.89 | 3.58 | 9.86 | 16.68 | 1,613 | 1.14 | 2.44 |
| trip_zone_100 | 64 | 59.16 | 78.79 | 1,111 | 0.86 | 3.60 | 41.22 | 64.14 | 1,619 | 1.50 | 2.47 |
| trip_zone_1000 | 1 | 11.05 | 12.10 | 86 | 3.62 | 11.25 | 4.47 | 4.89 | 203 | 1.15 | 3.50 |
| trip_zone_1000 | 16 | 98.93 | 129 | 160 | 4.26 | 24.95 | 27.59 | 38.28 | 570 | 1.47 | 7.00 |
| trip_zone_1000 | 64 | 366 | 625 | 160 | 4.21 | 24.92 | 110 | 176 | 567 | 1.83 | 7.05 |
| trip_zone_10000 | 1 | 106 | 107 | 9 | 28.45 | 107 | 33.88 | 35.00 | 27 | 4.09 | 31.68 |
| trip_zone_10000 | 16 | 940 | 1,376 | 17 | 27.30 | 229 | 292 | 340 | 65 | 4.94 | 61.67 |
| trip_zone_10000 | 64 | 3,073 | 4,730 | 17 | 28.61 | 241 | 830 | 1,558 | 66 | 5.22 | 60.36 |
| two_lists_2 | 1 | 0.47 | 1.26 | 1,508 | 0.61 | 0.66 | 1.20 | 1.95 | 709 | 1.03 | 0.32 |
| two_lists_2 | 16 | 2.52 | 12.37 | 3,830 | 0.50 | 1.04 | 10.91 | 14.07 | 1,437 | 1.51 | 0.37 |
| two_lists_2 | 64 | 14.59 | 33.96 | 3,821 | 0.48 | 1.05 | 46.75 | 54.15 | 1,343 | 1.67 | 0.40 |
| two_lists_100 | 1 | 7.08 | 12.29 | 98 | 8.50 | 9.94 | 2.18 | 6.12 | 217 | 1.17 | 3.36 |
| two_lists_100 | 16 | 43.36 | 90.75 | 263 | 7.17 | 15.19 | 9.53 | 45.15 | 623 | 1.36 | 6.42 |
| two_lists_100 | 64 | 216 | 337 | 269 | 7.07 | 14.86 | 49.62 | 172 | 687 | 1.82 | 5.82 |
| two_lists_1000 | 1 | 471 | 488 | 2 | 400 | 466 | 9.50 | 20.25 | 69 | 1.74 | 12.78 |
| two_lists_1000 | 16 | 2,375 | 4,833 | 4 | 657 | 898 | 78.00 | 194 | 139 | 1.89 | 28.67 |
| two_lists_1000 | 64 | 8,608 | 14,390 | 4 | 678 | 971 | 305 | 637 | 162 | 2.14 | 24.61 |
| two_lists_10000 | 1 | fails |  |  |  |  | 166 | 230 | 6 | 5.00 | 161 |
| three_levels_1 | 1 | 0.79 | 1.47 | 1,088 | 0.52 | 0.91 | 1.02 | 1.75 | 863 | 0.87 | 0.23 |
| three_levels_1 | 16 | 4.91 | 15.19 | 2,446 | 0.60 | 1.63 | 9.28 | 11.11 | 1,695 | 1.29 | 0.26 |
| three_levels_1 | 64 | 24.91 | 41.06 | 2,417 | 0.58 | 1.65 | 39.65 | 46.62 | 1,701 | 1.38 | 0.28 |
| three_levels_100 | 1 | 2.69 | 5.59 | 205 | 1.13 | 4.61 | 2.66 | 5.29 | 208 | 0.95 | 3.70 |
| three_levels_100 | 16 | 22.35 | 51.10 | 423 | 1.38 | 9.44 | 15.51 | 43.94 | 519 | 1.15 | 7.70 |
| three_levels_100 | 64 | 130 | 210 | 424 | 1.48 | 9.43 | 68.85 | 166 | 590 | 1.55 | 6.78 |
| three_levels_1000 | 1 | 18.03 | 45.12 | 37 | 5.84 | 25.36 | 10.01 | 35.53 | 57 | 1.63 | 15.99 |
| three_levels_1000 | 16 | 138 | 387 | 78 | 5.43 | 51.13 | 80.35 | 226 | 136 | 1.67 | 29.45 |
| three_levels_1000 | 64 | 756 | 1,122 | 80 | 5.90 | 49.85 | 328 | 734 | 147 | 1.99 | 27.26 |
| three_levels_10000 | 1 | 104 | 137 | 9 | 31.44 | 103 | 110 | 144 | 8 | 5.22 | 113 |
| three_levels_10000 | 16 | 574 | 930 | 27 | 35.45 | 151 | 752 | 1,009 | 21 | 5.01 | 192 |
| three_levels_10000 | 64 | 2,023 | 3,308 | 26 | 33.49 | 155 | 2,655 | 5,129 | 18 | 5.42 | 219 |
| child_filter_1 | 1 | 2.36 | 3.97 | 424 | 0.67 | 2.35 | 3.11 | 4.65 | 320 | 0.95 | 2.15 |
| child_filter_1 | 16 | 14.91 | 30.55 | 1,026 | 0.74 | 3.89 | 13.68 | 35.31 | 154 | 1.19 | 25.93 |
| child_filter_1 | 64 | 61.67 | 87.17 | 1,022 | 0.74 | 3.91 | 83.64 | 270 | 304 | 1.51 | 13.16 |
| child_filter_100 | 1 | 4.98 | 8.19 | 200 | 1.12 | 4.85 | 5.55 | 8.73 | 178 | 1.00 | 4.57 |
| child_filter_100 | 16 | 30.20 | 57.20 | 508 | 1.20 | 7.87 | 29.76 | 56.73 | 516 | 1.25 | 7.75 |
| child_filter_100 | 64 | 125 | 187 | 513 | 1.18 | 7.79 | 125 | 216 | 507 | 1.58 | 7.89 |
| child_filter_1000 | 1 | 17.94 | 26.67 | 55 | 3.40 | 17.32 | 19.26 | 27.40 | 51 | 1.66 | 18.17 |
| child_filter_1000 | 16 | 109 | 209 | 136 | 3.45 | 29.28 | 128 | 188 | 127 | 1.65 | 31.43 |
| child_filter_1000 | 64 | 486 | 745 | 135 | 3.72 | 29.62 | 486 | 809 | 125 | 1.91 | 31.86 |
| child_filter_10000 | 1 | 53.47 | 68.51 | 17 | 17.76 | 50.25 | 69.22 | 83.33 | 14 | 3.67 | 67.46 |
| child_filter_10000 | 16 | 343 | 571 | 46 | 18.67 | 87.33 | 544 | 774 | 33 | 4.08 | 120 |
| child_filter_10000 | 64 | 1,343 | 1,852 | 46 | 19.65 | 87.65 | 1,701 | 3,095 | 32 | 4.49 | 125 |
| parent_filter_1 | 1 | 0.23 | 0.41 | 2,906 | 0.56 | 0.37 | 0.97 | 1.16 | 1,015 | 0.65 | 0.25 |
| parent_filter_1 | 16 | 0.62 | 1.96 | 10,061 | 0.36 | 0.30 | 6.67 | 7.56 | 2,396 | 0.95 | 0.30 |
| parent_filter_1 | 64 | 1.80 | 76.48 | 7,806 | 0.42 | 0.33 | 27.50 | 33.11 | 2,366 | 1.01 | 0.33 |
| parent_filter_100 | 1 | 0.56 | 1.01 | 1,558 | 0.86 | 0.78 | 1.30 | 1.48 | 752 | 0.68 | 0.58 |
| parent_filter_100 | 16 | 3.04 | 7.11 | 4,559 | 0.36 | 0.88 | 6.25 | 7.73 | 2,775 | 0.97 | 0.89 |
| parent_filter_100 | 64 | 14.07 | 20.02 | 4,538 | 0.35 | 0.88 | 29.56 | 35.22 | 2,230 | 1.06 | 0.89 |
| zone_aggregate_1 | 1 | 0.29 | 0.43 | 2,361 | 0.61 | 0.39 | 0.82 | 1.00 | 1,193 | 0.68 | 0.10 |
| zone_aggregate_1 | 16 | 0.68 | 2.11 | 7,828 | 0.45 | 0.33 | 6.95 | 7.88 | 2,295 | 1.01 | 0.10 |
| zone_aggregate_1 | 64 | 2.40 | 68.48 | 6,601 | 0.50 | 0.37 | 29.76 | 35.74 | 2,303 | 1.06 | 0.10 |
| zone_aggregate_100 | 1 | 0.44 | 0.69 | 1,901 | 0.60 | 0.59 | 0.99 | 1.16 | 1,003 | 0.69 | 0.26 |
| zone_aggregate_100 | 16 | 1.30 | 3.92 | 6,511 | 0.45 | 0.54 | 6.75 | 7.98 | 2,594 | 0.98 | 0.27 |
| zone_aggregate_100 | 64 | 5.47 | 58.19 | 5,938 | 0.47 | 0.56 | 29.12 | 34.83 | 2,162 | 1.07 | 0.31 |
| zone_aggregate_1000 | 1 | 1.31 | 2.28 | 700 | 0.50 | 1.44 | 1.79 | 2.74 | 525 | 0.68 | 1.18 |
| zone_aggregate_1000 | 16 | 7.58 | 14.96 | 1,991 | 0.48 | 2.00 | 5.73 | 13.58 | 2,403 | 0.92 | 1.64 |
| zone_aggregate_1000 | 64 | 33.41 | 47.17 | 1,907 | 0.47 | 2.10 | 24.87 | 56.34 | 2,287 | 1.25 | 1.74 |
| zone_aggregate_10000 | 1 | 13.15 | 17.70 | 79 | 8.14 | 12.94 | 13.77 | 18.85 | 75 | 0.99 | 12.51 |
| zone_aggregate_10000 | 16 | 78.20 | 117 | 208 | 1.51 | 19.18 | 65.58 | 155 | 201 | 1.01 | 19.86 |
| zone_aggregate_10000 | 64 | 310 | 405 | 208 | 1.52 | 19.25 | 299 | 543 | 204 | 1.31 | 19.59 |

## Draws whose answers differ in size, by the rows returned (one client)

| Form | Rows | Provisa n | Provisa p50 ms | Provisa p95 ms | Hasura n | Hasura p50 ms | Hasura p95 ms |
|---|---|---|---|---|---|---|---|
| zone_trips_unordered_1 | up to 1 | 4,513 | 0.23 | 0.31 | 1,287 | 0.84 | 1.10 |
| zone_trips_unordered_1 | up to 10 | 15,815 | 0.23 | 0.32 | 4,467 | 0.85 | 1.11 |
| zone_trips_unordered_100 | up to 100 | 837 | 0.80 | 0.97 | 695 | 1.20 | 1.44 |
| zone_trips_unordered_100 | up to 300 | 3,127 | 1.28 | 1.60 | 2,595 | 1.50 | 1.74 |
| zone_trips_unordered_1000 | up to 1,000 | 351 | 4.96 | 6.77 | 502 | 3.78 | 4.81 |
| zone_trips_unordered_1000 | up to 3,000 | 300 | 9.81 | 12.75 | 420 | 6.64 | 8.19 |
| zone_trips_unordered_10000 | up to 10,000 | 15 | 44.04 | 51.63 | 25 | 29.80 | 34.74 |
| zone_trips_unordered_10000 | up to 30,000 | 76 | 87.92 | 118 | 118 | 56.40 | 74.20 |
| parent_filter_100 | up to 100 | 8,257 | 0.55 | 0.65 | 3,408 | 1.34 | 1.54 |
| parent_filter_100 | up to 300 | 559 | 0.58 | 0.69 | 233 | 1.42 | 1.65 |

## Defaults in which the two differ

|  | Provisa as shipped | Hasura as shipped | Setting that makes them match | Provisa with the settings | Note |
|---|---|---|---|---|---|
| Audit log | on | off | PROVISA_AUDIT_QUERY_LOG=false | off |  |
| Tracing | off | off | the same as shipped | off | OpenTelemetry's own variable, not a Provisa setting |
| Decimal | string "12.30" | number 12.30 | NO SETTING EXISTS | string "12.30" |  |
| Bigint | number 9007199254740993 | number 9007199254740993 | the same as shipped | number 9007199254740993 |  |
| Double | number 0.1 | number 0.1 | the same as shipped | number 0.1 |  |
| Date | string "2024-01-31" | string "2024-01-31" | the same as shipped | string "2024-01-31" |  |
| Timestamp | string "2024-01-31T08:05:09.5" | string "2024-01-31T08:05:09.5" | the same as shipped | string "2024-01-31T08:05:09.5" |  |
| Timestamp with time zone | string "2024-01-31T06:05:09.5+00:00" | string "2024-01-31T06:05:09.5+00:00" | the same as shipped | string "2024-01-31T06:05:09.5+00:00" |  |
| JSON value | JSON {"a": [1, 2], "b": 1} | JSON {"a": [1, 2], "b": 1} | the same as shipped | JSON {"a": [1, 2], "b": 1} |  |
| Row limit of a request that asks for none | 100 | 150 | PROVISA_DEFAULT_ROW_LIMIT=1000000 | 150 | a role without full_results, on a table of 150 rows |
| Row limit of a nested read whose children have one and whose parents ask for none | 100 | 265 | PROVISA_DEFAULT_ROW_LIMIT=1000000 | 265 | the unrestricted caller, every zone with its first 8 trips |
| Access checks of the unrestricted caller | refused | answered: no check applies | NO SETTING EXISTS | refused |  |
| Response cache | read again | read again | the same as shipped | read again |  |
| Compression when the client accepts gzip | none | gzip | NO SETTING EXISTS | none |  |
| Connection of the client kept open | yes | yes | the same as shipped | yes |  |
| Statements prepared by name | yes | yes | the same as shipped | yes |  |
| Statements a request sends PostgreSQL | 1 | 1 | the same as shipped | 1 |  |

## Bytes of the answer

| Form | Rows | Provisa bytes | Hasura bytes |
|---|---|---|---|
| zone_trips_1 | 1 | 237 | 240 |
| zone_trips_100 | 100 | 15,214 | 15,712 |
| zone_trips_1000 | 1,000 | 152,296 | 157,312 |
| zone_trips_10000 | 10,000 | 1,532,278 | 1,582,393 |
| zone_trips_unordered_1 | 2 | 364 | 371 |
| zone_trips_unordered_100 | 136 | 21,079 | 21,749 |
| zone_trips_unordered_1000 | 1,095 | 169,198 | 173,719 |
| zone_trips_unordered_10000 | 13,014 | 2,000,867 | 2,035,175 |
| zones_few_2500 | 2,399 | 385,119 | 397,931 |
| zones_page_200 | 182 | 29,295 | 30,274 |
| trip_zone_1 | 1 | 240 | 243 |
| trip_zone_100 | 100 | 21,273 | 21,970 |
| trip_zone_1000 | 1,000 | 212,497 | 219,442 |
| trip_zone_10000 | 10,000 | 2,122,650 | 2,193,322 |
| two_lists_2 | 2 | 403 | 411 |
| two_lists_100 | 100 | 15,214 | 15,714 |
| two_lists_1000 | 1,000 | 152,177 | 157,044 |
| three_levels_1 | 1 | 295 | 300 |
| three_levels_100 | 100 | 21,126 | 21,823 |
| three_levels_1000 | 1,000 | 211,313 | 218,317 |
| three_levels_10000 | 10,000 | 2,125,424 | 2,195,568 |
| child_filter_1 | 1 | 241 | 244 |
| child_filter_100 | 100 | 15,479 | 15,977 |
| child_filter_1000 | 1,000 | 153,876 | 158,885 |
| child_filter_10000 | 10,000 | 1,538,913 | 1,588,687 |
| parent_filter_1 | 1 | 73 | 71 |
| parent_filter_100 | 71 | 3,201 | 3,341 |
| zone_aggregate_1 | 1 | 156 | 160 |
| zone_aggregate_100 | 1 | 156 | 160 |
| zone_aggregate_1000 | 1 | 159 | 163 |
| zone_aggregate_10000 | 1 | 161 | 165 |

## Memory at the largest size of each form

| Form | Clients | Provisa MiB | Hasura MiB |
|---|---|---|---|
| zone_trips_10000 | 1 | 2,973 | 470 |
| zone_trips_10000 | 16 | 2,982 | 505 |
| zone_trips_10000 | 64 | 2,994 | 524 |
| zone_trips_unordered_10000 | 1 | 3,238 | 783 |
| zone_trips_unordered_10000 | 16 | 3,255 | 796 |
| zone_trips_unordered_10000 | 64 | 3,276 | 1,003 |
| zones_few_2500 | 1 | 3,336 | 456 |
| zones_few_2500 | 16 | 3,336 | 455 |
| zones_few_2500 | 64 | 3,336 | 436 |
| zones_page_200 | 1 | 3,346 | 347 |
| zones_page_200 | 16 | 3,346 | 347 |
| zones_page_200 | 64 | 3,346 | 345 |
| trip_zone_10000 | 1 | 3,406 | 656 |
| trip_zone_10000 | 16 | 3,406 | 1,225 |
| trip_zone_10000 | 64 | 3,406 | 1,069 |
| three_levels_10000 | 1 | 3,481 | 641 |
| three_levels_10000 | 16 | 3,500 | 678 |
| three_levels_10000 | 64 | 3,503 | 716 |
| child_filter_10000 | 1 | 4,215 | 589 |
| child_filter_10000 | 16 | 4,215 | 566 |
| child_filter_10000 | 64 | 4,216 | 605 |
| parent_filter_100 | 1 | 4,218 | 259 |
| parent_filter_100 | 16 | 4,217 | 265 |
| parent_filter_100 | 64 | 4,220 | 261 |
| zone_aggregate_10000 | 1 | 4,136 | 255 |
| zone_aggregate_10000 | 16 | 4,136 | 255 |
| zone_aggregate_10000 | 64 | 4,136 | 258 |

## What a product cannot express

- provisa, zone_aggregate: no aggregate field under a parent row: the same count and total are asked for with a second root field over the trips of that zone, in the one request
- an aggregate of each of many parents' children, beside the parents: Provisa: no aggregate field under a parent row, and a second root field answers one parent. Hasura: expressible

