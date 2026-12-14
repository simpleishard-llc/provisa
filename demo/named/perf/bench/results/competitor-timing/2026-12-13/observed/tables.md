Configuration: observed

Hasura v2 Community Edition, otel: NA. Hasura v2 Community Edition has no OpenTelemetry export: it is in the Cloud and Self-Hosted Enterprise editions.

Constellation (Nhost), otel: NA. Constellation has no setting that exports OpenTelemetry.

Constellation (Nhost), query_log: NA. Constellation has no query log setting: it writes one log line a request in every run.

### Warm

| Form | Rows | Product | Mode | Warm p50 | Warm p95 | Warm p99 | Warm n |
|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 0.8 | 1.0 | 1.1 | 200 |
| trips_1 | 1 | Provisa | cached | 35.4 | 186.2 | 238.5 | 200 |
| zone_trips_1 | 1 | Provisa | uncached | 8.2 | 12.4 | 21.0 | 200 |
| zone_trips_1 | 1 | Provisa | cached | 5.9 | 9.9 | 10.8 | 200 |
| trips_10 | 10 | Provisa | uncached | 0.7 | 1.0 | 1.1 | 200 |
| trips_10 | 10 | Provisa | cached | 23.6 | 142.1 | 234.2 | 200 |
| zone_trips_10 | 10 | Provisa | uncached | 7.6 | 12.3 | 14.0 | 200 |
| zone_trips_10 | 10 | Provisa | cached | 5.6 | 10.2 | 19.9 | 200 |
| trips_100 | 100 | Provisa | uncached | 1.0 | 1.2 | 2.5 | 100 |
| trips_100 | 100 | Provisa | cached | 51.0 | 197.9 | 259.2 | 100 |
| zone_trips_100 | 100 | Provisa | uncached | 9.4 | 13.2 | 22.2 | 100 |
| zone_trips_100 | 100 | Provisa | cached | 5.4 | 9.8 | 13.1 | 100 |
| trips_1000 | 1,000 | Provisa | uncached | 2.2 | 2.5 | 2.8 | 50 |
| trips_1000 | 1,000 | Provisa | cached | 5.5 | 10.9 | 13.5 | 50 |
| zone_trips_1000 | 1,000 | Provisa | uncached | 18.9 | 21.5 | 32.1 | 50 |
| zone_trips_1000 | 1,000 | Provisa | cached | 5.9 | 9.2 | 10.3 | 50 |
| trips_10000 | 10,000 | Provisa | uncached | 21.0 | 22.3 | 23.6 | 20 |
| trips_10000 | 10,000 | Provisa | cached | 6.0 | 8.5 | 9.4 | 20 |
| zone_trips_10000 | 10,000 | Provisa | uncached | 180.7 | 184.9 | 192.7 | 20 |
| zone_trips_10000 | 10,000 | Provisa | cached | 6.7 | 9.1 | 10.5 | 20 |
| trips_100000 | 100,000 | Provisa | uncached | 575.7 | 622.2 | 622.2 | 10 |
| trips_100000 | 100,000 | Provisa | cached | 21.0 | 22.5 | 22.5 | 10 |
| zone_trips_100000 | 100,000 | Provisa | uncached | 848.2 | 890.4 | 890.4 | 10 |
| zone_trips_100000 | 100,000 | Provisa | cached | 18.5 | 19.2 | 19.2 | 10 |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.3 | 1.6 | 1.6 | 200 |
| trips_1 | 1 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1.5 | 1.9 | 2.1 | 200 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.4 | 1.8 | 1.9 | 200 |
| trips_10 | 10 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1.7 | 2.1 | 2.3 | 200 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1.7 | 2.0 | 2.4 | 100 |
| trips_100 | 100 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 2.6 | 3.0 | 3.2 | 100 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 6.0 | 6.5 | 6.7 | 50 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 10.0 | 10.4 | 10.8 | 50 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 42.3 | 43.3 | 43.9 | 20 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 148.2 | 149.1 | 149.8 | 20 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 404.8 | 413.6 | 413.6 | 10 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 549.5 | 570.8 | 570.8 | 10 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | cached | NA | NA | NA | - |
| trips_1 | 1 | PostGraphile v5 | uncached | 1.9 | 2.9 | 3.4 | 200 |
| trips_1 | 1 | PostGraphile v5 | cached | NA | NA | NA | - |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1.4 | 1.9 | 4.1 | 200 |
| zone_trips_1 | 1 | PostGraphile v5 | cached | NA | NA | NA | - |
| trips_10 | 10 | PostGraphile v5 | uncached | 1.4 | 1.6 | 3.8 | 200 |
| trips_10 | 10 | PostGraphile v5 | cached | NA | NA | NA | - |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1.5 | 1.8 | 3.9 | 200 |
| zone_trips_10 | 10 | PostGraphile v5 | cached | NA | NA | NA | - |
| trips_100 | 100 | PostGraphile v5 | uncached | 2.0 | 3.4 | 4.9 | 100 |
| trips_100 | 100 | PostGraphile v5 | cached | NA | NA | NA | - |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 2.4 | 3.8 | 4.6 | 100 |
| zone_trips_100 | 100 | PostGraphile v5 | cached | NA | NA | NA | - |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 8.3 | 10.7 | 11.0 | 50 |
| trips_1000 | 1,000 | PostGraphile v5 | cached | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 12.0 | 13.0 | 13.2 | 50 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | cached | NA | NA | NA | - |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 72.1 | 76.4 | 109.7 | 20 |
| trips_10000 | 10,000 | PostGraphile v5 | cached | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 165.6 | 168.7 | 168.9 | 20 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | cached | NA | NA | NA | - |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 738.8 | 788.5 | 788.5 | 10 |
| trips_100000 | 100,000 | PostGraphile v5 | cached | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 849.8 | 895.7 | 895.7 | 10 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | cached | NA | NA | NA | - |
| trips_1 | 1 | Constellation (Nhost) | uncached | 1.0 | 1.2 | 1.3 | 200 |
| trips_1 | 1 | Constellation (Nhost) | cached | NA | NA | NA | - |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1.1 | 1.3 | 1.6 | 200 |
| zone_trips_1 | 1 | Constellation (Nhost) | cached | NA | NA | NA | - |
| trips_10 | 10 | Constellation (Nhost) | uncached | 1.0 | 1.3 | 1.5 | 200 |
| trips_10 | 10 | Constellation (Nhost) | cached | NA | NA | NA | - |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1.1 | 1.4 | 1.7 | 200 |
| zone_trips_10 | 10 | Constellation (Nhost) | cached | NA | NA | NA | - |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1.3 | 1.5 | 2.3 | 100 |
| trips_100 | 100 | Constellation (Nhost) | cached | NA | NA | NA | - |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1.8 | 2.2 | 2.8 | 100 |
| zone_trips_100 | 100 | Constellation (Nhost) | cached | NA | NA | NA | - |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 3.9 | 4.3 | 4.5 | 50 |
| trips_1000 | 1,000 | Constellation (Nhost) | cached | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 7.7 | 8.1 | 8.2 | 50 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | cached | NA | NA | NA | - |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 29.1 | 30.7 | 30.7 | 20 |
| trips_10000 | 10,000 | Constellation (Nhost) | cached | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 132.9 | 134.9 | 135.6 | 20 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | cached | NA | NA | NA | - |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 275.2 | 284.5 | 284.5 | 10 |
| trips_100000 | 100,000 | Constellation (Nhost) | cached | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 425.8 | 433.9 | 433.9 | 10 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | cached | NA | NA | NA | - |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 2.1 | 3.2 | 6.1 | 200 |
| trips_1 | 1 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1.9 | 3.0 | 4.0 | 200 |
| zone_trips_1 | 1 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 2.1 | 3.8 | 4.1 | 200 |
| trips_10 | 10 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 2.9 | 4.7 | 5.7 | 200 |
| zone_trips_10 | 10 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 11.5 | 13.2 | 14.3 | 100 |
| trips_100 | 100 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 14.6 | 16.1 | 17.6 | 100 |
| zone_trips_100 | 100 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 80.9 | 115.9 | 116.3 | 50 |
| trips_1000 | 1,000 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 109.7 | 120.6 | 126.8 | 50 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 816.6 | 867.1 | 870.0 | 20 |
| trips_10000 | 10,000 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 2,505.2 | 2,525.8 | 2,526.7 | 20 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 9,389.1 | 10,708.6 | 10,708.6 | 10 |
| trips_100000 | 100,000 | Apollo Server + Prisma | cached | NA | NA | NA | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 12,330.1 | 12,785.8 | 12,785.8 | 10 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | cached | NA | NA | NA | - |

