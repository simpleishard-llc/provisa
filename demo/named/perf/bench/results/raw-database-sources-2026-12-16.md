# Provisa against the same statements sent straight to MySQL and to PostgreSQL as the engine, 2026-12-16 (REQ-2396)

This is the second part of the raw-database comparison of 2026-12-15. Part one sent Provisa's statement straight to PostgreSQL. This part does the same for MySQL as a direct source and for PostgreSQL as Provisa's engine. Every number below comes from `raw-database-sources/2026-12-16/<target>/raw.json.xz`, which `raw_sources.py tables` turns into these tables. SQL Server and Oracle were measured the same way; their licences restrict publishing benchmark results, so their figures are not on this page.

## Which claims the numbers carry

"Close to passthrough" means the latency Provisa adds is not perceptible: less than 1 ms a request. It rests on the one-client rows of the tables.

- **MySQL as a direct source: yes at 1 and 100 rows, no at 1,000.** At the median Provisa added 0.34 to 0.39 ms at 1 row and 0.72 to 0.80 ms at 100 rows, and under 1 ms at the 95th percentile in the same 4 cases. At 1,000 rows it added 4.08 to 4.72 ms at the median and 7.29 to 7.50 ms at the 95th percentile.
- **PostgreSQL as the engine: no.** Provisa added 6.21 to 6.61 ms at the median at 1 and 100 rows, and 10.64 to 11.81 ms at 1,000 rows. Most of it is Provisa's own CPU: 6.6 to 6.9 ms a request at 1 row, against 0.21 ms in part one, where Provisa read the same PostgreSQL directly. Part one's Provisa side ran the same read as one prepared statement. Here each request opens a transaction and a cursor, fetches twice, and resets the connection afterwards. Where the extra CPU goes was not profiled.
- **Throughput and CPU, a separate finding.** Under load (16 and 64 clients), Provisa served 13% to 40% of the raw requests a second on MySQL and 3% to 10% on the engine. Every loaded Provisa row is limited by Provisa's own 4 threads.
- Both sides returned the same rows as PostgreSQL's own rows for the role in every case: the row rule and the mask hold on MySQL and on the engine. No request failed on either side.

## What was run

- Provisa at 1836e3a254 of `release/v0.1.0-alpha.518`. The VMs cloned the bench's own commits on top of it, with no change under `provisa/`, `rust/`, `pyproject.toml` or `uv.lock`: f0a975891c for MySQL and f24b9e3c73 for the engine.
- One n2-standard-32 Spot VM for each target (Intel Cascade Lake, 2.80 GHz), split as in part one: the database on 2 cores (4 threads), Provisa on 2 cores (4 threads, 4 workers, 16 GB), the clients on 3 cores (6 threads), and one core for the system. Each VM was deleted after its run; the instance and disk lists read back afterwards hold no VM or disk of either run.
- Data: the first 100,000 trips of TLC January 2024, copied from the bench PostgreSQL. MySQL 8.4 holds them as table `trips_mysql` and runs on the database cores. The bench PostgreSQL shares those cores and, during the MySQL run, serves only Provisa's control plane and the row checks. For the engine, table `trips_replica` on the bench PostgreSQL is replicated into the engine database on the same PostgreSQL, and Provisa reads the replica there.
- Provisa runs with PostgreSQL as its engine in both runs.
- The read, the sizes, the two roles and the timing are part one's. `card_analyst` has a row rule (card-paid trips, `payment_type = 1`) and a mask (the fare as null). Each step is a 2 s warm-up and a 5 s window, 3 rounds of every case, and a figure is the median of the 3 rounds.
- **Raw side.** After Provisa's workers were warm, the bench recorded what the database logged while the GraphQL request was sent 16 times, each on a new connection. Every request sent the same statements with the same values, and those run on the raw side. Nothing in them was written by hand.
  - MySQL: the general log. Provisa sent one statement with its limit written in, in the text protocol. The raw client is `source_client.py`, which sends it through pymysql, the driver Provisa reads MySQL with, one process and one connection a client, on the clients' cores.
  - The engine: PostgreSQL's statement log. Provisa sent seven statements a request in the simple protocol:

    ```sql
    BEGIN;
    DECLARE "provisa_stream" CURSOR WITHOUT HOLD FOR SELECT "trip_id", ... FROM "org_..._replicas"."bench-postgresql__public__trips_replica" AS "_provisa_source" ... ORDER BY "trip_id" ASC LIMIT 1;
    FETCH FORWARD 65536 FROM "provisa_stream";
    FETCH FORWARD 65536 FROM "provisa_stream";
    CLOSE "provisa_stream";
    COMMIT;
    CLOSE ALL; SET SESSION AUTHORIZATION DEFAULT; RESET ALL; UNLISTEN *; SELECT pg_advisory_unlock_all(); DISCARD TEMP; DISCARD SEQUENCES; SET DateStyle TO 'ISO'
    ```

    pgbench 16 sends all seven (`-M simple`), the last as one query, one connection a client.

  Every captured statement is in `raw.json.xz` under `statements`, with the pgbench script for the engine.
