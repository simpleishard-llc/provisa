# Copyright (c) 2026 Kenneth Stott
# Canary: 48b2d8af-9592-4837-968e-7b1bc0e26623
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""A computed column is grounded, claimed and resolved as any column is (REQ-2378).

It is stored on its table's row, not in ``table_columns``: each case names a step that reads a
column and must read a computed one too."""

# Requirements: REQ-2378, REQ-2141, REQ-2281, REQ-2152

from __future__ import annotations

import types

import duckdb
import pytest
import sqlglot
from sqlalchemy import delete, select, update

import provisa.api.app as appmod
from provisa.compiler.computed_expand import expanded, type_of, types_of
from provisa.compiler.sql_types import is_integer_type
from provisa.compiler.stage2 import GovernanceContext
from provisa.core.models import Column, ComputedColumn, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories.computed_column import computed_reads
from provisa.core.schema_org import glossary_term_refs, registered_tables, tag_assignments
from provisa.entities import groundings, store
from provisa.entities.build import observation_select
from provisa.entities.governance import (
    held_inputs,
    held_whole,
    link_inputs,
    reads_whole,
    views_behind,
    with_link_masks,
    with_link_rules,
)
from provisa.entities.plans import load_plans
from provisa.entities.model import EntityRefused
from provisa.entities.served import HUB
from provisa.security.masking import MaskingRule, MaskType, mask_expression
from tests.unit import test_entities_store as entities
from tests.unit import test_glossary_class_grounding as classes
from tests.unit.gate_identity import grant, serve_every_column

#: No word of it names an employee, so only its tag puts it on the class.
BADGE = ComputedColumn(name="badge", expression="id || last_name")
FULL_NAME = ComputedColumn(name="full_name", expression="first_name || ' ' || last_name")


def _employees(*computed: ComputedColumn) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="m",
        table_name="employees",
        columns=[
            Column(name=c, data_type="text", visible_to=[], is_primary_key=c == "id")
            for c in ("id", "first_name", "last_name")
        ],
        computed_columns=list(computed),
        view_sql="SELECT 1",
    )


async def _save(db, *computed: ComputedColumn) -> int:
    async with db.acquire() as conn:
        await table_repo.upsert(conn, _employees(*computed))
        return await classes._table_id(conn, "employees")


async def _tags(conn, table_id: int) -> set[str]:
    rows = await conn.execute_core(
        select(tag_assignments.c.column_name).where(tag_assignments.c.table_id == table_id)
    )
    return {r.column_name for r in rows.fetchall()}


# --- the class it names -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_tagged_computed_column_is_its_own_tables_class_identifier(
    control_plane, monkeypatch
):
    serve_every_column(monkeypatch)
    async with classes._surface(control_plane, monkeypatch) as (db, _ids, _notified):
        table_id = await _save(db, BADGE)
        async with db.acquire() as conn:
            assert await classes._term_of(conn, "employees", "badge") != "employee"
            await classes._tag_identifier(conn, table_id, "badge")
            assert await classes._term_of(conn, "employees", "badge") == "employee"
        await _save(db, BADGE)  # saved again, it stays
        async with db.acquire() as conn:
            assert await classes._term_of(conn, "employees", "badge") == "employee"
            await classes._untag_identifier(conn, table_id, "badge")
            assert await classes._term_of(conn, "employees", "badge") != "employee"


@pytest.mark.asyncio
async def test_a_computed_column_added_by_a_later_save_is_grounded(control_plane, monkeypatch):
    serve_every_column(monkeypatch)
    async with classes._surface(control_plane, monkeypatch) as (db, _ids, _notified):
        table_id = await _save(db)
        async with db.acquire() as conn:
            assert await glossary_repo.get_term_by_ref(conn, table_id, "full_name") is None
        await _save(db, FULL_NAME)
        async with db.acquire() as conn:
            assert await glossary_repo.get_term_by_ref(conn, table_id, "full_name") is not None


@pytest.mark.asyncio
async def test_another_class_claims_a_tagged_computed_column(control_plane, monkeypatch):
    serve_every_column(monkeypatch)
    async with classes._visits(control_plane, monkeypatch) as (db, ids):
        table_id = await _save(db, FULL_NAME)
        async with db.acquire() as conn:
            await classes._tag_identifier(conn, table_id, "full_name")
        await classes._move(table_id, "full_name", ids["pet"])
        await _save(db, FULL_NAME)
        async with db.acquire() as conn:
            assert await classes._term_of(conn, "employees", "full_name") == "pet"


@pytest.mark.asyncio
async def test_tagging_one_saved_before_it_was_grounded_grounds_it(control_plane, monkeypatch):
    """Its table's last save made no ref for it: the tag does, and it is claimed at once."""
    serve_every_column(monkeypatch)
    async with classes._visits(control_plane, monkeypatch) as (db, ids):
        table_id = await _save(db, BADGE)
        async with db.acquire() as conn:
            await conn.execute_core(
                delete(glossary_term_refs).where(
                    glossary_term_refs.c.table_id == table_id,
                    glossary_term_refs.c.column_name == "badge",
                )
            )
            await classes._tag_identifier(conn, table_id, "badge")
            assert await classes._term_of(conn, "employees", "badge") == "employee"
        await classes._move(table_id, "badge", ids["pet"])
        async with db.acquire() as conn:
            assert await classes._term_of(conn, "employees", "badge") == "pet"


