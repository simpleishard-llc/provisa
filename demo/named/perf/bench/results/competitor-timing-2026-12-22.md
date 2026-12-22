# Competitor timing, observed configuration, on main: the post-burst backlog (2026-12-22)

Requirements REQ-2396, REQ-2403 and REQ-2404. The run before is the observed run of `competitor-timing-2026-12-18.md`. Internal analysis: not for publication.

## Answers

- **The post-burst backlog is smaller and drains, but it is not gone.** On 2026-12-18 (product `fa27340b82`) Provisa's 4 CPUs stayed fully busy from the second form to the end of the run, and the 1-client step after each 64-client step cost 5.5 to 1,845.5 ms of CPU a request. Now (product `e87824c85e`, which holds `0fd170c056`, `dfdba5d8d7` and `df36d960d9`) the same steps cost 1.6 to 177.7 ms. The 1-client steps after a 64-client step of more than 6,000 requests a second (`zone_trips_1` to `zone_trips_100`) still cost 3.9 to 7.4 ms against 0.63 ms on the first form, and Provisa's 4 CPUs are still fully busy during them. From `trips_1000` on, where the 64-client step before ran at 2,605 requests a second or fewer, the 1-client step uses 0.2 to 1.8 CPUs.
- **The run does not say which of the three commits did it.** It measured one product that holds all three. Between `fa27340b82` and `e87824c85e` there are 558 commits under `provisa/` and `rust/`.
- **What the leftover work is was not seen.** Provisa's server log was kept (`competitor-timing/2026-12-22/observed/provisa-log/*.log.gz`), but at the level it runs it holds only start-up and shut-down lines. Redis and the OTLP receiver together used under 4% of one CPU during those steps, so the work is inside Provisa's own cgroup.
- **The REQ-2403 target is met on all 12 forms in the observed configuration.** Provisa beats the median of Hasura, PostGraphile and Apollo + Prisma in both p50 and requests a second on every form. On 2026-12-18 it missed the p50 on 5 forms and the requests a second on 1.
- **No product's best step is limited by the load generator.** It had 10 physical cores (20 CPUs) against 3 on 2026-12-18, and no step of any product reached the 90% share that marks a step client-limited. The highest share at a best step was 0.67, Constellation's `trips_1` at 16,811 requests a second. On 2026-12-18 the load generator capped near 8,000 requests a second: in the lean run it starred Provisa on 5 forms and Constellation on 4, in the observed run Provisa on 1 and Constellation on 4.
- **Redis and the OTLP receiver cost little.** Redis's memory peaked at 8.5 MiB over the whole run (8.2 MiB by the end of Provisa's part) and the receiver's at 22.9 MiB. Together they used 0.016 ms of CPU a Provisa request over Provisa's part. They used about as much while Hasura ran, which exports nothing and uses no Redis, so most of it is their own idle work and health checks.

## What was run

| Run | Bench commit | Product | Provisa audit log | VM |
|---|---|---|---|---|
| Observed timing, mix, first-compile stream | `eb00d97f24` | `e87824c85e` (`--product-ref`) | on, telemetry exported | `provisa-bench-timing-20261222-124855` |

- The bench commit is `perf/bench-observed-rerun` at `eb00d97f24`: main plus the external Redis, the services cores and the per-step Redis and receiver meters under `demo/named/perf/bench/`. The product (`provisa/`, `rust/`, `pyproject.toml`, `uv.lock`) is main at `e87824c85e`, checked out over it (`timing.sh --product-ref`).
- One Spot `n2-standard-32` VM (Intel Cascade Lake, 2.80 GHz, us-east1-b, the platform of 2026-12-18), created by the run and deleted at its end. The instance and disk lists read after the run (`observed/vm-list-after.txt`, `observed/disk-list-after.txt`) do not name it.
- Uncached only, no cold start, the child key's index in place, as on 2026-12-18. Every form's answer was compared across the five products before timing and all were equal. No timed step had an error, and no Provisa stop hung.

### Published configuration

