# The load Provisa's direct path holds "under 1 ms added" to: a point lookup at fixed arrival rates, TPC-H at scale factor 1, 2026-12-19 (REQ-2396, REQ-2404)

The 2026-12-19 kept-plan run (`routing-direct-2026-12-19.md`) measured Provisa's added time with closed-loop clients, one and eight of them. This run asks how much load the claim holds to. It sends S1, one order read by its key from the sales database, at fixed arrival rates of 50 to 600 requests a second for each Provisa core. Each rate runs for a 10-second timed window after 3 seconds of warm-up, over 3 rounds. Provisa was pinned to 2 cores in one run and 4 in the other, with one uvicorn worker for each CPU. Every number below comes from `direct-load-sweep/2026-12-19/load-sweep-2c.json.xz` and `load-sweep-4c.json.xz`, which `load_sweep.py tables` turns into these tables.

## The rate the claim holds to

The claim holds at a rate when Provisa adds under 1 ms to the source's p50 and under 2 ms to its p95, at that rate and at every lower one.

| Provisa cores | Highest rate a core, on the medians | Highest rate a core, whole 95% interval under | First rate that breaks it |
|---|---|---|---|
| 4 (8 CPUs, 8 workers) | 400 (1,600 requests a second in all) | 300 (1,200 a second) | 500 a core, by the p95: +2.26 ms [+2.02, +2.46] |
| 2 (4 CPUs, 4 workers) | none | none | 50 a core, by the p50: +1.07 ms [+0.84, +1.18] |

On 4 cores the added p50 stayed between 0.79 and 0.98 ms from 50 to 500 requests a second a core. The p95 broke first, at 500. At 600 a core both broke, with +1.14 ms at the p50 and +2.96 ms at the p95.

On 2 cores the cumulative reading holds at no rate, because the lowest rate broke it. Read one rate at a time, both limits held at 100, 300, 400 and 500 a core. They broke at 50 and 200 by the p50, and at 600 by both (+1.06 ms and +2.44 ms). The p50 intervals at 50 (+0.84 to +1.18) and at 200 (+0.81 to +1.25) both contain 1 ms, so neither rate is clearly past the limit.

No request failed in either run. Provisa's EXPLAIN named the direct route to sales, Trino ran no statement for it, and both arms returned the same answer.

### Provisa on 2 cores (4 CPUs, 4 workers), S1

| Rate a core | Offered req/s | Connections | Achieved req/s, source / Provisa | Source p50 / p95 ms | Provisa p50 / p95 ms | Added p50 ms [95%] | Added p95 ms [95%] | Provisa CPU ms a request | Provisa utilisation | Most a request was sent late, ms | Errors |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 50 | 100 | 4 | 100 / 100 | 0.55 / 0.70 | 1.62 / 1.93 | +1.07 [+0.84, +1.18] behind | +1.23 [+1.07, +1.77] behind | 2.92 | 7% | 2.81 | 0 |
| 100 | 200 | 4 | 200 / 200 | 0.43 / 0.51 | 1.32 / 1.79 | +0.88 [+0.84, +1.01] behind | +1.27 [+1.15, +1.38] behind | 2.07 | 10% | 22.27 | 0 |
| 200 | 400 | 4 | 400 / 400 | 0.38 / 0.46 | 1.56 / 2.43 | +1.17 [+0.81, +1.25] behind | +1.97 [+1.30, +2.02] behind | 1.87 | 19% | 54.84 | 0 |
| 300 | 600 | 6 | 600 / 600 | 0.39 / 0.47 | 1.28 / 1.99 | +0.89 [+0.78, +0.97] behind | +1.52 [+1.33, +2.48] behind | 1.43 | 22% | 98.06 | 0 |
| 400 | 800 | 8 | 800 / 800 | 0.37 / 0.45 | 1.14 / 2.11 | +0.76 [+0.72, +0.82] behind | +1.66 [+1.29, +2.19] behind | 1.28 | 26% | 88.59 | 0 |
| 500 | 1000 | 10 | 1,000 / 1,000 | 0.39 / 0.46 | 1.13 / 2.42 | +0.74 [+0.70, +1.50] behind | +1.96 [+1.79, +20.2] behind | 1.24 | 31% | 153.69 | 0 |
| 600 | 1200 | 12 | 1,200 / 1,200 | 0.39 / 0.50 | 1.45 / 2.94 | +1.06 [+0.84, +1.08] behind | +2.44 [+2.14, +4.05] behind | 1.37 | 41% | 152.69 | 0 |

Added p50 under 1 ms and added p95 under 2 ms, highest rate a core: none (broken at 50 by the p50); with the whole 95% interval under: none (broken at 50 by the p50).

### Provisa on 4 cores (8 CPUs, 8 workers), S1

