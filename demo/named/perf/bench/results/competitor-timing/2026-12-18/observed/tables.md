Configuration: observed

Hasura v2 Community Edition, otel: NA. Hasura v2 Community Edition has no OpenTelemetry export: it is in the Cloud and Self-Hosted Enterprise editions.

Constellation (Nhost), otel: NA. Constellation has no setting that exports OpenTelemetry.

Constellation (Nhost), query_log: NA. Constellation has no query log setting: it writes one log line a request in every run.

### Warm

| Form | Rows | Product | Mode | Warm p50 | Warm p95 | Warm p99 | Warm n |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 0.7 | 0.8 | 1.0 | 200 |
| zone_trips_1 | 1 | Provisa | uncached | 1.7 | 4.1 | 5.0 | 200 |
| trips_10 | 10 | Provisa | uncached | 1.9 | 4.1 | 6.0 | 200 |
| zone_trips_10 | 10 | Provisa | uncached | 1.1 | 2.8 | 4.5 | 200 |
| trips_100 | 100 | Provisa | uncached | 2.0 | 4.4 | 5.4 | 100 |
| zone_trips_100 | 100 | Provisa | uncached | 2.0 | 3.9 | 5.1 | 100 |
| trips_1000 | 1,000 | Provisa | uncached | 67.8 | 123.6 | 196.5 | 50 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 52.0 | 98.5 | 149.2 | 50 |
| trips_10000 | 10,000 | Provisa | uncached | 32.0 | 48.6 | 49.1 | 20 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 124.8 | 257.8 | 290.4 | 20 |
| trips_100000 | 100,000 | Provisa | uncached | 1,526.6 | 1,775.5 | 1,775.5 | 10 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 423.4 | 460.5 | 460.5 | 10 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.4 | 1.6 | 1.7 | 200 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.5 | 1.9 | 2.2 | 200 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.4 | 1.7 | 2.0 | 200 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.6 | 2.0 | 2.1 | 200 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1.7 | 2.1 | 2.2 | 100 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 2.4 | 2.9 | 3.2 | 100 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 5.4 | 5.7 | 5.9 | 50 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 9.9 | 10.8 | 11.6 | 50 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 41.8 | 42.4 | 42.4 | 20 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 146.4 | 149.4 | 150.9 | 20 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 396.3 | 408.5 | 408.5 | 10 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 545.4 | 569.3 | 569.3 | 10 |
| trips_1 | 1 | PostGraphile v5 | uncached | 1.7 | 2.5 | 2.9 | 200 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1.4 | 1.9 | 3.8 | 200 |
| trips_10 | 10 | PostGraphile v5 | uncached | 1.3 | 1.6 | 4.2 | 200 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1.5 | 1.8 | 4.4 | 200 |
| trips_100 | 100 | PostGraphile v5 | uncached | 2.1 | 3.5 | 4.9 | 100 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 2.5 | 3.8 | 4.3 | 100 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 8.3 | 9.3 | 9.6 | 50 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 11.3 | 11.9 | 13.4 | 50 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 71.3 | 102.7 | 103.1 | 20 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 160.5 | 162.9 | 163.1 | 20 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 741.1 | 777.4 | 777.4 | 10 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 855.9 | 893.6 | 893.6 | 10 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 0.9 | 1.1 | 1.2 | 200 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 0.9 | 1.2 | 1.4 | 200 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 0.9 | 1.1 | 1.3 | 200 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1.0 | 1.2 | 1.4 | 200 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1.1 | 1.4 | 2.1 | 100 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1.7 | 2.1 | 2.2 | 100 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 3.7 | 4.1 | 5.8 | 50 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 7.4 | 8.0 | 8.2 | 50 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 28.1 | 29.5 | 30.6 | 20 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 131.6 | 133.7 | 143.5 | 20 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 274.3 | 284.0 | 284.0 | 10 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 423.6 | 442.1 | 442.1 | 10 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 2.2 | 4.0 | 6.8 | 200 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 2.3 | 4.6 | 5.4 | 200 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 2.2 | 4.8 | 6.1 | 200 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 3.2 | 5.8 | 6.9 | 200 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 12.4 | 14.2 | 14.4 | 100 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 15.0 | 17.4 | 21.3 | 100 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 87.6 | 121.5 | 126.3 | 50 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 98.1 | 130.6 | 136.1 | 50 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 893.3 | 941.9 | 957.1 | 20 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 953.2 | 1,008.3 | 1,023.3 | 20 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 10,282.6 | 11,100.4 | 11,100.4 | 10 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 11,396.0 | 11,997.5 | 11,997.5 | 10 |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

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

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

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

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### First compile, distinct-shape stream

| Product | Shapes | Rows | Startup | p50 | p95 | p99 | Requests/s |
|---|---|---|---|---|---|---|---|
| Provisa | 200 | 10 | 2,996.5 | 58.0 | 155.3 | 341.2 | 16.5 |
| Hasura v2 Community Edition | 200 | 10 | 3.4 | 1.7 | 2.2 | 6.1 | 548.8 |
| PostGraphile v5 | 200 | 10 | 49.6 | 4.7 | 9.3 | 19.8 | 180.2 |
| Constellation (Nhost) | 200 | 10 | 2.7 | 1.4 | 1.7 | 2.2 | 715.8 |
| Apollo Server + Prisma | 200 | 10 | 163.3 | 4.2 | 10.4 | 25.3 | 170.0 |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### Throughput (warm)

