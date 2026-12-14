# Nested GraphQL reads after the faster SQL: Provisa against Hasura, 2026-12-13 (REQ-2396, REQ-2404)

The second measurement of [the nested comparison](nested-hasura-2026-12-13.md), on the product with
the new nested SQL (`perf/nested-sql-shape`) and the compiled nested reads.

## What was run

- Provisa 31a6f93e82 and Hasura v2.51.9, on the same PostgreSQL 16 and data: 265 zones and
  2,964,624 trips (TLC, January 2024). Bench commit 87dce4c1ee.
- One n2-standard-32 Spot VM (Intel Cascade Lake). PostgreSQL has 2 cores (4 threads), the product under
  test 2 cores (4 threads) and 16 GB, the load generator cores of its own.
- The table by CPUs comes from a second Spot VM of the same type and processor, bench commit 9f92986d57.
  There the product has 1 to 8 CPUs (threads) and as many workers, PostgreSQL 14 CPUs, the load generator 8.
- Audit and tracing off, unrestricted caller. The restricted and audited tables were not run again.
- "Before" is Provisa 42d3c40e3b from the earlier page, measured on another VM of the same type. Hasura's
  figures on the two VMs differ by a few percent on most forms, so small before-and-after differences
  mean nothing.
- Both products returned the same rows for a sample of the draws of every form and size.
- Every join column has an index: pickup zone, dropoff zone, pickup zone with time, and both primary
  keys. The bench adds the second and third itself.

## What it shows

- **Cases.** A case is a form at one size and client count. Provisa is level with or ahead of Hasura on
  both p50 and requests a second in 79 of 102 cases; before, in 64. With one client it is 31 of 34, with
  16 clients 24, with 64 clients 24.
- **Forms that were slow.** `two_lists_1000` went from 449 ms to 8.41 (Hasura 9.70), `trip_zone_1000`
  from 10.8 to 2.48 (4.85), and `two_lists_10000`, which did not answer in 60 s, takes 175 ms (168).
- **Server CPU.** Provisa's server uses less CPU a request than Hasura's in 79 of 102 cases, which are not the same 79.
- **The 23 slower cases.** 20 have 16 or 64 clients. In 19, PostgreSQL's CPUs were full and most of a
  request is waiting. Why Provisa's median is worse there when its rate is close is not established.
- **Values written in the query text.** 36% to 38% of those requests compile with 1 and 16 clients, and
  Provisa's server uses 6 to 7 times Hasura's CPU.
- **Slower than before.** 18 cases lost 10% or more of their requests a second. The largest losses
  are `zones_few_2500` with 16 clients (427 to 267), `zones_page_200` (3,839 to 2,843),
  `zone_trips_10000` (28 to 21) and `child_filter_10000` (45 to 34). PostgreSQL's CPU a request rose in
  all four. PostgreSQL now builds the JSON of these lists; that it is the cause was not isolated.
- **An open question.** PostgreSQL spends 166 ms of CPU on a `two_lists_10000` request from the server,
  but the same statement run alone has a p50 of 68 ms. The two products' plans, read once with the values
  given, are the same. The faster run was not explained. The breakdown of that form therefore
  understates "run the statement" and overstates "waiting".
- **By CPUs.** With 2, 4 and 8 CPUs Provisa answers more requests a second than Hasura in all 36 cells of
  that table. Its p50 is worse in two of them: `zone_trips_1000` with 64 clients, at 2 CPUs (93.7 ms to
  77.1) and 4 (96.5 to 95.8). With 1 CPU it is behind on `zone_trips_1000` (473 to 579 with 16 clients, 474 to 585 with
  64) and `zones_few_2500` (621 to 728, 608 to 739). `zone_trips_1` with 16 clients goes from 8,222 to
  24,294 a second, Hasura's from 1,287 to 5,190. `zone_trips_1000` stops growing at 2 CPUs because
  PostgreSQL becomes the limit (its CPUs are full from 4).
- **The two losses with 1 CPU.** Provisa's own CPU is not full there, and PostgreSQL uses about 4.9 CPUs.
  With 2 workers it uses 9.8 on `zone_trips_1000`. A worker's pool holds 5 connections by default, which
  fits both numbers. A run with a larger pool was not made, so this is inferred.
- **Uneven Hasura figures.** Hasura's rate falls between 2 and 4 CPUs on several forms and its CPU a
  request rises, with 1 client too. Each cell is one run on one VM and the cause was not looked for, so
  its column at 4 CPUs should not be quoted alone.

## Where Provisa is slower (23 cases, 0 not taken apart)

| Run | Form | Values in | Clients | Provisa p50 ms | Hasura p50 ms | Provisa req/s | Hasura req/s | Cause | Longest steps |
|---|---|---|---|---|---|---|---|---|---|
| lean | mix | text | 1 | 1.89 | 1.41 | 103 | 176 | server: +5.18 ms of CPU; 332 of 873 requests compiled | run the statement 4.95 ms; the event loop and the workers' background tasks 0.33 ms; compile GraphQL to SQL, apply the role's rules, route 0.18 ms |
| lean | two_lists_100 | variables | 64 | 81.56 | 51.39 | 611 | 665 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 108 ms; run the statement 1.41 ms; take each request's record off the audit queue, meter it and write it 0.11 ms |
| lean | zone_trips_100 | variables | 64 | 66.56 | 45.11 | 604 | 698 | SQL: +0.89 ms of PostgreSQL's CPU | waiting 94.47 ms; run the statement 0.97 ms; take each request's record off the audit queue, meter it and write it 0.10 ms |
| lean | mix | text | 16 | 6.76 | 4.75 | 379 | 385 | server: +7.77 ms of CPU; 1215 of 3359 requests compiled | waiting 28.27 ms; run the statement 8.05 ms; compile GraphQL to SQL, apply the role's rules, route 0.99 ms |
| lean | three_levels_1000 | variables | 64 | 436 | 321 | 131 | 146 | SQL: +3.24 ms of PostgreSQL's CPU | waiting 492 ms; run the statement 14.36 ms; the event loop and the workers' background tasks 0.31 ms |
| lean | zone_trips_100 | variables | 16 | 9.70 | 7.21 | 606 | 601 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 23.71 ms; run the statement 0.97 ms; take each request's record off the audit queue, meter it and write it 0.10 ms |
| lean | mix | variables | 64 | 83.95 | 62.83 | 487 | 248 | 22 of 4380 requests compiled | waiting 117 ms; run the statement 7.90 ms; take each request's record off the audit queue, meter it and write it 0.26 ms |
| lean | three_levels_100 | variables | 64 | 98.24 | 74.90 | 516 | 564 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 122 ms; run the statement 1.68 ms; take each request's record off the audit queue, meter it and write it 0.10 ms |
| lean | child_filter_1 | variables | 16 | 15.87 | 12.16 | 928 | 366 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 15.29 ms; run the statement 2.01 ms; take each request's record off the audit queue, meter it and write it 0.09 ms |
| lean | two_lists_1000 | variables | 64 | 384 | 301 | 140 | 158 | SQL: +3.24 ms of PostgreSQL's CPU | waiting 428 ms; run the statement 8.37 ms; take each request's record off the audit queue, meter it and write it 0.28 ms |
| lean | zone_trips_1000 | variables | 64 | 349 | 293 | 150 | 159 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 393 ms; run the statement 10.33 ms; take each request's record off the audit queue, meter it and write it 0.27 ms |
| lean | two_lists_100 | variables | 16 | 11.84 | 9.98 | 600 | 599 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 25.58 ms; run the statement 1.41 ms; take each request's record off the audit queue, meter it and write it 0.10 ms |
| lean | child_filter_100 | variables | 64 | 143 | 123 | 451 | 495 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 147 ms; run the statement 5.38 ms; take each request's record off the audit queue, meter it and write it 0.10 ms |
| lean | three_levels_1000 | variables | 16 | 89.60 | 77.41 | 128 | 129 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 112 ms; run the statement 14.36 ms; take each request's record off the audit queue, meter it and write it 0.25 ms |
| lean | child_filter_1000 | variables | 64 | 553 | 487 | 116 | 125 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 556 ms; run the statement 22.84 ms; the event loop and the workers' background tasks 0.36 ms |
| lean | child_filter_1000 | variables | 16 | 135 | 121 | 116 | 125 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 120 ms; run the statement 22.84 ms; take each request's record off the audit queue, meter it and write it 0.29 ms |
| lean | child_filter_100 | variables | 16 | 34.63 | 31.33 | 451 | 497 | SQL: +0.83 ms of PostgreSQL's CPU | waiting 32.49 ms; run the statement 5.38 ms; take each request's record off the audit queue, meter it and write it 0.12 ms |
| lean | zone_trips_10000 | variables | 16 | 719 | 659 | 21 | 21 | server: +1.38 ms of CPU | waiting 534 ms; run the statement 145 ms; sockets, wake-ups and memory pages (kernel) 1.70 ms |
| lean | two_lists_10000 | variables | 64 | 3,984 | 3,752 | 14 | 12 | server: +1.93 ms of CPU | waiting 4,644 ms; run the statement 69.82 ms; the event loop and the workers' background tasks 1.75 ms |
| lean | two_lists_10000 | variables | 1 | 175 | 168 | 6 | 6 | server: +4.14 ms of CPU | waiting 85.33 ms; run the statement 69.82 ms; the event loop and the workers' background tasks 2.66 ms |
| lean | two_lists_10000 | variables | 16 | 1,085 | 1,126 | 14 | 14 | server: +2.26 ms of CPU | waiting 1,122 ms; run the statement 69.82 ms; the event loop and the workers' background tasks 1.77 ms |
| lean | child_filter_1000 | variables | 1 | 19.96 | 19.96 | 49 | 50 | no more CPU than Hasura: within the spread of two runs, or waiting | run the statement 22.84 ms; the event loop and the workers' background tasks 0.37 ms; compile GraphQL to SQL, apply the role's rules, route 0.33 ms |
| lean | zone_aggregate_1000 | variables | 16 | 7.15 | 7.03 | 2,091 | 1,981 | both wait for PostgreSQL's CPUs, and neither uses more of them | waiting 6.40 ms; run the statement 1.17 ms; take each request's record off the audit queue, meter it and write it 0.10 ms |

