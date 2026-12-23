Configuration: observed

Hasura v2 Community Edition, otel: NA. Hasura v2 Community Edition has no OpenTelemetry export: it is in the Cloud and Self-Hosted Enterprise editions.

Constellation (Nhost), otel: NA. Constellation has no setting that exports OpenTelemetry.

Constellation (Nhost), query_log: NA. Constellation has no query log setting: it writes one log line a request in every run.

### Warm

| Form | Rows | Product | Mode | Warm p50 | Warm p95 | Warm p99 | Warm n |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 0.7 | 0.9 | 1.0 | 200 |
| zone_trips_1 | 1 | Provisa | uncached | 0.8 | 2.7 | 4.6 | 200 |
| trips_10 | 10 | Provisa | uncached | 1.0 | 3.8 | 4.6 | 200 |
| zone_trips_10 | 10 | Provisa | uncached | 1.1 | 4.5 | 5.4 | 200 |
| trips_100 | 100 | Provisa | uncached | 1.3 | 4.7 | 5.2 | 100 |
| zone_trips_100 | 100 | Provisa | uncached | 1.6 | 3.0 | 4.6 | 100 |
| trips_1000 | 1,000 | Provisa | uncached | 2.7 | 3.9 | 4.2 | 50 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 5.6 | 6.1 | 6.3 | 50 |
| trips_10000 | 10,000 | Provisa | uncached | 10.9 | 12.5 | 12.6 | 20 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 29.5 | 108.4 | 108.5 | 20 |
| trips_100000 | 100,000 | Provisa | uncached | 91.4 | 93.1 | 93.1 | 10 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 371.2 | 425.1 | 425.1 | 10 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.6 | 2.0 | 2.1 | 200 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.8 | 2.2 | 2.6 | 200 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.4 | 1.7 | 2.0 | 200 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.8 | 2.2 | 2.5 | 200 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1.8 | 2.3 | 2.5 | 100 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 2.6 | 3.0 | 3.3 | 100 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 6.0 | 6.5 | 6.7 | 50 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 9.8 | 10.3 | 10.5 | 50 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 42.4 | 43.2 | 43.6 | 20 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 149.2 | 152.2 | 153.8 | 20 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 402.8 | 406.0 | 406.0 | 10 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 554.5 | 589.6 | 589.6 | 10 |
| trips_1 | 1 | PostGraphile v5 | uncached | 1.8 | 2.5 | 3.5 | 200 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1.5 | 1.7 | 3.9 | 200 |
| trips_10 | 10 | PostGraphile v5 | uncached | 1.3 | 1.6 | 3.7 | 200 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1.5 | 1.7 | 3.5 | 200 |
| trips_100 | 100 | PostGraphile v5 | uncached | 2.1 | 3.3 | 5.0 | 100 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 2.5 | 3.3 | 4.2 | 100 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 8.2 | 9.2 | 9.2 | 50 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 11.6 | 12.3 | 14.3 | 50 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 72.5 | 75.5 | 105.8 | 20 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 168.1 | 172.6 | 179.3 | 20 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 730.8 | 779.2 | 779.2 | 10 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 842.6 | 906.9 | 906.9 | 10 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 0.9 | 1.2 | 1.3 | 200 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1.0 | 1.3 | 1.5 | 200 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 0.9 | 1.1 | 1.3 | 200 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1.0 | 1.3 | 1.6 | 200 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1.2 | 1.4 | 1.7 | 100 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1.8 | 2.2 | 2.4 | 100 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 3.9 | 4.4 | 4.7 | 50 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 8.1 | 8.7 | 8.9 | 50 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 29.7 | 31.6 | 32.1 | 20 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 136.3 | 137.9 | 137.9 | 20 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 278.6 | 298.3 | 298.3 | 10 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 444.0 | 453.7 | 453.7 | 10 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 2.5 | 4.0 | 9.0 | 200 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 2.5 | 4.3 | 4.6 | 200 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 2.3 | 4.9 | 6.3 | 200 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 3.1 | 4.9 | 5.7 | 200 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 13.3 | 17.6 | 21.0 | 100 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 13.9 | 15.9 | 16.1 | 100 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 88.7 | 127.3 | 129.2 | 50 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 100.1 | 132.7 | 134.3 | 50 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 870.8 | 949.0 | 969.1 | 20 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 940.6 | 1,013.7 | 1,033.0 | 20 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 10,297.2 | 11,093.3 | 11,093.3 | 10 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 11,415.2 | 11,872.9 | 11,872.9 | 10 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### Startup (first request after a restart)

| Form | Rows | Product | Startup p50 | Startup p95 | Startup max | Startup n |
|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | NA | NA | NA | - |
| zone_trips_1 | 1 | Provisa | NA | NA | NA | - |
| trips_10 | 10 | Provisa | NA | NA | NA | - |
| zone_trips_10 | 10 | Provisa | NA | NA | NA | - |
| trips_100 | 100 | Provisa | NA | NA | NA | - |
| zone_trips_100 | 100 | Provisa | NA | NA | NA | - |
| trips_1000 | 1,000 | Provisa | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Provisa | NA | NA | NA | - |
| trips_10000 | 10,000 | Provisa | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Provisa | NA | NA | NA | - |
| trips_100000 | 100,000 | Provisa | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Provisa | NA | NA | NA | - |
| trips_1 | 1 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_10 | 10 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_100 | 100 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_1000 | 1,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_10000 | 10,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_100000 | 100,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_1 | 1 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1 | 1 | PostGraphile v5 | NA | NA | NA | - |
| trips_10 | 10 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10 | 10 | PostGraphile v5 | NA | NA | NA | - |
| trips_100 | 100 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100 | 100 | PostGraphile v5 | NA | NA | NA | - |
| trips_1000 | 1,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | NA | NA | NA | - |
| trips_10000 | 10,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | NA | NA | NA | - |
| trips_100000 | 100,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | NA | NA | NA | - |
| trips_1 | 1 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1 | 1 | Constellation (Nhost) | NA | NA | NA | - |
| trips_10 | 10 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10 | 10 | Constellation (Nhost) | NA | NA | NA | - |
| trips_100 | 100 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100 | 100 | Constellation (Nhost) | NA | NA | NA | - |
| trips_1000 | 1,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | NA | NA | NA | - |
| trips_10000 | 10,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | NA | NA | NA | - |
| trips_100000 | 100,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | NA | NA | NA | - |
| trips_1 | 1 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_10 | 10 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_100 | 100 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_1000 | 1,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_10000 | 10,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_100000 | 100,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | NA | NA | NA | - |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### First compile after startup

