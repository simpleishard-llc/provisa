# Copyright (c) 2026 Kenneth Stott
# Canary: b6f20d94-1e57-4c8a-a3d6-07c94be8f215
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03): LOOKUP IS A KIND -- a lookup relationship feeds the referencing
entity's attributes with the referenced row's columns, named by table and column -- and ONE-TO-ONE
CHECK IS INCREMENTAL -- a build checks each lookup and each one-to-one feeding attributes against
the data, over the keys changed since the last check where the table declares a watermark, and a
table whose data breaks it contributes no attributes. A real control plane (embedded PostgreSQL)
and a build on DuckDB."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import duckdb
import pytest
from sqlalchemy import insert, update
from sqlglot import exp

from provisa.core.schema_org import registered_tables, relationships, table_columns
from provisa.entities import groundings, store, views
from provisa.entities.attribute_checks import checked
from provisa.entities.build import referring_ref
from provisa.mv.view_inputs import table_refs
from tests.unit.test_entity_attributes_from_term import _conn, _ref, _table, _term
from tests.helpers import KEYRING

PETS = (
    [
        ("id", "integer"),
        ("pet_name", "varchar"),
        ("status_code", "varchar"),
        ("changed_at", "timestamp"),
    ],
    [
        (1, "Rex", "A", "2026-12-01 00:00:00"),
        (2, "Tom", "F", "2026-12-01 00:00:00"),
    ],
)
STATUSES = (
    [("code", "varchar"), ("label", "varchar"), ("changed_at", "timestamp")],
    [("A", "Adopted", "2026-12-01 00:00:00"), ("F", "Fostered", "2026-12-01 00:00:00")],
)
CHIPS = (
    [("id", "integer"), ("pet_id", "integer"), ("maker", "varchar"), ("changed_at", "timestamp")],
    [(7, 1, "Acme", "2026-11-20 00:00:00"), (8, 2, "Bolt", "2026-12-01 00:00:00")],
)
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
DAY = 86400


async def _relate(
    conn, rel_id, source, target, *, kind="lookup", cardinality="many-to-one"
) -> None:
    await conn.execute_core(
        insert(relationships).values(
            id=rel_id,
            relation_kind=kind,
            relation_kind_confirmed=True,
            source_table_id=source[0],
            source_column=source[1],
            target_table_id=target[0],
            target_column=target[1],
            cardinality=cardinality,
        )
    )


async def _watermark(conn, *table_ids) -> None:
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id.in_(table_ids))
        .values(watermark_column="changed_at")
    )


async def _model(conn, *, lookup: bool = True) -> dict[str, int]:
    """The pet Class grounding pets, whose status_code looks up statuses (of no Class)."""
    pet = await _term(conn, "pet")
    pets = await _table(conn, "pets", PETS, cls=pet)
    statuses = await _table(conn, "statuses", STATUSES)
    await _ref(conn, pet, pets, "pet_name")
    await groundings.confirm_role(conn, pets, "pet_name", role="name", key_space=None, by="s")
    if lookup:
        await _relate(conn, "pet_status", (pets, "status_code"), (statuses, "code"))
    await store.create_entity(conn, pet, by="s")
    return {"pet": pet, "pets": pets, "statuses": statuses}


def _db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA src")
    for name, (columns, rows) in {"pets": PETS, "statuses": STATUSES, "chips": CHIPS}.items():
        con.execute(f"CREATE TABLE src.{name} ({', '.join(f'{c} {t}' for c, t in columns)})")
        for row in rows:
            con.execute(f"INSERT INTO src.{name} VALUES ({', '.join('?' * len(row))})", row)
    return con


async def _plan(conn, name: str = "pet"):
    from provisa.entities.plans import load_plans

    async def table_ref(row: dict) -> exp.Table:
        return exp.table_(row["table_name"], db="src")

    [plan] = [p for p in await load_plans(conn, table_ref) if p.entity.name == name]
    return plan


def _reader(con, log: list[str] | None = None):
    async def read(statement: exp.Expr) -> list[tuple]:
        sql = statement.sql("duckdb")
        if log is not None:
            log.append(sql)
        return con.execute(sql).fetchall()

    return read


async def _attribute_values(con, plan, role: str = "attribute") -> set[tuple]:
    from provisa.entities.runner import EngineStore, ScanBook, refresh_plan
    from provisa.entities.served import values_table
    from tests.unit.test_entities_runner import FakeRuntime, Signals

    built = EngineStore(FakeRuntime(con), catalog=None, reason="test")
    await refresh_plan(
        plan, built, book=ScanBook(), now="2026-12-12 09:00:00", signals=Signals(), keys=KEYRING
    )
    served = values_table(plan.entity.name)
    table = built.table(served.schema_name, served.table_name).sql("duckdb")
    return {
        tuple(r)
        for r in con.execute(
            f"SELECT key_space, value, source_ref FROM {table} WHERE role = '{role}'"
        ).fetchall()
    }