## What is in the path of the slower cases

| Step | Language | Mean share of a request | Most | Can become | Cheaper | Why |
|---|---|---|---|---|---|---|
| waiting | none | 81.5% | 99% in lean, zone_trips_100 (variables), 64 clients |  |  |  |
| run the statement | PostgreSQL | 16.4% | 105% in lean, child_filter_1000 (variables), 1 clients |  |  |  |
| the event loop and the workers' background tasks | Python | 0.6% | 5% in lean, mix (text), 1 clients | nothing | no conversion | it wakes whether or not a request comes; the compiled path does not pass through it |
| take each request's record off the audit queue, meter it and write it | Python | 0.4% | 3% in lean, mix (text), 1 clients | Rust | Rust | the queue is compiled already (rust/ops/audit); the writer's thread still wakes for it, with the audit log off too, and inserts from Python |
| compile GraphQL to SQL, apply the role's rules, route | Python | 0.4% | 3% in lean, mix (text), 1 clients | C (mypyc) | C (mypyc) | typed Python over sqlglot's nodes: mypyc keeps one implementation; a Rust port would carry the whole compiler. A kept plan avoids it |
| sockets, wake-ups and memory pages (kernel) | Linux | 0.3% | 2% in lean, mix (text), 1 clients |  |  |  |
| run the statement and stream its rows from Python | Python | 0.2% | 3% in lean, mix (text), 1 clients | Rust | Rust | the compiled path does this step already (rust/ops/pgexec and the JSON encoder); the request has to be one it serves |
| copy and allocate memory (libc), for the two Rust steps | C | 0.2% | 2% in lean, mix (text), 1 clients |  |  |  |
| parse, validate and print the GraphQL document | Python | 0.2% | 3% in lean, mix (text), 1 clients | Rust | Rust | a Rust GraphQL parser reads the document in microseconds; graphql-core cannot be compiled with mypyc as it stands. A kept plan avoids it already |
| read the HTTP request, find the kept read, bind its values, send the answer | Rust | 0.2% | 1% in lean, mix (text), 1 clients |  |  |  |
| give the compiled path's connections back and settle its log, meters and spans | Python | 0.1% | 1% in lean, mix (text), 1 clients | Rust | Rust | the compiled path keeps the records already; a pool it owns would need no thread of Python's |
| carry the HTTP request through the Python web server | Python | 0.1% | 1% in lean, mix (text), 1 clients | Rust | Rust | the compiled listener (rust/ops/http_graphql) replaces it for every request it serves |
| rewrite and print SQL (sqlglot) | Python | 0.0% | 1% in lean, mix (text), 16 clients | C (mypyc) | C (mypyc) | sqlglot ships compiled modules (sqlglotc); what is left here is the part that is not |
| parse and plan the statement | PostgreSQL | 0.0% | 0% in lean, child_filter_1000 (variables), 1 clients |  |  |  |
| look up, read and write the response cache | Python | 0.0% | 0% in lean, mix (text), 1 clients | Rust | Rust | the key is the kept plan's and the value is the answer's bytes: the compiled adapter can look it up before it runs the statement |
| write the answer's JSON from the rows | Rust | 0.0% | 0% in lean, mix (text), 1 clients |  |  |  |
| threads of libraries (gRPC, Flight, DuckDB) beside the requests | C | 0.0% | 0% in lean, mix (text), 1 clients |  |  |  |
| send the statement and read its rows (libpq) | C | 0.0% | 0% in lean, mix (text), 1 clients |  |  |  |
| keep a read: compile it again with probe values to prove what may be bound | Python | 0.0% | 0% in lean, mix (text), 1 clients | nothing | fewer runs, not faster ones | it runs once a document and worker; keeping one plan for every value of a limit or a date (perf/plan-per-shape) takes most of its runs away |
| Python's standard library, for a caller the sample does not show | Python | 0.0% | 0% in lean, mix (text), 16 clients | nothing | no conversion | helpers of the steps above: they go with the step that calls them |
| read and write the control plane | Python | 0.0% | 0% in lean, child_filter_1000 (variables), 1 clients | nothing | no conversion | background work, not on a request's path: reads of the model's version and settings |
| kernel threads that poll each uvloop event loop's io_uring queue | Linux | 0.0% | 0% in lean, two_lists_10000 (variables), 16 clients |  |  |  |
| take the GIL and release Python objects on the compiled path's thread | C | 0.0% | 0% in lean, mix (text), 1 clients |  |  |  |
| know the caller and its role | Python | 0.0% | 0% in lean, mix (text), 16 clients | Rust | Rust | the compiled path does this step already for every request it serves |

## The warm mix, values as variables: audit and tracing off, unrestricted caller

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 0.54 | 11.41 | 110 | 212 | 0.71 | 4.27 |
| 1 | Hasura | 1.51 | 11.93 | 131 | 161 | 1.22 | 4.91 |
| 16 | Provisa | 4.17 | 84.66 | 784 | 487 | 0.88 | 8.22 |
| 16 | Hasura | 5.30 | 114 | 1,450 | 265 | 1.32 | 15.08 |
| 64 | Provisa | 83.95 | 404 | 1,023 | 487 | 0.84 | 8.21 |
| 64 | Hasura | 62.83 | 475 | 3,205 | 248 | 1.77 | 16.11 |

## The warm mix, values in the text: audit and tracing off, unrestricted caller

| Clients |  | p50 ms | p95 ms | p99 ms | req/s | server CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| 1 | Provisa | 1.89 | 20.15 | 126 | 103 | 6.32 | 4.16 |
| 1 | Hasura | 1.41 | 11.75 | 119 | 176 | 1.14 | 4.53 |
| 16 | Provisa | 6.76 | 152 | 413 | 379 | 9.10 | 7.71 |
| 16 | Hasura | 4.75 | 97.55 | 910 | 385 | 1.33 | 10.38 |
| 64 | Provisa | 21.50 | 535 | 1,475 | 427 | 8.12 | 8.74 |
| 64 | Hasura | 42.99 | 336 | 2,448 | 426 | 1.69 | 9.38 |

## Who answered Provisa's timed requests

