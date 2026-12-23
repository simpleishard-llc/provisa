# Competitor limits probe on an external Redis: one large GraphQL answer (2026-12-22)

The 2026-12-18 probe (`competitor-limits-2026-12-18.md`) with Provisa's cache on an external Redis server, as the maintainer asked on 2026-12-22. It ran on 2026-12-23 against `main` at f554d0785f. Same data, machine type and 16 GiB limits, with Hasura and PostGraphile as controls. Requirements REQ-2396 and REQ-2399. Internal analysis.

## Headline

| Provisa, the whole table (23,408,996 rows, 3.25 GiB) | 2026-12-18, embedded Redis | This run, external Redis |
|---|---|---|
| Peak anon memory | 4,586.7 MiB | 774.1 MiB |
| Peak anon memory per answer byte | 1.38 | 0.23 |
| Added anon memory per added answer byte, 100,000 rows to the whole table | 1.16 | 0.05 |
| First body byte | 136.1 s | 0.3 s |
| Last byte | 140.9 s | 106.7 s |
| Redis peak memory (its own container) | not separable: inside Provisa's process | 5.2 MiB |
| Redis CPU (its own container) | not separable | 1.55 s |

Provisa's memory no longer grows with the answer. From 800,000 rows to the whole table the answer grew 30 times, and peak anon memory stayed between 767 and 828 MiB.

**The external Redis is not what caused this.** Two things changed since 2026-12-18, and Redis was sent almost nothing. During the 3.25 GiB answer it received 1,582 bytes in 103 commands. The answer did not pass through it. The other change is REQ-2399's streaming of an answer the cache does not keep (897f92d7ca, landed as 2476a2478c on 2026-12-18, after that day's run). Past 1 MiB, such an answer is now sent as its cursor is read. This run therefore does not say what an external Redis alone would have saved on the 2026-12-18 code.

## The first byte

The request for this run expected the first byte still to come late, because the status is settled before the body, until REQ-2399 as amended on 2026-12-22 took effect. That code was already on `main`. The first byte came between 0.3 and 0.5 s at every size, and the status is sent before the answer is complete.

The same amendment has a cost. A failure after the first megabyte arrives as an `errors` entry in a document whose status is already 200.

An answer the cache keeps (opt-in) still lands in Redis before its body starts. This probe does not ask for the cache, so it measured nothing on that path. There, Redis memory grows with the answer and the first byte still waits [inferred from `provisa/cache/parts.py`].

## Limits

| Product | Largest served | First failing size | What bound first |
|---|---|---|---|
| Provisa | The whole table: 23,408,996 rows, 3,493,957,217 bytes (3.25 GiB) | None | Nothing. The table ran out first |
| Hasura v2.51.9-ce | 6,400,000 rows, 1,020,187,268 bytes (973 MiB) | 6,824,692 rows (est. 1.00 GiB) | PostgreSQL's 1 GB allocation limit (MaxAllocSize) |
| PostGraphile 5.2.2 | 3,200,000 rows, 493,478,048 bytes (471 MiB) | 3,524,347 rows (est. 512 MiB) | V8's maximum string length |

Both controls stopped at the same sizes and for the same reasons as on 2026-12-18.

| Control | First byte / total at largest served | First byte / total at failure | Peak memory at failure: product / PostgreSQL / harness / host | Added anon memory per added answer byte |
|---|---|---|---|---|
| Hasura | 17.0 s / 17.9 s | 14.6 s / 14.6 s (GraphQL error, HTTP 200) | 1,110.7 / 8,196.2 / 819.2 / 8,015.8 MiB | 2.02 |
| PostGraphile | 28.4 s / 28.9 s | 30.6 s / 30.6 s (HTTP 500) | 8,588.6 / 7,175.6 / 819.3 / 14,820.3 MiB | 12.38 |

Do not read the shorter total times as a product gain. The controls were also faster on this VM: at the same sizes Hasura took 17.9 s against 22.2 s, and PostGraphile 28.9 s against 38.0 s. The first-byte and memory changes are far larger than that difference.

## Provisa, every step

| Rows | Bytes | Peak memory (anon) | Peak anon per answer byte | First byte | Total |
|---|---|---|---|---|---|
| 100,000 | 14,633,293 | 679.1 MiB (612.3 MiB) | 43.87 | 0.4 s | 0.5 s |
| 200,000 | 29,383,285 | 734.4 MiB (667.3 MiB) | 23.81 | 0.3 s | 1.2 s |
| 400,000 | 58,873,719 | 788.3 MiB (721.8 MiB) | 12.86 | 0.5 s | 2.3 s |
| 800,000 | 117,838,873 | 857.5 MiB (791.0 MiB) | 7.04 | 0.3 s | 4.6 s |
| 1,600,000 | 236,385,450 | 866.0 MiB (799.0 MiB) | 3.54 | 0.3 s | 7.2 s |
| 3,200,000 | 474,278,136 | 873.7 MiB (806.8 MiB) | 1.78 | 0.3 s | 14.3 s |
| 3,668,832 | 543,870,179 | 865.0 MiB (797.8 MiB) | 1.54 | 0.3 s | 16.5 s |
| 6,400,000 | 949,787,370 | 877.4 MiB (810.2 MiB) | 0.89 | 0.3 s | 28.5 s |
| 7,337,664 | 1,088,985,327 | 886.5 MiB (819.4 MiB) | 0.79 | 0.3 s | 32.9 s |
| 12,800,000 | 1,904,305,992 | 894.9 MiB (827.5 MiB) | 0.46 | 0.3 s | 58.0 s |
| 14,675,328 | 2,185,394,673 | 834.1 MiB (766.8 MiB) | 0.37 | 0.3 s | 66.4 s |
| 16,509,744 | 2,459,956,758 | 834.4 MiB (767.1 MiB) | 0.33 | 0.3 s | 75.2 s |
| 23,408,996 | 3,493,957,217 | 841.7 MiB (774.1 MiB) | 0.23 | 0.3 s | 106.7 s |