- **Provisa side.** The bench's compiled load generator (`loadgen.rs`) sends the GraphQL request over HTTP/1.1 keep-alive, one connection a client.
- **Same rows.** Before any timing, each side's rows for each role and size were compared with PostgreSQL's own rows for that role (`configurations.truth_sql`) over the same 100,000 trips. On the engine the raw side's answer is the rows of both fetches. All 6 checks passed on each target.

## Tables

"Difference" is Provisa less raw. At one client it is the time Provisa adds to a request. At 16 and 64 clients it also includes time requests spend waiting for each other, so it is labelled as including queueing and is not added time. The bracketed figures are 95% intervals of the difference, from each request's time; "behind" means the whole interval is on Provisa's slower side. "Provisa share" is Provisa's requests a second as a share of the raw side's. CPU is in ms per request. "Limited by" names a part that used 90% or more of its CPUs in the window.

### MySQL, role without rules

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Provisa less raw p50 ms [95%] | Raw req/s | Provisa req/s | Provisa share | Provisa less raw req/s [95%] | Errors raw / Provisa | Raw CPU ms: client, MySQL | Provisa CPU ms: client, Provisa, MySQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.17 / 0.23 | 0.52 / 0.61 | +0.34 / +0.38 (added) | +0.34 [+0.34, +0.35] behind | 5,368 | 1,647 | 31% | -3,720 [-4,110, -3,632] behind | 0 / 0 | 0.106, 0.067 | 0.015, 0.529, 0.086 | -; - |
| 1 | 16 | 0.57 / 0.78 | 3.18 / 11.05 | +2.62 / +10.26 (under load, queueing included) | +2.62 [+2.25, +2.75] behind | 29,839 | 3,903 | 13% | -25,936 [-26,093, -25,434] behind | 0 / 0 | 0.196, 0.104 | 0.019, 0.925, 0.114 | client; provisa |
| 1 | 64 | 2.09 / 3.77 | 11.63 / 27.12 | +9.54 / +23.35 (under load, queueing included) | +9.54 [+8.72, +9.96] behind | 29,267 | 4,696 | 16% | -24,570 [-24,618, -23,798] behind | 0 / 0 | 0.205, 0.111 | 0.019, 0.814, 0.108 | client; provisa |
| 100 | 1 | 0.95 / 1.05 | 1.75 / 2.05 | +0.80 / +1.00 (added) | +0.80 [+0.75, +0.81] behind | 1,027 | 534 | 52% | -493 [-500, -466] behind | 0 / 0 | 0.801, 0.158 | 0.024, 1.761, 0.168 | -; - |
| 100 | 16 | 4.65 / 8.11 | 7.97 / 50.90 | +3.33 / +42.79 (under load, queueing included) | +3.33 [+2.43, +4.17] behind | 3,681 | 1,113 | 30% | -2,568 [-2,656, -2,518] behind | 0 / 0 | 1.628, 0.172 | 0.026, 3.408, 0.179 | client; provisa |
| 100 | 64 | 12.62 / 36.38 | 50.43 / 80.78 | +37.81 / +44.39 (under load, queueing included) | +37.8 [+37.4, +40.1] behind | 3,588 | 1,249 | 35% | -2,339 [-2,385, -2,321] behind | 0 / 0 | 1.664, 0.190 | 0.031, 3.187, 0.190 | client; provisa |
| 1,000 | 1 | 7.27 / 7.40 | 11.99 / 14.90 | +4.72 / +7.50 (added) | +4.72 [+4.63, +4.86] behind | 137 | 80 | 58% | -57.2 [-58.8, -55.7] behind | 0 / 0 | 6.879, 0.686 | 0.049, 12.680, 0.837 | -; - |
| 1,000 | 16 | 40.52 / 47.10 | 112 / 186 | +71.53 / +139.31 (under load, queueing included) | +71.5 [+57.6, +83.1] behind | 416 | 147 | 35% | -269 [-273, -260] behind | 0 / 0 | 14.402, 0.698 | 0.072, 26.149, 0.818 | client; provisa |
| 1,000 | 64 | 157 / 176 | 398 / 698 | +241.15 / +522.88 (under load, queueing included) | +241 [+217, +262] behind | 412 | 150 | 36% | -261 [-266, -256] behind | 0 / 0 | 14.503, 0.731 | 0.078, 26.206, 0.815 | client; provisa |

