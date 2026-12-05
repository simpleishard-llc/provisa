# Copyright (c) 2026 Kenneth Stott
# Canary: 9d4f7a21-6c3e-4b58-a0e2-3f81c5d6b7e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2378: a registered table's computed columns -- the model, the check when it is saved, the
store, the configuration round trip and the admin API.

A computed column is a scalar SQL (PostgreSQL) expression over the row's own columns, which may
name another computed column of the same table. An aggregate, a window function, a subquery, another
table's column, a name that is no column, and a reference cycle are each refused by name."""

# Requirements: REQ-2378

from __future__ import annotations

import contextlib
from typing import Any

import pytest
from sqlalchemy import select

from provisa.api import app as appmod
from provisa.core.models import Column, ComputedColumn, Table
from provisa.core.schema_org import registered_tables
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_data_steward_domain_scope import (  # the real-database harness
    M,
    _info,
    _input,
    plane,  # noqa: F401  (fixture)
)

_COLUMNS = ["id", "email", "amount"]
_VALID = [
    ComputedColumn(name="label", expression="id || ':' || email_domain"),
    ComputedColumn(name="email_domain", expression="split_part(lower(email), '@', 2)"),
]


def _table(computed: list[ComputedColumn]) -> Table:
    return Table(
        source_id="pg",
        domain_id="sales",
        schema="public",
        table="orders",
        columns=[Column(name=c, data_type="varchar", visible_to=["analyst"]) for c in _COLUMNS],
        computed_columns=computed,
    )


# --- the check when the table is saved ----------------------------------------------------------


def test_a_scalar_expression_over_the_rows_columns_and_another_computed_column_is_taken():
    table = _table(_VALID)
    assert [(c.name, c.expression) for c in table.computed_columns] == [
        ("label", "id || ':' || email_domain"),
        ("email_domain", "split_part(lower(email), '@', 2)"),
    ]


def test_a_column_of_the_table_named_by_its_own_table_is_taken():
    _table([ComputedColumn(name="twice", expression="orders.amount * 2")])


@pytest.mark.parametrize(
    ("expression", "refused"),
    [
        ("sum(amount)", r"'bad' uses an aggregate: SUM\(amount\)"),
        ("string_agg(email, ',')", r"'bad' uses an aggregate"),
        (
            "row_number() OVER (ORDER BY id)",
            r"'bad' uses a window function: ROW_NUMBER\(\) OVER \(ORDER BY id\)",
        ),
        ("sum(amount) OVER ()", r"'bad' uses a window function"),
        (
            "(SELECT max(total) FROM orders2)",
            r"'bad' holds a subquery: \(SELECT MAX\(total\) FROM orders2\)",
        ),
        ("amount + (SELECT 1)", r"'bad' holds a subquery"),
        ("EXISTS (SELECT 1 FROM t)", r"'bad' holds a subquery"),
        ("orders2.total + 1", r"'bad' references another table, orders2: orders2.total"),
        ("vendor || email", r"'bad' names vendor, not columns of the table"),
        ("amount +", r"'bad' is not a SQL expression"),
    ],
)
def test_anything_else_is_refused_by_name_with_the_part_that_offends(expression, refused):
    with pytest.raises(ValueError, match=refused):
        _table([ComputedColumn(name="bad", expression=expression)])


def test_a_reference_cycle_among_computed_columns_is_refused_naming_it():
    with pytest.raises(
        ValueError, match=r"computed columns a -> b -> c -> a form a reference cycle"
    ):
        _table(
            [
                ComputedColumn(name="a", expression="b || 'x'"),
                ComputedColumn(name="b", expression="c || email"),
                ComputedColumn(name="c", expression="a"),
            ]
        )


def test_a_computed_column_naming_itself_is_a_cycle():
    with pytest.raises(ValueError, match=r"computed columns a -> a form a reference cycle"):
        _table([ComputedColumn(name="a", expression="a || id")])


def test_a_computed_column_takes_no_name_already_used():
    with pytest.raises(ValueError, match=r"'email' has the name of a column of the table"):
        _table([ComputedColumn(name="email", expression="lower(email)")])
    with pytest.raises(ValueError, match=r"two computed columns are named 'x'"):
        _table(
            [
                ComputedColumn(name="x", expression="id"),
                ComputedColumn(name="x", expression="email"),
            ]
        )


# --- the store and the configuration round trip -------------------------------------------------


