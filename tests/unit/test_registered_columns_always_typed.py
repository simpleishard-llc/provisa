# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9c2a41-8d55-4c0e-9f1a-6b2e7d0c4a18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1426: no registered column is ever persisted without a data_type.

The catalog rendered "unknown" for such columns and the SQL layer had no type to compile against.
Two registrars dropped the type they already held — the GraphQL remote's native-filter (``_nf_*``)
columns and every gRPC remote column — and the repository accepted the NULL. These tests pin the
type at each writer and pin the repository's refusal as the backstop.
"""

from types import SimpleNamespace
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.core.models import Column, Table
from provisa.api.admin.read_rights import SERVICE_READER


class _FakeConn:
    """Enough of Connection for a registrar to run: every read returns no rows."""

    def __init__(self):
        self.execute = AsyncMock()
        self.upsert = AsyncMock()

    @asynccontextmanager
    async def transaction(self):
        """table_repo.upsert runs as one transaction (REQ-1914); the fake has nothing to commit."""
        yield

    async def execute_core(self, *_a, **_k):
        result = MagicMock()
        result.fetchall.return_value = []
        result.fetchone.return_value = None
        return result


def _fake_db(conn):
    db = MagicMock()
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=conn)
    ctx.__aexit__ = AsyncMock(return_value=False)
    db.acquire = MagicMock(return_value=ctx)
    return db


# ---- GraphQL remote: native-filter columns (REQ-1426) ------------------------


@pytest.mark.asyncio
async def test_graphql_native_filter_columns_carry_the_argument_type(monkeypatch):
    from provisa.api.admin import graphql_remote_router as mod

    captured: list[Table] = []

    async def _capture(_conn, tbl):
        captured.append(tbl)
        return 1

    monkeypatch.setattr("provisa.core.repositories.table.upsert", _capture)

    tables = [
        {
            "name": "petById",
            "columns": [{"name": "name", "type": "text"}],
            "type_fields": ["name"],
            "required_args": [
                {"name": "id", "gql_type": "ID!", "provisa_type": "text"},
                {"name": "limit", "gql_type": "Int!", "provisa_type": "integer"},
            ],
        }
    ]
    conn = _FakeConn()
    await mod._upsert_tables_to_semantic_layer("gql", "d", tables, _fake_db(conn), SERVICE_READER)

    cols = {c.name: c.data_type for c in captured[0].columns}
    assert cols == {"name": "varchar", "_nf_id": "varchar", "_nf_limit": "integer"}
    assert all(cols.values()), "no registered column may persist untyped"


def test_graphql_mapper_supplies_a_type_for_every_required_arg():
    """The router indexes _PROVISA_TO_PHYSICAL_TYPE by provisa_type — the mapper must set it."""
    from provisa.api.admin.graphql_remote_router import _PROVISA_TO_PHYSICAL_TYPE
    from provisa.graphql_remote.mapper import _build_required_args

    field = {
        "args": [
            {
                "name": "id",
                "type": {"kind": "NON_NULL", "ofType": {"kind": "SCALAR", "name": "ID"}},
            },
            {
                "name": "n",
                "type": {"kind": "NON_NULL", "ofType": {"kind": "SCALAR", "name": "Int"}},
            },
            {
                "name": "filter",
                "type": {"kind": "NON_NULL", "ofType": {"kind": "INPUT_OBJECT", "name": "F"}},
            },
        ]
    }
    args = _build_required_args(field)
    assert len(args) == 3
    for a in args:
        assert a["provisa_type"] in _PROVISA_TO_PHYSICAL_TYPE


# ---- gRPC remote: output and native-filter columns (REQ-1426) ----------------


@pytest.mark.asyncio
async def test_grpc_columns_carry_the_proto_resolved_type(monkeypatch):
    from provisa.api.admin import grpc_remote_router as mod

    captured: list[Table] = []

    async def _capture(_conn, tbl):
        captured.append(tbl)
        return 1

    monkeypatch.setattr("provisa.core.repositories.table.upsert", _capture)

    q = SimpleNamespace(
        service="OrderService",
        method="GetOrder",
        full_method_path="/orders.OrderService/GetOrder",
        columns=[
            SimpleNamespace(name="id", type="integer", object_fields=[]),
            SimpleNamespace(name="items", type="jsonb", object_fields=[]),
        ],
        input_fields=[SimpleNamespace(name="order_id", type="bigint", object_fields=[])],
        # The parser's value for a method with no key fetch (grpc_remote.mapper, REQ-2100).
        by_keys={},
    )
    kept: list[tuple[str, str, dict]] = []

    async def _keep(_conn, source_id, table_name, by_keys):
        kept.append((source_id, table_name, by_keys))

    # How the table's rows are fetched by keys is kept on the source's row, which the fake
    # connection does not hold; what is kept is recorded instead.
    monkeypatch.setattr(mod, "remember_key_fetches", _keep)
    conn = _FakeConn()
    await mod._register_schema("g", [q], conn, "ns", "d")
    assert [(s, b) for s, _, b in kept] == [("g", {})]

    cols = {c.name: c.data_type for c in captured[0].columns}
    assert cols == {"id": "integer", "items": "jsonb", "_nf_order_id": "bigint"}
    assert all(cols.values()), "no registered column may persist untyped"


# ---- DDN import: ObjectType field types (REQ-1426) ---------------------------


def test_ddn_columns_carry_the_object_type_field_type():
    from provisa.ddn.mapper import _map_model_to_table
    from provisa.ddn.models import DDNModel, DDNObjectType

    ot = DDNObjectType(
        name="Order",
        subgraph="app",
        fields={
            "id": "Int!",
            "total": "Float",
            "placedAt": "Timestamptz!",
            "tags": "[String!]!",
            "meta": "OrderMeta",
        },
    )
    model = DDNModel(
        name="Orders", subgraph="app", object_type="Order", connector_name="pg", collection="orders"
    )
    tbl = _map_model_to_table(model, ot, {}, {}, {})

    cols = {c.name: c.data_type for c in tbl.columns}
    assert cols == {
        "id": "integer",
        "total": "double precision",
        "placedAt": "timestamp with time zone",
        "tags": "jsonb",  # list → JSON in V1
        "meta": "jsonb",  # object type → JSON in V1
    }
    assert all(cols.values()), "no registered column may persist untyped"


# ---- config load: types come from the design, never from the source (REQ-1426) ----


def test_config_loader_never_infers_a_column_type():
    """data_type is design-time metadata. Loading a config must not inspect any data source for it.

    Inference belongs to design time only; a design that has not assigned every type is incomplete
    and must fail the load, so there can never be an unknown data type at run time.
    """
    import inspect

    from provisa.core import config_loader

    src = inspect.getsource(config_loader)
    assert "introspect_columns" not in src, "the loader must not introspect a source for types"
    assert "sqlite_column_types" not in src, "the loader must not read types out of a sqlite file"
    assert "data_type=" not in src, "nothing in the loader may assign a column type"


def test_shipped_configs_declare_every_column_type():
    """The seed demo configs are complete designs — every column carries a type."""
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    for name in ("provisa.yaml", "provisa-install.yaml"):
        doc = yaml.safe_load((root / "config" / name).read_text())
        untyped = [
            f"{t['source_id']}.{t['table']}.{c['name']}"
            for t in doc["tables"]
            for c in (t.get("columns") or [])
            if not c.get("data_type")
        ]
        assert untyped == [], f"{name} has untyped columns: {untyped}"


# ---- repository backstop (REQ-1426) -----------------------------------------


@pytest.mark.asyncio
async def test_repository_refuses_an_untyped_column():
    from provisa.core.repositories import table as table_repo

    conn = _FakeConn()
    conn.upsert_returning = AsyncMock(return_value=7)  # type: ignore[attr-defined]
    tbl = Table(
        source_id="s",
        domain_id="d",
        schema_name="public",
        table_name="t",
        columns=[Column(name="c", data_type=None, visible_to=[])],
    )
    with pytest.raises(ValueError, match="t.c has no data_type"):
        await table_repo.upsert(conn, tbl)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_untyped_column_refusal_tells_a_config_author_to_declare_the_type():
    """A config author reads the refusal: it names the fix they can make (declare data_type),
    not the registration step a config load has no way to run (REQ-1426)."""
    from provisa.core.repositories import table as table_repo

    conn = _FakeConn()
    conn.upsert_returning = AsyncMock(return_value=7)  # type: ignore[attr-defined]
    tbl = Table(
        source_id="s",
        domain_id="d",
        schema_name="public",
        table_name="t",
        columns=[Column(name="c", data_type=None, visible_to=[])],
    )
    with pytest.raises(ValueError, match="declare its data_type in the configuration"):
        await table_repo.upsert(conn, tbl)  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling", ["null", "NULL", "unknown", "Unknown", '"null"', "'UNKNOWN'"])
async def test_repository_refuses_a_column_typed_as_null(spelling):
    """REQ-1426 (amended 2026-11-28): the type of NULL is no type; refused as a missing one is."""
    from provisa.core.repositories import table as table_repo

    conn = _FakeConn()
    conn.upsert_returning = AsyncMock(return_value=7)  # type: ignore[attr-defined]
    tbl = Table(
        source_id="s",
        domain_id="d",
        schema_name="public",
        table_name="t",
        columns=[Column(name="c", data_type=spelling, visible_to=[])],
    )
    with pytest.raises(ValueError, match="t.c is typed as NULL"):
        await table_repo.upsert(conn, tbl)  # type: ignore[arg-type]
    conn.upsert_returning.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_source_registration_refuses_an_introspected_null_type(monkeypatch):
    """A source that describes a column as 'unknown' (Trino's NULL literal) leaves it unresolved."""
    from provisa.api.admin import _table_ops
    from provisa.api.admin.types import AvailableColumnType

    async def _meta(*_a):
        return [AvailableColumnType(name="c", data_type="unknown", comment=None)]

    monkeypatch.setattr("provisa.api.admin.schema_query.resolve_available_columns_metadata", _meta)
    cols = [Column(name="c", data_type="null", visible_to=[])]
    inp = SimpleNamespace(source_id="s", schema_name="public", table_name="t")
    err = await _table_ops._ensure_source_column_types(inp, cols)
    assert err is not None and err.code == "schema.column_types_unresolved"
    assert err.params == {"columns": "c"}
