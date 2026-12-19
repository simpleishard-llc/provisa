Configuration: lean

### Warm

| Form | Rows | Product | Mode | Warm p50 | Warm p95 | Warm p99 | Warm n |
|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | Provisa | uncached | 0.8 | 0.9 | 1.1 | 200 |
| zone_trips_10 | 10 | Provisa | uncached | 0.8 | 1.0 | 1.2 | 200 |
| zone_trips_100 | 100 | Provisa | uncached | 1.4 | 1.5 | 1.8 | 100 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 5.3 | 5.8 | 5.9 | 50 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 29.9 | 237.3 | 237.5 | 20 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 376.3 | 391.1 | 391.1 | 10 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.4 | 1.7 | 1.9 | 200 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.6 | 1.9 | 2.1 | 200 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 2.4 | 2.8 | 3.2 | 100 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 9.8 | 10.4 | 10.6 | 50 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 280.1 | 286.1 | 288.2 | 20 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 702.9 | 711.8 | 711.8 | 10 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1.4 | 2.1 | 2.5 | 200 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1.3 | 1.6 | 2.5 | 200 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 2.7 | 3.3 | 3.8 | 100 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 12.3 | 12.8 | 15.5 | 50 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 295.8 | 302.4 | 310.8 | 20 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1,013.6 | 1,087.1 | 1,087.1 | 10 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 0.9 | 1.1 | 1.4 | 200 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1.1 | 1.4 | 1.9 | 200 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1.8 | 2.1 | 2.4 | 100 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 8.6 | 9.0 | 9.3 | 50 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 274.2 | 280.6 | 296.0 | 20 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 590.7 | 600.9 | 600.9 | 10 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 2.7 | 4.2 | 4.6 | 200 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 2.3 | 3.5 | 5.0 | 200 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 5.2 | 8.5 | 11.8 | 100 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 29.4 | 36.7 | 51.4 | 50 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 251.1 | 274.6 | 276.3 | 20 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 2,876.4 | 3,045.4 | 3,045.4 | 10 |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

### Startup (first request after a restart)

| Form | Rows | Product | Startup p50 | Startup p95 | Startup max | Startup n |
|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | Provisa | NA | NA | NA | - |
| zone_trips_10 | 10 | Provisa | NA | NA | NA | - |
| zone_trips_100 | 100 | Provisa | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Provisa | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Provisa | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Provisa | NA | NA | NA | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1 | 1 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10 | 10 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100 | 100 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1 | 1 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10 | 10 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100 | 100 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | NA | NA | NA | - |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

### First compile after startup

| Form | Rows | Product | First compile p50 | First compile p95 | First compile max | First compile n |
|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | Provisa | NA | NA | NA | - |
| zone_trips_10 | 10 | Provisa | NA | NA | NA | - |
| zone_trips_100 | 100 | Provisa | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Provisa | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Provisa | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Provisa | NA | NA | NA | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1 | 1 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10 | 10 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100 | 100 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1 | 1 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10 | 10 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100 | 100 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | NA | NA | NA | - |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

### First compile, distinct-shape stream

| Product | Shapes | Rows | Startup | p50 | p95 | p99 | Requests/s |
|---|---|---|---|---|---|---|---|
| Provisa | NA | NA | NA | NA | NA | NA | NA |
| Hasura v2 Community Edition | NA | NA | NA | NA | NA | NA | NA |
| PostGraphile v5 | NA | NA | NA | NA | NA | NA | NA |
| Constellation (Nhost) | NA | NA | NA | NA | NA | NA | NA |
| Apollo Server + Prisma | NA | NA | NA | NA | NA | NA | NA |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

### Throughput (warm)

