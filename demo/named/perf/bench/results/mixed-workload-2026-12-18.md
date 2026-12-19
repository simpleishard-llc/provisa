# A 1-row read beside an analytic load, per product, TPC-H at scale factor 1, 2026-12-18 (REQ-2396 claim 3)

These results are internal analysis and stay unpublished until the maintainer says otherwise (REQ-2396).

Claim 3 asks whether a single-source query sent straight to its source keeps database speed while analytic queries run. This run times a 1-row read at 1, 16 and 64 clients, quiet and beside a fixed analytic load, through four products on the same data, sources and VM. Every number below comes from `mixed-workload/2026-12-18/mixed-workload-sf1.json.xz`; `mixed_analytic.py tables` prints the tables from it.

## The answer

- **Beside the load, Provisa's direct read does not slow down; Trino's reads do.** At 1 client Provisa direct answers in 2.33 ms at the median quiet and 2.33 ms beside the load (a tie, interval -0.03 to +0.04 ms). At 16 and 64 clients the load adds 1.6 and 6.7 ms to medians of 43 and 180 ms (4%). Plain Trino's single-source read slows by 4.4 ms at 1 client (25.4 to 29.8 ms, 17%), 20 ms at 16 (36%) and 43 ms at 64 (21%); its cross-source read by 13, 55 and 185 ms (27%, 43%, 28%). Every Trino difference is "behind" with its interval clear of zero.
- **Provisa's direct read is not at database speed.** Quiet at 1 client it takes 2.33 ms where PostgreSQL itself takes 0.13 ms: +2.2 ms, all of it Provisa's own CPU (2.3 ms a request). Provisa's 2 cores are full by 16 clients (3.7 ms of CPU a request), so its median is 43 ms at 16 clients and 180 ms at 64, close to plain Trino's 57 and 203 ms. The claim of under 1 ms added does not hold on this commit. The job `direct-path-cpu` is on that cost; this run should be repeated once it lands.
- **PostgreSQL with postgres_fdw is the fastest of the federating products here.** Its single-source read takes 0.47 ms quiet and 0.57 ms beside the load at 1 client, 1.13 and 1.20 ms at 16, 3.55 and 3.73 ms at 64. Its cross-source read takes 2.85 ms at 1 client and 13.6 ms at 64, against Trino's 47 and 669 ms and Provisa federated's 56 and 665 ms.
- **Provisa federated tracks plain Trino.** Its cross-source read takes 55.6 ms quiet at 1 client (Trino: 47.4) and 665 ms at 64 (Trino: 669). Beside the load it slows by 9 to 209 ms, but its intervals hold zero, so the run cannot tell its slowdown from none.
- **The small reads cost the load too.** The analytic stream answered 1.07 queries a second alone through Trino and through Provisa, and 0.83 through postgres_fdw. Beside 64 clients of the cross-source read it fell to 0.41 (Trino), 0.55 (Provisa federated) and 0.35 (postgres_fdw). Beside Provisa direct it stayed at 0.97 to 1.01: the direct read runs on the source and on Provisa's own cores, so it takes no engine time.
- Nothing here holds for another load, a heavier one, other sources or a larger Provisa. The load used 7.1 to 7.4 of Trino's 10 CPUs and 4.5 of the PostgreSQL engine's.

## How it ran

`mixed_analytic.py` on `engine_bench.py`'s stack, one Spot n2-standard-32 VM (Intel Cascade Lake, 16 physical cores), sent by `timing.sh --stages mixed --scale 1` at commit 9f265e081d. The VM was deleted at the end of the run, and the instance and disk lists read back held none of it.

- **Data.** TPC-H at scale factor 1 from DuckDB's dbgen, split across two live PostgreSQL databases: sales (customer, orders, nation, region) and supply (lineitem, part, partsupp, supplier). No table replicated or materialized.
- **Cores.** Whole physical cores: system 1, sales 2, supply 3, the engine 5 (Trino with Zaychik, or the PostgreSQL engine, one at a time), Provisa 2, the clients 3. What a group does not use is frozen (cgroup freezer).
- **The reads.** S1, one order by its key from sales (`select o_orderkey, o_custkey, o_orderstatus, o_totalprice, o_orderdate from orders where o_orderkey = 7`). X1, one line of that order with its date, a join of sales and supply (`... from orders, lineitem where o_orderkey = l_orderkey and o_orderkey = 7 and l_linenumber = 1`). Each answers one row.
- **The products.** Provisa on Trino over pgwire: S1 is routed DIRECT to sales and X1 to the ENGINE, both read back from `POST /data/explain` before timing. PostgreSQL itself, S1 straight to sales, is the floor, timed in Provisa's group beside the same load. Plain Trino over its HTTP protocol, on the catalogs Provisa made. Plain PostgreSQL with postgres_fdw: the PostgreSQL engine, sent SQL straight against the foreign tables Provisa attached (`fdw_tpch_sales`, `fdw_tpch_supply`, fetch size 10,000).
- **The load.** 4 clients, each looping over Q3, Q5, Q10 and Q12 (TPC-H joins of both sources) in its own order, sent through the product under test: through Provisa for Provisa's group, through Trino for Trino's, through the PostgreSQL engine for postgres_fdw's. Each load query was checked once on each product against DuckDB's answer before timing; all four matched everywhere.
- **The steps.** 3 rounds, groups in a rotated order. For each group: a 10 s idle window; each read at 1, 16 and 64 clients quiet (2 s untimed, 8 s timed, each client a process with one connection sending its next request when its answer is in); then the load starts, runs 20 s untimed and 30 s alone, and every step plays again beside it. A figure is the median over the rounds; loaded less quiet carries a 95% bootstrap interval over the rounds and requests (margin.py).
- **CPU a request.** The CPU of the engine, Provisa and both sources from their cgroups over the step, less what each used over as long in a baseline window, by the requests sent. Quiet, the baseline is the idle window: Trino's JVM used 0.7 to 1.0 CPU with no query, which is why the engine's share for Provisa direct and the floor comes out slightly below zero. Beside the load, the baseline is the load-alone window; the load's own rate varies from window to window, so those figures are rougher than the quiet ones.
- Request times in the committed file are rounded to the microsecond, which moves two interval ends by 0.01 ms against the raw run.