| Form | Rows | Product | First compile p50 | First compile p95 | First compile max | First compile n |
|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | NA | NA | NA | - |
| zone_trips_1 | 1 | Provisa | NA | NA | NA | - |
| trips_10 | 10 | Provisa | NA | NA | NA | - |
| zone_trips_10 | 10 | Provisa | NA | NA | NA | - |
| trips_100 | 100 | Provisa | NA | NA | NA | - |
| zone_trips_100 | 100 | Provisa | NA | NA | NA | - |
| trips_1000 | 1,000 | Provisa | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Provisa | NA | NA | NA | - |
| trips_10000 | 10,000 | Provisa | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Provisa | NA | NA | NA | - |
| trips_100000 | 100,000 | Provisa | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Provisa | NA | NA | NA | - |
| trips_1 | 1 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_10 | 10 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_100 | 100 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_1000 | 1,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_10000 | 10,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_100000 | 100,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | NA | NA | NA | - |
| trips_1 | 1 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1 | 1 | PostGraphile v5 | NA | NA | NA | - |
| trips_10 | 10 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10 | 10 | PostGraphile v5 | NA | NA | NA | - |
| trips_100 | 100 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100 | 100 | PostGraphile v5 | NA | NA | NA | - |
| trips_1000 | 1,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | NA | NA | NA | - |
| trips_10000 | 10,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | NA | NA | NA | - |
| trips_100000 | 100,000 | PostGraphile v5 | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | NA | NA | NA | - |
| trips_1 | 1 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1 | 1 | Constellation (Nhost) | NA | NA | NA | - |
| trips_10 | 10 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10 | 10 | Constellation (Nhost) | NA | NA | NA | - |
| trips_100 | 100 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100 | 100 | Constellation (Nhost) | NA | NA | NA | - |
| trips_1000 | 1,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | NA | NA | NA | - |
| trips_10000 | 10,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | NA | NA | NA | - |
| trips_100000 | 100,000 | Constellation (Nhost) | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | NA | NA | NA | - |
| trips_1 | 1 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_10 | 10 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_100 | 100 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_1000 | 1,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_10000 | 10,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | NA | NA | NA | - |
| trips_100000 | 100,000 | Apollo Server + Prisma | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | NA | NA | NA | - |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### First compile, distinct-shape stream

| Product | Shapes | Rows | Startup | p50 | p95 | p99 | Requests/s |
|---|---|---|---|---|---|---|---|
| Provisa | 200 | 10 | 2,329.9 | 64.5 | 237.2 | 307.7 | 13.7 |
| Hasura v2 Community Edition | 200 | 10 | 3.3 | 1.7 | 2.1 | 2.5 | 570.0 |
| PostGraphile v5 | 200 | 10 | 52.3 | 5.5 | 10.1 | 19.1 | 158.5 |
| Constellation (Nhost) | 200 | 10 | 2.6 | 1.5 | 1.8 | 2.6 | 664.9 |
| Apollo Server + Prisma | 200 | 10 | 173.8 | 5.5 | 12.1 | 27.2 | 140.8 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### Throughput (warm)

