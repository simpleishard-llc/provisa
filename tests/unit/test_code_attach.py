# Copyright (c) 2026 Kenneth Stott
# Canary: 9d8b46ad-73a8-43c9-bfe8-1c5faeb38983
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built code host attached by the engine (REQ-2100): which code tables are attached rather
than landed; the organisation's identity written where each engine reads it, readable by that
engine alone; and each engine's attach of the host, which names those files and the schemas the
source's tables are registered under. A dev-mode source's tables are attached through its pgwire
sidecar (REQ-2267 part 3, tests/unit/test_code_sidecar_attach.py)."""

# Requirements: REQ-2100, REQ-2267
from __future__ import annotations

import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.codesource import attach, engine_identity
from provisa.codesource.remote import new_identity
from provisa.core.trino_catalog_files import TRINO_GID, TRINO_UID
from provisa.federation.codehost_connectors import (
    PG_FILES_AT_ENV,
    PG_FILES_ENV,
    DuckDBCodeHostConnector,
    PgCodeHostConnector,
    Prepared,
    postgres_shares_files,
)
from provisa.federation.trino_connectors import TrinoCodeHostConnector
from provisa.federation.connector_base import Mechanism
from provisa.federation.replica_address import ReplicaRoutes

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def nothing_prepared(monkeypatch):
    """Each test starts with no identity written for any engine."""
    from provisa.federation import codehost_connectors

    monkeypatch.setattr(codehost_connectors, "_PREPARED", {})
    monkeypatch.setattr(codehost_connectors, "_DEV", {})


_TABLE = {
    "id": 4,
    "source_id": "scores-src",
    "schema_name": "default",
    "table_name": "scores",
    "cache_ttl": 0,
    "arguments": None,  # REQ-2061: as the store holds a table that fixes none
    "columns": [
        {"column_name": "id", "native_filter_type": None},
        {"column_name": "_nf_n", "native_filter_type": "query_arg"},
    ],
}


def _manifest() -> dict:
    from provisa.codesource.manifest import (
        Anonymous,
        Export,
        Field,
        Manifest,
        Scalar,
        manifest_json,
    )

    rows = Anonymous((Field("id", Scalar("bigint"), False),))
    return manifest_json(Manifest((Export("scores", "table", "", (), rows),), {}))


_BUILT = {
    "mode": "built",
    "remote": {"host": "gpu.box", "port": 7443, "pin": "p", "manifest": _manifest()},
}


def _state(*, mode="built", engine_connector=True, floored=False, ttl=0, tables=None):
    connectors = {"python": DuckDBCodeHostConnector("python")} if engine_connector else {}
    return SimpleNamespace(
        source_types={"scores-src": "python", "pg": "postgresql"},
        runtime_sources={"scores-src": {"mapping": {**_BUILT, "mode": mode}}},
        federation_engine=SimpleNamespace(engine=SimpleNamespace(scan_connectors=connectors)),
        replica_routes=ReplicaRoutes(floored={4: ("scores-src", "replicate")} if floored else {}),
        source_cache={"scores-src": {"cache_enabled": True, "cache_ttl": None}},
        response_cache_default_ttl=ttl,
        tables=tables if tables is not None else [_TABLE],
    )


# -- which tables are attached ---------------------------------------------------------------------


def test_a_built_sources_table_is_attached_where_the_engine_attaches_a_host():
    state = _state()
    assert attach.attached(state, {**_TABLE, "cache_ttl": None})
    assert attach.parameters(state, [4]) == {"_nf_n"}


def test_a_dev_mode_sources_table_is_attached_through_its_sidecar():
    # REQ-2267: its code on the server, read live by the engine through its pgwire sidecar.
    state = _state(mode="dev")
    assert attach.attached(state, {**_TABLE, "cache_ttl": None})
    assert attach.parameters(state, [4]) == {"_nf_n"}
    # Its sidecar serves the code as it is now: no kept manifest decides which tables it has.
    assert attach.attached(state, {**_TABLE, "table_name": "added_since"})


@pytest.mark.parametrize(
    "state, table",
    [
        (_state(mode="dev", engine_connector=False), _TABLE),  # dev, on an engine with no attach
        (_state(mode="dev", floored=True), _TABLE),  # dev, put on its replica by the operator
        (_state(mode="dev"), {**_TABLE, "cache_ttl": 300}),  # dev, with a landing TTL above 0
        # REQ-2061: it fixes its argument n, so n is no parameter of it
        (_state(mode="dev"), {**_TABLE, "columns": _TABLE["columns"][:1], "arguments": {"n": 3}}),
        (_state(engine_connector=False), _TABLE),  # an engine with no attach for code hosts
        (_state(floored=True), _TABLE),  # the operator's settings put it on its replica
        (_state(), {**_TABLE, "cache_ttl": 300}),  # it declares a landing TTL above 0
    ],
)
def test_a_code_table_is_landed_otherwise(state, table):
    assert not attach.attached(state, table)


def test_a_loose_row_type_is_refused_so_no_built_source_keeps_one():
    # A built source keeps the manifest it was read with: a loose row type never reaches one.
    from provisa.codesource.manifest import ManifestRefused, read_manifest

    export = {
        "name": "scores",
        "tags": ["table"],
        "description": "",
        "signatures": [
            {"parameters": [], "returns": {"kind": "array", "element": {"kind": "any"}}}
        ],
    }
    with pytest.raises(ManifestRefused) as refused:
        read_manifest({"exports": [export], "types": {}, "diagnostics": []})
    assert refused.value.problems == [
        "scores: its row type is loose (any, unknown, a Record or a dict); declare a typed row "
        "whose fields are its columns"
    ]


def test_a_table_whose_function_its_kept_manifest_does_not_have_is_landed():
    assert not attach.attached(_state(), {**_TABLE, "table_name": "gone"})


def test_the_response_caches_default_ttl_lands_no_code_table():
    # The response cache is a request's opt-in: its default is no reason to land a table.
    assert attach.attached(_state(ttl=300), {**_TABLE, "cache_ttl": None})


def test_a_table_of_another_source_is_never_attached_as_a_code_host():
    assert not attach.attached(_state(), {**_TABLE, "source_id": "pg"})


# -- the identity's files --------------------------------------------------------------------------


def _mode(path: str) -> int:
    return stat.S_IMODE(Path(path).stat().st_mode)


async def test_trinos_secret_files_are_its_alone_its_roots_public_and_named_by_the_org(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PROVISA_TRINO_ETC_DIR", str(tmp_path))
    monkeypatch.setattr("provisa.core.trino_catalog_files.os.geteuid", lambda: TRINO_UID)
    monkeypatch.setattr("provisa.federation.k8s_provisioner.provisioning_available", lambda: False)
    identity = new_identity()
    files = await engine_identity.for_trino(None, "acme", identity, {"scores-src": "HOST PEM"})
    assert (files.certificate, files.key, files.key_der) == (
        "/etc/trino/codehost-client/acme.crt",
        "/etc/trino/codehost-client/acme.key",
        "/etc/trino/codehost-client/acme.pk8",
    )
    written = tmp_path / "codehost-client"
    assert (written / "acme.crt").read_text() == identity.certificate
    assert (written / "acme.key").read_text() == identity.key
    assert (written / "acme.pk8").read_bytes()[:1] == b"\x30"  # DER: a SEQUENCE
    assert files.root("scores-src") == "/etc/trino/codehost-client/acme.scores-src.root.crt"
    assert (written / "acme.scores-src.root.crt").read_text() == "HOST PEM"
    assert {p.name: _mode(str(p)) for p in written.iterdir()} == {
        "acme.crt": 0o644,  # public
        "acme.key": 0o600,
        "acme.pk8": 0o600,
        "acme.scores-src.root.crt": 0o644,  # public: Trino reads it whoever wrote it
    }
    assert _mode(str(written)) == 0o700


async def test_beside_trino_of_another_user_its_keys_are_its_groups(tmp_path, monkeypatch):
    """REQ-2073: a native app beside Trino's container (the integration lane, uid 1001)."""
    given: list[tuple[int, int]] = []
    monkeypatch.setenv("PROVISA_TRINO_ETC_DIR", str(tmp_path))
    monkeypatch.setattr("provisa.federation.k8s_provisioner.provisioning_available", lambda: False)
    monkeypatch.setattr("provisa.core.trino_catalog_files.os.geteuid", lambda: 1001)
    monkeypatch.setattr("provisa.core.trino_catalog_files.os.getgroups", lambda: [TRINO_GID])
    monkeypatch.setattr(
        "provisa.core.trino_catalog_files.os.fchown", lambda fd, u, g: given.append((u, g))
    )
    monkeypatch.setattr(
        "provisa.core.trino_catalog_files.os.chown", lambda p, u, g: given.append((u, g))
    )
    await engine_identity.for_trino(None, "acme", new_identity(), {"scores-src": "HOST PEM"})
    written = tmp_path / "codehost-client"
    assert {p.name: _mode(str(p)) for p in written.iterdir()} == {
        "acme.crt": 0o644,
        "acme.key": 0o640,
        "acme.pk8": 0o640,
        "acme.scores-src.root.crt": 0o644,
    }
    assert _mode(str(written)) == 0o750
    assert set(given) == {(-1, TRINO_GID)}


