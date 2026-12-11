# Copyright (c) 2026 Kenneth Stott
# Canary: a7f1eeba-32e5-42d5-b175-fb1d3e7c4a19
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1865: row_materialize needs a row fetch by primary keys, and each source type declares
whether it has one (its descriptor's ``row_fetch_by_keys``).

The declaration is held to the code: every entry points at a fetch that exists, and the declared
types are exactly the ones ``SourceRowLoader.load_keys`` is wired to fetch by key, plus the lakes
the engine reads in place. A table whose source's type declares none is refused row_materialize
by name, at config load and on save."""

# Requirements: REQ-1865

from __future__ import annotations

import importlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from provisa.core import source_registry
from provisa.core.config_loader import _validate_row_materialize
from provisa.core.models import SourceType
from provisa.core.source_registry import supports_row_fetch_by_keys
from provisa.core.source_type_descriptor import declared, types_with
from tests.unit.test_row_materialize_model import _FakeConfig, _FakeSource, _table

_EVERY_TYPE = sorted(t.value for t in SourceType)
ROW_FETCH = declared("row_fetch_by_keys")


def _resolve(pointer: str):
    module, attribute = pointer.split(":")
    target = importlib.import_module(module)
    for part in attribute.split("."):
        target = getattr(target, part)
    return target


@pytest.mark.parametrize("source_type", sorted(ROW_FETCH))
def test_every_declared_fetch_exists(source_type):
    assert callable(_resolve(ROW_FETCH[source_type]))


def _wired() -> dict[str, str]:
    """Each type ``build_keyed_adapter_loaders`` wires a key fetch for, with the factory that
    made it -- for an engine that attaches nothing, over a state holding a source of every type."""
    from provisa.events.app_wiring import build_keyed_adapter_loaders

    sources = [SimpleNamespace(id=f"s_{t}", type=SimpleNamespace(value=t)) for t in _EVERY_TYPE]
    state = SimpleNamespace(
        config=SimpleNamespace(sources=sources),
        source_types={s.id: t for s, t in zip(sources, _EVERY_TYPE)},
        source_dialects={},
    )
    # Whether a driver's client library imports (pyodbc needs the ODBC system library, absent from
    # the unit lane) is the machine's; the wiring under test is which types declare a driver.
    declares_driver = set(declared("driver")) | set(declared("sqlalchemy_driver"))
    with (
        patch("provisa.federation.strategy.engine_attaches", lambda _engine, _type: False),
        patch("provisa.executor.drivers.registry.has_driver", lambda t: t in declares_driver),
    ):
        loaders = build_keyed_adapter_loaders(state, None)
    return {t: fetch.__qualname__.split(".")[0] for t, fetch in loaders.items()}


def test_the_declared_types_are_the_ones_fetched_by_key():
    """Both directions: a type declared without a wired fetch would be accepted and then never
    load; a type fetched by key but not declared would be refused for no reason."""
    wired = _wired()
    terminal = {t for t, p in ROW_FETCH.items() if p.endswith("SourceRowLoader.load_keys")}
    assert set(ROW_FETCH) == set(wired) | terminal
    # Each wired type's declaration names the factory that wired it.
    for source_type, factory in wired.items():
        assert ROW_FETCH[source_type].endswith(f":{factory}"), source_type
    # The lakes the engine reads in place have no loader of their own and are not adapter-only.
    assert terminal == {"delta_lake", "hive", "iceberg"}
    assert not terminal & (set(wired) | types_with("adapter_fetch"))


def test_a_live_only_type_declares_no_fetch_and_is_not_wired():
    assert not supports_row_fetch_by_keys("qdrant")
    assert "qdrant" not in _wired()


def _validate(source_type: str, mapping: dict | None = None) -> None:
    table = _table(row_materialize=True, cache_ttl=60)
    source = _FakeSource(type=source_type)
    source.mapping = mapping or {}
    _validate_row_materialize(_FakeConfig([table], [source]))


@pytest.mark.parametrize(
    "source_type",
    sorted(
        t
        for t in ROW_FETCH
        if t not in {"govdata", "neo4j"} and t not in types_with("row_fetch_by_keys_per_table")
    ),
)
def test_a_type_with_a_fetch_by_keys_is_accepted(source_type):
    _validate(source_type)  # does not raise


_DISTINCT = {"govdata"}


@pytest.mark.parametrize(
    "source_type",
    sorted(t for t in _EVERY_TYPE if t not in ROW_FETCH and t not in _DISTINCT),
)
def test_a_type_without_one_is_refused_by_name(source_type):
    with pytest.raises(ValueError) as refused:
        _validate(source_type)
    assert str(refused.value) == (
        f"orders: row_materialize needs row fetch by primary keys, which {source_type} sources "
        "don't support"
    )


@pytest.mark.parametrize("source_type", sorted(_DISTINCT))
def test_a_type_refused_for_its_own_reason_says_that_reason(source_type):
    with pytest.raises(ValueError, match=f"refused for source type '{source_type}'"):
        _validate(source_type)


def test_the_maintainers_list_is_refused():
    """SPARQL, code sources and Qdrant; a GraphQL-remote, gRPC-remote or OpenAPI table with no
    field, method or operation returning its rows for a list of its key (REQ-2100)."""
    for source_type in ("sparql", "node", "python"):
        assert source_registry.row_materialize_refusal("t", source_type) is not None
    for source_type in ("graphql_remote", "grpc_remote", "openapi"):
        assert source_registry.row_materialize_refusal(
            "t", source_type, table_fetches_by_keys=False
        ) == (
            "t: row_materialize needs row fetch by primary keys, and its remote schema has no "
            "field that returns its rows for a list of its primary key"
        )
    assert source_registry.row_materialize_refusal("t", "qdrant") == (
        "t: row_materialize needs row fetch by primary keys, which qdrant sources don't support"
    )


@pytest.mark.asyncio
async def test_saving_a_table_refuses_it_by_its_sources_stored_type(monkeypatch):
    from provisa.api.admin import _landing_ttl

    async def _stored(_conn, source_id):
        return {"graph": "sparql", "pg": "postgresql"}[source_id]

    monkeypatch.setattr(_landing_ttl, "_stored_type", _stored)
    refusal = _landing_ttl.row_materialize_save_refusal
    assert await refusal(None, "pg", "orders", True, ["id"]) is None
    assert await refusal(None, "graph", "orders", False, ["id"]) is None  # not asked for
    sparql = await refusal(None, "graph", "orders", True, ["id"])
    assert sparql is not None and sparql.success is False
    assert sparql.message == (
        "orders: row_materialize needs row fetch by primary keys, which sparql sources don't "
        "support"
    )


# -- a remote GraphQL table: its own fetch by keys --------------------------------------------


def _by_keys(column: str) -> dict:
    """A source's stored mapping in which ``orders`` fetches its rows by ``column``."""
    fetch = {"style": "where_in", "field": "orders", "arg": "where", "arg_type": "x", "key": column}
    return {"tables": {"orders": {"by_keys": {column: fetch}}}}


def test_a_remote_graphql_table_with_a_field_for_its_key_is_accepted():
    _validate("graphql_remote", _by_keys("id"))  # does not raise


@pytest.mark.parametrize(
    "mapping",
    [{}, {"tables": {"orders": {}}}, _by_keys("status")],
    ids=["no spec", "no fetch", "a fetch by another column"],
)
def test_a_remote_graphql_table_without_one_is_refused_by_name(mapping):
    with pytest.raises(ValueError) as refused:
        _validate("graphql_remote", mapping)
    assert str(refused.value).startswith("orders: row_materialize needs row fetch by primary keys")


def test_a_per_table_type_must_be_told_the_tables_answer():
    for source_type in ("graphql_remote", "grpc_remote", "openapi"):
        with pytest.raises(TypeError):
            source_registry.row_materialize_refusal("t", source_type)


# -- a remote gRPC table: its own fetch by keys (REQ-2100) -------------------------------------


def _grpc_by_keys(column: str) -> dict:
    """A gRPC source's stored mapping in which ``orders`` fetches its rows by ``column``."""
    fetch = {"method": "BatchGetOrders", "arg": "ids", "rows_field": "orders", "key": column}
    return {"tables": {"orders": {"by_keys": {column: fetch}}}}


def test_a_remote_grpc_table_with_a_method_for_its_key_is_accepted():
    _validate("grpc_remote", _grpc_by_keys("id"))  # does not raise


@pytest.mark.parametrize(
    "mapping",
    [{}, {"tables": {"orders": {"by_keys": {}}}}, _grpc_by_keys("status")],
    ids=["no spec", "no fetch", "a fetch by another column"],
)
def test_a_remote_grpc_table_without_one_is_refused_by_name(mapping):
    with pytest.raises(ValueError) as refused:
        _validate("grpc_remote", mapping)
    assert str(refused.value).startswith("orders: row_materialize needs row fetch by primary keys")


# -- an OpenAPI table: its own fetch by keys (REQ-2100) ----------------------------------------


def _openapi_by_keys(column: str) -> dict:
    """An OpenAPI source's stored mapping in which ``orders`` fetches its rows by ``column``
    (openapi_endpoint.table_key_fetches's layout)."""
    fetch = {"operation_id": "lookupOrders", "parameter": "ids", "style": "repeated", "key": column}
    return {"tables": {"orders": {"by_keys": {column: fetch}}}}


def test_an_openapi_table_with_an_operation_for_its_key_is_accepted():
    _validate("openapi", _openapi_by_keys("id"))  # does not raise


@pytest.mark.parametrize(
    "mapping",
    [{}, {"tables": {"orders": {"by_keys": {}}}}, _openapi_by_keys("status")],
    ids=["no spec", "no fetch", "a fetch by another column"],
)
def test_an_openapi_table_without_one_is_refused_by_name(mapping):
    with pytest.raises(ValueError) as refused:
        _validate("openapi", mapping)
    assert str(refused.value) == (
        "orders: row_materialize needs row fetch by primary keys, and its remote schema has no "
        "field that returns its rows for a list of its primary key"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("with_lookup", "accepted"),
    [(True, True), (False, False)],
    ids=["with a key fetch", "without one"],
)
async def test_saving_a_new_openapi_table_is_judged_by_the_key_fetches_its_spec_gives_it(
    monkeypatch, with_lookup, accepted
):
    """A table not yet registered has no held key fetches (REQ-1865, REQ-2100): its save is judged
    by the ones its source's held spec gives it, as its registration will keep them."""
    from provisa.api import app
    from provisa.api.admin import _landing_ttl
    from provisa.core.models import Column, Table
    from tests.unit.test_openapi_classic_by_keys import _ids, _list, _spec

    async def _stored(_conn, _source_id):
        return "openapi"

    spec = _spec(**{"/users/lookup": _list("lookupUsers", _ids())} if with_lookup else {})
    table = Table(
        source_id="svc",
        domain_id="d",
        schema_name="openapi",
        table_name="getUser",
        columns=[Column(name="id", data_type="integer", visible_to=["admin"], is_primary_key=True)],
    )
    monkeypatch.setattr(_landing_ttl, "_stored_type", _stored)
    monkeypatch.setattr(app.state, "openapi_specs", {"svc": {"spec": spec}}, raising=False)
    # An engine with no code host for OpenAPI lands the table, so the key fetch decides; one that
    # attaches it refuses the flag for that (REQ-1865, amended 2026-12-07).
    from provisa.federation.engine import build_duckdb_engine

    engine = build_duckdb_engine()
    engine.scan_connectors.pop("openapi")
    monkeypatch.setattr(app.state, "federation_engine", engine)

    async def _stored_reach(_conn, source_id, source_type):
        return SimpleNamespace(
            id=source_id, type=SimpleNamespace(value=source_type), mapping={}, federation_hints={}
        )

    monkeypatch.setattr(_landing_ttl, "_stored_reach", _stored_reach)
    refused = await _landing_ttl.row_materialize_save_refusal(
        None, "svc", "getUser", True, ["id"], table
    )
    if accepted:
        assert refused is None
    else:
        assert refused is not None and refused.success is False
        assert refused.code == "schema.row_materialize_no_key_fetch"
        assert refused.message.startswith(
            "getUser: row_materialize needs row fetch by primary keys, and its remote schema"
        )