| Form | Values in | Rust, kept plan | Python, kept plan | Compiled | Served by |
|---|---|---|---|---|---|
| zone_trips_1 | variables | 84,575 | 0 | 0 | Rust |
| zone_trips_100 | variables | 7,681 | 0 | 0 | Rust |
| zone_trips_1000 | variables | 1,818 | 0 | 0 | Rust |
| zone_trips_10000 | variables | 437 | 0 | 0 | Rust |
| zone_trips_unordered_1 | variables | 224,017 | 0 | 0 | Rust |
| zone_trips_unordered_100 | variables | 47,248 | 0 | 0 | Rust |
| zone_trips_unordered_1000 | variables | 6,890 | 0 | 0 | Rust |
| zone_trips_unordered_10000 | variables | 936 | 0 | 0 | Rust |
| zones_few_2500 | variables | 4,553 | 0 | 0 | Rust |
| zones_page_200 | variables | 29,719 | 0 | 0 | Rust |
| trip_zone_1 | variables | 156,968 | 0 | 0 | Rust |
| trip_zone_100 | variables | 20,744 | 0 | 0 | Rust |
| trip_zone_1000 | variables | 9,779 | 0 | 0 | Rust |
| trip_zone_10000 | variables | 2,067 | 0 | 0 | Rust |
| two_lists_2 | variables | 53,476 | 0 | 0 | Rust |
| two_lists_100 | variables | 7,113 | 0 | 0 | Rust |
| two_lists_1000 | variables | 1,686 | 0 | 0 | Rust |
| two_lists_10000 | variables | 310 | 0 | 0 | Rust |
| three_levels_1 | variables | 71,684 | 0 | 0 | Rust |
| three_levels_100 | variables | 6,036 | 0 | 0 | Rust |
| three_levels_1000 | variables | 1,500 | 0 | 0 | Rust |
| three_levels_10000 | variables | 441 | 0 | 0 | Rust |
| child_filter_1 | variables | 12,020 | 0 | 0 | Rust |
| child_filter_100 | variables | 4,969 | 0 | 0 | Rust |
| child_filter_1000 | variables | 1,324 | 0 | 0 | Rust |
| child_filter_10000 | variables | 631 | 0 | 0 | Rust |
| parent_filter_1 | variables | 178,109 | 0 | 0 | Rust |
| parent_filter_100 | variables | 54,104 | 0 | 0 | Rust |
| zone_aggregate_1 | variables | 149,614 | 0 | 0 | Rust |
| zone_aggregate_100 | variables | 97,452 | 0 | 0 | Rust |
| zone_aggregate_1000 | variables | 21,762 | 0 | 0 | Rust |
| zone_aggregate_10000 | variables | 3,284 | 0 | 0 | Rust |
| mix | variables | 10,425 | 1 | 62 | Rust 99.4%, Python, kept plan 0.0%, compiled 0.6% |
| mix | text | 5,505 | 3 | 2,603 | Rust 67.9%, Python, kept plan 0.0%, compiled 32.1% |

## Timed requests that compiled

| Run | Form | Reason | Compiles | Documents | One of them |
|---|---|---|---|---|---|
| lean | mix (variables) | new values of a known document | 62 | 1 | `query ($zone: Int!, $since: DateTime!, $until: DateTime!, $n: Int!) { pb__taxiZones(where: {locationId: {eq: $zone}}) { locationId zone taxiTrips( whe` |
| lean | mix (text) | a document not seen before | 102 | 60 | `{ pb__taxiZones(where: {locationId: {eq: 174}}) { locationId zone } pb__taxiTripsAggregate(where: {pickupZoneId: {eq: 174}}) { aggregate { count sum {` |

## Each form: audit and tracing off, unrestricted caller