async def test_on_a_provisioned_shard_trinos_files_go_into_its_secret(monkeypatch):
    from provisa.federation import k8s_provisioner

    put: list[tuple[str, dict]] = []

    async def _put(shard, files):
        put.append((shard, files))

    monkeypatch.setattr(k8s_provisioner, "provisioning_available", lambda: True)
    monkeypatch.setattr("provisa.federation.engine_wake.active_shard", lambda state: "shard-1")
    monkeypatch.setattr(k8s_provisioner, "put_codehost_files", _put)
    files = await engine_identity.for_trino(object(), "acme", new_identity(), {"s": "PEM"})
    assert files.key_der == "/etc/trino/codehost-client/acme.pk8"
    ((shard, contents),) = put
    assert shard == "shard-1"
    assert sorted(contents) == ["acme.crt", "acme.key", "acme.pk8", "acme.s.root.crt"]


def test_a_postgres_engine_with_no_shared_directory_is_given_none(monkeypatch):
    monkeypatch.delenv(PG_FILES_ENV, raising=False)
    monkeypatch.delenv(PG_FILES_AT_ENV, raising=False)
    assert not postgres_shares_files()
    with pytest.raises(RuntimeError, match="no directory is shared"):
        engine_identity.for_postgres("acme", new_identity(), {})