### MySQL, role with a row rule and a mask (`card_analyst`)

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Provisa less raw p50 ms [95%] | Raw req/s | Provisa req/s | Provisa share | Provisa less raw req/s [95%] | Errors raw / Provisa | Raw CPU ms: client, MySQL | Provisa CPU ms: client, Provisa, MySQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.19 / 0.25 | 0.57 / 0.72 | +0.39 / +0.47 (added) | +0.39 [+0.34, +0.40] behind | 4,913 | 1,490 | 30% | -3,423 [-3,728, -3,194] behind | 0 / 0 | 0.103, 0.080 | 0.016, 0.568, 0.111 | -; - |
| 1 | 16 | 0.56 / 0.80 | 2.70 / 8.79 | +2.14 / +8.00 (under load, queueing included) | +2.14 [+2.10, +2.33] behind | 29,430 | 4,577 | 16% | -24,853 [-25,545, -24,813] behind | 0 / 0 | 0.196, 0.118 | 0.019, 0.844, 0.126 | client; provisa |
| 1 | 64 | 2.09 / 3.78 | 10.76 / 23.62 | +8.68 / +19.84 (under load, queueing included) | +8.68 [+8.57, +9.58] behind | 29,130 | 5,364 | 18% | -23,766 [-24,350, -23,492] behind | 0 / 0 | 0.207, 0.123 | 0.020, 0.744, 0.125 | client, mysql; provisa |
| 100 | 1 | 0.99 / 1.03 | 1.70 / 2.00 | +0.72 / +0.97 (added) | +0.72 [+0.66, +0.79] behind | 1,025 | 546 | 53% | -479 [-530, -447] behind | 0 / 0 | 0.760, 0.187 | 0.024, 1.688, 0.213 | -; - |
| 100 | 16 | 4.42 / 7.69 | 11.22 / 36.81 | +6.80 / +29.12 (under load, queueing included) | +6.80 [+3.95, +16.7] behind | 3,883 | 1,201 | 31% | -2,683 [-3,167, -2,622] behind | 0 / 0 | 1.542, 0.229 | 0.029, 3.187, 0.229 | client; provisa |
| 100 | 64 | 12.05 / 37.48 | 46.12 / 74.55 | +34.07 / +37.08 (under load, queueing included) | +34.1 [+33.8, +34.7] behind | 3,822 | 1,356 | 35% | -2,466 [-2,517, -2,440] behind | 0 / 0 | 1.566, 0.221 | 0.030, 2.943, 0.220 | client; provisa |
| 1,000 | 1 | 6.78 / 6.93 | 10.87 / 14.21 | +4.08 / +7.29 (added) | +4.08 [+4.05, +4.20] behind | 147 | 88 | 60% | -59.2 [-60.4, -58.0] behind | 0 / 0 | 6.359, 0.697 | 0.056, 11.506, 0.917 | -; - |
| 1,000 | 16 | 38.82 / 43.79 | 91.61 / 172 | +52.79 / +128.23 (under load, queueing included) | +52.8 [+38.1, +57.9] behind | 445 | 172 | 39% | -274 [-278, -269] behind | 0 / 0 | 13.449, 0.773 | 0.070, 22.756, 0.810 | client; provisa |
| 1,000 | 64 | 143 / 172 | 365 / 506 | +221.39 / +333.97 (under load, queueing included) | +221 [+212, +232] behind | 443 | 175 | 40% | -268 [-272, -264] behind | 0 / 0 | 13.551, 0.761 | 0.070, 22.791, 0.815 | client; provisa |

