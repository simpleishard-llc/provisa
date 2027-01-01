Rounds: busy 4, few rows 4. A request has 30 s. Provisa against Hasura.

## The zones with few rows

| Form | Zones | Trips | Fewest | Median | Most |
|---|---|---|---|---|---|
| zone_trips_10 | 27 | pickups | 1 | 2 | 9 |
| zone_trips_10 | 27 | dropoffs | 0 | 36 | 112 |
| zone_trips_50 | 41 | pickups | 1 | 5 | 49 |
| zone_trips_50 | 41 | dropoffs | 0 | 47 | 392 |
| two_lists_20 | 3 | pickups | 1 | 1 | 3 |
| two_lists_20 | 3 | dropoffs | 1 | 4 | 5 |
| two_lists_100 | 20 | pickups | 1 | 2.00 | 14 |
| two_lists_100 | 20 | dropoffs | 1 | 29.00 | 47 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## Cases in which Provisa is level with or ahead on both figures

| Against | Draw | Clients | Level or ahead | Undecided | Behind | Cases |
|---|---|---|---|---|---|---|
| Hasura | busy | 1 | 4 | 0 | 0 | 4 |
| Hasura | busy | 16 | 2 | 2 | 0 | 4 |
| Hasura | busy | 64 | 2 | 2 | 0 | 4 |
| Hasura | few rows | 1 | 4 | 0 | 0 | 4 |
| Hasura | few rows | 16 | 4 | 0 | 0 | 4 |
| Hasura | few rows | 64 | 4 | 0 | 0 | 4 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## Latency and throughput

