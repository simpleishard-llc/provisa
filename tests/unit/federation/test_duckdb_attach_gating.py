# Copyright (c) 2026 Kenneth Stott
# Canary: f8b0cd0f-aaea-40fa-9c08-44cee3dc7e37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1142 (Amended 2026-11-06, ATTACHABLE MEANS STAGED; NOT ATTACHABLE MEANS REPLICA): on a
staged extension directory the DuckDB engine counts a connector attachable only when every
extension its way of reaching needs is staged for the running DuckDB version and platform, read
from the staged extensions' manifest. A source it cannot read in place is a replica wherever
Provisa lands it; it is unreachable only when no reader in the deployment can read it, and that is
shown when it is added, naming what is missing. REQ-1998 (Amended 2026-11-06, MOTHERDUCK IS A
REPLICA WHERE IT CANNOT ATTACH; MOTHERDUCK LANDS THROUGH ITS POSTGRES ENDPOINT): where its extension
does not load a MotherDuck source, and a Google Sheets source (gsheets has no 2.0 build), is a replica, landed by
its per-type reader (MotherDuck's Postgres endpoint, the Sheets API)."""

# Requirements: REQ-1142, REQ-1998

from __future__ import annotations

import json
import types
import zipfile
from pathlib import Path

import duckdb
import pytest

from provisa.federation import duckdb_extensions
from provisa.federation.duckdb_extensions import (
    CORE_EXTENSIONS,
    EXT_PACKAGE_RELEASE,
    MANIFEST,
    StagedManifestMissing,
    stage_wheels,
    staged_extensions,
)
from provisa.federation.engine import UnreachableSource, build_engine

#: What the embedded extra stages, by platform (provisa-duckdb-ext's parts, Provisa's patched
#: postgres_scanner among them).
_CORE = ("postgres_scanner", "httpfs", "sqlite_scanner", "iceberg", "azure", "delta", "avro")
_LINUX = (*_CORE, "bigquery", "mssql", "snowflake", "crypto")
_MACOS = (*_LINUX, "firebird")
_WINDOWS = (*_CORE, "airport", "mssql", "snowflake", "crypto")


def _version_platform() -> tuple[str, str]:
    con = duckdb.connect()
    try:
        return (
            con.execute("SELECT version()").fetchall()[0][0],
            con.execute("PRAGMA platform").fetchall()[0][0],
        )
    finally:
        con.close()


def _staged(tmp_path, monkeypatch, extensions) -> None:
    """An extension directory staged with ``extensions`` for the running DuckDB and platform."""
    ver, plat = _version_platform()
    where = tmp_path / "ext" / ver / plat
    where.mkdir(parents=True)
    (where / MANIFEST).write_text(
        json.dumps({"duckdb": ver, "platform": plat, "extensions": sorted(extensions)})
    )
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path / "ext"))


def _source(source_type: str, **fields):
    from provisa.core.models import Source

    base = {"id": f"s-{source_type}", "type": source_type, "host": "h", "port": 1}
    base.update(fields)
    return Source.model_validate(base)


# --- the manifest ---------------------------------------------------------------------------


def _fake_bundle(tmp_path, names) -> list[Path]:
    """The wheel the package index serves: a part with ``names`` and every required extension."""
    ver, plat = _version_platform()
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    prefix = f"provisa_duckdb_ext/_ext/{ver}/{plat}"
    qf = f"{prefix}/repositories/query_farm"
    part = wheels / "provisa_duckdb_ext-0.3.0.1-py3-none-any.whl"
    with zipfile.ZipFile(part, "w") as wheel:
        for name in (*CORE_EXTENSIONS, *names):
            wheel.writestr(f"{prefix}/{name}.duckdb_extension", "X")
            wheel.writestr(f"{prefix}/{name}.duckdb_extension.info", "I")
        for name in ("crypto", "airport"):
            wheel.writestr(f"{qf}/{name}.duckdb_extension", "X")
            wheel.writestr(f"{qf}/{name}.duckdb_extension.info", "I")
        wheel.writestr(f"{qf}/query_farm.duckdb_extension.repo.json", "{}")
        provisa = f"provisa_duckdb_ext/_ext/{ver}/{plat}/repositories/provisa"
        wheel.writestr(f"{provisa}/postgres_scanner.duckdb_extension", "X")
        wheel.writestr(f"{provisa}/postgres_scanner.duckdb_extension.info", "I")
        wheel.writestr(f"{provisa}/provisa.duckdb_extension.repo.json", "{}")
    return [part]


def test_staging_writes_the_manifest_of_what_it_staged(tmp_path):
    target = stage_wheels(_fake_bundle(tmp_path, ("mssql", "mongo")), tmp_path / "staged")
    ver, plat = _version_platform()
    manifest = json.loads((target / ver / plat / MANIFEST).read_text())
    assert manifest == {
        "duckdb": ver,
        "platform": plat,
        "release": EXT_PACKAGE_RELEASE,
        "extensions": sorted(
            {*CORE_EXTENSIONS, "mssql", "mongo", "crypto", "airport", "postgres_scanner"}
        ),
    }