| Form | Clients | Provisa p50 ms | Provisa p95 ms | Provisa req/s | Provisa server CPU ms | Provisa PostgreSQL CPU ms | Hasura p50 ms | Hasura p95 ms | Hasura req/s | Hasura server CPU ms | Hasura PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | 0.27 | 0.96 | 2,569 | 0.18 | 0.28 | 0.96 | 1.80 | 919 | 0.80 | 0.22 |
| zone_trips_1 | 16 | 0.97 | 5.77 | 8,194 | 0.22 | 0.49 | 8.27 | 9.93 | 1,898 | 1.20 | 0.26 |
| zone_trips_1 | 64 | 6.68 | 17.06 | 7,987 | 0.22 | 0.50 | 34.08 | 83.46 | 2,198 | 1.25 | 0.31 |
| zone_trips_100 | 1 | 0.99 | 4.22 | 327 | 0.35 | 2.89 | 1.78 | 5.07 | 255 | 0.97 | 2.88 |
| zone_trips_100 | 16 | 9.70 | 35.00 | 606 | 0.35 | 6.60 | 7.21 | 38.93 | 601 | 1.07 | 6.65 |
| zone_trips_100 | 64 | 66.56 | 255 | 604 | 0.37 | 6.62 | 45.11 | 142 | 698 | 1.55 | 5.73 |
| zone_trips_1000 | 1 | 7.76 | 25.84 | 81 | 0.99 | 11.67 | 9.31 | 27.44 | 70 | 1.66 | 12.62 |
| zone_trips_1000 | 16 | 64.67 | 226 | 149 | 1.00 | 26.89 | 67.60 | 223 | 140 | 1.58 | 28.50 |
| zone_trips_1000 | 64 | 349 | 775 | 150 | 1.02 | 26.58 | 293 | 753 | 159 | 1.95 | 25.17 |
| zone_trips_10000 | 1 | 71.46 | 157 | 12 | 6.52 | 83.18 | 105 | 137 | 9 | 4.10 | 103 |
| zone_trips_10000 | 16 | 719 | 1,179 | 21 | 5.79 | 191 | 659 | 1,252 | 21 | 4.40 | 187 |
| zone_trips_10000 | 64 | 2,521 | 3,878 | 21 | 5.74 | 187 | 2,615 | 3,956 | 20 | 4.73 | 203 |
| zone_trips_unordered_1 | 1 | 0.15 | 0.21 | 6,368 | 0.21 | 0.06 | 0.87 | 1.12 | 1,117 | 0.73 | 0.11 |
| zone_trips_unordered_1 | 16 | 0.41 | 3.21 | 20,950 | 0.19 | 0.11 | 7.56 | 8.75 | 2,179 | 1.10 | 0.13 |
| zone_trips_unordered_1 | 64 | 1.46 | 7.71 | 21,994 | 0.18 | 0.11 | 33.68 | 40.07 | 1,866 | 1.22 | 0.14 |
| zone_trips_unordered_100 | 1 | 0.64 | 0.83 | 1,500 | 0.22 | 0.49 | 1.43 | 1.69 | 669 | 0.80 | 0.57 |
| zone_trips_unordered_100 | 16 | 3.15 | 7.08 | 4,537 | 0.26 | 0.88 | 8.08 | 9.42 | 1,960 | 1.20 | 0.78 |
| zone_trips_unordered_100 | 64 | 14.17 | 22.31 | 4,447 | 0.26 | 0.90 | 35.81 | 42.05 | 1,749 | 1.31 | 0.84 |
| zone_trips_unordered_1000 | 1 | 3.42 | 6.37 | 246 | 0.60 | 3.43 | 4.61 | 7.89 | 189 | 1.31 | 3.74 |
| zone_trips_unordered_1000 | 16 | 22.74 | 46.62 | 632 | 0.63 | 6.33 | 24.69 | 49.51 | 577 | 1.42 | 6.93 |
| zone_trips_unordered_1000 | 64 | 93.19 | 159 | 634 | 0.63 | 6.30 | 103 | 204 | 574 | 1.82 | 6.96 |
| zone_trips_unordered_10000 | 1 | 45.96 | 61.94 | 21 | 5.80 | 42.15 | 55.03 | 73.43 | 18 | 4.22 | 50.59 |
| zone_trips_unordered_10000 | 16 | 308 | 462 | 52 | 5.29 | 76.39 | 342 | 624 | 43 | 4.96 | 92.40 |
| zone_trips_unordered_10000 | 64 | 1,202 | 1,498 | 52 | 5.33 | 77.36 | 1,381 | 2,254 | 43 | 5.23 | 93.09 |
| zones_few_2500 | 1 | 8.26 | 9.77 | 118 | 1.56 | 8.04 | 9.85 | 11.48 | 99 | 1.81 | 8.42 |
| zones_few_2500 | 16 | 56.75 | 90.88 | 267 | 1.97 | 14.99 | 62.88 | 80.38 | 254 | 2.00 | 15.74 |
| zones_few_2500 | 64 | 232 | 316 | 266 | 1.92 | 15.03 | 238 | 384 | 253 | 2.32 | 15.78 |
| zones_page_200 | 1 | 0.92 | 1.11 | 965 | 0.29 | 0.78 | 1.82 | 2.17 | 517 | 0.99 | 0.80 |
| zones_page_200 | 16 | 5.15 | 10.54 | 2,843 | 0.35 | 1.40 | 8.62 | 11.33 | 1,973 | 1.37 | 1.18 |
| zones_page_200 | 64 | 22.85 | 33.78 | 2,779 | 0.35 | 1.44 | 43.09 | 50.70 | 1,544 | 1.54 | 1.20 |
| trip_zone_1 | 1 | 0.25 | 0.35 | 3,745 | 0.19 | 0.15 | 0.91 | 1.15 | 1,063 | 0.78 | 0.11 |
| trip_zone_1 | 16 | 0.94 | 1.99 | 15,132 | 0.23 | 0.24 | 8.10 | 9.29 | 1,959 | 1.17 | 0.13 |
| trip_zone_1 | 64 | 3.69 | 7.14 | 15,802 | 0.24 | 0.24 | 35.56 | 41.71 | 1,777 | 1.28 | 0.14 |
| trip_zone_100 | 1 | 1.27 | 1.46 | 725 | 0.38 | 1.09 | 2.11 | 2.42 | 450 | 0.89 | 1.23 |
| trip_zone_100 | 16 | 7.55 | 16.60 | 1,926 | 0.43 | 2.07 | 10.17 | 17.40 | 1,544 | 1.16 | 2.56 |
| trip_zone_100 | 64 | 30.98 | 50.59 | 1,949 | 0.44 | 2.05 | 43.24 | 66.83 | 1,530 | 1.60 | 2.61 |
| trip_zone_1000 | 1 | 2.48 | 3.49 | 330 | 1.59 | 2.34 | 4.85 | 5.25 | 190 | 1.43 | 3.63 |
| trip_zone_1000 | 16 | 16.55 | 25.21 | 915 | 2.21 | 4.36 | 28.79 | 37.75 | 546 | 1.56 | 7.31 |
| trip_zone_1000 | 64 | 66.82 | 101 | 914 | 2.24 | 4.38 | 112 | 181 | 541 | 1.97 | 7.39 |
| trip_zone_10000 | 1 | 17.12 | 27.82 | 42 | 13.72 | 20.05 | 34.12 | 35.35 | 27 | 4.23 | 32.08 |
| trip_zone_10000 | 16 | 118 | 248 | 124 | 20.38 | 32.19 | 264 | 297 | 63 | 5.46 | 63.68 |
| trip_zone_10000 | 64 | 530 | 653 | 124 | 20.72 | 32.36 | 1,146 | 1,751 | 61 | 5.77 | 65.14 |
| two_lists_2 | 1 | 0.39 | 0.90 | 1,819 | 0.18 | 0.43 | 1.18 | 2.17 | 709 | 1.03 | 0.34 |
| two_lists_2 | 16 | 1.86 | 9.37 | 5,053 | 0.22 | 0.79 | 10.89 | 14.13 | 1,431 | 1.53 | 0.40 |
| two_lists_2 | 64 | 11.05 | 27.10 | 5,015 | 0.21 | 0.80 | 44.34 | 54.51 | 1,520 | 1.74 | 0.46 |
| two_lists_100 | 1 | 1.26 | 5.32 | 297 | 0.35 | 3.17 | 2.23 | 6.33 | 212 | 1.22 | 3.41 |
| two_lists_100 | 16 | 11.84 | 49.82 | 600 | 0.37 | 6.66 | 9.98 | 46.80 | 599 | 1.44 | 6.68 |
| two_lists_100 | 64 | 81.56 | 181 | 611 | 0.37 | 6.54 | 51.39 | 174 | 665 | 1.85 | 6.01 |
| two_lists_1000 | 1 | 8.41 | 18.08 | 72 | 1.08 | 13.31 | 9.70 | 20.10 | 68 | 1.84 | 12.97 |
| two_lists_1000 | 16 | 74.10 | 177 | 135 | 1.06 | 29.57 | 75.12 | 200 | 130 | 1.99 | 30.72 |
| two_lists_1000 | 64 | 384 | 734 | 140 | 1.06 | 28.52 | 301 | 697 | 158 | 2.30 | 25.27 |
| two_lists_10000 | 1 | 175 | 253 | 6 | 9.95 | 166 | 168 | 235 | 6 | 5.81 | 161 |
| two_lists_10000 | 16 | 1,085 | 1,802 | 14 | 7.10 | 288 | 1,126 | 1,658 | 14 | 4.84 | 281 |
| two_lists_10000 | 64 | 3,984 | 5,425 | 14 | 7.23 | 294 | 3,752 | 6,823 | 12 | 5.30 | 339 |
| three_levels_1 | 1 | 0.33 | 0.97 | 2,278 | 0.18 | 0.32 | 1.02 | 1.82 | 855 | 0.87 | 0.24 |
| three_levels_1 | 16 | 1.31 | 6.29 | 6,866 | 0.21 | 0.58 | 9.15 | 10.90 | 1,719 | 1.30 | 0.29 |
| three_levels_1 | 64 | 8.49 | 18.65 | 6,723 | 0.22 | 0.59 | 40.01 | 46.93 | 1,566 | 1.43 | 0.30 |
| three_levels_100 | 1 | 1.33 | 4.33 | 278 | 0.35 | 3.41 | 2.86 | 5.72 | 196 | 1.15 | 3.86 |
| three_levels_100 | 16 | 16.43 | 47.52 | 509 | 0.38 | 7.86 | 16.85 | 43.07 | 502 | 1.25 | 7.96 |
| three_levels_100 | 64 | 98.24 | 196 | 516 | 0.39 | 7.75 | 74.90 | 172 | 564 | 1.68 | 7.10 |
| three_levels_1000 | 1 | 9.51 | 36.23 | 57 | 1.37 | 16.78 | 10.45 | 45.80 | 54 | 1.78 | 16.92 |
| three_levels_1000 | 16 | 89.60 | 222 | 128 | 1.21 | 31.25 | 77.41 | 225 | 129 | 1.83 | 31.01 |
| three_levels_1000 | 64 | 436 | 747 | 131 | 1.19 | 30.59 | 321 | 846 | 146 | 2.15 | 27.35 |
| three_levels_10000 | 1 | 106 | 131 | 9 | 8.71 | 105 | 114 | 147 | 9 | 4.99 | 112 |
| three_levels_10000 | 16 | 713 | 939 | 23 | 6.72 | 177 | 766 | 1,279 | 20 | 5.73 | 195 |
| three_levels_10000 | 64 | 2,336 | 4,058 | 23 | 6.71 | 177 | 2,850 | 4,337 | 18 | 5.94 | 227 |
| child_filter_1 | 1 | 2.61 | 4.51 | 379 | 0.40 | 2.42 | 3.20 | 4.82 | 313 | 1.01 | 2.15 |
| child_filter_1 | 16 | 15.87 | 31.81 | 928 | 0.29 | 4.30 | 12.16 | 32.67 | 366 | 1.18 | 10.91 |
| child_filter_1 | 64 | 66.80 | 93.77 | 952 | 0.31 | 4.20 | 87.05 | 270 | 274 | 1.63 | 14.60 |
| child_filter_100 | 1 | 5.30 | 9.11 | 188 | 0.49 | 5.04 | 6.05 | 9.16 | 167 | 1.32 | 4.67 |
| child_filter_100 | 16 | 34.63 | 63.81 | 451 | 0.42 | 8.87 | 31.33 | 57.57 | 497 | 1.33 | 8.04 |
| child_filter_100 | 64 | 143 | 216 | 451 | 0.42 | 8.86 | 123 | 233 | 495 | 1.65 | 8.07 |
| child_filter_1000 | 1 | 19.96 | 30.22 | 49 | 1.40 | 19.95 | 19.96 | 28.33 | 50 | 1.64 | 18.14 |
| child_filter_1000 | 16 | 135 | 230 | 116 | 1.19 | 34.42 | 121 | 229 | 125 | 1.76 | 32.07 |
| child_filter_1000 | 64 | 553 | 701 | 116 | 1.17 | 34.55 | 487 | 950 | 125 | 2.17 | 32.00 |
| child_filter_10000 | 1 | 66.24 | 84.99 | 14 | 5.93 | 66.68 | 71.90 | 85.85 | 14 | 3.90 | 69.62 |
| child_filter_10000 | 16 | 457 | 608 | 34 | 4.94 | 118 | 513 | 733 | 32 | 4.47 | 126 |
| child_filter_10000 | 64 | 1,624 | 2,860 | 34 | 4.75 | 117 | 1,930 | 2,929 | 31 | 4.81 | 129 |
| parent_filter_1 | 1 | 0.20 | 0.27 | 4,709 | 0.17 | 0.13 | 0.97 | 1.17 | 1,010 | 0.65 | 0.27 |
| parent_filter_1 | 16 | 0.84 | 1.55 | 17,372 | 0.21 | 0.22 | 6.65 | 7.60 | 2,398 | 0.99 | 0.32 |
| parent_filter_1 | 64 | 3.45 | 6.14 | 17,456 | 0.22 | 0.22 | 28.30 | 33.75 | 2,226 | 1.05 | 0.37 |
| parent_filter_100 | 1 | 0.54 | 0.63 | 1,806 | 0.21 | 0.39 | 1.33 | 1.56 | 735 | 0.68 | 0.61 |
| parent_filter_100 | 16 | 3.03 | 5.53 | 5,127 | 0.23 | 0.78 | 6.59 | 8.09 | 2,578 | 1.02 | 0.96 |
| parent_filter_100 | 64 | 12.53 | 18.80 | 5,073 | 0.24 | 0.79 | 30.72 | 36.51 | 2,054 | 1.12 | 0.94 |
| zone_aggregate_1 | 1 | 0.25 | 0.33 | 3,852 | 0.27 | 0.11 | 0.81 | 1.06 | 1,199 | 0.67 | 0.10 |
| zone_aggregate_1 | 16 | 0.91 | 2.70 | 13,993 | 0.28 | 0.19 | 6.93 | 7.84 | 2,304 | 1.02 | 0.12 |
| zone_aggregate_1 | 64 | 3.92 | 8.06 | 15,166 | 0.26 | 0.20 | 30.04 | 35.28 | 2,105 | 1.08 | 0.13 |
| zone_aggregate_100 | 1 | 0.48 | 0.60 | 2,072 | 0.23 | 0.31 | 1.00 | 1.24 | 986 | 0.68 | 0.27 |
| zone_aggregate_100 | 16 | 1.55 | 2.63 | 9,752 | 0.29 | 0.40 | 7.12 | 8.17 | 2,236 | 1.04 | 0.32 |
| zone_aggregate_100 | 64 | 5.98 | 10.23 | 9,759 | 0.29 | 0.41 | 29.50 | 35.01 | 2,139 | 1.09 | 0.36 |
| zone_aggregate_1000 | 1 | 1.43 | 2.51 | 640 | 0.30 | 1.37 | 1.95 | 3.01 | 476 | 0.75 | 1.37 |
| zone_aggregate_1000 | 16 | 7.15 | 13.71 | 2,091 | 0.29 | 1.91 | 7.03 | 16.24 | 1,981 | 0.94 | 2.00 |
| zone_aggregate_1000 | 64 | 30.33 | 47.57 | 2,092 | 0.29 | 1.91 | 32.51 | 56.58 | 1,884 | 1.29 | 2.02 |
| zone_aggregate_10000 | 1 | 14.10 | 18.82 | 73 | 0.93 | 13.55 | 15.31 | 20.82 | 66 | 1.25 | 13.92 |
| zone_aggregate_10000 | 16 | 83.74 | 126 | 194 | 0.77 | 20.61 | 92.13 | 131 | 175 | 1.23 | 22.92 |
| zone_aggregate_10000 | 64 | 295 | 552 | 198 | 0.68 | 20.16 | 343 | 592 | 180 | 1.54 | 22.26 |

