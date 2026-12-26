# Copyright (c) 2026 Kenneth Stott
# Canary: f312d23c-53a7-438e-905e-47fec5dc043f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No failure told, stored or logged for a source that carries a credential repeats it, whatever
the driver says (REQ-2457 rule 6)."""

# Requirements: REQ-2457

from __future__ import annotations

import contextlib
import json
import logging
import ssl
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote

import pytest

from provisa.api.admin import _connection_failure as cf
from provisa.api.admin.discovery_resilience import discovery_fallback
from provisa.api.errors import ApiError
from provisa.core.connection_failure import carries_credential
from tests.unit.test_landing_ttl_admin import _db, _mutation, _source_input

#: One no redaction could guess, and a word it lets through as common.
MARKERS = ("zq7-Marker/9f3@x!", "summer")


def _coded(name: str, text: str, **attributes) -> Exception:
    return type(name, (Exception,), attributes)(text)


def _drivers(secret: str) -> list[tuple[str, Exception]]:
    """How each driver family fails, its text holding the credential in one form or another."""
    raw, encoded, tail = secret, quote(secret, safe=""), secret[len(secret) // 2 :]
    unauthorized = SimpleNamespace(status_code=401)
    return [
        (cf.SIGN_IN, _coded("InvalidPasswordError", f"password {raw}", sqlstate="28P01")),
        (cf.SIGN_IN, _coded("OperationalError", f"Access denied ({raw})", errno=1045)),
        (cf.SIGN_IN, _coded("InterfaceError", f"Login failed: PWD={raw}")),
        (cf.SIGN_IN, _coded("DatabaseError", f"ORA-01017: invalid; {raw}")),
        (cf.SIGN_IN, _coded("DatabaseError", f"Incorrect username or password: {raw}")),
        (cf.SIGN_IN, _coded("OperationFailure", f"Authentication failed. {encoded}", code=18)),
        (cf.SIGN_IN, _coded("AuthenticationError", f"WRONGPASS {raw}")),
        (cf.SIGN_IN, _coded("AuthenticationFailed", f"Bad credentials {raw}")),
        (cf.SIGN_IN, _coded("HTTPStatusError", f"url?token={encoded}", response=unauthorized)),
        (cf.SIGN_IN, _coded("ServiceUnavailable", f"Unauthorized {raw}")),
        (cf.UNREACHABLE, _coded("OperationalError", f'could not translate host name "{tail}@h"')),
        (cf.UNREACHABLE, ConnectionRefusedError(61, f"connect to {encoded}@h")),
        (cf.DATABASE, _coded("InvalidCatalogNameError", f"no {raw}", sqlstate="3D000")),
        (cf.TLS, ssl.SSLError(f"handshake with {raw}")),
        (cf.OTHER, _coded("OddError", f"dsn postgresql://ro:{encoded}@h")),
    ]


def _forms(secret: str) -> list[str]:
    return [secret, quote(secret, safe=""), secret[len(secret) // 2 :]]


@pytest.mark.parametrize("marker", MARKERS)
def test_each_driver_family_is_read_for_its_kind_and_never_repeated(marker, caplog):
    for expected, exc in _drivers(marker):
        try:
            raise exc from ValueError(f"the cause holds {marker} too")
        except Exception as raised:  # as a caller has it: with a cause and a traceback
            assert cf.kind(raised) == expected, exc
            with caplog.at_level(logging.DEBUG):
                refused = cf.connection_refusal("s", raised, credential=True)
        told = json.dumps([refused.message, refused.code, refused.params]) + caplog.text
        assert not [form for form in _forms(marker) if form in told], exc
        assert refused.success is False


def test_a_wrong_password_is_said_to_be_one():
    refused = cf.connection_refusal(
        "s", _coded("InvalidPasswordError", "x", sqlstate="28P01"), credential=True
    )
    assert refused.code == "schema.source_sign_in_failed"
    assert "the sign-in failed" in refused.message


def test_a_source_without_a_credential_keeps_the_drivers_words():
    refused = cf.connection_refusal("s", OSError("no such file: /x.db"), credential=False)
    assert refused.code == "schema.source_connection_failed"
    assert "no such file: /x.db" in refused.message


@pytest.mark.parametrize(
    ("settings", "carries"),
    [
        ({"password": "x"}, True),
        ({"mapping": {"auth": [{"client_secret": "x"}]}}, True),
        ({"path": "https://u:p@h/x"}, True),
        ({"path": "https://h/x?api_key=1"}, True),
        ({"username": "${secret:KEY}"}, True),
        ({"password_ref": "x"}, True),
        ({"host": "h", "username": "ro", "password": ""}, False),
    ],
)
def test_where_a_credential_may_be(settings, carries):
    assert carries_credential(settings) is carries


@pytest.mark.parametrize("marker", MARKERS)
def test_a_skipped_listing_does_not_log_it(marker, caplog):
    with caplog.at_level(logging.DEBUG):
        with discovery_fallback("schemas of 's'"):
            raise _coded("OddError", f"dsn {marker}")
    assert "schemas of 's'" in caplog.text and marker not in caplog.text


async def test_a_server_still_starting_is_said_as_the_browser_reads_it(monkeypatch):
    """The Register Table form polls on this text (REQ-1824), a credential held or not."""
    from provisa.api.admin import schema_query as sq
    from provisa.federation.pgwire_replica import SourceStillStartingError

    source = SimpleNamespace(model_dump=lambda: {"password": "x"})
    monkeypatch.setattr(sq, "_source_for_introspection", AsyncMock(return_value=source))
    starting = SourceStillStartingError("s")

    async def _starts():
        raise starting

    with pytest.raises(SourceStillStartingError) as raised:
        await sq._read_safely("s", _starts())
    assert raised.value is starting


@pytest.mark.parametrize("marker", MARKERS)
def test_a_connector_servers_log_is_not_repeated(marker):
    from provisa.federation.pgwire_replica import ServerCatalogFailed, ServerExited

    for exc in (
        ServerExited("s", 1, f"token={marker}"),
        ServerCatalogFailed("s", ValueError(f"dsn {marker}")),
    ):
        assert marker not in cf.logged(exc)
        assert marker not in cf.connection_refusal("s", exc, credential=True).message


@pytest.mark.parametrize("marker", MARKERS)
@pytest.mark.parametrize("fails", ["native_schemas", "unattached_source"])
async def test_indexing_a_saved_source_does_not_log_it(monkeypatch, caplog, marker, fails):
    """The background walk after a save: its driver's listing, and a read outside it."""
    from provisa.api.admin import introspect
    from provisa.discovery import catalog_cache

    failure = _coded("OddError", f"dsn {marker}")
    monkeypatch.setattr(introspect, "unattached_source", AsyncMock(return_value="not attached"))
    monkeypatch.setattr(introspect, fails, AsyncMock(side_effect=failure))
    with caplog.at_level(logging.DEBUG):
        await catalog_cache.index_source("s", MagicMock(), MagicMock(), None, {}, MagicMock())
    assert "OddError" in caplog.text and marker not in caplog.text