| Part | Cores (CPUs) | Memory limit | Placement |
|---|---|---|---|
| System (docker, sshd) | 1 (0, 16) | - | host |
| PostgreSQL 16 | 2 (1, 2, 17, 18) | - | container; the bench database and Provisa's control plane |
| Each product | 2 (3, 4, 19, 20), the same for all | 16 GiB | Provisa in a cgroup of its own, 4 workers; the others in containers |
| Redis and the OTLP receiver | 1 (5, 21), shared by the two | Redis 2 GiB; the receiver none | two containers, outside every product's cgroup |
| Load generator | 10 (6 to 15, 22 to 31) | - | the bench process and its load processes |

- **Redis.** `redis:7.4-alpine`, started with `--save "" --appendonly no` (nothing written to disk), in its own container with a 2 GiB limit. Provisa runs with `PROVISA_REDIS_EMBEDDED=0` and `REDIS_URL=redis://127.0.0.1:PORT/0`, so it uses this server and not the embedded fakeredis of `provisa/core/redis_factory.py` (the setting `cache.redis_embedded` reads `0` as false, and `provisa/core/redis_location.py` then answers `REDIS_URL`), whose work was charged to Provisa's cgroup on 2026-12-18. No other product uses Redis.
- **OpenTelemetry collector.** The bench's no-op OTLP receiver (`noop_otlp_receiver.py` on `python:3.12.12-alpine`), which accepts OTLP over HTTP and drops it, so a product pays for its export and for nothing past the wire. It is not an OpenTelemetry Collector build. Provisa, PostGraphile and Apollo send traces and metrics to it over `http/protobuf`; Hasura v2 Community Edition and Constellation have no export. On 2026-12-18 it ran on the system core.
- **CPU of the services cores.** Each throughput step reads the Redis and receiver containers' cgroup CPU before and after, as it reads PostgreSQL's. Nothing else is pinned to those two CPUs, so the two containers' CPU is the cores' CPU. Memory is each container's cgroup `memory.peak` (the most it held since it started) and `memory.current`, read after each product's part.
- Pools: Provisa 4 workers, pool 10 each, 40 in all; Hasura `max_connections` 40; PostGraphile and Apollo 4 PM2 processes, pool 10 each; Constellation `pool_max_conns` 40.

The before and after differ in more than the three commits: 558 product commits, a larger VM of the same platform, a load generator of 10 cores instead of 3, Redis outside Provisa's cgroup instead of inside it, and the receiver on cores of its own. Hasura is the control. Its p50 moved by 0.6 ms or less on forms up to 1,000 rows and by under 2% from 10,000 rows.

To repeat it:

```bash
demo/named/perf/bench/timing.sh --ref BENCH_SHA --product-ref e87824c85e --stages observed \
  --machine n2-standard-32 \
  --timing-args '--restarts 0 --modes uncached --harness-cores 10 --service-cores 1'
```

The bench at `eb00d97f24` kept Provisa's server log as `*.stderr`, which `sync.sh` does not fetch; during this run a loop on the VM copied each one to `.log` before the VM was deleted. From `fc476c04a0` the job renames them itself, so `BENCH_SHA` above is that commit or a later one.

Raw files are in `competitor-timing/2026-12-22/observed/`: `timing.json`, `tables.md` (`competitor_timing.py tables`), the gate, the facts, the cores proof, the compose file, Provisa's config and its two server logs, gzipped (`provisa-log/*.log.gz`, one a server start).

## The post-burst backlog

Provisa's 1-client step of each form, which follows the 64-client step of the form before it. CPU ms a request is Provisa's cgroup CPU over every answer of the step, warm-up included. CPUs busy is that CPU over the step's 10 seconds (2 s warm-up and 8 s window); Provisa has 4. The last column is the same step in the lean run of 2026-12-18, where the audit log and telemetry were off.

