# provisa-pg-ext

Pinned, per-platform PostgreSQL extension/FDW binaries for the
[Provisa](https://github.com/simpleishard-llc/provisa) embedded tier, delivered via PyPI.

## Why this package exists

The prebuilt PG extension bundles the embedded tier layers onto `pgserver` (PostgreSQL 16,
`darwin-arm64` and `linux-x64`, each holding `file_fdw`, `postgres_fdw`, `fuzzystrmatch`,
`sqlite_fdw`, `mysql_fdw`, `pg_duckdb`, `pg_clickhouse` and `plpython3`) are published as GitHub
release assets. Behind an enterprise firewall where only PyPI/Maven/npm/NuGet are proxied
(Artifactory), that host is unreachable and the out-of-the-box extension layer breaks.

This package embeds the pinned, per-platform binaries as ordinary wheel data so acquisition flows
through PyPI instead. Each platform has its own wheel, holding that platform's PostgreSQL 16 bundle.
Each other PostgreSQL major ships as its own project, `provisa-pg-ext-pg<major>` (first
`provisa-pg-ext-pg17`), whose bundle installs beside this one, so no wheel reaches PyPI's 100 MB
limit. Provisa's
`provisa.pg_extensions.catalog` stages the running platform's blobs from `provisa_pg_ext.ext_root()`
before pgserver's `CREATE EXTENSION`. Mirrors `provisa-duckdb-ext`.

This package is a dependency of Provisa's embedded tier — install `provisa` directly rather than this
package on its own.