@pytest.mark.parametrize("marker", MARKERS)
async def test_a_kaggle_token_is_not_repeated(monkeypatch, caplog, marker):
    from provisa.api.admin import schema_common
    from provisa.kaggle import downloader

    refused = _coded("HTTPStatusError", marker, response=SimpleNamespace(status_code=401))
    monkeypatch.setattr(downloader, "stage_dataset", AsyncMock(side_effect=refused))
    source = _source_input(change_signal="ttl", cache_ttl=60)
    source.password = marker
    source.federation_hints_json = json.dumps({"kaggle_owner": "o", "kaggle_ref": "r"})
    with caplog.at_level(logging.DEBUG):
        result = await schema_common._stage_kaggle_if_needed(source)
    assert result is not None and "the sign-in failed" in result.message
    assert marker not in json.dumps([result.message, result.params]) + caplog.text


@contextlib.asynccontextmanager
async def _no_vault():
    yield


@pytest.mark.parametrize("marker", MARKERS)
async def test_create_source_says_the_sign_in_failed(control_plane, caplog, marker):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        m, p = _mutation(db)
        failing = AsyncMock(
            side_effect=_coded("InvalidPasswordError", f"for {marker}", sqlstate="28P01")
        )
        with (
            caplog.at_level(logging.DEBUG),
            p,
            patch("provisa.api.admin.capabilities.require_capability", return_value=None),
            patch("provisa.api.org_runtime.count_source_moves", new=AsyncMock()),
            patch("provisa.core.secrets_store.bound_to_request_org", _no_vault),
            patch("provisa.api.admin.schema_mutation._add_source_pool", failing),
            patch("provisa.api.admin.schema_mutation.engine_unreachable", return_value=None),
            patch(
                "provisa.api.admin.schema_mutation._refuse_over_source_limit",
                new=AsyncMock(return_value=None),
            ),
        ):
            source = _source_input(change_signal="ttl", cache_ttl=60)
            source.id, source.password = "new", marker
            result = await cast(Any, m).create_source(MagicMock(), source)
    failing.assert_awaited()
    assert (result.success, result.code) == (False, "schema.source_sign_in_failed")
    assert marker not in json.dumps([result.message, result.params])
    assert marker not in caplog.text