| Form | Follows the 64-client step of | CPU ms a request, 12-18 | Req/s, 12-18 | Provisa CPUs busy, 12-18 | CPU ms a request, now | Req/s, now | Provisa CPUs busy, now | Lean 12-18, CPU ms a request |
|---|---|---|---|---|---|---|---|---|
| `trips_1` | none (first form) | 0.79 | 1,507.0 | 1.2 | 0.63 | 1,492.6 | 0.9 | 0.27 |
| `zone_trips_1` | `trips_1` (6,163 req/s now) | 7.01 | 588.2 | 4.1 | 3.90 | 1,070.5 | 4.0 | 0.27 |
| `trips_10` | `zone_trips_1` (6,046 req/s now) | 5.51 | 743.4 | 4.1 | 4.28 | 950.9 | 4.0 | 0.28 |
| `zone_trips_10` | `trips_10` (6,180 req/s now) | 159.60 | 26.6 | 4.1 | 4.27 | 947.1 | 4.1 | 0.28 |
| `trips_100` | `zone_trips_10` (6,244 req/s now) | 8.18 | 509.1 | 4.1 | 6.79 | 613.0 | 4.1 | 0.38 |
| `zone_trips_100` | `trips_100` (6,531 req/s now) | 8.56 | 480.4 | 4.1 | 7.38 | 544.4 | 4.0 | 0.34 |
| `trips_1000` | `zone_trips_100` (2,605 req/s now) | 45.70 | 106.8 | 4.1 | 3.88 | 411.0 | 1.6 | 1.21 |
| `zone_trips_1000` | `trips_1000` (1,484 req/s now) | 258.75 | 16.2 | 4.1 | 1.56 | 177.4 | 0.3 | 0.85 |
| `trips_10000` | `zone_trips_1000` (423 req/s now) | 1,071.87 | 3.9 | 4.1 | 10.60 | 88.5 | 0.9 | 8.97 |
| `zone_trips_10000` | `trips_10000` (213 req/s now) | 152.22 | 29.5 | 4.1 | 7.17 | 33.8 | 0.2 | 4.96 |
| `trips_100000` | `zone_trips_10000` (50 req/s now) | 1,268.64 | 3.9 | 4.2 | 177.75 | 10.5 | 1.8 | 89.97 |
| `zone_trips_100000` | `trips_100000` (20 req/s now) | 1,845.52 | 2.2 | 4.2 | 81.20 | 2.6 | 0.2 | 72.51 |

- On 2026-12-18 every step after the first kept all 4 CPUs busy, so the deferred work never caught up during the run.
- Now the deferred work catches up once the 64-client steps fall below about 2,600 requests a second. The forms from `trips_1000` on run their 1-client step at 0.2 to 1.8 CPUs.
- The 4-client steps of `zone_trips_1` to `zone_trips_100` cost 1.0 to 2.6 ms a request against 0.68 on `trips_1`, so the work runs into them as well.
- `trips_100000` costs Provisa 175 to 182 ms of CPU a request at every client count in this run, against 90 ms at 1 client in the lean run. Its 64-client step costs the same as its 1-client step, so that figure is the observed configuration's cost at that size.

## The REQ-2403 target, observed

The median is of Hasura, PostGraphile and Apollo + Prisma in the same run. Uncached warm p50 in ms at 1 client; requests a second at the best of 1, 4, 16 and 64 clients. Provisa: audit on, telemetry exported, 4 workers.

| Form | Median p50 | Provisa p50 | Median req/s | Provisa req/s | p50 met | req/s met |
|---|---|---|---|---|---|---|
| trips_1 | 1.76 | 0.68 | 2,628 | 8,396.0 | yes | yes |
| zone_trips_1 | 1.83 | 0.79 | 1,832 | 6,702.2 | yes | yes |
| trips_10 | 1.38 | 0.97 | 2,256 | 6,820.2 | yes | yes |
| zone_trips_10 | 1.79 | 1.06 | 1,860 | 6,724.2 | yes | yes |
| trips_100 | 2.08 | 1.28 | 1,629 | 6,530.9 | yes | yes |
| zone_trips_100 | 2.56 | 1.55 | 1,729 | 2,605.4 | yes | yes |
| trips_1000 | 8.19 | 2.67 | 270 | 1,484.5 | yes | yes |
| zone_trips_1000 | 11.63 | 5.62 | 303 | 423.5 | yes | yes |
| trips_10000 | 72.50 | 10.89 | 27 | 213.2 | yes | yes |
| zone_trips_10000 | 168.09 | 29.52 | 17 | 78.2 | yes | yes |
| trips_100000 | 730.76 | 91.39 | 2 | 22.9 | yes | yes |
| zone_trips_100000 | 842.61 | 371.22 | 3 | 9.8 | yes | yes |

## Latency

