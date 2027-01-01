# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e2f17-c94a-4d03-a6e1-2f7c90b4d851
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A dev-mode code source read by each federation engine through its pgwire sidecar (REQ-2267
part 3): each engine's attach dials the sidecar where engines reach it, in plain PostgreSQL, naming
the schemas the source's tables are registered under; the schema build names each dev-mode source
to the engine's attach connectors, stopping a sidecar whose code changed; and the engine's catalog
of a source goes when its sidecar stops for good. A real DuckDB attach of a running sidecar is in
tests/unit/test_code_pgwire_sidecar.py."""

# Requirements: REQ-2267
from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.codesource import attach, pgwire_sidecar
from provisa.federation import codehost_connectors
from provisa.federation.clickhouse_connectors import ClickHouseCodeHostConnector
from provisa.federation.codehost_connectors import (
    DevSource,
    DuckDBCodeHostConnector,
    PgCodeHostConnector,
)
from provisa.federation.trino_connectors import TrinoCodeHostConnector

pytestmark = pytest.mark.unit

#: The built step itself, before the fixture below stands it in.
_real_prepare_built = attach._prepare_built

_PREPARED = SimpleNamespace(
    org_id="acme", source_id="scores-src", content_hash="h1", reads_with="account-a", remote=None
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """No source named for any engine, a sidecar resolver that records what it was asked for, and
    the bound organisation."""
    asked: list = []

    def _resolver(prepared, _source_type):
        asked.append(prepared)
        return ("host.docker.internal", 15433)

    monkeypatch.setattr(codehost_connectors, "_PREPARED", {})
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr(codehost_connectors, "_sidecar", _resolver)
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})
    return asked


def _source(mapping=None):
    return SimpleNamespace(
        id="scores-src",
        type=SimpleNamespace(value="python"),
        mapping={"mode": "dev"} if mapping is None else mapping,
        schema_name="default",
        catalog="org_acme__scores_src",
    )


def _named(connector):
    connector.remember_dev("acme", {"scores-src": DevSource(_PREPARED, "default,ml")})


# -- each engine's attach ------------------------------------------------------------------------


def test_duckdb_attaches_a_dev_sources_sidecar_in_plain_postgresql(isolated):
    connector = DuckDBCodeHostConnector("python")
    _named(connector)
    details = connector.details(_source())
    assert details["raw_alias"] == "_src_scores-src"
    assert details["attach"] == (
        "ATTACH 'host=host.docker.internal port=15433 dbname=code user=provisa sslmode=disable "
        "options=''-c provisa.schemas=default,ml''' AS \"_src_scores-src\" (TYPE postgres, "
        "READ_ONLY)"
    )
    assert isolated == [_PREPARED]  # the attach started (or found) the sidecar of its code


def test_a_source_that_names_no_mode_is_dev_and_attached_through_its_sidecar(isolated):
    connector = DuckDBCodeHostConnector("python")
    _named(connector)
    assert "sslmode=disable" in connector.details(_source(mapping={}))["attach"]


def test_a_dev_source_the_schema_build_has_not_named_is_refused_by_name(isolated):
    with pytest.raises(RuntimeError, match="has not named it for the duckdb engine yet"):
        DuckDBCodeHostConnector("python").details(_source())
    assert isolated == []  # no sidecar started for it


def test_trino_attaches_a_dev_sources_sidecar_through_its_postgresql_connector(isolated):
    connector = TrinoCodeHostConnector("python")
    assert connector.details(_source()) == {}  # no catalog before the schema build names it
    assert isolated == []
    _named(connector)
    details = connector.details(_source())
    assert details["connection-url"] == (
        "jdbc:postgresql://host.docker.internal:15433/code?sslmode=disable"
        "&options=-c%20provisa.schemas%3Ddefault%2Cml"
    )
    assert details["connection-user"] == "provisa"
    assert details["case-insensitive-name-matching"] == "true"


def test_a_postgres_engine_attaches_a_dev_sources_sidecar_through_postgres_fdw(isolated):
    connector = PgCodeHostConnector("python")
    _named(connector)
    details = connector.details(_source())
    server = details["server"]
    assert (
        f'CREATE SERVER IF NOT EXISTS "{server}" FOREIGN DATA WRAPPER postgres_fdw OPTIONS '
        "(host 'host.docker.internal', port '15433', dbname 'code', sslmode 'disable', "
        "options '-c provisa.schemas=default,ml')"
    ) in details["attach_ddl"]
    assert details["attach_ddl"][-1] == (
        f'IMPORT FOREIGN SCHEMA "default" FROM SERVER "{server}" INTO "{details["local_schema"]}"'
    )
    # Its foreign tables are never ANALYZEd: the host does not answer pg_relation_size.
    assert details["never_analyzed"] is True
    # Where it dials: a server left by an earlier process, at another port, is pointed here.
    assert details["endpoint"] == "host.docker.internal:15433"


def test_clickhouse_mounts_a_dev_sources_sidecar_through_its_postgresql_engine(isolated):
    # Its PostgreSQL engine sends no options, so it names no schema: it mounts the sidecar's
    # public schema, where the sidecar serves every function of its one source.
    connector = ClickHouseCodeHostConnector("python")
    _named(connector)
    details = connector.details(_source())
    # The engine the runtime creates the database at the live-view schema with (REQ-2267).
    assert details.pop("database_engine").sql(dialect="clickhouse") == (
        "PostgreSQL('host.docker.internal:15433', 'code', 'provisa', '', 'public')"
    )
    assert details == {
        "attach_ddl": [
            'CREATE DATABASE IF NOT EXISTS "ch_org_acme__scores_src" ENGINE=PostgreSQL('
            "'host.docker.internal:15433', 'code', 'provisa', '', 'public')"
        ],
        "local_schema": "ch_org_acme__scores_src",
        # REQ-2267: attach_source uses this flag to create the DATABASE at the live-view-schema
        # path and skip the VIEW wrapper that prevents _nf_ parameter pushdown in ClickHouse JOINs.
        "is_code_source": True,
        # Where it dials: a database left by an earlier process, at another port, is made again.
        "endpoint": "host.docker.internal:15433",
    }
    assert isolated == [_PREPARED]  # the attach started (or found) the sidecar of its code


def test_clickhouse_attaches_no_built_source_and_refuses_one_by_name(isolated):
    connector = ClickHouseCodeHostConnector("python")
    built = _source(mapping={"mode": "built", "remote": {"host": "gpu.box", "port": 7443}})
    assert connector.attaches(_source()) and not connector.attaches(built)
    with pytest.raises(ValueError, match="ClickHouse cannot present the TLS identity"):
        connector.details(built)
    assert isolated == []
    # Every other engine attaches a built source's host.
    for other in (DuckDBCodeHostConnector, PgCodeHostConnector, TrinoCodeHostConnector):
        assert other("python").attaches(built)


def test_a_postgres_engine_sharing_no_directory_attaches_a_dev_sources_sidecar(
    isolated, monkeypatch
):
    # REQ-2267: the identity directory is a built host's need; a dev source's sidecar has none.
    monkeypatch.delenv(codehost_connectors.PG_FILES_ENV, raising=False)
    monkeypatch.delenv(codehost_connectors.PG_FILES_AT_ENV, raising=False)
    connector = PgCodeHostConnector("python")
    _named(connector)
    details = connector.details(_source())
    assert any("sslmode 'disable'" in ddl for ddl in details["attach_ddl"])
    assert isolated == [_PREPARED]


async def test_a_postgres_engine_sharing_no_directory_offers_the_dev_attach(monkeypatch):
    monkeypatch.delenv(codehost_connectors.PG_FILES_ENV, raising=False)
    monkeypatch.delenv(codehost_connectors.PG_FILES_AT_ENV, raising=False)

    async def _fetch(_sql):
        return [(1,)]

    assert (await PgCodeHostConnector("python").probe(_fetch)).available


def test_a_built_source_keeps_its_hosts_tls_attach(isolated, tmp_path):
    connector = DuckDBCodeHostConnector("python")
    _named(connector)
    connector.remember(
        "acme",
        codehost_connectors.Prepared(
            certificate=f"{tmp_path}/acme.crt",
            key=f"{tmp_path}/acme.key",
            key_der=f"{tmp_path}/acme.pk8",
            roots={"scores-src": f"{tmp_path}/root.crt"},
            schemas={"scores-src": "default"},
        ),
    )
    built = {"mode": "built", "remote": {"host": "gpu.box", "port": 7443}}
    attach_sql = connector.details(_source(mapping=built))["attach"]
    assert "host=gpu.box port=7443" in attach_sql and "sslmode=verify-ca" in attach_sql
    assert isolated == []  # a built source has no sidecar


def test_the_sidecar_module_is_how_an_engine_starts_a_sidecar(monkeypatch):
    # pgwire_sidecar registers its resolver at import: the attach starts the sidecar through it.
    monkeypatch.setattr(codehost_connectors, "_sidecar", None)
    with pytest.raises(RuntimeError, match="pgwire_sidecar has not been imported"):
        codehost_connectors.sidecar_endpoint(_PREPARED, "python")
    pgwire_sidecar._register_engine_endpoint()  # what its import runs
    assert codehost_connectors._sidecar is pgwire_sidecar._engine_endpoint


# -- the schema build ----------------------------------------------------------------------------


_TABLES = [
    {"id": 1, "source_id": "scores-src", "schema_name": "ml", "table_name": "scores"},
    {"id": 2, "source_id": "scores-src", "schema_name": "default", "table_name": "runs"},
    {"id": 3, "source_id": "idle-src", "schema_name": "default", "table_name": "x"},
]


def _row(source_id: str, mode: str) -> dict:
    return {"id": source_id, "type": "python", "password_ref": "", "mapping": {"mode": mode}}


def _state(connector, registered: list):
    return SimpleNamespace(
        # ``sources`` rows as the schema build reads them (model_reload.registered_source_rows).
        runtime_sources={
            "scores-src": _row("scores-src", "dev"),
            "unregistered-src": _row("unregistered-src", "dev"),
            "built-src": _row("built-src", "built"),
        },
        tables=_TABLES,
        source_catalogs={"scores-src": "org_acme__scores_src"},
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(scan_connectors={"python": connector}),
            register_source=lambda source, password, catalog_name, made_at: registered.append(
                (source.id, catalog_name)
            ),
            drop_source=lambda source_id, catalog_name: registered.append(
                ("dropped", source_id, catalog_name)
            ),
        ),
        _active_runtime=lambda: SimpleNamespace(runtime_sources_at=1),
    )


@pytest.fixture
def prepared_code(monkeypatch):
    """The code each dev-mode source is prepared to, by source; and the sources retired."""
    hashes = {"scores-src": "h2"}
    retired: list = []

    async def _context_for(_state):
        return "ctx"

    async def _prepare(source_id, source_type, mapping, ctx):
        assert (source_type, ctx) == ("python", "ctx")
        return SimpleNamespace(
            org_id="acme", source_id=source_id, content_hash=hashes[source_id], remote=None
        )

    def _retire(prepared):
        retired.append((prepared.source_id, prepared.content_hash))
        return False

    monkeypatch.setattr("provisa.codesource.source.context_for", _context_for)
    monkeypatch.setattr("provisa.codesource.source.prepare", _prepare)

    async def _built(_state):
        """A built source's identity is written by its own step (tests/unit/test_code_attach.py)."""

    monkeypatch.setattr(pgwire_sidecar, "retire_changed", _retire)
    monkeypatch.setattr(attach, "_prepare_built", _built)
    return retired