### PostgreSQL as the engine, role without rules

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Provisa less raw p50 ms [95%] | Raw req/s | Provisa req/s | Provisa share | Provisa less raw req/s [95%] | Errors raw / Provisa | Raw CPU ms: client, PostgreSQL | Provisa CPU ms: client, Provisa, PostgreSQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.40 / 0.59 | 6.65 / 7.81 | +6.25 / +7.22 (added) | +6.25 [+6.09, +6.31] behind | 2,268 | 147 | 6% | -2,121 [-2,159, -2,116] behind | 0 / 0 | 0.085, 0.210 | 0.082, 6.669, 0.545 | -; - |
| 1 | 16 | 1.41 / 1.82 | 35.88 / 68.24 | +34.47 / +66.42 (under load, queueing included) | +34.5 [+33.6, +35.1] behind | 11,144 | 422 | 4% | -10,722 [-10,835, -10,661] behind | 0 / 0 | 0.123, 0.329 | 0.101, 9.119, 0.503 | postgresql; provisa |
| 1 | 64 | 5.71 / 7.88 | 170 / 251 | +163.89 / +243.59 (under load, queueing included) | +164 [+156, +167] behind | 11,062 | 380 | 3% | -10,682 [-10,722, -10,593] behind | 0 / 0 | 0.138, 0.362 | 0.124, 10.041, 0.548 | postgresql; provisa |
| 100 | 1 | 0.49 / 0.69 | 7.10 / 8.20 | +6.61 / +7.52 (added) | +6.61 [+5.60, +7.25] behind | 1,906 | 140 | 7% | -1,766 [-1,787, -1,636] behind | 0 / 0 | 0.098, 0.274 | 0.080, 6.928, 0.644 | -; - |
| 100 | 16 | 1.78 / 2.42 | 40.39 / 84.99 | +38.61 / +82.57 (under load, queueing included) | +38.6 [+32.1, +50.2] behind | 8,791 | 370 | 4% | -8,421 [-8,728, -8,262] behind | 0 / 0 | 0.134, 0.441 | 0.109, 10.131, 0.592 | postgresql; provisa |
| 100 | 64 | 7.58 / 10.16 | 172 / 258 | +164.20 / +247.45 (under load, queueing included) | +164 [+162, +173] behind | 8,392 | 363 | 4% | -8,029 [-8,314, -7,752] behind | 0 / 0 | 0.151, 0.477 | 0.124, 10.529, 0.606 | postgresql; provisa |
| 1,000 | 1 | 1.24 / 1.50 | 13.05 / 14.59 | +11.81 / +13.09 (added) | +11.8 [+11.6, +12.0] behind | 784 | 76 | 10% | -708 [-742, -661] behind | 0 / 0 | 0.334, 0.973 | 0.140, 12.488, 1.664 | -; - |
| 1,000 | 16 | 6.98 / 11.91 | 76.87 / 145 | +69.89 / +133.04 (under load, queueing included) | +69.9 [+47.5, +77.3] behind | 2,203 | 196 | 9% | -2,007 [-2,047, -1,957] behind | 0 / 0 | 0.407, 1.810 | 0.195, 19.788, 1.692 | postgresql; provisa |
| 1,000 | 64 | 28.79 / 41.90 | 339 / 444 | +310.13 / +402.56 (under load, queueing included) | +310 [+301, +316] behind | 2,178 | 187 | 9% | -1,990 [-2,024, -1,887] behind | 0 / 0 | 0.411, 1.836 | 0.214, 20.544, 1.619 | postgresql; provisa |