Uncached, one client, p50 / p95 / p99 in ms.

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.7 / 0.9 / 1.0 | 1.6 / 2.0 / 2.1 | 1.8 / 2.5 / 3.5 | 0.9 / 1.2 / 1.3 | 2.5 / 4.0 / 9.0 |
| zone_trips_1 | 0.8 / 2.7 / 4.6 | 1.8 / 2.2 / 2.6 | 1.5 / 1.7 / 3.9 | 1.0 / 1.3 / 1.5 | 2.5 / 4.3 / 4.6 |
| trips_10 | 1.0 / 3.8 / 4.6 | 1.4 / 1.7 / 2.0 | 1.3 / 1.6 / 3.7 | 0.9 / 1.1 / 1.3 | 2.3 / 4.9 / 6.3 |
| zone_trips_10 | 1.1 / 4.5 / 5.4 | 1.8 / 2.2 / 2.5 | 1.5 / 1.7 / 3.5 | 1.0 / 1.3 / 1.6 | 3.1 / 4.9 / 5.7 |
| trips_100 | 1.3 / 4.7 / 5.2 | 1.8 / 2.3 / 2.5 | 2.1 / 3.3 / 5.0 | 1.2 / 1.4 / 1.7 | 13.3 / 17.6 / 21.0 |
| zone_trips_100 | 1.6 / 3.0 / 4.6 | 2.6 / 3.0 / 3.3 | 2.5 / 3.3 / 4.2 | 1.8 / 2.2 / 2.4 | 13.9 / 15.9 / 16.1 |
| trips_1000 | 2.7 / 3.9 / 4.2 | 6.0 / 6.5 / 6.7 | 8.2 / 9.2 / 9.2 | 3.9 / 4.4 / 4.7 | 88.7 / 127.3 / 129.2 |
| zone_trips_1000 | 5.6 / 6.1 / 6.3 | 9.8 / 10.3 / 10.5 | 11.6 / 12.3 / 14.3 | 8.1 / 8.7 / 8.9 | 100.1 / 132.7 / 134.3 |
| trips_10000 | 10.9 / 12.5 / 12.6 | 42.4 / 43.2 / 43.6 | 72.5 / 75.5 / 105.8 | 29.7 / 31.6 / 32.1 | 870.8 / 949.0 / 969.1 |
| zone_trips_10000 | 29.5 / 108.4 / 108.5 | 149.2 / 152.2 / 153.8 | 168.1 / 172.6 / 179.3 | 136.3 / 137.9 / 137.9 | 940.6 / 1,013.7 / 1,033.0 |
| trips_100000 | 91.4 / 93.1 / 93.1 | 402.8 / 406.0 / 406.0 | 730.8 / 779.2 / 779.2 | 278.6 / 298.3 / 298.3 | 10,297.2 / 11,093.3 / 11,093.3 |
| zone_trips_100000 | 371.2 / 425.1 / 425.1 | 554.5 / 589.6 / 589.6 | 842.6 / 906.9 / 906.9 | 444.0 / 453.7 / 453.7 | 11,415.2 / 11,872.9 / 11,872.9 |

## Throughput

Uncached, requests a second at the best step, with its clients in parentheses and the load generator's share of its 20 CPUs in brackets. A step is marked client-limited at a share of 0.90; none was.

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 8,396.0 (16) [0.32] | 2,270.9 (16) [0.12] | 3,520.9 (64) [0.13] | 16,811.0 (64) [0.67] | 2,627.8 (64) [0.10] |
| zone_trips_1 | 6,702.2 (16) [0.26] | 1,832.2 (64) [0.08] | 3,126.6 (64) [0.11] | 14,719.1 (64) [0.59] | 1,550.4 (64) [0.06] |
| trips_10 | 6,820.2 (16) [0.27] | 2,255.9 (4) [0.36] | 3,198.5 (64) [0.12] | 15,733.4 (64) [0.65] | 1,151.0 (16) [0.06] |
| zone_trips_10 | 6,724.2 (16) [0.27] | 1,860.2 (4) [0.29] | 2,928.4 (64) [0.11] | 10,360.2 (64) [0.42] | 852.5 (16) [0.04] |
| trips_100 | 6,530.9 (64) [0.26] | 2,123.8 (16) [0.12] | 1,628.8 (64) [0.06] | 6,678.2 (64) [0.27] | 204.2 (64) [0.01] |
| zone_trips_100 | 2,605.4 (64) [0.10] | 2,129.4 (16) [0.12] | 1,728.9 (64) [0.07] | 2,223.6 (16) [0.12] | 169.5 (64) [0.01] |
| trips_1000 | 1,484.5 (64) [0.08] | 792.4 (64) [0.05] | 270.4 (16) [0.02] | 778.5 (64) [0.05] | 21.8 (16) [0.00] |
| zone_trips_1000 | 423.5 (4) [0.10] | 310.1 (64) [0.02] | 303.1 (16) [0.02] | 308.5 (16) [0.03] | 20.5 (64) [0.01] |
| trips_10000 | 213.2 (64) [0.03] | 83.9 (64) [0.02] | 27.1 (4) [0.02] | 80.2 (16) [0.02] | 2.2 (16) [0.00] |
| zone_trips_10000 | 78.2 (4) [0.05] | 17.2 (16) [0.01] | 23.9 (64) [0.01] | 16.8 (4) [0.02] | 2.0 (4) [0.01] |
| trips_100000 | 22.9 (4) [0.11] | 8.4 (16) [0.02] | 2.5 (4) [0.02] | 8.0 (16) [0.02] | 0.0 (1) [0.00] |
| zone_trips_100000 | 9.8 (64) [0.02] | 5.2 (16) [0.01] | 3.0 (16) [0.01] | 5.1 (16) [0.01] | 0.0 (1) [0.00] |