@pytest.mark.asyncio
async def test_a_column_one_reads_is_not_dropped(control_plane, monkeypatch):
    serve_every_column(monkeypatch)
    async with classes._surface(control_plane, monkeypatch) as (db, _ids, _notified):
        table_id = await _save(db, FULL_NAME)
        async with db.acquire() as conn:
            with pytest.raises(
                table_repo.ColumnReadByComputed, match="read by computed column.*full_name"
            ):
                await table_repo.drop_column(conn, table_id, "last_name", "employees")


@pytest.mark.asyncio
async def test_a_removed_computed_column_leaves_no_grounding_and_no_tag(control_plane, monkeypatch):
    serve_every_column(monkeypatch)
    async with classes._surface(control_plane, monkeypatch) as (db, _ids, _notified):
        table_id = await _save(db, FULL_NAME)
        async with db.acquire() as conn:
            await classes._tag_identifier(conn, table_id, "full_name")
            await classes._tag_identifier(conn, table_id, "last_name")
        await _save(db)
        async with db.acquire() as conn:
            assert await glossary_repo.get_term_by_ref(conn, table_id, "full_name") is None
            assert await _tags(conn, table_id) == {"last_name"}


# --- who is served it ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("served", "readable"),
    [(("id", "first_name", "last_name"), True), (("id", "first_name"), False)],
)
def test_it_is_served_to_a_role_served_every_column_it_reads(monkeypatch, served, readable):
    from provisa.api.admin.read_rights import reader_for_request

    _info, request = grant(monkeypatch, "glossary_rw")
    table = {
        "id": 7, "domain_id": "sales", "source_id": "pg", "schema_name": "public",
        "table_name": "employees",
        "columns": [{"column_name": c} for c in ("id", "first_name", "last_name")],
        "computed_columns": [FULL_NAME.model_dump()],
    }  # fmt: skip
    context = types.SimpleNamespace(
        tables={"employees": types.SimpleNamespace(table_id=7)},
        physical_to_sql={(7, c): c for c in served},
    )
    monkeypatch.setattr(appmod.state, "tables", [table], raising=False)
    monkeypatch.setattr(appmod.state, "contexts", {"test_role": context}, raising=False)
    monkeypatch.setattr(appmod.state, "role_build_inputs", {"withdrawn_tables": []}, raising=False)
    assert reader_for_request(request).column(7, "full_name") is readable


# --- the entity it names ------------------------------------------------------------------------


async def _staff(conn, expression: str = FULL_NAME.expression) -> tuple[int, int]:
    """A "staffer" term grounded to staff.full_name, computed: (term id, table id)."""
    term_id = await entities._term(conn, "staffer")
    table_id = await entities._table(
        conn,
        "staff",
        (("id", "integer"), ("first_name", "varchar"), ("last_name", "varchar")),
        id="primary",
    )
    await _define(conn, table_id, expression)
    await entities._ground(conn, term_id, table_id, "full_name")
    return term_id, table_id


async def _define(conn, table_id: int, expression: str) -> None:
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(computed_columns=[{"name": "full_name", "expression": expression}])
    )


async def _ref(c: dict) -> sqlglot.exp.Table:
    return sqlglot.exp.table_(c["table_name"], quoted=True)


@pytest.mark.asyncio
async def test_an_entity_is_built_from_a_computed_name(control_plane):
    async with entities._conn(control_plane) as conn:
        term_id, table_id = await _staff(conn)
        await groundings.confirm_role(
            conn, table_id, "full_name", role="name", key_space=None, by="steward"
        )
        await store.create_entity(conn, term_id, by="steward")
        [plan] = await load_plans(conn, _ref)
        await _define(conn, table_id, "last_name || ', ' || first_name")
        [changed] = await load_plans(conn, _ref)
    [grounding] = plan.groundings
    assert repr(changed.groundings[0]) != repr(grounding)  # a changed formula builds again
    con = duckdb.connect()
    con.execute("CREATE TABLE staff (id INTEGER, first_name VARCHAR, last_name VARCHAR)")
    con.execute("INSERT INTO staff VALUES (1, 'Ada', 'Lovelace'), (2, 'Alan', NULL)")
    read = observation_select(plan.entity, plan.groundings, "crm")
    assert read is not None
    rows = con.execute(
        sqlglot.transpile(read.sql(dialect="postgres"), read="postgres", write="duckdb")[0]
    )
    names = [d[0] for d in rows.description]
    assert {r[names.index("raw_value")] for r in rows.fetchall()} == {"Ada Lovelace"}