### PostgreSQL as the engine, role with a row rule and a mask (`card_analyst`)

| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms | Provisa less raw p50 ms [95%] | Raw req/s | Provisa req/s | Provisa share | Provisa less raw req/s [95%] | Errors raw / Provisa | Raw CPU ms: client, PostgreSQL | Provisa CPU ms: client, Provisa, PostgreSQL | Limited by (raw; Provisa) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.44 / 0.64 | 6.65 / 8.03 | +6.21 / +7.39 (added) | +6.21 [+6.06, +6.88] behind | 2,169 | 146 | 7% | -2,023 [-2,056, -1,886] behind | 0 / 0 | 0.097, 0.218 | 0.097, 6.593, 0.615 | -; - |
| 1 | 16 | 1.52 / 2.04 | 42.98 / 71.79 | +41.46 / +69.75 (under load, queueing included) | +41.5 [+39.8, +51.0] behind | 10,276 | 315 | 3% | -9,961 [-10,531, -8,680] behind | 0 / 0 | 0.129, 0.356 | 0.127, 9.902, 0.587 | postgresql; provisa |
| 1 | 64 | 6.11 / 8.42 | 174 / 231 | +167.45 / +222.48 (under load, queueing included) | +167 [+162, +171] behind | 10,219 | 364 | 4% | -9,855 [-10,091, -8,857] behind | 0 / 0 | 0.141, 0.392 | 0.145, 10.267, 0.622 | postgresql; provisa |
| 100 | 1 | 0.51 / 0.67 | 7.10 / 8.32 | +6.60 / +7.65 (added) | +6.60 [+6.36, +6.81] behind | 1,838 | 139 | 8% | -1,699 [-1,819, -1,620] behind | 0 / 0 | 0.101, 0.287 | 0.086, 6.939, 0.610 | -; - |
| 100 | 16 | 1.84 / 2.52 | 40.20 / 86.62 | +38.36 / +84.10 (under load, queueing included) | +38.4 [+24.9, +47.1] behind | 8,494 | 375 | 4% | -8,119 [-8,193, -8,012] behind | 0 / 0 | 0.132, 0.457 | 0.108, 9.982, 0.630 | postgresql; provisa |
| 100 | 64 | 7.89 / 10.72 | 179 / 238 | +171.20 / +226.97 (under load, queueing included) | +171 [+154, +174] behind | 7,967 | 355 | 4% | -7,612 [-8,259, -7,577] behind | 0 / 0 | 0.147, 0.502 | 0.136, 10.716, 0.677 | postgresql; provisa |
| 1,000 | 1 | 1.17 / 1.35 | 11.81 / 13.41 | +10.64 / +12.06 (added) | +10.6 [+10.5, +10.9] behind | 835 | 84 | 10% | -752 [-756, -719] behind | 0 / 0 | 0.301, 0.915 | 0.127, 11.273, 1.545 | -; - |
| 1,000 | 16 | 7.05 / 11.84 | 62.77 / 120 | +55.73 / +107.74 (under load, queueing included) | +55.7 [+53.3, +64.5] behind | 2,215 | 230 | 10% | -1,985 [-1,997, -1,974] behind | 0 / 0 | 0.373, 1.799 | 0.159, 17.024, 1.564 | postgresql; provisa |
| 1,000 | 64 | 29.35 / 41.33 | 300 / 369 | +270.24 / +327.57 (under load, queueing included) | +270 [+249, +283] behind | 2,169 | 215 | 10% | -1,954 [-1,976, -1,925] behind | 0 / 0 | 0.372, 1.845 | 0.187, 18.092, 1.592 | postgresql; provisa |

