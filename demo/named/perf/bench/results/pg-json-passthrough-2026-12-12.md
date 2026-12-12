# PostgreSQL-built JSON passed through, against today's read (2026-12-12)

Requirements REQ-2396 and REQ-2403. Internal analysis, no product change. Provisa at `a249fe1142`, one PostgreSQL database, one client.

## Result

Passing PostgreSQL's JSON through halves today's time at 100,000 rows. Provisa's own encoder gets as much or more when it reads libpq's result directly, without Python rows in between. That code is already on `main` (`fetch_raw`, `PgBatches`), but the GraphQL endpoint does not use it.

| p50 ms at 100,000 rows | Flat | Nested |
|---|---|---|
| Today | 300 | 536 |
| Encoder over libpq's result | 117 | 285 |
| PostgreSQL's JSON, a row at a time | 146 | 285 |
| PostgreSQL's JSON, the whole answer | 119 | 275 |
| Hasura's statement | 134 | 243 |

Most of today's time goes into Python rows. Building them and reading them back costs about 170 ms of the 300.

Passthrough moves work to the database. For 100,000 flat rows PostgreSQL's CPU rises from 49 ms to between 107 and 135 ms. At 100 rows and fewer, no form saves more than 0.9 ms.

## A wrong answer found

At 100,000 trips Provisa's nested list is not in the order the query asks for. The query has `taxiTrips(order_by: {tripId: asc}, limit: 100000)`. The booted server answered with the right 100,000 trips, but trip 1824679 is followed by trip 546366.

The lateral join sorts the trips. The statement then sorts the joined rows by `location_id`, `zone` and the zone's row number, with no key for the trips. Lists up to 10,000 trips came back in order. At 100,000 that second sort no longer fits in `work_mem` (4 MB here) and goes to disk (`external merge Disk: 8024kB`), which does not keep the order of rows with equal keys. The run compares `today` with the other forms after putting its trips in order, and records the fault in `today_in_the_order_asked`.

## What was compared

| Name | Statement | What Provisa does with it |
|---|---|---|
| `today` (a) | The one Provisa sent, read from PostgreSQL's log | psycopg builds Python rows, the Rust encoder writes the JSON |
| `today_raw` | Same | The Rust encoder reads libpq's result, no Python row is built |
| `nested_parsed` (a) | The zone's columns and PostgreSQL's JSON list of trips | The encoder parses the list and writes it again |
| `rows_num`, `rows_str` (b) | `row_to_json` of each root row | Values joined by commas, not decoded |
| `whole_num`, `whole_str` (c) | `json_agg` of those rows | One value, held in memory |
| `whole_landed` (c) | As `whole_num` | One value, through the answer-parts store (REQ-2399) |
| `hasura` (d) | Hasura v2's | As `whole_num` |

`_num` has decimals as JSON numbers, `_str` as strings of their digits.

Two facts differ from the job's description:

- **`zone_trips` no longer parses PostgreSQL's JSON.** Its `order_by` makes Provisa read one typed row per trip through a lateral join. A nested list without `order_by` is still read as JSON and parsed, so `nested_parsed` measures that.
- **Decimals as numbers are not the default on this commit.** `a249fe1142` amends REQ-2171 so a decimal is the string of its exact digits. Both forms are measured.

Hasura's flat statement is the one PostgreSQL logged in the limits run (v2.51.9, `competitor-limits-2026-12-10.md`). Its nested statement was not in any kept log. It is written here from the flat one and the lateral join Hasura's generator produces for an array relationship, so treat `hasura` on `zone_trips` as a reconstruction.

## Same answer

`today`'s bytes equal the booted server's for every form and size. Every other form gives the same JSON at every size, apart from the decimal form, whitespace, Hasura's column names and the order fault above. The run stops on any other difference.

## Times

Milliseconds from sending the statement to the last chunk of the response body being ready, p50 / p95. HTTP, authentication, compilation and audit are outside it.