| Form | Rows | Product | Mode | Concurrency | Requests/s | p50 | p99 | Errors | Client-limited |
|---|---|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 1 | 1,507.0 | 0.6 | 0.9 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 4 | 2,031.8 | 0.7 | 1.5 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 16 | 5,703.4 | 2.2 | 7.3 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 64 | 6,864.4 | 7.0 | 69.9 | 0 | yes |
| zone_trips_1 | 1 | Provisa | uncached | 1 | 588.2 | 1.7 | 4.6 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 2,586.5 | 1.4 | 4.6 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 5,280.1 | 2.2 | 6.9 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 5,147.2 | 5.0 | 177.3 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 1 | 743.4 | 1.0 | 4.0 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 4 | 2,336.0 | 1.7 | 4.7 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 16 | 5,459.8 | 2.3 | 7.1 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 64 | 2,802.8 | 4.5 | 499.8 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 26.6 | 25.2 | 172.1 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 342.5 | 1.9 | 101.6 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 2,571.1 | 2.0 | 118.9 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 2,452.6 | 3.7 | 437.8 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 1 | 509.1 | 2.0 | 5.0 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 4 | 1,189.5 | 2.4 | 40.0 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 16 | 1,841.6 | 2.4 | 206.4 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 64 | 3,164.8 | 7.8 | 373.4 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 480.4 | 2.0 | 4.5 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 829.9 | 2.0 | 99.4 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 1,422.9 | 3.1 | 204.2 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 221.1 | 327.3 | 901.9 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 1 | 106.8 | 4.1 | 96.2 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 4 | 246.4 | 4.2 | 141.7 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 16 | 330.5 | 7.8 | 350.2 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 64 | 471.0 | 21.5 | 1,247.0 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 16.2 | 54.4 | 131.9 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 262.1 | 8.6 | 113.3 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 412.5 | 15.0 | 252.0 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 429.2 | 50.6 | 841.2 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 1 | 3.9 | 249.0 | 338.4 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 4 | 12.8 | 291.3 | 495.1 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 16 | 57.8 | 52.9 | 1,325.3 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 64 | 61.8 | 346.4 | 4,189.7 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 29.5 | 33.6 | 41.8 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 34.4 | 110.7 | 256.1 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 73.1 | 173.1 | 720.5 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 62.4 | 586.6 | 3,978.1 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 1 | 3.9 | 204.5 | 2,031.1 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 4 | 7.9 | 281.9 | 2,823.2 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 16 | 9.6 | 724.5 | 6,035.9 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 64 | 10.8 | 3,394.4 | 6,743.1 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 2.2 | 440.1 | 514.7 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 6.1 | 660.5 | 850.8 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 8.1 | 1,522.7 | 2,680.7 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 8.8 | 4,798.9 | 9,653.0 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 750.5 | 1.3 | 1.7 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,496.8 | 1.5 | 2.3 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,723.6 | 6.3 | 8.8 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 2,282.4 | 27.4 | 35.5 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 657.9 | 1.5 | 1.9 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,070.9 | 1.9 | 2.9 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 1,878.8 | 8.5 | 10.9 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 1,936.1 | 32.5 | 40.3 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 740.2 | 1.3 | 1.7 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,369.2 | 1.6 | 2.4 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 2,647.8 | 6.6 | 9.1 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 2,129.8 | 29.6 | 37.1 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 617.2 | 1.6 | 2.0 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 1,975.0 | 2.0 | 3.0 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 1,917.0 | 8.5 | 11.0 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,755.8 | 35.7 | 44.4 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 598.1 | 1.6 | 2.0 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,980.6 | 2.0 | 2.8 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,544.6 | 6.8 | 9.2 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,888.6 | 33.3 | 41.1 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 408.6 | 2.4 | 2.9 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,314.2 | 3.0 | 4.3 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,184.2 | 7.0 | 14.2 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,529.8 | 41.2 | 50.2 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 175.4 | 5.6 | 6.7 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 522.5 | 7.7 | 10.2 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 778.9 | 20.3 | 34.6 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 782.5 | 75.3 | 178.8 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 104.1 | 9.6 | 10.5 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 301.9 | 13.2 | 17.8 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 309.5 | 51.8 | 76.8 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 308.8 | 181.5 | 510.5 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 23.8 | 41.9 | 43.5 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 66.0 | 62.1 | 76.7 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 81.6 | 192.4 | 309.2 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 82.0 | 719.3 | 1,654.0 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 6.8 | 147.7 | 158.7 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 16.5 | 242.7 | 297.4 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 17.6 | 1,055.8 | 1,204.8 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 18.8 | 2,774.5 | 7,562.4 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 2.5 | 396.3 | 414.3 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 7.2 | 593.2 | 727.9 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 8.6 | 2,239.7 | 3,158.4 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 7.8 | 7,628.6 | 9,775.8 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.9 | 550.3 | 560.3 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 4.8 | 813.5 | 957.1 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 5.6 | 3,019.5 | 3,551.0 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 3.8 | 6,805.9 | 9,993.1 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 1 | 723.1 | 1.3 | 4.1 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 4 | 1,929.1 | 1.8 | 6.5 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 16 | 3,196.2 | 4.2 | 14.5 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,380.4 | 17.7 | 34.4 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 712.6 | 1.3 | 3.5 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,001.1 | 1.8 | 6.4 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 2,908.6 | 4.4 | 17.0 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,002.5 | 19.0 | 49.6 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 1 | 721.5 | 1.3 | 3.8 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 4 | 2,117.0 | 1.7 | 5.6 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,994.9 | 4.2 | 16.7 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 64 | 3,133.9 | 18.7 | 42.9 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 644.2 | 1.5 | 3.6 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 1,831.6 | 2.0 | 6.4 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,664.5 | 5.1 | 17.5 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 2,753.9 | 21.5 | 53.2 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 1 | 472.1 | 2.0 | 3.8 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,208.2 | 3.0 | 7.2 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,558.1 | 8.9 | 22.7 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,615.4 | 38.2 | 68.5 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 390.1 | 2.5 | 3.6 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,099.5 | 3.4 | 7.5 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,589.2 | 9.4 | 21.6 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,604.6 | 37.8 | 84.4 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 115.9 | 8.3 | 11.3 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 255.9 | 15.0 | 25.9 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 266.5 | 58.8 | 92.5 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 251.6 | 251.8 | 404.8 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 86.5 | 11.4 | 14.4 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 241.9 | 16.1 | 25.3 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 287.4 | 53.5 | 102.9 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 271.1 | 228.4 | 423.5 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 13.9 | 70.3 | 104.0 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 27.0 | 142.1 | 209.5 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 26.9 | 573.4 | 1,788.2 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 26.9 | 1,560.6 | 8,130.0 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 6.2 | 160.2 | 173.5 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 17.0 | 238.4 | 297.3 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 20.4 | 767.0 | 1,312.1 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 25.5 | 2,591.9 | 4,125.9 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.4 | 750.0 | 814.3 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.5 | 1,497.0 | 1,685.7 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.2 | 6,016.9 | 7,916.8 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 2.0 | 8,123.7 | 9,954.1 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.1 | 843.8 | 866.1 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.9 | 1,385.1 | 2,079.8 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.8 | 5,694.3 | 7,893.9 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.1 | 8,475.3 | 8,475.3 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,162.6 | 0.8 | 1.2 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 4,059.9 | 0.9 | 1.5 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 7,602.0 | 2.0 | 5.0 | 0 | yes |
| trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 8,361.5 | 6.9 | 23.0 | 0 | yes |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,174.4 | 0.8 | 1.2 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,826.5 | 1.0 | 1.5 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 7,224.6 | 2.0 | 5.1 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 8,339.0 | 6.9 | 22.5 | 0 | yes |
| trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,176.0 | 0.8 | 1.1 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,978.0 | 1.0 | 1.4 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 7,415.5 | 2.0 | 5.1 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 8,529.6 | 6.8 | 22.0 | 0 | yes |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,112.5 | 0.9 | 1.2 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,479.8 | 1.1 | 1.7 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 6,617.0 | 2.2 | 5.3 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 7,643.1 | 7.3 | 23.9 | 0 | yes |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 854.5 | 1.1 | 1.5 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 2,929.1 | 1.3 | 1.9 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 5,723.2 | 2.6 | 5.6 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 5,886.6 | 10.1 | 25.7 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 589.1 | 1.7 | 2.1 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 1,753.1 | 2.3 | 3.1 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 2,271.1 | 6.8 | 13.8 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 2,258.4 | 28.3 | 38.5 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 270.4 | 3.6 | 4.7 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 726.1 | 5.4 | 7.1 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 788.8 | 20.2 | 33.6 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 788.5 | 80.6 | 106.5 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 132.1 | 7.5 | 8.5 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 308.4 | 12.8 | 15.2 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 310.5 | 51.5 | 73.8 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 310.6 | 203.8 | 254.2 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 34.8 | 28.4 | 32.1 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 78.9 | 50.4 | 57.1 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 79.8 | 200.7 | 240.1 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 79.9 | 851.9 | 945.5 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 7.5 | 131.3 | 144.1 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 17.1 | 228.3 | 268.9 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 18.0 | 1,058.7 | 1,259.2 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 18.2 | 3,228.3 | 5,535.5 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 3.6 | 275.4 | 296.4 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 8.0 | 500.6 | 551.9 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 7.9 | 2,576.5 | 2,852.7 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 7.0 | 7,183.9 | 9,950.7 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 2.4 | 424.8 | 451.9 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 5.0 | 769.0 | 812.0 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 5.0 | 3,174.1 | 3,840.7 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 5.0 | 7,842.3 | 8,187.0 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 575.6 | 1.6 | 4.5 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,428.2 | 2.4 | 8.1 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,427.2 | 5.3 | 19.4 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,652.9 | 23.2 | 44.1 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 426.6 | 2.2 | 4.9 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,129.9 | 3.2 | 7.6 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 1,551.9 | 9.6 | 24.2 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 1,543.0 | 39.8 | 71.5 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 378.4 | 2.2 | 5.8 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 959.8 | 3.4 | 9.8 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,103.8 | 14.0 | 32.0 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 1,097.8 | 55.1 | 114.0 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 272.6 | 3.2 | 7.2 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 716.2 | 4.7 | 11.7 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 842.0 | 19.2 | 38.4 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 841.1 | 73.3 | 118.1 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 77.5 | 12.5 | 20.3 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 169.1 | 22.7 | 40.3 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 190.9 | 78.9 | 152.8 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 194.9 | 291.4 | 632.2 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 65.9 | 14.9 | 26.0 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 148.8 | 26.6 | 45.5 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 152.6 | 102.0 | 186.6 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 169.6 | 382.7 | 500.6 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 10.9 | 90.2 | 129.3 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 21.4 | 183.5 | 266.7 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 21.5 | 670.5 | 1,338.8 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 21.5 | 1,529.4 | 8,575.0 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 10.1 | 96.4 | 132.7 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 19.5 | 198.6 | 269.7 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 20.2 | 767.3 | 1,388.7 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 20.4 | 3,041.2 | 5,483.3 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.1 | 887.4 | 925.3 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.4 | 1,926.0 | 2,345.9 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 2.1 | 3,997.5 | 9,736.4 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.5 | 7,587.7 | 9,852.0 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.0 | 894.7 | 982.9 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.0 | 1,987.5 | 2,582.6 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 2.0 | 7,987.0 | 9,592.5 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.6 | 6,337.1 | 8,144.0 | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### CPU a request (warm)