def _raw(computed: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "sources": [
            {"id": "cfg", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {
                "id": "seller",
                "description": "Test role.",
                "capabilities": [],
                "domain_access": ["sales"],
            }
        ],
        "tables": [
            {
                "source_id": "cfg",
                "domain_id": "sales",
                "schema": "public",
                "table": "people",
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "is_primary_key": True,
                        "visible_to": ["seller"],
                    },
                    {"name": "first_name", "data_type": "varchar", "visible_to": ["seller"]},
                    {"name": "last_name", "data_type": "varchar", "visible_to": ["seller"]},
                ],
                "computed_columns": computed,
            }
        ],
    }


_PEOPLE = [
    {"name": "full_name", "expression": "first_name || ' ' || last_name"},
    {"name": "key", "expression": "id || '-' || upper(full_name)"},
]


@contextlib.asynccontextmanager
async def _store(control_plane, monkeypatch):
    from provisa.core import secrets_providers, secrets_store

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    db = control_plane.org()
    async with db.acquire() as conn:
        yield conn


def _people(model: dict[str, Any]) -> dict[str, Any]:
    return next(t for t in model["tables"] if t["table"] == "people")


@pytest.mark.asyncio
async def test_a_configuration_loads_them_and_the_store_writes_them_back(
    control_plane, control_plane_template, monkeypatch
):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.store_config import store_model, with_store_model
    from tests.pg_control_plane import clone

    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_raw(_PEOPLE)), conn)
        stored = (
            await conn.execute_core(
                select(registered_tables.c.computed_columns).where(
                    registered_tables.c.table_name == "people"
                )
            )
        ).scalar_one()
        saved = await store_model(conn)
    assert stored == _PEOPLE
    assert _people(saved)["computed_columns"] == _PEOPLE
    empty = clone(control_plane.pg, control_plane_template)
    try:
        async with _store(empty, monkeypatch) as conn:
            await apply_config(parse_config_dict(with_store_model({}, saved)), conn)
            loaded = await store_model(conn)
    finally:
        empty.close()
    assert loaded == saved


def test_a_configuration_with_a_bad_computed_column_is_refused_naming_it():
    from provisa.core.config_loader import parse_config_dict

    bad = [{"name": "total", "expression": "orders.total"}]
    with pytest.raises(ValueError, match=r"'total' references another table, orders"):
        parse_config_dict(_raw(bad))


@pytest.mark.asyncio
async def test_a_table_with_none_writes_none(control_plane, monkeypatch):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.store_config import store_model

    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_raw([])), conn)
        saved = await store_model(conn)
    assert "computed_columns" not in _people(saved)


# --- the admin API ------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which ones a caller may read is REQ-2152's own tests."""
    serve_every_column(monkeypatch)


@pytest.fixture
def editor(plane, monkeypatch):  # noqa: F811
    from provisa.api.admin import _table_ops

    async def _settled(*_a: Any) -> None:
        return None

    # A new table's column types are settled against the live source, which this store has none
    # of; the columns given are already typed, and the computed columns are what is under test.
    monkeypatch.setattr(_table_ops, "_settle_nested_columns", _settled)
    roles = dict(appmod.state.roles)
    roles["table_editor"] = {
        "capabilities": ["table_registration", "view_governance"],
        "domain_access": ["sales"],
    }
    monkeypatch.setattr(appmod.state, "roles", roles, raising=False)
    return plane


def _computed(*pairs: tuple[str, str]) -> list[Any]:
    from provisa.api.admin.types import ComputedColumnInput

    return [ComputedColumnInput(name=n, expression=e) for n, e in pairs]


async def _listed(table_id: int) -> list[tuple[str, str]]:
    """The table's computed columns as the admin ``tables`` query lists them."""
    from provisa.api.mcp.table_edit import read_table

    return [(c.name, c.expression) for c in (await read_table(table_id)).computed_columns]


async def _held(db, table_name: str) -> list[dict[str, str]]:
    async with db.acquire() as conn:
        return (
            await conn.execute_core(
                select(registered_tables.c.computed_columns).where(
                    registered_tables.c.table_name == table_name
                )
            )
        ).scalar_one()


@pytest.mark.asyncio
async def test_registration_saves_them_and_the_listing_returns_them(editor):
    fresh = await _input(editor.ids["orders"])
    fresh.table_name = "order_copy"
    fresh.alias = None
    fresh.computed_columns = _computed(
        ("email_domain", "split_part(email, '@', 2)"), ("label", "id || '@' || email_domain")
    )
    result = await M().register_table(_info("table_editor"), fresh)
    assert result.success is True, result.message
    async with editor.db.acquire() as conn:
        table_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "order_copy")
            )
        ).scalar_one()
    assert await _listed(table_id) == [
        ("email_domain", "split_part(email, '@', 2)"),
        ("label", "id || '@' || email_domain"),
    ]


