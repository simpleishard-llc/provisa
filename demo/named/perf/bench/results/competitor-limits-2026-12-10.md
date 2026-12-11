# Competitor limits probe: one large GraphQL answer (2026-12-10)

Where Provisa, Hasura v2 Community Edition and PostGraphile v5 stop when one GraphQL request asks for a flat list of TLC yellow-cab trips, and which resource gave out first. Requirement REQ-2396. Internal analysis.

Provisa still builds a GraphQL answer whole in memory before sending it. Its figures here are the current behaviour and are to be rerun once REQ-2399 (streamed GraphQL answers) lands.

## Results

Two runs on two Spot VMs, same commit family, same data, same steps. Every size and failure mode below repeated exactly in both runs. Figures are from run 2 (`competitor-limits/2026-12-10/run2/probe.json`).

| Product | Memory limit | Largest served | First failing size | Failure mode | Resource that bound first |
|---|---|---|---|---|---|
| Provisa | 16 GiB (cgroup) | 12,800,000 rows, 1,981,105,894 bytes (1.85 GiB) | 14,097,394 rows (est. 2.00 GiB) | OOM kill: the kernel killed the server at its 16 GiB limit; the client saw the connection close with no response | Provisa's memory limit. The answer is built in memory at about 8.3 bytes of RSS per answer byte |
| Hasura v2.51.9 | 16 GiB (container) | 6,400,000 rows, 1,020,187,268 bytes (973 MiB) | 6,824,692 rows (est. 1.00 GiB) | HTTP 200 with a GraphQL error: PostgreSQL `out of memory`, "Cannot enlarge string buffer containing 1073741822 bytes by 2 more bytes" | PostgreSQL's 1 GB limit on one allocation (MaxAllocSize). Hasura builds the whole answer as one `json_agg` value inside PostgreSQL |
| PostGraphile 5.2.2 (Node 22.24.0) | 16 GiB (container) | 3,200,000 rows, 493,478,048 bytes (471 MiB) | 3,524,347 rows (est. 512 MiB) | HTTP 500 "Unknown error occurred"; the container log shows `RangeError: Invalid string length` | V8's maximum string length, 536,870,888 characters. PostGraphile serializes the answer into one string |

The maintainer's two estimates hold: PostGraphile stops at 512 MiB and Hasura at 1 GiB of answer. Neither failure is a memory limit of the product. Hasura used 2.1 GiB and PostGraphile 4.2 GiB of their 16 GiB.

None of the other resources came near a limit:

- The harness peaked at 831 MiB. It streams each body to disk and parses it afterwards (ijson, about 77 MB/s), so it was never the first to fail.
- Host memory in use peaked at 21.4 GiB of 62.8 GiB. Free disk stayed above 190 GB.
- PostgreSQL wrote no temporary files (`temp_bytes` 0 at every step): every request reads the `trip_id` primary key in order.
- No timeout fired. Client reads wait an hour, PostgreSQL `statement_timeout` is 0, and Provisa's request and engine timeouts were raised to 3600 s.
- No proxy sits between the client and the products: the client calls each product on 127.0.0.1.

Each product stayed up after its failure except Provisa, which was killed.

### Time to first byte and total time

| Product | Rows | Bytes | Headers | First byte | Total |
|---|---|---|---|---|---|
| Provisa | 6,400,000 | 988,187,272 | 43.5 s | 43.5 s | 44.4 s |
| Provisa | 12,800,000 | 1,981,105,894 | 84.7 s | 84.7 s | 86.5 s |
| Hasura | 6,400,000 | 1,020,187,268 | 16.4 s | 16.4 s | 17.3 s |
| PostGraphile | 3,200,000 | 493,478,048 | 27.0 s | 27.0 s | 27.4 s |

On all three products the first byte arrives within 2 s of the last. Each builds the whole answer before it sends any of it.

## Setup