## Before and after

| Form | Values in | Clients | Before p50 ms | Before req/s | Before server CPU ms | Now p50 ms | Now req/s | Now server CPU ms | Hasura p50 ms | Hasura req/s | Hasura server CPU ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | variables | 1 | 0.33 | 2,265 | 0.19 | 0.27 | 2,569 | 0.18 | 0.96 | 919 | 0.80 |
| zone_trips_1 | variables | 16 | 1.24 | 7,313 | 0.22 | 0.97 | 8,194 | 0.22 | 8.27 | 1,898 | 1.20 |
| zone_trips_1 | variables | 64 | 7.55 | 7,254 | 0.22 | 6.68 | 7,987 | 0.22 | 34.08 | 2,198 | 1.25 |
| zone_trips_100 | variables | 1 | 1.04 | 310 | 0.46 | 0.99 | 327 | 0.35 | 1.78 | 255 | 0.97 |
| zone_trips_100 | variables | 16 | 6.93 | 619 | 0.51 | 9.70 | 606 | 0.35 | 7.21 | 601 | 1.07 |
| zone_trips_100 | variables | 64 | 71.50 | 625 | 0.54 | 66.56 | 604 | 0.37 | 45.11 | 698 | 1.55 |
| zone_trips_1000 | variables | 1 | 7.16 | 80 | 2.05 | 7.76 | 81 | 0.99 | 9.31 | 70 | 1.66 |
| zone_trips_1000 | variables | 16 | 62.26 | 164 | 2.23 | 64.67 | 149 | 1.00 | 67.60 | 140 | 1.58 |
| zone_trips_1000 | variables | 64 | 295 | 165 | 2.24 | 349 | 150 | 1.02 | 293 | 159 | 1.95 |
| zone_trips_10000 | variables | 1 | 92.53 | 11 | 16.27 | 71.46 | 12 | 6.52 | 105 | 9 | 4.10 |
| zone_trips_10000 | variables | 16 | 538 | 28 | 16.49 | 719 | 21 | 5.79 | 659 | 21 | 4.40 |
| zone_trips_10000 | variables | 64 | 2,127 | 28 | 16.71 | 2,521 | 21 | 5.74 | 2,615 | 20 | 4.73 |
| zone_trips_unordered_1 | variables | 1 | 0.23 | 4,066 | 0.17 | 0.15 | 6,368 | 0.21 | 0.87 | 1,117 | 0.73 |
| zone_trips_unordered_1 | variables | 16 | 0.91 | 15,898 | 0.21 | 0.41 | 20,950 | 0.19 | 7.56 | 2,179 | 1.10 |
| zone_trips_unordered_1 | variables | 64 | 3.87 | 15,995 | 0.22 | 1.46 | 21,994 | 0.18 | 33.68 | 1,866 | 1.22 |
| zone_trips_unordered_100 | variables | 1 | 1.20 | 793 | 0.50 | 0.64 | 1,500 | 0.22 | 1.43 | 669 | 0.80 |
| zone_trips_unordered_100 | variables | 16 | 4.89 | 2,894 | 0.59 | 3.15 | 4,537 | 0.26 | 8.08 | 1,960 | 1.20 |
| zone_trips_unordered_100 | variables | 64 | 21.69 | 2,871 | 0.58 | 14.17 | 4,447 | 0.26 | 35.81 | 1,749 | 1.31 |
| zone_trips_unordered_1000 | variables | 1 | 6.70 | 130 | 2.77 | 3.42 | 246 | 0.60 | 4.61 | 189 | 1.31 |
| zone_trips_unordered_1000 | variables | 16 | 33.98 | 433 | 3.30 | 22.74 | 632 | 0.63 | 24.69 | 577 | 1.42 |
| zone_trips_unordered_1000 | variables | 64 | 137 | 434 | 3.29 | 93.19 | 634 | 0.63 | 103 | 574 | 1.82 |
| zone_trips_unordered_10000 | variables | 1 | 86.77 | 11 | 30.56 | 45.96 | 21 | 5.80 | 55.03 | 18 | 4.22 |
| zone_trips_unordered_10000 | variables | 16 | 431 | 37 | 36.13 | 308 | 52 | 5.29 | 342 | 43 | 4.96 |
| zone_trips_unordered_10000 | variables | 64 | 1,637 | 37 | 35.87 | 1,202 | 52 | 5.33 | 1,381 | 43 | 5.23 |
| zones_few_2500 | variables | 1 | 6.21 | 155 | 3.41 | 8.26 | 118 | 1.56 | 9.85 | 99 | 1.81 |
| zones_few_2500 | variables | 16 | 36.86 | 427 | 4.73 | 56.75 | 267 | 1.97 | 62.88 | 254 | 2.00 |
| zones_few_2500 | variables | 64 | 152 | 422 | 4.88 | 232 | 266 | 1.92 | 238 | 253 | 2.32 |
| zones_page_200 | variables | 1 | 0.93 | 974 | 0.45 | 0.92 | 965 | 0.29 | 1.82 | 517 | 0.99 |
| zones_page_200 | variables | 16 | 3.73 | 3,839 | 0.58 | 5.15 | 2,843 | 0.35 | 8.62 | 1,973 | 1.37 |
| zones_page_200 | variables | 64 | 16.84 | 3,780 | 0.58 | 22.85 | 2,779 | 0.35 | 43.09 | 1,544 | 1.54 |
| trip_zone_1 | variables | 1 | 0.56 | 1,752 | 0.19 | 0.25 | 3,745 | 0.19 | 0.91 | 1,063 | 0.78 |
| trip_zone_1 | variables | 16 | 2.97 | 4,798 | 0.22 | 0.94 | 15,132 | 0.23 | 8.10 | 1,959 | 1.17 |
| trip_zone_1 | variables | 64 | 13.12 | 4,756 | 0.22 | 3.69 | 15,802 | 0.24 | 35.56 | 1,777 | 1.28 |
| trip_zone_100 | variables | 1 | 1.76 | 540 | 0.45 | 1.27 | 725 | 0.38 | 2.11 | 450 | 0.89 |
| trip_zone_100 | variables | 16 | 13.86 | 1,161 | 0.55 | 7.55 | 1,926 | 0.43 | 10.17 | 1,544 | 1.16 |
| trip_zone_100 | variables | 64 | 55.16 | 1,161 | 0.55 | 30.98 | 1,949 | 0.44 | 43.24 | 1,530 | 1.60 |
| trip_zone_1000 | variables | 1 | 10.82 | 89 | 2.65 | 2.48 | 330 | 1.59 | 4.85 | 190 | 1.43 |
| trip_zone_1000 | variables | 16 | 97.80 | 162 | 3.09 | 16.55 | 915 | 2.21 | 28.79 | 546 | 1.56 |
| trip_zone_1000 | variables | 64 | 376 | 162 | 3.15 | 66.82 | 914 | 2.24 | 112 | 541 | 1.97 |
| trip_zone_10000 | variables | 1 | 104 | 9 | 24.22 | 17.12 | 42 | 13.72 | 34.12 | 27 | 4.23 |
| trip_zone_10000 | variables | 16 | 943 | 17 | 26.22 | 118 | 124 | 20.38 | 264 | 63 | 5.46 |
| trip_zone_10000 | variables | 64 | 3,252 | 17 | 25.73 | 530 | 124 | 20.72 | 1,146 | 61 | 5.77 |
| two_lists_2 | variables | 1 | 0.44 | 1,596 | 0.22 | 0.39 | 1,819 | 0.18 | 1.18 | 709 | 1.03 |
| two_lists_2 | variables | 16 | 2.03 | 4,477 | 0.24 | 1.86 | 5,053 | 0.22 | 10.89 | 1,431 | 1.53 |
| two_lists_2 | variables | 64 | 12.67 | 4,448 | 0.24 | 11.05 | 5,015 | 0.21 | 44.34 | 1,520 | 1.74 |
| two_lists_100 | variables | 1 | 6.59 | 109 | 4.31 | 1.26 | 297 | 0.35 | 2.23 | 212 | 1.22 |
| two_lists_100 | variables | 16 | 41.17 | 276 | 6.08 | 11.84 | 600 | 0.37 | 9.98 | 599 | 1.44 |
| two_lists_100 | variables | 64 | 226 | 277 | 6.16 | 81.56 | 611 | 0.37 | 51.39 | 665 | 1.85 |
| two_lists_1000 | variables | 1 | 449 | 2 | 343 | 8.41 | 72 | 1.08 | 9.70 | 68 | 1.84 |
| two_lists_1000 | variables | 16 | 2,675 | 4 | 657 | 74.10 | 135 | 1.06 | 75.12 | 130 | 1.99 |
| two_lists_1000 | variables | 64 | 9,796 | 4 | 634 | 384 | 140 | 1.06 | 301 | 158 | 2.30 |
| two_lists_10000 | variables | 1 | fails |  |  | 175 | 6 | 9.95 | 168 | 6 | 5.81 |
| three_levels_1 | variables | 1 | 0.78 | 1,101 | 0.22 | 0.33 | 2,278 | 0.18 | 1.02 | 855 | 0.87 |
| three_levels_1 | variables | 16 | 4.75 | 2,805 | 0.24 | 1.31 | 6,866 | 0.21 | 9.15 | 1,719 | 1.30 |
| three_levels_1 | variables | 64 | 20.32 | 2,735 | 0.24 | 8.49 | 6,723 | 0.22 | 40.01 | 1,566 | 1.43 |
| three_levels_100 | variables | 1 | 2.65 | 205 | 0.73 | 1.33 | 278 | 0.35 | 2.86 | 196 | 1.15 |
| three_levels_100 | variables | 16 | 27.65 | 437 | 0.68 | 16.43 | 509 | 0.38 | 16.85 | 502 | 1.25 |
| three_levels_100 | variables | 64 | 119 | 438 | 0.80 | 98.24 | 516 | 0.39 | 74.90 | 564 | 1.68 |
| three_levels_1000 | variables | 1 | 18.34 | 38 | 3.96 | 9.51 | 57 | 1.37 | 10.45 | 54 | 1.78 |
| three_levels_1000 | variables | 16 | 153 | 82 | 3.81 | 89.60 | 128 | 1.21 | 77.41 | 129 | 1.83 |
| three_levels_1000 | variables | 64 | 664 | 81 | 3.69 | 436 | 131 | 1.19 | 321 | 146 | 2.15 |
| three_levels_10000 | variables | 1 | 105 | 9 | 29.12 | 106 | 9 | 8.71 | 114 | 9 | 4.99 |
| three_levels_10000 | variables | 16 | 629 | 25 | 31.87 | 713 | 23 | 6.72 | 766 | 20 | 5.73 |
| three_levels_10000 | variables | 64 | 2,300 | 25 | 33.23 | 2,336 | 23 | 6.71 | 2,850 | 18 | 5.94 |
| child_filter_1 | variables | 1 | 2.43 | 412 | 0.31 | 2.61 | 379 | 0.40 | 3.20 | 313 | 1.01 |
| child_filter_1 | variables | 16 | 13.99 | 1,073 | 0.31 | 15.87 | 928 | 0.29 | 12.16 | 366 | 1.18 |
| child_filter_1 | variables | 64 | 58.36 | 1,087 | 0.31 | 66.80 | 952 | 0.31 | 87.05 | 274 | 1.63 |
| child_filter_100 | variables | 1 | 4.86 | 203 | 0.64 | 5.30 | 188 | 0.49 | 6.05 | 167 | 1.32 |
| child_filter_100 | variables | 16 | 29.06 | 520 | 0.61 | 34.63 | 451 | 0.42 | 31.33 | 497 | 1.33 |
| child_filter_100 | variables | 64 | 123 | 518 | 0.60 | 143 | 451 | 0.42 | 123 | 495 | 1.65 |
| child_filter_1000 | variables | 1 | 19.06 | 52 | 2.69 | 19.96 | 49 | 1.40 | 19.96 | 50 | 1.64 |
| child_filter_1000 | variables | 16 | 108 | 138 | 2.36 | 135 | 116 | 1.19 | 121 | 125 | 1.76 |
| child_filter_1000 | variables | 64 | 474 | 135 | 2.41 | 553 | 116 | 1.17 | 487 | 125 | 2.17 |
| child_filter_10000 | variables | 1 | 55.04 | 17 | 15.50 | 66.24 | 14 | 5.93 | 71.90 | 14 | 3.90 |
| child_filter_10000 | variables | 16 | 345 | 45 | 17.60 | 457 | 34 | 4.94 | 513 | 32 | 4.47 |
| child_filter_10000 | variables | 64 | 1,214 | 45 | 16.79 | 1,624 | 34 | 4.75 | 1,930 | 31 | 4.81 |
| parent_filter_1 | variables | 1 | 0.20 | 4,763 | 0.17 | 0.20 | 4,709 | 0.17 | 0.97 | 1,010 | 0.65 |
| parent_filter_1 | variables | 16 | 0.81 | 18,078 | 0.20 | 0.84 | 17,372 | 0.21 | 6.65 | 2,398 | 0.99 |
| parent_filter_1 | variables | 64 | 3.26 | 18,417 | 0.20 | 3.45 | 17,456 | 0.22 | 28.30 | 2,226 | 1.05 |
| parent_filter_100 | variables | 1 | 0.55 | 1,763 | 0.19 | 0.54 | 1,806 | 0.21 | 1.33 | 735 | 0.68 |
| parent_filter_100 | variables | 16 | 3.06 | 5,122 | 0.22 | 3.03 | 5,127 | 0.23 | 6.59 | 2,578 | 1.02 |
| parent_filter_100 | variables | 64 | 11.49 | 5,096 | 0.24 | 12.53 | 5,073 | 0.24 | 30.72 | 2,054 | 1.12 |
| zone_aggregate_1 | variables | 1 | 0.24 | 3,941 | 0.24 | 0.25 | 3,852 | 0.27 | 0.81 | 1,199 | 0.67 |
| zone_aggregate_1 | variables | 16 | 0.82 | 15,732 | 0.25 | 0.91 | 13,993 | 0.28 | 6.93 | 2,304 | 1.02 |
| zone_aggregate_1 | variables | 64 | 3.45 | 15,687 | 0.25 | 3.92 | 15,166 | 0.26 | 30.04 | 2,105 | 1.08 |
| zone_aggregate_100 | variables | 1 | 0.45 | 2,188 | 0.23 | 0.48 | 2,072 | 0.23 | 1.00 | 986 | 0.68 |
| zone_aggregate_100 | variables | 16 | 1.49 | 10,177 | 0.28 | 1.55 | 9,752 | 0.29 | 7.12 | 2,236 | 1.04 |
| zone_aggregate_100 | variables | 64 | 6.38 | 10,383 | 0.28 | 5.98 | 9,759 | 0.29 | 29.50 | 2,139 | 1.09 |
| zone_aggregate_1000 | variables | 1 | 1.38 | 666 | 0.27 | 1.43 | 640 | 0.30 | 1.95 | 476 | 0.75 |
| zone_aggregate_1000 | variables | 16 | 6.88 | 2,172 | 0.28 | 7.15 | 2,091 | 0.29 | 7.03 | 1,981 | 0.94 |
| zone_aggregate_1000 | variables | 64 | 28.33 | 2,220 | 0.29 | 30.33 | 2,092 | 0.29 | 32.51 | 1,884 | 1.29 |
| zone_aggregate_10000 | variables | 1 | 13.85 | 75 | 0.92 | 14.10 | 73 | 0.93 | 15.31 | 66 | 1.25 |
| zone_aggregate_10000 | variables | 16 | 74.05 | 198 | 0.75 | 83.74 | 194 | 0.77 | 92.13 | 175 | 1.23 |
| zone_aggregate_10000 | variables | 64 | 321 | 198 | 0.76 | 295 | 198 | 0.68 | 343 | 180 | 1.54 |
| mix | variables | 1 | 0.80 | 114 | 4.71 | 0.54 | 212 | 0.71 | 1.51 | 161 | 1.22 |
| mix | variables | 16 | 5.52 | 251 | 7.29 | 4.17 | 487 | 0.88 | 5.30 | 265 | 1.32 |
| mix | variables | 64 | 129 | 257 | 6.85 | 83.95 | 487 | 0.84 | 62.83 | 248 | 1.77 |
| mix | text | 1 | 6.28 | 36 | 23.96 | 1.89 | 103 | 6.32 | 1.41 | 176 | 1.14 |
| mix | text | 16 | 15.61 | 122 | 31.11 | 6.76 | 379 | 9.10 | 4.75 | 385 | 1.33 |
| mix | text | 64 | 13.58 | 160 | 24.26 | 21.50 | 427 | 8.12 | 42.99 | 426 | 1.69 |