def test_a_postgres_engines_files_are_named_where_its_server_reads_them(tmp_path, monkeypatch):
    monkeypatch.setenv(PG_FILES_ENV, str(tmp_path / "app-side"))
    monkeypatch.setenv(PG_FILES_AT_ENV, "/etc/provisa/codehost-client")
    monkeypatch.setattr(
        "provisa.core.trino_catalog_files.os.geteuid", lambda: engine_identity.POSTGRES_UID
    )
    files = engine_identity.for_postgres("acme", new_identity(), {})
    assert files.key == "/etc/provisa/codehost-client/acme.key"
    assert (tmp_path / "app-side" / "acme.key").is_file()


# -- each engine's attach --------------------------------------------------------------------------


def _source():
    return SimpleNamespace(
        id="scores-src",
        mapping=_BUILT,
        schema_name="default",
        catalog="org_acme__scores_src",
    )


@pytest.fixture
def registered(monkeypatch):
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")


def _files(connector, tmp_path, **changed):
    connector.remember(
        "acme",
        Prepared(
            **{
                "certificate": f"{tmp_path}/acme.crt",
                "key": f"{tmp_path}/acme.key",
                "key_der": f"{tmp_path}/acme.pk8",
                "roots": {"scores-src": f"{tmp_path}/acme.scores-src.root.crt"},
                "schemas": {"scores-src": "default,ml"},
                **changed,
            }
        ),
    )


def test_an_engine_attaches_a_host_only_once_its_identity_is_written(registered):
    with pytest.raises(RuntimeError, match="not written for the duckdb engine yet"):
        DuckDBCodeHostConnector("python").details(_source())