| | |
|---|---|
| Host | GCP Spot `n2-highmem-8` (8 vCPU, Intel Cascade Lake, 62.8 GiB RAM, no swap, 200 GB pd-ssd), Ubuntu 24.04, kernel 7.0.0-1021-gcp, cgroup v2 |
| Data | TLC yellow-cab trips 2024-01 to 2024-07: 23,408,996 rows in `taxi_trips`, 265 zones, loaded in 113 s |
| Query | The first N trips by `trip_id`, 8 columns (`competitor_volume.flat_form`), in each product's own syntax |
| Answer size | Provisa 152.33 bytes a row, Hasura 157.33, PostGraphile 152.33 (measured at 100,000 rows) |
| Memory limit | 16 GiB for each product, no swap. Hasura and PostGraphile through Docker `mem_limit`/`memswap_limit`; Provisa (a process) in a cgroup of its own with `memory.max` 16 GiB and `memory.swap.max` 0 |
| PostgreSQL | 16.16, no memory limit, `shared_buffers` 2GB, `work_mem` 4MB, `statement_timeout` 0, `temp_file_limit` -1 |
| PostGraphile | Node heap limit 4,345,298,944 bytes (V8 default for the container); max string length 536,870,888 |
| Provisa | DuckDB engine, direct path to the bench PostgreSQL, `PROVISA_REQUEST_TIMEOUT` and `PROVISA_ENGINE_QUERY_TIMEOUT` 3600 |
| Steps | 100,000 rows, then doubling while the answer is estimated under 2 GiB, plus the sizes estimated at 512 MiB, 1 GiB and 2 GiB, and one past 2 GiB (2.25 GiB). Each product stops at its first failure |
| Runs | Run 1: VM `provisa-bench-limits-20261210-225940`, commit 7cb071d3b8. Run 2: VM `provisa-bench-limits-20261210-230905`, commit 0890f6734f. Both 2026-12-10, 23:06 to 23:30 US Eastern. Both VMs were deleted at the end of their runs |

Memory is sampled every 0.5 s during each request. For a cgroup, "peak" is the highest `memory.current` (what the limit counts, page cache included) and "anon" the highest anonymous memory from `memory.stat`. PostgreSQL's `memory.current` includes its 2 GB of shared buffers and the page cache of the 23M-row table, which is why it sits near 7 GiB from the first step.

## Documented limits each product hit

| Product | Limit | Value | Where it shows |
|---|---|---|---|
| PostgreSQL (under Hasura) | Largest single allocation, so the largest text, `json` or `jsonb` value | 1 GB (MaxAllocSize, 1,073,741,823 bytes) | PostgreSQL documentation, Appendix K "PostgreSQL Limits": a field value is at most 1 GB. Hasura's generated SQL wraps the whole list in one `coalesce(json_agg(...))` value, quoted in the error |
| Node.js / V8 (under PostGraphile) | Longest string | 536,870,888 characters (`buffer.constants.MAX_STRING_LENGTH`, read from the container) | The container log: `RangeError: Invalid string length` |
| Provisa | No response size limit; the answer is held in memory | Bounded by the process memory limit | Killed by the kernel at 16 GiB (`memory.events` `oom_kill` 1) |

## Every step, run 2

