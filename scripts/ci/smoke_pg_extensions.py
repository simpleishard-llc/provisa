#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: faa0f2fc-8a54-4474-86f0-6e1f8b109685
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Smoke-test a built PG-extension bundle: install it into a fresh PostgreSQL and CREATE EXTENSION each.

Build-and-prove-load in the same CI job (the discipline used to build these by hand): a bundle that
compiles but does not LOAD is a failure. Reads <bundle>/manifest.json, copies lib/* + share/extension/*
into the PostgreSQL install, then creates every extension the bundle ships a control file for. Every
one must load, and the required ones must be present; mysql_fdw's client library ships in the bundle
like every other library.

The PostgreSQL is pgserver's (the embedded tier's PostgreSQL 16) unless --pginstall names a plain
install (its bin/, lib/postgresql/, share/postgresql/extension/): another major, or a platform no
pgserver wheel is published for (linux arm64), is proven on a clean install of the PostgreSQL the
bundle was built against.

Usage: python smoke_pg_extensions.py <bundle-dir> [--pginstall DIR] [--require NAME ...]
Exit non-zero if any extension fails to load or a required one is missing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

REQUIRED = {
    "file_fdw",
    "postgres_fdw",
    "sqlite_fdw",
    "pg_duckdb",
    "pg_clickhouse",
    "mysql_fdw",
    "fuzzystrmatch",  # REQ-2281: the pg engine's fuzzy entity matching (levenshtein)
}
if sys.platform != "win32":
    REQUIRED |= {"plpython3u"}  # REQ-1494: the pg engine's fake functions; not built for Windows

# Libraries preloaded before their extension is created.
PRELOAD = ("pg_duckdb", "pg_analytics")


def preload_sql(libraries: list[str]) -> str:
    """The ALTER SYSTEM that preloads ``libraries``: one quoted literal per library.

    shared_preload_libraries is a GUC_LIST_QUOTE list, so a single 'a,b' literal is stored as the
    one library name "a,b" (dry run 46744098356: FATAL: could not access file
    "pg_duckdb,pg_analytics")."""
    listed = ", ".join(f"'{lib}'" for lib in libraries)
    return f"ALTER SYSTEM SET shared_preload_libraries = {listed};"


# Extensions created in a schema of their own. pg_analytics (paradedb, a supabase-wrappers FDW set)
# names its Parquet handler parquet_fdw_handler(), the function parquet_fdw creates: in one schema
# the second CREATE EXTENSION fails (dry run 47841488112, every darwin bundle: "ERROR: function
# parquet_fdw_handler() is already a member of extension "parquet_fdw""). Functions are
# schema-scoped, so each keeps its own; pg_analytics is not relocatable but its control file names
# no schema, so CREATE EXTENSION ... SCHEMA places it. Its install SQL qualifies no schema, and it
# picks its FDW by the handler's bare proname (src/fdw/handler.rs), so any schema serves (and
# parquet_fdw's handler is built under another name, scripts/ci/build_pg_extensions.sh). The
# schema may not be named pg_analytics: Postgres reserves the pg_ prefix ("unacceptable schema
# name", dry run 47962297710, all eight pg_analytics bundles) (REQ-898). The same placement as the
# product's (provisa/pg_extensions/external_install.py), held equal by a unit test: on Windows this
# runs without the product's dependencies.
OWN_SCHEMA = {"pg_analytics": "analytics"}


def create_sql(key: str) -> str:
    """The CREATE EXTENSION for ``key``: into its own schema when it is in OWN_SCHEMA."""
    if key in OWN_SCHEMA:
        schema = OWN_SCHEMA[key]
        return (
            f"CREATE SCHEMA IF NOT EXISTS {schema}; "
            f"CREATE EXTENSION IF NOT EXISTS {key} SCHEMA {schema} CASCADE;"
        )
    return f"CREATE EXTENSION IF NOT EXISTS {key} CASCADE;"


# The repository root: the smoke runs Provisa's own fake functions and interpreter linking.
_REPO = Path(__file__).resolve().parents[2]


class PlainServer:
    """A PostgreSQL started from a plain install (initdb + pg_ctl on a private socket directory),
    answering the calls of pgserver's server this smoke makes."""

    def __init__(self, pginstall: Path, base: str) -> None:
        self.bin = pginstall / "bin"
        self.base = Path(base)
        self.data = self.base / "data"
        self.sock = Path(tempfile.mkdtemp(prefix="pgsock_"))
        if not self.data.exists():
            self._run("initdb", "-D", str(self.data), "-U", "postgres", "--auth=trust")
        self._run(
            "pg_ctl",
            "-D",
            str(self.data),
            "-w",
            "-l",
            str(self.base / "server.log"),
            "-o",
            f"-k {self.sock} -c listen_addresses=''",
            "start",
        )

    def _run(self, tool: str, *args: str) -> None:
        done = subprocess.run(  # noqa: S603
            [str(self.bin / tool), *args], capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            log = self.base / "server.log"
            tail = log.read_text()[-4000:] if log.exists() else ""
            raise RuntimeError(f"{tool} failed: {done.stdout}{done.stderr}{tail}")

    def get_uri(self) -> str:
        return f"postgresql://postgres@/postgres?host={self.sock}"

    def psql(self, sql: str) -> str:
        done = subprocess.run(  # noqa: S603
            [str(self.bin / "psql"), "-X", self.get_uri()],
            input=sql,
            capture_output=True,
            text=True,
            check=False,
        )
        # psql reports an SQL error on stderr only: pass it on, as pgserver's psql does, so a
        # failed CREATE EXTENSION names its reason in the log (dry run 47841488112: the plain
        # darwin-*-pg17 runs said only "did not register it").
        sys.stderr.write(done.stderr)
        return done.stdout

    def cleanup(self) -> None:
        self._run("pg_ctl", "-D", str(self.data), "-w", "-m", "fast", "stop")


def _link_plpython(dl: Path) -> str:
    """REQ-1494: link this interpreter beside plpython3 as staging does, and give the postmaster
    its environment and a fake key; returns the key's hex."""
    sys.path.insert(0, str(_REPO))
    from provisa.fakes.digest import fingerprint
    from provisa.pg_extensions.staging import link_interpreter, plpython_environment

    link_interpreter(dl, sys.platform)
    os.environ.update(plpython_environment())
    key = secrets.token_bytes(32)
    key_dir = Path(tempfile.mkdtemp(prefix="smoke_fake_keys_"))
    (key_dir / f"{fingerprint(key)}.key").write_text(key.hex())
    os.environ["PROVISA_FAKE_KEY_DIR"] = str(key_dir)
    return key.hex()


def _fake_functions_compute(db: Any, key_hex: str) -> list[str]:
    """The fake functions run on the bundle's PL/Python and agree with the embedded engine."""
    from provisa.fakes.digest import definition_hash, digest, fingerprint
    from provisa.fakes.duckdb_functions import fake_method
    from provisa.fakes.pg_functions import FUNCTIONS_SQL

    key = bytes.fromhex(key_hex)
    db.psql(FUNCTIONS_SQL)
    d = digest(key, "ann@example.com")
    h = definition_hash("email", {}, None, "varchar")
    out = db.psql(
        f"SELECT provisa_digest('{fingerprint(key)}', 'ann@example.com') || '|' || "
        f"provisa_fake_method('email', '{{}}', {d}, {h})"
    )
    want = f"{d}|{fake_method('email', '{}', d, h)}"
    if want in out:
        print("  OK   plpython3u fake functions")
        return []
    print(f"  FAIL plpython3u fake functions: wanted {want}, got:\n{out}")
    return ["plpython3u: the fake functions did not compute as the embedded engine does"]


def _postgres_fdw_reads(db: Any, pg: Path) -> list[str]:
    """A foreign table over this same server: postgres_fdw opens a libpq connection, so the read
    proves the libpq the bundle ships is the one that loads (the build's own libpq is moved away
    before this runs in CI)."""
    # A Unix server is reached on its socket directory (?host=), a Windows one over TCP.
    uri = urlparse(db.get_uri())
    query = parse_qs(uri.query)
    if "host" in query:
        where = f"host '{query['host'][0]}'"
    else:
        where = f"host '{uri.hostname}', port '{uri.port}'"
    sql = (
        "CREATE TABLE smoke_src(id int); INSERT INTO smoke_src VALUES (1),(2),(3);"
        f"CREATE SERVER smoke_rem FOREIGN DATA WRAPPER postgres_fdw "
        f"OPTIONS ({where}, dbname 'postgres');"
        "CREATE USER MAPPING FOR CURRENT_USER SERVER smoke_rem OPTIONS (user 'postgres');"
        "CREATE FOREIGN TABLE smoke_ft(id int) SERVER smoke_rem OPTIONS (table_name 'smoke_src');"
        "SELECT 'fdw-sum=' || sum(id) FROM smoke_ft;"
    )
    # The client directly rather than the server's psql(), which drops stderr: a failed read
    # names why.
    client = pg / "bin" / ("psql.exe" if sys.platform == "win32" else "psql")
    done = subprocess.run(  # noqa: S603
        [str(client), "-v", "ON_ERROR_STOP=1", db.get_uri()],
        input=sql,
        capture_output=True,
        text=True,
        check=False,
    )
    out = done.stdout + done.stderr
    if "fdw-sum=6" in out:
        print("  OK   postgres_fdw foreign-table read")
        return []
    print(f"  FAIL postgres_fdw foreign-table read:\n{out}")
    return ["postgres_fdw: foreign-table read failed"]


# CVE-2026-111497: the first DuckDB whose vendored Brotli has the fixed decoder.
FIXED_DUCKDB = (2, 0, 1)
# What pg_duckdb's DuckDB must hold linked in: one it does not would be downloaded at run time.
LINKED_IN = {"avro", "httpfs", "iceberg", "icu", "json", "parquet"}


def pg_duckdb_faults(version: str, linked: str) -> list[str]:
    """What is wrong with the DuckDB pg_duckdb embeds: its version, and the extensions linked in."""
    faults = []
    if tuple(int(n) for n in version.removeprefix("v").split(".")) < FIXED_DUCKDB:
        faults.append(f"pg_duckdb: DuckDB {version} has the unfixed Brotli decoder")
    missing = LINKED_IN - set(linked.split(","))
    if missing:
        faults.append(f"pg_duckdb: not linked in: {sorted(missing)}")
    return faults


def _embedded_duckdb(db: Any) -> list[str]:
    """Reads the version and the linked-in extensions of the DuckDB pg_duckdb embeds."""
    out = db.psql(
        "SELECT * FROM duckdb.query($$SELECT concat('duckdb=', library_version, ' linked=', "
        "(SELECT string_agg(extension_name, ',') FROM duckdb_extensions() "
        "WHERE install_mode = 'STATICALLY_LINKED'), ';') AS answer FROM pragma_version()$$)"
    )
    found = re.search(r"duckdb=(\S+) linked=([^;]*);", out)
    if found is None:
        return [f"pg_duckdb: its DuckDB did not answer: {out}"]
    print(f"  pg_duckdb's DuckDB {found[1]}, linked in: {found[2]}")
    return pg_duckdb_faults(found[1], found[2])


# How each Parquet reader of a bundle opens a file: the statements, {t} a name of its own.
PARQUET_READERS = {
    "parquet_fdw": "CREATE SERVER {t}_s FOREIGN DATA WRAPPER parquet_fdw;"
    "CREATE FOREIGN TABLE {t}(id int, v text) SERVER {t}_s OPTIONS (filename '{path}');",
    "parquet_s3_fdw": "CREATE SERVER {t}_s FOREIGN DATA WRAPPER parquet_s3_fdw;"
    "CREATE USER MAPPING FOR CURRENT_USER SERVER {t}_s;"
    "CREATE FOREIGN TABLE {t}(id int, v text) SERVER {t}_s OPTIONS (filename '{path}');",
    "pg_analytics": "CREATE FOREIGN DATA WRAPPER {t}_w HANDLER analytics.parquet_fdw_handler "
    "VALIDATOR analytics.parquet_fdw_validator;"
    "CREATE SERVER {t}_s FOREIGN DATA WRAPPER {t}_w;"
    "CREATE FOREIGN TABLE {t}(id int, v text) SERVER {t}_s OPTIONS (files '{path}');",
}


def _parquet_reads(db: Any, created: list[str], base: str) -> list[str]:
    """Every Parquet reader of the bundle reads an ordinary Zstandard and an ordinary Brotli file,
    both written by pg_duckdb."""
    failures = []
    for codec in ("zstd", "brotli"):
        path = f"{base}/smoke_{codec}.parquet"
        db.psql(
            f"COPY (SELECT 7::int AS id, 'x'::text AS v) TO '{path}' "
            f"(FORMAT parquet, COMPRESSION {codec});"
        )
        held = db.psql(
            "SELECT * FROM duckdb.query($$SELECT concat('codec=', compression) AS answer "
            f"FROM parquet_metadata('{path}')$$)"
        )
        if f"codec={codec.upper()}" not in held:
            failures.append(f"pg_duckdb: wrote no {codec} Parquet file: {held}")
            continue
        reads = {
            "pg_duckdb": "SELECT * FROM duckdb.query($$SELECT concat('got=', id, v) AS answer "
            f"FROM read_parquet('{path}')$$);"
        }
        for reader, opening in PARQUET_READERS.items():
            if reader in created:
                t = f"smoke_{reader.removeprefix('pg_')}_{codec}"
                reads[reader] = (
                    opening.format(t=t, path=path) + f"SELECT 'got=' || id || v FROM {t};"
                )
        for reader, sql in reads.items():
            out = db.psql(sql)
            if "got=7x" in out:
                print(f"  OK   {reader} reads a {codec} Parquet file")
            else:
                print(f"  FAIL {reader} reading a {codec} Parquet file:\n{out}")
                failures.append(f"{reader}: did not read a {codec} Parquet file")
    return failures


def _install_dirs(pg: Path) -> tuple[Path, Path]:
    """The module and extension directories of an install: lib/postgresql/ and
    share/postgresql/extension/ on Unix, lib/ and share/extension/ on Windows."""
    dl = pg / "lib" / "postgresql"
    if not dl.is_dir():
        dl = pg / "lib"
    de = pg / "share" / "postgresql" / "extension"
    if not de.is_dir():
        de = pg / "share" / "extension"
    return dl, de


def main(bundle: Path, pginstall: Path | None, required: set[str]) -> int:
    manifest = json.loads((bundle / "manifest.json").read_text())
    keys = {a["key"] for a in manifest["artifacts"]}
    # The external installer refuses a file whose checksum does not match its row, so a stale row
    # ships a bundle that cannot be installed (0.1.1: relocation rewrote files after their rows).
    stale = [
        a["file"]
        for a in manifest["artifacts"]
        if hashlib.sha256((bundle / a["file"]).read_bytes()).hexdigest() != a["sha256"]
    ]
    if stale:
        print("SMOKE FAILED: manifest checksums do not match the files:", *stale, sep="\n  ")
        return 1

    get_server: Callable[[str], Any]
    if pginstall is None:
        import pixeltable_pgserver as pgserver

        pg = Path(pgserver.__file__).parent / "pginstall"
        get_server = pgserver.get_server
    else:
        pg = pginstall

        def get_server(base: str) -> PlainServer:
            return PlainServer(pg, base)

    dl, de = _install_dirs(pg)
    suffix = next(s for s in ("dylib", "dll", "so") if (dl / f"plpgsql.{s}").exists())

    for so in (bundle / "lib").glob(f"*.{suffix}"):
        shutil.copy(so, dl / so.name)
        if so.stem == "pg_duckdb" and sys.platform == "darwin":
            subprocess.run(
                ["install_name_tool", "-add_rpath", "@loader_path", str(dl / so.name)],
                stderr=subprocess.DEVNULL,
            )  # sibling libduckdb  # noqa: S603,S607
    for f in (bundle / "share" / "extension").glob("*"):
        shutil.copy(f, de / f.name)

    key_hex = _link_plpython(dl) if "plpython3u" in keys else None

    base = tempfile.mkdtemp(prefix="smoke_pg_ext_")
    db = get_server(base)
    # pg_duckdb (and every PRELOAD library the bundle ships) is preloaded before CREATE EXTENSION.
    preload = [lib for lib in PRELOAD if (bundle / "lib" / f"{lib}.{suffix}").exists()]
    if preload:
        db.psql(preload_sql(preload))
        db.cleanup()
        db = get_server(base)

    # Every extension the bundle ships a control file for. Support libraries (libduckdb, libpq)
    # ship in the bundle but are not CREATE-able.
    created = sorted(f.stem for f in (bundle / "share" / "extension").glob("*.control"))
    failures = []
    for key in created:
        # psql does NOT raise on an SQL error: verify the load via pg_extension, not the return.
        db.psql(create_sql(key))
        loaded = key in db.psql(f"SELECT extname FROM pg_extension WHERE extname = '{key}'")
        extra = ""
        if loaded and key == "pg_duckdb":
            has_iceberg = "iceberg_scan" in db.psql(
                "SELECT proname FROM pg_proc WHERE proname = 'iceberg_scan'"
            )
            failures += _embedded_duckdb(db)
            extra = f" (iceberg_scan: {'yes' if has_iceberg else 'NO'})"
            if not has_iceberg:
                loaded = False
        if loaded:
            print(f"  OK   {key}{extra}")
        else:
            print(f"  FAIL {key}: CREATE EXTENSION did not register it")
            failures.append(f"{key}: did not load")

    if key_hex is not None and not any(f.startswith("plpython3u") for f in failures):
        failures += _fake_functions_compute(db, key_hex)

    if "postgres_fdw" in created and not any(f.startswith("postgres_fdw") for f in failures):
        failures += _postgres_fdw_reads(db, pg)

    if "pg_duckdb" in created and not any(f.endswith("did not load") for f in failures):
        failures += _parquet_reads(db, created, base)

    missing = required - set(created)
    if missing:
        failures.append(f"required members missing from bundle: {sorted(missing)}")
    if failures:
        print("SMOKE FAILED:", *failures, sep="\n  ")
        return 1
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--pginstall", type=Path, help="a plain PostgreSQL install, not pgserver's")
    parser.add_argument(
        "--require",
        action="append",
        help="an extension that must ship (repeatable; default: the core set)",
    )
    args = parser.parse_args()
    raise SystemExit(
        main(args.bundle, args.pginstall, set(args.require) if args.require else REQUIRED)
    )
