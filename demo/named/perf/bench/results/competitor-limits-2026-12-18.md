# Competitor limits probe rerun: one large GraphQL answer (2026-12-18)

The 2026-12-10 probe (`competitor-limits-2026-12-10.md`) rerun on current `main`, after GraphQL root lists began streaming from the cursor (REQ-2399). Same probe, same VM shape, same data, same 16 GiB limits, Hasura and PostGraphile as controls. This time Provisa's steps go on past 2 GiB, doubling, to the whole table. Requirements REQ-2396 and REQ-2399. Internal analysis.

## Headline

| Product | Largest served | First failing size | What bound first |
|---|---|---|---|
| Provisa | The whole table: 23,408,996 rows, 3,493,957,119 bytes (3.25 GiB) | None | Nothing. The table ran out first. Provisa peaked at 4,664 MiB of its 16 GiB |
| Hasura v2.51.9 | 6,400,000 rows, 1,020,187,268 bytes (973 MiB) | 6,824,692 rows (est. 1.00 GiB) | PostgreSQL's 1 GB allocation limit (MaxAllocSize), as on 2026-12-10 |
| PostGraphile 5.2.2 | 3,200,000 rows, 493,478,048 bytes (471 MiB) | 3,524,347 rows (est. 512 MiB) | V8's maximum string length, as on 2026-12-10 |

On 2026-12-10 Provisa stopped at 12,800,000 rows (1.85 GiB) and the kernel killed it at its 16 GiB limit on the next step. Now it serves all 23.4 M rows with 11.7 GiB of its limit unused.

Provisa's memory per answer byte fell from 8.3 to 1.4:

| | 2026-12-10 | 2026-12-18 |
|---|---|---|
| Peak anon memory at 12,800,000 rows | 15,621 MiB | 2,704 MiB |
| Peak anon memory per answer byte at 12,800,000 rows | 8.27 | 1.49 |
| Peak anon memory per answer byte at the largest answer served | 8.27 (1.85 GiB answer) | 1.38 (3.25 GiB answer) |
| Added anon memory per added answer byte, 100,000 rows to the largest served | 8.3 | 1.16 |

Memory still grows with the answer, by about 1.16 bytes of anonymous memory for each added answer byte. At that rate the 16 GiB limit would be reached near a 14 GB answer, about 97 M rows of this form [inferred: a straight-line estimate]. The answer is no longer held whole as JSON, but it is not yet flat.

The first byte still arrives close to the last. For the whole table, the headers and the first body byte came at 136.1 s and the last byte at 140.9 s. At every size, Provisa sent the first byte after at least 96% of the total time had passed. The client receives nothing while the cursor is read; the body follows at the end. Throughput rose slightly, to 24.8 MB/s of answer for the whole table against 22.9 MB/s at 12.8 M rows on 2026-12-10.

## What changed since 2026-12-10

GraphQL lists now stream from the cursor (REQ-2399). `feat/graphql-cursor-stream` was merged by 3f05eeec0a on 2026-12-11, with the JSON field writer.

Then ab2f5360e1 (2026-12-16, "an answer the cache does not keep is held in the process, not landed") changed where an answer waits. A GraphQL answer's lists are held in the process while they fit in one batch (1 MiB, `HELD_ANSWER_BYTES` in `provisa/cache/parts.py`). Past that, each list is written to Redis before the body starts, so the status and errors are known before the first byte. The bench server runs embedded Redis (`local_proof.py`), and embedded Redis is the in-process fakeredis server of `provisa/core/redis_factory.py` [tool-verified]. So the answer's parts sit in Provisa's own memory, charged to its cgroup. That would explain both the 1.16 bytes per answer byte and the late first byte [inferred: not traced in the process].

Two smaller Provisa changes showed up in the numbers. Its answer is 6 bytes a row shorter, 146.33 bytes against 152.33 at 100,000 rows; the cause was not examined. Its memory at the first step is higher, 735 MiB anon at 100,000 rows against 102 MiB; what fell is the growth per row.

PostGraphile now runs under PM2 in cluster mode (REQ-2396, amended 81c82cd1a7): 8 instances, one per CPU, each with a pool of 2 connections (`BENCH_POOL_MAX`; the probe sends one request at a time). Its limit and failure size are unchanged. With 8 Node processes in the container, its peak memory at the failure rose from 4.2 GiB to 8.5 GiB anon.

The harness gained `--to-table PRODUCT`, which takes a product past 2 GiB, doubling, to the whole table. `competitor_limits.py tables` now adds a table of memory per answer byte for each product. The probe gives each Node server its pool size and starts only the probed products' containers.

## Results

One run (`competitor-limits/2026-12-18/run1/probe.json`). A first attempt on VM `provisa-bench-limits-20261218-155020` (commit 6d42b1c0d2) stopped at its smoke step before probing: PostGraphile's container exited because `BENCH_POOL_MAX` was not set. The harness was fixed (f2ae5ca1fe) and the run below repeated from the start on a new VM.

| Product | Memory limit | Largest served (rows / bytes) | First failing size (rows / bytes) | Failure mode | Bound by | First byte / total at largest served | First byte / total at failure | Peak memory at failure: product / PostgreSQL / harness / host |
|---|---|---|---|---|---|---|---|---|
| Provisa | 16 GiB (cgroup) | 23,408,996 / 3,332.1 MiB | - | served the whole table | - | 136.1 s / 140.9 s | - | - |
| Hasura | 16 GiB (container) | 6,400,000 / 972.9 MiB | 6,824,692 / 1,283 bytes | GraphQL error (HTTP 200) | PostgreSQL 1 GB allocation limit (MaxAllocSize) | 20.7 s / 22.2 s | 17.3 s / 17.3 s | 2,147.8 MiB / 8,135.1 MiB / 868.5 MiB / 12,296.4 MiB |
| PostGraphile | 16 GiB (container) | 3,200,000 / 470.6 MiB | 3,524,347 / 22 bytes | HTTP 500 | V8 maximum string length | 37.2 s / 38.0 s | 40.2 s / 40.2 s | 8,745.8 MiB / 7,127.7 MiB / 868.6 MiB / 15,962.8 MiB |