| Product | Rows asked | Status | Rows got | Bytes | Headers | First byte | Total | Product peak / CPU | PostgreSQL peak / CPU | PG temp | Harness peak | Host used peak | Failure |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| provisa | 100,000 | 200 | 100000 | 15,233,197 | 0.6 s | 0.6 s | 0.7 s | 104.8 MiB (102.2 MiB anon) / 0.6 s | 7,158.7 MiB (79.6 MiB anon) / 0.1 s | 0.0 MiB | 826.4 MiB | 5,299.2 MiB |  |
| provisa | 200,000 | 200 | 200000 | 30,583,189 | 1.2 s | 1.2 s | 1.3 s | 219.1 MiB (216.7 MiB anon) / 1.2 s | 7,154.6 MiB (81.2 MiB anon) / 0.2 s | 0.0 MiB | 827.3 MiB | 5,425.5 MiB |  |
| provisa | 400,000 | 200 | 400000 | 61,273,622 | 2.5 s | 2.5 s | 2.6 s | 470.8 MiB (467.7 MiB anon) / 2.3 s | 7,155.1 MiB (81.2 MiB anon) / 0.3 s | 0.0 MiB | 827.4 MiB | 5,684.6 MiB |  |
| provisa | 800,000 | 200 | 800000 | 122,638,778 | 5.1 s | 5.1 s | 5.2 s | 974.2 MiB (970.6 MiB anon) / 4.8 s | 7,154.7 MiB (81.2 MiB anon) / 0.6 s | 0.0 MiB | 827.4 MiB | 6,166.8 MiB |  |
| provisa | 1,600,000 | 200 | 1600000 | 245,985,353 | 10.4 s | 10.4 s | 10.6 s | 1,972.8 MiB (1,967.0 MiB anon) / 9.8 s | 7,157.3 MiB (82.3 MiB anon) / 1.6 s | 0.0 MiB | 827.4 MiB | 7,074.7 MiB |  |
| provisa | 3,200,000 | 200 | 3200000 | 493,478,039 | 21.1 s | 21.1 s | 21.6 s | 3,894.4 MiB (3,884.9 MiB anon) / 19.7 s | 7,154.3 MiB (75.3 MiB anon) / 3.6 s | 0.0 MiB | 828.2 MiB | 8,968.9 MiB |  |
| provisa | 3,524,349 | 200 | 3524349 | 543,565,386 | 23.1 s | 23.1 s | 23.6 s | 4,307.3 MiB (4,296.1 MiB anon) / 21.6 s | 7,160.4 MiB (76.8 MiB anon) / 3.9 s | 0.0 MiB | 828.2 MiB | 9,438.0 MiB |  |
| provisa | 6,400,000 | 200 | 6400000 | 988,187,272 | 43.5 s | 43.5 s | 44.4 s | 7,878.7 MiB (7,860.7 MiB anon) / 40.0 s | 7,120.1 MiB (64.4 MiB anon) / 6.8 s | 0.0 MiB | 828.2 MiB | 12,918.1 MiB |  |
| provisa | 7,048,697 | 200 | 7048697 | 1,088,367,339 | 46.1 s | 46.1 s | 47.1 s | 8,649.9 MiB (8,631.0 MiB anon) / 43.6 s | 7,091.6 MiB (36.0 MiB anon) / 5.7 s | 0.0 MiB | 828.4 MiB | 13,665.3 MiB |  |
| provisa | 12,800,000 | 200 | 12800000 | 1,981,105,894 | 84.7 s | 84.7 s | 86.5 s | 15,655.8 MiB (15,621.1 MiB anon) / 81.0 s | 7,101.7 MiB (35.5 MiB anon) / 11.0 s | 0.0 MiB | 831.2 MiB | 20,679.6 MiB |  |
| provisa | 14,097,394 | none | none | 0 | - | - | 79.9 s | 16,384.0 MiB (16,350.0 MiB anon) / 74.2 s | 7,103.4 MiB (36.5 MiB anon) / 10.4 s | 0.0 MiB | 831.2 MiB | 21,418.4 MiB | connection: RemoteProtocolError: Server disconnected without sending a response (oom_kill 1) |
| hasura | 100,000 | 200 | 100000 | 15,733,193 | 0.3 s | 0.3 s | 0.3 s | 193.1 MiB (189.6 MiB anon) / 0.0 s | 7,078.7 MiB (18.4 MiB anon) / 0.2 s | 0.0 MiB | 831.2 MiB | 5,237.1 MiB |  |
| hasura | 200,000 | 200 | 200000 | 31,583,185 | 0.5 s | 0.5 s | 0.6 s | 253.7 MiB (249.9 MiB anon) / 0.1 s | 7,213.5 MiB (153.3 MiB anon) / 0.5 s | 0.0 MiB | 831.2 MiB | 5,276.6 MiB |  |
| hasura | 400,000 | 200 | 400000 | 63,273,618 | 1.0 s | 1.0 s | 1.1 s | 344.4 MiB (340.5 MiB anon) / 0.1 s | 7,335.0 MiB (274.3 MiB anon) / 1.0 s | 0.0 MiB | 831.2 MiB | 5,265.0 MiB |  |
| hasura | 800,000 | 200 | 800000 | 126,638,774 | 2.1 s | 2.1 s | 2.2 s | 436.0 MiB (432.1 MiB anon) / 0.2 s | 7,577.5 MiB (516.0 MiB anon) / 2.1 s | 0.0 MiB | 831.2 MiB | 5,596.4 MiB |  |
| hasura | 1,600,000 | 200 | 1600000 | 253,985,349 | 4.2 s | 4.2 s | 4.5 s | 800.2 MiB (795.8 MiB anon) / 0.4 s | 8,065.4 MiB (1,001.9 MiB anon) / 4.0 s | 0.0 MiB | 831.2 MiB | 6,180.5 MiB |  |
| hasura | 3,200,000 | 200 | 3200000 | 509,478,035 | 8.4 s | 8.4 s | 8.9 s | 1,172.0 MiB (1,162.7 MiB anon) / 0.8 s | 9,045.7 MiB (1,976.5 MiB anon) / 8.1 s | 0.0 MiB | 831.2 MiB | 7,576.2 MiB |  |
| hasura | 3,412,346 | 200 | 3412346 | 543,326,457 | 9.2 s | 9.2 s | 9.8 s | 1,236.9 MiB (1,227.4 MiB anon) / 1.0 s | 9,175.1 MiB (2,105.7 MiB anon) / 8.8 s | 0.0 MiB | 831.2 MiB | 7,477.8 MiB |  |
| hasura | 6,400,000 | 200 | 6400000 | 1,020,187,268 | 16.4 s | 16.4 s | 17.3 s | 2,147.1 MiB (2,136.9 MiB anon) / 1.5 s | 10,994.6 MiB (3,924.8 MiB anon) / 16.0 s | 0.0 MiB | 831.2 MiB | 9,098.0 MiB |  |
| hasura | 6,824,692 | 200 | 0 | 1,283 | 14.3 s | 14.3 s | 14.3 s | 2,145.0 MiB (2,137.6 MiB anon) / 0.1 s | 8,108.0 MiB (1,043.4 MiB anon) / 14.4 s | 0.0 MiB | 831.2 MiB | 7,983.7 MiB | GraphQL error: database query error, PostgreSQL 54000 out of memory, "Cannot enlarge string buffer containing 1073741822 bytes by 2 more bytes." |
| postgraphile | 100,000 | 200 | 100000 | 15,233,206 | 0.8 s | 0.8 s | 0.8 s | 218.1 MiB (209.9 MiB anon) / 1.3 s | 7,099.0 MiB (36.0 MiB anon) / 0.1 s | 0.0 MiB | 831.2 MiB | 7,482.9 MiB |  |
| postgraphile | 200,000 | 200 | 200000 | 30,583,198 | 1.4 s | 1.4 s | 1.5 s | 413.1 MiB (400.8 MiB anon) / 1.9 s | 7,098.7 MiB (36.0 MiB anon) / 0.2 s | 0.0 MiB | 831.4 MiB | 7,641.4 MiB |  |
| postgraphile | 400,000 | 200 | 400000 | 61,273,631 | 2.9 s | 2.9 s | 3.0 s | 850.1 MiB (829.9 MiB anon) / 3.7 s | 7,099.1 MiB (36.1 MiB anon) / 0.3 s | 0.0 MiB | 831.4 MiB | 7,677.1 MiB |  |
| postgraphile | 800,000 | 200 | 800000 | 122,638,787 | 5.7 s | 5.7 s | 5.9 s | 1,081.8 MiB (1,057.1 MiB anon) / 7.8 s | 7,100.9 MiB (36.1 MiB anon) / 0.8 s | 0.0 MiB | 831.4 MiB | 8,042.4 MiB |  |
| postgraphile | 1,600,000 | 200 | 1600000 | 245,985,362 | 12.1 s | 12.1 s | 12.4 s | 2,386.8 MiB (2,341.7 MiB anon) / 16.0 s | 7,101.7 MiB (36.2 MiB anon) / 1.5 s | 0.0 MiB | 831.4 MiB | 9,081.3 MiB |  |
| postgraphile | 3,200,000 | 200 | 3200000 | 493,478,048 | 27.0 s | 27.0 s | 27.4 s | 4,197.7 MiB (4,116.6 MiB anon) / 40.3 s | 7,101.6 MiB (34.7 MiB anon) / 3.0 s | 0.0 MiB | 831.4 MiB | 11,073.7 MiB |  |
| postgraphile | 3,524,347 | 500 | 0 | 22 | 29.5 s | 29.5 s | 29.5 s | 4,266.4 MiB (4,178.2 MiB anon) / 44.0 s | 7,102.3 MiB (35.8 MiB anon) / 3.3 s | 0.0 MiB | 831.4 MiB | 10,824.7 MiB | HTTP 500: Unknown error occurred (container log: RangeError: Invalid string length) |

Run 1 served and failed at the same sizes with the same errors. Its harness column counts Provisa's server process too, because the harness then summed its child processes, and it has no anon column. Its raw data is in `competitor-limits/2026-12-10/run1/probe.json`.

## Reproducing

```bash
demo/named/perf/bench/limits.sh --ref <pushed sha> [--machine n2-highmem-8] [--mem-limit 16g] \
    [--months '2024-01 2024-02 2024-03 2024-04 2024-05 2024-06 2024-07'] [--product <name>]
```

`limits.sh` creates a Spot VM through `spot-bench.sh`, runs `limits-job.sh` on it (setup, a 400,000-row smoke run, the probe), fetches each finished step and deletes the VM. `competitor_limits.py tables <probe.json>` prints the two tables above from a run's raw output.