Apollo + Prisma finished no 100,000-row request inside the 8 s window at any client count, as on 2026-12-18.

## Before and after, observed

Before is 2026-12-18 (product `fa27340b82`, 3 load generator cores; a star marks a client-limited step), now is this run.

| Form | Provisa p50 12-18 | Provisa p50 now | Hasura p50 12-18 | Hasura p50 now | Provisa req/s 12-18 | Provisa req/s now | Hasura req/s 12-18 | Hasura req/s now |
|---|---|---|---|---|---|---|---|---|
| trips_1 | 0.7 | 0.7 | 1.4 | 1.6 | 6,864.4* | 8,396.0 | 2,723.6 | 2,270.9 |
| zone_trips_1 | 1.7 | 0.8 | 1.5 | 1.8 | 5,280.1 | 6,702.2 | 2,070.9 | 1,832.2 |
| trips_10 | 1.9 | 1.0 | 1.4 | 1.4 | 5,459.8 | 6,820.2 | 2,647.8 | 2,255.9 |
| zone_trips_10 | 1.1 | 1.1 | 1.6 | 1.8 | 2,571.1 | 6,724.2 | 1,975.0 | 1,860.2 |
| trips_100 | 2.0 | 1.3 | 1.7 | 1.8 | 3,164.8 | 6,530.9 | 2,544.6 | 2,123.8 |
| zone_trips_100 | 2.0 | 1.6 | 2.4 | 2.6 | 1,422.9 | 2,605.4 | 2,184.2 | 2,129.4 |
| trips_1000 | 67.8 | 2.7 | 5.4 | 6.0 | 471.0 | 1,484.5 | 782.5 | 792.4 |
| zone_trips_1000 | 52.0 | 5.6 | 9.9 | 9.8 | 429.2 | 423.5 | 309.5 | 310.1 |
| trips_10000 | 32.0 | 10.9 | 41.8 | 42.4 | 61.8 | 213.2 | 82.0 | 83.9 |
| zone_trips_10000 | 124.8 | 29.5 | 146.4 | 149.2 | 73.1 | 78.2 | 18.8 | 17.2 |
| trips_100000 | 1,526.6 | 91.4 | 396.3 | 402.8 | 10.8 | 22.9 | 8.6 | 8.4 |
| zone_trips_100000 | 423.4 | 371.2 | 545.4 | 554.5 | 8.8 | 9.8 | 5.6 | 5.2 |

## CPU a request