| Form | Rows | Product | Mode | Concurrency | Requests/s | p50 | p99 | Errors | Client-limited |
|---|---|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 1 | 1,492.6 | 0.6 | 1.0 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 4 | 4,832.5 | 0.7 | 2.7 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 16 | 8,396.0 | 1.2 | 5.0 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 64 | 6,163.4 | 2.4 | 10.7 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 1 | 1,070.5 | 0.8 | 4.4 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 3,640.2 | 0.8 | 4.6 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 6,702.2 | 1.2 | 5.5 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 6,046.4 | 2.7 | 10.1 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 1 | 950.9 | 0.9 | 4.5 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 4 | 4,157.5 | 0.8 | 3.7 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 16 | 6,820.2 | 1.3 | 5.4 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 64 | 6,179.8 | 3.0 | 12.8 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 947.1 | 0.9 | 4.5 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 3,072.2 | 1.0 | 4.9 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 6,724.2 | 1.5 | 5.9 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 6,243.5 | 2.7 | 9.9 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 1 | 613.0 | 1.2 | 5.9 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 4 | 2,240.9 | 1.3 | 5.8 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 16 | 4,720.2 | 3.0 | 8.9 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 64 | 6,530.9 | 9.5 | 20.3 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 544.4 | 1.5 | 5.1 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 1,630.6 | 2.1 | 6.5 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 2,473.6 | 5.7 | 16.1 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 2,605.4 | 23.7 | 58.8 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 1 | 411.0 | 2.3 | 3.4 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 4 | 1,058.6 | 3.6 | 6.8 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 16 | 1,203.1 | 12.1 | 36.7 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 64 | 1,484.5 | 38.9 | 93.4 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 177.4 | 5.5 | 7.1 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 423.5 | 9.1 | 13.4 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 423.4 | 37.7 | 54.0 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 423.1 | 143.2 | 290.2 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 1 | 88.5 | 10.9 | 16.1 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 4 | 167.5 | 23.8 | 47.5 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 16 | 209.1 | 84.1 | 117.2 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 64 | 213.2 | 304.9 | 526.8 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 33.8 | 29.4 | 31.9 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 78.2 | 50.5 | 65.6 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 69.6 | 206.5 | 829.5 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 49.9 | 1,087.4 | 2,924.5 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 1 | 10.5 | 90.1 | 135.8 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 4 | 22.9 | 172.6 | 194.4 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 16 | 21.6 | 859.1 | 1,078.0 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 64 | 20.0 | 3,256.5 | 3,682.0 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 2.6 | 379.5 | 409.0 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 5.9 | 659.5 | 776.3 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 8.2 | 1,635.4 | 2,975.8 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 9.8 | 5,137.6 | 9,930.6 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 646.6 | 1.5 | 2.1 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,235.4 | 1.7 | 2.7 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,270.9 | 7.0 | 8.9 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 2,158.8 | 29.1 | 36.4 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 541.8 | 1.8 | 2.5 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 1,776.1 | 2.2 | 3.5 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 1,801.1 | 8.8 | 11.1 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 1,832.2 | 34.1 | 42.2 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 681.0 | 1.4 | 1.9 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,255.9 | 1.7 | 2.6 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 2,239.1 | 7.1 | 8.8 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 2,088.1 | 30.0 | 37.5 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 576.5 | 1.7 | 2.2 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 1,860.2 | 2.1 | 3.2 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 1,826.4 | 8.9 | 11.4 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,605.0 | 39.2 | 48.2 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 532.5 | 1.8 | 2.4 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,820.1 | 2.1 | 3.1 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,123.8 | 7.6 | 9.4 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,854.8 | 33.8 | 41.5 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 354.8 | 2.8 | 3.5 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,204.6 | 3.2 | 4.7 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,129.4 | 7.2 | 14.3 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,460.6 | 43.2 | 52.4 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 167.9 | 5.9 | 6.9 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 534.6 | 7.5 | 10.1 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 785.5 | 19.9 | 35.8 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 792.4 | 74.3 | 172.7 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 101.8 | 9.8 | 10.7 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 290.2 | 13.7 | 18.1 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 310.0 | 52.0 | 79.5 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 310.1 | 182.3 | 507.4 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 23.6 | 42.3 | 44.5 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 67.9 | 60.6 | 76.0 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 82.1 | 196.0 | 308.5 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 83.9 | 720.4 | 1,532.4 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 6.5 | 150.2 | 183.7 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 16.1 | 244.8 | 288.7 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 17.2 | 516.8 | 1,616.7 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 16.5 | 3,047.9 | 8,591.1 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 2.5 | 398.8 | 532.2 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 7.4 | 535.8 | 755.5 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 8.4 | 1,887.6 | 2,930.3 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 7.2 | 6,406.7 | 9,781.0 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.9 | 553.4 | 563.8 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 5.0 | 757.1 | 1,011.7 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 5.2 | 3,009.6 | 4,306.2 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 3.1 | 5,714.7 | 9,771.8 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 1 | 724.2 | 1.3 | 4.0 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,034.4 | 1.7 | 6.3 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 16 | 3,356.1 | 3.8 | 15.0 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,520.9 | 16.5 | 38.0 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 683.4 | 1.4 | 3.8 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,062.6 | 1.7 | 5.8 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 3,023.1 | 4.5 | 14.9 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,126.6 | 19.0 | 42.4 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 1 | 749.8 | 1.3 | 3.5 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 4 | 2,185.2 | 1.7 | 5.5 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 16 | 3,070.9 | 4.3 | 13.6 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 64 | 3,198.5 | 18.4 | 42.7 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 658.1 | 1.4 | 3.5 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 1,959.0 | 1.9 | 5.2 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,826.6 | 4.4 | 16.6 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 2,928.4 | 20.6 | 40.6 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 1 | 473.2 | 2.0 | 3.7 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,306.4 | 2.8 | 6.8 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,614.6 | 8.6 | 21.4 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,628.8 | 37.6 | 73.8 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 378.4 | 2.5 | 4.0 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,154.5 | 3.3 | 6.7 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,657.9 | 9.0 | 18.8 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,728.9 | 35.4 | 68.3 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 113.8 | 8.5 | 12.1 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 259.6 | 14.8 | 23.9 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 270.4 | 53.6 | 120.1 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 252.4 | 252.4 | 412.9 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 84.6 | 11.7 | 14.1 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 255.4 | 15.0 | 22.9 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 303.1 | 49.1 | 105.1 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 274.2 | 229.8 | 380.4 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 13.5 | 70.8 | 104.2 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 27.1 | 142.2 | 195.4 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 26.8 | 567.1 | 845.5 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 27.0 | 1,507.0 | 7,518.2 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 5.9 | 168.3 | 205.1 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 17.1 | 236.9 | 294.4 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 20.9 | 752.0 | 1,270.9 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 23.9 | 2,718.9 | 4,082.9 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.2 | 772.1 | 814.0 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.5 | 1,509.3 | 1,627.2 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.4 | 7,567.8 | 9,305.2 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 1.9 | 6,406.2 | 9,693.4 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.1 | 852.6 | 905.7 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.9 | 1,386.7 | 2,111.7 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 3.0 | 5,446.6 | 9,365.1 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.1 | 7,560.7 | 7,560.7 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,067.9 | 0.9 | 1.3 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,907.4 | 1.0 | 1.7 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 12,734.8 | 1.2 | 2.4 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 16,811.0 | 3.3 | 9.9 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,010.1 | 1.0 | 1.4 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,788.2 | 1.0 | 1.7 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 11,525.9 | 1.3 | 2.7 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 14,719.1 | 3.8 | 10.6 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,127.0 | 0.9 | 1.2 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,926.6 | 1.0 | 1.6 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 12,144.4 | 1.2 | 2.5 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 15,733.4 | 3.6 | 10.3 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,035.8 | 0.9 | 1.3 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,413.2 | 1.1 | 1.8 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 9,558.4 | 1.6 | 3.0 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 10,360.2 | 5.9 | 11.1 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 822.1 | 1.2 | 1.6 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 2,877.2 | 1.3 | 2.0 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 6,402.1 | 2.4 | 4.3 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 6,678.2 | 9.5 | 14.6 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 554.4 | 1.8 | 2.2 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 1,699.1 | 2.3 | 3.3 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 2,223.6 | 6.9 | 14.2 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 2,219.8 | 28.8 | 38.4 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 251.6 | 3.9 | 4.9 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 691.9 | 5.7 | 7.6 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 778.1 | 20.6 | 34.2 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 778.5 | 81.3 | 108.0 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 123.9 | 8.0 | 9.2 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 298.2 | 13.2 | 16.0 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 308.5 | 51.9 | 71.2 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 307.4 | 208.7 | 247.8 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 33.4 | 29.7 | 31.8 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 79.0 | 50.4 | 56.7 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 80.2 | 203.5 | 264.6 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 79.9 | 831.2 | 1,366.3 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 7.2 | 137.0 | 165.4 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 16.8 | 233.5 | 264.8 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 16.6 | 715.2 | 1,572.7 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 16.2 | 3,525.2 | 6,959.9 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 3.5 | 277.5 | 286.7 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 7.8 | 516.9 | 560.7 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 8.0 | 2,727.4 | 2,944.9 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 6.8 | 5,364.8 | 8,934.6 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 2.2 | 439.5 | 449.8 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 5.0 | 788.4 | 886.2 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 5.1 | 3,395.9 | 3,702.9 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 5.0 | 7,751.4 | 8,873.1 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 561.9 | 1.7 | 3.7 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,322.9 | 2.6 | 7.9 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,322.0 | 5.0 | 24.3 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,627.8 | 23.1 | 48.9 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 407.1 | 2.3 | 4.4 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,113.5 | 3.2 | 7.9 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 1,526.1 | 10.0 | 21.0 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 1,550.4 | 39.6 | 68.3 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 391.5 | 2.2 | 4.6 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 952.5 | 3.4 | 10.3 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,151.0 | 13.1 | 26.8 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 1,127.6 | 54.0 | 103.9 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 276.5 | 3.2 | 5.8 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 715.9 | 4.8 | 11.3 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 852.5 | 17.7 | 40.3 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 842.9 | 75.3 | 130.2 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 82.6 | 11.9 | 15.2 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 175.2 | 21.8 | 38.1 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 194.9 | 77.9 | 148.9 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 204.2 | 308.5 | 500.3 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 65.6 | 15.5 | 24.6 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 154.4 | 25.2 | 41.5 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 151.6 | 101.2 | 190.0 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 169.5 | 375.0 | 474.7 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 11.0 | 88.1 | 126.9 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 21.5 | 182.3 | 266.6 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 21.8 | 713.3 | 1,860.0 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 21.5 | 1,501.6 | 9,119.8 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 10.0 | 97.6 | 131.9 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 19.5 | 200.0 | 279.6 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 20.2 | 791.4 | 1,067.6 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 20.5 | 3,022.7 | 5,933.6 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.1 | 874.1 | 918.4 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.1 | 1,887.8 | 2,363.6 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 2.2 | 3,775.7 | 9,553.8 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.6 | 7,637.9 | 9,546.9 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.0 | 1,017.7 | 1,035.6 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.0 | 2,117.9 | 2,850.1 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 1.2 | 2,160.0 | 8,193.9 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.4 | 6,165.9 | 8,211.4 | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### CPU a request (warm)