### Startup (first request after a restart)

| Form | Rows | Product | Startup p50 | Startup p95 | Startup max | Startup n |
|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | 2,412.9 | 2,879.8 | 2,879.8 | 3 |
| zone_trips_1 | 1 | Provisa | 2,669.1 | 2,935.1 | 2,935.1 | 3 |
| trips_10 | 10 | Provisa | 2,507.4 | 2,812.6 | 2,812.6 | 3 |
| zone_trips_10 | 10 | Provisa | 2,459.1 | 2,874.4 | 2,874.4 | 3 |
| trips_100 | 100 | Provisa | 2,338.6 | 2,417.8 | 2,417.8 | 3 |
| zone_trips_100 | 100 | Provisa | 3,080.9 | 3,108.0 | 3,108.0 | 3 |
| trips_1000 | 1,000 | Provisa | 2,697.3 | 2,724.2 | 2,724.2 | 3 |
| zone_trips_1000 | 1,000 | Provisa | 707.3 | 2,964.3 | 2,964.3 | 3 |
| trips_10000 | 10,000 | Provisa | 1,939.9 | 2,292.6 | 2,292.6 | 3 |
| zone_trips_10000 | 10,000 | Provisa | 2,734.7 | 3,036.8 | 3,036.8 | 3 |
| trips_100000 | 100,000 | Provisa | 2,321.7 | 2,952.2 | 2,952.2 | 3 |
| zone_trips_100000 | 100,000 | Provisa | 2,834.0 | 2,854.7 | 2,854.7 | 3 |
| trips_1 | 1 | Hasura v2 Community Edition | 3.5 | 3.5 | 3.5 | 3 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | 3.6 | 3.6 | 3.6 | 3 |
| trips_10 | 10 | Hasura v2 Community Edition | 3.6 | 13.4 | 13.4 | 3 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | 3.4 | 3.4 | 3.4 | 3 |
| trips_100 | 100 | Hasura v2 Community Edition | 3.4 | 3.5 | 3.5 | 3 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | 3.4 | 3.9 | 3.9 | 3 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | 3.6 | 14.8 | 14.8 | 3 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | 3.4 | 3.6 | 3.6 | 3 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | 3.4 | 3.4 | 3.4 | 3 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | 3.3 | 3.5 | 3.5 | 3 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | 3.3 | 3.4 | 3.4 | 3 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | 3.4 | 11.7 | 11.7 | 3 |
| trips_1 | 1 | PostGraphile v5 | 30.1 | 33.0 | 33.0 | 3 |
| zone_trips_1 | 1 | PostGraphile v5 | 30.3 | 31.4 | 31.4 | 3 |
| trips_10 | 10 | PostGraphile v5 | 30.2 | 39.8 | 39.8 | 3 |
| zone_trips_10 | 10 | PostGraphile v5 | 29.9 | 30.4 | 30.4 | 3 |
| trips_100 | 100 | PostGraphile v5 | 30.2 | 30.8 | 30.8 | 3 |
| zone_trips_100 | 100 | PostGraphile v5 | 30.2 | 30.4 | 30.4 | 3 |
| trips_1000 | 1,000 | PostGraphile v5 | 31.6 | 40.6 | 40.6 | 3 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | 31.0 | 33.3 | 33.3 | 3 |
| trips_10000 | 10,000 | PostGraphile v5 | 31.0 | 33.1 | 33.1 | 3 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | 30.3 | 30.4 | 30.4 | 3 |
| trips_100000 | 100,000 | PostGraphile v5 | 30.4 | 30.8 | 30.8 | 3 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | 30.2 | 38.5 | 38.5 | 3 |
| trips_1 | 1 | Constellation (Nhost) | 2.9 | 3.0 | 3.0 | 3 |
| zone_trips_1 | 1 | Constellation (Nhost) | 2.8 | 3.0 | 3.0 | 3 |
| trips_10 | 10 | Constellation (Nhost) | 2.9 | 3.0 | 3.0 | 3 |
| zone_trips_10 | 10 | Constellation (Nhost) | 2.9 | 2.9 | 2.9 | 3 |
| trips_100 | 100 | Constellation (Nhost) | 2.8 | 2.9 | 2.9 | 3 |
| zone_trips_100 | 100 | Constellation (Nhost) | 2.7 | 2.9 | 2.9 | 3 |
| trips_1000 | 1,000 | Constellation (Nhost) | 2.8 | 2.8 | 2.8 | 3 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | 3.0 | 3.0 | 3.0 | 3 |
| trips_10000 | 10,000 | Constellation (Nhost) | 3.1 | 4.0 | 4.0 | 3 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | 3.0 | 3.0 | 3.0 | 3 |
| trips_100000 | 100,000 | Constellation (Nhost) | 3.0 | 3.4 | 3.4 | 3 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | 2.8 | 3.1 | 3.1 | 3 |
| trips_1 | 1 | Apollo Server + Prisma | 136.6 | 145.3 | 145.3 | 3 |
| zone_trips_1 | 1 | Apollo Server + Prisma | 143.6 | 146.3 | 146.3 | 3 |
| trips_10 | 10 | Apollo Server + Prisma | 146.9 | 153.0 | 153.0 | 3 |
| zone_trips_10 | 10 | Apollo Server + Prisma | 145.0 | 145.5 | 145.5 | 3 |
| trips_100 | 100 | Apollo Server + Prisma | 135.2 | 136.8 | 136.8 | 3 |
| zone_trips_100 | 100 | Apollo Server + Prisma | 144.0 | 145.2 | 145.2 | 3 |
| trips_1000 | 1,000 | Apollo Server + Prisma | 147.2 | 150.4 | 150.4 | 3 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | 136.0 | 146.9 | 146.9 | 3 |
| trips_10000 | 10,000 | Apollo Server + Prisma | 146.4 | 148.1 | 148.1 | 3 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | 146.8 | 147.2 | 147.2 | 3 |
| trips_100000 | 100,000 | Apollo Server + Prisma | 137.3 | 147.7 | 147.7 | 3 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | 143.7 | 147.0 | 147.0 | 3 |