## The tables

Scale factor 1; 3 rounds; each step 2 s untimed then 8 s timed; analytic load 4 clients over Q3, Q5, Q10, Q12. Host: Intel(R) Xeon(R) CPU @ 2.80GHz.

### The small read, quiet and beside the analytic load

Medians over rounds, ms. Loaded less quiet is the difference of p50 with its 95% interval; behind means the load slowed the read. CPU a request is every part's CPU (engine, Provisa, both sources) over a baseline, by the requests sent: quiet, the step's CPU less what each part used idle over as long; beside the load, less what it used under the load alone.

| Product | Read | Clients | Quiet p50 | Quiet p95 | Loaded p50 | Loaded p95 | Loaded less quiet p50 [95%] | CPU ms a request, quiet | CPU ms a request, loaded | Errors |
|---|---|---|---|---|---|---|---|---|---|---|
| PostgreSQL itself (floor) | S1 | 1 | 0.13 | 0.17 | 0.15 | 0.21 | +0.02 [+0.01, +0.03] behind | 0.04 | 0.06 | 0 |
| PostgreSQL itself (floor) | S1 | 16 | 0.34 | 0.52 | 0.34 | 0.58 | +0.00 [+0.00, +0.01] behind | 0.09 | 0.06 | 0 |
| PostgreSQL itself (floor) | S1 | 64 | 1.37 | 2.24 | 1.40 | 2.07 | +0.03 [+0.01, +0.06] behind | 0.09 | 0.03 | 0 |
| Provisa direct | S1 | 1 | 2.33 | 3.51 | 2.33 | 3.63 | +0.00 [-0.03, +0.04] tie | 2.06 | 2.56 | 0 |
| Provisa direct | S1 | 16 | 43.43 | 73.80 | 45.01 | 79.94 | +1.58 [+0.42, +2.18] behind | 3.48 | 4.62 | 0 |
| Provisa direct | S1 | 64 | 180 | 304 | 186 | 299 | +6.73 [+5.10, +12.35] behind | 4.89 | 3.78 | 0 |
| Provisa federated (Trino) | X1 | 1 | 55.62 | 62.07 | 64.79 | 98.89 | +9.17 [-13.79, +15.76] undecided | 105 | 98.80 | 0 |
| Provisa federated (Trino) | X1 | 16 | 141 | 230 | 196 | 292 | +55.08 [-38.93, +72.44] undecided | 114 | 84.89 | 0 |
| Provisa federated (Trino) | X1 | 64 | 665 | 900 | 873 | 1,104 | +209 [-77.34, +240] undecided | 137 | 95.86 | 0 |
| Trino | S1 | 1 | 25.43 | 29.50 | 29.78 | 44.55 | +4.35 [+2.71, +5.06] behind | 37.69 | 51.66 | 0 |
| Trino | S1 | 16 | 57.06 | 72.65 | 77.39 | 116 | +20.34 [+13.27, +23.04] behind | 40.62 | 30.86 | 0 |
| Trino | S1 | 64 | 203 | 368 | 245 | 430 | +42.56 [+33.99, +67.01] behind | 42.70 | 28.95 | 0 |
| Trino | X1 | 1 | 47.36 | 54.05 | 60.09 | 94.52 | +12.72 [+11.43, +17.57] behind | 90.57 | 107 | 0 |
| Trino | X1 | 16 | 129 | 186 | 184 | 261 | +55.32 [+36.22, +70.30] behind | 96.93 | 72.44 | 0 |
| Trino | X1 | 64 | 669 | 869 | 854 | 1,012 | +185 [+125, +237] behind | 124 | 83.77 | 0 |
| PostgreSQL with postgres_fdw | S1 | 1 | 0.47 | 0.64 | 0.57 | 0.76 | +0.10 [+0.07, +0.15] behind | 0.30 | 0.37 | 0 |
| PostgreSQL with postgres_fdw | S1 | 16 | 1.13 | 1.38 | 1.20 | 1.55 | +0.08 [+0.06, +0.08] behind | 0.50 | 0.50 | 0 |
| PostgreSQL with postgres_fdw | S1 | 64 | 3.55 | 5.17 | 3.73 | 6.05 | +0.18 [+0.12, +0.27] behind | 0.52 | 0.46 | 0 |
| PostgreSQL with postgres_fdw | X1 | 1 | 2.85 | 3.22 | 3.25 | 3.93 | +0.40 [-0.07, +0.54] undecided | 2.36 | 2.64 | 0 |
| PostgreSQL with postgres_fdw | X1 | 16 | 4.85 | 7.02 | 6.13 | 9.45 | +1.29 [+1.17, +1.41] behind | 3.26 | 3.24 | 0 |
| PostgreSQL with postgres_fdw | X1 | 64 | 13.60 | 42.15 | 19.55 | 37.26 | +5.95 [+3.69, +6.29] behind | 3.63 | 2.75 | 0 |