async def test_the_schema_build_names_each_dev_source_with_its_code_and_schemas(prepared_code):
    connector = DuckDBCodeHostConnector("python")
    registered: list = []
    await attach.prepare(_state(connector, registered))
    named = connector.dev_source("scores-src")
    assert named.schemas == "default,ml"
    assert named.prepared.content_hash == "h2"
    # A source with no registered table has nothing to attach; a built one is not a sidecar's.
    assert not connector.dev_ready("unregistered-src")
    assert not connector.dev_ready("built-src")
    # A sidecar serving other code than the source's now is stopped before the engine is told.
    assert prepared_code == [("scores-src", "h2")]
    assert registered == []  # DuckDB attaches at its next read; it has no catalog to create


async def test_the_schema_build_creates_trinos_catalog_of_each_dev_source(prepared_code):
    connector = TrinoCodeHostConnector("python")
    registered: list = []
    await attach.prepare(_state(connector, registered))
    assert connector.dev_ready("scores-src")
    assert registered == [("scores-src", "org_acme__scores_src")]


async def test_a_sidecar_stopped_for_good_drops_the_engines_catalog_of_it(prepared_code):
    connector = DuckDBCodeHostConnector("python")
    registered: list = []
    state = _state(connector, registered)
    await attach.prepare(state)
    await attach.prepare(state)  # a rebuild names its listener again: still one
    assert len(pgwire_sidecar._listeners) == 1
    pgwire_sidecar._stopped([("acme", "prod", "scores-src")])
    assert registered == [("dropped", "scores-src", "org_acme__scores_src")]
    # A deleted source's catalog was dropped with it: there is nothing left to drop.
    pgwire_sidecar._stopped([("acme", "prod", "deleted-src")])
    assert registered == [("dropped", "scores-src", "org_acme__scores_src")]