### First compile after startup

| Form | Rows | Product | First compile p50 | First compile p95 | First compile max | First compile n |
|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | 192.7 | 216.6 | 216.6 | 3 |
| zone_trips_1 | 1 | Provisa | 1,033.2 | 1,320.2 | 1,320.2 | 3 |
| trips_10 | 10 | Provisa | 219.1 | 226.8 | 226.8 | 3 |
| zone_trips_10 | 10 | Provisa | 494.6 | 1,169.4 | 1,169.4 | 3 |
| trips_100 | 100 | Provisa | 170.9 | 1,231.1 | 1,231.1 | 3 |
| zone_trips_100 | 100 | Provisa | 356.5 | 397.4 | 397.4 | 3 |
| trips_1000 | 1,000 | Provisa | 242.2 | 989.9 | 989.9 | 3 |
| zone_trips_1000 | 1,000 | Provisa | 387.8 | 2,378.6 | 2,378.6 | 3 |
| trips_10000 | 10,000 | Provisa | 1,009.8 | 2,718.9 | 2,718.9 | 3 |
| zone_trips_10000 | 10,000 | Provisa | 707.8 | 1,583.4 | 1,583.4 | 3 |
| trips_100000 | 100,000 | Provisa | 2,015.6 | 2,119.8 | 2,119.8 | 3 |
| zone_trips_100000 | 100,000 | Provisa | 2,022.8 | 2,096.1 | 2,096.1 | 3 |
| trips_1 | 1 | Hasura v2 Community Edition | 3.2 | 5.9 | 5.9 | 3 |
| zone_trips_1 | 1 | Hasura v2 Community Edition | 3.7 | 3.8 | 3.8 | 3 |
| trips_10 | 10 | Hasura v2 Community Edition | 3.5 | 3.5 | 3.5 | 3 |
| zone_trips_10 | 10 | Hasura v2 Community Edition | 3.7 | 4.1 | 4.1 | 3 |
| trips_100 | 100 | Hasura v2 Community Edition | 3.7 | 12.8 | 12.8 | 3 |
| zone_trips_100 | 100 | Hasura v2 Community Edition | 4.8 | 5.0 | 5.0 | 3 |
| trips_1000 | 1,000 | Hasura v2 Community Edition | 7.6 | 7.9 | 7.9 | 3 |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | 11.9 | 12.5 | 12.5 | 3 |
| trips_10000 | 10,000 | Hasura v2 Community Edition | 44.7 | 52.8 | 52.8 | 3 |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | 161.8 | 162.5 | 162.5 | 3 |
| trips_100000 | 100,000 | Hasura v2 Community Edition | 412.9 | 415.4 | 415.4 | 3 |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | 570.7 | 573.3 | 573.3 | 3 |
| trips_1 | 1 | PostGraphile v5 | 14.2 | 17.0 | 17.0 | 3 |
| zone_trips_1 | 1 | PostGraphile v5 | 21.4 | 22.0 | 22.0 | 3 |
| trips_10 | 10 | PostGraphile v5 | 14.0 | 14.1 | 14.1 | 3 |
| zone_trips_10 | 10 | PostGraphile v5 | 21.6 | 21.9 | 21.9 | 3 |
| trips_100 | 100 | PostGraphile v5 | 16.5 | 21.1 | 21.1 | 3 |
| zone_trips_100 | 100 | PostGraphile v5 | 23.8 | 24.8 | 24.8 | 3 |
| trips_1000 | 1,000 | PostGraphile v5 | 42.8 | 45.5 | 45.5 | 3 |
| zone_trips_1000 | 1,000 | PostGraphile v5 | 50.9 | 51.5 | 51.5 | 3 |
| trips_10000 | 10,000 | PostGraphile v5 | 131.7 | 146.9 | 146.9 | 3 |
| zone_trips_10000 | 10,000 | PostGraphile v5 | 232.0 | 238.5 | 238.5 | 3 |
| trips_100000 | 100,000 | PostGraphile v5 | 906.2 | 924.9 | 924.9 | 3 |
| zone_trips_100000 | 100,000 | PostGraphile v5 | 1,023.0 | 1,032.6 | 1,032.6 | 3 |
| trips_1 | 1 | Constellation (Nhost) | 2.6 | 10.1 | 10.1 | 3 |
| zone_trips_1 | 1 | Constellation (Nhost) | 3.4 | 3.6 | 3.6 | 3 |
| trips_10 | 10 | Constellation (Nhost) | 2.6 | 9.9 | 9.9 | 3 |
| zone_trips_10 | 10 | Constellation (Nhost) | 3.0 | 3.0 | 3.0 | 3 |
| trips_100 | 100 | Constellation (Nhost) | 3.8 | 11.9 | 11.9 | 3 |
| zone_trips_100 | 100 | Constellation (Nhost) | 4.3 | 12.1 | 12.1 | 3 |
| trips_1000 | 1,000 | Constellation (Nhost) | 6.1 | 6.4 | 6.4 | 3 |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | 10.6 | 17.2 | 17.2 | 3 |
| trips_10000 | 10,000 | Constellation (Nhost) | 31.8 | 32.1 | 32.1 | 3 |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | 151.2 | 160.5 | 160.5 | 3 |
| trips_100000 | 100,000 | Constellation (Nhost) | 294.9 | 303.1 | 303.1 | 3 |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | 480.1 | 485.7 | 485.7 | 3 |
| trips_1 | 1 | Apollo Server + Prisma | 10.6 | 14.9 | 14.9 | 3 |
| zone_trips_1 | 1 | Apollo Server + Prisma | 26.8 | 26.8 | 26.8 | 3 |
| trips_10 | 10 | Apollo Server + Prisma | 12.1 | 13.3 | 13.3 | 3 |
| zone_trips_10 | 10 | Apollo Server + Prisma | 32.4 | 35.7 | 35.7 | 3 |
| trips_100 | 100 | Apollo Server + Prisma | 59.9 | 68.7 | 68.7 | 3 |
| zone_trips_100 | 100 | Apollo Server + Prisma | 100.3 | 102.2 | 102.2 | 3 |
| trips_1000 | 1,000 | Apollo Server + Prisma | 299.3 | 339.3 | 339.3 | 3 |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | 322.8 | 324.1 | 324.1 | 3 |
| trips_10000 | 10,000 | Apollo Server + Prisma | 1,132.7 | 1,133.5 | 1,133.5 | 3 |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | 2,871.6 | 2,875.9 | 2,875.9 | 3 |
| trips_100000 | 100,000 | Apollo Server + Prisma | 9,595.0 | 9,690.6 | 9,690.6 | 3 |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | 12,440.4 | 12,503.3 | 12,503.3 | 3 |

