# GraphQL rounds for the HN draft, 2026-12-23 (2 rounds a database: not publishable)

REQ-2396 asks for at least 3 rounds on one VM before a verdict is stated. Each VM here was stopped after
about 4 hours, during its third round, by the cloud-dev front door's cost guard
(`provisa-saas-front-door` service account, `instances.stop`). Main's `terraform/gcp-saas/front-door/cost_guard.py`
exempts a `provisa-bench-*` VM labelled `purpose=bench` with a GCE max run duration and termination
action DELETE (`self_deleting_bench`, 2026-12-19), and these VMs carry all three (7 h max run), so the
front door that ran is older than that exemption. Every verdict below is therefore `undecided` (fewer
than 3 rounds); the figures and intervals are shown for the record. The rounds are rerun once the guard
lets a bench VM live past 4 hours.

## The run

- Harness: `demo/named/perf/bench/timing.sh --stages lean-rounds` (indexed) and `--stages no-index-rounds`
  (`--no-child-index`), `--machine n2-standard-32 --hours 7`, ref `c3815a8e4fd905631eb1f156567230c6307824a9`.
  Each round: `--configuration lean --restarts 0 --modes uncached --compile-shapes 0`, forms `trips_N` and
  `zone_trips_N` for N = 1, 10, 100, 1,000, 10,000, 100,000, at 1, 4, 16 and 64 clients, then the warm mix.
- VMs: one n2-standard-32 Spot VM a database (Intel Cascade Lake, Xeon @ 2.80 GHz, 32 CPUs, 16 physical
  cores), created and deleted by the run: `provisa-bench-timing-20261222-231852` (indexed) and
  `provisa-bench-timing-20261223-011705` (no index). Rounds are compared only within one VM.
- Cores (whole physical cores, each CPU with its sibling): system 0,16; PostgreSQL 1,2,17,18 (2 cores);
  the product timed 3,4,19,20 (2 cores, 4 CPUs; one product runs at a time); Redis and the OTLP receiver
  5,21 (1 core, shared by the two, outside every product cgroup); load generator 6-15,22-31
  (10 cores, 20 CPUs).
- Load generator: its highest share of its own cores at any product's best step was 0.69, on both
  databases; no best step is starred as client-limited.
- Redis: `redis:7.4-alpine`, its own container on CPUs 5,21, memory limit 2 GiB, `--save "" --appendonly no`.
  Used by Provisa; it stays up while each product is timed.
- OTLP receiver: `noop_otlp_receiver.py` on `python:3.12.12-alpine`, on CPUs 5,21 with Redis. A no-op
  receiver, not an OpenTelemetry Collector build. In the lean configuration no product exports telemetry
  to it.
- The mix: 1,304 distinct variable sets a round, the same sequence on every product
  (`{seed}/mixed/{i}`); each drawn value was checked by the same-rows gate on every product before timing.
