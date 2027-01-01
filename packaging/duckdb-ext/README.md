# provisa-duckdb-ext

Pinned, per-platform DuckDB extension binaries for the [Provisa](https://github.com/simpleishard-llc/provisa)
embedded tier, delivered via PyPI.

## Why this package exists

The extensions the embedded DuckDB engine loads are not statically linked into the `duckdb` PyPI
wheel — DuckDB fetches them from `extensions.duckdb.org` at runtime. Behind an enterprise firewall
where only PyPI/Maven/npm/NuGet are proxied (Artifactory), that host is unreachable and the embedded
tier breaks.

This package embeds the pinned, per-platform `.duckdb_extension` binaries as ordinary wheel data so
acquisition flows through PyPI instead. Each platform has its own wheel (macOS arm64, Linux x86_64
and aarch64, Windows x64), holding only that platform's extensions; pip picks the one for the machine.
There is no source distribution. The project is split across version parts (`<release>.<part>`), each
under PyPI's 100 MB per-file limit. Provisa's stage command (`python -m provisa.runtime_deps.stage_assets`)
fetches every part with `pip download` and lays the running platform's blobs out in the directory
`PROVISA_DUCKDB_EXT_DIR` names; do not install this package.

It carries every extension Provisa loads: DuckDB's own (`httpfs`, `sqlite_scanner`, `iceberg`,
`azure`, `delta`, `vss`, `inet`, and `avro`, which `iceberg` loads), each the signed binary DuckDB's
core repository publishes; `crypto`, `airport` and the community extensions; and the extensions
Provisa builds. `PARTS` in `collect.py` assigns them to the parts. A part past the limit, or a
mirrored extension no part names, stops the build by name.

Provisa builds `postgres_scanner` itself from duckdb-postgres at 8b9d0bbe8d, the commit DuckDB v2.0.1
pins (`postgres_scanner/pin.json`, `postgres_scanner/patches/`, `patched_extensions.py`), with
upstream's fix for [duckdb/duckdb-postgres#674](https://github.com/duckdb/duckdb-postgres/issues/674)
applied. That fix is [PR #676](https://github.com/duckdb/duckdb-postgres/pull/676), merged as
a5b942295077 after DuckDB v2.0.1. Without it, two scans of one
attached catalog in a statement can run COPY on the transaction's connection at once and fail with
"lost synchronization with server". The patch goes when a DuckDB release ships a duckdb-postgres
commit that contains the fix. It is loaded with `LOAD postgres_scanner FROM provisa`.

A branch that moves `postgres_scanner/pin.json` or a patch needs its build before CI can test it:
dispatch `build-duckdb-extensions.yml` on the branch with `patched_extensions` set, which publishes
the release the pin names. CI reads that release (`scripts/ci/stage_patched_extensions.py`). A
checkout and an install read this package from PyPI, where a Provisa release uploads it.

On DuckDB 2.0 the `crypto` extension is published by Query.Farm in its own extension repository
(`query_farm`, prefix `https://duckdb-extensions.query.farm`), not in DuckDB's. It is mirrored here
like the others, in DuckDB's layout for a named repository
(`<version>/<platform>/repositories/query_farm/crypto.duckdb_extension` and its `.info`), and Provisa
loads it from the staged copy with `LOAD crypto FROM query_farm` — never from Query.Farm at runtime.

Every extension keeps the `.info` DuckDB wrote when it was installed. DuckDB 2.0 trusts an
extension's signature by the repository that file names, so a community extension shipped without it
does not load (0.2.0 shipped them so; 0.2.1 carries them), and staging refuses such a package by name.

Extensions are locked to the exact DuckDB build they were mirrored from, so an incompatible `duckdb`
version can never silently load a mismatched extension.

Install `provisa` rather than this package on its own; the stage command fetches its parts.