@pytest.mark.asyncio
async def test_registration_refuses_a_bad_one_and_saves_nothing(editor):
    fresh = await _input(editor.ids["orders"])
    fresh.table_name = "order_copy"
    fresh.alias = None
    fresh.computed_columns = _computed(("n", "count(*)"))
    result = await M().register_table(_info("table_editor"), fresh)
    assert result.success is False
    assert "computed column 'n' uses an aggregate: COUNT(*)" in result.message
    async with editor.db.acquire() as conn:
        found = await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == "order_copy")
        )
        assert found.fetchall() == []


@pytest.mark.asyncio
async def test_an_update_saves_what_it_sends_and_keeps_them_when_it_sends_none(editor):
    table_id = editor.ids["orders"]
    edited = await _input(table_id)
    edited.computed_columns = _computed(("cents", "amount * 100"))
    result = await M().update_table(_info("table_editor"), edited)
    assert result.success is True, result.message
    assert await _listed(table_id) == [("cents", "amount * 100")]

    untouched = await _input(table_id)  # the form's read carries no computed columns
    untouched.description = "edited"
    result = await M().update_table(_info("table_editor"), untouched)
    assert result.success is True, result.message
    assert await _held(editor.db, "orders") == [{"name": "cents", "expression": "amount * 100"}]

    cleared = await _input(table_id)
    cleared.computed_columns = []
    result = await M().update_table(_info("table_editor"), cleared)
    assert result.success is True, result.message
    assert await _held(editor.db, "orders") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pairs", "refused"),
    [
        ((("w", "rank() OVER (ORDER BY amount)"),), "'w' uses a window function"),
        ((("s", "(SELECT 1)"),), "'s' holds a subquery"),
        ((("t", "invoices.amount"),), "'t' references another table, invoices"),
        ((("u", "nope + 1"),), "'u' names nope, not columns of the table"),
        ((("a", "b"), ("b", "a")), "computed columns a -> b -> a form a reference cycle"),
    ],
)
async def test_an_update_refuses_each_by_name_and_keeps_what_was_stored(editor, pairs, refused):
    table_id = editor.ids["orders"]
    edited = await _input(table_id)
    edited.computed_columns = _computed(*pairs)
    result = await M().update_table(_info("table_editor"), edited)
    assert result.success is False
    assert refused in result.message
    assert await _held(editor.db, "orders") == []


@pytest.mark.asyncio
async def test_an_update_dropping_a_column_a_kept_computed_column_reads_is_refused(editor):
    table_id = editor.ids["orders"]
    edited = await _input(table_id)
    edited.computed_columns = _computed(("cents", "amount * 100"))
    assert (await M().update_table(_info("table_editor"), edited)).success is True
    dropped = await _input(table_id)
    dropped.columns = [c for c in dropped.columns if c.name != "amount"]
    result = await M().update_table(_info("table_editor"), dropped)
    assert result.success is False
    assert "'cents' names amount, not columns of the table" in result.message


@pytest.mark.asyncio
async def test_a_null_is_refused_by_name(editor):
    edited = await _input(editor.ids["orders"])
    edited.computed_columns = None
    result = await M().update_table(_info("table_editor"), edited)
    assert result.success is False
    assert "computedColumns is null" in result.message


def test_a_queued_registration_carries_them():
    """REQ-434: a registration queued for approval is replayed with its computed columns."""
    from provisa.api.admin.schema_common import _rebuild_table_input, request_payload
    from provisa.api.admin.types import ColumnInput, TableInput

    queued = TableInput(
        source_id="pg",
        domain_id="sales",
        schema_name="public",
        table_name="orders",
        columns=[ColumnInput(name="amount", visible_to=[])],
        computed_columns=_computed(("cents", "amount * 100")),
    )
    replayed = _rebuild_table_input(request_payload(queued))
    assert [(c.name, c.expression) for c in replayed.computed_columns] == [
        ("cents", "amount * 100")
    ]
    plain = TableInput(
        source_id="pg",
        domain_id="sales",
        schema_name="public",
        table_name="orders",
        columns=[ColumnInput(name="amount", visible_to=[])],
    )
    import strawberry

    assert _rebuild_table_input(request_payload(plain)).computed_columns is strawberry.UNSET