- Answers: every timed answer had status 200, no `errors`, and the gate's size up to a closing
  `extensions` member (Provisa's REQ-2441 timings vary in width). 0 failed answers on every product, both
  databases. `uncompared` cases are the 100,000-row zone form at 64 clients, where PostGraphile and
  Apollo returned no answer inside the window.
- Raw rounds: `hn-graphql-rounds-2026-12-23/{indexed,no-index}-{1,2}/timing.json.xz` with `cores.json`.
  Tables made with `timing_rounds.py --indexed ... --no-index ...`.

Every figure is the median of the rounds, the lowest and highest in brackets. Each difference is Provisa's figure less the other's with its 95% interval (bootstrap over rounds, each round's answers resampled) and verdict; fewer than 3 rounds on either side is undecided (margin.py).

## Indexed: 2 rounds

### The mix (headline)

Distinct variable sets played a round: 1,304.

| Against | Provisa p50 ms | Other p50 ms | Provisa less other (p50) | Provisa req/s | Other req/s | Provisa less other (rps) |
|---|---|---|---|---|---|---|
| Hasura v2 Community Edition | 2.84 (2.82 to 2.86) | 6.16 (6.07 to 6.26) | -3.32 [-4.38, -2.68] undecided | 90.4 (90.2 to 90.6) | 65.6 (63.7 to 67.5) | +24.8 [+15.6, +35.7] undecided |
| PostGraphile v5 | 2.84 (2.82 to 2.86) | 6.52 (6.19 to 6.86) | -3.68 [-4.71, -2.75] undecided | 90.4 (90.2 to 90.6) | 68.4 (68.1 to 68.7) | +22.0 [+13.1, +31.8] undecided |
| Constellation (Nhost) | 2.84 (2.82 to 2.86) | 5.46 (5.44 to 5.48) | -2.62 [-3.28, -2.00] undecided | 90.4 (90.2 to 90.6) | 70.9 (70.5 to 71.2) | +19.5 [+9.05, +29.8] undecided |
| Apollo Server + Prisma | 2.84 (2.82 to 2.86) | 6.58 (6.44 to 6.72) | -3.73 [-4.24, -3.35] undecided | 90.4 (90.2 to 90.6) | 59.7 (59.2 to 60.2) | +30.7 [+21.1, +40.7] undecided |

### The mix by cell, p50 ms

| Cell | Provisa answers | Provisa | Hasura v2 Community Edition | PostGraphile v5 | Constellation (Nhost) | Apollo Server + Prisma | Provisa less Hasura v2 Community Edition (p50) | Provisa less PostGraphile v5 (p50) | Provisa less Constellation (Nhost) (p50) | Provisa less Apollo Server + Prisma (p50) |
|---|---|---|---|---|---|---|---|---|---|---|
| filter/1 | 436 | 5.82 (5.58 to 6.05) | 6.24 (6.21 to 6.26) | 5.67 (5.56 to 5.78) | 6.01 (5.83 to 6.19) | 6.23 (6.14 to 6.32) | -0.42 [-2.32, +1.01] undecided | +0.15 [-1.45, +1.71] undecided | -0.19 [-2.07, +1.68] undecided | -0.41 [-2.04, +0.89] undecided |
| filter/10 | 264 | 1.43 (1.43 to 1.43) | 11.8 (11.0 to 12.6) | 11.7 (11.1 to 12.4) | 10.6 (9.39 to 11.9) | 3.30 (3.29 to 3.31) | -10.4 [-20.1, -5.49] undecided | -10.3 [-18.4, -5.67] undecided | -9.20 [-19.5, -5.02] undecided | -1.87 [-2.21, -1.64] undecided |
| filter/100 | 158 | 2.27 (2.19 to 2.35) | 33.7 (29.2 to 38.2) | 29.8 (29.5 to 30.1) | 18.9 (10.6 to 27.3) | 8.46 (7.87 to 9.06) | -31.4 [-79.1, -16.0] undecided | -27.6 [-67.1, -14.8] undecided | -16.7 [-68.6, -5.29] undecided | -6.19 [-7.19, -5.03] undecided |
| filter/1000 | 96 | 13.3 (12.8 to 13.9) | 19.4 (17.7 to 21.1) | 20.6 (19.3 to 21.9) | 16.4 (16.3 to 16.4) | 54.8 (54.1 to 55.5) | -6.08 [-11.4, -2.85] undecided | -7.31 [-11.0, -4.55] undecided | -3.02 [-6.35, -0.62] undecided | -41.4 [-44.8, -38.6] undecided |
| filter/10000 | 110 | 77.9 (77.5 to 78.2) | 129 (127 to 132) | 151 (148 to 154) | 117 (113 to 122) | 497 (494 to 501) | -51.4 [-64.8, -33.8] undecided | -73.6 [-92.7, -54.2] undecided | -39.4 [-54.0, -18.5] undecided | -419 [-433, -399] undecided |
| flat/1 | 468 | 0.92 (0.91 to 0.94) | 1.74 (1.70 to 1.77) | 1.76 (1.76 to 1.77) | 1.20 (1.19 to 1.21) | 2.53 (2.51 to 2.54) | -0.82 [-0.88, -0.74] undecided | -0.84 [-0.91, -0.78] undecided | -0.28 [-0.32, -0.22] undecided | -1.61 [-1.81, -1.49] undecided |
| flat/10 | 234 | 0.93 (0.92 to 0.93) | 1.90 (1.86 to 1.95) | 1.87 (1.85 to 1.89) | 1.26 (1.26 to 1.26) | 2.99 (2.80 to 3.18) | -0.98 [-1.07, -0.87] undecided | -0.95 [-1.06, -0.86] undecided | -0.33 [-0.41, -0.27] undecided | -2.06 [-2.39, -1.81] undecided |
| flat/100 | 150 | 1.21 (1.18 to 1.24) | 2.43 (2.38 to 2.48) | 2.73 (2.71 to 2.74) | 1.77 (1.73 to 1.82) | 6.41 (6.36 to 6.47) | -1.22 [-1.35, -1.10] undecided | -1.52 [-1.69, -1.39] undecided | -0.56 [-0.69, -0.46] undecided | -5.20 [-5.55, -4.79] undecided |
| flat/1000 | 104 | 3.04 (3.04 to 3.05) | 8.28 (8.25 to 8.31) | 9.50 (9.32 to 9.68) | 6.15 (6.15 to 6.16) | 47.4 (46.7 to 48.1) | -5.24 [-5.36, -5.13] undecided | -6.46 [-7.44, -5.94] undecided | -3.11 [-3.25, -2.96] undecided | -44.3 [-48.4, -40.0] undecided |
| flat/10000 | 98 | 16.2 (16.0 to 16.4) | 65.9 (64.7 to 67.1) | 80.5 (79.3 to 81.6) | 50.1 (50.0 to 50.2) | 454 (453 to 455) | -49.7 [-51.7, -48.2] undecided | -64.3 [-70.3, -61.9] undecided | -33.9 [-34.5, -33.2] undecided | -438 [-451, -421] undecided |
| join/1 | 486 | 4.45 (4.45 to 4.45) | 5.38 (5.21 to 5.56) | 5.07 (4.87 to 5.27) | 5.08 (4.98 to 5.18) | 7.88 (7.65 to 8.10) | -0.93 [-2.36, +0.31] undecided | -0.62 [-2.04, +0.72] undecided | -0.63 [-1.76, +0.55] undecided | -3.43 [-4.93, -2.19] undecided |
| join/10 | 202 | 19.7 (19.2 to 20.1) | 18.1 (15.1 to 21.0) | 15.4 (15.2 to 15.5) | 20.6 (20.5 to 20.6) | 5.30 (5.15 to 5.45) | +1.59 [-11.5, +11.8] undecided | +4.30 [-10.1, +11.3] undecided | -0.91 [-12.2, +10.2] undecided | +14.4 [+4.26, +21.9] undecided |
| join/100 | 146 | 92.3 (91.8 to 92.8) | 113 (109 to 117) | 72.4 (67.3 to 77.5) | 99.9 (98.9 to 101) | 9.46 (9.31 to 9.61) | -20.6 [-95.2, +81.6] undecided | +19.9 [-69.9, +93.2] undecided | -7.58 [-91.9, +77.6] undecided | +82.8 [+41.2, +162] undecided |
| join/1000 | 144 | 29.0 (28.8 to 29.2) | 33.5 (31.1 to 35.9) | 34.9 (31.8 to 38.1) | 35.2 (32.6 to 37.8) | 60.1 (58.7 to 61.5) | -4.53 [-25.9, +16.2] undecided | -5.95 [-22.9, +14.1] undecided | -6.22 [-25.2, +14.0] undecided | -31.1 [-39.3, -13.5] undecided |
| join/10000 | 104 | 155 (154 to 157) | 157 (151 to 164) | 163 (161 to 165) | 135 (133 to 137) | 476 (476 to 476) | -2.12 [-31.0, +30.9] undecided | -8.15 [-35.9, +19.9] undecided | +20.1 [-8.46, +50.8] undecided | -321 [-350, -284] undecided |

### Volume forms against Hasura v2 Community Edition

| Form | Clients | Provisa p50 ms | Hasura v2 Community Edition p50 ms | Provisa less Hasura v2 Community Edition | Provisa req/s | Hasura v2 Community Edition req/s | Provisa less Hasura v2 Community Edition |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.59 (0.57 to 0.60) | 1.13 (1.12 to 1.15) | -0.55 [-0.57, -0.52] undecided | 1,620 (1,578 to 1,661) | 853 (844 to 862) | +767 [+715, +819] undecided |
| zone_trips_1 | 1 | 0.71 (0.66 to 0.76) | 1.30 (1.29 to 1.30) | -0.59 [-0.64, -0.53] undecided | 1,346 (1,292 to 1,400) | 751 (748 to 754) | +596 [+532, +658] undecided |
| trips_1 | 4 | 0.68 (0.68 to 0.68) | 1.41 (1.40 to 1.41) | -0.72 [-0.74, -0.72] undecided | 5,490 (5,391 to 5,588) | 2,723 (2,722 to 2,724) | +2,767 [+2,627, +2,904] undecided |
| zone_trips_1 | 4 | 0.64 (0.63 to 0.64) | 1.70 (1.70 to 1.71) | -1.07 [-1.10, -1.06] undecided | 5,625 (5,208 to 6,042) | 2,249 (2,239 to 2,260) | +3,376 [+1,882, +5,483] undecided |
| trips_1 | 16 | 1.21 (1.17 to 1.24) | 5.86 (5.74 to 5.98) | -4.65 [-4.82, -4.49] undecided | 11,919 (11,441 to 12,397) | 2,834 (2,664 to 3,003) | +9,085 [+8,437, +9,718] undecided |
| zone_trips_1 | 16 | 1.16 (1.16 to 1.17) | 7.41 (7.11 to 7.71) | -6.24 [-6.56, -5.95] undecided | 11,966 (11,818 to 12,114) | 2,275 (2,061 to 2,489) | +9,691 [+9,300, +10,074] undecided |
| trips_1 | 64 | 3.02 (2.93 to 3.11) | 25.2 (25.0 to 25.3) | -22.1 [-22.4, -21.9] undecided | 16,963 (15,689 to 18,237) | 2,480 (2,470 to 2,490) | +14,483 [+12,265, +15,969] undecided |
| zone_trips_1 | 64 | 3.04 (2.83 to 3.24) | 31.1 (30.8 to 31.3) | -28.0 [-28.5, -27.6] undecided | 17,320 (16,697 to 17,942) | 2,011 (1,995 to 2,026) | +15,309 [+13,714, +16,420] undecided |
| trips_10 | 1 | 0.77 (0.76 to 0.78) | 1.23 (1.23 to 1.23) | -0.46 [-0.47, -0.44] undecided | 1,232 (1,216 to 1,249) | 792 (790 to 793) | +441 [+416, +464] undecided |
| zone_trips_10 | 1 | 0.78 (0.77 to 0.78) | 1.45 (1.44 to 1.46) | -0.68 [-0.69, -0.66] undecided | 1,214 (1,184 to 1,244) | 671 (667 to 675) | +543 [+505, +582] undecided |
| trips_10 | 4 | 0.69 (0.69 to 0.69) | 1.50 (1.50 to 1.51) | -0.81 [-0.83, -0.81] undecided | 5,300 (5,121 to 5,480) | 2,547 (2,539 to 2,556) | +2,753 [+2,552, +2,970] undecided |
| zone_trips_10 | 4 | 0.75 (0.74 to 0.76) | 1.85 (1.85 to 1.86) | -1.10 [-1.13, -1.09] undecided | 5,094 (5,034 to 5,155) | 2,080 (2,079 to 2,081) | +3,015 [+2,939, +3,091] undecided |
| trips_10 | 16 | 1.31 (1.29 to 1.34) | 6.43 (6.38 to 6.48) | -5.12 [-5.20, -5.02] undecided | 10,568 (10,340 to 10,795) | 2,483 (2,463 to 2,502) | +8,085 [+7,746, +8,411] undecided |
| zone_trips_10 | 16 | 1.30 (1.28 to 1.33) | 8.13 (8.08 to 8.19) | -6.83 [-6.90, -6.74] undecided | 10,947 (10,934 to 10,959) | 1,962 (1,958 to 1,967) | +8,984 [+8,850, +9,142] undecided |
| trips_10 | 64 | 3.34 (3.05 to 3.62) | 27.4 (27.2 to 27.5) | -24.1 [-24.4, -23.6] undecided | 15,655 (15,187 to 16,122) | 2,279 (2,271 to 2,288) | +13,375 [+11,911, +14,314] undecided |
| zone_trips_10 | 64 | 4.05 (4.02 to 4.08) | 34.1 (33.9 to 34.4) | -30.1 [-30.4, -29.8] undecided | 15,321 (15,168 to 15,473) | 1,834 (1,823 to 1,846) | +13,486 [+13,220, +13,759] undecided |
| trips_100 | 1 | 0.93 (0.93 to 0.93) | 1.54 (1.53 to 1.55) | -0.61 [-0.62, -0.60] undecided | 1,020 (1,009 to 1,030) | 630 (626 to 634) | +390 [+372, +407] undecided |
| zone_trips_100 | 1 | 1.29 (1.28 to 1.30) | 2.24 (2.23 to 2.24) | -0.95 [-0.97, -0.93] undecided | 760 (757 to 764) | 438 (438 to 439) | +322 [+317, +327] undecided |
| trips_100 | 4 | 0.95 (0.95 to 0.96) | 1.89 (1.88 to 1.90) | -0.94 [-0.96, -0.92] undecided | 4,023 (4,013 to 4,033) | 2,054 (2,039 to 2,068) | +1,970 [+1,931, +2,005] undecided |
| zone_trips_100 | 4 | 1.70 (1.70 to 1.70) | 2.83 (2.82 to 2.83) | -1.13 [-1.16, -1.11] undecided | 2,322 (2,310 to 2,335) | 1,374 (1,371 to 1,377) | +949 [+925, +971] undecided |
| trips_100 | 16 | 2.20 (2.18 to 2.22) | 6.59 (6.50 to 6.67) | -4.39 [-4.49, -4.23] undecided | 6,630 (6,564 to 6,696) | 2,586 (2,531 to 2,640) | +4,044 [+3,896, +4,191] undecided |
| zone_trips_100 | 16 | 4.88 (4.87 to 4.89) | 6.61 (6.58 to 6.64) | -1.72 [-1.79, -1.53] undecided | 2,891 (2,885 to 2,897) | 2,235 (2,225 to 2,244) | +657 [+609, +701] undecided |
| trips_100 | 64 | 7.44 (7.39 to 7.49) | 30.0 (29.7 to 30.2) | -22.5 [-22.8, -22.1] undecided | 7,922 (7,899 to 7,944) | 2,090 (2,078 to 2,103) | +5,831 [+5,703, +5,939] undecided |
| zone_trips_100 | 64 | 19.7 (19.4 to 20.0) | 38.7 (38.0 to 39.5) | -19.0 [-19.6, -17.2] undecided | 2,869 (2,859 to 2,878) | 1,628 (1,598 to 1,658) | +1,241 [+1,181, +1,303] undecided |
| trips_1000 | 1 | 2.13 (2.12 to 2.14) | 5.35 (5.34 to 5.36) | -3.22 [-3.25, -3.20] undecided | 448 (444 to 452) | 184 (184 to 184) | +264 [+259, +269] undecided |
| zone_trips_1000 | 1 | 4.96 (4.95 to 4.98) | 9.15 (9.04 to 9.27) | -4.19 [-4.32, -4.06] undecided | 199 (198 to 200) | 108 (107 to 110) | +90.6 [+88.5, +92.8] undecided |
| trips_1000 | 4 | 3.37 (3.16 to 3.58) | 7.47 (7.31 to 7.63) | -4.10 [-4.45, -3.73] undecided | 1,138 (1,038 to 1,238) | 533 (523 to 544) | +605 [+493, +717] undecided |
| zone_trips_1000 | 4 | 8.71 (8.65 to 8.77) | 13.1 (13.1 to 13.1) | -4.42 [-4.58, -4.33] undecided | 451 (445 to 457) | 301 (300 to 302) | +150 [+142, +158] undecided |
| trips_1000 | 16 | 8.85 (8.83 to 8.88) | 19.9 (19.9 to 19.9) | -11.0 [-11.3, -10.8] undecided | 1,790 (1,771 to 1,808) | 793 (791 to 795) | +997 [+965, +1,030] undecided |
| zone_trips_1000 | 16 | 34.8 (33.6 to 36.0) | 51.9 (51.7 to 52.0) | -17.1 [-18.6, -15.5] undecided | 442 (442 to 442) | 312 (311 to 313) | +130 [+126, +134] undecided |
| trips_1000 | 64 | 30.9 (29.8 to 32.0) | 72.7 (71.9 to 73.5) | -41.8 [-44.6, -40.1] undecided | 1,931 (1,920 to 1,941) | 796 (790 to 801) | +1,135 [+1,108, +1,163] undecided |
| zone_trips_1000 | 64 | 144 (138 to 150) | 185 (175 to 194) | -40.3 [-56.0, -22.4] undecided | 440 (440 to 440) | 311 (311 to 311) | +129 [+124, +135] undecided |
| trips_10000 | 1 | 10.1 (9.91 to 10.3) | 41.9 (41.7 to 42.1) | -31.8 [-32.2, -31.4] undecided | 92.6 (88.9 to 96.4) | 23.8 (23.6 to 23.9) | +68.9 [+64.6, +72.9] undecided |
| zone_trips_10000 | 1 | 28.5 (28.3 to 28.8) | 151 (147 to 155) | -122 [-127, -118] undecided | 34.8 (34.5 to 35.1) | 6.62 (6.50 to 6.75) | +28.2 [+27.7, +28.6] undecided |
| trips_10000 | 4 | 20.7 (18.3 to 23.1) | 61.0 (59.6 to 62.3) | -40.3 [-44.0, -36.4] undecided | 194 (185 to 203) | 66.8 (65.4 to 68.2) | +127 [+116, +139] undecided |
| zone_trips_10000 | 4 | 49.5 (49.4 to 49.6) | 237 (235 to 238) | -187 [-190, -184] undecided | 79.4 (79.2 to 79.5) | 16.7 (16.4 to 17.0) | +62.7 [+62.2, +63.2] undecided |
| trips_10000 | 16 | 72.0 (67.6 to 76.4) | 195 (194 to 197) | -123 [-134, -115] undecided | 232 (231 to 234) | 82.7 (81.8 to 83.6) | +150 [+147, +153] undecided |
| zone_trips_10000 | 16 | 162 (156 to 169) | 863 (775 to 951) | -701 [-1,012, -434] undecided | 72.6 (72.0 to 73.1) | 17.6 (17.2 to 17.9) | +55.0 [+52.2, +57.5] undecided |
| trips_10000 | 64 | 299 (266 to 333) | 730 (725 to 734) | -431 [-478, -387] undecided | 230 (230 to 230) | 83.1 (82.9 to 83.4) | +147 [+145, +150] undecided |
| zone_trips_10000 | 64 | 930 (910 to 951) | 2,722 (2,472 to 2,972) | -1,792 [-2,103, -1,499] undecided | 54.9 (54.8 to 55.1) | 18.6 (17.2 to 20.0) | +36.3 [+33.5, +39.1] undecided |
| trips_100000 | 1 | 86.5 (86.4 to 86.6) | 402 (400 to 405) | -316 [-319, -312] undecided | 11.4 (11.4 to 11.5) | 2.50 (2.50 to 2.50) | +8.94 [+8.80, +9.05] undecided |
| zone_trips_100000 | 1 | 363 (363 to 364) | 552 (550 to 553) | -188 [-195, -185] undecided | 2.75 (2.75 to 2.75) | 1.88 (1.88 to 1.88) | +0.88 [+0.86, +0.89] undecided |
| trips_100000 | 4 | 210 (168 to 253) | 611 (581 to 641) | -400 [-479, -323] undecided | 21.0 (20.5 to 21.5) | 6.94 (6.62 to 7.25) | +14.1 [+12.9, +15.4] undecided |
| zone_trips_100000 | 4 | 651 (644 to 658) | 884 (847 to 922) | -233 [-277, -164] undecided | 6.12 (6.00 to 6.25) | 4.50 (4.25 to 4.75) | +1.62 [+1.23, +2.01] undecided |
| trips_100000 | 16 | 623 (580 to 665) | 1,879 (1,784 to 1,975) | -1,257 [-1,561, -1,082] undecided | 22.0 (20.5 to 23.5) | 8.25 (8.25 to 8.25) | +13.8 [+10.7, +16.3] undecided |
| zone_trips_100000 | 16 | 1,539 (1,530 to 1,547) | 3,139 (2,972 to 3,306) | -1,600 [-1,910, -993] undecided | 8.50 (8.25 to 8.75) | 5.25 (5.25 to 5.25) | +3.25 [+2.62, +3.88] undecided |
| trips_100000 | 64 | 3,288 (3,202 to 3,374) | 6,935 (6,927 to 6,942) | -3,647 [-4,361, -3,424] undecided | 20.6 (20.2 to 21.0) | 7.19 (7.00 to 7.38) | +13.4 [+12.5, +14.4] undecided |
| zone_trips_100000 | 64 | 5,299 (4,481 to 6,117) | 6,550 (4,270 to 8,829) | -1,251 [-4,719, +749] undecided | 8.44 (8.25 to 8.62) | 3.75 (2.50 to 5.00) | +4.69 [+3.08, +6.33] undecided |

### Volume forms against PostGraphile v5

| Form | Clients | Provisa p50 ms | PostGraphile v5 p50 ms | Provisa less PostGraphile v5 | Provisa req/s | PostGraphile v5 req/s | Provisa less PostGraphile v5 |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.59 (0.57 to 0.60) | 0.89 (0.87 to 0.90) | -0.30 [-0.33, -0.27] undecided | 1,620 (1,578 to 1,661) | 1,073 (1,054 to 1,092) | +547 [+485, +609] undecided |
| zone_trips_1 | 1 | 0.71 (0.66 to 0.76) | 1.02 (1.01 to 1.02) | -0.31 [-0.36, -0.26] undecided | 1,346 (1,292 to 1,400) | 937 (934 to 940) | +410 [+341, +473] undecided |
| trips_1 | 4 | 0.68 (0.68 to 0.68) | 1.16 (1.15 to 1.17) | -0.48 [-0.50, -0.46] undecided | 5,490 (5,391 to 5,588) | 3,198 (3,153 to 3,244) | +2,291 [+2,130, +2,447] undecided |
| zone_trips_1 | 4 | 0.64 (0.63 to 0.64) | 1.28 (1.27 to 1.28) | -0.64 [-0.65, -0.64] undecided | 5,625 (5,208 to 6,042) | 2,968 (2,960 to 2,976) | +2,657 [+1,219, +4,756] undecided |
| trips_1 | 16 | 1.21 (1.17 to 1.24) | 2.21 (2.20 to 2.22) | -1.00 [-1.04, -0.93] undecided | 11,919 (11,441 to 12,397) | 6,699 (6,676 to 6,723) | +5,220 [+4,630, +5,818] undecided |
| zone_trips_1 | 16 | 1.16 (1.16 to 1.17) | 2.72 (2.66 to 2.79) | -1.56 [-1.68, -1.49] undecided | 11,966 (11,818 to 12,114) | 5,491 (5,398 to 5,584) | +6,475 [+6,160, +6,793] undecided |
| trips_1 | 64 | 3.02 (2.93 to 3.11) | 8.64 (8.45 to 8.82) | -5.62 [-5.97, -5.34] undecided | 16,963 (15,689 to 18,237) | 6,874 (6,712 to 7,036) | +10,089 [+7,821, +11,680] undecided |
| zone_trips_1 | 64 | 3.04 (2.83 to 3.24) | 10.5 (10.4 to 10.6) | -7.47 [-7.91, -7.19] undecided | 17,320 (16,697 to 17,942) | 5,777 (5,770 to 5,784) | +11,543 [+9,944, +12,717] undecided |
| trips_10 | 1 | 0.77 (0.76 to 0.78) | 0.96 (0.96 to 0.97) | -0.19 [-0.21, -0.18] undecided | 1,232 (1,216 to 1,249) | 988 (985 to 992) | +244 [+217, +267] undecided |
| zone_trips_10 | 1 | 0.78 (0.77 to 0.78) | 1.15 (1.12 to 1.19) | -0.38 [-0.42, -0.34] undecided | 1,214 (1,184 to 1,244) | 832 (808 to 856) | +381 [+326, +436] undecided |
| trips_10 | 4 | 0.69 (0.69 to 0.69) | 1.26 (1.25 to 1.26) | -0.57 [-0.58, -0.56] undecided | 5,300 (5,121 to 5,480) | 3,010 (3,007 to 3,012) | +2,291 [+2,094, +2,508] undecided |
| zone_trips_10 | 4 | 0.75 (0.74 to 0.76) | 1.46 (1.44 to 1.48) | -0.71 [-0.75, -0.67] undecided | 5,094 (5,034 to 5,155) | 2,591 (2,543 to 2,638) | +2,504 [+2,396, +2,608] undecided |
| trips_10 | 16 | 1.31 (1.29 to 1.34) | 2.63 (2.61 to 2.64) | -1.31 [-1.40, -1.26] undecided | 10,568 (10,340 to 10,795) | 5,554 (5,529 to 5,579) | +5,014 [+4,695, +5,345] undecided |
| zone_trips_10 | 16 | 1.30 (1.28 to 1.33) | 3.17 (3.00 to 3.33) | -1.87 [-2.08, -1.65] undecided | 10,947 (10,934 to 10,959) | 4,777 (4,534 to 5,020) | +6,170 [+5,836, +6,527] undecided |
| trips_10 | 64 | 3.34 (3.05 to 3.62) | 10.7 (10.6 to 10.8) | -7.36 [-7.90, -7.08] undecided | 15,655 (15,187 to 16,122) | 5,638 (5,590 to 5,686) | +10,016 [+8,665, +11,065] undecided |
| zone_trips_10 | 64 | 4.05 (4.02 to 4.08) | 12.1 (12.1 to 12.1) | -8.06 [-8.26, -8.00] undecided | 15,321 (15,168 to 15,473) | 5,071 (5,048 to 5,094) | +10,250 [+9,985, +10,519] undecided |
| trips_100 | 1 | 0.93 (0.93 to 0.93) | 1.66 (1.64 to 1.68) | -0.73 [-0.75, -0.71] undecided | 1,020 (1,009 to 1,030) | 571 (566 to 576) | +448 [+430, +466] undecided |
| zone_trips_100 | 1 | 1.29 (1.28 to 1.30) | 2.15 (2.15 to 2.15) | -0.87 [-0.88, -0.85] undecided | 760 (757 to 764) | 452 (451 to 453) | +308 [+303, +313] undecided |
| trips_100 | 4 | 0.95 (0.95 to 0.96) | 2.36 (2.35 to 2.36) | -1.40 [-1.42, -1.39] undecided | 4,023 (4,013 to 4,033) | 1,597 (1,594 to 1,599) | +2,427 [+2,395, +2,455] undecided |
| zone_trips_100 | 4 | 1.70 (1.70 to 1.70) | 2.76 (2.74 to 2.77) | -1.05 [-1.09, -1.03] undecided | 2,322 (2,310 to 2,335) | 1,384 (1,378 to 1,389) | +939 [+915, +963] undecided |
| trips_100 | 16 | 2.20 (2.18 to 2.22) | 6.93 (6.87 to 6.99) | -4.73 [-4.89, -4.58] undecided | 6,630 (6,564 to 6,696) | 2,117 (2,116 to 2,117) | +4,513 [+4,376, +4,639] undecided |
| zone_trips_100 | 16 | 4.88 (4.87 to 4.89) | 6.61 (6.60 to 6.63) | -1.73 [-1.71, -1.53] undecided | 2,891 (2,885 to 2,897) | 2,273 (2,267 to 2,279) | +618 [+570, +661] undecided |
| trips_100 | 64 | 7.44 (7.39 to 7.49) | 29.3 (29.1 to 29.5) | -21.8 [-22.4, -21.4] undecided | 7,922 (7,899 to 7,944) | 2,154 (2,143 to 2,166) | +5,767 [+5,662, +5,874] undecided |
| zone_trips_100 | 64 | 19.7 (19.4 to 20.0) | 28.1 (28.0 to 28.1) | -8.39 [-8.65, -7.21] undecided | 2,869 (2,859 to 2,878) | 2,317 (2,301 to 2,333) | +552 [+499, +604] undecided |
| trips_1000 | 1 | 2.13 (2.12 to 2.14) | 7.78 (7.73 to 7.83) | -5.65 [-5.72, -5.58] undecided | 448 (444 to 452) | 124 (123 to 126) | +324 [+318, +329] undecided |
| zone_trips_1000 | 1 | 4.96 (4.95 to 4.98) | 10.9 (10.8 to 11.0) | -5.93 [-6.08, -5.77] undecided | 199 (198 to 200) | 91.1 (90.0 to 92.2) | +108 [+106, +110] undecided |
| trips_1000 | 4 | 3.37 (3.16 to 3.58) | 14.2 (14.1 to 14.3) | -10.8 [-11.1, -10.5] undecided | 1,138 (1,038 to 1,238) | 274 (273 to 275) | +864 [+760, +971] undecided |
| zone_trips_1000 | 4 | 8.71 (8.65 to 8.77) | 14.0 (13.3 to 14.8) | -5.30 [-6.19, -4.47] undecided | 451 (445 to 457) | 268 (260 to 276) | +182 [+168, +197] undecided |
| trips_1000 | 16 | 8.85 (8.83 to 8.88) | 54.6 (54.6 to 54.6) | -45.7 [-45.8, -45.4] undecided | 1,790 (1,771 to 1,808) | 284 (283 to 285) | +1,506 [+1,475, +1,536] undecided |
| zone_trips_1000 | 16 | 34.8 (33.6 to 36.0) | 48.2 (47.4 to 48.9) | -13.4 [-15.6, -11.4] undecided | 442 (442 to 442) | 321 (320 to 322) | +120 [+116, +125] undecided |
| trips_1000 | 64 | 30.9 (29.8 to 32.0) | 238 (238 to 238) | -207 [-210, -205] undecided | 1,931 (1,920 to 1,941) | 264 (264 to 264) | +1,667 [+1,642, +1,693] undecided |
| zone_trips_1000 | 64 | 144 (138 to 150) | 216 (211 to 221) | -71.7 [-82.5, -60.5] undecided | 440 (440 to 440) | 288 (286 to 290) | +152 [+146, +157] undecided |
| trips_10000 | 1 | 10.1 (9.91 to 10.3) | 69.9 (69.6 to 70.3) | -59.8 [-60.6, -59.2] undecided | 92.6 (88.9 to 96.4) | 13.6 (13.5 to 13.8) | +79.0 [+74.8, +83.1] undecided |
| zone_trips_10000 | 1 | 28.5 (28.3 to 28.8) | 161 (161 to 161) | -133 [-134, -132] undecided | 34.8 (34.5 to 35.1) | 6.06 (6.00 to 6.12) | +28.8 [+28.4, +29.1] undecided |
| trips_10000 | 4 | 20.7 (18.3 to 23.1) | 143 (143 to 144) | -123 [-126, -120] undecided | 194 (185 to 203) | 26.9 (26.9 to 27.0) | +167 [+156, +178] undecided |
| zone_trips_10000 | 4 | 49.5 (49.4 to 49.6) | 218 (212 to 223) | -168 [-175, -160] undecided | 79.4 (79.2 to 79.5) | 18.0 (17.6 to 18.4) | +61.4 [+60.7, +62.0] undecided |
| trips_10000 | 16 | 72.0 (67.6 to 76.4) | 585 (580 to 591) | -513 [-540, -501] undecided | 232 (231 to 234) | 26.9 (26.6 to 27.1) | +206 [+203, +209] undecided |
| zone_trips_10000 | 16 | 162 (156 to 169) | 720 (716 to 723) | -557 [-592, -489] undecided | 72.6 (72.0 to 73.1) | 22.4 (22.0 to 22.8) | +50.2 [+47.7, +53.0] undecided |
| trips_10000 | 64 | 299 (266 to 333) | 1,504 (1,503 to 1,505) | -1,205 [-1,278, -1,133] undecided | 230 (230 to 230) | 27.4 (27.2 to 27.6) | +203 [+200, +206] undecided |
| zone_trips_10000 | 64 | 930 (910 to 951) | 2,599 (2,540 to 2,659) | -1,669 [-1,804, -1,509] undecided | 54.9 (54.8 to 55.1) | 25.3 (25.2 to 25.4) | +29.6 [+27.6, +31.7] undecided |
| trips_100000 | 1 | 86.5 (86.4 to 86.6) | 753 (751 to 755) | -666 [-676, -649] undecided | 11.4 (11.4 to 11.5) | 1.38 (1.38 to 1.38) | +10.1 [+9.93, +10.2] undecided |
| zone_trips_100000 | 1 | 363 (363 to 364) | 869 (853 to 885) | -506 [-529, -483] undecided | 2.75 (2.75 to 2.75) | 1.12 (1.12 to 1.12) | +1.62 [+1.61, +1.64] undecided |
| trips_100000 | 4 | 210 (168 to 253) | 1,514 (1,511 to 1,518) | -1,304 [-1,375, -1,255] undecided | 21.0 (20.5 to 21.5) | 2.50 (2.50 to 2.50) | +18.5 [+17.3, +20.0] undecided |
| zone_trips_100000 | 4 | 651 (644 to 658) | 1,451 (1,434 to 1,468) | -800 [-864, -719] undecided | 6.12 (6.00 to 6.25) | 2.75 (2.62 to 2.88) | +3.38 [+3.08, +3.67] undecided |
| trips_100000 | 16 | 623 (580 to 665) | 5,123 (4,920 to 5,325) | -4,500 [-6,232, -2,713] undecided | 22.0 (20.5 to 23.5) | 2.12 (1.88 to 2.38) | +19.9 [+16.9, +22.3] undecided |
| zone_trips_100000 | 16 | 1,539 (1,530 to 1,547) | 6,687 (6,675 to 6,700) | -5,149 [-5,206, -3,607] undecided | 8.50 (8.25 to 8.75) | 2.69 (2.62 to 2.75) | +5.81 [+5.11, +6.49] undecided |
| trips_100000 | 64 | 3,288 (3,202 to 3,374) | 6,447 (6,296 to 6,597) | -3,159 [-4,319, -1,940] undecided | 20.6 (20.2 to 21.0) | 1.62 (1.50 to 1.75) | +19.0 [+18.2, +20.1] undecided |
| zone_trips_100000 | 64 | - | - | PostGraphile v5: no answer ended in a round's window: uncompared | - | - | PostGraphile v5: no answer ended in a round's window: uncompared |

### Volume forms against Constellation (Nhost)

| Form | Clients | Provisa p50 ms | Constellation (Nhost) p50 ms | Provisa less Constellation (Nhost) | Provisa req/s | Constellation (Nhost) req/s | Provisa less Constellation (Nhost) |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.59 (0.57 to 0.60) | 0.80 (0.78 to 0.82) | -0.21 [-0.24, -0.18] undecided | 1,620 (1,578 to 1,661) | 1,201 (1,172 to 1,229) | +419 [+348, +491] undecided |
| zone_trips_1 | 1 | 0.71 (0.66 to 0.76) | 0.84 (0.82 to 0.85) | -0.13 [-0.18, -0.06] undecided | 1,346 (1,292 to 1,400) | 1,154 (1,136 to 1,172) | +192 [+116, +267] undecided |
| trips_1 | 4 | 0.68 (0.68 to 0.68) | 0.95 (0.95 to 0.96) | -0.27 [-0.28, -0.26] undecided | 5,490 (5,391 to 5,588) | 3,990 (3,958 to 4,023) | +1,499 [+1,338, +1,648] undecided |
| zone_trips_1 | 4 | 0.64 (0.63 to 0.64) | 1.03 (1.03 to 1.03) | -0.39 [-0.40, -0.39] undecided | 5,625 (5,208 to 6,042) | 3,703 (3,698 to 3,707) | +1,922 [+461, +3,975] undecided |
| trips_1 | 16 | 1.21 (1.17 to 1.24) | 1.16 (1.15 to 1.16) | +0.05 [+0.01, +0.12] undecided | 11,919 (11,441 to 12,397) | 12,618 (12,586 to 12,651) | -700 [-1,311, -109] undecided |
| zone_trips_1 | 16 | 1.16 (1.16 to 1.17) | 1.29 (1.28 to 1.30) | -0.12 [-0.14, -0.10] undecided | 11,966 (11,818 to 12,114) | 11,348 (11,259 to 11,436) | +618 [+329, +906] undecided |
| trips_1 | 64 | 3.02 (2.93 to 3.11) | 3.25 (3.23 to 3.27) | -0.23 [-0.38, -0.06] undecided | 16,963 (15,689 to 18,237) | 17,231 (17,146 to 17,316) | -268 [-2,724, +1,284] undecided |
| zone_trips_1 | 64 | 3.04 (2.83 to 3.24) | 3.79 (3.76 to 3.82) | -0.76 [-1.08, -0.51] undecided | 17,320 (16,697 to 17,942) | 14,799 (14,710 to 14,888) | +2,521 [+947, +3,632] undecided |
| trips_10 | 1 | 0.77 (0.76 to 0.78) | 0.85 (0.83 to 0.86) | -0.07 [-0.10, -0.04] undecided | 1,232 (1,216 to 1,249) | 1,142 (1,116 to 1,169) | +89.9 [+43.0, +136] undecided |
| zone_trips_10 | 1 | 0.78 (0.77 to 0.78) | 0.93 (0.93 to 0.94) | -0.16 [-0.17, -0.15] undecided | 1,214 (1,184 to 1,244) | 1,032 (1,028 to 1,036) | +182 [+141, +220] undecided |
| trips_10 | 4 | 0.69 (0.69 to 0.69) | 0.99 (0.99 to 0.99) | -0.30 [-0.30, -0.29] undecided | 5,300 (5,121 to 5,480) | 3,864 (3,861 to 3,867) | +1,437 [+1,239, +1,658] undecided |
| zone_trips_10 | 4 | 0.75 (0.74 to 0.76) | 1.13 (1.13 to 1.14) | -0.38 [-0.41, -0.36] undecided | 5,094 (5,034 to 5,155) | 3,386 (3,370 to 3,402) | +1,709 [+1,626, +1,796] undecided |
| trips_10 | 16 | 1.31 (1.29 to 1.34) | 1.20 (1.20 to 1.20) | +0.11 [+0.08, +0.18] undecided | 10,568 (10,340 to 10,795) | 12,273 (12,231 to 12,314) | -1,705 [-2,057, -1,357] undecided |
| zone_trips_10 | 16 | 1.30 (1.28 to 1.33) | 1.59 (1.59 to 1.60) | -0.29 [-0.33, -0.24] undecided | 10,947 (10,934 to 10,959) | 9,453 (9,446 to 9,460) | +1,494 [+1,326, +1,647] undecided |
| trips_10 | 64 | 3.34 (3.05 to 3.62) | 3.45 (3.42 to 3.48) | -0.11 [-0.39, +0.25] undecided | 15,655 (15,187 to 16,122) | 16,317 (16,167 to 16,468) | -663 [-2,165, +377] undecided |
| zone_trips_10 | 64 | 4.05 (4.02 to 4.08) | 5.52 (5.49 to 5.54) | -1.47 [-1.60, -1.41] undecided | 15,321 (15,168 to 15,473) | 11,075 (11,026 to 11,123) | +4,246 [+3,967, +4,529] undecided |
| trips_100 | 1 | 0.93 (0.93 to 0.93) | 1.12 (1.10 to 1.14) | -0.19 [-0.22, -0.17] undecided | 1,020 (1,009 to 1,030) | 868 (852 to 885) | +151 [+123, +179] undecided |
| zone_trips_100 | 1 | 1.29 (1.28 to 1.30) | 1.70 (1.67 to 1.72) | -0.41 [-0.45, -0.37] undecided | 760 (757 to 764) | 574 (564 to 584) | +186 [+173, +200] undecided |
| trips_100 | 4 | 0.95 (0.95 to 0.96) | 1.32 (1.31 to 1.34) | -0.37 [-0.41, -0.35] undecided | 4,023 (4,013 to 4,033) | 2,893 (2,854 to 2,933) | +1,130 [+1,067, +1,186] undecided |
| zone_trips_100 | 4 | 1.70 (1.70 to 1.70) | 2.37 (2.30 to 2.45) | -0.67 [-0.79, -0.59] undecided | 2,322 (2,310 to 2,335) | 1,668 (1,612 to 1,723) | +655 [+584, +727] undecided |
| trips_100 | 16 | 2.20 (2.18 to 2.22) | 2.41 (2.40 to 2.43) | -0.21 [-0.25, -0.11] undecided | 6,630 (6,564 to 6,696) | 6,399 (6,354 to 6,444) | +231 [+82.9, +370] undecided |
| zone_trips_100 | 16 | 4.88 (4.87 to 4.89) | 6.88 (6.75 to 7.01) | -2.00 [-2.13, -1.72] undecided | 2,891 (2,885 to 2,897) | 2,241 (2,211 to 2,272) | +650 [+589, +713] undecided |
| trips_100 | 64 | 7.44 (7.39 to 7.49) | 9.21 (9.12 to 9.30) | -1.77 [-1.96, -1.49] undecided | 7,922 (7,899 to 7,944) | 6,853 (6,786 to 6,920) | +1,069 [+909, +1,209] undecided |
| zone_trips_100 | 64 | 19.7 (19.4 to 20.0) | 28.6 (28.4 to 28.9) | -8.96 [-9.07, -7.55] undecided | 2,869 (2,859 to 2,878) | 2,227 (2,201 to 2,254) | +641 [+584, +704] undecided |
| trips_1000 | 1 | 2.13 (2.12 to 2.14) | 3.72 (3.63 to 3.81) | -1.59 [-1.69, -1.49] undecided | 448 (444 to 452) | 263 (258 to 268) | +185 [+176, +195] undecided |
| zone_trips_1000 | 1 | 4.96 (4.95 to 4.98) | 7.66 (7.53 to 7.80) | -2.70 [-2.85, -2.55] undecided | 199 (198 to 200) | 130 (128 to 132) | +69.5 [+66.6, +72.4] undecided |
| trips_1000 | 4 | 3.37 (3.16 to 3.58) | 5.63 (5.43 to 5.82) | -2.25 [-2.67, -1.87] undecided | 1,138 (1,038 to 1,238) | 703 (681 to 725) | +435 [+313, +558] undecided |
| zone_trips_1000 | 4 | 8.71 (8.65 to 8.77) | 12.8 (12.7 to 13.0) | -4.13 [-4.38, -3.89] undecided | 451 (445 to 457) | 307 (299 to 314) | +144 [+130, +158] undecided |
| trips_1000 | 16 | 8.85 (8.83 to 8.88) | 20.3 (20.1 to 20.4) | -11.4 [-11.7, -11.2] undecided | 1,790 (1,771 to 1,808) | 786 (780 to 792) | +1,004 [+972, +1,038] undecided |
| zone_trips_1000 | 16 | 34.8 (33.6 to 36.0) | 51.6 (51.5 to 51.7) | -16.8 [-18.3, -15.3] undecided | 442 (442 to 442) | 312 (311 to 312) | +130 [+126, +134] undecided |
| trips_1000 | 64 | 30.9 (29.8 to 32.0) | 80.6 (79.5 to 81.8) | -49.8 [-52.1, -47.5] undecided | 1,931 (1,920 to 1,941) | 787 (786 to 789) | +1,143 [+1,118, +1,169] undecided |
| zone_trips_1000 | 64 | 144 (138 to 150) | 203 (201 to 205) | -59.0 [-66.5, -50.0] undecided | 440 (440 to 440) | 312 (311 to 312) | +129 [+125, +132] undecided |
| trips_10000 | 1 | 10.1 (9.91 to 10.3) | 29.0 (28.9 to 29.1) | -18.9 [-19.3, -18.6] undecided | 92.6 (88.9 to 96.4) | 34.0 (33.9 to 34.1) | +58.6 [+54.4, +62.7] undecided |
| zone_trips_10000 | 1 | 28.5 (28.3 to 28.8) | 133 (132 to 134) | -105 [-106, -104] undecided | 34.8 (34.5 to 35.1) | 7.44 (7.38 to 7.50) | +27.4 [+27.0, +27.8] undecided |
| trips_10000 | 4 | 20.7 (18.3 to 23.1) | 50.2 (50.0 to 50.4) | -29.5 [-32.1, -26.9] undecided | 194 (185 to 203) | 79.1 (78.6 to 79.5) | +115 [+104, +126] undecided |
| zone_trips_10000 | 4 | 49.5 (49.4 to 49.6) | 230 (229 to 231) | -181 [-182, -179] undecided | 79.4 (79.2 to 79.5) | 17.1 (17.0 to 17.2) | +62.2 [+61.9, +62.6] undecided |
| trips_10000 | 16 | 72.0 (67.6 to 76.4) | 205 (203 to 207) | -133 [-146, -123] undecided | 232 (231 to 234) | 80.3 (80.2 to 80.4) | +152 [+150, +155] undecided |
| zone_trips_10000 | 16 | 162 (156 to 169) | 1,184 (1,092 to 1,276) | -1,021 [-1,134, -318] undecided | 72.6 (72.0 to 73.1) | 17.9 (17.5 to 18.4) | +54.6 [+51.6, +57.5] undecided |
| trips_10000 | 64 | 299 (266 to 333) | 800 (779 to 822) | -501 [-555, -454] undecided | 230 (230 to 230) | 79.4 (79.1 to 79.6) | +151 [+149, +153] undecided |
| zone_trips_10000 | 64 | 930 (910 to 951) | 3,453 (3,395 to 3,510) | -2,522 [-2,669, -2,361] undecided | 54.9 (54.8 to 55.1) | 18.0 (17.9 to 18.1) | +36.9 [+34.8, +39.0] undecided |
| trips_100000 | 1 | 86.5 (86.4 to 86.6) | 277 (277 to 278) | -191 [-193, -190] undecided | 11.4 (11.4 to 11.5) | 3.56 (3.50 to 3.62) | +7.88 [+7.71, +8.01] undecided |
| zone_trips_100000 | 1 | 363 (363 to 364) | 433 (432 to 433) | -69.5 [-72.3, -66.3] undecided | 2.75 (2.75 to 2.75) | 2.38 (2.38 to 2.38) | +0.38 [+0.36, +0.39] undecided |
| trips_100000 | 4 | 210 (168 to 253) | 500 (497 to 503) | -290 [-352, -242] undecided | 21.0 (20.5 to 21.5) | 8.12 (8.12 to 8.12) | +12.9 [+11.7, +14.2] undecided |
| zone_trips_100000 | 4 | 651 (644 to 658) | 770 (762 to 778) | -119 [-133, -101] undecided | 6.12 (6.00 to 6.25) | 5.12 (5.12 to 5.12) | +1.00 [+0.82, +1.21] undecided |
| trips_100000 | 16 | 623 (580 to 665) | 2,112 (2,097 to 2,127) | -1,490 [-1,762, -1,196] undecided | 22.0 (20.5 to 23.5) | 8.50 (8.50 to 8.50) | +13.5 [+10.5, +16.0] undecided |
| zone_trips_100000 | 16 | 1,539 (1,530 to 1,547) | 3,075 (2,781 to 3,370) | -1,537 [-1,851, -1,181] undecided | 8.50 (8.25 to 8.75) | 5.06 (4.88 to 5.25) | +3.44 [+2.76, +4.15] undecided |
| trips_100000 | 64 | 3,288 (3,202 to 3,374) | 6,615 (6,432 to 6,797) | -3,327 [-4,004, -2,914] undecided | 20.6 (20.2 to 21.0) | 7.56 (6.88 to 8.25) | +13.1 [+11.7, +14.5] undecided |
| zone_trips_100000 | 64 | 5,299 (4,481 to 6,117) | 9,072 (8,453 to 9,691) | -3,772 [-5,662, -1,387] undecided | 8.44 (8.25 to 8.62) | 5.06 (5.00 to 5.12) | +3.38 [+2.84, +3.97] undecided |

### Volume forms against Apollo Server + Prisma

| Form | Clients | Provisa p50 ms | Apollo Server + Prisma p50 ms | Provisa less Apollo Server + Prisma | Provisa req/s | Apollo Server + Prisma req/s | Provisa less Apollo Server + Prisma |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.59 (0.57 to 0.60) | 1.08 (1.07 to 1.08) | -0.49 [-0.51, -0.47] undecided | 1,620 (1,578 to 1,661) | 885 (877 to 894) | +735 [+684, +787] undecided |
| zone_trips_1 | 1 | 0.71 (0.66 to 0.76) | 1.67 (1.64 to 1.69) | -0.96 [-1.03, -0.88] undecided | 1,346 (1,292 to 1,400) | 578 (567 to 589) | +769 [+702, +838] undecided |
| trips_1 | 4 | 0.68 (0.68 to 0.68) | 1.46 (1.42 to 1.49) | -0.77 [-0.82, -0.74] undecided | 5,490 (5,391 to 5,588) | 2,508 (2,451 to 2,564) | +2,982 [+2,816, +3,137] undecided |
| zone_trips_1 | 4 | 0.64 (0.63 to 0.64) | 2.19 (2.17 to 2.22) | -1.56 [-1.59, -1.53] undecided | 5,625 (5,208 to 6,042) | 1,730 (1,703 to 1,756) | +3,895 [+2,418, +5,960] undecided |
| trips_1 | 16 | 1.21 (1.17 to 1.24) | 2.80 (2.68 to 2.93) | -1.60 [-1.78, -1.44] undecided | 11,919 (11,441 to 12,397) | 5,517 (5,336 to 5,697) | +6,402 [+5,697, +7,082] undecided |
| zone_trips_1 | 16 | 1.16 (1.16 to 1.17) | 4.95 (4.87 to 5.04) | -3.79 [-4.05, -3.71] undecided | 11,966 (11,818 to 12,114) | 3,063 (3,039 to 3,087) | +8,903 [+8,615, +9,156] undecided |
| trips_1 | 64 | 3.02 (2.93 to 3.11) | 9.87 (9.79 to 9.96) | -6.85 [-7.14, -6.67] undecided | 16,963 (15,689 to 18,237) | 6,091 (6,016 to 6,166) | +10,872 [+8,801, +12,417] undecided |
| zone_trips_1 | 64 | 3.04 (2.83 to 3.24) | 19.7 (19.6 to 19.9) | -16.7 [-17.1, -16.4] undecided | 17,320 (16,697 to 17,942) | 3,111 (3,064 to 3,158) | +14,208 [+12,760, +15,268] undecided |
| trips_10 | 1 | 0.77 (0.76 to 0.78) | 1.28 (1.25 to 1.31) | -0.50 [-0.55, -0.46] undecided | 1,232 (1,216 to 1,249) | 742 (722 to 761) | +490 [+451, +529] undecided |
| zone_trips_10 | 1 | 0.78 (0.77 to 0.78) | 1.92 (1.88 to 1.95) | -1.14 [-1.18, -1.10] undecided | 1,214 (1,184 to 1,244) | 495 (490 to 501) | +719 [+680, +758] undecided |
| trips_10 | 4 | 0.69 (0.69 to 0.69) | 1.69 (1.69 to 1.70) | -1.01 [-1.02, -1.00] undecided | 5,300 (5,121 to 5,480) | 2,182 (2,162 to 2,202) | +3,118 [+2,913, +3,333] undecided |
| zone_trips_10 | 4 | 0.75 (0.74 to 0.76) | 2.59 (2.59 to 2.59) | -1.84 [-1.86, -1.82] undecided | 5,094 (5,034 to 5,155) | 1,431 (1,416 to 1,446) | +3,663 [+3,584, +3,748] undecided |
| trips_10 | 16 | 1.31 (1.29 to 1.34) | 3.82 (3.81 to 3.84) | -2.51 [-2.54, -2.44] undecided | 10,568 (10,340 to 10,795) | 3,611 (3,527 to 3,694) | +6,957 [+6,604, +7,324] undecided |
| zone_trips_10 | 16 | 1.30 (1.28 to 1.33) | 6.51 (6.45 to 6.57) | -5.21 [-5.31, -5.12] undecided | 10,947 (10,934 to 10,959) | 2,254 (2,178 to 2,330) | +8,693 [+8,503, +8,895] undecided |
| trips_10 | 64 | 3.34 (3.05 to 3.62) | 16.8 (16.7 to 16.9) | -13.5 [-14.1, -13.2] undecided | 15,655 (15,187 to 16,122) | 3,597 (3,512 to 3,683) | +12,057 [+10,582, +13,094] undecided |
| zone_trips_10 | 64 | 4.05 (4.02 to 4.08) | 28.0 (27.5 to 28.5) | -24.0 [-24.7, -23.4] undecided | 15,321 (15,168 to 15,473) | 2,229 (2,162 to 2,296) | +13,092 [+12,813, +13,358] undecided |
| trips_100 | 1 | 0.93 (0.93 to 0.93) | 3.26 (3.20 to 3.31) | -2.33 [-2.39, -2.26] undecided | 1,020 (1,009 to 1,030) | 278 (276 to 280) | +742 [+726, +757] undecided |
| zone_trips_100 | 1 | 1.29 (1.28 to 1.30) | 4.27 (4.15 to 4.38) | -2.98 [-3.10, -2.85] undecided | 760 (757 to 764) | 218 (211 to 225) | +542 [+532, +554] undecided |
| trips_100 | 4 | 0.95 (0.95 to 0.96) | 5.62 (5.58 to 5.65) | -4.66 [-4.72, -4.61] undecided | 4,023 (4,013 to 4,033) | 628 (600 to 655) | +3,395 [+3,345, +3,443] undecided |
| zone_trips_100 | 4 | 1.70 (1.70 to 1.70) | 6.87 (6.81 to 6.93) | -5.17 [-5.28, -5.08] undecided | 2,322 (2,310 to 2,335) | 536 (532 to 541) | +1,786 [+1,763, +1,809] undecided |
| trips_100 | 16 | 2.20 (2.18 to 2.22) | 21.7 (21.5 to 21.8) | -19.5 [-19.8, -19.2] undecided | 6,630 (6,564 to 6,696) | 728 (712 to 744) | +5,902 [+5,772, +6,032] undecided |
| zone_trips_100 | 16 | 4.88 (4.87 to 4.89) | 23.7 (22.8 to 24.6) | -18.8 [-19.7, -17.5] undecided | 2,891 (2,885 to 2,897) | 635 (633 to 637) | +2,256 [+2,216, +2,299] undecided |
| trips_100 | 64 | 7.44 (7.39 to 7.49) | 88.2 (87.6 to 88.8) | -80.8 [-82.8, -80.1] undecided | 7,922 (7,899 to 7,944) | 713 (710 to 717) | +7,208 [+7,081, +7,327] undecided |
| zone_trips_100 | 64 | 19.7 (19.4 to 20.0) | 104 (104 to 104) | -84.7 [-84.6, -83.2] undecided | 2,869 (2,859 to 2,878) | 594 (591 to 597) | +2,275 [+2,227, +2,318] undecided |
| trips_1000 | 1 | 2.13 (2.12 to 2.14) | 24.1 (23.0 to 25.2) | -22.0 [-23.2, -20.8] undecided | 448 (444 to 452) | 40.6 (39.0 to 42.1) | +408 [+402, +413] undecided |
| zone_trips_1000 | 1 | 4.96 (4.95 to 4.98) | 27.1 (26.9 to 27.4) | -22.1 [-22.4, -21.9] undecided | 199 (198 to 200) | 35.8 (35.5 to 36.1) | +163 [+162, +164] undecided |
| trips_1000 | 4 | 3.37 (3.16 to 3.58) | 48.1 (47.9 to 48.4) | -44.7 [-45.2, -44.2] undecided | 1,138 (1,038 to 1,238) | 80.8 (80.8 to 80.8) | +1,057 [+953, +1,163] undecided |
| zone_trips_1000 | 4 | 8.71 (8.65 to 8.77) | 53.8 (53.0 to 54.6) | -45.1 [-46.0, -44.2] undecided | 451 (445 to 457) | 72.2 (71.6 to 72.8) | +379 [+371, +386] undecided |
| trips_1000 | 16 | 8.85 (8.83 to 8.88) | 202 (202 to 203) | -194 [-201, -175] undecided | 1,790 (1,771 to 1,808) | 75.4 (75.0 to 75.8) | +1,714 [+1,686, +1,746] undecided |
| zone_trips_1000 | 16 | 34.8 (33.6 to 36.0) | 219 (218 to 220) | -184 [-188, -181] undecided | 442 (442 to 442) | 71.7 (71.4 to 72.0) | +370 [+366, +374] undecided |
| trips_1000 | 64 | 30.9 (29.8 to 32.0) | 815 (803 to 828) | -784 [-811, -758] undecided | 1,931 (1,920 to 1,941) | 73.6 (73.5 to 73.6) | +1,857 [+1,833, +1,883] undecided |
| zone_trips_1000 | 64 | 144 (138 to 150) | 921 (879 to 962) | -777 [-870, -726] undecided | 440 (440 to 440) | 70.2 (69.6 to 70.8) | +370 [+367, +374] undecided |
| trips_10000 | 1 | 10.1 (9.91 to 10.3) | 240 (238 to 242) | -230 [-233, -227] undecided | 92.6 (88.9 to 96.4) | 4.00 (4.00 to 4.00) | +88.6 [+84.5, +92.7] undecided |
| zone_trips_10000 | 1 | 28.5 (28.3 to 28.8) | 242 (241 to 242) | -213 [-216, -212] undecided | 34.8 (34.5 to 35.1) | 4.00 (4.00 to 4.00) | +30.8 [+30.5, +31.2] undecided |
| trips_10000 | 4 | 20.7 (18.3 to 23.1) | 520 (518 to 523) | -500 [-510, -493] undecided | 194 (185 to 203) | 7.50 (7.50 to 7.50) | +186 [+175, +197] undecided |
| zone_trips_10000 | 4 | 49.5 (49.4 to 49.6) | 532 (531 to 533) | -482 [-488, -474] undecided | 79.4 (79.2 to 79.5) | 7.50 (7.50 to 7.50) | +71.9 [+71.5, +72.2] undecided |
| trips_10000 | 16 | 72.0 (67.6 to 76.4) | 1,589 (1,589 to 1,589) | -1,517 [-1,766, -1,477] undecided | 232 (231 to 234) | 7.56 (7.38 to 7.75) | +225 [+222, +228] undecided |
| zone_trips_10000 | 16 | 162 (156 to 169) | 2,116 (2,114 to 2,119) | -1,954 [-1,994, -1,682] undecided | 72.6 (72.0 to 73.1) | 8.12 (8.12 to 8.12) | +64.4 [+61.5, +67.1] undecided |
| trips_10000 | 64 | 299 (266 to 333) | 3,577 (3,333 to 3,821) | -3,277 [-3,885, -2,908] undecided | 230 (230 to 230) | 7.25 (7.25 to 7.25) | +223 [+221, +225] undecided |
| zone_trips_10000 | 64 | 930 (910 to 951) | 5,720 (3,846 to 7,594) | -4,790 [-7,087, -2,391] undecided | 54.9 (54.8 to 55.1) | 6.38 (5.12 to 7.62) | +48.6 [+45.8, +51.2] undecided |
| trips_100000 | 1 | 86.5 (86.4 to 86.6) | 2,614 (2,584 to 2,644) | -2,527 [-2,561, -2,464] undecided | 11.4 (11.4 to 11.5) | 0.38 (0.38 to 0.38) | +11.1 [+10.9, +11.2] undecided |
| zone_trips_100000 | 1 | 363 (363 to 364) | 2,819 (2,812 to 2,826) | -2,456 [-2,508, -2,264] undecided | 2.75 (2.75 to 2.75) | 0.38 (0.38 to 0.38) | +2.38 [+2.36, +2.39] undecided |
| trips_100000 | 4 | 210 (168 to 253) | 5,923 (5,853 to 5,993) | -5,712 [-5,879, -5,410] undecided | 21.0 (20.5 to 21.5) | 0.50 (0.50 to 0.50) | +20.5 [+19.2, +21.9] undecided |
| zone_trips_100000 | 4 | 651 (644 to 658) | 5,931 (5,914 to 5,948) | -5,280 [-5,402, -4,972] undecided | 6.12 (6.00 to 6.25) | 0.50 (0.50 to 0.50) | +5.62 [+5.45, +5.82] undecided |
| trips_100000 | 16 | 623 (580 to 665) | 5,629 (5,579 to 5,679) | -5,006 [-5,257, -4,824] undecided | 22.0 (20.5 to 23.5) | 0.50 (0.50 to 0.50) | +21.5 [+18.6, +23.7] undecided |
| zone_trips_100000 | 16 | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared |
| trips_100000 | 64 | 3,288 (3,202 to 3,374) | 5,626 (5,340 to 5,912) | -2,338 [-3,105, -1,968] undecided | 20.6 (20.2 to 21.0) | 0.25 (0.12 to 0.38) | +20.4 [+19.6, +21.5] undecided |
| zone_trips_100000 | 64 | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared |

### Each product's best step

| Product | Form | Clients | Req/s | Load generator share | Client-limited |
|---|---|---|---|---|---|
| Provisa | trips_1 | 64 | 16,963 | 0.67 |  |
| Provisa | zone_trips_1 | 64 | 17,320 | 0.66 |  |
| Provisa | trips_10 | 64 | 15,655 | 0.59 |  |
| Provisa | zone_trips_10 | 64 | 15,321 | 0.56 |  |
| Provisa | trips_100 | 64 | 7,922 | 0.27 |  |
| Provisa | zone_trips_100 | 16 | 2,891 | 0.12 |  |
| Provisa | trips_1000 | 64 | 1,931 | 0.09 |  |
| Provisa | zone_trips_1000 | 4 | 451 | 0.10 |  |
| Provisa | trips_10000 | 16 | 232 | 0.04 |  |
| Provisa | zone_trips_10000 | 4 | 79.38 | 0.06 |  |
| Provisa | trips_100000 | 16 | 22.00 | 0.03 |  |
| Provisa | zone_trips_100000 | 16 | 8.50 | 0.01 |  |
| Hasura v2 Community Edition | trips_1 | 16 | 2,834 | 0.12 |  |
| Hasura v2 Community Edition | zone_trips_1 | 16 | 2,275 | 0.11 |  |
| Hasura v2 Community Edition | trips_10 | 4 | 2,547 | 0.39 |  |
| Hasura v2 Community Edition | zone_trips_10 | 4 | 2,080 | 0.31 |  |
| Hasura v2 Community Edition | trips_100 | 16 | 2,586 | 0.13 |  |
| Hasura v2 Community Edition | zone_trips_100 | 16 | 2,235 | 0.11 |  |
| Hasura v2 Community Edition | trips_1000 | 64 | 796 | 0.05 |  |
| Hasura v2 Community Edition | zone_trips_1000 | 16 | 312 | 0.03 |  |
| Hasura v2 Community Edition | trips_10000 | 64 | 83.12 | 0.02 |  |
| Hasura v2 Community Edition | zone_trips_10000 | 64 | 18.62 | 0.01 |  |
| Hasura v2 Community Edition | trips_100000 | 16 | 8.25 | 0.02 |  |
| Hasura v2 Community Edition | zone_trips_100000 | 16 | 5.25 | 0.02 |  |
| PostGraphile v5 | trips_1 | 64 | 6,874 | 0.26 |  |
| PostGraphile v5 | zone_trips_1 | 64 | 5,777 | 0.20 |  |
| PostGraphile v5 | trips_10 | 64 | 5,638 | 0.20 |  |
| PostGraphile v5 | zone_trips_10 | 64 | 5,071 | 0.18 |  |
| PostGraphile v5 | trips_100 | 64 | 2,154 | 0.09 |  |
| PostGraphile v5 | zone_trips_100 | 64 | 2,317 | 0.09 |  |
| PostGraphile v5 | trips_1000 | 16 | 284 | 0.02 |  |
| PostGraphile v5 | zone_trips_1000 | 16 | 321 | 0.03 |  |
| PostGraphile v5 | trips_10000 | 64 | 27.44 | 0.01 |  |
| PostGraphile v5 | zone_trips_10000 | 64 | 25.31 | 0.01 |  |
| PostGraphile v5 | trips_100000 | 4 | 2.50 | 0.02 |  |
| PostGraphile v5 | zone_trips_100000 | 4 | 2.75 | 0.02 |  |
| Constellation (Nhost) | trips_1 | 64 | 17,231 | 0.69 |  |
| Constellation (Nhost) | zone_trips_1 | 64 | 14,799 | 0.61 |  |
| Constellation (Nhost) | trips_10 | 64 | 16,317 | 0.67 |  |
| Constellation (Nhost) | zone_trips_10 | 64 | 11,075 | 0.44 |  |
| Constellation (Nhost) | trips_100 | 64 | 6,853 | 0.29 |  |
| Constellation (Nhost) | zone_trips_100 | 16 | 2,241 | 0.13 |  |
| Constellation (Nhost) | trips_1000 | 64 | 787 | 0.05 |  |
| Constellation (Nhost) | zone_trips_1000 | 16 | 312 | 0.03 |  |
| Constellation (Nhost) | trips_10000 | 16 | 80.31 | 0.02 |  |
| Constellation (Nhost) | zone_trips_10000 | 64 | 18.00 | 0.01 |  |
| Constellation (Nhost) | trips_100000 | 16 | 8.50 | 0.02 |  |
| Constellation (Nhost) | zone_trips_100000 | 4 | 5.12 | 0.04 |  |
| Apollo Server + Prisma | trips_1 | 64 | 6,091 | 0.22 |  |
| Apollo Server + Prisma | zone_trips_1 | 64 | 3,111 | 0.12 |  |
| Apollo Server + Prisma | trips_10 | 16 | 3,611 | 0.15 |  |
| Apollo Server + Prisma | zone_trips_10 | 16 | 2,254 | 0.11 |  |
| Apollo Server + Prisma | trips_100 | 16 | 728 | 0.05 |  |
| Apollo Server + Prisma | zone_trips_100 | 16 | 635 | 0.04 |  |
| Apollo Server + Prisma | trips_1000 | 4 | 80.75 | 0.03 |  |
| Apollo Server + Prisma | zone_trips_1000 | 4 | 72.19 | 0.03 |  |
| Apollo Server + Prisma | trips_10000 | 16 | 7.56 | 0.00 |  |
| Apollo Server + Prisma | zone_trips_10000 | 16 | 8.12 | 0.00 |  |
| Apollo Server + Prisma | trips_100000 | 4 | 0.50 | 0.01 |  |
| Apollo Server + Prisma | zone_trips_100000 | 4 | 0.50 | 0.01 |  |

### Redis and the OTLP receiver, apart

| While running | Redis CPU ms a request | Receiver CPU ms a request | PostgreSQL CPU ms a request | Redis peak MiB | Receiver peak MiB | PostgreSQL peak MiB |
|---|---|---|---|---|---|---|
| Provisa | 0.02 | 0.01 | 1.22 | 9.20 | 21.00 | 2,984 |
| Hasura v2 Community Edition | 0.03 | 0.02 | 2.16 | 9.20 | 21.00 | 7,281 |
| PostGraphile v5 | 0.04 | 0.03 | 1.13 | 9.20 | 21.00 | 7,281 |
| Constellation (Nhost) | 0.02 | 0.02 | 2.25 | 9.20 | 21.00 | 7,281 |
| Apollo Server + Prisma | 0.14 | 0.11 | 1.55 | 9.20 | 21.00 | 7,281 |

## No index: 2 rounds

### The mix (headline)

Distinct variable sets played a round: 1,304.

| Against | Provisa p50 ms | Other p50 ms | Provisa less other (p50) | Provisa req/s | Other req/s | Provisa less other (rps) |
|---|---|---|---|---|---|---|
| Hasura v2 Community Edition | 7.98 (6.03 to 9.92) | 7.79 (7.55 to 8.02) | +0.19 [-2.63, +3.84] undecided | 49.5 (46.4 to 52.5) | 49.8 (46.5 to 53.0) | -0.31 [-7.54, +8.30] undecided |
| PostGraphile v5 | 7.98 (6.03 to 9.92) | 8.10 (7.78 to 8.42) | -0.12 [-2.97, +3.62] undecided | 49.5 (46.4 to 52.5) | 50.2 (47.4 to 52.9) | -0.71 [-8.15, +6.89] undecided |
| Constellation (Nhost) | 7.98 (6.03 to 9.92) | 6.49 (6.37 to 6.61) | +1.49 [-1.48, +4.79] undecided | 49.5 (46.4 to 52.5) | 50.4 (47.8 to 53.1) | -0.95 [-8.42, +6.62] undecided |
| Apollo Server + Prisma | 7.98 (6.03 to 9.92) | 10.5 (10.1 to 10.9) | -2.53 [-5.74, +0.81] undecided | 49.5 (46.4 to 52.5) | 39.2 (38.3 to 40.1) | +10.3 [+4.08, +16.1] undecided |

### The mix by cell, p50 ms

| Cell | Provisa answers | Provisa | Hasura v2 Community Edition | PostGraphile v5 | Constellation (Nhost) | Apollo Server + Prisma | Provisa less Hasura v2 Community Edition (p50) | Provisa less PostGraphile v5 (p50) | Provisa less Constellation (Nhost) (p50) | Provisa less Apollo Server + Prisma (p50) |
|---|---|---|---|---|---|---|---|---|---|---|
| filter/1 | 436 | 12.3 (6.97 to 17.7) | 7.07 (6.91 to 7.23) | 7.02 (6.85 to 7.19) | 6.94 (6.83 to 7.04) | 7.19 (6.64 to 7.74) | +5.25 [-1.50, +11.9] undecided | +5.30 [-1.31, +12.0] undecided | +5.38 [-1.52, +12.4] undecided | +5.13 [-2.07, +11.6] undecided |
| filter/10 | 264 | 33.2 (28.4 to 37.9) | 25.8 (24.6 to 26.9) | 25.3 (24.2 to 26.3) | 30.1 (29.3 to 31.0) | 20.3 (18.5 to 22.0) | +7.40 [-6.56, +24.8] undecided | +7.88 [-7.83, +22.2] undecided | +3.03 [-8.05, +21.2] undecided | +12.9 [-3.26, +26.6] undecided |
| filter/100 | 158 | 247 (242 to 252) | 172 (156 to 189) | 158 (156 to 160) | 174 (172 to 176) | 216 (208 to 225) | +74.4 [-11.2, +183] undecided | +88.9 [+8.01, +186] undecided | +72.6 [-5.96, +185] undecided | +30.3 [-56.1, +133] undecided |
| filter/1000 | 96 | 29.7 (23.9 to 35.5) | 35.1 (33.4 to 36.9) | 37.0 (34.5 to 39.5) | 36.7 (34.3 to 39.0) | 60.6 (59.5 to 61.7) | -5.43 [-20.0, +13.3] undecided | -7.32 [-23.8, +12.4] undecided | -6.95 [-24.6, +15.2] undecided | -30.9 [-47.0, -12.3] undecided |
| filter/10000 | 110 | 153 (153 to 153) | 187 (183 to 192) | 201 (191 to 211) | 159 (152 to 166) | 482 (470 to 494) | -34.5 [-87.7, +23.5] undecided | -48.1 [-95.0, +11.1] undecided | -6.37 [-67.2, +41.8] undecided | -329 [-365, -268] undecided |
| flat/1 | 468 | 1.09 (1.07 to 1.11) | 1.96 (1.85 to 2.07) | 1.95 (1.80 to 2.10) | 1.31 (1.26 to 1.36) | 2.67 (2.42 to 2.92) | -0.86 [-1.01, -0.71] undecided | -0.86 [-1.04, -0.67] undecided | -0.22 [-0.30, -0.13] undecided | -1.58 [-1.91, -1.24] undecided |
| flat/10 | 234 | 1.12 (1.11 to 1.13) | 2.12 (1.99 to 2.25) | 2.09 (1.93 to 2.26) | 1.39 (1.31 to 1.48) | 3.04 (2.73 to 3.34) | -1.00 [-1.22, -0.81] undecided | -0.97 [-1.19, -0.77] undecided | -0.27 [-0.43, -0.16] undecided | -1.92 [-2.31, -1.55] undecided |
| flat/100 | 150 | 1.36 (1.35 to 1.38) | 2.71 (2.60 to 2.83) | 3.03 (2.85 to 3.22) | 1.87 (1.82 to 1.91) | 6.34 (5.91 to 6.77) | -1.35 [-1.53, -1.19] undecided | -1.67 [-1.97, -1.40] undecided | -0.50 [-0.62, -0.39] undecided | -4.98 [-5.62, -4.30] undecided |
| flat/1000 | 104 | 3.21 (3.14 to 3.27) | 8.57 (8.42 to 8.72) | 9.57 (9.30 to 9.85) | 6.44 (6.37 to 6.50) | 37.7 (37.5 to 38.0) | -5.36 [-5.72, -5.09] undecided | -6.36 [-6.98, -5.76] undecided | -3.23 [-3.39, -2.97] undecided | -34.5 [-37.2, -32.0] undecided |
| flat/10000 | 98 | 16.8 (16.6 to 17.0) | 66.9 (64.9 to 69.0) | 85.2 (83.7 to 86.7) | 50.8 (50.5 to 51.2) | 379 (371 to 388) | -50.1 [-52.8, -43.5] undecided | -68.4 [-77.6, -60.9] undecided | -34.0 [-34.8, -28.6] undecided | -362 [-392, -332] undecided |
| join/1 | 486 | 5.78 (5.21 to 6.35) | 5.72 (5.51 to 5.93) | 5.88 (5.31 to 6.45) | 5.16 (4.92 to 5.41) | 8.52 (7.28 to 9.77) | +0.06 [-2.04, +2.08] undecided | -0.11 [-2.35, +2.05] undecided | +0.61 [-1.26, +2.50] undecided | -2.75 [-5.27, -0.35] undecided |
| join/10 | 202 | 22.7 (21.9 to 23.5) | 20.2 (19.2 to 21.2) | 16.0 (15.5 to 16.5) | 20.4 (18.8 to 22.0) | 18.6 (18.2 to 18.9) | +2.51 [-11.0, +14.2] undecided | +6.70 [-10.6, +14.8] undecided | +2.32 [-12.0, +12.7] undecided | +4.11 [-8.99, +14.5] undecided |
| join/100 | 146 | 132 (114 to 150) | 110 (98.1 to 122) | 97.0 (94.4 to 99.5) | 104 (93.4 to 115) | 165 (155 to 176) | +22.1 [-94.6, +120] undecided | +35.3 [-67.9, +116] undecided | +28.1 [-85.6, +118] undecided | -33.1 [-130, +82.5] undecided |
| join/1000 | 144 | 39.9 (39.0 to 40.9) | 38.9 (34.9 to 42.8) | 37.3 (36.7 to 37.9) | 33.6 (33.5 to 33.7) | 74.7 (72.9 to 76.5) | +1.06 [-21.4, +24.6] undecided | +2.59 [-21.5, +19.0] undecided | +6.32 [-20.4, +23.3] undecided | -34.8 [-52.9, -16.7] undecided |
| join/10000 | 104 | 202 (201 to 202) | 366 (218 to 514) | 353 (233 to 472) | 349 (205 to 494) | 466 (436 to 497) | -164 [-325, +0.04] undecided | -151 [-295, -12.9] undecided | -148 [-309, +27.4] undecided | -265 [-311, -210] undecided |

### Volume forms against Hasura v2 Community Edition

| Form | Clients | Provisa p50 ms | Hasura v2 Community Edition p50 ms | Provisa less Hasura v2 Community Edition | Provisa req/s | Hasura v2 Community Edition req/s | Provisa less Hasura v2 Community Edition |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.64 (0.61 to 0.66) | 1.23 (1.20 to 1.25) | -0.59 [-0.64, -0.54] undecided | 1,504 (1,469 to 1,539) | 791 (778 to 804) | +713 [+665, +762] undecided |
| zone_trips_1 | 1 | 0.75 (0.74 to 0.77) | 1.39 (1.37 to 1.41) | -0.64 [-0.68, -0.60] undecided | 1,261 (1,238 to 1,284) | 702 (692 to 712) | +559 [+523, +596] undecided |
| trips_1 | 4 | 0.75 (0.69 to 0.82) | 1.47 (1.47 to 1.47) | -0.72 [-0.80, -0.65] undecided | 5,136 (4,758 to 5,514) | 2,603 (2,601 to 2,604) | +2,533 [+2,127, +2,944] undecided |
| zone_trips_1 | 4 | 0.71 (0.68 to 0.73) | 1.76 (1.75 to 1.77) | -1.05 [-1.10, -1.02] undecided | 5,368 (5,163 to 5,574) | 2,178 (2,166 to 2,191) | +3,190 [+2,954, +3,432] undecided |
| trips_1 | 16 | 1.26 (1.25 to 1.27) | 5.97 (5.87 to 6.08) | -4.72 [-4.86, -4.60] undecided | 11,107 (10,832 to 11,383) | 2,884 (2,822 to 2,946) | +8,223 [+7,832, +8,599] undecided |
| zone_trips_1 | 16 | 1.17 (1.14 to 1.20) | 7.61 (7.41 to 7.80) | -6.44 [-6.65, -6.24] undecided | 12,017 (11,802 to 12,232) | 2,209 (2,040 to 2,379) | +9,808 [+9,390, +10,225] undecided |
| trips_1 | 64 | 3.39 (3.34 to 3.45) | 25.9 (25.5 to 26.3) | -22.5 [-23.0, -22.1] undecided | 16,762 (16,466 to 17,058) | 2,416 (2,377 to 2,455) | +14,346 [+13,839, +14,835] undecided |
| zone_trips_1 | 64 | 3.37 (3.28 to 3.46) | 31.7 (31.2 to 32.3) | -28.4 [-29.0, -27.7] undecided | 17,178 (16,945 to 17,412) | 1,974 (1,936 to 2,013) | +15,204 [+14,810, +15,628] undecided |
| trips_10 | 1 | 0.80 (0.79 to 0.81) | 1.30 (1.29 to 1.32) | -0.50 [-0.53, -0.48] undecided | 1,165 (1,130 to 1,199) | 746 (736 to 757) | +418 [+371, +467] undecided |
| zone_trips_10 | 1 | 0.81 (0.79 to 0.83) | 1.54 (1.53 to 1.56) | -0.73 [-0.76, -0.70] undecided | 1,145 (1,122 to 1,169) | 631 (625 to 638) | +514 [+484, +548] undecided |
| trips_10 | 4 | 0.75 (0.74 to 0.76) | 1.58 (1.55 to 1.60) | -0.83 [-0.88, -0.80] undecided | 5,074 (4,977 to 5,172) | 2,436 (2,397 to 2,475) | +2,639 [+2,494, +2,779] undecided |
| zone_trips_10 | 4 | 0.79 (0.78 to 0.80) | 1.94 (1.91 to 1.97) | -1.15 [-1.20, -1.11] undecided | 4,859 (4,845 to 4,872) | 1,985 (1,954 to 2,016) | +2,873 [+2,824, +2,923] undecided |
| trips_10 | 16 | 1.28 (1.27 to 1.29) | 6.54 (6.44 to 6.63) | -5.25 [-5.37, -5.13] undecided | 10,648 (10,505 to 10,791) | 2,437 (2,401 to 2,473) | +8,211 [+7,960, +8,467] undecided |
| zone_trips_10 | 16 | 1.35 (1.34 to 1.36) | 8.12 (8.03 to 8.20) | -6.77 [-6.88, -6.66] undecided | 10,632 (10,602 to 10,662) | 2,054 (1,934 to 2,174) | +8,578 [+8,370, +8,810] undecided |
| trips_10 | 64 | 3.93 (3.93 to 3.93) | 27.8 (27.3 to 28.3) | -23.9 [-24.4, -23.2] undecided | 14,830 (14,777 to 14,882) | 2,252 (2,209 to 2,296) | +12,577 [+12,306, +12,837] undecided |
| zone_trips_10 | 64 | 4.15 (4.13 to 4.17) | 35.7 (35.1 to 36.2) | -31.5 [-32.2, -30.9] undecided | 14,914 (14,757 to 15,071) | 1,762 (1,738 to 1,787) | +13,152 [+12,872, +13,426] undecided |
| trips_100 | 1 | 0.98 (0.98 to 0.99) | 1.65 (1.64 to 1.66) | -0.67 [-0.68, -0.65] undecided | 939 (933 to 945) | 589 (585 to 594) | +350 [+336, +363] undecided |
| zone_trips_100 | 1 | 1.35 (1.29 to 1.41) | 2.49 (2.40 to 2.58) | -1.14 [-1.29, -0.99] undecided | 728 (697 to 758) | 390 (373 to 407) | +338 [+290, +385] undecided |
| trips_100 | 4 | 1.01 (1.01 to 1.02) | 1.99 (1.99 to 1.99) | -0.98 [-1.00, -0.97] undecided | 3,820 (3,811 to 3,829) | 1,949 (1,946 to 1,951) | +1,871 [+1,844, +1,899] undecided |
| zone_trips_100 | 4 | 1.81 (1.79 to 1.82) | 3.15 (2.92 to 3.38) | -1.34 [-1.58, -1.10] undecided | 2,197 (2,189 to 2,206) | 1,232 (1,147 to 1,318) | +965 [+866, +1,061] undecided |
| trips_100 | 16 | 2.16 (2.00 to 2.31) | 6.56 (6.26 to 6.85) | -4.40 [-4.84, -4.00] undecided | 6,435 (6,286 to 6,584) | 2,598 (2,438 to 2,758) | +3,837 [+3,518, +4,163] undecided |
| zone_trips_100 | 16 | 4.95 (4.91 to 4.98) | 6.87 (6.64 to 7.09) | -1.92 [-2.13, -1.52] undecided | 2,851 (2,837 to 2,865) | 2,191 (2,142 to 2,240) | +660 [+578, +738] undecided |
| trips_100 | 64 | 7.61 (7.58 to 7.65) | 31.4 (31.1 to 31.7) | -23.8 [-24.1, -23.3] undecided | 7,716 (7,664 to 7,769) | 1,992 (1,969 to 2,016) | +5,724 [+5,599, +5,845] undecided |
| zone_trips_100 | 64 | 20.1 (19.8 to 20.4) | 41.5 (40.5 to 42.5) | -21.4 [-22.0, -19.2] undecided | 2,824 (2,816 to 2,832) | 1,516 (1,481 to 1,551) | +1,307 [+1,245, +1,372] undecided |
| trips_1000 | 1 | 2.19 (2.15 to 2.23) | 6.24 (5.88 to 6.59) | -4.05 [-4.44, -3.65] undecided | 440 (430 to 450) | 159 (150 to 168) | +281 [+261, +300] undecided |
| zone_trips_1000 | 1 | 5.47 (5.41 to 5.53) | 10.3 (10.0 to 10.5) | -4.82 [-5.12, -4.51] undecided | 181 (179 to 183) | 96.6 (94.5 to 98.8) | +84.3 [+80.2, +88.5] undecided |
| trips_1000 | 4 | 3.20 (3.19 to 3.21) | 8.08 (7.72 to 8.44) | -4.88 [-5.29, -4.47] undecided | 1,207 (1,206 to 1,208) | 496 (476 to 515) | +711 [+686, +735] undecided |
| zone_trips_1000 | 4 | 9.21 (9.05 to 9.37) | 15.0 (15.0 to 15.1) | -5.83 [-6.04, -5.57] undecided | 422 (417 to 427) | 268 (268 to 269) | +154 [+147, +160] undecided |
| trips_1000 | 16 | 9.08 (8.98 to 9.19) | 20.2 (20.2 to 20.2) | -11.1 [-11.3, -10.7] undecided | 1,739 (1,713 to 1,764) | 776 (774 to 778) | +963 [+923, +1,003] undecided |
| zone_trips_1000 | 16 | 36.3 (36.2 to 36.3) | 52.6 (52.5 to 52.7) | -16.3 [-16.7, -15.8] undecided | 437 (435 to 438) | 307 (307 to 307) | +130 [+126, +133] undecided |
| trips_1000 | 64 | 30.4 (29.8 to 31.0) | 75.0 (74.7 to 75.3) | -44.6 [-45.9, -43.2] undecided | 1,899 (1,883 to 1,916) | 779 (778 to 780) | +1,120 [+1,089, +1,150] undecided |
| zone_trips_1000 | 64 | 146 (141 to 150) | 182 (179 to 185) | -36.0 [-44.1, -28.0] undecided | 436 (435 to 436) | 308 (307 to 309) | +127 [+121, +134] undecided |
| trips_10000 | 1 | 10.5 (10.5 to 10.5) | 42.9 (42.4 to 43.3) | -32.4 [-32.8, -31.9] undecided | 93.2 (93.1 to 93.2) | 23.2 (23.0 to 23.4) | +70.0 [+69.6, +70.4] undecided |
| zone_trips_10000 | 1 | 29.9 (29.9 to 30.0) | 170 (63.1 to 277) | -140 [-248, -33.1] undecided | 33.1 (33.0 to 33.2) | 9.62 (3.50 to 15.8) | +23.5 [+17.2, +29.8] undecided |
| trips_10000 | 4 | 18.6 (18.5 to 18.8) | 57.7 (56.5 to 58.9) | -39.1 [-41.0, -37.4] undecided | 201 (201 to 202) | 68.2 (67.0 to 69.4) | +133 [+130, +136] undecided |
| zone_trips_10000 | 4 | 51.1 (51.0 to 51.2) | 314 (89.8 to 539) | -263 [-488, -38.2] undecided | 75.8 (75.1 to 76.4) | 25.9 (7.38 to 44.4) | +49.9 [+30.3, +69.1] undecided |
| trips_10000 | 16 | 77.6 (68.8 to 86.3) | 199 (198 to 200) | -122 [-133, -111] undecided | 229 (227 to 230) | 81.2 (80.6 to 81.8) | +148 [+144, +151] undecided |
| zone_trips_10000 | 16 | 220 (205 to 236) | 1,369 (355 to 2,383) | -1,148 [-2,210, -125] undecided | 54.7 (32.0 to 77.4) | 26.3 (7.75 to 44.9) | +28.4 [-12.7, +69.8] undecided |
| trips_10000 | 64 | 311 (293 to 329) | 714 (711 to 718) | -404 [-438, -372] undecided | 228 (227 to 229) | 82.0 (81.5 to 82.5) | +146 [+143, +150] undecided |
| zone_trips_10000 | 64 | 919 (678 to 1,161) | 3,489 (1,338 to 5,640) | -2,570 [-4,966, -162] undecided | 58.9 (39.0 to 78.9) | 25.3 (5.00 to 45.6) | +33.6 [-7.28, +74.1] undecided |
| trips_100000 | 1 | 88.1 (87.9 to 88.4) | 409 (408 to 411) | -321 [-326, -316] undecided | 11.2 (11.1 to 11.4) | 2.50 (2.50 to 2.50) | +8.75 [+8.60, +8.93] undecided |
| zone_trips_100000 | 1 | 367 (366 to 369) | 686 (681 to 691) | -319 [-327, -310] undecided | 2.69 (2.62 to 2.75) | 1.50 (1.50 to 1.50) | +1.19 [+1.11, +1.26] undecided |
| trips_100000 | 4 | 203 (168 to 239) | 606 (572 to 641) | -403 [-480, -329] undecided | 21.9 (21.5 to 22.2) | 7.00 (6.88 to 7.12) | +14.9 [+13.9, +16.0] undecided |
| zone_trips_100000 | 4 | 652 (649 to 654) | 1,192 (1,107 to 1,276) | -540 [-638, -441] undecided | 6.12 (6.00 to 6.25) | 3.31 (3.00 to 3.62) | +2.81 [+2.37, +3.25] undecided |
| trips_100000 | 16 | 771 (699 to 844) | 1,995 (1,905 to 2,085) | -1,224 [-1,553, -1,028] undecided | 23.0 (22.9 to 23.1) | 8.75 (8.62 to 8.88) | +14.2 [+13.1, +15.6] undecided |
| zone_trips_100000 | 16 | 2,491 (2,124 to 2,857) | 4,517 (4,326 to 4,709) | -2,027 [-2,689, -979] undecided | 6.56 (6.25 to 6.88) | 3.69 (3.38 to 4.00) | +2.88 [+2.15, +3.58] undecided |
| trips_100000 | 64 | 3,321 (3,273 to 3,369) | 7,219 (6,775 to 7,662) | -3,898 [-4,996, -3,352] undecided | 20.0 (20.0 to 20.0) | 7.06 (6.75 to 7.38) | +12.9 [+12.1, +13.8] undecided |
| zone_trips_100000 | 64 | 7,931 (6,653 to 9,208) | 7,466 (7,377 to 7,555) | +465 [-867, +1,838] undecided | 5.75 (5.00 to 6.50) | 1.62 (1.62 to 1.62) | +4.12 [+3.34, +5.09] undecided |

### Volume forms against PostGraphile v5

| Form | Clients | Provisa p50 ms | PostGraphile v5 p50 ms | Provisa less PostGraphile v5 | Provisa req/s | PostGraphile v5 req/s | Provisa less PostGraphile v5 |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.64 (0.61 to 0.66) | 0.95 (0.92 to 0.97) | -0.31 [-0.36, -0.26] undecided | 1,504 (1,469 to 1,539) | 1,004 (980 to 1,027) | +500 [+441, +560] undecided |
| zone_trips_1 | 1 | 0.75 (0.74 to 0.77) | 1.06 (1.01 to 1.11) | -0.31 [-0.37, -0.24] undecided | 1,261 (1,238 to 1,284) | 906 (871 to 941) | +355 [+295, +414] undecided |
| trips_1 | 4 | 0.75 (0.69 to 0.82) | 1.19 (1.18 to 1.21) | -0.44 [-0.52, -0.36] undecided | 5,136 (4,758 to 5,514) | 3,107 (3,066 to 3,148) | +2,029 [+1,600, +2,456] undecided |
| zone_trips_1 | 4 | 0.71 (0.68 to 0.73) | 1.37 (1.33 to 1.42) | -0.66 [-0.74, -0.60] undecided | 5,368 (5,163 to 5,574) | 2,773 (2,680 to 2,865) | +2,596 [+2,291, +2,904] undecided |
| trips_1 | 16 | 1.26 (1.25 to 1.27) | 2.24 (2.21 to 2.28) | -0.98 [-1.03, -0.95] undecided | 11,107 (10,832 to 11,383) | 6,490 (6,425 to 6,555) | +4,617 [+4,214, +5,032] undecided |
| zone_trips_1 | 16 | 1.17 (1.14 to 1.20) | 2.81 (2.70 to 2.92) | -1.64 [-1.81, -1.50] undecided | 12,017 (11,802 to 12,232) | 5,347 (5,146 to 5,548) | +6,670 [+6,228, +7,108] undecided |
| trips_1 | 64 | 3.39 (3.34 to 3.45) | 8.96 (8.70 to 9.22) | -5.57 [-6.10, -5.27] undecided | 16,762 (16,466 to 17,058) | 6,741 (6,609 to 6,872) | +10,021 [+9,520, +10,562] undecided |
| zone_trips_1 | 64 | 3.37 (3.28 to 3.46) | 11.0 (11.0 to 11.1) | -7.68 [-7.96, -7.60] undecided | 17,178 (16,945 to 17,412) | 5,531 (5,415 to 5,646) | +11,648 [+11,221, +12,104] undecided |
| trips_10 | 1 | 0.80 (0.79 to 0.81) | 1.02 (1.02 to 1.03) | -0.22 [-0.24, -0.21] undecided | 1,165 (1,130 to 1,199) | 927 (926 to 928) | +238 [+193, +280] undecided |
| zone_trips_10 | 1 | 0.81 (0.79 to 0.83) | 1.20 (1.19 to 1.22) | -0.39 [-0.43, -0.36] undecided | 1,145 (1,122 to 1,169) | 799 (786 to 812) | +346 [+310, +387] undecided |
| trips_10 | 4 | 0.75 (0.74 to 0.76) | 1.33 (1.29 to 1.36) | -0.58 [-0.63, -0.53] undecided | 5,074 (4,977 to 5,172) | 2,857 (2,771 to 2,944) | +2,217 [+2,034, +2,404] undecided |
| zone_trips_10 | 4 | 0.79 (0.78 to 0.80) | 1.49 (1.47 to 1.52) | -0.71 [-0.75, -0.67] undecided | 4,859 (4,845 to 4,872) | 2,537 (2,496 to 2,578) | +2,322 [+2,257, +2,384] undecided |
| trips_10 | 16 | 1.28 (1.27 to 1.29) | 3.06 (2.96 to 3.17) | -1.78 [-1.92, -1.69] undecided | 10,648 (10,505 to 10,791) | 5,004 (4,933 to 5,076) | +5,644 [+5,385, +5,918] undecided |
| zone_trips_10 | 16 | 1.35 (1.34 to 1.36) | 3.10 (3.05 to 3.15) | -1.75 [-1.81, -1.67] undecided | 10,632 (10,602 to 10,662) | 4,854 (4,764 to 4,944) | +5,778 [+5,588, +5,994] undecided |
| trips_10 | 64 | 3.93 (3.93 to 3.93) | 10.9 (10.7 to 11.0) | -6.93 [-7.27, -6.72] undecided | 14,830 (14,777 to 14,882) | 5,565 (5,486 to 5,644) | +9,265 [+8,993, +9,551] undecided |
| zone_trips_10 | 64 | 4.15 (4.13 to 4.17) | 12.6 (12.3 to 12.9) | -8.46 [-8.87, -8.13] undecided | 14,914 (14,757 to 15,071) | 4,877 (4,781 to 4,972) | +10,037 [+9,727, +10,348] undecided |
| trips_100 | 1 | 0.98 (0.98 to 0.99) | 1.76 (1.72 to 1.80) | -0.77 [-0.81, -0.73] undecided | 939 (933 to 945) | 542 (532 to 552) | +397 [+378, +416] undecided |
| zone_trips_100 | 1 | 1.35 (1.29 to 1.41) | 2.28 (2.28 to 2.28) | -0.93 [-1.00, -0.87] undecided | 728 (697 to 758) | 428 (427 to 428) | +300 [+268, +332] undecided |
| trips_100 | 4 | 1.01 (1.01 to 1.02) | 2.49 (2.44 to 2.55) | -1.48 [-1.55, -1.42] undecided | 3,820 (3,811 to 3,829) | 1,518 (1,483 to 1,553) | +2,302 [+2,251, +2,356] undecided |
| zone_trips_100 | 4 | 1.81 (1.79 to 1.82) | 3.00 (2.89 to 3.12) | -1.20 [-1.34, -1.07] undecided | 2,197 (2,189 to 2,206) | 1,269 (1,213 to 1,325) | +928 [+861, +997] undecided |
| trips_100 | 16 | 2.16 (2.00 to 2.31) | 6.98 (6.87 to 7.09) | -4.82 [-5.04, -4.53] undecided | 6,435 (6,286 to 6,584) | 2,092 (2,056 to 2,128) | +4,344 [+4,141, +4,569] undecided |
| zone_trips_100 | 16 | 4.95 (4.91 to 4.98) | 6.98 (6.52 to 7.43) | -2.03 [-2.61, -1.40] undecided | 2,851 (2,837 to 2,865) | 2,205 (2,195 to 2,214) | +646 [+590, +695] undecided |
| trips_100 | 64 | 7.61 (7.58 to 7.65) | 29.8 (29.4 to 30.2) | -22.2 [-23.0, -21.6] undecided | 7,716 (7,664 to 7,769) | 2,111 (2,084 to 2,139) | +5,605 [+5,496, +5,735] undecided |
| zone_trips_100 | 64 | 20.1 (19.8 to 20.4) | 28.6 (28.3 to 29.0) | -8.52 [-8.80, -7.13] undecided | 2,824 (2,816 to 2,832) | 2,266 (2,234 to 2,299) | +557 [+495, +618] undecided |
| trips_1000 | 1 | 2.19 (2.15 to 2.23) | 8.31 (8.11 to 8.52) | -6.12 [-6.37, -5.87] undecided | 440 (430 to 450) | 118 (115 to 121) | +322 [+309, +336] undecided |
| zone_trips_1000 | 1 | 5.47 (5.41 to 5.53) | 11.5 (11.4 to 11.7) | -6.07 [-6.29, -5.85] undecided | 181 (179 to 183) | 86.1 (84.8 to 87.4) | +94.9 [+91.6, +98.2] undecided |
| trips_1000 | 4 | 3.20 (3.19 to 3.21) | 14.5 (14.4 to 14.6) | -11.3 [-11.4, -11.1] undecided | 1,207 (1,206 to 1,208) | 270 (268 to 272) | +937 [+929, +946] undecided |
| zone_trips_1000 | 4 | 9.21 (9.05 to 9.37) | 15.3 (14.5 to 16.0) | -6.07 [-6.98, -5.13] undecided | 422 (417 to 427) | 250 (244 to 256) | +172 [+161, +183] undecided |
| trips_1000 | 16 | 9.08 (8.98 to 9.19) | 55.1 (54.8 to 55.5) | -46.0 [-46.5, -45.4] undecided | 1,739 (1,713 to 1,764) | 280 (277 to 282) | +1,459 [+1,418, +1,495] undecided |
| zone_trips_1000 | 16 | 36.3 (36.2 to 36.3) | 48.8 (48.7 to 48.8) | -12.5 [-13.1, -11.9] undecided | 437 (435 to 438) | 305 (305 to 305) | +132 [+127, +136] undecided |
| trips_1000 | 64 | 30.4 (29.8 to 31.0) | 239 (236 to 242) | -209 [-213, -204] undecided | 1,899 (1,883 to 1,916) | 262 (260 to 264) | +1,637 [+1,605, +1,666] undecided |
| zone_trips_1000 | 64 | 146 (141 to 150) | 222 (221 to 223) | -76.3 [-82.8, -69.0] undecided | 436 (435 to 436) | 284 (282 to 286) | +152 [+146, +158] undecided |
| trips_10000 | 1 | 10.5 (10.5 to 10.5) | 71.8 (71.5 to 72.2) | -61.3 [-61.9, -60.9] undecided | 93.2 (93.1 to 93.2) | 13.4 (13.4 to 13.5) | +79.8 [+79.4, +80.1] undecided |
| zone_trips_10000 | 1 | 29.9 (29.9 to 30.0) | 192 (88.1 to 295) | -162 [-266, -58.1] undecided | 33.1 (33.0 to 33.2) | 7.31 (3.38 to 11.2) | +25.8 [+21.8, +29.9] undecided |
| trips_10000 | 4 | 18.6 (18.5 to 18.8) | 144 (143 to 145) | -125 [-126, -123] undecided | 201 (201 to 202) | 26.9 (26.9 to 26.9) | +174 [+172, +177] undecided |
| zone_trips_10000 | 4 | 51.1 (51.0 to 51.2) | 312 (145 to 480) | -261 [-433, -92.6] undecided | 75.8 (75.1 to 76.4) | 17.7 (8.12 to 27.2) | +58.1 [+47.5, +68.4] undecided |
| trips_10000 | 16 | 77.6 (68.8 to 86.3) | 571 (571 to 572) | -494 [-510, -481] undecided | 229 (227 to 230) | 26.8 (26.8 to 26.9) | +202 [+198, +205] undecided |
| zone_trips_10000 | 16 | 220 (205 to 236) | 1,279 (564 to 1,995) | -1,059 [-1,847, -326] undecided | 54.7 (32.0 to 77.4) | 18.6 (8.50 to 28.8) | +36.1 [+2.68, +69.0] undecided |
| trips_10000 | 64 | 311 (293 to 329) | 1,492 (1,437 to 1,548) | -1,181 [-1,309, -1,082] undecided | 228 (227 to 229) | 27.3 (27.2 to 27.4) | +201 [+197, +204] undecided |
| zone_trips_10000 | 64 | 919 (678 to 1,161) | 3,977 (1,748 to 6,206) | -3,058 [-5,531, -585] undecided | 58.9 (39.0 to 78.9) | 20.3 (7.25 to 33.4) | +38.6 [+5.54, +72.2] undecided |
| trips_100000 | 1 | 88.1 (87.9 to 88.4) | 753 (737 to 769) | -665 [-690, -647] undecided | 11.2 (11.1 to 11.4) | 1.31 (1.25 to 1.38) | +9.94 [+9.75, +10.1] undecided |
| zone_trips_100000 | 1 | 367 (366 to 369) | 1,005 (968 to 1,042) | -638 [-684, -597] undecided | 2.69 (2.62 to 2.75) | 1.00 (1.00 to 1.00) | +1.69 [+1.61, +1.76] undecided |
| trips_100000 | 4 | 203 (168 to 239) | 1,524 (1,515 to 1,533) | -1,321 [-1,387, -1,271] undecided | 21.9 (21.5 to 22.2) | 2.50 (2.50 to 2.50) | +19.4 [+18.3, +20.4] undecided |
| zone_trips_100000 | 4 | 652 (649 to 654) | 1,614 (1,439 to 1,789) | -962 [-1,174, -768] undecided | 6.12 (6.00 to 6.25) | 2.62 (2.50 to 2.75) | +3.50 [+3.21, +3.75] undecided |
| trips_100000 | 16 | 771 (699 to 844) | 6,223 (6,050 to 6,397) | -5,452 [-7,153, -3,986] undecided | 23.0 (22.9 to 23.1) | 2.44 (2.38 to 2.50) | +20.6 [+19.4, +21.8] undecided |
| zone_trips_100000 | 16 | 2,491 (2,124 to 2,857) | 7,455 (7,037 to 7,873) | -4,965 [-6,305, -3,682] undecided | 6.56 (6.25 to 6.88) | 2.44 (2.38 to 2.50) | +4.12 [+3.47, +4.64] undecided |
| trips_100000 | 64 | 3,321 (3,273 to 3,369) | 7,272 (6,574 to 7,970) | -3,951 [-6,067, -2,482] undecided | 20.0 (20.0 to 20.0) | 1.69 (1.38 to 2.00) | +18.3 [+17.5, +19.1] undecided |
| zone_trips_100000 | 64 | - | - | PostGraphile v5: no answer ended in a round's window: uncompared | - | - | PostGraphile v5: no answer ended in a round's window: uncompared |

### Volume forms against Constellation (Nhost)

| Form | Clients | Provisa p50 ms | Constellation (Nhost) p50 ms | Provisa less Constellation (Nhost) | Provisa req/s | Constellation (Nhost) req/s | Provisa less Constellation (Nhost) |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.64 (0.61 to 0.66) | 0.88 (0.85 to 0.90) | -0.24 [-0.29, -0.19] undecided | 1,504 (1,469 to 1,539) | 1,102 (1,070 to 1,134) | +402 [+335, +469] undecided |
| zone_trips_1 | 1 | 0.75 (0.74 to 0.77) | 0.92 (0.88 to 0.95) | -0.17 [-0.22, -0.11] undecided | 1,261 (1,238 to 1,284) | 1,059 (1,021 to 1,096) | +202 [+139, +265] undecided |
| trips_1 | 4 | 0.75 (0.69 to 0.82) | 0.98 (0.96 to 1.00) | -0.23 [-0.31, -0.14] undecided | 5,136 (4,758 to 5,514) | 3,864 (3,789 to 3,938) | +1,272 [+806, +1,735] undecided |
| zone_trips_1 | 4 | 0.71 (0.68 to 0.73) | 1.04 (1.02 to 1.06) | -0.33 [-0.38, -0.28] undecided | 5,368 (5,163 to 5,574) | 3,671 (3,589 to 3,753) | +1,697 [+1,409, +1,998] undecided |
| trips_1 | 16 | 1.26 (1.25 to 1.27) | 1.18 (1.16 to 1.20) | +0.08 [+0.05, +0.14] undecided | 11,107 (10,832 to 11,383) | 12,370 (12,117 to 12,622) | -1,262 [-1,821, -707] undecided |
| zone_trips_1 | 16 | 1.17 (1.14 to 1.20) | 1.30 (1.28 to 1.32) | -0.13 [-0.18, -0.07] undecided | 12,017 (11,802 to 12,232) | 11,240 (11,044 to 11,437) | +776 [+342, +1,236] undecided |
| trips_1 | 64 | 3.39 (3.34 to 3.45) | 3.31 (3.25 to 3.37) | +0.08 [-0.04, +0.26] undecided | 16,762 (16,466 to 17,058) | 16,929 (16,629 to 17,229) | -167 [-862, +513] undecided |
| zone_trips_1 | 64 | 3.37 (3.28 to 3.46) | 3.81 (3.70 to 3.93) | -0.45 [-0.70, -0.27] undecided | 17,178 (16,945 to 17,412) | 14,681 (14,278 to 15,083) | +2,497 [+1,779, +3,155] undecided |
| trips_10 | 1 | 0.80 (0.79 to 0.81) | 0.87 (0.82 to 0.91) | -0.07 [-0.12, -0.01] undecided | 1,165 (1,130 to 1,199) | 1,117 (1,058 to 1,176) | +47.7 [-47.1, +142] undecided |
| zone_trips_10 | 1 | 0.81 (0.79 to 0.83) | 1.01 (0.99 to 1.03) | -0.20 [-0.24, -0.16] undecided | 1,145 (1,122 to 1,169) | 957 (938 to 977) | +188 [+143, +231] undecided |
| trips_10 | 4 | 0.75 (0.74 to 0.76) | 1.01 (0.99 to 1.03) | -0.26 [-0.29, -0.23] undecided | 5,074 (4,977 to 5,172) | 3,774 (3,708 to 3,840) | +1,301 [+1,130, +1,466] undecided |
| zone_trips_10 | 4 | 0.79 (0.78 to 0.80) | 1.16 (1.14 to 1.17) | -0.37 [-0.40, -0.34] undecided | 4,859 (4,845 to 4,872) | 3,320 (3,276 to 3,364) | +1,539 [+1,473, +1,602] undecided |
| trips_10 | 16 | 1.28 (1.27 to 1.29) | 1.23 (1.21 to 1.25) | +0.05 [+0.03, +0.10] undecided | 10,648 (10,505 to 10,791) | 12,016 (11,817 to 12,214) | -1,368 [-1,754, -988] undecided |
| zone_trips_10 | 16 | 1.35 (1.34 to 1.36) | 1.60 (1.57 to 1.62) | -0.25 [-0.29, -0.20] undecided | 10,632 (10,602 to 10,662) | 9,403 (9,248 to 9,557) | +1,229 [+962, +1,483] undecided |
| trips_10 | 64 | 3.93 (3.93 to 3.93) | 3.51 (3.42 to 3.60) | +0.42 [+0.33, +0.67] undecided | 14,830 (14,777 to 14,882) | 16,040 (15,637 to 16,444) | -1,211 [-1,875, -578] undecided |
| zone_trips_10 | 64 | 4.15 (4.13 to 4.17) | 5.62 (5.43 to 5.82) | -1.47 [-1.71, -1.24] undecided | 14,914 (14,757 to 15,071) | 10,869 (10,495 to 11,243) | +4,045 [+3,493, +4,631] undecided |
| trips_100 | 1 | 0.98 (0.98 to 0.99) | 1.21 (1.17 to 1.25) | -0.23 [-0.27, -0.18] undecided | 939 (933 to 945) | 802 (775 to 829) | +137 [+101, +171] undecided |
| zone_trips_100 | 1 | 1.35 (1.29 to 1.41) | 1.77 (1.75 to 1.78) | -0.42 [-0.50, -0.34] undecided | 728 (697 to 758) | 552 (547 to 557) | +176 [+140, +212] undecided |
| trips_100 | 4 | 1.01 (1.01 to 1.02) | 1.36 (1.32 to 1.40) | -0.35 [-0.40, -0.31] undecided | 3,820 (3,811 to 3,829) | 2,825 (2,750 to 2,901) | +995 [+900, +1,083] undecided |
| zone_trips_100 | 4 | 1.81 (1.79 to 1.82) | 2.41 (2.37 to 2.45) | -0.61 [-0.69, -0.56] undecided | 2,197 (2,189 to 2,206) | 1,645 (1,612 to 1,679) | +552 [+505, +599] undecided |
| trips_100 | 16 | 2.16 (2.00 to 2.31) | 2.45 (2.41 to 2.48) | -0.29 [-0.47, -0.08] undecided | 6,435 (6,286 to 6,584) | 6,305 (6,217 to 6,394) | +130 [-119, +409] undecided |
| zone_trips_100 | 16 | 4.95 (4.91 to 4.98) | 6.95 (6.87 to 7.03) | -2.00 [-2.07, -1.73] undecided | 2,851 (2,837 to 2,865) | 2,224 (2,207 to 2,241) | +627 [+572, +686] undecided |
| trips_100 | 64 | 7.61 (7.58 to 7.65) | 9.39 (9.16 to 9.62) | -1.78 [-2.05, -1.36] undecided | 7,716 (7,664 to 7,769) | 6,720 (6,555 to 6,885) | +996 [+743, +1,232] undecided |
| zone_trips_100 | 64 | 20.1 (19.8 to 20.4) | 29.2 (29.0 to 29.3) | -9.09 [-8.98, -7.74] undecided | 2,824 (2,816 to 2,832) | 2,187 (2,180 to 2,194) | +637 [+595, +686] undecided |
| trips_1000 | 1 | 2.19 (2.15 to 2.23) | 4.02 (3.94 to 4.09) | -1.82 [-1.94, -1.71] undecided | 440 (430 to 450) | 244 (238 to 249) | +196 [+181, +212] undecided |
| zone_trips_1000 | 1 | 5.47 (5.41 to 5.53) | 8.07 (7.93 to 8.21) | -2.60 [-2.80, -2.40] undecided | 181 (179 to 183) | 123 (121 to 125) | +57.9 [+53.6, +62.3] undecided |
| trips_1000 | 4 | 3.20 (3.19 to 3.21) | 5.91 (5.83 to 5.99) | -2.71 [-2.83, -2.60] undecided | 1,207 (1,206 to 1,208) | 664 (656 to 673) | +542 [+529, +558] undecided |
| zone_trips_1000 | 4 | 9.21 (9.05 to 9.37) | 13.2 (12.9 to 13.5) | -3.97 [-4.44, -3.52] undecided | 422 (417 to 427) | 298 (291 to 306) | +124 [+112, +136] undecided |
| trips_1000 | 16 | 9.08 (8.98 to 9.19) | 20.8 (20.7 to 21.0) | -11.8 [-12.1, -11.3] undecided | 1,739 (1,713 to 1,764) | 766 (761 to 771) | +973 [+932, +1,011] undecided |
| zone_trips_1000 | 16 | 36.3 (36.2 to 36.3) | 52.2 (51.7 to 52.7) | -16.0 [-16.7, -15.2] undecided | 437 (435 to 438) | 308 (305 to 310) | +129 [+124, +134] undecided |
| trips_1000 | 64 | 30.4 (29.8 to 31.0) | 81.7 (81.2 to 82.2) | -51.3 [-52.3, -49.7] undecided | 1,899 (1,883 to 1,916) | 774 (773 to 776) | +1,125 [+1,091, +1,153] undecided |
| zone_trips_1000 | 64 | 146 (141 to 150) | 207 (205 to 209) | -61.1 [-67.6, -53.6] undecided | 436 (435 to 436) | 308 (306 to 310) | +128 [+122, +133] undecided |
| trips_10000 | 1 | 10.5 (10.5 to 10.5) | 30.0 (29.8 to 30.3) | -19.5 [-19.8, -19.2] undecided | 93.2 (93.1 to 93.2) | 33.0 (32.9 to 33.1) | +60.2 [+59.9, +60.5] undecided |
| zone_trips_10000 | 1 | 29.9 (29.9 to 30.0) | 159 (50.5 to 267) | -129 [-238, -20.5] undecided | 33.1 (33.0 to 33.2) | 11.8 (3.75 to 19.8) | +21.4 [+13.2, +29.5] undecided |
| trips_10000 | 4 | 18.6 (18.5 to 18.8) | 50.9 (50.8 to 50.9) | -32.2 [-32.5, -31.9] undecided | 201 (201 to 202) | 78.1 (77.9 to 78.2) | +123 [+121, +126] undecided |
| zone_trips_10000 | 4 | 51.1 (51.0 to 51.2) | 315 (88.2 to 542) | -264 [-492, -36.9] undecided | 75.8 (75.1 to 76.4) | 26.2 (7.50 to 45.0) | +49.5 [+29.6, +69.1] undecided |
| trips_10000 | 16 | 77.6 (68.8 to 86.3) | 204 (201 to 206) | -126 [-140, -115] undecided | 229 (227 to 230) | 78.8 (78.2 to 79.2) | +150 [+146, +153] undecided |
| zone_trips_10000 | 16 | 220 (205 to 236) | 1,526 (346 to 2,705) | -1,305 [-2,519, -112] undecided | 54.7 (32.0 to 77.4) | 26.2 (7.38 to 45.1) | +28.4 [-13.6, +70.1] undecided |
| trips_10000 | 64 | 311 (293 to 329) | 803 (783 to 822) | -492 [-528, -452] undecided | 228 (227 to 229) | 78.1 (78.1 to 78.1) | +150 [+147, +153] undecided |
| zone_trips_10000 | 64 | 919 (678 to 1,161) | 4,796 (1,399 to 8,193) | -3,877 [-7,517, -224] undecided | 58.9 (39.0 to 78.9) | 27.2 (7.50 to 47.0) | +31.7 [-8.59, +71.6] undecided |
| trips_100000 | 1 | 88.1 (87.9 to 88.4) | 284 (283 to 285) | -196 [-199, -195] undecided | 11.2 (11.1 to 11.4) | 3.50 (3.50 to 3.50) | +7.75 [+7.59, +7.94] undecided |
| zone_trips_100000 | 1 | 367 (366 to 369) | 566 (560 to 572) | -199 [-208, -190] undecided | 2.69 (2.62 to 2.75) | 1.75 (1.75 to 1.75) | +0.94 [+0.86, +1.01] undecided |
| trips_100000 | 4 | 203 (168 to 239) | 511 (508 to 513) | -308 [-364, -268] undecided | 21.9 (21.5 to 22.2) | 7.94 (7.88 to 8.00) | +13.9 [+12.8, +15.0] undecided |
| zone_trips_100000 | 4 | 652 (649 to 654) | 1,071 (1,050 to 1,092) | -419 [-450, -392] undecided | 6.12 (6.00 to 6.25) | 4.00 (4.00 to 4.00) | +2.12 [+1.97, +2.28] undecided |
| trips_100000 | 16 | 771 (699 to 844) | 2,268 (2,235 to 2,302) | -1,497 [-1,728, -948] undecided | 23.0 (22.9 to 23.1) | 8.12 (7.88 to 8.38) | +14.9 [+13.6, +16.4] undecided |
| zone_trips_100000 | 16 | 2,491 (2,124 to 2,857) | 3,748 (2,747 to 4,750) | -1,257 [-2,833, +177] undecided | 6.56 (6.25 to 6.88) | 3.31 (3.12 to 3.50) | +3.25 [+2.51, +3.88] undecided |
| trips_100000 | 64 | 3,321 (3,273 to 3,369) | 7,977 (7,366 to 8,589) | -4,656 [-5,445, -3,955] undecided | 20.0 (20.0 to 20.0) | 8.00 (7.75 to 8.25) | +12.0 [+11.2, +12.8] undecided |
| zone_trips_100000 | 64 | 7,931 (6,653 to 9,208) | 7,031 (5,964 to 8,098) | +900 [-1,428, +3,248] undecided | 5.75 (5.00 to 6.50) | 1.62 (1.38 to 1.88) | +4.12 [+3.13, +5.23] undecided |

### Volume forms against Apollo Server + Prisma

| Form | Clients | Provisa p50 ms | Apollo Server + Prisma p50 ms | Provisa less Apollo Server + Prisma | Provisa req/s | Apollo Server + Prisma req/s | Provisa less Apollo Server + Prisma |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | 0.64 (0.61 to 0.66) | 1.15 (1.12 to 1.17) | -0.51 [-0.56, -0.47] undecided | 1,504 (1,469 to 1,539) | 833 (823 to 844) | +671 [+625, +716] undecided |
| zone_trips_1 | 1 | 0.75 (0.74 to 0.77) | 1.75 (1.72 to 1.78) | -0.99 [-1.04, -0.94] undecided | 1,261 (1,238 to 1,284) | 551 (538 to 565) | +709 [+672, +750] undecided |
| trips_1 | 4 | 0.75 (0.69 to 0.82) | 1.51 (1.44 to 1.58) | -0.76 [-0.89, -0.63] undecided | 5,136 (4,758 to 5,514) | 2,422 (2,281 to 2,562) | +2,714 [+2,189, +3,238] undecided |
| zone_trips_1 | 4 | 0.71 (0.68 to 0.73) | 2.30 (2.22 to 2.38) | -1.59 [-1.70, -1.49] undecided | 5,368 (5,163 to 5,574) | 1,650 (1,590 to 1,709) | +3,719 [+3,446, +3,985] undecided |
| trips_1 | 16 | 1.26 (1.25 to 1.27) | 2.69 (2.52 to 2.87) | -1.43 [-1.69, -1.22] undecided | 11,107 (10,832 to 11,383) | 5,598 (5,291 to 5,905) | +5,509 [+4,876, +6,106] undecided |
| zone_trips_1 | 16 | 1.17 (1.14 to 1.20) | 4.98 (4.88 to 5.08) | -3.81 [-3.96, -3.70] undecided | 12,017 (11,802 to 12,232) | 3,012 (2,924 to 3,099) | +9,005 [+8,675, +9,359] undecided |
| trips_1 | 64 | 3.39 (3.34 to 3.45) | 10.2 (9.96 to 10.5) | -6.84 [-7.37, -6.55] undecided | 16,762 (16,466 to 17,058) | 5,882 (5,702 to 6,062) | +10,880 [+10,315, +11,478] undecided |
| zone_trips_1 | 64 | 3.37 (3.28 to 3.46) | 20.3 (19.7 to 20.9) | -16.9 [-17.6, -16.2] undecided | 17,178 (16,945 to 17,412) | 3,013 (2,914 to 3,111) | +14,165 [+13,755, +14,639] undecided |
| trips_10 | 1 | 0.80 (0.79 to 0.81) | 1.34 (1.33 to 1.35) | -0.54 [-0.56, -0.53] undecided | 1,165 (1,130 to 1,199) | 707 (707 to 708) | +457 [+413, +499] undecided |
| zone_trips_10 | 1 | 0.81 (0.79 to 0.83) | 2.05 (2.00 to 2.11) | -1.24 [-1.31, -1.17] undecided | 1,145 (1,122 to 1,169) | 463 (452 to 474) | +682 [+647, +720] undecided |
| trips_10 | 4 | 0.75 (0.74 to 0.76) | 1.76 (1.69 to 1.83) | -1.01 [-1.09, -0.93] undecided | 5,074 (4,977 to 5,172) | 2,117 (2,035 to 2,199) | +2,958 [+2,767, +3,145] undecided |
| zone_trips_10 | 4 | 0.79 (0.78 to 0.80) | 2.76 (2.61 to 2.91) | -1.97 [-2.15, -1.81] undecided | 4,859 (4,845 to 4,872) | 1,356 (1,284 to 1,428) | +3,503 [+3,409, +3,595] undecided |
| trips_10 | 16 | 1.28 (1.27 to 1.29) | 3.92 (3.85 to 3.99) | -2.64 [-2.72, -2.53] undecided | 10,648 (10,505 to 10,791) | 3,526 (3,442 to 3,610) | +7,122 [+6,862, +7,419] undecided |
| zone_trips_10 | 16 | 1.35 (1.34 to 1.36) | 6.74 (6.64 to 6.85) | -5.40 [-5.60, -5.28] undecided | 10,632 (10,602 to 10,662) | 2,188 (2,114 to 2,262) | +8,444 [+8,263, +8,645] undecided |
| trips_10 | 64 | 3.93 (3.93 to 3.93) | 17.1 (16.6 to 17.6) | -13.2 [-14.0, -12.6] undecided | 14,830 (14,777 to 14,882) | 3,520 (3,418 to 3,623) | +11,309 [+10,989, +11,619] undecided |
| zone_trips_10 | 64 | 4.15 (4.13 to 4.17) | 28.9 (28.1 to 29.8) | -24.8 [-25.9, -23.9] undecided | 14,914 (14,757 to 15,071) | 2,154 (2,092 to 2,216) | +12,760 [+12,476, +13,032] undecided |
| trips_100 | 1 | 0.98 (0.98 to 0.99) | 3.36 (3.24 to 3.47) | -2.37 [-2.48, -2.25] undecided | 939 (933 to 945) | 277 (268 to 287) | +662 [+644, +678] undecided |
| zone_trips_100 | 1 | 1.35 (1.29 to 1.41) | 4.48 (4.26 to 4.71) | -3.14 [-3.42, -2.84] undecided | 728 (697 to 758) | 208 (200 to 215) | +520 [+481, +559] undecided |
| trips_100 | 4 | 1.01 (1.01 to 1.02) | 5.58 (5.32 to 5.84) | -4.57 [-4.82, -4.31] undecided | 3,820 (3,811 to 3,829) | 655 (630 to 680) | +3,165 [+3,121, +3,207] undecided |
| zone_trips_100 | 4 | 1.81 (1.79 to 1.82) | 7.37 (7.16 to 7.58) | -5.56 [-5.81, -5.32] undecided | 2,197 (2,189 to 2,206) | 503 (499 to 507) | +1,694 [+1,676, +1,713] undecided |
| trips_100 | 16 | 2.16 (2.00 to 2.31) | 21.6 (21.1 to 22.2) | -19.5 [-20.2, -18.8] undecided | 6,435 (6,286 to 6,584) | 737 (718 to 755) | +5,698 [+5,503, +5,918] undecided |
| zone_trips_100 | 16 | 4.95 (4.91 to 4.98) | 25.2 (24.7 to 25.6) | -20.2 [-20.6, -19.4] undecided | 2,851 (2,837 to 2,865) | 620 (607 to 633) | +2,231 [+2,182, +2,280] undecided |
| trips_100 | 64 | 7.61 (7.58 to 7.65) | 88.1 (86.9 to 89.4) | -80.5 [-83.8, -79.4] undecided | 7,716 (7,664 to 7,769) | 707 (692 to 723) | +7,009 [+6,885, +7,135] undecided |
| zone_trips_100 | 64 | 20.1 (19.8 to 20.4) | 108 (106 to 109) | -87.7 [-88.9, -84.8] undecided | 2,824 (2,816 to 2,832) | 583 (572 to 594) | +2,241 [+2,197, +2,282] undecided |
| trips_1000 | 1 | 2.19 (2.15 to 2.23) | 24.9 (24.7 to 25.1) | -22.7 [-22.9, -22.5] undecided | 440 (430 to 450) | 39.2 (39.2 to 39.2) | +401 [+389, +412] undecided |
| zone_trips_1000 | 1 | 5.47 (5.41 to 5.53) | 28.2 (27.6 to 28.8) | -22.7 [-23.4, -22.1] undecided | 181 (179 to 183) | 34.5 (33.9 to 35.1) | +146 [+144, +149] undecided |
| trips_1000 | 4 | 3.20 (3.19 to 3.21) | 47.5 (46.9 to 48.2) | -44.3 [-45.1, -43.6] undecided | 1,207 (1,206 to 1,208) | 80.5 (79.5 to 81.5) | +1,126 [+1,119, +1,135] undecided |
| zone_trips_1000 | 4 | 9.21 (9.05 to 9.37) | 53.5 (53.1 to 53.9) | -44.3 [-44.9, -43.5] undecided | 422 (417 to 427) | 72.6 (72.1 to 73.0) | +350 [+343, +355] undecided |
| trips_1000 | 16 | 9.08 (8.98 to 9.19) | 206 (205 to 207) | -197 [-199, -195] undecided | 1,739 (1,713 to 1,764) | 73.9 (72.8 to 75.1) | +1,665 [+1,627, +1,703] undecided |
| zone_trips_1000 | 16 | 36.3 (36.2 to 36.3) | 218 (217 to 219) | -182 [-184, -180] undecided | 437 (435 to 438) | 71.6 (71.0 to 72.2) | +365 [+361, +369] undecided |
| trips_1000 | 64 | 30.4 (29.8 to 31.0) | 795 (779 to 810) | -764 [-795, -739] undecided | 1,899 (1,883 to 1,916) | 72.4 (71.4 to 73.5) | +1,827 [+1,797, +1,855] undecided |
| zone_trips_1000 | 64 | 146 (141 to 150) | 912 (874 to 951) | -766 [-812, -711] undecided | 436 (435 to 436) | 70.9 (70.4 to 71.5) | +365 [+361, +370] undecided |
| trips_10000 | 1 | 10.5 (10.5 to 10.5) | 238 (236 to 240) | -227 [-233, -224] undecided | 93.2 (93.1 to 93.2) | 4.06 (4.00 to 4.12) | +89.1 [+88.8, +89.4] undecided |
| zone_trips_10000 | 1 | 29.9 (29.9 to 30.0) | 244 (240 to 247) | -214 [-220, -210] undecided | 33.1 (33.0 to 33.2) | 3.94 (3.88 to 4.00) | +29.2 [+29.0, +29.4] undecided |
| trips_10000 | 4 | 18.6 (18.5 to 18.8) | 527 (520 to 534) | -508 [-520, -492] undecided | 201 (201 to 202) | 7.56 (7.50 to 7.62) | +194 [+191, +196] undecided |
| zone_trips_10000 | 4 | 51.1 (51.0 to 51.2) | 532 (532 to 533) | -481 [-493, -475] undecided | 75.8 (75.1 to 76.4) | 7.44 (7.38 to 7.50) | +68.3 [+66.3, +69.3] undecided |
| trips_10000 | 16 | 77.6 (68.8 to 86.3) | 1,558 (1,534 to 1,581) | -1,480 [-1,782, -1,057] undecided | 229 (227 to 230) | 7.88 (7.75 to 8.00) | +221 [+217, +224] undecided |
| zone_trips_10000 | 16 | 220 (205 to 236) | 2,105 (2,063 to 2,147) | -1,885 [-2,004, -1,486] undecided | 54.7 (32.0 to 77.4) | 8.19 (8.12 to 8.25) | +46.5 [+21.7, +69.9] undecided |
| trips_10000 | 64 | 311 (293 to 329) | 3,529 (3,304 to 3,754) | -3,218 [-3,882, -2,884] undecided | 228 (227 to 229) | 7.19 (7.00 to 7.38) | +221 [+218, +224] undecided |
| zone_trips_10000 | 64 | 919 (678 to 1,161) | 5,848 (5,232 to 6,464) | -4,929 [-6,061, -3,702] undecided | 58.9 (39.0 to 78.9) | 6.62 (6.50 to 6.75) | +52.3 [+30.7, +73.9] undecided |
| trips_100000 | 1 | 88.1 (87.9 to 88.4) | 2,524 (2,436 to 2,613) | -2,436 [-2,663, -2,330] undecided | 11.2 (11.1 to 11.4) | 0.38 (0.38 to 0.38) | +10.9 [+10.7, +11.1] undecided |
| zone_trips_100000 | 1 | 367 (366 to 369) | 2,959 (2,837 to 3,080) | -2,591 [-2,732, -2,363] undecided | 2.69 (2.62 to 2.75) | 0.38 (0.38 to 0.38) | +2.31 [+2.24, +2.38] undecided |
| trips_100000 | 4 | 203 (168 to 239) | 5,803 (5,736 to 5,871) | -5,600 [-5,862, -5,246] undecided | 21.9 (21.5 to 22.2) | 0.50 (0.50 to 0.50) | +21.4 [+20.3, +22.5] undecided |
| zone_trips_100000 | 4 | 652 (649 to 654) | 6,165 (6,073 to 6,256) | -5,513 [-5,944, -5,390] undecided | 6.12 (6.00 to 6.25) | 0.50 (0.50 to 0.50) | +5.62 [+5.47, +5.77] undecided |
| trips_100000 | 16 | 771 (699 to 844) | 5,720 (5,620 to 5,820) | -4,949 [-5,225, -4,728] undecided | 23.0 (22.9 to 23.1) | 0.50 (0.50 to 0.50) | +22.5 [+21.4, +23.9] undecided |
| zone_trips_100000 | 16 | 2,491 (2,124 to 2,857) | 7,621 (7,433 to 7,809) | -5,130 [-5,746, -4,369] undecided | 6.56 (6.25 to 6.88) | 0.50 (0.50 to 0.50) | +6.06 [+5.54, +6.48] undecided |
| trips_100000 | 64 | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared |
| zone_trips_100000 | 64 | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared | - | - | Apollo Server + Prisma: no answer ended in a round's window: uncompared |

### Each product's best step

| Product | Form | Clients | Req/s | Load generator share | Client-limited |
|---|---|---|---|---|---|
| Provisa | trips_1 | 64 | 16,762 | 0.65 |  |
| Provisa | zone_trips_1 | 64 | 17,178 | 0.65 |  |
| Provisa | trips_10 | 64 | 14,830 | 0.57 |  |
| Provisa | zone_trips_10 | 64 | 14,914 | 0.56 |  |
| Provisa | trips_100 | 64 | 7,716 | 0.30 |  |
| Provisa | zone_trips_100 | 16 | 2,851 | 0.13 |  |
| Provisa | trips_1000 | 64 | 1,899 | 0.10 |  |
| Provisa | zone_trips_1000 | 16 | 437 | 0.03 |  |
| Provisa | trips_10000 | 16 | 229 | 0.04 |  |
| Provisa | zone_trips_10000 | 4 | 75.75 | 0.05 |  |
| Provisa | trips_100000 | 16 | 23.00 | 0.03 |  |
| Provisa | zone_trips_100000 | 16 | 6.56 | 0.01 |  |
| Hasura v2 Community Edition | trips_1 | 16 | 2,884 | 0.14 |  |
| Hasura v2 Community Edition | zone_trips_1 | 16 | 2,209 | 0.12 |  |
| Hasura v2 Community Edition | trips_10 | 16 | 2,437 | 0.13 |  |
| Hasura v2 Community Edition | zone_trips_10 | 16 | 2,054 | 0.11 |  |
| Hasura v2 Community Edition | trips_100 | 16 | 2,598 | 0.14 |  |
| Hasura v2 Community Edition | zone_trips_100 | 16 | 2,191 | 0.14 |  |
| Hasura v2 Community Edition | trips_1000 | 64 | 779 | 0.06 |  |
| Hasura v2 Community Edition | zone_trips_1000 | 64 | 308 | 0.03 |  |
| Hasura v2 Community Edition | trips_10000 | 64 | 82.00 | 0.03 |  |
| Hasura v2 Community Edition | zone_trips_10000 | 16 | 26.31 | 0.02 |  |
| Hasura v2 Community Edition | trips_100000 | 16 | 8.75 | 0.03 |  |
| Hasura v2 Community Edition | zone_trips_100000 | 16 | 3.69 | 0.01 |  |
| PostGraphile v5 | trips_1 | 64 | 6,741 | 0.25 |  |
| PostGraphile v5 | zone_trips_1 | 64 | 5,531 | 0.21 |  |
| PostGraphile v5 | trips_10 | 64 | 5,565 | 0.20 |  |
| PostGraphile v5 | zone_trips_10 | 64 | 4,877 | 0.18 |  |
| PostGraphile v5 | trips_100 | 64 | 2,111 | 0.10 |  |
| PostGraphile v5 | zone_trips_100 | 64 | 2,266 | 0.10 |  |
| PostGraphile v5 | trips_1000 | 16 | 280 | 0.03 |  |
| PostGraphile v5 | zone_trips_1000 | 16 | 305 | 0.03 |  |
| PostGraphile v5 | trips_10000 | 64 | 27.31 | 0.01 |  |
| PostGraphile v5 | zone_trips_10000 | 64 | 20.31 | 0.01 |  |
| PostGraphile v5 | trips_100000 | 4 | 2.50 | 0.02 |  |
| PostGraphile v5 | zone_trips_100000 | 4 | 2.62 | 0.02 |  |
| Constellation (Nhost) | trips_1 | 64 | 16,929 | 0.69 |  |
| Constellation (Nhost) | zone_trips_1 | 64 | 14,681 | 0.62 |  |
| Constellation (Nhost) | trips_10 | 64 | 16,040 | 0.67 |  |
| Constellation (Nhost) | zone_trips_10 | 64 | 10,869 | 0.44 |  |
| Constellation (Nhost) | trips_100 | 64 | 6,720 | 0.29 |  |
| Constellation (Nhost) | zone_trips_100 | 16 | 2,224 | 0.13 |  |
| Constellation (Nhost) | trips_1000 | 64 | 774 | 0.05 |  |
| Constellation (Nhost) | zone_trips_1000 | 64 | 308 | 0.02 |  |
| Constellation (Nhost) | trips_10000 | 16 | 78.75 | 0.02 |  |
| Constellation (Nhost) | zone_trips_10000 | 64 | 27.25 | 0.01 |  |
| Constellation (Nhost) | trips_100000 | 16 | 8.12 | 0.02 |  |
| Constellation (Nhost) | zone_trips_100000 | 4 | 4.00 | 0.03 |  |
| Apollo Server + Prisma | trips_1 | 64 | 5,882 | 0.22 |  |
| Apollo Server + Prisma | zone_trips_1 | 64 | 3,013 | 0.13 |  |
| Apollo Server + Prisma | trips_10 | 16 | 3,526 | 0.16 |  |
| Apollo Server + Prisma | zone_trips_10 | 16 | 2,188 | 0.11 |  |
| Apollo Server + Prisma | trips_100 | 16 | 737 | 0.05 |  |
| Apollo Server + Prisma | zone_trips_100 | 16 | 620 | 0.04 |  |
| Apollo Server + Prisma | trips_1000 | 4 | 80.50 | 0.03 |  |
| Apollo Server + Prisma | zone_trips_1000 | 4 | 72.56 | 0.02 |  |
| Apollo Server + Prisma | trips_10000 | 16 | 7.88 | 0.01 |  |
| Apollo Server + Prisma | zone_trips_10000 | 16 | 8.19 | 0.01 |  |
| Apollo Server + Prisma | trips_100000 | 4 | 0.50 | 0.01 |  |
| Apollo Server + Prisma | zone_trips_100000 | 4 | 0.50 | 0.01 |  |

### Redis and the OTLP receiver, apart

| While running | Redis CPU ms a request | Receiver CPU ms a request | PostgreSQL CPU ms a request | Redis peak MiB | Receiver peak MiB | PostgreSQL peak MiB |
|---|---|---|---|---|---|---|
| Provisa | 0.02 | 0.01 | 1.13 | 9.60 | 20.90 | 2,903 |
| Hasura v2 Community Edition | 0.03 | 0.02 | 2.20 | 9.60 | 20.90 | 6,515 |
| PostGraphile v5 | 0.05 | 0.04 | 1.18 | 9.60 | 20.90 | 6,515 |
| Constellation (Nhost) | 0.03 | 0.02 | 2.26 | 9.60 | 20.90 | 6,515 |
| Apollo Server + Prisma | 0.14 | 0.11 | 1.58 | 9.60 | 20.90 | 6,515 |

## The verdicts counted

| Database | Against | Figure | ahead | tie | behind | undecided | uncompared | Cases | Mix |
|---|---|---|---|---|---|---|---|---|---|
| indexed | Hasura v2 Community Edition | p50 | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| indexed | Hasura v2 Community Edition | rps | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| indexed | PostGraphile v5 | p50 | 0 | 0 | 0 | 47 | 1 | 48 | undecided |
| indexed | PostGraphile v5 | rps | 0 | 0 | 0 | 47 | 1 | 48 | undecided |
| indexed | Constellation (Nhost) | p50 | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| indexed | Constellation (Nhost) | rps | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| indexed | Apollo Server + Prisma | p50 | 0 | 0 | 0 | 46 | 2 | 48 | undecided |
| indexed | Apollo Server + Prisma | rps | 0 | 0 | 0 | 46 | 2 | 48 | undecided |
| no index | Hasura v2 Community Edition | p50 | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| no index | Hasura v2 Community Edition | rps | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| no index | PostGraphile v5 | p50 | 0 | 0 | 0 | 47 | 1 | 48 | undecided |
| no index | PostGraphile v5 | rps | 0 | 0 | 0 | 47 | 1 | 48 | undecided |
| no index | Constellation (Nhost) | p50 | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| no index | Constellation (Nhost) | rps | 0 | 0 | 0 | 48 | 0 | 48 | undecided |
| no index | Apollo Server + Prisma | p50 | 0 | 0 | 0 | 46 | 2 | 48 | undecided |
| no index | Apollo Server + Prisma | rps | 0 | 0 | 0 | 46 | 2 | 48 | undecided |

Best steps starred (client-limited): 0.

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