def test_the_manifest_is_what_is_read_for_the_running_duckdb(tmp_path, monkeypatch):
    _staged(tmp_path, monkeypatch, ("postgres_scanner", "mssql"))
    assert staged_extensions() == frozenset({"postgres", "postgres_scanner", "mssql"})


def test_no_staged_directory_is_duckdbs_own_install_path(monkeypatch):
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    assert staged_extensions() is None


def test_a_staged_directory_without_a_manifest_is_refused_by_name(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path / "empty"))
    with pytest.raises(StagedManifestMissing, match=MANIFEST):
        staged_extensions()


# --- staged: attaches -----------------------------------------------------------------------


def test_a_staged_extension_attaches(tmp_path, monkeypatch):
    from provisa.federation.strategy import Strategy, federate

    _staged(tmp_path, monkeypatch, _LINUX)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("sqlserver") is None
    assert engine.connectors["sqlserver"].reads_in_place
    assert federate(_source("sqlserver"), engine) is Strategy.VIRTUAL


@pytest.mark.parametrize("staged", [False, True])
def test_mongodb_lands_on_a_duckdb_with_no_mongo_build(tmp_path, monkeypatch, staged):
    # mongo has no 2.0.1 build (NO_BUILD_FROM): Provisa's own reader lands a MongoDB source.
    from provisa.federation.strategy import Strategy, federate

    if staged:
        _staged(tmp_path, monkeypatch, _LINUX)
    else:
        monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("mongodb") is None
    assert not engine.connectors["mongodb"].reads_in_place
    assert federate(_source("mongodb"), engine) is Strategy.MATERIALIZED


def test_staged_means_every_way_the_extension_offers(tmp_path, monkeypatch):
    # postgres staged: the Postgres attach and every pgwire-bridge connector are attachable.
    _staged(tmp_path, monkeypatch, ("postgres_scanner",))
    engine = build_engine("duckdb")
    for source_type in ("postgresql", "sharepoint", "splunk", "files", "jira", "govdata"):
        assert engine.connectors[source_type].reads_in_place, source_type


def test_firebird_attaches_where_it_is_staged(tmp_path, monkeypatch):
    _staged(tmp_path, monkeypatch, _MACOS)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("firebird") is None
    assert engine.connectors["firebird"].reads_in_place


# --- not staged, landable: a replica ------------------------------------------------------------


def test_an_unstaged_extension_makes_a_landable_source_a_replica(tmp_path, monkeypatch):
    from provisa.federation.strategy import Strategy, federate

    _staged(tmp_path, monkeypatch, _WINDOWS)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("mongodb") is None
    assert not engine.connectors["mongodb"].reads_in_place
    assert federate(_source("mongodb"), engine) is Strategy.MATERIALIZED


def test_gsheets_has_no_build_for_this_duckdb_so_a_sheet_is_a_replica(tmp_path, monkeypatch):
    # REQ-1998: its replicas land through the Sheets API (events/sheets_reader.py).
    from provisa.federation.strategy import Strategy, federate

    _staged(tmp_path, monkeypatch, _MACOS)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("google_sheets") is None
    assert engine.reachable("google_sheets")
    assert not engine.connectors["google_sheets"].reads_in_place
    assert federate(_source("google_sheets", database="sheet-id"), engine) is (
        Strategy.MATERIALIZED
    )


# --- not staged, no reader: unreachable, shown when added ------------------------------


def test_firebird_on_linux_is_unreachable_naming_its_extension(tmp_path, monkeypatch):
    # Left out of the Linux bundle; its loader reads through the same extension, so no reader
    # lands it either.
    _staged(tmp_path, monkeypatch, _LINUX)
    engine = build_engine("duckdb")
    why = engine.unreachable_reason("firebird")
    assert why is not None and "firebird" in why
    assert "firebird" not in engine.connectors
    with pytest.raises(UnreachableSource, match="firebird"):
        engine.connector_for("firebird")


def test_firebird_with_provisas_own_driver_is_a_replica_where_it_is_not_staged(
    tmp_path, monkeypatch
):
    # provisa[firebird] installs a direct driver: it lands firebird where the extension is absent.
    from provisa.executor.drivers import registry
    from provisa.federation.strategy import Strategy, federate

    monkeypatch.setattr(registry, "available_drivers", lambda: {"firebird"})
    _staged(tmp_path, monkeypatch, _LINUX)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("firebird") is None
    assert not engine.connectors["firebird"].reads_in_place
    assert federate(_source("firebird"), engine) is Strategy.MATERIALIZED


def test_iceberg_needs_avro_staged_too(tmp_path, monkeypatch):
    _staged(tmp_path, monkeypatch, tuple(e for e in _LINUX if e != "avro"))
    engine = build_engine("duckdb")
    why = engine.unreachable_reason("iceberg")
    assert why is not None and "avro" in why