| Form | Clients | busy: Provisa p50 ms | busy: Hasura p50 ms | busy: Provisa less Hasura p50 ms [95%] | busy: Provisa req/s | busy: Hasura req/s | busy: Provisa less Hasura req/s [95%] | few rows: Provisa p50 ms | few rows: Hasura p50 ms | few rows: Provisa less Hasura p50 ms [95%] | few rows: Provisa req/s | few rows: Hasura req/s | few rows: Provisa less Hasura req/s [95%] |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| zone_trips_10 | 1 | 0.29 (0.27 to 0.45) | 1.17 (1.10 to 1.46) | -0.88 [-1.17, -0.72] ahead | 1,696 (1,262 to 1,736) | 645 (535 to 666) | +1,051 [+665, +1,171] ahead | 0.26 (0.23 to 0.31) | 365 (341 to 386) | -365 [-388, -342] ahead | 3,365 (2,735 to 3,676) | 2.60 (2.40 to 2.80) | +3,362 [+2,749, +3,663] ahead |
| zone_trips_10 | 16 | 1.12 (1.08 to 1.57) | 5.04 (4.58 to 5.66) | -3.92 [-4.52, -3.36] ahead | 4,132 (3,784 to 4,303) | 2,658 (2,439 to 2,864) | +1,474 [+1,098, +1,777] ahead | 0.67 (0.61 to 0.89) | 3,141 (2,460 to 3,503) | -3,141 [-4,057, -2,722] ahead | 17,929 (14,827 to 18,535) | 4.62 (4.25 to 4.90) | +17,924 [+14,834, +18,559] ahead |
| zone_trips_10 | 64 | 9.80 (9.17 to 10.7) | 39.0 (37.0 to 41.1) | -29.2 [-31.3, -27.2] ahead | 4,141 (3,763 to 4,304) | 1,639 (1,583 to 1,704) | +2,502 [+2,151, +2,695] ahead | 2.93 (2.72 to 3.93) | 9,773 (8,891 to 10,730) | -9,770 [-10,713, -8,781] ahead | 18,995 (15,030 to 20,146) | 4.32 (4.00 to 4.47) | +18,991 [+15,041, +20,111] ahead |
| zone_trips_50 | 1 | 0.60 (0.58 to 0.78) | 1.66 (1.50 to 1.87) | -1.06 [-1.26, -0.83] ahead | 650 (556 to 664) | 379 (369 to 401) | +271 [+173, +365] ahead | 0.48 (0.45 to 0.69) | 344 (339 to 362) | -344 [-360, -338] ahead | 1,914 (1,314 to 2,160) | 2.80 (2.80 to 2.80) | +1,911 [+1,319, +2,151] ahead |
| zone_trips_50 | 16 | 4.16 (4.00 to 4.30) | 5.13 (4.99 to 5.52) | -0.97 [-1.36, -0.77] ahead | 1,278 (1,243 to 1,283) | 1,161 (1,098 to 1,165) | +116 [-37.1, +304] undecided | 0.81 (0.77 to 1.04) | 3,300 (2,458 to 3,741) | -3,299 [-3,816, -2,627] ahead | 15,248 (13,099 to 15,827) | 4.71 (4.35 to 5.05) | +15,243 [+13,107, +15,810] ahead |
| zone_trips_50 | 64 | 26.9 (25.5 to 28.2) | 30.4 (27.4 to 35.3) | -3.42 [-8.31, +0.00] undecided | 1,368 (1,323 to 1,395) | 1,324 (1,321 to 1,378) | +43.6 [-55.0, +118] undecided | 3.62 (3.53 to 4.32) | 10,478 (8,028 to 11,162) | -10,474 [-11,143, -8,034] ahead | 16,008 (13,785 to 16,546) | 4.59 (3.92 to 4.90) | +16,004 [+13,891, +16,514] ahead |
| two_lists_20 | 1 | 0.46 (0.46 to 0.66) | 1.57 (1.55 to 1.96) | -1.11 [-1.49, -0.92] ahead | 1,012 (833 to 1,042) | 449 (364 to 455) | +563 [+421, +650] ahead | 0.48 (0.38 to 0.56) | 684 (680 to 687) | -684 [-686, -679] ahead | 1,880 (1,526 to 2,333) | 1.60 (1.60 to 1.60) | +1,878 [+1,530, +2,325] ahead |
| two_lists_20 | 16 | 3.41 (2.90 to 3.44) | 5.81 (5.64 to 6.32) | -2.40 [-3.06, -2.19] ahead | 2,311 (2,217 to 2,375) | 1,822 (1,715 to 1,854) | +489 [+368, +635] ahead | 0.95 (0.89 to 1.13) | 5,984 (2,527 to 6,980) | -5,983 [-7,005, -2,562] ahead | 13,854 (10,976 to 15,167) | 2.34 (2.22 to 2.37) | +13,852 [+11,235, +15,128] ahead |
| two_lists_20 | 64 | 18.7 (18.0 to 20.4) | 50.7 (48.9 to 54.6) | -32.0 [-35.7, -29.8] ahead | 2,284 (2,176 to 2,326) | 1,240 (1,138 to 1,272) | +1,044 [+942, +1,155] ahead | 4.53 (4.41 to 5.35) | 19,267 (17,388 to 22,266) | -19,262 [-22,224, -17,392] ahead | 13,299 (11,141 to 13,741) | 1.75 (1.62 to 2.07) | +13,297 [+11,154, +13,723] ahead |
| two_lists_100 | 1 | 1.10 (1.07 to 1.32) | 2.50 (2.43 to 2.67) | -1.40 [-1.56, -1.20] ahead | 335 (290 to 346) | 199 (187 to 211) | +136 [+73.2, +198] ahead | 0.58 (0.50 to 0.70) | 689 (682 to 728) | -688 [-727, -681] ahead | 1,435 (1,242 to 1,678) | 1.60 (1.60 to 1.60) | +1,434 [+1,244, +1,672] ahead |
| two_lists_100 | 16 | 8.05 (7.76 to 9.20) | 9.70 (9.31 to 9.87) | -1.65 [-2.01, -0.50] ahead | 690 (649 to 701) | 593 (580 to 606) | +96.6 [-17.3, +209] undecided | 1.30 (1.26 to 1.56) | 3,679 (3,315 to 7,012) | -3,677 [-9,354, -3,270] ahead | 10,477 (9,070 to 10,890) | 2.35 (2.00 to 2.45) | +10,475 [+9,073, +10,902] ahead |
| two_lists_100 | 64 | 57.9 (55.6 to 60.4) | 57.8 (56.5 to 60.4) | +0.01 [-3.66, +2.95] undecided | 743 (723 to 760) | 676 (647 to 685) | +66.8 [+29.1, +118] ahead | 6.64 (5.16 to 7.04) | 19,912 (18,910 to 21,880) | -19,905 [-21,846, -18,904] ahead | 9,369 (8,631 to 9,969) | 1.66 (1.34 to 2.17) | +9,367 [+8,641, +10,000] ahead |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## p95