| Form | today | today_raw | nested_parsed | rows_num | rows_str | whole_num | whole_str | whole_landed | hasura |
|---|---|---|---|---|---|---|---|---|---|
| trips_1 | 0.39 / 0.46 | 0.38 / 0.47 | - | 0.33 / 0.42 | 0.33 / 0.39 | 0.10 / 0.12 | 0.10 / 0.14 | 0.34 / 0.39 | 0.08 / 0.11 |
| trips_100 | 0.62 / 0.66 | 0.46 / 0.48 | - | 0.44 / 0.46 | 0.45 / 0.48 | 0.21 / 0.22 | 0.22 / 0.23 | 0.44 / 0.47 | 0.20 / 0.22 |
| trips_1000 | 2.89 / 3.05 | 1.21 / 1.32 | - | 1.48 / 1.64 | 1.60 / 1.75 | 1.21 / 1.31 | 1.33 / 1.44 | 1.49 / 1.59 | 1.34 / 1.50 |
| trips_10000 | 26.7 / 28.0 | 9.28 / 9.98 | - | 12.8 / 13.4 | 13.6 / 14.5 | 11.9 / 12.4 | 13.2 / 13.7 | 12.9 / 13.1 | 13.5 / 13.9 |
| trips_100000 | 300 / 328 | 117 / 133 | - | 146 / 161 | 160 / 183 | 119 / 130 | 129 / 141 | 128 / 141 | 134 / 162 |
| zone_trips_1 | 0.65 / 0.75 | 0.65 / 0.71 | 0.39 / 0.43 | 0.37 / 0.40 | 0.37 / 0.40 | 0.14 / 0.15 | 0.14 / 0.15 | 0.38 / 0.41 | 0.11 / 0.12 |
| zone_trips_100 | 1.40 / 2.07 | 1.17 / 1.48 | 1.00 / 1.22 | 0.80 / 0.92 | 0.82 / 0.97 | 0.56 / 0.65 | 0.58 / 1.08 | 0.83 / 0.99 | 0.55 / 0.63 |
| zone_trips_1000 | 6.22 / 6.66 | 4.17 / 4.73 | 5.13 / 5.79 | 3.62 / 4.10 | 3.79 / 4.20 | 3.30 / 3.68 | 3.44 / 3.81 | 3.68 / 4.04 | 3.43 / 3.85 |
| zone_trips_10000 | 99.7 / 119 | 79.9 / 86.7 | 97.6 / 117 | 64.4 / 72.1 | 81.0 / 96.6 | 64.9 / 77.4 | 79.4 / 95.2 | 64.8 / 103 | 76.2 / 92.4 |
| zone_trips_100000 | 536 / 805 | 285 / 421 | 476 / 575 | 285 / 357 | 284 / 386 | 275 / 340 | 283 / 376 | 292 / 446 | 243 / 365 |

`whole_num` and `hasura` skip the answer-parts store that every GraphQL list goes through today; `whole_landed` does not. That is the whole lead of `whole_num` at one row: the store costs about 0.24 ms, and 9 ms at 100,000 flat rows. The `zone_trips_100000` p95s are 21% to 53% above their p50s, so differences under about 40 ms in that row are not settled by this run. At 10,000 nested rows decimals as strings cost PostgreSQL 14 to 16 ms more than as numbers. At 100,000 they cost 8 to 15 ms, and the run does not explain why the smaller size pays as much.

## CPU

Per request, PostgreSQL + Python, ms. No plan used JIT or a parallel worker, so the backend's CPU is all of PostgreSQL's.