def test_a_source_with_no_registered_table_is_not_attached(registered, tmp_path):
    connector = DuckDBCodeHostConnector("python")
    _files(connector, tmp_path, schemas={})
    with pytest.raises(ValueError, match="has no registered table to attach"):
        connector.details(_source())


def test_a_host_whose_certificate_is_not_recorded_is_not_attached(registered, tmp_path):
    connector = DuckDBCodeHostConnector("python")
    _files(connector, tmp_path, roots={})
    with pytest.raises(RuntimeError, match="its host's certificate is not recorded; connect it"):
        connector.details(_source())


def test_duckdb_attaches_the_host_read_only_with_the_identity_and_schemas(registered, tmp_path):
    connector = DuckDBCodeHostConnector("python")
    assert connector.mechanism == Mechanism.ATTACH_R
    _files(connector, tmp_path)
    details = connector.details(_source())
    assert details["raw_alias"] == "_src_scores-src"
    assert details["attach"] == (
        f"ATTACH 'host=gpu.box port=7443 dbname=code user=provisa sslmode=verify-ca "
        f"sslrootcert={tmp_path}/acme.scores-src.root.crt sslcert={tmp_path}/acme.crt "
        f"sslkey={tmp_path}/acme.key "
        "options=''-c provisa.schemas=default,ml''' AS \"_src_scores-src\" (TYPE postgres, "
        "READ_ONLY)"
    )


def test_trino_attaches_the_host_through_its_postgresql_connector(registered, tmp_path):
    connector = TrinoCodeHostConnector("python")
    _files(connector, tmp_path)
    details = connector.details(_source())
    assert details["connection-url"] == (
        f"jdbc:postgresql://gpu.box:7443/code?sslmode=verify-ca"
        f"&sslrootcert={tmp_path}/acme.scores-src.root.crt&sslcert={tmp_path}/acme.crt"
        f"&sslkey={tmp_path}/acme.pk8&options=-c%20provisa.schemas%3Ddefault%2Cml"
    )
    assert details["case-insensitive-name-matching"] == "true"
    assert details["statistics.enabled"] == "true"


def test_a_postgres_engine_attaches_the_host_through_postgres_fdw(
    registered, tmp_path, monkeypatch
):
    monkeypatch.setenv(PG_FILES_ENV, str(tmp_path / "app-side"))
    monkeypatch.setenv(PG_FILES_AT_ENV, "/etc/provisa/codehost-client")
    connector = PgCodeHostConnector("python")
    _files(connector, tmp_path)
    details = connector.details(_source())
    server = details["server"]
    assert details["remote_schema"] == "default"
    assert any(
        f"OPTIONS (host 'gpu.box', port '7443', dbname 'code', sslmode 'verify-ca', "
        f"sslrootcert '{tmp_path}/acme.scores-src.root.crt', sslcert '{tmp_path}/acme.crt', "
        f"sslkey '{tmp_path}/acme.key', options '-c provisa.schemas=default,ml')" in ddl
        for ddl in details["attach_ddl"]
    )
    assert details["attach_ddl"][-1] == (
        f'IMPORT FOREIGN SCHEMA "default" FROM SERVER "{server}" INTO "{details["local_schema"]}"'
    )


async def test_a_postgres_engine_sharing_no_directory_still_offers_the_attach(monkeypatch):
    # REQ-2267: the directory is a built host's need alone; a dev-mode source's sidecar has none.
    monkeypatch.delenv(PG_FILES_ENV, raising=False)

    async def _fetch(_sql):
        return [(1,)]

    probed = await PgCodeHostConnector("python").probe(_fetch)
    assert probed.available


def test_a_postgres_engine_sharing_no_directory_refuses_a_built_host_by_name(
    registered, tmp_path, monkeypatch
):
    monkeypatch.delenv(PG_FILES_ENV, raising=False)
    monkeypatch.delenv(PG_FILES_AT_ENV, raising=False)
    connector = PgCodeHostConnector("python")
    _files(connector, tmp_path)
    with pytest.raises(RuntimeError, match=f"is built.*shares no directory.*{PG_FILES_ENV}"):
        connector.details(_source())