"Peak memory" is the highest `memory.current` of Provisa's cgroup during the request, and "anon" the highest anonymous memory from `memory.stat`, both read every 0.5 s. Peak anon per answer byte divides by the whole answer, so the server's fixed memory dominates it at small sizes. The added-memory figure in the headline leaves the fixed part out.

## Redis, every step

| Rows | Answer bytes | Redis peak memory (anon) | Redis CPU | Bytes sent to Redis | Commands |
|---|---|---|---|---|---|
| 100,000 | 14,633,293 | 4.3 MiB (2.9 MiB) | 0.02 s | 627 | 11 |
| 200,000 | 29,383,285 | 5.5 MiB (4.1 MiB) | 0.01 s | 210 | 5 |
| 400,000 | 58,873,719 | 4.3 MiB (2.9 MiB) | 0.03 s | 224 | 6 |
| 800,000 | 117,838,873 | 4.3 MiB (2.9 MiB) | 0.06 s | 252 | 8 |
| 1,600,000 | 236,385,450 | 4.5 MiB (2.9 MiB) | 0.09 s | 280 | 10 |
| 3,200,000 | 474,278,136 | 3.9 MiB (2.9 MiB) | 0.21 s | 392 | 18 |
| 3,668,832 | 543,870,179 | 3.8 MiB (2.9 MiB) | 0.24 s | 406 | 19 |
| 6,400,000 | 949,787,370 | 4.8 MiB (4.0 MiB) | 0.41 s | 574 | 31 |
| 7,337,664 | 1,088,985,327 | 5.2 MiB (4.2 MiB) | 0.47 s | 616 | 34 |
| 12,800,000 | 1,904,305,992 | 4.1 MiB (2.9 MiB) | 0.85 s | 952 | 58 |
| 14,675,328 | 2,185,394,673 | 5.2 MiB (4.2 MiB) | 0.95 s | 1,050 | 65 |
| 16,509,744 | 2,459,956,758 | 4.2 MiB (2.9 MiB) | 1.09 s | 1,162 | 73 |
| 23,408,996 | 3,493,957,217 | 5.2 MiB (4.2 MiB) | 1.55 s | 1,582 | 103 |

Memory and CPU are the container's cgroup, so they include its health check, a `redis-cli ping` every 2 s. Commands follow the length of the request, about one a second [inferred: the health check and the probe's own reads account for some of them]. Bytes and commands come from Redis's `INFO`, read before and after each request.

## Setup

| | |
|---|---|
| Host | GCP Spot `n2-highmem-8` (4 physical cores, 8 vCPU, Intel Cascade Lake, 62.8 GiB RAM, no swap, 200 GB pd-ssd), Ubuntu 24.04, kernel 7.0.0-1022-gcp, cgroup v2 |
| Redis | `redis:7.4-alpine` in its own container, no persistence, no `maxmemory`. One whole physical core to itself among the parts of the stack (vCPU 3 and 7). Memory limit 8 GiB, no swap. Outside Provisa's cgroup |
| Everything else | Provisa, Hasura, PostGraphile, PostgreSQL and the harness share the other three cores (vCPU 0, 1, 2, 4, 5, 6). Placement was read back from the running stack (`facts.json`) |
| Data | TLC yellow-cab trips 2024-01 to 2024-07: 23,408,996 rows in `taxi_trips`, 265 zones |
| Query | The first N trips by `trip_id`, 8 columns (`competitor_volume.flat_form`), in each product's own syntax |
| Memory limit | 16 GiB for each product, no swap |
| PostgreSQL | 16.16, no memory limit, `shared_buffers` 2GB, `work_mem` 4MB, `statement_timeout` 0, `temp_file_limit` -1 |
| Provisa | DuckDB engine, direct path to the bench PostgreSQL, `PROVISA_REDIS_EMBEDDED=0`, `PROVISA_REQUEST_TIMEOUT` and `PROVISA_ENGINE_QUERY_TIMEOUT` 3600 |
| Run | VM `provisa-bench-limits-20261223-062312`, commit d28e20052a (`main` f554d0785f plus the harness changes below; no change under `provisa/`). 2026-12-23, 06:24 to 06:51 US Eastern. The VM was deleted at the end of the run, and the instance and disk lists read afterwards no longer held it |

Differences from the 2026-12-18 run, besides Redis and the product's code:

- The products and PostgreSQL have 6 vCPUs, where they had 8. PostGraphile starts one process a CPU, so it ran 6 instead of 8.
- Hasura is the Community Edition image, `v2.51.9-ce`.
- The first byte is timed when it arrives. Before, the harness timed the first full MiB. That does not explain the late first byte of 2026-12-18, when the response headers also came at 136.0 s.

Raw files, including the smoke run's `smoke-probe.json`, are in `competitor-limits/2026-12-22/run1/`. This prints every step of every product:

```bash
PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/competitor_limits.py \
    tables demo/named/perf/bench/results/competitor-limits/2026-12-22/run1/probe.json
```

## Reproducing

```bash
demo/named/perf/bench/limits.sh --ref <pushed sha> --product provisa --product hasura \
    --product postgraphile --to-table provisa --redis-mem-limit 8g
```