| Form | today | today_raw | nested_parsed | rows_num | rows_str | whole_num | whole_str | whole_landed | hasura |
|---|---|---|---|---|---|---|---|---|---|
| trips_1 | 0.03 + 0.37 | 0.03 + 0.37 | - | 0.03 + 0.31 | 0.03 + 0.31 | 0.04 + 0.07 | 0.04 + 0.07 | 0.04 + 0.31 | 0.02 + 0.06 |
| trips_100 | 0.06 + 0.57 | 0.06 + 0.40 | - | 0.13 + 0.32 | 0.15 + 0.32 | 0.14 + 0.07 | 0.15 + 0.07 | 0.14 + 0.31 | 0.14 + 0.07 |
| trips_1000 | 0.35 + 2.65 | 0.35 + 0.98 | - | 1.06 + 0.54 | 1.18 + 0.54 | 1.08 + 0.17 | 1.20 + 0.18 | 1.07 + 0.47 | 1.21 + 0.18 |
| trips_10000 | 3.44 + 24.7 | 3.42 + 7.11 | - | 10.7 + 3.30 | 11.8 + 3.18 | 10.6 + 1.54 | 11.8 + 1.61 | 10.6 + 2.43 | 12.0 + 1.64 |
| trips_100000 | 49.4 + 261 | 50.1 + 80.0 | - | 124 + 35.1 | 135 + 34.2 | 110 + 13.4 | 120 + 13.9 | 107 + 24.6 | 125 + 16.2 |
| zone_trips_1 | 0.13 + 0.54 | 0.13 + 0.53 | 0.05 + 0.34 | 0.06 + 0.31 | 0.06 + 0.31 | 0.07 + 0.07 | 0.07 + 0.07 | 0.07 + 0.31 | 0.04 + 0.07 |
| zone_trips_100 | 0.53 + 0.97 | 0.53 + 0.71 | 0.50 + 0.58 | 0.48 + 0.36 | 0.50 + 0.38 | 0.48 + 0.09 | 0.52 + 0.11 | 0.50 + 0.38 | 0.49 + 0.10 |
| zone_trips_1000 | 2.85 + 3.57 | 2.85 + 1.61 | 3.28 + 2.03 | 3.13 + 0.61 | 3.33 + 0.60 | 3.19 + 0.25 | 3.32 + 0.24 | 3.16 + 0.63 | 3.27 + 0.26 |
| zone_trips_10000 | 72.4 + 31.1 | 71.6 + 11.1 | 78.9 + 19.7 | 63.4 + 2.46 | 79.6 + 2.77 | 65.3 + 1.71 | 79.0 + 1.79 | 65.3 + 2.58 | 75.7 + 1.93 |
| zone_trips_100000 | 192 + 351 | 180 + 126 | 269 + 217 | 261 + 28.8 | 269 + 26.7 | 267 + 17.0 | 282 + 16.0 | 263 + 32.3 | 227 + 21.6 |

## Bytes and memory

Response body, bytes.

| Form | today, today_raw | nested_parsed | rows_num | rows_str | whole_num, whole_landed | whole_str | hasura |
|---|---|---|---|---|---|---|---|
| trips_1 | 176 | - | 170 | 176 | 170 | 176 | 180 |
| trips_100 | 14,955 | - | 14,355 | 14,955 | 14,454 | 15,054 | 15,454 |
| trips_1000 | 150,243 | - | 144,243 | 150,243 | 145,242 | 151,242 | 155,242 |
| trips_10000 | 1,512,146 | - | 1,452,146 | 1,512,146 | 1,462,145 | 1,522,145 | 1,562,145 |
| trips_100000 | 15,233,197 | - | 14,633,197 | 15,233,197 | 14,733,196 | 15,333,196 | 15,733,196 |
| zone_trips_1 | 232 | 232 | 226 | 232 | 226 | 232 | 238 |
| zone_trips_100 | 15,297 | 15,297 | 14,796 | 15,396 | 14,796 | 15,396 | 15,798 |
| zone_trips_1000 | 153,415 | 153,415 | 148,414 | 154,414 | 148,414 | 154,414 | 158,416 |
| zone_trips_10000 | 1,538,609 | 1,538,609 | 1,488,608 | 1,548,608 | 1,488,608 | 1,548,608 | 1,588,610 |
| zone_trips_100000 | 15,500,060 | 15,500,060 | 15,000,059 | 15,600,059 | 15,000,059 | 15,600,059 | 16,000,061 |

Provisa's peak memory above a one-row request, MB, each form in a fresh process with the parts store inside it. One process per cell, so read differences of 10 MB or less as noise.

| Form | today | today_raw | nested_parsed | rows_num | rows_str | whole_num | whole_str | whole_landed | hasura |
|---|---|---|---|---|---|---|---|---|---|
| trips_10000 | 15 | 5 | - | 8 | 9 | 8 | 2 | 8 | 5 |
| zone_trips_10000 | 21 | 12 | 14 | 10 | 6 | 7 | 16 | 12 | 11 |
| trips_100000 | 69 | 37 | - | 44 | 41 | 87 | 77 | 103 | 79 |
| zone_trips_100000 | 129 | 107 | 169 | 90 | 94 | 75 | 78 | 105 | 93 |

## Where today's time goes at 100,000 rows

Median wall ms of ten profiled requests. Each stage is its own median, so "store and send" is the total less the others.