### First compile, distinct-shape stream

| Product | Shapes | Rows | Startup | p50 | p95 | p99 | Requests/s |
|---|---|---|---|---|---|---|---|
| Provisa | 200 | 10 | 2,107.1 | 53.3 | 144.4 | 296.2 | 17.2 |
| Hasura v2 Community Edition | 200 | 10 | 3.4 | 2.0 | 2.5 | 2.9 | 480.2 |
| PostGraphile v5 | 200 | 10 | 30.0 | 5.1 | 9.5 | 14.8 | 175.4 |
| Constellation (Nhost) | 200 | 10 | 2.7 | 1.4 | 1.9 | 2.9 | 664.5 |
| Apollo Server + Prisma | 200 | 10 | 137.7 | 4.1 | 8.7 | 16.3 | 209.1 |

### Throughput (warm)

| Form | Rows | Product | Mode | Concurrency | Requests/s | p50 | p99 | Errors | Client-limited |
|---|---|---|---|---|---|---|---|---|---|
| trips_1 | 1 | Provisa | uncached | 1 | 1,321.5 | 0.7 | 1.1 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 4 | 2,379.0 | 0.8 | 1.4 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 16 | 2,851.2 | 1.0 | 190.3 | 0 | no |
| trips_1 | 1 | Provisa | uncached | 64 | 4,437.5 | 4.5 | 245.4 | 0 | no |
| trips_1 | 1 | Provisa | cached | 1 | 161.9 | 5.5 | 18.3 | 0 | no |
| trips_1 | 1 | Provisa | cached | 4 | 340.5 | 9.3 | 37.8 | 0 | no |
| trips_1 | 1 | Provisa | cached | 16 | 423.0 | 35.2 | 89.1 | 0 | no |
| trips_1 | 1 | Provisa | cached | 64 | 377.0 | 162.4 | 384.8 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 1 | 111.1 | 8.3 | 23.6 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 4 | 119.0 | 32.3 | 57.5 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 16 | 344.5 | 44.7 | 86.5 | 0 | no |
| zone_trips_1 | 1 | Provisa | uncached | 64 | 302.5 | 209.6 | 447.5 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 1 | 147.6 | 5.9 | 15.7 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 4 | 233.1 | 12.8 | 45.0 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 16 | 393.1 | 38.9 | 96.5 | 0 | no |
| zone_trips_1 | 1 | Provisa | cached | 64 | 387.2 | 156.3 | 337.6 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 1 | 1,301.1 | 0.7 | 1.1 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 4 | 3,574.8 | 0.9 | 3.8 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 16 | 5,180.5 | 2.1 | 7.3 | 0 | no |
| trips_10 | 10 | Provisa | uncached | 64 | 4,680.2 | 5.1 | 214.4 | 0 | no |
| trips_10 | 10 | Provisa | cached | 1 | 17.5 | 36.4 | 255.2 | 0 | no |
| trips_10 | 10 | Provisa | cached | 4 | 238.6 | 15.3 | 42.5 | 0 | no |
| trips_10 | 10 | Provisa | cached | 16 | 408.4 | 34.8 | 103.0 | 0 | no |
| trips_10 | 10 | Provisa | cached | 64 | 389.6 | 158.6 | 373.8 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 1 | 126.8 | 7.1 | 19.9 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 4 | 255.0 | 12.8 | 40.9 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 16 | 341.1 | 44.4 | 93.6 | 0 | no |
| zone_trips_10 | 10 | Provisa | uncached | 64 | 308.0 | 204.2 | 364.9 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 1 | 156.9 | 5.5 | 14.2 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 4 | 328.6 | 9.2 | 38.9 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 16 | 414.2 | 36.3 | 88.3 | 0 | no |
| zone_trips_10 | 10 | Provisa | cached | 64 | 395.1 | 156.8 | 355.7 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 1 | 1,053.6 | 0.9 | 1.3 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 4 | 2,935.0 | 1.1 | 2.1 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 16 | 4,078.2 | 2.8 | 8.6 | 0 | no |
| trips_100 | 100 | Provisa | uncached | 64 | 4,326.5 | 8.9 | 205.0 | 0 | no |
| trips_100 | 100 | Provisa | cached | 1 | 14.5 | 43.3 | 261.6 | 0 | no |
| trips_100 | 100 | Provisa | cached | 4 | 329.0 | 10.0 | 41.1 | 0 | no |
| trips_100 | 100 | Provisa | cached | 16 | 429.6 | 35.4 | 79.4 | 0 | no |
| trips_100 | 100 | Provisa | cached | 64 | 403.1 | 143.2 | 317.6 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 1 | 98.2 | 9.2 | 21.1 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 4 | 229.0 | 15.5 | 38.2 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 16 | 231.2 | 44.1 | 549.7 | 0 | no |
| zone_trips_100 | 100 | Provisa | uncached | 64 | 281.5 | 232.3 | 456.3 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 1 | 169.6 | 5.1 | 15.5 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 4 | 415.1 | 8.4 | 26.1 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 16 | 414.1 | 27.3 | 122.2 | 0 | no |
| zone_trips_100 | 100 | Provisa | cached | 64 | 395.8 | 146.2 | 314.6 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 1 | 418.1 | 2.2 | 3.4 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 4 | 1,011.0 | 3.7 | 8.1 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 16 | 1,246.5 | 11.6 | 28.8 | 0 | no |
| trips_1000 | 1,000 | Provisa | uncached | 64 | 1,298.5 | 50.4 | 88.2 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 1 | 165.1 | 5.4 | 10.2 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 4 | 327.4 | 9.6 | 42.7 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 16 | 400.2 | 28.3 | 130.5 | 0 | no |
| trips_1000 | 1,000 | Provisa | cached | 64 | 388.2 | 158.6 | 353.4 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 1 | 52.1 | 18.8 | 27.4 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 4 | 124.6 | 29.1 | 54.9 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 16 | 155.1 | 98.7 | 224.3 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | uncached | 64 | 151.0 | 439.9 | 731.3 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 1 | 155.4 | 5.6 | 16.7 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 4 | 313.6 | 9.8 | 36.7 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 16 | 396.6 | 35.7 | 90.2 | 0 | no |
| zone_trips_1000 | 1,000 | Provisa | cached | 64 | 371.4 | 161.2 | 324.1 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 1 | 61.6 | 15.8 | 21.6 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 4 | 155.4 | 25.5 | 36.0 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 16 | 198.5 | 79.4 | 131.0 | 0 | no |
| trips_10000 | 10,000 | Provisa | uncached | 64 | 202.9 | 347.7 | 509.1 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 1 | 134.4 | 6.8 | 14.5 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 4 | 238.5 | 13.0 | 101.7 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 16 | 344.9 | 47.8 | 93.3 | 0 | no |
| trips_10000 | 10,000 | Provisa | cached | 64 | 324.8 | 193.3 | 295.2 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 1 | 5.6 | 178.4 | 185.5 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 4 | 15.8 | 253.9 | 313.9 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 16 | 19.2 | 823.2 | 2,039.9 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | uncached | 64 | 19.5 | 3,337.4 | 5,157.3 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 1 | 134.6 | 6.7 | 24.5 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 4 | 212.9 | 18.9 | 51.0 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 16 | 334.9 | 46.3 | 114.6 | 0 | no |
| zone_trips_10000 | 10,000 | Provisa | cached | 64 | 320.2 | 193.7 | 371.7 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 1 | 1.6 | 598.1 | 630.9 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 4 | 2.0 | 1,922.7 | 1,962.8 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 16 | 4.2 | 3,084.5 | 9,590.5 | 0 | no |
| trips_100000 | 100,000 | Provisa | uncached | 64 | 3.6 | 6,728.5 | 9,974.8 | 0 | no |
| trips_100000 | 100,000 | Provisa | cached | 1 | 38.1 | 25.3 | 34.5 | 0 | no |
| trips_100000 | 100,000 | Provisa | cached | 4 | 103.6 | 35.3 | 69.1 | 0 | no |
| trips_100000 | 100,000 | Provisa | cached | 16 | 107.5 | 173.3 | 252.7 | 1 | no |
| trips_100000 | 100,000 | Provisa | cached | 64 | 101.6 | 607.4 | 975.7 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 1 | 1.2 | 817.0 | 827.8 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 4 | 2.5 | 2,004.1 | 2,350.0 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 16 | 3.2 | 4,456.4 | 9,978.4 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | uncached | 64 | 2.4 | 6,185.5 | 9,903.6 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 1 | 39.0 | 24.2 | 35.0 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 4 | 111.5 | 33.0 | 61.0 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 16 | 123.4 | 127.3 | 193.3 | 0 | no |
| zone_trips_100000 | 100,000 | Provisa | cached | 64 | 123.9 | 496.0 | 834.3 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 736.5 | 1.3 | 1.7 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,469.2 | 1.6 | 2.4 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,929.5 | 5.9 | 8.8 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 2,245.6 | 28.0 | 35.7 | 0 | no |
| trips_1 | 1 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 1 | 622.6 | 1.6 | 2.0 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 4 | 2,009.9 | 1.9 | 3.0 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 16 | 2,203.1 | 7.7 | 11.2 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | uncached | 64 | 1,877.8 | 33.3 | 41.7 | 0 | no |
| zone_trips_1 | 1 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 669.2 | 1.5 | 1.9 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 2,307.8 | 1.7 | 2.5 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 2,563.8 | 6.7 | 9.1 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 2,127.9 | 29.5 | 37.9 | 0 | no |
| trips_10 | 10 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 1 | 569.9 | 1.7 | 2.2 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 4 | 1,861.8 | 2.1 | 3.1 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 16 | 2,038.4 | 8.4 | 11.5 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | uncached | 64 | 1,723.8 | 36.5 | 45.0 | 0 | no |
| zone_trips_10 | 10 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 541.9 | 1.8 | 2.2 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,875.0 | 2.1 | 2.9 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,554.1 | 6.7 | 9.5 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,880.8 | 33.4 | 41.1 | 0 | no |
| trips_100 | 100 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 1 | 369.4 | 2.7 | 3.2 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 4 | 1,231.5 | 3.2 | 4.5 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 16 | 2,138.2 | 7.1 | 14.2 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | uncached | 64 | 1,476.9 | 42.7 | 52.5 | 0 | no |
| zone_trips_100 | 100 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 163.5 | 6.0 | 6.9 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 518.0 | 7.7 | 10.3 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 779.5 | 20.2 | 34.9 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 783.9 | 80.2 | 136.7 | 0 | no |
| trips_1000 | 1,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 1 | 96.8 | 10.2 | 11.4 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 4 | 268.6 | 14.9 | 19.4 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 16 | 306.9 | 52.4 | 81.7 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | uncached | 64 | 307.0 | 192.8 | 354.1 | 0 | no |
| zone_trips_1000 | 1,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 23.2 | 42.8 | 44.4 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 67.4 | 59.4 | 77.8 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 80.1 | 197.4 | 328.8 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 81.1 | 824.6 | 1,469.9 | 0 | no |
| trips_10000 | 10,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 1 | 6.6 | 149.2 | 152.7 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 4 | 17.0 | 235.1 | 259.8 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 16 | 17.6 | 962.8 | 1,092.5 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | uncached | 64 | 18.2 | 3,254.6 | 6,391.1 | 0 | no |
| zone_trips_10000 | 10,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 2.5 | 405.5 | 426.2 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 7.2 | 556.7 | 717.2 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 8.6 | 1,846.2 | 3,546.5 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 6.8 | 8,609.5 | 9,848.3 | 0 | no |
| trips_100000 | 100,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 1 | 1.8 | 557.5 | 588.6 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 4 | 4.4 | 932.2 | 1,021.4 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 16 | 5.5 | 3,045.6 | 4,392.4 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | uncached | 64 | 2.2 | 5,505.3 | 9,923.7 | 0 | no |
| zone_trips_100000 | 100,000 | Hasura v2 Community Edition | cached | - | NA | NA | NA | - | - |
| trips_1 | 1 | PostGraphile v5 | uncached | 1 | 709.8 | 1.3 | 3.9 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 4 | 1,576.6 | 2.3 | 6.0 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 16 | 1,616.8 | 9.3 | 17.0 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | uncached | 64 | 1,625.0 | 39.1 | 48.2 | 0 | no |
| trips_1 | 1 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 1 | 689.2 | 1.4 | 3.8 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 4 | 1,394.1 | 2.6 | 6.3 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 16 | 1,440.2 | 10.4 | 18.7 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | uncached | 64 | 1,421.5 | 44.8 | 52.1 | 0 | no |
| zone_trips_1 | 1 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_10 | 10 | PostGraphile v5 | uncached | 1 | 692.6 | 1.4 | 3.9 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 4 | 1,420.9 | 2.5 | 6.2 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 16 | 1,465.6 | 10.4 | 18.2 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | uncached | 64 | 1,463.0 | 43.5 | 52.3 | 0 | no |
| trips_10 | 10 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 1 | 632.1 | 1.5 | 3.7 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 4 | 1,259.4 | 2.9 | 6.7 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 16 | 1,341.1 | 11.3 | 19.9 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | uncached | 64 | 1,351.4 | 46.9 | 56.7 | 0 | no |
| zone_trips_10 | 10 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_100 | 100 | PostGraphile v5 | uncached | 1 | 485.2 | 1.9 | 3.7 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 4 | 764.9 | 4.7 | 8.7 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 16 | 778.1 | 20.1 | 32.0 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | uncached | 64 | 722.0 | 87.0 | 120.7 | 0 | no |
| trips_100 | 100 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 1 | 388.8 | 2.4 | 4.1 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 4 | 757.6 | 4.8 | 9.0 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 16 | 764.1 | 21.2 | 30.9 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | uncached | 64 | 705.0 | 88.8 | 123.4 | 0 | no |
| zone_trips_100 | 100 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 114.1 | 8.4 | 11.1 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 130.9 | 29.9 | 46.1 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 126.1 | 123.7 | 195.2 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 123.6 | 507.2 | 3,644.3 | 0 | no |
| trips_1000 | 1,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 1 | 81.4 | 12.0 | 15.3 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 4 | 112.2 | 35.2 | 46.3 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 16 | 133.4 | 117.2 | 201.1 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | uncached | 64 | 133.4 | 464.1 | 560.6 | 0 | no |
| zone_trips_1000 | 1,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 13.4 | 72.6 | 111.1 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 14.1 | 282.9 | 454.3 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 14.1 | 966.4 | 5,566.3 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 14.0 | 1,445.4 | 9,499.2 | 0 | no |
| trips_10000 | 10,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 1 | 6.1 | 163.6 | 188.7 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 4 | 9.2 | 432.6 | 659.5 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 16 | 14.8 | 1,039.5 | 1,597.4 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | uncached | 64 | 17.5 | 3,594.2 | 6,533.6 | 0 | no |
| zone_trips_10000 | 10,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.4 | 767.8 | 803.0 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 1.4 | 2,405.4 | 4,653.0 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 1.0 | 3,758.7 | 7,066.0 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.2 | 7,955.8 | 7,978.3 | 0 | no |
| trips_100000 | 100,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 1 | 1.1 | 865.2 | 907.4 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 4 | 1.5 | 3,016.2 | 3,028.2 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 16 | 0.1 | 9,341.3 | 9,341.3 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | uncached | 64 | 0.1 | 7,972.1 | 7,972.1 | 0 | no |
| zone_trips_100000 | 100,000 | PostGraphile v5 | cached | - | NA | NA | NA | - | - |
| trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 1,077.6 | 0.9 | 1.3 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,926.0 | 1.0 | 1.5 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 7,345.5 | 2.0 | 5.2 | 0 | no |
| trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 8,238.9 | 6.9 | 23.1 | 0 | yes |
| trips_1 | 1 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 1 | 960.9 | 1.0 | 1.4 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 4 | 3,597.8 | 1.1 | 1.7 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 16 | 6,848.8 | 2.1 | 5.4 | 0 | no |
| zone_trips_1 | 1 | Constellation (Nhost) | uncached | 64 | 6,698.1 | 8.2 | 27.0 | 0 | yes |
| zone_trips_1 | 1 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 1,022.4 | 0.9 | 1.3 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,772.1 | 1.0 | 1.6 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 7,109.1 | 2.1 | 5.2 | 0 | no |
| trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 8,248.0 | 6.9 | 22.4 | 0 | yes |
| trips_10 | 10 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 1 | 879.8 | 1.1 | 1.6 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 4 | 3,219.2 | 1.2 | 1.9 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 16 | 6,279.2 | 2.4 | 5.3 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | uncached | 64 | 6,041.6 | 9.7 | 26.6 | 0 | no |
| zone_trips_10 | 10 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 732.8 | 1.3 | 1.8 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 2,741.2 | 1.4 | 2.1 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 4,745.2 | 3.3 | 5.4 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 4,775.5 | 13.2 | 17.5 | 0 | no |
| trips_100 | 100 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 1 | 532.8 | 1.8 | 2.4 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 4 | 1,637.2 | 2.4 | 3.4 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 16 | 2,064.0 | 7.7 | 9.5 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | uncached | 64 | 2,069.6 | 30.8 | 36.7 | 0 | no |
| zone_trips_100 | 100 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 245.2 | 4.0 | 5.3 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 689.8 | 5.8 | 7.5 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 758.2 | 21.0 | 24.1 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 764.4 | 83.3 | 91.5 | 0 | no |
| trips_1000 | 1,000 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 1 | 126.6 | 7.8 | 9.0 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 4 | 305.1 | 12.9 | 16.2 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 16 | 301.2 | 52.9 | 62.0 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | uncached | 64 | 304.2 | 210.0 | 223.7 | 0 | no |
| zone_trips_1000 | 1,000 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 33.1 | 30.0 | 32.1 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 77.5 | 51.1 | 63.3 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 79.0 | 202.1 | 224.9 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 79.9 | 799.8 | 837.2 | 0 | no |
| trips_10000 | 10,000 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 1 | 7.4 | 133.5 | 145.9 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 4 | 17.4 | 229.5 | 262.7 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 16 | 17.0 | 973.3 | 1,008.4 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | uncached | 64 | 16.5 | 3,803.5 | 3,966.7 | 0 | no |
| zone_trips_10000 | 10,000 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 3.5 | 280.3 | 293.6 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 8.1 | 499.7 | 559.5 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 8.0 | 2,004.0 | 2,100.7 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 8.1 | 5,984.9 | 8,205.6 | 0 | no |
| trips_100000 | 100,000 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 1 | 2.4 | 429.1 | 449.8 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 4 | 5.0 | 780.3 | 820.5 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 16 | 5.4 | 3,047.8 | 3,142.4 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | uncached | 64 | 5.5 | 6,143.1 | 9,988.3 | 0 | no |
| zone_trips_100000 | 100,000 | Constellation (Nhost) | cached | - | NA | NA | NA | - | - |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 574.0 | 1.6 | 3.6 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,238.9 | 2.9 | 5.9 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 1,329.4 | 11.6 | 19.2 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 1,270.8 | 50.1 | 58.7 | 0 | no |
| trips_1 | 1 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 1 | 529.1 | 1.8 | 3.8 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 4 | 1,145.8 | 3.1 | 6.4 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 16 | 1,156.2 | 13.4 | 21.3 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | uncached | 64 | 1,100.0 | 57.8 | 67.7 | 0 | no |
| zone_trips_1 | 1 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 405.4 | 2.1 | 4.5 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 586.6 | 6.8 | 10.0 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 604.2 | 25.9 | 41.0 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 583.2 | 108.2 | 134.5 | 0 | no |
| trips_10 | 10 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 1 | 320.6 | 2.8 | 5.2 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 4 | 543.5 | 7.4 | 10.0 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 16 | 547.8 | 27.8 | 42.3 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | uncached | 64 | 548.9 | 114.8 | 140.3 | 0 | no |
| zone_trips_10 | 10 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 86.4 | 11.4 | 13.7 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 105.0 | 37.8 | 59.6 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 114.5 | 137.7 | 216.4 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 111.4 | 564.0 | 4,403.6 | 0 | no |
| trips_100 | 100 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 1 | 68.0 | 14.5 | 21.0 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 4 | 100.5 | 39.3 | 61.0 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 16 | 104.9 | 152.3 | 212.2 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | uncached | 64 | 108.6 | 577.4 | 4,156.6 | 0 | no |
| zone_trips_100 | 100 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 11.9 | 81.4 | 122.1 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 12.1 | 322.3 | 495.4 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 12.4 | 939.3 | 6,904.9 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 12.4 | 1,472.7 | 9,956.6 | 0 | no |
| trips_1000 | 1,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 1 | 9.0 | 108.9 | 125.7 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 4 | 10.6 | 367.2 | 632.3 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 16 | 12.1 | 1,330.3 | 2,134.3 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | uncached | 64 | 12.0 | 5,319.2 | 5,386.9 | 0 | no |
| zone_trips_1000 | 1,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 1.2 | 782.0 | 870.8 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 1.2 | 1,687.6 | 6,571.5 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 1.2 | 4,061.4 | 7,297.9 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 1.1 | 4,955.5 | 9,047.9 | 0 | no |
| trips_10000 | 10,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 1 | 0.4 | 2,504.3 | 2,548.0 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 4 | 0.6 | 6,819.7 | 6,822.9 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 16 | 0.1 | 9,231.0 | 9,231.0 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | uncached | 64 | 0.1 | 9,264.8 | 9,264.8 | 0 | no |
| zone_trips_10000 | 10,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.1 | 9,758.0 | 9,758.0 | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |
| trips_100000 | 100,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 1 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 4 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 16 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | uncached | 64 | 0.0 | - | - | 0 | no |
| zone_trips_100000 | 100,000 | Apollo Server + Prisma | cached | - | NA | NA | NA | - | - |