| Form | Clients | busy: Provisa p95 ms | busy: Hasura p95 ms | few rows: Provisa p95 ms | few rows: Hasura p95 ms |
|---|---|---|---|---|---|
| zone_trips_10 | 1 | 2.27 (2.25 to 2.55) | 3.16 (3.06 to 3.43) | 0.52 (0.47 to 0.74) | 388 (355 to 413) |
| zone_trips_10 | 16 | 12.4 (12.0 to 13.3) | 10.7 (10.2 to 11.1) | 2.35 (2.05 to 3.00) | 3,879 (3,784 to 5,221) |
| zone_trips_10 | 64 | 39.3 (37.3 to 42.1) | 47.5 (43.6 to 52.0) | 7.26 (6.80 to 8.62) | 23,027 (21,181 to 23,534) |
| zone_trips_50 | 1 | 2.70 (2.64 to 3.16) | 3.80 (3.54 to 4.04) | 0.81 (0.81 to 1.26) | 346 (342 to 380) |
| zone_trips_50 | 16 | 20.7 (19.5 to 22.2) | 21.8 (21.6 to 22.5) | 2.90 (2.65 to 3.10) | 3,756 (3,547 to 4,159) |
| zone_trips_50 | 64 | 77.1 (73.8 to 84.8) | 86.5 (77.4 to 90.7) | 8.63 (7.84 to 8.78) | 22,734 (21,709 to 27,198) |
| two_lists_20 | 1 | 3.98 (3.82 to 4.26) | 5.11 (5.07 to 5.66) | 0.82 (0.72 to 1.17) | 688 (681 to 698) |
| two_lists_20 | 16 | 24.9 (23.5 to 26.7) | 21.3 (20.9 to 21.6) | 2.77 (2.05 to 3.08) | 8,747 (7,154 to 10,324) |
| two_lists_20 | 64 | 75.1 (71.0 to 80.2) | 61.3 (57.9 to 64.5) | 9.03 (8.46 to 10.6) | over 30 s (over 30 s to over 30 s) |
| two_lists_100 | 1 | 5.28 (5.16 to 5.67) | 6.55 (6.41 to 6.84) | 1.02 (0.92 to 1.37) | 703 (699 to 753) |
| two_lists_100 | 16 | 47.5 (45.1 to 51.5) | 45.8 (44.3 to 46.5) | 3.39 (2.91 to 3.53) | 9,681 (7,195 to 10,443) |
| two_lists_100 | 64 | 157 (150 to 167) | 179 (177 to 188) | 11.9 (9.74 to 13.0) | over 30 s (over 30 s to over 30 s) |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## CPU a request