def test_an_unreachable_source_is_shown_when_added_naming_what_is_missing(tmp_path, monkeypatch):
    from provisa.api.admin.schema_common import engine_unreachable

    _staged(tmp_path, monkeypatch, _LINUX)
    state = types.SimpleNamespace(
        federation_engine=types.SimpleNamespace(engine=build_engine("duckdb"))
    )
    shown = engine_unreachable(state, "my-fdb", "firebird")
    assert shown is not None
    assert shown.success is False
    assert shown.code == "schema.source_unreachable"
    assert "firebird" in shown.message and "my-fdb" in shown.message
    assert engine_unreachable(state, "my-sheet", "google_sheets") is None  # REQ-1998: a replica
    assert engine_unreachable(state, "pg", "postgresql") is None  # staged: attaches
    assert engine_unreachable(state, "mongo-1", "mongodb") is None  # lands ...


def test_a_replica_source_is_added(tmp_path, monkeypatch):
    # ... and a source the engine cannot read in place but Provisa lands is added, a replica.
    from provisa.api.admin.schema_common import engine_unreachable

    _staged(tmp_path, monkeypatch, _WINDOWS)
    state = types.SimpleNamespace(
        federation_engine=types.SimpleNamespace(engine=build_engine("duckdb"))
    )
    assert engine_unreachable(state, "mongo-1", "mongodb") is None


# --- the server tier: DuckDB's own install path ----------------------------------------------


def test_with_no_staged_directory_every_extension_connector_stays(monkeypatch):
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    engine = build_engine("duckdb")
    for source_type in ("postgresql", "sqlserver", "firebird", "iceberg"):
        assert engine.unreachable_reason(source_type) is None, source_type
        assert engine.connectors[source_type].reads_in_place, source_type


def test_with_no_staged_list_a_sheet_on_duckdb_2_lands_through_the_sheets_reader(monkeypatch):
    # REQ-1998: gsheets has no 2.0 build (its download 404s), so with nothing staged or installed
    # the engine still materializes a sheet instead of sending it to read_gsheet.
    from provisa.federation.strategy import Strategy, federate

    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    monkeypatch.setattr(duckdb, "__version__", "2.0.0")
    assert staged_extensions() is None
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("google_sheets") is None
    assert not engine.connectors["google_sheets"].reads_in_place
    assert federate(_source("google_sheets", database="sheet-id"), engine) is (
        Strategy.MATERIALIZED
    )


def test_with_no_staged_list_a_sheet_attaches_on_a_duckdb_with_a_gsheets_build(monkeypatch):
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    monkeypatch.setattr(duckdb, "__version__", "1.5.5")
    engine = build_engine("duckdb")
    assert engine.connectors["google_sheets"].reads_in_place


# --- MotherDuck (REQ-1998: a replica where it cannot attach, landed through its Postgres endpoint) ---


@pytest.mark.parametrize("version", ["2.0.0", None])
def test_motherduck_is_a_replica_where_its_extension_does_not_load(tmp_path, monkeypatch, version):
    # A DuckDB its extension refuses (2.0.0), or a staged directory without the extension. Landed
    # through MotherDuck's Postgres endpoint (events/motherduck_reader.py), and nothing is loaded.
    from provisa.federation.connector_duckdb import DuckDBMotherDuckConnector
    from provisa.federation.strategy import Strategy, federate

    loaded: list[str] = []
    monkeypatch.setattr(duckdb_extensions, "load_extension", lambda con, ext: loaded.append(ext))
    if version is None:
        _staged(tmp_path, monkeypatch, _MACOS)
    else:
        monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
        monkeypatch.setattr(duckdb, "__version__", version)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("motherduck") is None
    source = _source("motherduck", password="t", database="db")
    connector = engine.connector_for_source(source)
    assert not isinstance(connector, DuckDBMotherDuckConnector)
    assert not connector.reads_in_place
    assert federate(source, engine) is Strategy.MATERIALIZED
    assert loaded == []


@pytest.mark.parametrize("staged", [False, True])
def test_motherduck_attaches_on_the_pinned_duckdb_where_its_extension_loads(
    tmp_path, monkeypatch, staged
):
    # MotherDuck supports 2.0.1 (engine_memory.MOTHERDUCK_LATEST_DUCKDB): read in place again.
    from provisa.federation.connector_duckdb import DuckDBMotherDuckConnector

    if staged:
        _staged(tmp_path, monkeypatch, _MACOS)
        ver, plat = _version_platform()
        (tmp_path / "ext" / ver / plat / "motherduck.duckdb_extension").write_text("X")
    else:
        monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    engine = build_engine("duckdb")
    assert engine.unreachable_reason("motherduck") is None
    assert isinstance(engine.connectors["motherduck"], DuckDBMotherDuckConnector)