@pytest.mark.parametrize("marker", MARKERS)
async def test_a_listing_that_fails_says_so_without_it(monkeypatch, caplog, marker):
    from provisa.api.admin import schema_query as sq

    source = SimpleNamespace(model_dump=lambda: {"password": marker})
    monkeypatch.setattr(sq, "_source_for_introspection", AsyncMock(return_value=source))

    async def _fails():
        raise _coded("InvalidPasswordError", f"for {marker}", sqlstate="28P01")

    with caplog.at_level(logging.DEBUG), pytest.raises(cf.SourceNotRead) as raised:
        await sq._read_safely("s", _fails())
    assert raised.value.code == "schema.source_sign_in_failed"
    assert marker not in str(raised.value) + json.dumps(raised.value.params) + caplog.text


@pytest.mark.parametrize("marker", MARKERS)
def test_a_preview_repeats_no_driver(marker, caplog):
    with caplog.at_level(logging.DEBUG):
        for _, exc in _drivers(marker):
            told = cf.query_failure(exc, credential=True) + caplog.text
            assert not [form for form in _forms(marker) if form in told], exc


def test_a_preview_keeps_the_words_on_the_query():
    from pymongo.errors import OperationFailure

    from provisa.mongodb.native_query import NativeQueryRefused

    unknown = OperationFailure("Unrecognized pipeline stage name: '$mach'", 40324)
    assert "$mach" in cf.query_failure(unknown, credential=True)
    half = NativeQueryRefused("preview", "the native query is not Extended JSON")
    assert "not Extended JSON" in cf.query_failure(half, credential=True)
    assert "anything" in cf.query_failure(ValueError("anything"), credential=False)


#: Each discovery that connects with a source's settings: its hints, and what it connects with.
_DISCOVERIES = {
    "mongodb": ({"collection": "c"}, None),
    "elasticsearch": ({"index": "i"}, None),
    "cassandra": ({"keyspace": "k", "table": "t"}, "provisa.cassandra.fetch.table_metadata"),
    "prometheus": ({"metric": "m"}, "provisa.prometheus.fetch.metric_columns"),
    "pinot": ({"table": "t"}, "provisa.pinot.fetch.table_columns"),
    "druid": ({"table": "t"}, "provisa.druid.fetch.table_columns"),
    "hive_s3": ({"schema_name": "s", "table": "t"}, "provisa.hive.fetch.HiveS3Connection.build"),
    "kafka": (
        {"topic": "t", "schema_registry_url": "http://r"},
        "provisa.kafka.schema_registry.discover_topic_columns",
    ),
}


@pytest.mark.parametrize("source_type", _DISCOVERIES)
async def test_a_discovery_that_fails_says_so_without_it(monkeypatch, caplog, source_type):
    from provisa.api.admin import discovery_schema as ds

    marker = MARKERS[0]
    hints, connects = _DISCOVERIES[source_type]
    fails = MagicMock(side_effect=_coded("OddError", f"dsn {marker}"))
    adapter = MagicMock()
    if connects is None:
        adapter.fetch_index_mapping = fails
        pools = MagicMock(**{"get.return_value.sample_documents": fails})
        monkeypatch.setattr(ds, "_get_source_pool", lambda: pools)
    else:
        monkeypatch.setattr(connects, fails)
    row = {
        "id": "s",
        "type": source_type,
        "host": "h",
        "port": 9042,
        "database": "s3://b/w",
        "username": "u",
        "password_ref": marker,
        "mapping": {},
        "federation_hints": {},
    }
    with caplog.at_level(logging.DEBUG), pytest.raises(ApiError) as raised:
        await ds._call_discover(adapter, source_type, row, ds.DiscoverRequest(**hints))
    fails.assert_called()
    assert raised.value.status_code == 502
    assert marker not in f"{raised.value.detail}{raised.value.params}{caplog.text}"