| Form | Rows | Product | Mode | Concurrency | Requests/s | p50 | p99 | Errors | Client-limited |
|---|---|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | Provisa | uncached | 1 | 1,592.5 | 0.6 | 0.9 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 4,930.6 | 0.8 | 1.2 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 7,922.5 | 1.8 | 5.1 | 0 | yes |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 8,287.6 | 6.7 | 23.9 | 0 | yes |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 1,313.2 | 0.7 | 1.1 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 4,340.4 | 0.9 | 1.3 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 7,220.4 | 2.0 | 5.5 | 0 | yes |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 8,078.0 | 7.0 | 24.0 | 0 | yes |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 736.4 | 1.3 | 1.7 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 2,140.9 | 1.9 | 2.6 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 2,825.1 | 5.1 | 12.6 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 2,806.9 | 21.3 | 47.7 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 175.1 | 5.7 | 6.5 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 406.8 | 9.6 | 12.3 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 434.0 | 36.0 | 57.8 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 433.9 | 149.5 | 207.4 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 33.1 | 30.0 | 32.5 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 74.6 | 51.2 | 71.0 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 34.8 | 219.7 | 2,312.5 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 35.8 | 1,282.2 | 6,492.3 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 2.8 | 358.3 | 369.3 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 6.0 | 656.1 | 721.5 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 5.9 | 2,570.3 | 3,999.1 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 5.1 | 7,364.5 | 9,416.6 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 695.6 | 1.4 | 1.8 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,181.1 | 1.8 | 2.8 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,097.1 | 7.8 | 10.4 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 1,969.0 | 31.8 | 40.1 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 634.8 | 1.5 | 1.9 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,003.6 | 1.9 | 2.9 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 1,914.4 | 8.3 | 11.0 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,791.4 | 34.7 | 47.6 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 413.2 | 2.4 | 2.9 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,329.0 | 2.9 | 4.2 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,220.9 | 6.8 | 13.9 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,565.9 | 40.3 | 49.1 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 99.2 | 10.0 | 11.0 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 270.0 | 14.9 | 18.6 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 304.6 | 52.7 | 78.1 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 303.6 | 180.1 | 542.5 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 3.5 | 278.1 | 293.4 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 7.2 | 545.3 | 608.1 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 6.9 | 2,450.4 | 3,128.0 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 7.0 | 6,645.9 | 9,023.2 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.5 | 696.9 | 724.2 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 3.5 | 1,214.2 | 1,342.1 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 3.2 | 4,494.8 | 5,270.8 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 0.0 | - | - | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 887.2 | 1.1 | 2.4 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,655.8 | 1.4 | 3.8 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 5,012.0 | 2.9 | 7.5 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 5,386.5 | 11.2 | 22.7 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 783.8 | 1.2 | 2.3 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 2,420.4 | 1.6 | 3.0 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 4,410.2 | 3.3 | 7.9 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 4,533.9 | 13.6 | 23.4 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 409.5 | 2.4 | 3.2 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,236.4 | 3.1 | 4.7 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 2,193.1 | 6.9 | 10.9 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 2,192.5 | 29.4 | 52.7 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 82.0 | 12.1 | 16.5 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 248.5 | 15.7 | 23.2 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 291.5 | 50.2 | 102.3 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 286.2 | 228.9 | 468.8 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 3.4 | 297.1 | 314.1 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 8.2 | 477.7 | 515.5 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 7.9 | 2,119.5 | 2,789.4 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 8.1 | 5,223.7 | 9,878.6 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.0 | 1,015.1 | 1,049.8 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.9 | 1,550.6 | 2,435.1 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.2 | 8,006.0 | 8,988.4 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.0 | - | - | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,051.6 | 0.9 | 1.3 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,628.9 | 1.1 | 1.6 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 6,768.6 | 2.1 | 5.6 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 7,578.6 | 7.4 | 25.1 | 0 | yes |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 963.6 | 1.0 | 1.5 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,174.5 | 1.2 | 1.9 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 6,202.8 | 2.4 | 5.7 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 7,152.2 | 7.7 | 25.9 | 0 | yes |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 558.8 | 1.8 | 2.3 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 1,614.6 | 2.5 | 3.5 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 2,142.0 | 7.3 | 14.5 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 2,150.8 | 29.6 | 39.4 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 118.5 | 8.4 | 9.4 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 282.1 | 14.1 | 17.0 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 297.4 | 53.8 | 71.7 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 299.9 | 211.2 | 277.3 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 3.6 | 274.5 | 291.3 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 7.4 | 546.4 | 607.3 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 8.2 | 2,074.6 | 2,721.1 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 6.5 | 6,284.5 | 9,993.5 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 1.6 | 589.0 | 613.8 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 3.8 | 1,100.1 | 1,176.1 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 3.2 | 4,498.8 | 5,689.6 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 2.0 | 8,812.0 | 8,928.4 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 478.1 | 2.0 | 3.8 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,317.0 | 2.7 | 7.6 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,682.6 | 5.5 | 15.7 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,698.4 | 23.0 | 61.6 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 416.2 | 2.3 | 4.8 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 1,198.4 | 3.1 | 6.8 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,906.1 | 7.7 | 26.2 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 2,005.2 | 30.5 | 68.8 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 189.6 | 4.9 | 8.3 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 469.4 | 7.8 | 18.9 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 588.1 | 26.3 | 59.3 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 563.6 | 109.3 | 165.9 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 33.0 | 29.3 | 51.1 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 71.8 | 53.7 | 102.4 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 71.2 | 219.5 | 366.0 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 70.1 | 920.1 | 1,234.5 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 3.9 | 251.1 | 292.0 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 7.2 | 545.6 | 642.6 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 7.9 | 2,185.4 | 3,714.0 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 5.4 | 4,385.5 | 9,015.3 | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.4 | 2,881.5 | 2,900.1 | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.5 | 6,737.2 | 7,031.2 | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.5 | 7,739.3 | 8,282.2 | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