| Form | Rows | Product | Mode | Concurrency | Requests/s | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 1 | 1,507.0 | 0.79 | 0.16 |
| trips_1 | 1 | Provisa | uncached | 4 | 2,031.8 | 1.00 | 0.20 |
| trips_1 | 1 | Provisa | uncached | 16 | 5,703.4 | 0.71 | 0.22 |
| trips_1 | 1 | Provisa | uncached | 64 | 6,864.4 | 0.62 | 0.22 |
| zone_trips_1 | 1 | Provisa | uncached | 1 | 588.2 | 7.01 | 0.44 |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 2,586.5 | 1.60 | 0.24 |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 5,280.1 | 0.79 | 0.25 |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 5,147.2 | 0.78 | 0.24 |
| trips_10 | 10 | Provisa | uncached | 1 | 743.4 | 5.51 | 0.41 |
| trips_10 | 10 | Provisa | uncached | 4 | 2,336.0 | 1.80 | 0.23 |
| trips_10 | 10 | Provisa | uncached | 16 | 5,459.8 | 0.76 | 0.22 |
| trips_10 | 10 | Provisa | uncached | 64 | 2,802.8 | 1.22 | 0.22 |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 26.6 | 159.60 | 6.40 |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 342.5 | 14.03 | 0.64 |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 2,571.1 | 1.53 | 0.32 |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 2,452.6 | 1.37 | 0.34 |
| trips_100 | 100 | Provisa | uncached | 1 | 509.1 | 8.18 | 0.47 |
| trips_100 | 100 | Provisa | uncached | 4 | 1,189.5 | 3.22 | 0.35 |
| trips_100 | 100 | Provisa | uncached | 16 | 1,841.6 | 2.27 | 0.32 |
| trips_100 | 100 | Provisa | uncached | 64 | 3,164.8 | 1.27 | 0.31 |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 480.4 | 8.56 | 0.95 |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 829.9 | 5.00 | 0.97 |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 1,422.9 | 2.75 | 1.36 |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 221.1 | 6.18 | 1.44 |
| trips_1000 | 1,000 | Provisa | uncached | 1 | 106.8 | 45.70 | 1.15 |
| trips_1000 | 1,000 | Provisa | uncached | 4 | 246.4 | 16.63 | 1.02 |
| trips_1000 | 1,000 | Provisa | uncached | 16 | 330.5 | 12.50 | 1.18 |
| trips_1000 | 1,000 | Provisa | uncached | 64 | 471.0 | 8.98 | 1.33 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 16.2 | 258.75 | 5.85 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 262.1 | 16.17 | 6.27 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 412.5 | 9.88 | 8.55 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 429.2 | 9.68 | 9.27 |
| trips_10000 | 10,000 | Provisa | uncached | 1 | 3.9 | 1,071.87 | 11.72 |
| trips_10000 | 10,000 | Provisa | uncached | 4 | 12.8 | 324.88 | 8.84 |
| trips_10000 | 10,000 | Provisa | uncached | 16 | 57.8 | 72.87 | 8.27 |
| trips_10000 | 10,000 | Provisa | uncached | 64 | 61.8 | 71.54 | 8.12 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 29.5 | 152.22 | 26.31 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 34.4 | 126.12 | 34.95 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 73.1 | 61.23 | 59.68 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 62.4 | 69.59 | 65.55 |
| trips_100000 | 100,000 | Provisa | uncached | 1 | 3.9 | 1,268.64 | 64.81 |
| trips_100000 | 100,000 | Provisa | uncached | 4 | 7.9 | 580.09 | 68.59 |
| trips_100000 | 100,000 | Provisa | uncached | 16 | 9.6 | 629.72 | 92.49 |
| trips_100000 | 100,000 | Provisa | uncached | 64 | 10.8 | 664.53 | 119.13 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 2.2 | 1,845.52 | 321.06 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 6.1 | 658.73 | 465.84 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 8.1 | 494.51 | 474.79 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 8.8 | 454.45 | 440.72 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 750.5 | 0.71 | 0.09 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,496.8 | 0.79 | 0.08 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,723.6 | 0.97 | 0.10 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 2,282.4 | 1.08 | 0.09 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 657.9 | 0.87 | 0.13 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,070.9 | 0.99 | 0.12 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 1,878.8 | 1.24 | 0.14 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 1,936.1 | 1.34 | 0.15 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 740.2 | 0.73 | 0.12 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,369.2 | 0.83 | 0.11 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 2,647.8 | 1.02 | 0.13 |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 2,129.8 | 1.15 | 0.13 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 617.2 | 0.89 | 0.21 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 1,975.0 | 1.00 | 0.21 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 1,917.0 | 1.25 | 0.24 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,755.8 | 1.40 | 0.28 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 598.1 | 0.79 | 0.36 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,980.6 | 0.88 | 0.37 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,544.6 | 1.09 | 0.44 |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,888.6 | 1.27 | 0.45 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 408.6 | 1.00 | 0.92 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,314.2 | 1.09 | 1.16 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,184.2 | 1.31 | 1.70 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,529.8 | 1.53 | 1.50 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 175.4 | 2.31 | 2.64 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 522.5 | 2.60 | 3.92 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 778.9 | 2.92 | 5.04 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 782.5 | 3.81 | 5.10 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 104.1 | 2.51 | 6.48 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 301.9 | 2.44 | 9.89 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 309.5 | 2.82 | 12.89 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 308.8 | 3.59 | 12.96 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 23.8 | 15.68 | 24.33 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 66.0 | 18.22 | 38.64 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 81.6 | 20.24 | 48.64 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 82.0 | 22.29 | 48.88 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 6.8 | 14.79 | 132.34 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 16.5 | 16.27 | 225.77 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 17.6 | 17.41 | 231.09 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 18.8 | 18.49 | 230.82 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 2.5 | 147.86 | 244.55 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 7.2 | 177.92 | 394.61 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 8.6 | 197.18 | 486.67 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 7.8 | 210.45 | 493.05 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.9 | 127.04 | 414.45 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 4.8 | 156.98 | 668.50 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 5.6 | 173.15 | 753.93 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 3.8 | 193.24 | 763.98 |
| trips_1 | 1 | PostGraphile v5 | uncached | 1 | 723.1 | 1.42 | 0.08 |
| trips_1 | 1 | PostGraphile v5 | uncached | 4 | 1,929.1 | 1.78 | 0.08 |
| trips_1 | 1 | PostGraphile v5 | uncached | 16 | 3,196.2 | 1.24 | 0.08 |
| trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,380.4 | 1.19 | 0.09 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 712.6 | 1.20 | 0.11 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 2,001.1 | 1.54 | 0.10 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 2,908.6 | 1.38 | 0.11 |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 3,002.5 | 1.34 | 0.13 |
| trips_10 | 10 | PostGraphile v5 | uncached | 1 | 721.5 | 1.15 | 0.09 |
| trips_10 | 10 | PostGraphile v5 | uncached | 4 | 2,117.0 | 1.41 | 0.08 |
| trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,994.9 | 1.34 | 0.09 |
| trips_10 | 10 | PostGraphile v5 | uncached | 64 | 3,133.9 | 1.28 | 0.10 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 644.2 | 1.22 | 0.17 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 1,831.6 | 1.61 | 0.18 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 2,664.5 | 1.50 | 0.20 |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 2,753.9 | 1.46 | 0.21 |
| trips_100 | 100 | PostGraphile v5 | uncached | 1 | 472.1 | 1.91 | 0.21 |
| trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,208.2 | 2.64 | 0.20 |
| trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,558.1 | 2.58 | 0.21 |
| trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,615.4 | 2.51 | 0.21 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 390.1 | 1.80 | 0.70 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 1,099.5 | 2.46 | 0.85 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 1,589.2 | 2.53 | 1.00 |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 1,604.6 | 2.49 | 1.10 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 115.9 | 9.44 | 1.13 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 255.9 | 14.85 | 1.19 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 266.5 | 15.01 | 1.24 |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 251.6 | 15.91 | 1.46 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 86.5 | 7.59 | 4.58 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 241.9 | 11.03 | 5.68 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 287.4 | 12.60 | 8.05 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 271.1 | 14.73 | 8.17 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 13.9 | 92.35 | 9.57 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 27.0 | 146.33 | 9.67 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 26.9 | 148.82 | 11.97 |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 26.9 | 148.40 | 13.71 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 6.2 | 87.31 | 101.84 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 17.0 | 116.80 | 141.33 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 20.4 | 117.75 | 162.34 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 25.5 | 117.02 | 171.26 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.4 | 996.29 | 92.58 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.5 | 1,527.89 | 97.76 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.2 | 1,452.36 | 133.42 |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 2.0 | 1,446.54 | 112.01 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.1 | 898.12 | 210.08 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 2.9 | 1,293.62 | 228.97 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 2.8 | 1,299.57 | 341.98 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.1 | 1,295.79 | 335.07 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,162.6 | 0.40 | 0.10 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 4,059.9 | 0.33 | 0.11 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 7,602.0 | 0.28 | 0.12 |
| trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 8,361.5 | 0.27 | 0.13 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,174.4 | 0.36 | 0.12 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,826.5 | 0.36 | 0.15 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 7,224.6 | 0.31 | 0.17 |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 8,339.0 | 0.30 | 0.17 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,176.0 | 0.37 | 0.12 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,978.0 | 0.33 | 0.14 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 7,415.5 | 0.29 | 0.16 |
| trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 8,529.6 | 0.28 | 0.17 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,112.5 | 0.36 | 0.20 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,479.8 | 0.37 | 0.26 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 6,617.0 | 0.33 | 0.32 |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 7,643.1 | 0.32 | 0.33 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 854.5 | 0.46 | 0.36 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 2,929.1 | 0.42 | 0.44 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 5,723.2 | 0.38 | 0.56 |
| trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 5,886.6 | 0.38 | 0.57 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 589.1 | 0.49 | 0.88 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 1,753.1 | 0.47 | 1.34 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 2,271.1 | 0.45 | 1.71 |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 2,258.4 | 0.47 | 1.77 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 270.4 | 0.93 | 2.62 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 726.1 | 0.97 | 4.26 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 788.8 | 0.99 | 5.03 |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 788.5 | 1.01 | 5.08 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 132.1 | 1.04 | 6.29 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 308.4 | 1.05 | 11.54 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 310.5 | 1.07 | 12.86 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 310.6 | 1.10 | 12.87 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 34.8 | 5.31 | 25.05 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 78.9 | 5.67 | 46.38 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 79.8 | 5.17 | 50.22 |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 79.9 | 4.85 | 50.29 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 7.5 | 4.32 | 128.86 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 17.1 | 4.49 | 227.70 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 18.0 | 4.53 | 224.24 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 18.2 | 5.00 | 224.86 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 3.6 | 28.59 | 252.85 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 8.0 | 34.23 | 476.88 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 7.9 | 34.55 | 505.00 |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 7.0 | 36.88 | 506.29 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 2.4 | 28.50 | 404.26 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 5.0 | 32.37 | 740.86 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 5.0 | 33.22 | 746.20 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 5.0 | 34.80 | 756.32 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 575.6 | 2.04 | 0.16 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,428.2 | 2.46 | 0.17 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 2,427.2 | 1.70 | 0.19 |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 2,652.9 | 1.52 | 0.20 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 426.6 | 2.13 | 0.34 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,129.9 | 2.83 | 0.38 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 1,551.9 | 2.59 | 0.43 |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 1,543.0 | 2.61 | 0.50 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 378.4 | 2.72 | 0.22 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 959.8 | 3.61 | 0.21 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 1,103.8 | 3.62 | 0.23 |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 1,097.8 | 3.63 | 0.23 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 272.6 | 3.69 | 0.45 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 716.2 | 4.76 | 0.47 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 842.0 | 4.74 | 0.54 |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 841.1 | 4.81 | 0.58 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 77.5 | 16.85 | 0.59 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 169.1 | 23.40 | 0.46 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 190.9 | 21.08 | 0.45 |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 194.9 | 20.60 | 0.48 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 65.9 | 19.02 | 1.40 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 148.8 | 26.04 | 1.30 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 152.6 | 26.29 | 1.50 |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 169.6 | 23.85 | 1.45 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 10.9 | 137.93 | 3.68 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 21.4 | 188.53 | 2.08 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 21.5 | 186.76 | 2.39 |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 21.5 | 186.00 | 2.75 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 10.1 | 135.37 | 6.75 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 19.5 | 204.54 | 5.71 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 20.2 | 198.56 | 7.19 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 20.4 | 193.84 | 7.60 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.1 | 1,444.64 | 24.52 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.4 | 1,925.66 | 16.38 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 2.1 | 1,851.18 | 21.81 |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.5 | 1,855.13 | 18.82 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.0 | 1,387.47 | 38.56 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 2.0 | 2,056.25 | 35.76 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 2.0 | 1,949.51 | 42.93 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.6 | 1,899.37 | 49.38 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | 17,523.40 | 213.67 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | 22,932.25 | 211.32 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | 21,830.14 | 226.60 |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | 21,946.57 | 184.93 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | 19,216.73 | 472.12 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | 23,960.98 | 454.04 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | 22,501.72 | 402.81 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | 23,313.23 | 354.46 |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### Mixed workload by shape and rows (internal: not for publication)