| Rate a core | Offered req/s | Connections | Achieved req/s, source / Provisa | Source p50 / p95 ms | Provisa p50 / p95 ms | Added p50 ms [95%] | Added p95 ms [95%] | Provisa CPU ms a request | Provisa utilisation | Most a request was sent late, ms | Errors |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 50 | 200 | 8 | 200 / 200 | 0.40 / 0.48 | 1.29 / 1.80 | +0.88 [+0.86, +0.95] behind | +1.33 [+1.21, +1.35] behind | 2.59 | 6% | 17.22 | 0 |
| 100 | 400 | 8 | 400 / 400 | 0.37 / 0.43 | 1.18 / 1.57 | +0.81 [+0.79, +0.82] behind | +1.13 [+1.11, +1.15] behind | 1.95 | 10% | 35.70 | 0 |
| 200 | 800 | 8 | 800 / 800 | 0.34 / 0.39 | 1.12 / 1.63 | +0.79 [+0.76, +0.81] behind | +1.25 [+1.10, +1.27] behind | 1.45 | 14% | 92.75 | 0 |
| 300 | 1200 | 12 | 1,200 / 1,200 | 0.33 / 0.39 | 1.16 / 1.78 | +0.83 [+0.81, +0.86] behind | +1.39 [+1.30, +1.70] behind | 1.38 | 21% | 84.42 | 0 |
| 400 | 1600 | 16 | 1,600 / 1,600 | 0.33 / 0.39 | 1.31 / 2.38 | +0.98 [+0.87, +1.08] behind | +1.99 [+1.53, +2.59] behind | 1.39 | 28% | 131.22 | 0 |
| 500 | 2000 | 20 | 2,000 / 2,000 | 0.31 / 0.38 | 1.30 / 2.64 | +0.98 [+0.94, +1.02] behind | +2.26 [+2.02, +2.46] behind | 1.30 | 32% | 167.57 | 0 |
| 600 | 2400 | 24 | 2,400 / 2,400 | 0.31 / 0.36 | 1.45 / 3.33 | +1.14 [+1.04, +1.73] behind | +2.96 [+2.39, +632] behind | 1.37 | 41% | 753.28 | 0 |

Added p50 under 1 ms and added p95 under 2 ms, highest rate a core: 400 (broken at 500 by the p95); with the whole 95% interval under: 300 (broken at 400 by the p50).

Each figure is the median over the 3 rounds. Each added time carries its 95% interval and verdict from `margin.py`; "behind" means Provisa is slower than the source by an amount the interval excludes from zero. A request is timed from the moment it was due, so a request that waited behind a slow answer counts the wait.

## Reading the tables

Utilisation is Provisa's CPU over its CPUs. A core here is a physical core with its two hyperthreads, so 2 cores are 4 CPUs and 4 cores are 8.

At the top rate Provisa used 41% of its CPUs on both core counts. The claim broke on the tail well before Provisa ran out of CPU. On the Provisa arm the latest a request was sent after it was due reached 150 ms on 2 cores and 753 ms on 4 cores at 600 a core. On the source arm it stayed under 4 ms. Some Provisa answers therefore took tens to hundreds of milliseconds, and the requests queued behind them on the same connection count that wait. This explains the wide p95 intervals at 500 a core on 2 cores (+1.79 to +20.2 ms) and at 600 a core on 4 cores (+2.39 to +632 ms). What stalls those answers was not measured.

Provisa's CPU a request was 1.24 to 1.43 ms from 300 a core up. At the low rates it was higher (2.92 ms at 50 a core on 2 cores), likely because the CPU the idle workers use is spread over fewer requests. Read the per-request cost from the higher rates.

The harness did not limit the source arm. Its p50 stayed between 0.31 and 0.43 ms from 100 a core up, and the client processes used under 0.4 of a CPU at the top rate, out of the harness's 6.

The source's p50 here (0.31 to 0.55 ms) is above the 0.12 ms of the closed-loop run. An open-loop client sleeps until each request is due, and the wake-up is part of every request's time on both arms. The two runs used different VMs, client models and worker counts, and their numbers are not compared.

## What was run

The run used commit `ae1c3891f5`, which holds the pgwire kept-plan serving change. It ran on one n2-standard-32 Spot VM (Intel Cascade Lake, 2.80 GHz, 16 physical cores, 128 GB) in us-east1-b, labelled `purpose=bench` and deleted at the end of the run. The instance and disk lists read back afterward did not contain it.

| Part | Cores | Memory |
|---|---|---|
| sales (PostgreSQL) | 2 | 8 GB |
| supply (PostgreSQL) | 1 | 8 GB |
| Trino | 2 | 20 GB |
| Provisa | 2 or 4 | 16 GB |
| harness | 3 | - |

Provisa ran on the Trino engine with one uvicorn worker for each of its CPUs, each on its own SO_REUSEPORT pgwire socket. Both arms spoke pgwire through psycopg. At offered rate R over C connections, each connection is its own process and sends every C / R seconds, with their starts spread evenly. C is at least the worker count and at least R / 100. In each round the rates run in ascending order, and the order of the two arms rotates by round and rate.

To reproduce, run on a Linux host with Docker:

```bash
PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/load_sweep.py run \
  --out ~/out/load-2c --scale 1 --provisa-cores 2 --sales-cores 2 --supply-cores 1 \
  --engine-cores 2 --harness-cores 3 --engine-mem 20g --source-mem 8g --provisa-mem 16g
.venv/bin/python demo/named/perf/bench/load_sweep.py tables \
  demo/named/perf/bench/results/direct-load-sweep/2026-12-19/load-sweep-2c.json.xz \
  demo/named/perf/bench/results/direct-load-sweep/2026-12-19/load-sweep-4c.json.xz
```