Product CPU ms / PostgreSQL CPU ms a request at 1 client. PostgreSQL's figure includes Provisa's audit writes, because the control plane is a second database on the same server.

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.63 / 0.18 | 0.82 / 0.13 | 1.41 / 0.07 | 0.42 / 0.13 | 1.96 / 0.19 |
| zone_trips_1 | 3.90 / 0.34 | 1.04 / 0.17 | 1.21 / 0.12 | 0.45 / 0.14 | 2.04 / 0.39 |
| trips_10 | 4.28 / 0.42 | 0.77 / 0.13 | 1.10 / 0.09 | 0.37 / 0.14 | 2.33 / 0.23 |
| zone_trips_10 | 4.27 / 0.40 | 0.96 / 0.22 | 1.23 / 0.17 | 0.39 / 0.22 | 3.28 / 0.51 |
| trips_100 | 6.79 / 0.54 | 0.88 / 0.38 | 1.89 / 0.21 | 0.50 / 0.37 | 14.08 / 0.62 |
| zone_trips_100 | 7.38 / 0.88 | 1.16 / 0.98 | 1.86 / 0.71 | 0.54 / 0.89 | 19.80 / 1.41 |
| trips_1000 | 3.88 / 0.96 | 2.40 / 2.69 | 9.44 / 1.11 | 1.08 / 2.73 | 135.33 / 3.27 |
| zone_trips_1000 | 1.56 / 4.88 | 2.52 / 6.41 | 7.62 / 4.66 | 1.22 / 6.55 | 144.64 / 6.90 |
| trips_10000 | 10.60 / 6.75 | 15.86 / 24.27 | 93.85 / 10.03 | 5.64 / 25.79 | 1,401.57 / 24.58 |
| zone_trips_10000 | 7.17 / 26.78 | 14.95 / 136.17 | 93.06 / 109.07 | 4.16 / 135.47 | 1,586.41 / 38.65 |
| trips_100000 | 177.75 / 76.77 | 146.76 / 249.53 | 1,015.64 / 96.36 | 31.05 / 253.47 | 18,743.09 / 215.23 |
| zone_trips_100000 | 81.20 / 301.39 | 132.50 / 413.49 | 901.84 / 211.79 | 29.07 / 416.92 | 18,710.00 / 479.26 |

At the best step:

| Form | Provisa | Hasura | PostGraphile | Constellation | Apollo + Prisma |
|---|---|---|---|---|---|
| trips_1 | 0.49 / 0.21 | 1.07 / 0.12 | 1.15 / 0.09 | 0.23 / 0.14 | 1.53 / 0.20 |
| zone_trips_1 | 0.60 / 0.25 | 1.40 / 0.15 | 1.28 / 0.12 | 0.26 / 0.19 | 2.59 / 0.50 |
| trips_10 | 0.62 / 0.22 | 0.85 / 0.13 | 1.26 / 0.10 | 0.24 / 0.18 | 3.50 / 0.23 |
| zone_trips_10 | 0.61 / 0.38 | 1.05 / 0.22 | 1.38 / 0.20 | 0.30 / 0.36 | 4.69 / 0.59 |
| trips_100 | 0.65 / 0.36 | 1.16 / 0.45 | 2.47 / 0.21 | 0.37 / 0.59 | 19.73 / 0.47 |
| zone_trips_100 | 1.20 / 1.55 | 1.38 / 1.71 | 2.34 / 1.11 | 0.47 / 1.75 | 23.73 / 1.50 |
| trips_1000 | 2.66 / 1.49 | 3.75 / 5.05 | 14.89 / 1.31 | 1.10 / 5.13 | 185.55 / 2.48 |
| zone_trips_1000 | 1.32 / 8.21 | 3.63 / 12.93 | 11.63 / 8.34 | 1.18 / 12.98 | 195.77 / 7.74 |
| trips_10000 | 18.71 / 12.17 | 22.10 / 48.43 | 147.04 / 10.08 | 5.32 / 50.45 | 1,851.01 / 19.37 |
| zone_trips_10000 | 6.51 / 48.16 | 16.54 / 235.67 | 113.98 / 180.93 | 4.50 / 231.31 | 2,089.32 / 40.66 |
| trips_100000 | 175.48 / 82.94 | 197.90 / 489.21 | 1,523.57 / 107.91 | 36.24 / 502.85 | 18,743.09 / 215.23 |
| zone_trips_100000 | 95.65 / 467.97 | 172.76 / 763.51 | 1,275.55 / 352.79 | 34.88 / 764.18 | 18,710.00 / 479.26 |

## Redis and the OTLP receiver

CPU ms a request at each of Provisa's steps: Provisa's, PostgreSQL's, Redis's and the receiver's, each from its own cgroup.