## Draws whose answers differ in size, by the rows returned (one client)

| Form | Rows | Provisa n | Provisa p50 ms | Provisa p95 ms | Hasura n | Hasura p50 ms | Hasura p95 ms |
|---|---|---|---|---|---|---|---|
| zone_trips_unordered_1 | up to 1 | 5,646 | 0.14 | 0.21 | 997 | 0.86 | 1.11 |
| zone_trips_unordered_1 | up to 10 | 19,826 | 0.15 | 0.21 | 3,472 | 0.87 | 1.13 |
| zone_trips_unordered_100 | up to 100 | 1,276 | 0.44 | 0.54 | 578 | 1.19 | 1.43 |
| zone_trips_unordered_100 | up to 300 | 4,724 | 0.68 | 0.84 | 2,097 | 1.48 | 1.74 |
| zone_trips_unordered_1000 | up to 1,000 | 535 | 2.46 | 3.50 | 414 | 3.69 | 4.77 |
| zone_trips_unordered_1000 | up to 3,000 | 449 | 5.05 | 6.48 | 344 | 6.46 | 8.10 |
| zone_trips_unordered_10000 | up to 10,000 | 23 | 24.03 | 27.94 | 22 | 29.58 | 33.92 |
| zone_trips_unordered_10000 | up to 30,000 | 112 | 46.75 | 61.97 | 94 | 55.77 | 73.60 |
| parent_filter_100 | up to 100 | 6,758 | 0.54 | 0.63 | 2,757 | 1.32 | 1.56 |
| parent_filter_100 | up to 300 | 465 | 0.57 | 0.66 | 185 | 1.39 | 1.65 |