@pytest.mark.asyncio
async def test_its_role_is_judged_by_the_type_of_its_value(control_plane):
    async with entities._conn(control_plane) as conn:
        _term, table_id = await _staff(conn, "id * 2")
        with pytest.raises(EntityRefused):
            await groundings.confirm_role(
                conn, table_id, "full_name", role="name", key_space=None, by="steward"
            )
        [read] = (await computed_reads(conn, [table_id])).values()
        assert is_integer_type(read.data_type)


def test_a_table_answers_each_computed_columns_type():
    columns = [
        {"column_name": "first_name", "data_type": "varchar"},
        {"column_name": "last_name", "data_type": "varchar"},
    ]
    assert types_of("staff", [FULL_NAME.model_dump()], columns) == {"full_name": "varchar"}


def test_a_column_is_typed_by_its_exact_name():
    columns = [
        {"column_name": "First", "data_type": "varchar"},
        {"column_name": "first", "data_type": "integer"},
    ]
    computed = [{"name": "a", "expression": '"First"'}, {"name": "b", "expression": '"first"'}]
    assert types_of("staff", computed, columns) == {"a": "varchar", "b": "int"}


def test_a_type_its_inputs_do_not_tell_is_unknown():
    computed = [
        {"name": "a", "expression": "first || last"},
        {"name": "b", "expression": "a || '!'"},
        {"name": "c", "expression": "odd"},
        {"name": "d", "expression": "untyped"},
    ]
    known = {"first": "varchar", "last": "varchar", "odd": "no_such_type", "untyped": None}
    got = {n: type_of(e, known) for n, e in expanded("t", computed, list(known))}
    assert got == {"a": "varchar", "b": "varchar", "c": None, "d": None}


# --- who reads what it linked -------------------------------------------------------------------

_LINK, _STAFF = 9001, 7
_DECLARED = [
    {"table_id": _STAFF, "domain_id": "crm", "table_name": "staff", "column_name": "full_name",
     "formula": sqlglot.parse_one("first_name || ' ' || last_name", read="postgres"),
     "suggested": ()},
]  # fmt: skip


def _staff_table(last_name_to: list[str]) -> dict:
    return {
        "id": _STAFF, "source_id": "pg", "domain_id": "crm", "schema_name": "public",
        "table_name": "staff", "view_sql": None,
        "columns": [
            {"column_name": "id", "visible_to": ["a", "b"]},
            {"column_name": "first_name", "visible_to": ["a", "b"]},
            {"column_name": "last_name", "visible_to": last_name_to},
        ],
        "computed_columns": [FULL_NAME.model_dump()],
    }  # fmt: skip


_ROLES = [{"id": r, "domain_access": ["*"]} for r in ("a", "b")]


#: A role's rule on the link table: rows of its one input, and none of them (REQ-2281).
_ITS_OWN = "source_ref IN ('staff.full_name')"
_WITHHELD = f"({_ITS_OWN}) AND (source_ref <> 'staff.full_name')"


def _link_rules(rules: list[dict]) -> dict[str, str]:
    return {
        r["role_id"]: r["filter_expr"].sql(dialect="postgres")
        for r in rules
        if r["table_id"] == _LINK
    }


def test_its_links_are_withheld_from_a_role_not_served_a_column_it_reads():
    tables = [_staff_table(["a"])]
    inputs = link_inputs(_DECLARED, {"crm": _LINK}, views_behind(tables, {}))
    rules = _link_rules(with_link_rules([], tables, inputs, _ROLES))
    assert rules == {"a": _ITS_OWN, "b": _WITHHELD}


def test_a_row_rule_on_its_table_selects_its_values_by_their_expression():
    tables = [_staff_table(["a", "b"])]
    inputs = link_inputs(_DECLARED, {"crm": _LINK}, views_behind(tables, {}))
    rule = {"role_id": "a", "table_id": _STAFF, "right": "R",
            "filter_expr": sqlglot.parse_one("id > 1", read="postgres")}  # fmt: skip
    rules = _link_rules(with_link_rules([rule], tables, inputs, _ROLES))
    read = 'SELECT "first_name" || \' \' || "last_name" FROM "crm"."staff" WHERE id > 1'
    assert read in rules["a"]
    assert rules["b"] == _ITS_OWN