| Form | Rows | Product | Mode | Concurrency | Requests/s | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 1 | 1,492.6 | 0.63 | 0.18 |
| trips_1 | 1 | Provisa | uncached | 4 | 4,832.5 | 0.68 | 0.20 |
| trips_1 | 1 | Provisa | uncached | 16 | 8,396.0 | 0.49 | 0.21 |
| trips_1 | 1 | Provisa | uncached | 64 | 6,163.4 | 0.56 | 0.20 |
| zone_trips_1 | 1 | Provisa | uncached | 1 | 1,070.5 | 3.90 | 0.34 |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 3,640.2 | 1.15 | 0.21 |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 6,702.2 | 0.60 | 0.25 |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 6,046.4 | 0.62 | 0.25 |
| trips_10 | 10 | Provisa | uncached | 1 | 950.9 | 4.28 | 0.42 |
| trips_10 | 10 | Provisa | uncached | 4 | 4,157.5 | 0.99 | 0.20 |
| trips_10 | 10 | Provisa | uncached | 16 | 6,820.2 | 0.62 | 0.22 |
| trips_10 | 10 | Provisa | uncached | 64 | 6,179.8 | 0.57 | 0.23 |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 947.1 | 4.27 | 0.40 |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 3,072.2 | 1.33 | 0.34 |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 6,724.2 | 0.61 | 0.38 |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 6,243.5 | 0.65 | 0.38 |
| trips_100 | 100 | Provisa | uncached | 1 | 613.0 | 6.79 | 0.54 |
| trips_100 | 100 | Provisa | uncached | 4 | 2,240.9 | 1.93 | 0.37 |
| trips_100 | 100 | Provisa | uncached | 16 | 4,720.2 | 0.90 | 0.34 |
| trips_100 | 100 | Provisa | uncached | 64 | 6,530.9 | 0.65 | 0.36 |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 544.4 | 7.38 | 0.88 |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 1,630.6 | 2.56 | 1.17 |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 2,473.6 | 1.57 | 1.59 |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 2,605.4 | 1.20 | 1.55 |
| trips_1000 | 1,000 | Provisa | uncached | 1 | 411.0 | 3.88 | 0.96 |
| trips_1000 | 1,000 | Provisa | uncached | 4 | 1,058.6 | 2.47 | 1.23 |
| trips_1000 | 1,000 | Provisa | uncached | 16 | 1,203.1 | 3.06 | 1.47 |
| trips_1000 | 1,000 | Provisa | uncached | 64 | 1,484.5 | 2.66 | 1.49 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 177.4 | 1.56 | 4.88 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 423.5 | 1.32 | 8.21 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 423.4 | 1.66 | 9.44 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 423.1 | 1.72 | 9.46 |
| trips_10000 | 10,000 | Provisa | uncached | 1 | 88.5 | 10.60 | 6.75 |
| trips_10000 | 10,000 | Provisa | uncached | 4 | 167.5 | 12.38 | 8.22 |
| trips_10000 | 10,000 | Provisa | uncached | 16 | 209.1 | 19.29 | 10.48 |
| trips_10000 | 10,000 | Provisa | uncached | 64 | 213.2 | 18.71 | 12.17 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 33.8 | 7.17 | 26.78 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 78.2 | 6.51 | 48.16 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 69.6 | 7.61 | 62.18 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 49.9 | 7.52 | 79.83 |
| trips_100000 | 100,000 | Provisa | uncached | 1 | 10.5 | 177.75 | 76.77 |
| trips_100000 | 100,000 | Provisa | uncached | 4 | 22.9 | 175.48 | 82.94 |
| trips_100000 | 100,000 | Provisa | uncached | 16 | 21.6 | 182.11 | 117.24 |
| trips_100000 | 100,000 | Provisa | uncached | 64 | 20.0 | 176.94 | 134.03 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 2.6 | 81.20 | 301.39 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 5.9 | 71.29 | 535.05 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 8.2 | 77.09 | 479.72 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 9.8 | 95.65 | 467.97 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 646.6 | 0.82 | 0.13 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,235.4 | 0.84 | 0.11 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,270.9 | 1.07 | 0.12 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 2,158.8 | 1.14 | 0.11 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 541.8 | 1.04 | 0.17 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 1,776.1 | 1.10 | 0.16 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 1,801.1 | 1.27 | 0.16 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 1,832.2 | 1.40 | 0.15 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 681.0 | 0.77 | 0.13 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,255.9 | 0.85 | 0.13 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 2,239.1 | 1.07 | 0.14 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 2,088.1 | 1.17 | 0.14 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 576.5 | 0.96 | 0.22 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 1,860.2 | 1.05 | 0.22 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 1,826.4 | 1.28 | 0.27 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,605.0 | 1.49 | 0.30 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 532.5 | 0.88 | 0.38 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,820.1 | 0.93 | 0.39 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,123.8 | 1.16 | 0.45 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,854.8 | 1.30 | 0.48 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 354.8 | 1.16 | 0.98 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,204.6 | 1.17 | 1.20 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,129.4 | 1.38 | 1.71 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,460.6 | 1.62 | 1.53 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 167.9 | 2.40 | 2.69 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 534.6 | 2.55 | 3.84 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 785.5 | 2.92 | 4.98 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 792.4 | 3.75 | 5.05 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 101.8 | 2.52 | 6.41 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 290.2 | 2.55 | 10.05 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 310.0 | 2.84 | 12.88 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 310.1 | 3.63 | 12.93 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 23.6 | 15.86 | 24.27 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 67.9 | 18.26 | 37.89 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 82.1 | 21.01 | 48.34 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 83.9 | 22.10 | 48.43 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 6.5 | 14.95 | 136.17 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 16.1 | 16.27 | 226.70 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 17.2 | 16.54 | 235.67 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 16.5 | 16.81 | 237.70 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 2.5 | 146.76 | 249.53 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 7.4 | 176.63 | 388.50 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 8.4 | 197.90 | 489.21 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 7.2 | 214.79 | 491.32 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.9 | 132.50 | 413.49 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 5.0 | 146.57 | 639.62 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 5.2 | 172.76 | 763.51 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 3.1 | 187.84 | 768.31 |
| trips_1 | 1 | PostGraphile v5 | uncached | 1 | 724.2 | 1.41 | 0.07 |
| trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,034.4 | 1.67 | 0.07 |
| trips_1 | 1 | PostGraphile v5 | uncached | 16 | 3,356.1 | 1.20 | 0.08 |
| trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,520.9 | 1.15 | 0.09 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 683.4 | 1.21 | 0.12 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,062.6 | 1.45 | 0.10 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 3,023.1 | 1.32 | 0.10 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,126.6 | 1.28 | 0.12 |
| trips_10 | 10 | PostGraphile v5 | uncached | 1 | 749.8 | 1.10 | 0.09 |
| trips_10 | 10 | PostGraphile v5 | uncached | 4 | 2,185.2 | 1.35 | 0.08 |
| trips_10 | 10 | PostGraphile v5 | uncached | 16 | 3,070.9 | 1.30 | 0.09 |
| trips_10 | 10 | PostGraphile v5 | uncached | 64 | 3,198.5 | 1.26 | 0.10 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 658.1 | 1.23 | 0.17 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 1,959.0 | 1.48 | 0.17 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,826.6 | 1.42 | 0.19 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 2,928.4 | 1.38 | 0.20 |
| trips_100 | 100 | PostGraphile v5 | uncached | 1 | 473.2 | 1.89 | 0.21 |
| trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,306.4 | 2.47 | 0.19 |
| trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,614.6 | 2.49 | 0.20 |
| trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,628.8 | 2.47 | 0.21 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 378.4 | 1.86 | 0.71 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,154.5 | 2.34 | 0.85 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,657.9 | 2.41 | 1.02 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,728.9 | 2.34 | 1.11 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 113.8 | 9.44 | 1.11 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 259.6 | 14.62 | 1.17 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 270.4 | 14.89 | 1.31 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 252.4 | 15.94 | 1.53 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 84.6 | 7.62 | 4.66 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 255.4 | 9.97 | 5.60 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 303.1 | 11.63 | 8.34 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 274.2 | 14.67 | 8.37 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 13.5 | 93.85 | 10.03 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 27.1 | 147.04 | 10.08 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 26.8 | 149.17 | 12.04 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 27.0 | 150.54 | 14.14 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 5.9 | 93.06 | 109.07 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 17.1 | 111.20 | 145.91 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 20.9 | 116.82 | 172.20 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 23.9 | 113.98 | 180.93 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.2 | 1,015.64 | 96.36 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.5 | 1,523.57 | 107.91 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.4 | 1,486.75 | 133.45 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 1.9 | 1,439.72 | 113.81 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.1 | 901.84 | 211.79 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.9 | 1,273.66 | 244.63 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 3.0 | 1,275.55 | 352.79 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.1 | 1,236.12 | 341.32 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,067.9 | 0.42 | 0.13 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,907.4 | 0.34 | 0.12 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 12,734.8 | 0.24 | 0.12 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 16,811.0 | 0.23 | 0.14 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,010.1 | 0.45 | 0.14 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,788.2 | 0.37 | 0.15 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 11,525.9 | 0.27 | 0.17 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 14,719.1 | 0.26 | 0.19 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,127.0 | 0.37 | 0.14 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,926.6 | 0.34 | 0.14 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 12,144.4 | 0.25 | 0.16 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 15,733.4 | 0.24 | 0.18 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,035.8 | 0.39 | 0.22 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,413.2 | 0.38 | 0.26 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 9,558.4 | 0.30 | 0.33 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 10,360.2 | 0.30 | 0.36 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 822.1 | 0.50 | 0.37 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 2,877.2 | 0.43 | 0.44 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 6,402.1 | 0.37 | 0.57 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 6,678.2 | 0.37 | 0.59 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 554.4 | 0.54 | 0.89 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 1,699.1 | 0.50 | 1.34 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 2,223.6 | 0.47 | 1.75 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 2,219.8 | 0.50 | 1.80 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 251.6 | 1.08 | 2.73 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 691.9 | 1.04 | 4.35 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 778.1 | 1.06 | 5.10 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 778.5 | 1.10 | 5.13 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 123.9 | 1.22 | 6.55 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 298.2 | 1.14 | 11.67 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 308.5 | 1.18 | 12.98 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 307.4 | 1.27 | 13.04 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 33.4 | 5.64 | 25.79 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 79.0 | 5.97 | 46.19 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 80.2 | 5.32 | 50.45 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 79.9 | 5.05 | 50.22 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 7.2 | 4.16 | 135.47 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 16.8 | 4.50 | 231.31 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 16.6 | 4.73 | 234.25 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 16.2 | 5.34 | 237.52 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 3.5 | 31.05 | 253.47 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 7.8 | 35.95 | 484.47 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 8.0 | 36.24 | 502.85 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 6.8 | 37.63 | 506.43 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 2.2 | 29.07 | 416.92 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 5.0 | 33.94 | 749.97 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 5.1 | 34.88 | 764.18 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 5.0 | 35.15 | 763.27 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 561.9 | 1.96 | 0.19 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,322.9 | 2.61 | 0.20 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,322.0 | 1.78 | 0.20 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,627.8 | 1.53 | 0.20 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 407.1 | 2.04 | 0.39 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,113.5 | 2.78 | 0.43 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 1,526.1 | 2.63 | 0.46 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 1,550.4 | 2.59 | 0.50 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 391.5 | 2.33 | 0.23 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 952.5 | 3.68 | 0.22 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,151.0 | 3.50 | 0.23 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 1,127.6 | 3.56 | 0.25 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 276.5 | 3.28 | 0.51 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 715.9 | 4.68 | 0.52 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 852.5 | 4.69 | 0.59 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 842.9 | 4.76 | 0.61 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 82.6 | 14.08 | 0.62 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 175.2 | 22.50 | 0.47 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 194.9 | 20.69 | 0.48 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 204.2 | 19.73 | 0.47 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 65.6 | 19.80 | 1.41 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 154.4 | 24.97 | 1.31 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 151.6 | 26.32 | 1.53 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 169.5 | 23.73 | 1.50 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 11.0 | 135.33 | 3.27 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 21.5 | 187.96 | 2.13 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 21.8 | 185.55 | 2.48 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 21.5 | 185.37 | 2.83 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 10.0 | 144.64 | 6.90 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 19.5 | 205.48 | 6.13 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 20.2 | 198.47 | 7.25 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 20.5 | 195.77 | 7.74 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.1 | 1,401.57 | 24.58 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.1 | 1,918.33 | 16.74 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 2.2 | 1,851.01 | 19.37 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.6 | 1,860.08 | 19.51 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.0 | 1,586.41 | 38.65 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.0 | 2,089.32 | 40.66 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 1.2 | 2,008.97 | 49.87 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.4 | 1,907.99 | 45.51 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | 18,743.09 | 215.23 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | 23,617.89 | 218.59 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | 22,689.81 | 236.25 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | 23,157.86 | 203.06 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | 18,710.00 | 479.26 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | 23,995.45 | 448.39 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | 23,756.47 | 423.07 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | 24,652.60 | 370.34 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### Mixed workload by shape and rows (internal: not for publication)