None of the other resources came near a limit. The harness peaked at 869 MiB; host memory in use peaked at 15.6 GiB of 62.8 GiB; PostgreSQL wrote no temporary files at any step; no timeout fired. Hasura and PostGraphile stayed up after their failures.

### Provisa, every step

| Rows | Bytes | Peak memory (anon) | Peak anon per answer byte | First byte | Total |
|---|---|---|---|---|---|
| 100,000 | 14,633,197 | 802.7 MiB (735.0 MiB) | 52.67 | 0.7 s | 0.7 s |
| 200,000 | 29,383,189 | 815.3 MiB (747.8 MiB) | 26.68 | 1.2 s | 1.3 s |
| 400,000 | 58,873,622 | 850.4 MiB (782.4 MiB) | 13.94 | 2.3 s | 2.4 s |
| 800,000 | 117,838,778 | 929.7 MiB (861.2 MiB) | 7.66 | 4.6 s | 4.8 s |
| 1,600,000 | 236,385,353 | 1,076.5 MiB (1,009.0 MiB) | 4.48 | 9.1 s | 9.5 s |
| 3,200,000 | 474,278,039 | 1,325.3 MiB (1,257.0 MiB) | 2.78 | 18.2 s | 19.0 s |
| 3,668,856 | 543,873,643 | 1,397.4 MiB (1,328.4 MiB) | 2.56 | 21.3 s | 22.1 s |
| 6,400,000 | 949,787,272 | 1,807.5 MiB (1,735.0 MiB) | 1.92 | 37.1 s | 38.5 s |
| 7,337,712 | 1,088,992,345 | 1,954.2 MiB (1,881.7 MiB) | 1.81 | 42.4 s | 43.9 s |
| 12,800,000 | 1,904,305,894 | 2,779.9 MiB (2,703.5 MiB) | 1.49 | 74.0 s | 76.8 s |
| 14,675,424 | 2,185,408,941 | 3,337.2 MiB (3,259.6 MiB) | 1.56 | 85.3 s | 88.3 s |
| 16,509,852 | 2,459,973,113 | 3,346.6 MiB (3,268.3 MiB) | 1.39 | 95.9 s | 99.6 s |
| 23,408,996 | 3,493,957,119 | 4,664.4 MiB (4,586.7 MiB) | 1.38 | 136.1 s | 140.9 s |

"Peak memory" is the highest `memory.current` of Provisa's cgroup during the request (page cache included, what the limit counts); "anon" is the highest anonymous memory from `memory.stat`. The per-byte figure divides peak anon by the answer's bytes, so the server's fixed memory weighs heavily at small sizes.

`competitor_limits.py tables competitor-limits/2026-12-18/run1/probe.json` prints every step of every product with PostgreSQL, harness and host usage.

## Setup

| | |
|---|---|
| Host | GCP Spot `n2-highmem-8` (8 vCPU, Intel Cascade Lake, 62.8 GiB RAM, no swap, 200 GB pd-ssd), Ubuntu 24.04, kernel 7.0.0-1021-gcp, cgroup v2 |
| Data | TLC yellow-cab trips 2024-01 to 2024-07: 23,408,996 rows in `taxi_trips`, 265 zones, loaded in 145 s |
| Query | The first N trips by `trip_id`, 8 columns (`competitor_volume.flat_form`), in each product's own syntax |
| Answer size | Provisa 146.33 bytes a row, Hasura 157.33, PostGraphile 152.33 (measured at 100,000 rows) |
| Memory limit | 16 GiB for each product, no swap. Hasura and PostGraphile through Docker `mem_limit`/`memswap_limit`; Provisa (a process) in a cgroup of its own with `memory.max` 16 GiB and `memory.swap.max` 0 |
| PostgreSQL | 16.16, no memory limit, `shared_buffers` 2GB, `work_mem` 4MB, `statement_timeout` 0, `temp_file_limit` -1 |
| PostGraphile | PM2 cluster mode, 8 instances, pool 2 each; Node heap limit 4,345,298,944 bytes an instance; max string length 536,870,888 |
| Provisa | DuckDB engine, direct path to the bench PostgreSQL, embedded Redis, `PROVISA_REQUEST_TIMEOUT` and `PROVISA_ENGINE_QUERY_TIMEOUT` 3600 |
| Steps | 100,000 rows, then doubling while the answer is estimated under 2 GiB, plus the sizes estimated at 512 MiB, 1 GiB, 2 GiB and 2.25 GiB. Provisa (`--to-table provisa`): doubling goes on past 2 GiB while under the table, then the whole table. Each product stops at its first failure |
| Run | VM `provisa-bench-limits-20261218-161734`, commit f2ae5ca1fe (origin/main fa27340b82 plus the harness changes above; no change under `provisa/`). Probe 2026-12-18, 16:27 to 16:53 US Eastern. The VM was deleted at the end of the run, and the instance and disk lists read afterwards no longer held it |

## Reproducing

```bash
demo/named/perf/bench/limits.sh --ref <pushed sha> --product provisa --product hasura \
    --product postgraphile --to-table provisa
```