| Form | Clients | Req/s | Provisa | PostgreSQL | Redis | OTLP receiver |
|---|---|---|---|---|---|---|
| trips_1 | 1 | 1,492.6 | 0.630 | 0.183 | 0.0102 | 0.0084 |
| trips_1 | 4 | 4,832.5 | 0.684 | 0.200 | 0.0034 | 0.0031 |
| trips_1 | 16 | 8,396.0 | 0.494 | 0.212 | 0.0018 | 0.0017 |
| trips_1 | 64 | 6,163.4 | 0.555 | 0.198 | 0.0021 | 0.0022 |
| zone_trips_1 | 1 | 1,070.5 | 3.897 | 0.340 | 0.0144 | 0.0157 |
| zone_trips_1 | 4 | 3,640.2 | 1.151 | 0.214 | 0.0045 | 0.0045 |
| zone_trips_1 | 16 | 6,702.2 | 0.595 | 0.246 | 0.0024 | 0.0023 |
| zone_trips_1 | 64 | 6,046.4 | 0.617 | 0.254 | 0.0025 | 0.0025 |
| trips_10 | 1 | 950.9 | 4.276 | 0.420 | 0.0180 | 0.0201 |
| trips_10 | 4 | 4,157.5 | 0.986 | 0.205 | 0.0046 | 0.0045 |
| trips_10 | 16 | 6,820.2 | 0.616 | 0.221 | 0.0025 | 0.0025 |
| trips_10 | 64 | 6,179.8 | 0.569 | 0.230 | 0.0024 | 0.0024 |
| zone_trips_10 | 1 | 947.1 | 4.270 | 0.403 | 0.0177 | 0.0172 |
| zone_trips_10 | 4 | 3,072.2 | 1.326 | 0.340 | 0.0057 | 0.0058 |
| zone_trips_10 | 16 | 6,724.2 | 0.614 | 0.379 | 0.0025 | 0.0025 |
| zone_trips_10 | 64 | 6,243.5 | 0.647 | 0.379 | 0.0026 | 0.0026 |
| trips_100 | 1 | 613.0 | 6.787 | 0.545 | 0.0291 | 0.0318 |
| trips_100 | 4 | 2,240.9 | 1.928 | 0.374 | 0.0100 | 0.0098 |
| trips_100 | 16 | 4,720.2 | 0.902 | 0.338 | 0.0039 | 0.0038 |
| trips_100 | 64 | 6,530.9 | 0.654 | 0.359 | 0.0028 | 0.0023 |
| zone_trips_100 | 1 | 544.4 | 7.380 | 0.878 | 0.0308 | 0.0347 |
| zone_trips_100 | 4 | 1,630.6 | 2.564 | 1.171 | 0.0116 | 0.0127 |
| zone_trips_100 | 16 | 2,473.6 | 1.568 | 1.591 | 0.0078 | 0.0074 |
| zone_trips_100 | 64 | 2,605.4 | 1.202 | 1.547 | 0.0066 | 0.0067 |
| trips_1000 | 1 | 411.0 | 3.878 | 0.958 | 0.0441 | 0.0391 |
| trips_1000 | 4 | 1,058.6 | 2.472 | 1.233 | 0.0193 | 0.0137 |
| trips_1000 | 16 | 1,203.1 | 3.064 | 1.473 | 0.0176 | 0.0121 |
| trips_1000 | 64 | 1,484.5 | 2.656 | 1.491 | 0.0139 | 0.0098 |
| zone_trips_1000 | 1 | 177.4 | 1.558 | 4.875 | 0.1142 | 0.0904 |
| zone_trips_1000 | 4 | 423.5 | 1.323 | 8.212 | 0.0468 | 0.0325 |
| zone_trips_1000 | 16 | 423.4 | 1.656 | 9.440 | 0.0509 | 0.0344 |
| zone_trips_1000 | 64 | 423.1 | 1.724 | 9.458 | 0.0497 | 0.0339 |
| trips_10000 | 1 | 88.5 | 10.602 | 6.751 | 0.2119 | 0.1499 |
| trips_10000 | 4 | 167.5 | 12.384 | 8.218 | 0.1365 | 0.0967 |
| trips_10000 | 16 | 209.1 | 19.288 | 10.478 | 0.1082 | 0.0692 |
| trips_10000 | 64 | 213.2 | 18.710 | 12.172 | 0.1000 | 0.0671 |
| zone_trips_10000 | 1 | 33.8 | 7.175 | 26.781 | 0.5799 | 0.4035 |
| zone_trips_10000 | 4 | 78.2 | 6.512 | 48.156 | 0.2648 | 0.1826 |
| zone_trips_10000 | 16 | 69.6 | 7.608 | 62.185 | 0.3204 | 0.2197 |
| zone_trips_10000 | 64 | 49.9 | 7.520 | 79.826 | 0.3808 | 0.2665 |
| trips_100000 | 1 | 10.5 | 177.749 | 76.766 | 1.7592 | 1.2672 |
| trips_100000 | 4 | 22.9 | 175.483 | 82.935 | 0.8998 | 0.6393 |
| trips_100000 | 16 | 21.6 | 182.111 | 117.243 | 0.8285 | 0.6376 |
| trips_100000 | 64 | 20.0 | 176.937 | 134.034 | 0.8110 | 0.6319 |
| zone_trips_100000 | 1 | 2.6 | 81.195 | 301.387 | 6.0400 | 4.6096 |
| zone_trips_100000 | 4 | 5.9 | 71.290 | 535.050 | 2.5545 | 1.9980 |
| zone_trips_100000 | 16 | 8.2 | 77.086 | 479.724 | 2.2022 | 1.7382 |
| zone_trips_100000 | 64 | 9.8 | 95.650 | 467.972 | 1.9813 | 1.5369 |