| Form | Clients | busy: Provisa server CPU ms | busy: Hasura server CPU ms | busy: Provisa PG CPU ms | busy: Hasura PG CPU ms | few rows: Provisa server CPU ms | few rows: Hasura server CPU ms | few rows: Provisa PG CPU ms | few rows: Hasura PG CPU ms |
|---|---|---|---|---|---|---|---|---|---|
| zone_trips_10 | 1 | 0.31 (0.27 to 0.40) | 0.90 (0.85 to 1.09) | 0.44 (0.43 to 0.57) | 0.56 (0.55 to 0.67) | 0.62 (0.59 to 0.90) | 4.01 (2.52 to 8.10) | 0.11 (0.09 to 0.15) | 395 (356 to 426) |
| zone_trips_10 | 16 | 0.38 (0.37 to 0.41) | 1.17 (1.13 to 1.27) | 0.97 (0.93 to 1.05) | 0.91 (0.85 to 0.93) | 0.22 (0.22 to 0.27) | 4.04 (3.61 to 4.44) | 0.16 (0.16 to 0.20) | 866 (816 to 942) |
| zone_trips_10 | 64 | 0.39 (0.38 to 0.49) | 1.40 (1.35 to 1.60) | 0.97 (0.93 to 1.06) | 0.78 (0.73 to 0.84) | 0.21 (0.20 to 0.26) | 4.63 (4.16 to 5.14) | 0.19 (0.18 to 0.24) | 923 (884 to 970) |
| zone_trips_50 | 1 | 0.40 (0.36 to 0.50) | 1.04 (0.94 to 1.10) | 1.33 (1.32 to 1.47) | 1.48 (1.42 to 1.56) | 2.07 (1.71 to 2.91) | 4.89 (2.89 to 7.01) | 0.15 (0.13 to 0.24) | 360 (356 to 365) |
| zone_trips_50 | 16 | 0.44 (0.41 to 0.49) | 1.10 (1.05 to 1.24) | 3.13 (3.12 to 3.22) | 3.44 (3.43 to 3.64) | 0.26 (0.25 to 0.30) | 3.65 (3.53 to 5.19) | 0.20 (0.19 to 0.24) | 852 (792 to 918) |
| zone_trips_50 | 64 | 0.46 (0.43 to 0.54) | 1.67 (1.63 to 1.73) | 2.92 (2.86 to 3.02) | 3.01 (2.88 to 3.02) | 0.25 (0.24 to 0.29) | 3.96 (3.69 to 5.03) | 0.23 (0.22 to 0.27) | 859 (800 to 976) |
| two_lists_20 | 1 | 0.36 (0.35 to 0.42) | 1.17 (1.16 to 1.42) | 0.80 (0.75 to 0.92) | 0.97 (0.91 to 1.23) | 2.10 (1.62 to 2.39) | 9.99 (3.80 to 14.6) | 0.16 (0.13 to 0.25) | 630 (623 to 637) |
| two_lists_20 | 16 | 0.39 (0.36 to 0.47) | 1.53 (1.51 to 1.63) | 1.73 (1.68 to 1.80) | 1.98 (1.98 to 2.09) | 0.29 (0.26 to 0.36) | 6.23 (6.10 to 6.41) | 0.23 (0.23 to 0.29) | 1,711 (1,684 to 1,798) |
| two_lists_20 | 64 | 0.42 (0.40 to 0.52) | 1.84 (1.77 to 1.95) | 1.75 (1.72 to 1.84) | 1.71 (1.64 to 1.79) | 0.30 (0.29 to 0.36) | 6.62 (6.46 to 7.64) | 0.29 (0.28 to 0.35) | 1,895 (1,633 to 2,000) |
| two_lists_100 | 1 | 0.46 (0.43 to 0.63) | 1.44 (1.32 to 1.44) | 2.71 (2.64 to 3.04) | 3.56 (3.40 to 3.74) | 2.73 (2.22 to 2.80) | 6.23 (3.53 to 10.4) | 0.25 (0.23 to 0.32) | 637 (623 to 638) |
| two_lists_100 | 16 | 0.52 (0.49 to 0.61) | 1.49 (1.42 to 1.50) | 5.80 (5.71 to 6.17) | 6.74 (6.59 to 6.90) | 0.38 (0.36 to 0.42) | 6.06 (5.66 to 8.20) | 0.34 (0.33 to 0.40) | 1,701 (1,633 to 2,000) |
| two_lists_100 | 64 | 0.51 (0.50 to 0.57) | 1.98 (1.90 to 2.17) | 5.39 (5.26 to 5.53) | 5.92 (5.84 to 6.18) | 0.41 (0.40 to 0.45) | 6.90 (6.18 to 7.56) | 0.42 (0.39 to 0.46) | 1,855 (1,616 to 2,105) |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## Steps in which a request timed out or failed

| Draw | Run | Form | Clients | Product | Answered | Timed out | Failed | What it said |
|---|---|---|---|---|---|---|---|---|
| few rows | lean 1 | zone_trips_10 | 64 | Hasura | 179 | 2 | 0 |  |
| few rows | lean 1 | zone_trips_50 | 64 | Hasura | 178 | 2 | 0 |  |
| few rows | lean 1 | two_lists_20 | 64 | Hasura | 65 | 15 | 0 |  |
| few rows | lean 1 | two_lists_100 | 64 | Hasura | 87 | 12 | 0 |  |
| few rows | lean 2 | zone_trips_10 | 64 | Hasura | 178 | 1 | 0 |  |
| few rows | lean 2 | zone_trips_50 | 64 | Hasura | 196 | 4 | 0 |  |
| few rows | lean 2 | two_lists_20 | 64 | Hasura | 73 | 14 | 0 |  |
| few rows | lean 2 | two_lists_100 | 64 | Hasura | 59 | 17 | 0 |  |
| few rows | lean 3 | zone_trips_10 | 64 | Hasura | 160 | 5 | 0 |  |
| few rows | lean 3 | zone_trips_50 | 64 | Hasura | 157 | 7 | 0 |  |
| few rows | lean 3 | two_lists_20 | 64 | Hasura | 67 | 15 | 0 |  |
| few rows | lean 3 | two_lists_100 | 64 | Hasura | 40 | 24 | 0 |  |
| few rows | lean 4 | zone_trips_50 | 64 | Hasura | 189 | 4 | 0 |  |
| few rows | lean 4 | two_lists_20 | 64 | Hasura | 83 | 15 | 0 |  |
| few rows | lean 4 | two_lists_100 | 64 | Hasura | 74 | 13 | 0 |  |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## Forms whose rows were not compared

| Draw | Run | Form | No answer from |
|---|---|---|---|

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## A request sent again with the same values