## The statement alone, and the server: audit and tracing off, unrestricted caller

| Form | Provisa's SQL alone ms | Hasura's SQL alone ms | of it parse and plan, Provisa | parse and plan, Hasura | Provisa p50 ms | Hasura p50 ms | Gap ms | Gap, SQL | Gap, server |
|---|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | 0.20 | 0.14 | 0.00 | 0.01 | 0.27 | 0.96 | -0.69 | +0.06 | -0.75 |
| zone_trips_100 | 0.87 | 0.81 | 0.00 | 0.00 | 0.99 | 1.78 | -0.79 | +0.06 | -0.86 |
| zone_trips_1000 | 8.67 | 9.32 | 0.70 | 0.87 | 7.76 | 9.31 | -1.55 | -0.65 | -0.90 |
| zone_trips_10000 | 105 | 82.22 | 2.27 | 0.00 | 71.46 | 105 | -33.96 | +22.74 | -56.70 |
| zone_trips_unordered_1 | 0.09 | 0.10 | 0.00 | 0.00 | 0.15 | 0.87 | -0.72 | -0.01 | -0.72 |
| zone_trips_unordered_100 | 0.37 | 0.41 | 0.00 | 0.00 | 0.64 | 1.43 | -0.79 | -0.04 | -0.75 |
| zone_trips_unordered_1000 | 2.60 | 3.25 | 0.00 | 0.08 | 3.42 | 4.61 | -1.18 | -0.65 | -0.54 |
| zone_trips_unordered_10000 | 33.45 | 39.26 | 5.77 | 6.32 | 45.96 | 55.03 | -9.07 | -5.80 | -3.26 |
| zones_few_2500 | 8.25 | 9.08 | 0.00 | 0.00 | 8.26 | 9.85 | -1.60 | -0.83 | -0.77 |
| zones_page_200 | 0.76 | 0.76 | 0.00 | 0.01 | 0.92 | 1.82 | -0.90 | +0.00 | -0.90 |
| trip_zone_1 | 0.17 | 0.09 | 0.00 | 0.00 | 0.25 | 0.91 | -0.66 | +0.08 | -0.74 |
| trip_zone_100 | 1.10 | 1.25 | 0.01 | 0.00 | 1.27 | 2.11 | -0.84 | -0.14 | -0.70 |
| trip_zone_1000 | 2.10 | 3.75 | 0.01 | 0.02 | 2.48 | 4.85 | -2.36 | -1.64 | -0.72 |
| trip_zone_10000 | 15.58 | 32.88 | 0.00 | 0.00 | 17.12 | 34.12 | -17.00 | -17.30 | +0.30 |
| two_lists_2 | 0.28 | 0.14 | 0.01 | 0.00 | 0.39 | 1.18 | -0.79 | +0.14 | -0.92 |
| two_lists_100 | 0.99 | 0.88 | 0.01 | 0.01 | 1.26 | 2.23 | -0.97 | +0.11 | -1.08 |
| two_lists_1000 | 8.96 | 9.22 | 0.72 | 0.00 | 8.41 | 9.70 | -1.29 | -0.26 | -1.03 |
| two_lists_10000 | 68.49 | 177 | 0.68 | 0.53 | 175 | 168 | +7.38 | -108.61 | +115.99 |
| three_levels_1 | 0.25 | 0.13 | 0.00 | 0.01 | 0.33 | 1.02 | -0.70 | +0.12 | -0.82 |
| three_levels_100 | 1.79 | 1.63 | 0.06 | 0.00 | 1.33 | 2.86 | -1.53 | +0.17 | -1.70 |
| three_levels_1000 | 14.57 | 14.30 | 0.58 | 0.00 | 9.51 | 10.45 | -0.94 | +0.27 | -1.22 |
| three_levels_10000 | 86.29 | 94.67 | 1.30 | 0.00 | 106 | 114 | -7.55 | -8.37 | +0.82 |
| child_filter_1 | 2.53 | 2.27 | 0.00 | 0.00 | 2.61 | 3.20 | -0.58 | +0.25 | -0.84 |
| child_filter_100 | 5.31 | 4.84 | 0.15 | 0.33 | 5.30 | 6.05 | -0.75 | +0.46 | -1.21 |
| child_filter_1000 | 23.84 | 23.60 | 1.93 | 2.96 | 19.96 | 19.96 | -0.01 | +0.24 | -0.24 |
| child_filter_10000 | 64.40 | 70.22 | 0.00 | 0.00 | 66.24 | 71.90 | -5.66 | -5.82 | +0.16 |
| parent_filter_1 | 0.16 | 0.26 | 0.01 | 0.00 | 0.20 | 0.97 | -0.76 | -0.10 | -0.67 |
| parent_filter_100 | 0.43 | 0.62 | 0.00 | 0.00 | 0.54 | 1.33 | -0.78 | -0.19 | -0.60 |
| zone_aggregate_1 | 0.19 | 0.09 | 0.00 | 0.00 | 0.25 | 0.81 | -0.56 | +0.09 | -0.66 |
| zone_aggregate_100 | 0.30 | 0.20 | 0.00 | 0.01 | 0.48 | 1.00 | -0.52 | +0.10 | -0.61 |
| zone_aggregate_1000 | 1.23 | 0.98 | 0.06 | 0.00 | 1.43 | 1.95 | -0.52 | +0.25 | -0.77 |
| zone_aggregate_10000 | 15.84 | 15.91 | 0.00 | 0.07 | 14.10 | 15.31 | -1.21 | -0.07 | -1.14 |