### CPU a request by part, quiet, over idle (ms)

| Product | Read | Clients | Engine | Provisa | sales | supply | Clients' cores busy |
|---|---|---|---|---|---|---|---|
| PostgreSQL itself (floor) | S1 | 1 | -0.01 | -0.00 | 0.06 | 0.00 | 6% |
| PostgreSQL itself (floor) | S1 | 16 | -0.00 | 0.00 | 0.09 | 0.00 | 53% |
| PostgreSQL itself (floor) | S1 | 64 | -0.00 | 0.00 | 0.09 | 0.00 | 47% |
| Provisa direct | S1 | 1 | -0.37 | 2.33 | 0.07 | -0.00 | 1% |
| Provisa direct | S1 | 16 | -0.37 | 3.72 | 0.09 | 0.01 | 2% |
| Provisa direct | S1 | 64 | -0.58 | 5.48 | 0.10 | -0.01 | 4% |
| Provisa federated (Trino) | X1 | 1 | 72.03 | 12.50 | 10.16 | 10.19 | 1% |
| Provisa federated (Trino) | X1 | 16 | 78.96 | 10.79 | 13.28 | 10.89 | 3% |
| Provisa federated (Trino) | X1 | 64 | 84.70 | 12.24 | 20.51 | 17.30 | 5% |
| Trino | S1 | 1 | 28.02 | 0.00 | 9.57 | 0.10 | 4% |
| Trino | S1 | 16 | 28.43 | 0.00 | 12.20 | -0.01 | 30% |
| Trino | S1 | 64 | 29.50 | 0.00 | 13.16 | 0.02 | 42% |
| Trino | X1 | 1 | 71.17 | 0.00 | 9.86 | 9.86 | 3% |
| Trino | X1 | 16 | 71.26 | 0.00 | 14.53 | 11.14 | 19% |
| Trino | X1 | 64 | 87.52 | 0.00 | 20.73 | 17.64 | 31% |
| PostgreSQL with postgres_fdw | S1 | 1 | 0.16 | 0.00 | 0.15 | -0.00 | 4% |
| PostgreSQL with postgres_fdw | S1 | 16 | 0.27 | 0.00 | 0.23 | 0.00 | 30% |
| PostgreSQL with postgres_fdw | S1 | 64 | 0.29 | 0.00 | 0.23 | -0.00 | 36% |
| PostgreSQL with postgres_fdw | X1 | 1 | 1.85 | 0.00 | 0.25 | 0.27 | 1% |
| PostgreSQL with postgres_fdw | X1 | 16 | 2.73 | 0.00 | 0.25 | 0.27 | 11% |
| PostgreSQL with postgres_fdw | X1 | 64 | 3.00 | 0.00 | 0.30 | 0.32 | 15% |

### The analytic load

Analytic queries answered a second (medians over rounds): alone, and beside each arm's loaded steps.

| Group | Alone, a second | Median query s alone | Load CPU s a second | Beside (arm, read, clients: a second) | Errors |
|---|---|---|---|---|---|
| provisa | 1.067 | 3.66 | 7.05 | source S1 x1: 0.813; source S1 x16: 0.671; source S1 x64: 0.552; provisa_direct S1 x1: 0.994; provisa_direct S1 x16: 1.013; provisa_direct S1 x64: 0.974; provisa_federated X1 x1: 1.083; provisa_federated X1 x16: 0.670; provisa_federated X1 x64: 0.545 | 0 |
| trino | 1.067 | 3.71 | 7.39 | trino S1 x1: 0.812; trino S1 x16: 0.674; trino S1 x64: 0.554; trino X1 x1: 0.991; trino X1 x16: 0.501; trino X1 x64: 0.414 | 0 |
| pg_fdw | 0.833 | 5.01 | 4.45 | pg_fdw S1 x1: 0.723; pg_fdw S1 x16: 0.674; pg_fdw S1 x64: 0.625; pg_fdw X1 x1: 0.813; pg_fdw X1 x16: 0.591; pg_fdw X1 x64: 0.349 | 0 |

### Routes and answers

- Provisa direct: Provisa routed it DIRECT
- Provisa federated (Trino): Provisa routed it ENGINE