## Reading the tables

- **MySQL at one client.** The time Provisa adds grows with the rows: 0.34 ms at 1 row, 0.80 ms at 100 and 4.72 ms at 1,000 for the role without rules. Provisa's CPU grows with it, from 0.53 to 12.68 ms a request. The raw client also spends 6.9 ms of CPU a request at 1,000 rows, reading the rows through pymysql, against pgbench's 0.28 ms on PostgreSQL in part one. Reading 1,000 rows from MySQL costs more CPU on both sides than reading them from PostgreSQL did.
- **MySQL under load.** At 16 and 64 clients the raw side is limited by its own clients: 6 threads of Python processes running pymysql. At 1 row MySQL was close to its limit as well, at 3.1 to 3.6 of its 4 threads; at 100 and 1,000 rows it used under one. So at 100 and 1,000 rows the raw requests a second are what the Python driver can send, and MySQL could serve more. The Provisa side is limited by Provisa.
- **The engine at one client.** Provisa adds 6.2 to 6.6 ms at 1 and 100 rows, and 10.6 to 11.8 ms at 1,000 rows. PostgreSQL's CPU on the Provisa side, 0.55 to 1.66 ms a request, is 1.7 to 2.8 times the raw side's for the same seven statements. That figure also counts whatever Provisa's control plane did in the window, since it lives in the same PostgreSQL; the two were not separated. At one client the raw side's pgbench and PostgreSQL together use under 1.5 ms of CPU a request at every size.
- **The engine under load.** The raw side is limited by PostgreSQL's 4 threads, at 8,000 to 11,000 requests a second for 1 and 100 rows. The Provisa side is limited by Provisa at 315 to 422.
- **The row rule and the mask.** On both targets `card_analyst`'s added time at one client is at most 0.05 ms above the role without rules', and lower at 1,000 rows.

## Differences between the two sides

- **Connections.** Each raw client holds one connection. Provisa's workers keep pooled connections to the source or the engine. The engine's statements end with a connection reset, and the raw side sends it too.
- **Protocol.** MySQL's statement has its limit written in, so both sides send text. On the engine both sides send the seven statements in the simple protocol.
- **Client work.** pymysql builds Python values for every row; the load generator only reads the bytes of Provisa's answer. pgbench parses each result into libpq's structures.
- **One machine.** Both sides ran on the same VM, data and database, one after the other for each case, so the cache was warm for both.

## Not in this run

SQL Server and Oracle were measured on 2026-12-16 with the same method; their figures stay internal. Each Provisa worker on the engine was warmed before every step. In one earlier engine run a worker accepted no new connection for over 5 s just before the restricted role's first step, and that run stopped there. The bench now reports such a stall with each worker's state and keeps waiting; the run on this page had none.

## Repeating it

At f0a975891c the stage has no `--targets` and runs all four targets; MySQL is the first.

```bash
demo/named/perf/bench/timing.sh --ref f0a975891cf92bdc1c7892bf2fb763e18eebb148 --stages raw-sources --machine n2-standard-32
demo/named/perf/bench/timing.sh --ref f24b9e3c7391cba5f1ac763e0241c670f7f11684 --stages raw-sources --targets pg-engine --machine n2-standard-32
python demo/named/perf/bench/raw_sources.py tables demo/named/perf/bench/results/raw-database-sources/2026-12-16/mysql/raw.json.xz
python demo/named/perf/bench/raw_sources.py tables demo/named/perf/bench/results/raw-database-sources/2026-12-16/pg-engine/raw.json.xz
```
