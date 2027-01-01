# Copyright (c) 2026 Kenneth Stott
# Canary: e70b1d5c-94f2-4a68-8c3e-25d6a9f70b14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a view's columns are given of their sources' rules through the admin API's registration and
save (REQ-1922)."""

# Requirements: REQ-1922

from __future__ import annotations

import types

import pytest
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.api.admin._table_ops import _build_columns_for_input
from provisa.api.admin import schema_mutation, schema_mutation_ops
from provisa.api.admin.types import ColumnInput
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import domains, registered_tables, table_columns
from tests.unit.table_version import as_read
from tests.unit.test_table_save_atomic import _input, _served, plane  # noqa: F401

pytestmark = pytest.mark.unit

GONE = [{"to": ["support"], "mask": {"type": "constant", "value": "gone"}}, {"mask": None}]
AUTHOR = [
    "table_registration", "create_view", "query_development", "view_governance", "column_grant",
    "materialize_view",
]  # fmt: skip


def _nobody():
    """The caller of an install with no sign-in, whom no domain limits."""
    held = types.SimpleNamespace(identity=None, active_org_id="a", role="support")
    return types.SimpleNamespace(context={"request": types.SimpleNamespace(state=held)})


@pytest.fixture
async def author(plane, monkeypatch):  # noqa: F811
    """One who edits tables and authors and materializes views in sales alone, and changes no
    mask."""
    role = {
        "id": "support",
        "capabilities": AUTHOR,
        "domain_access": ["sales"],
        "own_domain_access": ["sales"],
    }
    monkeypatch.setattr(appmod.state, "roles", {"support": role}, raising=False)
    async with plane.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="hr"))

    def info(identity):
        held = types.SimpleNamespace(identity=identity, active_org_id="a", role="support")
        return types.SimpleNamespace(context={"request": types.SimpleNamespace(state=held)})

    def _named(*names: str) -> list[ColumnInput]:
        return [ColumnInput(name=n, data_type="varchar", visible_to=["support"]) for n in names]

    staff = {"table_name": "staff", "domain_id": "hr", "columns": _named("id", "ssn")}
    for extra in ({}, staff):
        done = await schema_mutation_ops.register_table(info(None), _input(**extra))
        assert done.success, done.message
    async with plane.acquire() as conn:
        for table, column in (("staff", "ssn"), ("orders", "status")):
            await conn.execute_core(
                update(table_columns)
                .where(
                    table_columns.c.table_id
                    == select(registered_tables.c.id)
                    .where(registered_tables.c.table_name == table)
                    .scalar_subquery(),
                    table_columns.c.column_name == column,
                )
                .values(masks=GONE)
            )
    # From here a save's columns are built as they are served, each with its masks.
    for module in (schema_mutation, schema_mutation_ops):
        monkeypatch.setattr(module, "_build_columns_for_input", _build_columns_for_input)
    identity = types.SimpleNamespace(user_id="u", roles=["support"], acting_roles=["support"])
    return plane, info(identity)


def _view(sql: str, name: str = "standing", column: str = "x", *, materialize: bool = True):
    return _input(
        source_id=DERIVED_SOURCE_ID,
        schema_name="views",
        table_name=name,
        view_sql=sql,
        materialize=materialize,
        columns=[ColumnInput(name=column, data_type="varchar", visible_to=["support"])],
    )


async def _held(db) -> tuple[str, list]:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(registered_tables.c.view_sql, table_columns.c.masks)
                .join(table_columns, table_columns.c.table_id == registered_tables.c.id)
                .where(registered_tables.c.table_name == "standing")
            )
        ).one()
    return row.view_sql, row.masks


async def _record(db) -> dict | None:
    async with db.acquire() as conn:
        found = (
            select(table_columns.c.rules_from)
            .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
            .where(registered_tables.c.table_name == "standing")
        )
        return (await conn.execute_core(found)).scalar_one()


async def _made_before(author) -> None:
    """The view over the masked column, registered before a view's columns were given rules."""
    db, info = author
    made = await schema_mutation_ops.register_table(info, _view(MASKED))
    assert made.success, made.message
    async with db.acquire() as conn:
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id
                == select(registered_tables.c.id)
                .where(registered_tables.c.table_name == "standing")
                .scalar_subquery()
            )
            .values(masks=[], rules_from=None)
        )