def test_a_mask_on_one_column_it_reads_hides_the_whole_value_in_its_links():
    tables = [_staff_table(["a", "b"])]
    inputs = link_inputs(_DECLARED, {"crm": _LINK}, views_behind(tables, {}))
    dots = MaskingRule(mask_type=MaskType.regex, pattern=".", replace="x")
    masks = with_link_masks({(_STAFF, "a"): {"last_name": (dots, "varchar")}}, inputs)
    rule, _type = masks[(_LINK, "a")]["raw_value"]
    sql = mask_expression(rule, sqlglot.exp.column("raw_value", quoted=True), "varchar").sql(
        dialect="postgres"
    )
    assert "'staff.full_name' THEN '****'" in sql
    assert (_LINK, "b") not in masks


def test_it_is_read_whole_by_a_role_reading_whole_what_it_reads():
    gov = GovernanceContext()
    stored = ["id", "first_name", "last_name"]
    gov.all_columns = {_STAFF: [(c, "varchar") for c in stored]}
    gov.visible_columns = {_STAFF: None}
    gov.computed_columns = {_STAFF: expanded("staff", [FULL_NAME.model_dump()], stored)}
    assert reads_whole(_STAFF, {"full_name"}, gov)
    gov.masking_rules = {(_STAFF, "last_name"): ("rule", "varchar")}
    assert not reads_whole(_STAFF, {"full_name"}, gov)
    gov.masking_rules = {(_STAFF, "full_name"): ("rule", "varchar")}  # a rule on it (REQ-2278)
    assert not reads_whole(_STAFF, {"full_name"}, gov)
    gov.masking_rules, gov.computed_withheld = {}, frozenset({(_STAFF, "full_name")})
    assert not reads_whole(_STAFF, {"full_name"}, gov)


def test_a_mask_or_a_hide_on_it_holds_in_its_links():
    tables = [_staff_table(["a", "b"])]
    inputs = link_inputs(_DECLARED, {"crm": _LINK}, views_behind(tables, {}))
    dots = MaskingRule(mask_type=MaskType.regex, pattern=".", replace="x")
    masks = with_link_masks({(_STAFF, "a"): {"full_name": (dots, "varchar")}}, inputs)
    assert "raw_value" in masks[(_LINK, "a")]
    tables[0]["computed_columns"][0]["visible_to"] = ["a"]
    rules = _link_rules(with_link_rules([], tables, inputs, _ROLES))
    assert rules == {"a": _ITS_OWN, "b": _WITHHELD}


_HUB_ID = 60


@pytest.mark.parametrize(
    ("last_name_to", "full_name_to", "masks", "whole"),
    [
        (["a", "b"], None, {}, {"a", "b"}),
        (["a"], None, {}, {"a"}),
        (["a", "b"], ["a"], {}, {"a"}),
        (["a", "b"], None, {(_STAFF, "b"): {"last_name": ("rule", "varchar")}}, {"a"}),
        (["a", "b"], None, {(_STAFF, "b"): {"full_name": ("rule", "varchar")}}, {"a"}),
    ],
    ids=["served", "input hidden", "hidden", "input masked", "masked"],
)
def test_its_golden_records_name_is_shown_to_a_role_reading_it_whole(
    last_name_to, full_name_to, masks, whole
):
    staff = _staff_table(last_name_to)
    if full_name_to is not None:
        staff["computed_columns"][0]["visible_to"] = full_name_to
    hub = {
        "id": _HUB_ID, "source_id": "__derived__", "domain_id": "entities", "table_name": "staffer",
        "view_sql": None, "computed_columns": [],
        "columns": [{"column_name": "display_name", "visible_to": []}],
    }  # fmt: skip
    declared = [{**_DECLARED[0], "entity": "staffer", "role": "name", "lookup": None}]
    entity = {"name": "staffer", "alias_lists": [], "value_sources": []}
    tables = [staff, hub]
    inputs = held_inputs([entity], declared, {(HUB, "staffer"): _HUB_ID}, tables, {})
    read = held_whole([], tables, inputs, _ROLES, masks)
    assert {role for role, table_id in read if table_id == _HUB_ID} == whole


def test_a_computed_column_suggested_first_is_still_read_by_its_expression():
    [computed] = _DECLARED
    stored = {
        **computed,
        "column_name": "id",
        "formula": None,
        "suggested": ((computed["column_name"], "rel-1", 0.8),),
    }
    inputs = link_inputs([stored, computed], {"crm": _LINK}, {})
    [read] = [i for i in inputs if i.column_name == computed["column_name"]]
    assert set(read.columns) == {"first_name", "last_name"}