| Product | Shape | Rows | n | Mixed p50 | Mixed p99 | Alone p50 | Alone p99 | CPU/request alone |
|---|---|---|---|---|---|---|---|---|
| Provisa | filter | 1 | 218 | 0.8 | 12.5 | 0.8 | 14.4 | 2.5 |
| Provisa | filter | 10 | 132 | 0.9 | 12.7 | 0.9 | 43.3 | 2.6 |
| Provisa | filter | 100 | 79 | 1.9 | 231.1 | 2.2 | 15.0 | 4.6 |
| Provisa | filter | 1,000 | 48 | 8.3 | 27.2 | 9.4 | 32.8 | 4.6 |
| Provisa | filter | 10,000 | 55 | 36.9 | 324.4 | 43.7 | 127.7 | 18.9 |
| Provisa | flat | 1 | 234 | 0.8 | 12.7 | 0.7 | 18.6 | 2.6 |
| Provisa | flat | 10 | 117 | 0.8 | 8.2 | 0.8 | 16.6 | 2.9 |
| Provisa | flat | 100 | 75 | 1.0 | 60.4 | 1.2 | 18.3 | 3.2 |
| Provisa | flat | 1,000 | 52 | 2.8 | 35.1 | 3.5 | 18.0 | 4.4 |
| Provisa | flat | 10,000 | 49 | 15.6 | 141.9 | 19.5 | 85.2 | 20.7 |
| Provisa | join | 1 | 243 | 0.8 | 15.1 | 0.9 | 19.0 | 2.7 |
| Provisa | join | 10 | 101 | 0.9 | 142.5 | 0.8 | 3.9 | 5.3 |
| Provisa | join | 100 | 73 | 2.0 | 200.7 | 1.6 | 4.7 | 3.2 |
| Provisa | join | 1,000 | 72 | 8.5 | 151.5 | 9.2 | 93.7 | 5.6 |
| Provisa | join | 10,000 | 52 | 49.8 | 327.8 | 49.7 | 253.5 | 11.4 |
| Hasura v2 Community Edition | filter | 1 | 218 | 1.7 | 4.6 | 1.7 | 20.7 | 1.0 |
| Hasura v2 Community Edition | filter | 10 | 132 | 2.1 | 3.8 | 2.0 | 5.2 | 1.3 |
| Hasura v2 Community Edition | filter | 100 | 79 | 3.4 | 25.5 | 3.7 | 7.6 | 1.1 |
| Hasura v2 Community Edition | filter | 1,000 | 48 | 14.8 | 16.9 | 12.2 | 19.8 | 3.0 |
| Hasura v2 Community Edition | filter | 10,000 | 55 | 88.4 | 116.2 | 84.3 | 110.9 | 16.2 |
| Hasura v2 Community Edition | flat | 1 | 234 | 1.6 | 3.2 | 1.5 | 19.9 | 0.9 |
| Hasura v2 Community Edition | flat | 10 | 117 | 1.7 | 2.7 | 1.7 | 5.3 | 0.8 |
| Hasura v2 Community Edition | flat | 100 | 75 | 2.3 | 3.4 | 2.1 | 5.5 | 1.2 |
| Hasura v2 Community Edition | flat | 1,000 | 52 | 7.8 | 9.5 | 8.0 | 12.4 | 3.7 |
| Hasura v2 Community Edition | flat | 10,000 | 49 | 61.3 | 83.1 | 61.0 | 85.1 | 17.7 |
| Hasura v2 Community Edition | join | 1 | 243 | 1.9 | 5.4 | 1.8 | 18.4 | 1.2 |
| Hasura v2 Community Edition | join | 10 | 101 | 2.2 | 3.5 | 2.1 | 5.2 | 1.3 |
| Hasura v2 Community Edition | join | 100 | 73 | 3.4 | 20.5 | 3.2 | 7.2 | 1.2 |
| Hasura v2 Community Edition | join | 1,000 | 72 | 14.5 | 17.7 | 12.6 | 20.6 | 3.2 |
| Hasura v2 Community Edition | join | 10,000 | 52 | 218.1 | 255.7 | 251.7 | 282.7 | 18.0 |
| PostGraphile v5 | filter | 1 | 218 | 2.7 | 19.3 | 2.5 | 19.5 | 3.8 |
| PostGraphile v5 | filter | 10 | 132 | 2.8 | 17.0 | 3.4 | 14.1 | 3.8 |
| PostGraphile v5 | filter | 100 | 79 | 4.8 | 38.9 | 5.2 | 15.2 | 0.4 |
| PostGraphile v5 | filter | 1,000 | 48 | 18.3 | 59.3 | 22.5 | 96.3 | 17.4 |
| PostGraphile v5 | filter | 10,000 | 55 | 141.2 | 361.2 | 164.9 | 283.6 | 161.6 |
| PostGraphile v5 | flat | 1 | 234 | 2.3 | 16.9 | 2.8 | 23.0 | 2.0 |
| PostGraphile v5 | flat | 10 | 117 | 2.7 | 14.8 | 2.7 | 7.2 | 4.0 |
| PostGraphile v5 | flat | 100 | 75 | 3.6 | 18.2 | 5.3 | 19.8 | 3.8 |
| PostGraphile v5 | flat | 1,000 | 52 | 14.7 | 64.9 | 20.0 | 90.0 | 18.2 |
| PostGraphile v5 | flat | 10,000 | 49 | 129.8 | 176.1 | 151.3 | 235.3 | 154.5 |
| PostGraphile v5 | join | 1 | 243 | 2.9 | 22.6 | 3.5 | 23.9 | 3.0 |
| PostGraphile v5 | join | 10 | 101 | 3.1 | 21.0 | 3.1 | 7.4 | 5.3 |
| PostGraphile v5 | join | 100 | 73 | 4.7 | 72.3 | 6.8 | 19.4 | 2.3 |
| PostGraphile v5 | join | 1,000 | 72 | 20.2 | 49.3 | 20.1 | 72.8 | 12.7 |
| PostGraphile v5 | join | 10,000 | 52 | 231.9 | 299.4 | 232.0 | 343.4 | 124.9 |
| Constellation (Nhost) | filter | 1 | 218 | 1.0 | 2.8 | 1.0 | 18.8 | 0.4 |
| Constellation (Nhost) | filter | 10 | 132 | 1.4 | 2.9 | 1.2 | 22.6 | 0.4 |
| Constellation (Nhost) | filter | 100 | 79 | 2.8 | 14.3 | 2.6 | 6.1 | 0.6 |
| Constellation (Nhost) | filter | 1,000 | 48 | 12.6 | 17.7 | 12.1 | 17.0 | 1.3 |
| Constellation (Nhost) | filter | 10,000 | 55 | 78.9 | 85.9 | 81.6 | 122.5 | 6.3 |
| Constellation (Nhost) | flat | 1 | 234 | 1.0 | 2.2 | 1.0 | 19.9 | 0.4 |
| Constellation (Nhost) | flat | 10 | 117 | 1.0 | 1.9 | 1.0 | 4.5 | 0.4 |
| Constellation (Nhost) | flat | 100 | 75 | 1.5 | 16.4 | 1.5 | 4.8 | 0.6 |
| Constellation (Nhost) | flat | 1,000 | 52 | 5.8 | 21.7 | 6.4 | 11.4 | 1.4 |
| Constellation (Nhost) | flat | 10,000 | 49 | 49.2 | 55.6 | 52.7 | 65.4 | 5.9 |
| Constellation (Nhost) | join | 1 | 243 | 1.1 | 2.9 | 1.0 | 17.6 | 0.4 |
| Constellation (Nhost) | join | 10 | 101 | 1.3 | 2.6 | 1.2 | 4.1 | 0.5 |
| Constellation (Nhost) | join | 100 | 73 | 2.7 | 15.4 | 2.8 | 6.2 | 0.7 |
| Constellation (Nhost) | join | 1,000 | 72 | 12.8 | 15.5 | 12.3 | 19.5 | 1.5 |
| Constellation (Nhost) | join | 10,000 | 52 | 221.9 | 267.6 | 227.8 | 265.8 | 6.2 |
| Apollo Server + Prisma | filter | 1 | 218 | 5.9 | 62.8 | 2.5 | 18.3 | 2.6 |
| Apollo Server + Prisma | filter | 10 | 132 | 7.4 | 28.8 | 5.1 | 22.4 | 8.7 |
| Apollo Server + Prisma | filter | 100 | 79 | 26.6 | 390.6 | 27.9 | 99.5 | 32.3 |
| Apollo Server + Prisma | filter | 1,000 | 48 | 169.8 | 291.0 | 171.0 | 256.7 | 172.1 |
| Apollo Server + Prisma | filter | 10,000 | 55 | 1,679.6 | 2,303.5 | 1,658.1 | 2,096.9 | 1,693.7 |
| Apollo Server + Prisma | flat | 1 | 234 | 5.5 | 25.7 | 2.7 | 18.7 | 1.8 |
| Apollo Server + Prisma | flat | 10 | 117 | 7.0 | 37.0 | 4.4 | 12.5 | 6.3 |
| Apollo Server + Prisma | flat | 100 | 75 | 24.8 | 151.0 | 23.6 | 90.4 | 29.0 |
| Apollo Server + Prisma | flat | 1,000 | 52 | 168.1 | 199.5 | 171.9 | 254.5 | 173.2 |
| Apollo Server + Prisma | flat | 10,000 | 49 | 1,673.8 | 1,901.4 | 1,660.1 | 1,939.5 | 1,679.4 |
| Apollo Server + Prisma | join | 1 | 243 | 9.3 | 63.7 | 5.0 | 20.6 | 4.3 |
| Apollo Server + Prisma | join | 10 | 101 | 11.4 | 42.6 | 7.7 | 16.8 | 7.7 |
| Apollo Server + Prisma | join | 100 | 73 | 28.3 | 247.8 | 27.7 | 75.6 | 27.1 |
| Apollo Server + Prisma | join | 1,000 | 72 | 184.7 | 523.1 | 185.1 | 254.1 | 188.7 |
| Apollo Server + Prisma | join | 10,000 | 52 | 1,726.7 | 2,217.5 | 1,814.3 | 2,246.3 | 1,802.7 |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up