MASKED = "SELECT status AS x FROM sales.orders"


async def test_an_ordinary_save_of_a_view_made_before_copies_nothing(author):
    db, info = author
    await _made_before(author)
    again = await as_read(db, _view(MASKED + " WHERE id IS NOT NULL"))
    done = await schema_mutation.Mutation().update_table(info, again)
    assert done.success, done.message
    assert (await _held(db))[1] == []
    assert await _record(db) is None


async def test_a_view_made_before_and_registered_again_is_given_its_sources_masks(author):
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo

    db, info = author
    await _made_before(author)
    async with db.acquire() as conn, model_change.scope("test"):
        found = select(registered_tables.c.id).where(registered_tables.c.table_name == "standing")
        assert await table_repo.delete(conn, (await conn.execute_core(found)).scalar_one())
    made = await schema_mutation_ops.register_table(info, _view(MASKED))
    assert made.success, made.message
    stored = {
        "type": "constant",
        "value": "gone",
        "pattern": None,
        "replace": None,
        "precision": None,
    }
    assert (await _held(db))[1][0]["mask"] == stored
    record = await _record(db)
    assert record is not None and record["masks"] == [["pg", "public", "orders", "status"]]


async def _over_hr(author, *, materialize: bool = False) -> None:
    """sales.mid, a view over hr.staff made by one who reaches hr."""
    mid = _view("SELECT ssn AS m FROM hr.staff", "mid", "m", materialize=materialize)
    made = await schema_mutation_ops.register_table(_nobody(), mid)
    assert made.success, made.message


THROUGH = "SELECT m AS x FROM sales.mid"


async def test_a_view_judged_by_its_own_rules_opens_what_it_holds(author):
    """Its readers need no domain but its own, nor does who reads it from another view."""
    await _over_hr(author, materialize=True)
    made = await schema_mutation_ops.register_table(author[1], _view(THROUGH))
    assert made.success, made.message


SOURCE_MASKS = {
    "text": {"type": "constant", "value": "gone"},
    "null": {"type": "constant", "value": None},
    "regex": {"type": "regex", "pattern": "^(.).*$", "replace": "$1***"},
}


@pytest.mark.parametrize("mask", SOURCE_MASKS)
async def test_an_author_who_changes_no_mask_saves_a_view_given_one(author, mask):
    """REQ-1922: a copied mask is stored as a save stores one, so a save that sends it back as it
    was read changes no mask, and needs no right to."""
    from provisa.api.admin.types import mask_entry_types
    from provisa.api.mcp.table_edit import mask_inputs

    db, info = author
    masks = [{"to": ["support"], "mask": SOURCE_MASKS[mask]}, {"to": None, "mask": None}]
    async with db.acquire() as conn:
        orders = select(registered_tables.c.id).where(registered_tables.c.table_name == "orders")
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id == orders.scalar_subquery(),
                table_columns.c.column_name == "status",
            )
            .values(masks=masks)
        )
    made = await schema_mutation_ops.register_table(info, _view(MASKED))
    assert made.success, made.message
    held = (await _held(db))[1]
    assert held[0]["to"] == ["support"] and held[0]["mask"]["type"] == SOURCE_MASKS[mask]["type"]
    again = await as_read(db, _view(MASKED))
    again.description = "Said better."
    again.columns[0].masks = mask_inputs(mask_entry_types(held))
    done = await schema_mutation.Mutation().update_table(info, again)
    assert done.success, done.message
    assert (await _held(db))[1] == held