| Product | Shape | Rows | n | Mixed p50 | Mixed p99 | Alone p50 | Alone p99 | CPU/request alone |
|---|---|---|---|---|---|---|---|---|
| Provisa | filter | 1 | 218 | 1.0 | 6.6 | 0.9 | 21.2 | 1.3 |
| Provisa | filter | 10 | 132 | 1.1 | 9.8 | 0.9 | 13.8 | 0.8 |
| Provisa | filter | 100 | 79 | 2.2 | 28.3 | 2.2 | 4.8 | 1.5 |
| Provisa | filter | 1,000 | 48 | 9.5 | 30.4 | 9.2 | 26.4 | 2.6 |
| Provisa | filter | 10,000 | 55 | 38.5 | 151.7 | 46.2 | 109.6 | 14.2 |
| Provisa | flat | 1 | 234 | 0.9 | 10.1 | 0.9 | 60.9 | 1.6 |
| Provisa | flat | 10 | 117 | 1.0 | 7.7 | 1.0 | 3.7 | 1.5 |
| Provisa | flat | 100 | 75 | 1.2 | 51.8 | 1.6 | 3.9 | 1.2 |
| Provisa | flat | 1,000 | 52 | 3.1 | 21.2 | 3.3 | 33.9 | 3.2 |
| Provisa | flat | 10,000 | 49 | 16.1 | 84.7 | 19.6 | 34.9 | 15.6 |
| Provisa | join | 1 | 243 | 1.0 | 20.3 | 0.9 | 19.5 | 1.5 |
| Provisa | join | 10 | 101 | 1.1 | 77.4 | 1.0 | 109.4 | 2.4 |
| Provisa | join | 100 | 73 | 2.3 | 107.1 | 1.9 | 168.7 | 3.4 |
| Provisa | join | 1,000 | 72 | 9.5 | 102.9 | 8.4 | 76.3 | 3.0 |
| Provisa | join | 10,000 | 52 | 50.0 | 248.1 | 52.1 | 197.4 | 9.1 |
| Hasura v2 Community Edition | filter | 1 | 218 | 1.6 | 4.4 | 1.6 | 24.0 | 0.9 |
| Hasura v2 Community Edition | filter | 10 | 132 | 2.0 | 3.1 | 2.0 | 5.2 | 1.1 |
| Hasura v2 Community Edition | filter | 100 | 79 | 3.4 | 25.2 | 3.0 | 6.5 | 1.2 |
| Hasura v2 Community Edition | filter | 1,000 | 48 | 13.9 | 17.0 | 15.7 | 21.3 | 2.9 |
| Hasura v2 Community Edition | filter | 10,000 | 55 | 84.6 | 100.6 | 95.4 | 114.0 | 18.1 |
| Hasura v2 Community Edition | flat | 1 | 234 | 1.5 | 2.7 | 1.6 | 23.0 | 0.9 |
| Hasura v2 Community Edition | flat | 10 | 117 | 1.7 | 8.0 | 1.7 | 4.4 | 1.1 |
| Hasura v2 Community Edition | flat | 100 | 75 | 2.2 | 3.2 | 2.0 | 5.0 | 1.2 |
| Hasura v2 Community Edition | flat | 1,000 | 52 | 7.5 | 9.1 | 6.4 | 11.5 | 3.0 |
| Hasura v2 Community Edition | flat | 10,000 | 49 | 60.4 | 86.3 | 64.4 | 86.9 | 19.7 |
| Hasura v2 Community Edition | join | 1 | 243 | 1.8 | 3.0 | 1.8 | 24.4 | 1.1 |
| Hasura v2 Community Edition | join | 10 | 101 | 2.1 | 3.4 | 2.1 | 5.1 | 1.3 |
| Hasura v2 Community Edition | join | 100 | 73 | 3.4 | 25.3 | 3.1 | 6.4 | 1.5 |
| Hasura v2 Community Edition | join | 1,000 | 72 | 14.6 | 17.3 | 12.9 | 20.6 | 2.7 |
| Hasura v2 Community Edition | join | 10,000 | 52 | 226.8 | 299.0 | 236.5 | 304.2 | 16.1 |
| PostGraphile v5 | filter | 1 | 218 | 3.1 | 20.7 | 2.6 | 24.1 | 2.5 |
| PostGraphile v5 | filter | 10 | 132 | 3.2 | 20.6 | 3.4 | 10.7 | 4.6 |
| PostGraphile v5 | filter | 100 | 79 | 5.4 | 45.9 | 6.4 | 19.3 | 1.8 |
| PostGraphile v5 | filter | 1,000 | 48 | 19.3 | 60.3 | 22.0 | 90.3 | 17.9 |
| PostGraphile v5 | filter | 10,000 | 55 | 140.1 | 311.3 | 164.2 | 248.0 | 160.4 |
| PostGraphile v5 | flat | 1 | 234 | 2.9 | 11.9 | 2.9 | 19.0 | 1.4 |
| PostGraphile v5 | flat | 10 | 117 | 3.0 | 18.3 | 3.8 | 18.0 | 5.7 |
| PostGraphile v5 | flat | 100 | 75 | 4.4 | 18.2 | 5.9 | 18.4 | 5.0 |
| PostGraphile v5 | flat | 1,000 | 52 | 15.4 | 33.2 | 27.2 | 97.4 | 20.8 |
| PostGraphile v5 | flat | 10,000 | 49 | 131.2 | 177.8 | 154.8 | 245.3 | 157.3 |
| PostGraphile v5 | join | 1 | 243 | 3.2 | 26.7 | 3.8 | 22.8 | 3.0 |
| PostGraphile v5 | join | 10 | 101 | 3.7 | 13.8 | 3.4 | 7.5 | 2.9 |
| PostGraphile v5 | join | 100 | 73 | 5.1 | 75.3 | 5.6 | 11.9 | 1.6 |
| PostGraphile v5 | join | 1,000 | 72 | 20.2 | 65.8 | 18.8 | 48.7 | 14.0 |
| PostGraphile v5 | join | 10,000 | 52 | 232.5 | 296.1 | 237.0 | 413.9 | 120.7 |
| Constellation (Nhost) | filter | 1 | 218 | 1.1 | 2.4 | 1.1 | 19.0 | 0.4 |
| Constellation (Nhost) | filter | 10 | 132 | 1.5 | 2.9 | 1.4 | 19.7 | 0.4 |
| Constellation (Nhost) | filter | 100 | 79 | 2.9 | 18.2 | 2.7 | 6.0 | 0.7 |
| Constellation (Nhost) | filter | 1,000 | 48 | 12.9 | 15.2 | 14.0 | 18.1 | 1.3 |
| Constellation (Nhost) | filter | 10,000 | 55 | 79.0 | 91.0 | 81.8 | 97.8 | 6.0 |
| Constellation (Nhost) | flat | 1 | 234 | 1.0 | 2.2 | 1.1 | 24.5 | 0.4 |
| Constellation (Nhost) | flat | 10 | 117 | 1.1 | 2.9 | 1.0 | 3.6 | 0.4 |
| Constellation (Nhost) | flat | 100 | 75 | 1.6 | 17.2 | 1.6 | 4.8 | 0.6 |
| Constellation (Nhost) | flat | 1,000 | 52 | 5.9 | 6.6 | 5.8 | 9.8 | 1.4 |
| Constellation (Nhost) | flat | 10,000 | 49 | 49.3 | 91.4 | 53.7 | 62.7 | 5.8 |
| Constellation (Nhost) | join | 1 | 243 | 1.2 | 5.0 | 1.1 | 19.5 | 0.4 |
| Constellation (Nhost) | join | 10 | 101 | 1.4 | 2.2 | 1.3 | 4.3 | 0.4 |
| Constellation (Nhost) | join | 100 | 73 | 2.8 | 17.8 | 2.5 | 5.5 | 0.6 |
| Constellation (Nhost) | join | 1,000 | 72 | 13.2 | 15.2 | 12.8 | 20.3 | 1.6 |
| Constellation (Nhost) | join | 10,000 | 52 | 230.1 | 289.5 | 236.1 | 318.7 | 6.3 |
| Apollo Server + Prisma | filter | 1 | 218 | 6.5 | 36.2 | 3.1 | 21.8 | 3.2 |
| Apollo Server + Prisma | filter | 10 | 132 | 8.8 | 80.2 | 7.3 | 25.5 | 6.5 |
| Apollo Server + Prisma | filter | 100 | 79 | 27.6 | 143.3 | 25.0 | 55.5 | 25.7 |
| Apollo Server + Prisma | filter | 1,000 | 48 | 183.1 | 309.9 | 171.3 | 376.3 | 178.6 |
| Apollo Server + Prisma | filter | 10,000 | 55 | 1,747.3 | 2,498.1 | 1,681.6 | 2,166.9 | 1,710.8 |
| Apollo Server + Prisma | flat | 1 | 234 | 6.3 | 37.3 | 3.2 | 22.9 | 2.9 |
| Apollo Server + Prisma | flat | 10 | 117 | 8.7 | 26.9 | 4.8 | 9.2 | 4.9 |
| Apollo Server + Prisma | flat | 100 | 75 | 24.5 | 188.7 | 24.4 | 62.3 | 26.8 |
| Apollo Server + Prisma | flat | 1,000 | 52 | 174.1 | 311.3 | 173.1 | 302.7 | 179.0 |
| Apollo Server + Prisma | flat | 10,000 | 49 | 1,747.5 | 2,027.3 | 1,653.0 | 2,101.5 | 1,704.9 |
| Apollo Server + Prisma | join | 1 | 243 | 10.6 | 75.1 | 5.0 | 23.2 | 4.8 |
| Apollo Server + Prisma | join | 10 | 101 | 12.5 | 76.4 | 7.9 | 17.9 | 6.1 |
| Apollo Server + Prisma | join | 100 | 73 | 31.7 | 200.6 | 27.3 | 97.0 | 31.3 |
| Apollo Server + Prisma | join | 1,000 | 72 | 200.1 | 368.5 | 192.3 | 279.2 | 193.9 |
| Apollo Server + Prisma | join | 10,000 | 52 | 1,853.2 | 2,285.0 | 1,813.1 | 2,177.8 | 1,819.3 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### Mixed workload interference (internal: not for publication)

| Product | Requests | Small p50 mixed | Small p50 alone | Interference ratio | CPU/request mixed | CPU/request expected | Errors |
|---|---|---|---|---|---|---|---|
| Provisa | 1600 | 1.0 | 1.0 | 1.05 | 3.2 | 2.8 | 0 |
| Hasura v2 Community Edition | 1600 | 1.9 | 1.9 | 1.00 | 2.6 | 2.9 | 0 |
| PostGraphile v5 | 1600 | 3.5 | 3.5 | 1.00 | 18.5 | 18.5 | 0 |
| Constellation (Nhost) | 1600 | 1.3 | 1.2 | 1.07 | 1.2 | 1.1 | 0 |
| Apollo Server + Prisma | 1600 | 10.3 | 5.1 | 2.03 | 209.4 | 196.9 | 0 |

- Cores, Provisa: CPUs 3,4,19,20 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,19,20 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,19,20 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,19,20 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