| Form | Draw | Product | Statements sent to PostgreSQL | Answered from a cache | Their time alone ms |
|---|---|---|---|---|---|
| zone_trips_10 | busy | Provisa | 1 | no | 0.34 (0.32 to 0.35) |
| zone_trips_10 | busy | Hasura | 1 | no | 0.24 (0.22 to 0.25) |
| zone_trips_50 | busy | Provisa | 1 | no | 0.59 (0.57 to 0.59) |
| zone_trips_50 | busy | Hasura | 1 | no | 0.62 (0.60 to 0.64) |
| two_lists_20 | busy | Provisa | 1 | no | 0.76 (0.73 to 0.78) |
| two_lists_20 | busy | Hasura | 1 | no | 0.61 (0.57 to 0.62) |
| two_lists_100 | busy | Provisa | 1 | no | 1.01 (0.97 to 1.07) |
| two_lists_100 | busy | Hasura | 1 | no | 0.95 (0.94 to 0.96) |
| zone_trips_10 | few rows | Provisa | 1 | no | 0.34 (0.32 to 0.36) |
| zone_trips_10 | few rows | Hasura | 1 | no | 358 (354 to 389) |
| zone_trips_50 | few rows | Provisa | 1 | no | 0.29 (0.28 to 0.30) |
| zone_trips_50 | few rows | Hasura | 1 | no | 377 (356 to 388) |
| two_lists_20 | few rows | Provisa | 1 | no | 0.51 (0.51 to 0.51) |
| two_lists_20 | few rows | Hasura | 1 | no | 742 (711 to 773) |
| two_lists_100 | few rows | Provisa | 1 | no | 0.88 (0.78 to 0.99) |
| two_lists_100 | few rows | Hasura | 1 | no | 737 (707 to 766) |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up

## The first request after a restart

| Form | Draw | Product | Restarts | ms | server CPU ms | PG CPU ms |
|---|---|---|---|---|---|---|
| zone_trips_10 | busy | Provisa | 5 | 99.0 (93.9 to 104) | 102 (94.1 to 115) | 3.42 (1.75 to 50.2) |
| zone_trips_50 | busy | Provisa | 5 | 97.8 (94.1 to 100) | 96.7 (95.5 to 103) | 2.29 (1.92 to 6.16) |
| two_lists_20 | busy | Provisa | 5 | 152 (146 to 153) | 156 (151 to 158) | 4.03 (2.78 to 15.4) |
| two_lists_100 | busy | Provisa | 5 | 152 (148 to 154) | 153 (150 to 158) | 4.05 (2.51 to 5.15) |
| zone_trips_10 | busy | Hasura | 5 | 4.15 (4.11 to 4.40) | 2.25 (2.19 to 2.32) | 1.26 (1.20 to 1.59) |
| zone_trips_50 | busy | Hasura | 5 | 4.75 (4.24 to 7.86) | 2.29 (2.24 to 2.68) | 1.81 (1.39 to 3.24) |
| two_lists_20 | busy | Hasura | 5 | 5.50 (4.69 to 8.25) | 3.06 (2.43 to 3.88) | 1.57 (1.50 to 4.97) |
| two_lists_100 | busy | Hasura | 5 | 5.95 (5.04 to 7.72) | 2.53 (2.45 to 3.72) | 2.69 (1.93 to 4.07) |
| zone_trips_10 | few rows | Provisa | 5 | 97.8 (93.9 to 98.9) | 102 (94.4 to 103) | 2.84 (1.61 to 4.17) |
| zone_trips_50 | few rows | Provisa | 5 | 95.2 (92.5 to 99.1) | 98.2 (92.5 to 100) | 1.95 (1.58 to 3.48) |
| two_lists_20 | few rows | Provisa | 5 | 146 (146 to 160) | 151 (146 to 166) | 3.50 (2.09 to 21.3) |
| two_lists_100 | few rows | Provisa | 5 | 148 (147 to 151) | 152 (150 to 163) | 3.52 (3.20 to 3.98) |
| zone_trips_10 | few rows | Hasura | 5 | 356 (355 to 396) | 3.89 (2.98 to 4.25) | 353 (352 to 398) |
| zone_trips_50 | few rows | Hasura | 5 | 358 (356 to 364) | 3.83 (3.72 to 4.23) | 354 (353 to 356) |
| two_lists_20 | few rows | Hasura | 5 | 700 (697 to 706) | 4.19 (3.28 to 4.70) | 697 (693 to 749) |
| two_lists_100 | few rows | Hasura | 5 | 699 (695 to 710) | 4.20 (3.85 to 4.73) | 695 (692 to 701) |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up