async def test_the_schema_build_names_dev_sources_to_clickhouse_and_writes_no_built_identity(
    prepared_code, monkeypatch
):
    async def _never(*_a):
        raise AssertionError("an identity written for an engine that presents none")

    monkeypatch.setattr("provisa.codesource.remote_sources.identity", _never)
    connector = ClickHouseCodeHostConnector("python")
    registered: list = []
    await attach._prepare_dev(_state(connector, registered))
    assert connector.dev_source("scores-src").schemas == "default,ml"
    await _real_prepare_built(_state(connector, registered))
    assert not connector.ready()  # no identity written: its built source is landed


async def test_a_sidecar_stopped_for_good_drops_clickhouses_database_of_it(prepared_code):
    connector = ClickHouseCodeHostConnector("python")
    registered: list = []
    state = _state(connector, registered)
    # REQ-2267: ClickHouse has no named catalog directory; _drop_on_engine forwards source id only.
    del state.source_catalogs
    await attach.prepare(state)
    pgwire_sidecar._stopped([("acme", "prod", "scores-src")])
    assert registered == [("dropped", "scores-src", None)]


async def test_no_dev_source_on_an_engine_with_no_code_host_attach_is_prepared(monkeypatch):
    async def _never(*_a):
        raise AssertionError("prepared for an engine that cannot attach it")

    monkeypatch.setattr("provisa.codesource.source.prepare", _never)
    state = _state(None, [])
    state.federation_engine.engine.scan_connectors = {}
    await attach.prepare(state)
    assert pgwire_sidecar._listeners == {}