@pytest.mark.asyncio
async def test_a_record_names_its_source_tables_as_sql_serves_them(control_plane):
    """REQ-2281 (amended 2026-12-28, THE GOLDEN RECORD NAMES ITS SOURCES): by the table's alias,
    never the name it is registered by; a table only looked up in is no source."""
    con = _db()
    async with _conn(control_plane) as conn:
        ids = await _model(conn)
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == ids["pets"])
            .values(alias="animals")
        )
        plan = await _plan(conn)
    kept = await _attribute_values(con, plan, role="source")
    assert {name for _space, name, _ref in kept} == {"animals"}
    # Told by a column of its own, never by the lookup table's: a reader of that table alone is
    # not told what refers to it.
    refs = {ref for _space, _name, ref in kept}
    assert refs == {"pets.pet_name", referring_ref("pets.status_code"), "pets.changed_at"}
    # Each is a column the entity is known to read: one that is not would withhold the names a
    # steward's alias gives from every role.
    async with _conn(control_plane) as conn:
        await store.record_value_sources(conn, "pet", refs)
        entity = await store.get_entity(conn, "pet")
    assert entity is not None
    assert [r for r in entity["value_sources"] if r["table_id"] is None] == []


def _attributes(plan) -> set[str]:
    return {g.key_space for g in plan.groundings if g.role == "attribute"}


@pytest.mark.asyncio
async def test_a_lookups_columns_are_attributes_named_by_table_and_column(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _model(conn)
        found = await groundings.entity_sources(conn, "pet")
        held = [s for s in found if s["lookup"] is not None]
        # A steward's survivorship choice takes a looked up attribute as any other.
        await store.update_entity(
            conn, "pet", attribute_survivorship={"statuses.label": "most_recent"}
        )
        plan = await _plan(conn)
    assert {s["key_space"] for s in held} == {"statuses.label", "statuses.changed_at"}
    assert {(s["table_id"], s["column_name"], s["role"]) for s in held} == {
        (ids["pets"], "status_code", "attribute")
    }
    # The lookup table is no source of the entity, so nothing of it names or identifies a row.
    assert ids["statuses"] not in {s["table_id"] for s in found}
    # Yet a change to it refreshes the entity: the link view reading pets reads the lookup table
    # too, so the materialized views' event graph reaches the entity from it.
    reads = {
        tuple(ref[-2:])
        for domain_id in plan.domains
        for ref in table_refs(views.link_definition(domain_id, [plan], []).sql(dialect="postgres"))
    }
    assert ("src", "statuses") in reads


@pytest.mark.asyncio
async def test_the_lookup_table_is_the_one_side_whichever_end_it_is(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _model(conn, lookup=False)
        await _relate(
            conn,
            "status_pets",
            (ids["statuses"], "code"),
            (ids["pets"], "status_code"),
            cardinality="one-to-many",
        )
        found = await groundings.entity_attributes(conn, ids["pet"])
    assert {a["attribute"] for a in found if a["lookup"] is not None} == {
        "statuses.label",
        "statuses.changed_at",
    }


@pytest.mark.asyncio
async def test_two_lookups_of_one_table_are_two_facts(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _model(conn)
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["pets"], column_name="prior_code", data_type="varchar"
            )
        )
        await _relate(conn, "pet_prior", (ids["pets"], "prior_code"), (ids["statuses"], "code"))
        found = await groundings.entity_attributes(conn, ids["pet"])
    assert {a["attribute"] for a in found if a["lookup"] is not None} >= {
        "status_code.statuses.label",
        "prior_code.statuses.label",
    }


@pytest.mark.asyncio
async def test_a_parameterized_lookup_table_feeds_nothing(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _model(conn)
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["statuses"],
                column_name="lang",
                data_type="varchar",
                native_filter_type="query_param",
            )
        )
        found = await groundings.entity_attributes(conn, ids["pet"])
    assert [a for a in found if a["lookup"] is not None] == []