### Mixed workload interference (internal: not for publication)

| Product | Requests | Small p50 mixed | Small p50 alone | Interference ratio | CPU/request mixed | CPU/request expected | Errors |
|---|---|---|---|---|---|---|---|
| Provisa | 1600 | 0.9 | 0.9 | 0.99 | 5.3 | 4.6 | 0 |
| Hasura v2 Community Edition | 1600 | 1.9 | 1.9 | 1.04 | 2.6 | 2.9 | 0 |
| PostGraphile v5 | 1600 | 3.0 | 3.4 | 0.89 | 18.0 | 18.5 | 0 |
| Constellation (Nhost) | 1600 | 1.2 | 1.1 | 1.07 | 1.2 | 1.1 | 0 |
| Apollo Server + Prisma | 1600 | 9.3 | 4.7 | 1.97 | 199.0 | 194.6 | 0 |

- Cores, Provisa: CPUs 3,4,11,12 (4); configured: PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all; 4 busy processes in the warm-up
- Cores, Hasura v2 Community Edition: CPUs 3,4,11,12 (4); automatic: GHC RTS -N, built in (-N -I0 -T -kc8K --disable-delayed-os-memory-return); 4 capabilities, read back (+RTS -s); pool_settings.max_connections 40; 4 busy cpus in the warm-up
- Cores, PostGraphile v5: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
- Cores, Constellation (Nhost): CPUs 3,4,11,12 (4); automatic: its runtime's own threads; no setting; pool_max_conns 40; 4 busy cpus in the warm-up
- Cores, Apollo Server + Prisma: CPUs 3,4,11,12 (4); configured: PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; pool 10 each, 40 in all; 5 busy processes in the warm-up