CPU over each product's whole part of the run:

| Product | Requests answered | Redis CPU s | OTLP receiver CPU s | Redis + receiver CPU ms a request | PostgreSQL CPU s |
|---|---|---|---|---|---|
| Provisa | 1,078,000 | 9.11 | 7.73 | 0.0156 | 981.3 |
| Hasura | 419,533 | 8.50 | 6.44 | 0.0356 | 909.4 |
| PostGraphile | 476,721 | 8.94 | 8.35 | 0.0363 | 368.9 |
| Constellation | 1,493,154 | 8.69 | 6.52 | 0.0102 | 1259.4 |
| Apollo + Prisma | 189,249 | 25.05 | 30.93 | 0.2958 | 136.2 |

Memory, read after each product's part. A peak is the most the container held since it started, so it carries over from the parts before.

| After | PostgreSQL peak | Redis peak | OTLP receiver peak | Redis now | OTLP receiver now |
|---|---|---|---|---|---|
| Provisa | 7,688.6 MiB | 8.2 MiB | 20.8 MiB | 5.4 MiB | 18.3 MiB |
| Hasura | 10,421.5 MiB | 8.2 MiB | 20.8 MiB | 3.9 MiB | 17.1 MiB |
| PostGraphile | 10,421.5 MiB | 8.2 MiB | 21.1 MiB | 3.9 MiB | 17.3 MiB |
| Constellation | 10,421.5 MiB | 8.2 MiB | 21.1 MiB | 3.7 MiB | 17.0 MiB |
| Apollo + Prisma | 10,421.5 MiB | 8.5 MiB | 22.9 MiB | 3.8 MiB | 19.7 MiB |

- Redis's peak by the end of Provisa's part is 8.2 MiB of its 2 GiB limit.
- PostgreSQL's peak was 7.5 GiB by the end of Provisa's part and 10.2 GiB by the end of Hasura's.

## First compile and mixed workload

- First-compile stream of 200 distinct shapes: Provisa p50 64.5 ms, p95 237.2 ms (2026-12-18, observed: 58.0 ms).
- Mixed workload (internal: not for publication), Provisa: 471.5 requests a second at 3.17 ms of CPU a request (2026-12-18: 451.8 at 5.28 ms). Its idle CPU after the mix had settled was 5.9% of its cpuset, so the extra work ends.

## Open questions

- What Provisa does after a burst of more than 6,000 requests a second with the audit log and telemetry on, which keeps its 4 CPUs busy through the next form's 1-client and 4-client steps. The server log at its run level does not show it; a profile of a worker (py-spy) during the 1-client step after `trips_10`'s 64-client step would.
- Which of `0fd170c056`, `dfdba5d8d7` and `df36d960d9` changed the backlog: a run of `fa27340b82` on this bench (`--product-ref fa27340b82`) would separate the bench's changes from the product's.