@pytest.mark.asyncio
async def test_a_build_reads_each_rows_looked_up_values(control_plane):
    con = _db()
    async with _conn(control_plane) as conn:
        await _model(conn)
        plan = await _plan(conn)
    values = await _attribute_values(con, plan)
    assert {v for v in values if v[0] == "statuses.label"} == {
        ("statuses.label", "Adopted", "statuses.label"),
        ("statuses.label", "Fostered", "statuses.label"),
    }
    # A change to the lookup table rebuilds the observations holding its values.
    assert "statuses" in {t.table_name for t in plan.signalled}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "broken",
    [
        "INSERT INTO src.statuses VALUES ('A', 'Again', '2026-12-02')",
        "INSERT INTO src.pets VALUES (3, 'Zed', 'X', '2026-12-02')",
    ],
    ids=["key held twice", "key not held"],
)
async def test_a_lookup_the_data_breaks_feeds_no_attributes(control_plane, broken):
    con = _db()
    con.execute(broken)
    async with _conn(control_plane) as conn:
        await _model(conn)
        plan = await checked(await _plan(conn), {}, _reader(con), now=NOW, full_every=DAY)
    assert "statuses.label" not in _attributes(plan)
    assert {v[0] for v in await _attribute_values(con, plan)} == {"changed_at"}


async def _chips(conn, ids) -> None:
    """chips, a second table of the pet Class, joined to pets one-to-one by identity."""
    chips = await _table(conn, "chips", CHIPS, cls=ids["pet"])
    await _relate(
        conn,
        "chip_pet",
        (chips, "pet_id"),
        (ids["pets"], "id"),
        kind="identity",
        cardinality="one-to-one",
    )
    await _watermark(conn, chips, ids["pets"])


@pytest.mark.asyncio
async def test_a_one_to_one_the_data_breaks_withholds_the_repeating_tables_attributes(
    control_plane,
):
    con = _db()
    async with _conn(control_plane) as conn:
        await _chips(conn, await _model(conn, lookup=False))
        plan = await _plan(conn)
    states: dict = {}
    clean = await checked(plan, states, _reader(con), now=NOW, full_every=DAY)
    assert clean is plan and "maker" in _attributes(clean)
    con.execute("INSERT INTO src.chips VALUES (9, 1, 'Cog', '2026-12-03')")
    broken = await checked(plan, states, _reader(con), now=NOW + timedelta(hours=1), full_every=DAY)
    held = {(g.table_name, g.key_space) for g in broken.groundings if g.role == "attribute"}
    assert ("chips", "maker") not in held
    assert ("pets", "status_code") in held
    # Mended: the check that found something is run in full, so the table contributes again.
    con.execute("DELETE FROM src.chips WHERE id = 9")
    mended = await checked(plan, states, _reader(con), now=NOW + timedelta(hours=2), full_every=DAY)
    assert "maker" in _attributes(mended)


@pytest.mark.asyncio
async def test_a_check_reads_the_changed_keys_and_everything_on_its_schedule(control_plane):
    con = _db()
    async with _conn(control_plane) as conn:
        await _chips(conn, await _model(conn, lookup=False))
        plan = await _plan(conn)
    states: dict = {}
    first: list[str] = []
    await checked(plan, states, _reader(con, first), now=NOW, full_every=DAY)
    assert not any(">=" in sql for sql in first)
    # A repeat whose rows are dated before the last build is no changed key: only the scheduled
    # full check reads it.
    con.execute("INSERT INTO src.chips VALUES (9, 1, 'Cog', '2026-11-01')")
    later: list[str] = []
    held = await checked(
        plan, states, _reader(con, later), now=NOW + timedelta(hours=1), full_every=DAY
    )
    assert "maker" in _attributes(held)
    assert sum(">=" in sql for sql in later) == len(plan.checks)
    full = await checked(plan, states, _reader(con), now=NOW + timedelta(days=1), full_every=DAY)
    assert "maker" not in _attributes(full)


@pytest.mark.asyncio
async def test_a_row_its_table_does_not_date_is_always_checked(control_plane):
    con = _db()
    async with _conn(control_plane) as conn:
        await _chips(conn, await _model(conn, lookup=False))
        plan = await _plan(conn)
    states: dict = {}
    await checked(plan, states, _reader(con), now=NOW, full_every=DAY)
    con.execute("INSERT INTO src.chips VALUES (9, 1, 'Cog', NULL)")
    found = await checked(plan, states, _reader(con), now=NOW + timedelta(hours=1), full_every=DAY)
    assert "maker" not in _attributes(found)


@pytest.mark.asyncio
async def test_a_table_with_no_watermark_is_checked_whole_every_build(control_plane):
    con = _db()
    async with _conn(control_plane) as conn:
        await _model(conn)
        plan = await _plan(conn)
    states: dict = {}
    await checked(plan, states, _reader(con), now=NOW, full_every=DAY)
    con.execute("INSERT INTO src.statuses VALUES ('A', 'Again', '2026-11-01')")
    found = await checked(plan, states, _reader(con), now=NOW + timedelta(hours=1), full_every=DAY)
    assert "statuses.label" not in _attributes(found)