def test_provisas_own_words_on_a_server_are_told_with_a_credential_held():
    from provisa.federation import pgwire_replica as pr

    for own in (
        pr.SourceStillStartingError("s"),
        pr.InstalledBundleInUse("s", "govdata", "other"),
        pr.ServerRetired("s"),
        pr.SourceBeingDeleted("s"),
        pr.ServerLifecycleError("pgwire server on port 1 already running"),
    ):
        assert str(own) in cf.connection_refusal("s", own, credential=True).message


async def test_a_password_postgresql_refuses_is_not_told_as_a_timeout(monkeypatch):
    """The pool waits, and says only that it did; the server's answer is what is told."""
    import psycopg
    from psycopg_pool import PoolTimeout

    from provisa.executor.drivers import postgresql

    pool = MagicMock(**{"wait.side_effect": PoolTimeout("pool initialization incomplete")})
    monkeypatch.setattr(postgresql, "ConnectionPool", lambda **_: pool)
    refused = psycopg.OperationalError('FATAL: password authentication failed for user "u"')
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=refused))
    with pytest.raises(psycopg.OperationalError) as raised:
        await postgresql.PostgreSQLDriver().connect("h", 5432, "d", "u", "x")
    assert cf.kind(raised.value) == cf.SIGN_IN
    pool.close.assert_called_once()


@pytest.mark.parametrize(
    ("field", "runs", "given"),
    [
        ("sparql_preview", "preview_sparql", {"query": "q"}),
        ("mongo_pipeline_preview", "preview_pipeline", {"native_query": "q", "arguments": []}),
        ("es_search_preview", "preview_es_search", {"native_query": "q", "arguments": []}),
        ("qdrant_search_preview", "preview_qdrant_search", {"native_query": "q", "arguments": []}),
        ("cosmos_query_preview", "preview_cosmos_query", {"native_query": "q", "arguments": []}),
    ],
)
async def test_a_preview_reads_the_orgs_secrets(monkeypatch, field, runs, given):
    """The form's credential is a ``${secret:NAME}``: a preview resolves it in the org's vault."""
    from provisa.api import app
    from provisa.api.admin import _query_api_registration as registration
    from provisa.api.admin import schema_query as sq

    bound = []

    @contextlib.asynccontextmanager
    async def _binds():
        bound.append(True)
        yield
        bound.clear()

    async def _preview(*_args):
        return list(bound)

    pool = MagicMock()
    pool.acquire.return_value = contextlib.nullcontext()
    monkeypatch.setattr(sq, "require_capability", lambda *_: None)
    monkeypatch.setattr(app.state, "model_db", pool)
    monkeypatch.setattr(sq, "_bound_to_request_org", _binds)
    monkeypatch.setattr(registration, runs, _preview)
    resolver = getattr(sq.Query, field)
    assert await resolver(sq.Query(), cast(Any, None), source_id="s", **given) == [True]


@pytest.mark.parametrize("reads", ["schemas", "columns"])
def test_an_engine_that_cannot_attach_a_source_does_not_log_its_address(monkeypatch, caplog, reads):
    """DuckDB's error is the connection string it was given; no log record holds the exception."""
    import duckdb

    from provisa.federation import duckdb_runtime
    from provisa.federation.connector import Mechanism
    from provisa.federation.backend import EngineBackend

    marker = MARKERS[0]
    failed = duckdb.IOException(f'Unable to connect to Postgres at "host=h password={marker}"')
    runtime = MagicMock(**{"introspect_columns.side_effect": failed})
    monkeypatch.setattr(duckdb_runtime, "DuckDBFederationRuntime", lambda: runtime)
    source = SimpleNamespace(id="s", password=marker)
    backend = MagicMock(**{"_merged_source.return_value": source})
    backend.engine.native_store = "duckdb"
    backend.engine.connector_for_source.return_value.mechanism = Mechanism.ATTACH_R
    with caplog.at_level(logging.DEBUG):
        if reads == "schemas":
            read = MagicMock(side_effect=failed)
            found = EngineBackend._duckdb_introspect(
                backend, source, "schemas", read, schema_name="", table_name=""
            )
        else:
            found = EngineBackend.introspect_columns(backend, None, source, "public", "t")
    assert not found
    assert "duckdb introspection" in caplog.text
    assert marker not in caplog.text + "".join(repr(vars(record)) for record in caplog.records)