| Stage | trips, today | trips, today_raw | zone_trips, today | zone_trips, today_raw | zone_trips, nested_parsed |
|---|---|---|---|---|---|
| PostgreSQL and receiving its result | 52 | 51 | 195 | 185 | 272 |
| of which PostgreSQL's CPU | 50 | 50 | 176 | 173 | 264 |
| psycopg building Python rows | 48 | - | 53 | - | 2 |
| Encode | 176 | 51 | 219 | 60 | 199 (parse and write) |
| Store and send | 20 | 13 | 47 | 29 | 11 |
| Total | 297 | 116 | 514 | 274 | 483 |

Today's statement parses no JSON. Where a nested list is parsed, the parse and the write are one call into the encoder, and this run does not split them.

Booted Provisa over HTTP, same machine and database, p50: `trips` 1.93, 2.11, 5.56, 30.2 and 323 ms at 1, 100, 1,000, 10,000 and 100,000 rows; `zone_trips` 2.33, 2.97, 8.55, 109 and 513 ms. From 10,000 rows the read and encode timed here are nearly all of a request.

## The gap with Hasura

An estimate, not a measurement. It takes the share of the HTTP time each form saves here and applies it to the published p50s (`competitor-timing-2026-12-11.md`, n2-standard-16). That run was an older commit on another CPU, so a rerun there has to confirm it.

| Form | Provisa published | Hasura published | With today_raw | With rows_num | With rows_str |
|---|---|---|---|---|---|
| trips_1000 | 12.2 | 5.4 | 8.5 | 9.1 | 9.4 |
| trips_10000 | 69.3 | 42.2 | 29 | 37 | 39 |
| trips_100000 | 650 | 400 | 284 | 342 | 369 |
| zone_trips_1000 | 18.4 | 9.6 | 14.0 | 12.8 | 13.2 |
| zone_trips_10000 | 175 | 146 | 143 | 118 | 145 |
| zone_trips_100000 | 823 | 542 | 420 | 420 | 420 |

## How it was run

| | |
|---|---|
| Machine | Apple M3 Pro, 12 cores, 18 GB, shared with other work |
| What else ran | Load average 5.7 to 8.9. `fseventsd` held one core throughout; Spotlight, a browser, `git` and other agents' Python processes came and went; swap was nearly full. Forms were taken in a new random order each round, so this fell on all of them alike |
| PostgreSQL | 16.11, the tests' embedded server: own data directory, Unix socket, `shared_buffers` 512 MB, `work_mem` 4 MB. Deleted at the end |
| Data | TLC yellow-cab trips 2024-01, 2,964,624 rows, 265 zones; zone 132 |
| Requests | 200, 100, 60, 30 and 20 timed per form at 1, 100, 1,000, 10,000 and 100,000 rows, after warming past PostgreSQL's five custom plans |
| Code | Provisa's own PostgreSQL driver, Rust encoder (release build) and answer-parts store on the embedded Redis |
| Command | `~/.provisa-agent/heavy.sh .venv/bin/python demo/named/perf/bench/pg_json_passthrough.py run --cache-dir ~/.cache/provisa-bench-tlc --out DIR` |

A deployment with a Redis server sends each part over a connection, which these times do not include.

## Recommendation

p50 ms at 100,000 and 10,000 rows, decimals as strings:

| Shape | Rows | today | today_raw | rows_str | whole_str | hasura |
|---|---|---|---|---|---|---|
| Flat | 10,000 | 26.7 | 9.28 | 13.6 | 13.2 | 13.5 |
| Flat | 100,000 | 300 | 117 | 160 | 129 | 134 |
| Nested | 10,000 | 99.7 | 79.9 | 81.0 | 79.4 | 76.2 |
| Nested | 100,000 | 536 | 285 | 284 | 283 | 243 |

1. **Flat lists, every size:** have the GraphQL encoder read libpq's result (`today_raw`). Passthrough is no faster from 1,000 rows up and more than doubles the database's CPU.
2. **Nested lists, every size:** make the same change, and fix the order fault with it. With decimals as strings, passthrough a row at a time ties it at 10,000 and 100,000 rows and saves 0.4 ms at 1,000. Only decimals as numbers at 10,000 rows give passthrough a clear lead (64 against 80 ms).
3. **The gap with Hasura:** by the estimate above, Provisa moves ahead at 100,000 rows (284 against 400 ms flat, 420 against 542 nested) and at 10,000 flat rows, and draws level at 10,000 nested rows. At 1,000 rows and below it stays behind, because the request path decides there.
