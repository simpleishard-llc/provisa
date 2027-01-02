# Copyright (c) 2026 Kenneth Stott
# Canary: 1b93d22c-268e-4311-91d3-502dd75bab91
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281, AN ADOPTED VIEW FOLLOWS ITS ENTITY: a sync writes the SQL of each view a domain adopted
an entity's golden records as again from the entity.

* an attribute the entity gained is a column of the view; one it lost goes, unless something uses
  the column, which then stays, empty, until nothing does;
* what the adopter set stays: the column names they changed, the columns they left out, masks, the
  view's own name and its refresh interval;
* a column the entity loses and offers again is the same column, with its readers, mask and name;
* no column takes the name of another column of the view, a computed or a retired one included;
* a view recording no columns (one adopted before they were recorded) is told what its entity
  offered by its SQL;
* a second sync changes nothing."""

# Requirements: REQ-2281

from __future__ import annotations

import logging

import pytest
import sqlglot
from sqlalchemy import select, update

from provisa.core.models import DERIVED_SOURCE_ID, Column, GoldenRecord, Mask, MaskEntry, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import entities, registered_tables, table_columns
from provisa.entities import views
from tests.unit.test_entity_golden_served import _golden, _model
from tests.unit.test_entity_owned_properties import _conn, _ground, _table

pytestmark = pytest.mark.asyncio


async def _offered(conn) -> tuple[str, list[str]]:
    row = await _golden(conn)
    return row["view_sql"], [c["column_name"] for c in row["columns"]]


async def _adopt(conn, *, left_out: tuple[str, ...] = (), recorded: bool = True) -> int:
    sql, names = await _offered(conn)
    table_id = await table_repo.upsert(
        conn,
        Table(
            source_id=DERIVED_SOURCE_ID,
            domain_id="crm",
            schema_name="views",
            table_name="golden_customer",
            view_sql=sql,
            materialize=True,
            mv_refresh_interval=900,
            columns=[
                Column(name=n, data_type="varchar", visible_to=[], is_primary_key=n == "hub_key")
                for n in names
                if n not in left_out
            ],
            golden_record=GoldenRecord(
                entity="customer", made_by="ann", columns=names if recorded else None
            ),
        ),
    )
    assert table_id is not None
    return table_id


async def _stored(conn, table_id: int) -> tuple[dict, dict]:
    row = await table_repo.get(conn, table_id)
    assert row is not None
    return row, {c["column_name"]: c for c in row["columns"]}


async def _gain_credit_limit(conn, customer: int) -> None:
    accounts = await _table(conn, "accounts", "id", "holder", "credit_limit", cls=customer)
    await _ground(conn, customer, accounts, "holder", "name")


async def _lose_phone(conn, users: int) -> None:
    """The table is of the Class no more, so its phone and email are none of its attributes."""
    await conn.execute_core(
        update(registered_tables).where(registered_tables.c.id == users).values(class_term_id=None)
    )


async def _reads_phone(conn) -> int:
    table_id = await table_repo.upsert(
        conn,
        Table(
            source_id=DERIVED_SOURCE_ID,
            domain_id="crm",
            schema_name="views",
            table_name="phone_book",
            view_sql="SELECT g.phone FROM crm.golden_customer AS g",
            columns=[Column(name="phone", data_type="varchar", visible_to=[])],
        ),
    )
    assert table_id is not None
    return table_id


async def test_an_attribute_the_entity_gains_is_a_column_of_the_view(control_plane):
    async with _conn(control_plane) as conn:
        customer, _users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        await _gain_credit_limit(conn, customer)
        assert await views.sync(conn)
        row, columns = await _stored(conn, view)
        sql, names = await _offered(conn)
        assert not await views.sync(conn)
    assert "credit_limit" in columns
    assert (row["view_sql"], sorted(columns)) == (sql, sorted(names))
    assert row["golden_record"] == {
        "entity": "customer",
        "made_by": "ann",
        "made_at": None,
        "columns": names,
    }


async def test_what_the_adopter_set_stays(control_plane):
    mask = MaskEntry(mask=Mask(type="constant", value="hidden")).model_dump()
    async with _conn(control_plane) as conn:
        customer, _users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn, left_out=("phone",))
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == view)
            .values(alias="buyer", description="Ours")
        )
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == view, table_columns.c.column_name == "email")
            .values(alias="mail", masks=[mask])
        )
        await _gain_credit_limit(conn, customer)
        assert await views.sync(conn)
        row, columns = await _stored(conn, view)
        assert not await views.sync(conn)
    assert "phone" not in columns
    assert "credit_limit" in columns
    assert columns["email"]["alias"] == "mail"
    # Each entry also records who decided it and when.
    assert [{**m, "why": None} for m in columns["email"]["masks"]] == [mask]
    assert columns["hub_key"]["is_primary_key"]
    assert (row["alias"], row["description"], row["mv_refresh_interval"]) == ("buyer", "Ours", 900)
    # Nothing of another column's is copied to one that is new.
    assert not columns["credit_limit"]["masks"]


async def test_an_attribute_the_entity_loses_goes(control_plane):
    async with _conn(control_plane) as conn:
        _customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        await _lose_phone(conn, users)
        assert await views.sync(conn)
        row, columns = await _stored(conn, view)
    assert "phone" not in columns
    assert "phone" not in sqlglot.parse_one(row["view_sql"], read="postgres").named_selects


async def test_a_lost_column_in_use_stays_until_nothing_uses_it(control_plane, caplog):
    async with _conn(control_plane) as conn:
        _customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        reader = await _reads_phone(conn)
        await _lose_phone(conn, users)
        with caplog.at_level(logging.WARNING, logger="provisa.entities.adopted"):
            assert await views.sync(conn)
        row, columns = await _stored(conn, view)
        assert not await views.sync(conn)
        await conn.execute_core(registered_tables.delete().where(registered_tables.c.id == reader))
        assert await views.sync(conn)
        _row, later = await _stored(conn, view)
    assert "phone" in columns
    assert "phone" in sqlglot.parse_one(row["view_sql"], read="postgres").named_selects
    [said] = {r.getMessage() for r in caplog.records}
    assert "golden_customer" in said and "phone" in said and "phone_book" in said
    assert "phone" not in later


async def test_a_view_recording_no_columns_gains_none_at_first(control_plane):
    async with _conn(control_plane) as conn:
        customer, _users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn, left_out=("phone",), recorded=False)
        assert await views.sync(conn)
        _row, columns = await _stored(conn, view)
        await _gain_credit_limit(conn, customer)
        assert await views.sync(conn)
        _row, later = await _stored(conn, view)
    assert "phone" not in columns
    assert "credit_limit" in later and "phone" not in later


async def test_a_name_the_adopter_gave_another_column_is_not_taken(control_plane, caplog):
    async with _conn(control_plane) as conn:
        customer, _users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        renamed = update(table_columns).where(
            table_columns.c.table_id == view, table_columns.c.column_name == "email"
        )
        await conn.execute_core(renamed.values(alias="credit_limit"))
        await _gain_credit_limit(conn, customer)
        with caplog.at_level(logging.WARNING, logger="provisa.entities.adopted"):
            await views.sync(conn)
        _row, columns = await _stored(conn, view)
        assert not await views.sync(conn)
        await conn.execute_core(renamed.values(alias=None))
        assert await views.sync(conn)
        _row, later = await _stored(conn, view)
    assert "credit_limit" not in columns
    assert any("credit_limit" in r.getMessage() for r in caplog.records)
    assert "credit_limit" in later


async def test_a_view_whose_entity_is_out_of_service_is_left_as_it_is(control_plane):
    async with _conn(control_plane) as conn:
        await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        before = await _stored(conn, view)
        await conn.execute_core(update(entities).values(retired=True))
        await views.sync(conn)
        assert await _stored(conn, view) == before
        assert (
            await conn.execute_core(
                select(registered_tables.c.retired).where(registered_tables.c.id == view)
            )
        ).scalar_one() is False


async def _regain_phone(conn, customer: int, users: int) -> None:
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == users)
        .values(class_term_id=customer)
    )


def _column_of(view: int, name: str):
    return update(table_columns).where(
        table_columns.c.table_id == view, table_columns.c.column_name == name
    )


async def _compute(conn, view: int, *computed: tuple[str, str]) -> None:
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == view)
        .values(computed_columns=[{"name": n, "expression": e} for n, e in computed])
    )


async def test_the_name_of_a_computed_column_is_not_taken(control_plane, caplog):
    async with _conn(control_plane) as conn:
        customer, _users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        await _compute(conn, view, ("credit_limit", "upper(email)"))
        await _gain_credit_limit(conn, customer)
        with caplog.at_level(logging.WARNING, logger="provisa.entities.adopted"):
            await views.sync(conn)
        row, columns = await _stored(conn, view)
        assert not await views.sync(conn)
        await _compute(conn, view)
        assert await views.sync(conn)
        _row, later = await _stored(conn, view)
    assert "credit_limit" not in columns
    assert [c["name"] for c in row["computed_columns"]] == ["credit_limit"]
    assert any("computed column 'credit_limit'" in r.getMessage() for r in caplog.records)
    assert "credit_limit" in later


async def test_the_name_of_a_retired_column_is_not_taken(control_plane, caplog):
    async with _conn(control_plane) as conn:
        customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        await conn.execute_core(_column_of(view, "phone").values(alias="credit_limit"))
        await _lose_phone(conn, users)
        await views.sync(conn)
        await _gain_credit_limit(conn, customer)
        with caplog.at_level(logging.WARNING, logger="provisa.entities.adopted"):
            await views.sync(conn)
        _row, columns = await _stored(conn, view)
        assert not await views.sync(conn)
        await _regain_phone(conn, customer, users)
        await views.sync(conn)
        _row, later = await _stored(conn, view)
        assert not await views.sync(conn)
    assert "credit_limit" not in columns
    assert any("retired column 'phone'" in r.getMessage() for r in caplog.records)
    # The column whose name it is has it again.
    assert later["phone"]["alias"] == "credit_limit"
    assert "credit_limit" not in later


async def test_a_column_left_out_stays_out_when_the_entity_loses_it_and_has_it_again(
    control_plane,
):
    async with _conn(control_plane) as conn:
        customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn, left_out=("phone",))
        await views.sync(conn)
        await _lose_phone(conn, users)
        await views.sync(conn)
        row, _columns = await _stored(conn, view)
        assert not await views.sync(conn)
        await _regain_phone(conn, customer, users)
        await views.sync(conn)
        _row, later = await _stored(conn, view)
        assert not await views.sync(conn)
    assert "phone" in row["golden_record"]["columns"]
    assert "phone" not in later
    assert "email" in later  # one it lost, and did not leave out


async def test_a_column_taken_out_while_it_was_kept_empty_stays_out(control_plane):
    async with _conn(control_plane) as conn:
        customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        await _compute(conn, view, ("dialled", "upper(phone)"))
        await _lose_phone(conn, users)
        await views.sync(conn)
        assert "phone" in (await _stored(conn, view))[1]
        # Its adopter drops the column with the one computed from it.
        await _compute(conn, view)
        await conn.execute_core(_column_of(view, "phone").values(retired=True))
        await views.sync(conn)
        await _regain_phone(conn, customer, users)
        await views.sync(conn)
        _row, later = await _stored(conn, view)
    assert "phone" not in later
    assert "email" in later


@pytest.mark.parametrize("left_out", [(), ("display_name",)])
async def test_a_view_recording_no_columns_follows_an_entity_that_lost_one(control_plane, left_out):
    async with _conn(control_plane) as conn:
        customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn, recorded=False, left_out=left_out)
        await _lose_phone(conn, users)
        await _gain_credit_limit(conn, customer)
        assert await views.sync(conn)
        row, columns = await _stored(conn, view)
        sql, names = await _offered(conn)
        assert not await views.sync(conn)
    assert sorted(columns) == sorted(set(names) - set(left_out))
    assert "credit_limit" in columns and "phone" not in columns
    assert row["view_sql"] == sql


async def test_a_column_the_entity_has_again_is_as_it_was(control_plane):
    mask = MaskEntry(mask=Mask(type="constant", value="hidden")).model_dump()
    async with _conn(control_plane) as conn:
        customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        await conn.execute_core(
            _column_of(view, "phone").values(visible_to=["steward"], masks=[mask], alias="tel")
        )
        await _lose_phone(conn, users)
        await views.sync(conn)
        assert "phone" not in (await _stored(conn, view))[1]
        await _regain_phone(conn, customer, users)
        assert await views.sync(conn)
        _row, columns = await _stored(conn, view)
        assert not await views.sync(conn)
    phone = columns["phone"]
    assert (phone["visible_to"], phone["alias"]) == (["steward"], "tel")
    assert [{**m, "why": None} for m in phone["masks"]] == [mask]


async def test_a_column_whose_name_was_taken_since_returns_when_it_is_free(control_plane):
    async with _conn(control_plane) as conn:
        customer, users = await _model(conn)
        await views.sync(conn)
        view = await _adopt(conn)
        await conn.execute_core(_column_of(view, "phone").values(alias="tel"))
        await _lose_phone(conn, users)
        await views.sync(conn)
        await _compute(conn, view, ("tel", "upper(hub_key)"))
        await _regain_phone(conn, customer, users)
        await views.sync(conn)
        _row, columns = await _stored(conn, view)
        assert not await views.sync(conn)
        await _compute(conn, view)
        await views.sync(conn)
        _row, later = await _stored(conn, view)
    assert "phone" not in columns and "email" in columns
    assert later["phone"]["alias"] == "tel"