### CPU a request (warm)

| Form | Rows | Product | Mode | Concurrency | Requests/s | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| zone_trips_1 | 1 | Provisa | uncached | 1 | 1,592.5 | 0.26 | 0.08 |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 4,930.6 | 0.28 | 0.09 |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 7,922.5 | 0.33 | 0.10 |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 8,287.6 | 0.33 | 0.10 |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 1,313.2 | 0.27 | 0.16 |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 4,340.4 | 0.28 | 0.18 |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 7,220.4 | 0.34 | 0.21 |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 8,078.0 | 0.34 | 0.22 |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 736.4 | 0.32 | 0.68 |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 2,140.9 | 0.32 | 1.05 |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 2,825.1 | 0.34 | 1.41 |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 2,806.9 | 0.36 | 1.43 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 175.1 | 0.82 | 4.42 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 406.8 | 0.79 | 8.25 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 434.0 | 0.80 | 9.21 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 433.9 | 0.78 | 9.23 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 33.1 | 5.13 | 28.82 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 74.6 | 5.11 | 55.72 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 34.8 | 5.52 | 120.02 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 35.8 | 6.96 | 121.45 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 2.8 | 61.62 | 316.14 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 6.0 | 64.45 | 600.01 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 5.9 | 70.12 | 653.16 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 5.1 | 79.63 | 650.14 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 695.6 | 0.81 | 0.12 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,181.1 | 0.94 | 0.11 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,097.1 | 1.17 | 0.13 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 1,969.0 | 1.30 | 0.15 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 634.8 | 0.85 | 0.20 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,003.6 | 0.98 | 0.21 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 1,914.4 | 1.25 | 0.25 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,791.4 | 1.35 | 0.28 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 413.2 | 0.97 | 0.88 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,329.0 | 1.05 | 1.13 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,220.9 | 1.29 | 1.69 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,565.9 | 1.50 | 1.49 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 99.2 | 2.60 | 6.72 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 270.0 | 2.71 | 11.00 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 304.6 | 2.90 | 13.09 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 303.6 | 3.67 | 13.16 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 3.5 | 15.97 | 265.66 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 7.2 | 15.56 | 537.62 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 6.9 | 16.51 | 550.42 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 7.0 | 19.52 | 552.93 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.5 | 131.91 | 566.25 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 3.5 | 161.01 | 1,009.63 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 3.2 | 176.77 | 1,084.83 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 0.0 | 197.81 | 1,093.93 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 887.2 | 0.82 | 0.10 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,655.8 | 1.04 | 0.10 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 5,012.0 | 0.77 | 0.11 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 5,386.5 | 0.75 | 0.13 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 783.8 | 0.70 | 0.18 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 2,420.4 | 0.91 | 0.19 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 4,410.2 | 0.89 | 0.21 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 4,533.9 | 0.89 | 0.23 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 409.5 | 1.33 | 0.75 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,236.4 | 1.72 | 0.97 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 2,193.1 | 1.81 | 1.16 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 2,192.5 | 1.84 | 1.29 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 82.0 | 7.41 | 4.91 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 248.5 | 9.56 | 6.24 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 291.5 | 11.18 | 8.61 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 286.2 | 13.95 | 8.22 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 3.4 | 97.30 | 240.17 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 8.2 | 108.81 | 415.13 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 7.9 | 116.58 | 484.55 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 8.1 | 116.15 | 489.02 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.0 | 928.83 | 355.39 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.9 | 1,267.10 | 451.44 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.2 | 1,291.47 | 676.88 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.0 | 1,327.55 | 603.51 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,051.6 | 0.43 | 0.15 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,628.9 | 0.37 | 0.16 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 6,768.6 | 0.33 | 0.18 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 7,578.6 | 0.32 | 0.18 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 963.6 | 0.41 | 0.23 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,174.5 | 0.40 | 0.28 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 6,202.8 | 0.35 | 0.34 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 7,152.2 | 0.35 | 0.34 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 558.8 | 0.51 | 0.91 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 1,614.6 | 0.51 | 1.40 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 2,142.0 | 0.49 | 1.81 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 2,150.8 | 0.52 | 1.86 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 118.5 | 1.29 | 6.83 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 282.1 | 1.25 | 12.34 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 297.4 | 1.29 | 13.43 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 299.9 | 1.30 | 13.37 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 3.6 | 6.29 | 274.44 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 7.4 | 6.09 | 541.96 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 8.2 | 5.89 | 553.94 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 6.5 | 5.78 | 554.09 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 1.6 | 33.09 | 565.97 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 3.8 | 37.09 | 1,041.65 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 3.2 | 38.40 | 1,070.23 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 2.0 | 38.64 | 1,089.58 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 478.1 | 1.85 | 0.37 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,317.0 | 2.37 | 0.41 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,682.6 | 1.52 | 0.45 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,698.4 | 1.50 | 0.53 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 416.2 | 1.70 | 0.45 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 1,198.4 | 2.20 | 0.52 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,906.1 | 2.06 | 0.56 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 2,005.2 | 2.02 | 0.61 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 189.6 | 4.89 | 1.12 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 469.4 | 7.12 | 1.30 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 588.1 | 6.80 | 1.44 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 563.6 | 7.10 | 1.40 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 33.0 | 37.33 | 5.66 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 71.8 | 53.37 | 5.97 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 71.2 | 56.37 | 8.80 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 70.1 | 57.13 | 7.79 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 3.9 | 385.87 | 32.71 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 7.2 | 542.76 | 31.64 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 7.9 | 545.16 | 45.66 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 5.4 | 539.17 | 46.87 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.4 | 4,221.55 | 552.55 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.5 | 6,042.63 | 659.56 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.5 | 5,881.96 | 651.38 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | 5,802.70 | 600.43 |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

### Mixed workload by shape and rows (internal: not for publication)

| Product | Shape | Rows | n | Mixed p50 | Mixed p99 | Alone p50 | Alone p99 | CPU/request alone |
|---|---|---|---|---|---|---|---|---|

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up

### Mixed workload interference (internal: not for publication)

| Product | Requests | Small p50 mixed | Small p50 alone | Interference ratio | CPU/request mixed | CPU/request expected | Errors |
|---|---|---|---|---|---|---|---|

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