## Requests a second by CPUs

| Form | Clients |  | 1 CPUs | 2 CPUs | 4 CPUs | 8 CPUs | First to last | Also full |
|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | Provisa | 2,588 | 2,711 | 2,834 | 2,843 | 1.1x |  |
| zone_trips_1 | 1 | Hasura | 1,112 | 1,020 | 556 | 780 | 0.7x |  |
| zone_trips_1 | 16 | Provisa | 8,222 | 10,253 | 18,063 | 24,294 | 3.0x |  |
| zone_trips_1 | 16 | Hasura | 1,287 | 1,461 | 1,430 | 5,190 | 4.0x |  |
| zone_trips_1 | 64 | Provisa | 7,962 | 10,213 | 18,342 | 28,982 | 3.6x | postgresql |
| zone_trips_1 | 64 | Hasura | 1,243 | 1,661 | 1,081 | 2,566 | 2.1x |  |
| zone_trips_1000 | 1 | Provisa | 80 | 80 | 76 | 80 | 1.0x |  |
| zone_trips_1000 | 1 | Hasura | 76 | 69 | 40 | 67 | 0.9x |  |
| zone_trips_1000 | 16 | Provisa | 473 | 625 | 598 | 603 | 1.3x | postgresql |
| zone_trips_1000 | 16 | Hasura | 579 | 571 | 484 | 518 | 0.9x | postgresql |
| zone_trips_1000 | 64 | Provisa | 474 | 616 | 602 | 599 | 1.3x | postgresql |
| zone_trips_1000 | 64 | Hasura | 585 | 579 | 485 | 523 | 0.9x | postgresql |
| zones_few_2500 | 1 | Provisa | 136 | 121 | 136 | 109 | 0.8x |  |
| zones_few_2500 | 1 | Hasura | 111 | 95 | 75 | 85 | 0.8x |  |
| zones_few_2500 | 16 | Provisa | 621 | 803 | 993 | 867 | 1.4x | postgresql |
| zones_few_2500 | 16 | Hasura | 728 | 715 | 745 | 788 | 1.1x | postgresql |
| zones_few_2500 | 64 | Provisa | 608 | 823 | 969 | 884 | 1.5x | postgresql |
| zones_few_2500 | 64 | Hasura | 739 | 642 | 770 | 805 | 1.1x | postgresql |
| zones_page_200 | 1 | Provisa | 1,054 | 1,087 | 1,060 | 1,103 | 1.0x |  |
| zones_page_200 | 1 | Hasura | 604 | 568 | 286 | 444 | 0.7x |  |
| zones_page_200 | 16 | Provisa | 4,364 | 6,589 | 9,298 | 9,624 | 2.2x |  |
| zones_page_200 | 16 | Hasura | 1,101 | 1,219 | 1,382 | 4,325 | 3.9x |  |
| zones_page_200 | 64 | Provisa | 4,452 | 6,623 | 9,939 | 10,400 | 2.3x | postgresql |
| zones_page_200 | 64 | Hasura | 1,040 | 1,229 | 986 | 2,377 | 2.3x |  |

## Bytes of the answer

| Form | Rows | Provisa bytes | Hasura bytes |
|---|---|---|---|
| zone_trips_1 | 1 | 237 | 240 |
| zone_trips_100 | 100 | 15,511 | 15,712 |
| zone_trips_1000 | 1,000 | 155,303 | 157,304 |
| zone_trips_10000 | 10,000 | 1,562,271 | 1,582,602 |
| zone_trips_unordered_1 | 2 | 367 | 371 |
| zone_trips_unordered_100 | 136 | 21,434 | 21,594 |
| zone_trips_unordered_1000 | 1,092 | 172,050 | 173,683 |
| zone_trips_unordered_10000 | 12,922 | 2,025,561 | 2,041,310 |
| zones_few_2500 | 2,398 | 391,452 | 398,189 |
| zones_page_200 | 182 | 29,750 | 30,340 |
| trip_zone_1 | 1 | 240 | 243 |
| trip_zone_100 | 100 | 21,274 | 21,973 |
| trip_zone_1000 | 1,000 | 212,466 | 219,487 |
| trip_zone_10000 | 10,000 | 2,123,565 | 2,193,592 |
| two_lists_2 | 2 | 403 | 411 |
| two_lists_100 | 100 | 15,509 | 15,716 |
| two_lists_1000 | 1,000 | 155,009 | 157,009 |
| two_lists_10000 | 10,000 | 1,560,037 | 1,580,114 |
| three_levels_1 | 1 | 295 | 300 |
| three_levels_100 | 100 | 21,424 | 21,820 |
| three_levels_1000 | 1,000 | 214,312 | 218,333 |
| three_levels_10000 | 10,000 | 2,155,160 | 2,195,547 |
| child_filter_1 | 1 | 241 | 244 |
| child_filter_100 | 100 | 15,774 | 15,976 |
| child_filter_1000 | 1,000 | 156,877 | 158,858 |
| child_filter_10000 | 10,000 | 1,568,746 | 1,588,847 |
| parent_filter_1 | 1 | 73 | 71 |
| parent_filter_100 | 71 | 3,205 | 3,334 |
| zone_aggregate_1 | 1 | 156 | 160 |
| zone_aggregate_100 | 1 | 156 | 160 |
| zone_aggregate_1000 | 1 | 159 | 163 |
| zone_aggregate_10000 | 1 | 160 | 164 |

## Memory at the largest size of each form

| Form | Clients | Provisa MiB | Hasura MiB |
|---|---|---|---|
| zone_trips_10000 | 1 | 2,573 | 472 |
| zone_trips_10000 | 16 | 2,574 | 497 |
| zone_trips_10000 | 64 | 2,576 | 523 |
| zone_trips_unordered_10000 | 1 | 2,669 | 770 |
| zone_trips_unordered_10000 | 16 | 2,676 | 918 |
| zone_trips_unordered_10000 | 64 | 2,688 | 791 |
| zones_few_2500 | 1 | 2,740 | 418 |
| zones_few_2500 | 16 | 2,740 | 454 |
| zones_few_2500 | 64 | 2,740 | 436 |
| zones_page_200 | 1 | 2,746 | 346 |
| zones_page_200 | 16 | 2,747 | 346 |
| zones_page_200 | 64 | 2,732 | 342 |
| trip_zone_10000 | 1 | 2,890 | 938 |
| trip_zone_10000 | 16 | 2,896 | 965 |
| trip_zone_10000 | 64 | 2,897 | 1,054 |
| two_lists_10000 | 1 | 2,920 | 482 |
| two_lists_10000 | 16 | 2,920 | 475 |
| two_lists_10000 | 64 | 2,920 | 556 |
| three_levels_10000 | 1 | 2,961 | 618 |
| three_levels_10000 | 16 | 2,969 | 732 |
| three_levels_10000 | 64 | 2,969 | 718 |
| child_filter_10000 | 1 | 3,512 | 626 |
| child_filter_10000 | 16 | 3,513 | 638 |
| child_filter_10000 | 64 | 3,513 | 791 |
| parent_filter_100 | 1 | 3,515 | 327 |
| parent_filter_100 | 16 | 3,515 | 337 |
| parent_filter_100 | 64 | 3,515 | 337 |
| zone_aggregate_10000 | 1 | 3,516 | 183 |
| zone_aggregate_10000 | 16 | 3,516 | 183 |
| zone_aggregate_10000 | 64 | 3,516 | 184 |

## What a product cannot express

- provisa, zone_aggregate: no aggregate field under a parent row: the same count and total are asked for with a second root field over the trips of that zone, in the one request
- an aggregate of each of many parents' children, beside the parents: Provisa: no aggregate field under a parent row, and a second root field answers one parent. Hasura: expressible

