# PostgreSQL FDW / Extension Catalog for Embedded `pgserver`

Each Provisa source type has its own foreign-data wrappers (FDWs). This reference lists them, where to get each one, and how to compile it against a pinned PostgreSQL version. The catalog feeds the Postgres federation engine and complements the DuckDB engine.

The data was gathered from upstream repositories and the PGXS documentation in July 2026. Several fields below carry stated uncertainty, so verify version numbers and manylinux tags per wheel before you pin.

## The embedded base: what `pgserver` gives you

`pgserver` and its forks ship precompiled PostgreSQL binaries plus `pgvector` only. The standard source tree compiles in `postgres_fdw`, `file_fdw` and `dblink`. Every other FDW below must be built from source and dropped into the bundled tree.

| Package | Repo | Bundled PG major | Extra bundled | Status |
| --- | --- | --- | --- | --- |
| `pgserver` | orm011/pgserver | 16 (16.2) | pgvector | Unmaintained since mid-2024 |
| `pixeltable-pgserver` | pixeltable/pixeltable-pgserver | 16 (16.11 in 0.5.1, Provisa's pin) | pgvector 0.8.1, pgvectorscale | Active 2026 |
| `pgembed` | Ladybug-Memory/pgembed | 17 | via separate wheels | Most current; separate-wheel extension model |

Confirm the exact minor with `<pkg>.POSTGRES_BIN_PATH / "pg_config" --version` against the installed wheel. Do not hardcode it.

### Locating the bundled tree

```python
import pathlib
from pixeltable_pgserver.utils import POSTGRES_BIN_PATH
pg_config = pathlib.Path(POSTGRES_BIN_PATH) / "pg_config"
```

Derive everything else from `pg_config`, never a hardcoded path:

| Query | Purpose |
| --- | --- |
| `pg_config --pkglibdir` | where the compiled `.so`/`.dylib` module lands (`$libdir`) |
| `pg_config --sharedir` | `.control` + `--version.sql` go under `sharedir/extension/` |
| `pg_config --includedir-server` | server headers for PGXS (shipped in the wheel; confirmed) |
| `pg_config --pgxs` | the PGXS makefile |

## The three axes of a pin

An externally compiled `.so` must match the server on three axes, or the server refuses to load it.

| Axis | What must match |
| --- | --- |
| PG major ABI | The module magic block. Cross-major never loads; same-major cross-minor generally does. |
| Platform / arch | `.so` vs `.dylib` vs `.dll`; x86_64 vs arm64. |
| libc + C++ ABI (Linux) | The wheel's glibc floor. For C++ extensions (Arrow, DuckDB), also the libstdc++ / GCC ABI and the `_GLIBCXX_USE_CXX11_ABI` setting. |

The safe build runs inside the same manylinux image the wheel was built with, using the wheel's own `pg_config`. Nobody documents the Linux wheels' exact manylinux tag. The `postgresql-wheel` lineage targets manylinux2014 (glibc >= 2.17), and `pgembed` advertises arm64 and alpine, which implies newer or multiple tags. Confirm per wheel with `pip download` and unzip.

Catalog resolution must fail closed. With no artifact for a `(pg_major, platform, libc)` triple, the source is unreachable on the Postgres engine. Nothing falls back silently (project rule).

## Generic PGXS build against the pinned server

```sh
PG_CONFIG=$(python -c "import os;from pixeltable_pgserver.utils import POSTGRES_BIN_PATH;print(os.path.join(POSTGRES_BIN_PATH,'pg_config'))")
make USE_PGXS=1 PG_CONFIG="$PG_CONFIG"
make USE_PGXS=1 PG_CONFIG="$PG_CONFIG" install
```

Put `PG_CONFIG=...` after `make`. A leading assignment is overridden by the makefile internals. Pass external native libraries in a non-standard prefix with `PG_CPPFLAGS="-I..."` and `SHLIB_LINK`/`CCFLAGS="-L..."`.

The install step writes `<ext>.so` to `pkglibdir`, and `<ext>.control` with `<ext>--*.sql` to `sharedir/extension/`. Activate the extension per database with `CREATE EXTENSION <ext>;`. For files outside the main install directory, point the server at them with `dynamic_library_path` and, from PG18, `extension_control_path`.

## Distribution model (the catalog itself)

The catalog follows the `pgembed` template. Each `(extension × pg_major × platform tag)` gets its own wheel, built in CI against the pinned base wheel's `pg_config`. Installing the wheel copies the `.so` into `pkglibdir` and the `.control`/`.sql` into `sharedir/extension/`.

Version-lock every extension wheel to the base's PG major. Bundled native dependencies (libsqlite3, Arrow, DuckDB) must ride inside the artifact, because the base wheel does not provide them.

---

## Catalog: file and embedded sources

### file_fdw for CSV (`csv` source type)

`file_fdw` lives in core contrib (`contrib/file_fdw`, PostgreSQL License), so there is **nothing to compile**. It ships with any PG built with contrib. Activate it with `CREATE EXTENSION file_fdw;`, and if it is absent, build it from the contrib directory:

```sh
cd contrib/file_fdw && make PG_CONFIG=<bundled> && make install PG_CONFIG=<bundled>
```

It is read-only and pushes nothing down. It also has **no IMPORT FOREIGN SCHEMA**, and flat files carry no schema, so every column must be declared. That is why Provisa's engine runtime completes each `CREATE FOREIGN TABLE` column list from the registry's column metadata.

The `filename` and `program` options are superuser-restricted. Paths are server-side, relative to the data directory. The embedded server can read only files its own process can see.

### sqlite_fdw for SQLite (`sqlite` source type)

Use **pgspider/sqlite_fdw**, the canonical and active repository, under a BSD/PostgreSQL license. `gleu/sqlite_fdw` is deprecated, and its README redirects to pgspider. The latest release is v2.5.0 (2024-12-10), for PG 13–17.

It needs `libsqlite3-dev`, and any modern SQLite 3.x works (3.49.0 confirmed). For SpatiaLite/GIS, add the optional `libspatialite-dev`. Build with `make USE_PGXS=1 PG_CONFIG=<bundled>`, adding `SQLITE_INCLUDE=/prefix/include SQLITE_LIB=/prefix/lib` when SQLite sits in a non-standard prefix.

Writes work too: INSERT/UPDATE/DELETE, with TRUNCATE run as DELETE. Pushdown covers WHERE, ORDER BY, aggregates, GROUP BY/HAVING, JOIN and LIMIT/OFFSET. IMPORT FOREIGN SCHEMA is supported, and v2.5.0 has `force_readonly`.

Watch SQLite type affinity. Mismatched column types silently return wrong results. Set the `column_type` option, for example epoch timestamps as `INT` and UUIDs as TEXT or BLOB. Numerics are limited to SQLite's float precision of about 15 digits, and NaN reads as NULL.

## Catalog: Parquet sources (`parquet` source type)

### parquet_fdw for local Parquet

adjust/parquet_fdw (PostgreSQL License) is **effectively stale** at v0.2.1 (2021). It **does not compile on PG16+** without the community `parquet_fdw_16.diff`. Since pgserver bundles PG16/17, it needs patching to build at all.

Its native dependency is libarrow and libparquet >= 0.15, in practice pinned to **Arrow 6.x** because Arrow 7+ breaks the build. Nothing else in the catalog depends on anything as heavy.

Reads only. IMPORT FOREIGN SCHEMA discovers a directory, and `import_parquet()` imports one. Pushdown uses row-group (min/max) predicates and projections. Scans run in parallel with four reader strategies, one of them a multifile merge for presorted files. **Local filesystem only.**

### parquet_s3_fdw for local and S3 Parquet

**pgspider/parquet_s3_fdw** (BSD-3) derives from adjust/parquet_fdw and is actively maintained. Release v1.1.1 (2024-10-10) supports PG **13–17**. For the bundled PG majors, prefer it over parquet_fdw.

It needs libarrow and libparquet **16.1.0** plus the **AWS SDK for C++ 1.11.335**. The project recommends building both from source, because precompiled Arrow causes a libstdc++ ABI mismatch. Build Arrow with `-DARROW_WITH_SNAPPY=ON -DARROW_WITH_ZSTD=ON`.

Writes are limited. There are no transactions, and concurrent writes to the same file are unsafe. The wrapper supports IMPORT FOREIGN SCHEMA, predicate and projection pushdown, parallel scan and a schemaless JSONB mode.

For S3 and MinIO, set the server or table OPTIONS `endpoint`, `region` and `use_minio 'true'`. Overriding `endpoint` targets MinIO or any other non-AWS S3. Credentials come from `CREATE USER MAPPING ... OPTIONS (user '<accesskey>', password '<secret>')` or the AWS credentials file.

The Arrow/AWS-SDK ABI lock is the dominant risk. Pin Arrow 16.1.0 and AWS SDK 1.11.335 exactly, and build inside the wheel's manylinux image.

## Catalog: remote RDBMS sources

| FDW | Source types | Repo | Latest | PG | Native dep | Read/Write | Pushdown |
| --- | --- | --- | --- | --- | --- | --- | --- |
| mysql_fdw | mysql, mariadb, singlestore | EnterpriseDB/mysql_fdw | 2.9.3 (2025-09) | 14–18 | libmysqlclient / mariadb-connector-c | R/W | WHERE, JOIN, agg, ORDER BY, LIMIT |
| tds_fdw | sqlserver | tds-fdw/tds_fdw | 2.0.5 (2025-09) | 13–18 | freetds-dev | Read-only | WHERE + column only |
| oracle_fdw | oracle | laurenz/oracle_fdw | 2.9.0 (2026-06) | 9.3+ (15–18) | Oracle Instant Client + SDK | R/W | WHERE, ORDER BY, same-server JOIN |
| jdbc_fdw | any JDBC (fallback) | pgspider/jdbc_fdw | 0.5.0 (2025-03) | 13–17 | JVM/JNI + driver JAR | R/W | WHERE, column, agg |
| clickhousedb_fdw | clickhouse | Percona-Lab/clickhousedb_fdw | untagged (PG≤13) | 11–13 | libclickhouseodbc / libcurl | R/W | agg, JOIN |

**mysql_fdw** also covers SingleStore, which is MySQL wire-compatible. Put the MySQL/MariaDB client on PATH. Tests read `MYSQL_HOST` and similar variables from the environment.

Read-only **tds_fdw** pushes down no JOIN. SQL authentication takes a username and password on the server or user mapping, while AD/Kerberos needs FreeTDS built with GSSAPI. Set the TDS protocol version, or Unicode comes back wrong.

Oracle's Instant Client is proprietary and **not redistributable**, so the catalog cannot bundle what **oracle_fdw** links against. The deployment supplies it and sets `ORACLE_HOME` and `LD_LIBRARY_PATH`. Build with both set.

**jdbc_fdw** is the universal fallback, through mssql-jdbc, ojdbc or clickhouse-jdbc. It embeds a **full JVM inside each PG backend process**, which costs memory and startup time, and its connections originate from the server host's IP. To build it, set `JAVA_HOME`; the build needs `jni.h` and `libjvm.so`.

Why is **clickhousedb_fdw** a poor fit? It caps at **PG 13** and will not build against pgserver's PG16/17 without patching. On a modern PG, prefer jdbc_fdw with clickhouse-jdbc, or route ClickHouse through Trino or DuckDB.

## Catalog: Iceberg / lakehouse (`iceberg`, `delta_lake` source types)

None of these is a classic single-`.so` FDW. One family embeds DuckDB in-process. The other runs a DuckDB sidecar that speaks the PG wire protocol. Every one of them is a heavy C++/DuckDB build, and some add Rust.

| Extension | Repo | License | Arch | Iceberg | Feasible on embedded pgserver? |
| --- | --- | --- | --- | --- | --- |
| **pg_duckdb** | duckdb/pg_duckdb | MIT | Embedded DuckDB in-process | read + time travel | **Best drop-in.** A single `.so` with no sidecar, though still a large C++/DuckDB build |
| pg_lake | Snowflake-Labs/pg_lake | Apache-2.0 | `pgduck_server` sidecar (PG wire) | read + write + ACID | Needs a running sidecar daemon + very heavy vcpkg/DuckDB/Avro/GDAL build; Docker-only in practice |
| pg_mooncake | Mooncake-Labs/pg_mooncake | MIT | pg_duckdb read + Rust bgworker write | read + write | Needs a background worker; heavier than pg_duckdb; early (0.1.x) |
| pg_analytics | paradedb/pg_analytics | PostgreSQL | pgrx + embedded DuckDB | read | **Archived Mar 2025; avoid** |
| DuckLake | duckdb/ducklake | MIT | Not a PG extension; PG is catalog only | via DuckDB | N/A: PG is a passive metadata store; the engine is DuckDB |

**pg_duckdb** v1.1.1 (2025-12) supports PG 14–18 and embeds DuckDB with no sidecar. It reads Iceberg and Delta. Parquet, CSV and JSON it both reads and writes, on S3, GCS, Azure or R2 through `duckdb.create_simple_secret(...)`. The build is `make PG_CONFIG=<bundled> install`, which compiles the vendored DuckDB and is slow. There is no Iceberg write or ACID. For a bundled pgserver, it is the only realistic in-process `.so`.

Iceberg *write* comes from **pg_lake** and **pg_mooncake**. Each needs a companion process running beside PostgreSQL, which breaks the single-process embedded model. Treat both as out of scope for the v1 catalog.

## Alternative: multicorn2 for pure-Python FDWs

**pgsql-io/multicorn2** is the maintained fork, since the original Multicorn is dead. It carries the PostgreSQL License, and v3.2 supports PG 14–18 and Python 3.9–3.13.

You compile `multicorn.so` **once** against the bundled `pg_config`, which needs `python3-dev` and the server headers. After that, wrappers are pure Python subclasses with **no per-source C build**. You can write **sqlite, parquet or iceberg wrappers in pure Python** (`sqlite3`, `pyarrow`, `pyiceberg`) and compile no Arrow or DuckDB C code.

The price is scan speed. Data crosses the C↔Python boundary row by row, with no columnar transfer. Pushdown is basic OFFSET/LIMIT (v3.2), with no join or aggregate pushdown. Low-volume, ad-hoc federation runs fine; large scans run poorly. Under Python 3.12+ it is also incompatible with PL/Python.

Reach for it when a native FDW is too painful to build for a triple. One compiled shim, then Python wrappers.

---

## Recommendation for the Provisa engines

**Prefer the DuckDB engine** for `parquet`, `sqlite`, `csv`, `iceberg` and `delta_lake`. It is a `pip install duckdb` with zero compilation, and it is already implemented. The Postgres FDW path for these formats is compile-only and heavy.

The Postgres engine **works as shipped** with `postgres_fdw` for remote PG and `file_fdw` for CSV. Neither needs a build step.

A deployment that wants everything inside one PG process has four realistic curated additions in **sqlite_fdw, parquet_s3_fdw, mysql_fdw and tds_fdw**. Each is a PGXS build against the pinned `pg_config` with a bundled native dependency. **oracle_fdw** carries a licensing cost (Instant Client) and **jdbc_fdw** a footprint cost (the embedded JVM). Catalog both, and flag the constraints.

Two cases do not fit the embedded single-process model cleanly. Route **Iceberg write** and **ClickHouse on a modern PG** through the DuckDB or Trino engines.

### Chosen v1 catalog set

Five extensions make up v1. Each is built per `(pg_major, platform, libc)` as a separate wheel layered onto the pinned base.

| Source | Extension | Build cost | Bundleable? |
| --- | --- | --- | --- |
| csv | file_fdw (core) | none; ships with PG | n/a (already present) |
| sqlite | pgspider/sqlite_fdw | libsqlite3 | yes |
| parquet / iceberg / delta | duckdb/pg_duckdb | vendored DuckDB (C++) | yes (heavy) |
| sqlserver | tds-fdw | freetds | yes |
| oracle | laurenz/oracle_fdw | Oracle Instant Client | **no; deployment supplies it** (not redistributable) |

**Parquet routes through pg_duckdb**, with no dedicated Parquet FDW. pg_duckdb already reads Parquet, iceberg and delta in one extension, with S3/GCS/Azure support. Dropping `parquet_s3_fdw` from v1 avoids a second heavy Arrow+AWS-SDK build and its exact-pin ABI fragility.

What v1 gives up is parquet_s3_fdw's write path and its `endpoint`/`use_minio` server options. If a deployment needs Parquet *write* or fine MinIO endpoint control, revisit parquet_s3_fdw then.

| Not in v1 | Why |
| --- | --- |
| `parquet_s3_fdw` | pg_duckdb covers parquet read |
| `mysql_fdw` | deferred |
| `clickhousedb_fdw` | caps at PG13; route via DuckDB/Trino |
| `jdbc_fdw` | embedded JVM |
| `pg_lake` / `pg_mooncake` | require a sidecar/bgworker and break the single-process model |

Build order follows cost. `file_fdw` has no artifact, and its wheel only documents `CREATE EXTENSION file_fdw`. With a single system dev library each, sqlite_fdw and tds_fdw are the lightest builds: start with them to validate the CI triple harness.

pg_duckdb is the one heavy C++ build in v1. Its vendored DuckDB is a long compile, and the result is one `.so` with no sidecar that covers parquet, iceberg and delta reads.

oracle_fdw is build only. Instant Client and `ORACLE_HOME`/`LD_LIBRARY_PATH` are supplied at the deployment and never shipped in the wheel.