### Mixed workload by shape and rows (internal: not for publication)

| Product | Shape | Rows | n | Mixed p50 | Mixed p99 | Alone p50 | Alone p99 | CPU/request alone |
|---|---|---|---|---|---|---|---|---|
| Provisa | filter | 1 | 218 | 1.0 | 2.6 | 0.8 | 3.3 | 0.8 |
| Provisa | filter | 10 | 132 | 1.1 | 16.7 | 0.9 | 12.9 | 0.8 |
| Provisa | filter | 100 | 79 | 2.0 | 53.2 | 1.8 | 42.2 | 2.0 |
| Provisa | filter | 1,000 | 48 | 6.9 | 35.8 | 9.0 | 17.0 | 2.2 |
| Provisa | filter | 10,000 | 55 | 40.1 | 213.4 | 43.5 | 175.5 | 19.4 |
| Provisa | flat | 1 | 234 | 1.0 | 15.5 | 0.9 | 4.4 | 1.4 |
| Provisa | flat | 10 | 117 | 1.0 | 8.9 | 1.0 | 3.4 | 1.1 |
| Provisa | flat | 100 | 75 | 1.3 | 44.6 | 1.1 | 42.9 | 1.2 |
| Provisa | flat | 1,000 | 52 | 3.0 | 27.2 | 3.2 | 6.6 | 1.9 |
| Provisa | flat | 10,000 | 49 | 21.3 | 95.2 | 26.0 | 39.5 | 16.5 |
| Provisa | join | 1 | 243 | 12.1 | 110.5 | 14.2 | 29.4 | 11.0 |
| Provisa | join | 10 | 101 | 11.6 | 37.8 | 12.8 | 19.3 | 11.5 |
| Provisa | join | 100 | 73 | 13.7 | 141.5 | 31.8 | 56.3 | 10.0 |
| Provisa | join | 1,000 | 72 | 27.3 | 106.4 | 28.3 | 40.1 | 22.2 |
| Provisa | join | 10,000 | 52 | 242.5 | 357.4 | 258.3 | 372.6 | 86.0 |
| Hasura v2 Community Edition | filter | 1 | 218 | 1.7 | 3.1 | 1.7 | 4.5 | 1.0 |
| Hasura v2 Community Edition | filter | 10 | 132 | 2.1 | 4.2 | 2.1 | 4.9 | 1.3 |
| Hasura v2 Community Edition | filter | 100 | 79 | 3.5 | 28.3 | 2.9 | 6.7 | 1.0 |
| Hasura v2 Community Edition | filter | 1,000 | 48 | 13.0 | 16.2 | 15.4 | 19.4 | 3.1 |
| Hasura v2 Community Edition | filter | 10,000 | 55 | 84.2 | 97.0 | 85.5 | 113.1 | 17.4 |
| Hasura v2 Community Edition | flat | 1 | 234 | 1.6 | 3.9 | 1.6 | 4.2 | 0.8 |
| Hasura v2 Community Edition | flat | 10 | 117 | 1.8 | 2.6 | 1.7 | 4.4 | 1.0 |
| Hasura v2 Community Edition | flat | 100 | 75 | 2.3 | 3.7 | 2.2 | 5.7 | 1.2 |
| Hasura v2 Community Edition | flat | 1,000 | 52 | 7.8 | 22.9 | 6.7 | 13.2 | 3.0 |
| Hasura v2 Community Edition | flat | 10,000 | 49 | 62.0 | 73.9 | 63.3 | 82.1 | 18.7 |
| Hasura v2 Community Edition | join | 1 | 243 | 1.9 | 3.4 | 1.9 | 4.8 | 1.2 |
| Hasura v2 Community Edition | join | 10 | 101 | 2.2 | 2.9 | 2.1 | 5.1 | 1.0 |
| Hasura v2 Community Edition | join | 100 | 73 | 3.5 | 29.2 | 3.0 | 6.5 | 1.4 |
| Hasura v2 Community Edition | join | 1,000 | 72 | 12.1 | 17.8 | 15.0 | 20.3 | 3.5 |
| Hasura v2 Community Edition | join | 10,000 | 52 | 219.6 | 266.7 | 267.2 | 280.9 | 19.9 |
| PostGraphile v5 | filter | 1 | 218 | 5.4 | 171.8 | 3.3 | 7.2 | 1.4 |
| PostGraphile v5 | filter | 10 | 132 | 4.9 | 141.4 | 4.8 | 10.6 | 1.2 |
| PostGraphile v5 | filter | 100 | 79 | 7.0 | 190.5 | 7.4 | 27.4 | 1.2 |
| PostGraphile v5 | filter | 1,000 | 48 | 22.4 | 223.2 | 32.9 | 63.9 | 10.4 |
| PostGraphile v5 | filter | 10,000 | 55 | 115.0 | 286.7 | 285.7 | 502.6 | 90.3 |
| PostGraphile v5 | flat | 1 | 234 | 4.6 | 171.0 | 3.4 | 15.4 | 1.0 |
| PostGraphile v5 | flat | 10 | 117 | 4.4 | 136.8 | 3.2 | 8.9 | 1.7 |
| PostGraphile v5 | flat | 100 | 75 | 6.7 | 195.8 | 8.0 | 45.1 | 0.5 |
| PostGraphile v5 | flat | 1,000 | 52 | 14.4 | 139.6 | 34.6 | 61.8 | 11.3 |
| PostGraphile v5 | flat | 10,000 | 49 | 80.5 | 210.5 | 281.3 | 391.9 | 89.1 |
| PostGraphile v5 | join | 1 | 243 | 5.4 | 175.2 | 4.7 | 16.5 | 2.3 |
| PostGraphile v5 | join | 10 | 101 | 4.8 | 134.1 | 3.9 | 11.5 | 3.7 |
| PostGraphile v5 | join | 100 | 73 | 7.0 | 200.8 | 6.9 | 22.2 | 0.1 |
| PostGraphile v5 | join | 1,000 | 72 | 21.2 | 235.1 | 34.0 | 60.4 | 8.7 |
| PostGraphile v5 | join | 10,000 | 52 | 218.0 | 349.0 | 376.0 | 669.7 | 89.4 |
| Constellation (Nhost) | filter | 1 | 218 | 1.1 | 1.9 | 1.1 | 3.4 | 0.4 |
| Constellation (Nhost) | filter | 10 | 132 | 1.5 | 3.8 | 1.4 | 4.1 | 0.5 |
| Constellation (Nhost) | filter | 100 | 79 | 2.8 | 17.8 | 2.5 | 6.3 | 0.6 |
| Constellation (Nhost) | filter | 1,000 | 48 | 12.6 | 26.5 | 11.9 | 18.8 | 1.5 |
| Constellation (Nhost) | filter | 10,000 | 55 | 78.5 | 86.2 | 79.9 | 97.1 | 6.2 |
| Constellation (Nhost) | flat | 1 | 234 | 1.1 | 2.8 | 1.0 | 3.4 | 0.4 |
| Constellation (Nhost) | flat | 10 | 117 | 1.1 | 2.5 | 1.2 | 3.8 | 0.4 |
| Constellation (Nhost) | flat | 100 | 75 | 1.6 | 3.5 | 1.4 | 6.9 | 0.5 |
| Constellation (Nhost) | flat | 1,000 | 52 | 5.9 | 7.5 | 6.2 | 10.2 | 1.3 |
| Constellation (Nhost) | flat | 10,000 | 49 | 48.9 | 59.9 | 49.6 | 66.2 | 6.3 |
| Constellation (Nhost) | join | 1 | 243 | 1.2 | 2.7 | 1.1 | 4.0 | 0.4 |
| Constellation (Nhost) | join | 10 | 101 | 1.4 | 2.5 | 1.3 | 3.8 | 0.4 |
| Constellation (Nhost) | join | 100 | 73 | 2.8 | 5.3 | 2.3 | 6.1 | 0.6 |
| Constellation (Nhost) | join | 1,000 | 72 | 13.0 | 15.9 | 12.9 | 20.1 | 1.5 |
| Constellation (Nhost) | join | 10,000 | 52 | 223.7 | 257.1 | 232.0 | 272.3 | 6.2 |
| Apollo Server + Prisma | filter | 1 | 218 | 15.1 | 1,745.5 | 4.0 | 20.7 | 1.7 |
| Apollo Server + Prisma | filter | 10 | 132 | 18.2 | 1,663.0 | 7.9 | 17.0 | 2.7 |
| Apollo Server + Prisma | filter | 100 | 79 | 26.7 | 1,812.9 | 41.0 | 70.5 | 15.9 |
| Apollo Server + Prisma | filter | 1,000 | 48 | 116.3 | 1,823.2 | 333.8 | 453.9 | 134.1 |
| Apollo Server + Prisma | filter | 10,000 | 55 | 946.0 | 2,621.9 | 2,611.9 | 7,527.5 | 1,349.4 |
| Apollo Server + Prisma | flat | 1 | 234 | 14.0 | 1,793.3 | 3.5 | 21.4 | 1.5 |
| Apollo Server + Prisma | flat | 10 | 117 | 13.3 | 929.1 | 7.7 | 13.6 | 2.4 |
| Apollo Server + Prisma | flat | 100 | 75 | 24.7 | 1,822.3 | 35.2 | 199.2 | 16.5 |
| Apollo Server + Prisma | flat | 1,000 | 52 | 98.9 | 1,732.4 | 334.1 | 373.8 | 132.9 |
| Apollo Server + Prisma | flat | 10,000 | 49 | 890.9 | 1,833.9 | 2,640.1 | 15,448.5 | 1,356.7 |
| Apollo Server + Prisma | join | 1 | 243 | 16.0 | 1,648.9 | 4.5 | 17.9 | 2.7 |
| Apollo Server + Prisma | join | 10 | 101 | 15.6 | 1,786.9 | 8.6 | 11.2 | 2.9 |
| Apollo Server + Prisma | join | 100 | 73 | 26.7 | 1,749.9 | 45.6 | 60.8 | 16.1 |
| Apollo Server + Prisma | join | 1,000 | 72 | 202.0 | 1,948.0 | 374.3 | 567.5 | 134.0 |
| Apollo Server + Prisma | join | 10,000 | 52 | 3,013.4 | 4,985.4 | 3,490.1 | 7,851.5 | 1,382.8 |

### Mixed workload interference (internal: not for publication)

| Product | Requests | Small p50 mixed | Small p50 alone | Interference ratio | CPU/request mixed | CPU/request expected | Errors |
|---|---|---|---|---|---|---|---|
| Provisa | 1600 | 1.3 | 1.1 | 1.20 | 9.6 | 8.6 | 0 |
| Hasura v2 Community Edition | 1600 | 2.0 | 1.9 | 1.03 | 2.6 | 3.0 | 0 |
| PostGraphile v5 | 1600 | 5.3 | 4.1 | 1.29 | 11.7 | 11.0 | 0 |
| Constellation (Nhost) | 1600 | 1.2 | 1.2 | 1.05 | 1.1 | 1.1 | 0 |
| Apollo Server + Prisma | 1600 | 18.4 | 5.9 | 3.09 | 149.9 | 151.0 | 0 |