async def test_the_schema_build_writes_no_identity_for_a_postgres_engine_sharing_none(
    monkeypatch,
):
    # A built source on it is refused at its attach; the build itself goes on (REQ-2267).
    from provisa.codesource import remote_sources

    monkeypatch.delenv(PG_FILES_ENV, raising=False)
    monkeypatch.delenv(PG_FILES_AT_ENV, raising=False)

    async def _identity(org_id):
        raise AssertionError("no identity is written for an engine that cannot be given it")

    monkeypatch.setattr(remote_sources, "identity", _identity)
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    connector = PgCodeHostConnector("python")
    state = SimpleNamespace(
        runtime_sources={"scores-src": {"type": "python", "mapping": _BUILT}},
        tables=[_TABLE],
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(scan_connectors={"python": connector})
        ),
    )
    await attach.prepare(state)
    assert not connector.ready()


async def test_the_schema_build_writes_the_identity_and_names_each_sources_schemas(
    monkeypatch, tmp_path
):
    from pathlib import Path

    from provisa.codesource import engine_identity, remote_sources
    from provisa.core import org_files

    # REQ-2323: the identity is written in the org folder's temporary directory, which the
    # org's runtime build makes ready (org_files.prepare) before the schema build runs.
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(engine_identity, "_private", {})
    await org_files.prepare("acme")

    identity = new_identity()

    async def _identity(org_id):
        assert org_id == "acme"
        return identity

    monkeypatch.setattr(remote_sources, "identity", _identity)
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    state = _state(tables=[_TABLE, {**_TABLE, "id": 5, "schema_name": "ml"}])
    state.runtime_sources["scores-src"].update(
        type="python",
        mapping={**_BUILT, "remote": {**_BUILT["remote"], "certificate": "HOST PEM"}},
    )
    await attach.prepare(state)
    connector = state.federation_engine.engine.scan_connectors["python"]
    prepared = connector.prepared()
    assert prepared.schemas_of("scores-src") == "default,ml"
    assert Path(prepared.root("scores-src")).read_text() == "HOST PEM"
    assert Path(prepared.certificate).read_text() == identity.certificate


def test_trino_gets_no_catalog_before_the_schema_build_names_the_source(registered, tmp_path):
    connector = TrinoCodeHostConnector("python")
    assert connector.details(_source()) == {}  # built, but the schema build has not written it
    _files(connector, tmp_path)
    dev = _source()
    dev.mapping = {"mode": "dev"}
    # REQ-2267: dev, attached through its sidecar once the schema build names it (its own test).
    assert connector.details(dev) == {}
    assert connector.details(_source())["connection-user"] == "provisa"


def test_every_code_source_asks_for_the_code_host_attach_on_an_engine_that_has_one():
    from provisa.federation.engine import build_duckdb_engine

    engine = build_duckdb_engine()
    dev = SimpleNamespace(id="s", type=SimpleNamespace(value="python"), mapping={"mode": "dev"})
    unnamed = SimpleNamespace(id="s", type=SimpleNamespace(value="python"), mapping={})
    built = SimpleNamespace(id="s", type=SimpleNamespace(value="python"), mapping=_BUILT)
    # The code-host attach is an opt-in reach, never the type's: a code source asks for it, a
    # built one of its host (REQ-2100), a dev-mode one of its sidecar (REQ-2267).
    assert not isinstance(engine.connectors.get("python"), DuckDBCodeHostConnector)
    assert isinstance(engine.connector_for_source(dev), DuckDBCodeHostConnector)
    assert isinstance(engine.connector_for_source(unnamed), DuckDBCodeHostConnector)
    assert isinstance(engine.connector_for_source(built), DuckDBCodeHostConnector)


def test_every_instance_of_an_engines_connector_reads_what_the_schema_build_wrote(
    registered, tmp_path
):
    # The engine holds one instance and Trino's catalog registry another (TRINO_CONNECTORS):
    # the catalog is created from the registry's, after the build wrote through the engine's.
    from provisa.federation.trino_connectors import TRINO_CONNECTORS

    engines = TrinoCodeHostConnector("python")
    _files(engines, tmp_path)
    assert TRINO_CONNECTORS["python"] is not engines
    assert TRINO_CONNECTORS["python"].details(_source())["connection-user"] == "provisa"
