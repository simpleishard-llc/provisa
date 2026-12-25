# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2c81f4-7a36-4e0b-93c8-1f6be4d07a52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): what a build, a scan and a deploy
record of where an entity's values came from, and the one decision every read of them takes. A
value is shown where every column it came from is read whole; one whose columns are not known is
shown to nobody."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.entities import store
from provisa.entities.governance import (
    held_inputs,
    held_whole,
    with_held_masks,
    with_held_rules,
)
from provisa.entities.served import HUB, VALUES
from provisa.entities.text import found
from provisa.entities.text.ner import ADD, Proposal
from provisa.entities.text.scope import ScanTarget
from provisa.security.masking import mask_expression
from tests.unit import test_entities_build as build
from tests.unit.test_entities_build import con  # noqa: F401
from tests.unit.test_entities_router import _create, ground_name, plane  # noqa: F401

_HUB = 901
_VALUES = 902
_IDS = {(HUB, "party"): _HUB, (VALUES, "party"): _VALUES}
_FULL = "international business machines"


def _table(tid: int, domain: str, name: str, columns: dict[str, list[str]]) -> dict:
    """A registered table; ``columns``: each column's readers."""
    return {
        "id": tid,
        "domain_id": domain,
        "table_name": name,
        "columns": [{"column_name": c, "visible_to": r} for c, r in columns.items()],
    }


def _roles(*ids: str) -> list[dict]:
    return [{"id": i, "domain_access": ["*"]} for i in ids]


def _fed(tid: int, domain: str, table: str, column: str, role: str = "name") -> dict:
    return {
        "entity": "party",
        "table_id": tid,
        "domain_id": domain,
        "table_name": table,
        "column_name": column,
        "role": role,
        "lookup": None,
    }


def _where(rules: list[dict], role: str, table_id: int) -> str:
    [rule] = [r for r in rules if (r["role_id"], r["table_id"]) == (role, table_id)]
    return sqlglot.transpile(rule["filter_expr"].sql(dialect="postgres"), "postgres", "duckdb")[0]


def _entity(**extra) -> dict:
    return {"name": "party", "alias_lists": [], "value_sources": [], **extra}


# -- a name matched through an alias of another column ----------------------------------------------


def _shown(con, entity, declared, tables, role):  # noqa: F811
    inputs = held_inputs([entity], declared, [], [], _IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("a", "b"), {})
    values = con.execute(
        f'SELECT value FROM "values_party" WHERE {_where(rules, role, _VALUES)}'
    ).fetchall()
    # A hub row is served to every role, its name to one reading its source (amended 2026-12-23).
    masks = with_held_masks([], tables, inputs, _roles("a", "b"), {}).get((_HUB, role), {})
    names = [
        mask_expression(masks[c][0], sqlglot.exp.column(c), "varchar").sql("duckdb") if masks else c
        for c in ("display_name", "norm_name")
    ]
    rows = "TRUE" if masks else _where(rules, role, _HUB)
    hub = con.execute(f'SELECT {", ".join(names)} FROM "hub_party" WHERE {rows}').fetchall()
    assert len(hub) == con.execute('SELECT count(*) FROM "hub_party"').fetchone()[0]
    return {v for (v,) in values}, hub


def _by_list(con):  # noqa: F811
    con.execute("CREATE TABLE orders (order_id INTEGER, buyer VARCHAR)")
    con.execute("INSERT INTO orders VALUES (1, 'IBM')")
    build._nicknames(con, [("International Business Machines", "IBM")], scored=False)
    build._refresh(con, [build._g("sales", "orders", "buyer", "name")], alias_lists=[build._list()])
    entity = _entity(
        alias_lists=[{"table_id": 2, "alias_column": "nick", "canonical_column": "canon"}]
    )
    tables = [
        _table(1, "sales", "orders", {"buyer": ["a", "b"]}),
        _table(2, "ref", "nicknames", {"canon": ["a"], "nick": ["a"]}),
    ]
    return entity, [_fed(1, "sales", "orders", "buyer")], tables


def _by_column(con):  # noqa: F811
    build._companies(con, rows=[("International Business Machines", "IBM")])
    build._buyers(con, "IBM")
    build._refresh(con, build._alias_groundings())
    declared = [
        _fed(1, "sales", "orders", "buyer"),
        _fed(2, "crm", "companies", "cname"),
        _fed(2, "crm", "companies", "aka", "alias"),
    ]
    tables = [
        _table(1, "sales", "orders", {"buyer": ["a", "b"]}),
        _table(2, "crm", "companies", {"cname": ["a"], "aka": ["a"]}),
    ]
    return _entity(), declared, tables


def _by_steward(con):  # noqa: F811
    con.execute("CREATE TABLE orders (order_id INTEGER, buyer VARCHAR)")
    con.execute("INSERT INTO orders VALUES (1, 'IBM')")
    con.execute("CREATE TABLE companies (id INTEGER, cname VARCHAR)")
    con.execute("INSERT INTO companies VALUES (1, 'International Business Machines')")
    build._refresh(
        con,
        [
            build._g("sales", "orders", "buyer", "name"),
            build._g("crm", "companies", "cname", "name", key_columns=("id",)),
        ],
        entity=build.Entity(name="party", aliases={"ibm": _FULL}),
    )
    tables = [
        _table(1, "sales", "orders", {"buyer": ["a", "b"]}),
        _table(2, "crm", "companies", {"cname": ["a"]}),
    ]
    declared = [_fed(1, "sales", "orders", "buyer"), _fed(2, "crm", "companies", "cname")]
    return _entity(), declared, tables


_BUILT = [_by_list, _by_column, _by_steward]


@pytest.mark.parametrize("built", _BUILT)
def test_a_name_an_alias_stands_for_is_read_from_both_columns(con, built):  # noqa: F811
    entity, declared, tables = built(con)
    values, hub = _shown(con, entity, declared, tables, "b")
    assert values <= {"ibm"}
    assert _FULL not in str(hub)
    values, _hub = _shown(con, entity, declared, tables, "a")
    assert {"ibm", _FULL} <= values


@pytest.mark.parametrize("built", _BUILT)
def test_a_link_records_the_rows_own_value(con, built):  # noqa: F811
    built(con)
    rows = con.execute(
        "SELECT norm_value FROM \"links_sales\" WHERE source_ref = 'orders.buyer'"
    ).fetchall()
    assert rows and {v for (v,) in rows} == {"ibm"}


@pytest.mark.parametrize("built", [_by_column, _by_steward])
def test_the_rows_of_an_alias_and_its_name_are_still_one_hub_row(con, built):  # noqa: F811
    built(con)
    assert con.execute('SELECT count(*) FROM "hub_party" WHERE NOT retired').fetchone() == (1,)


def test_a_source_recorded_with_no_column_is_withheld_whatever_shares_its_reference():
    tables = [_table(1, "crm", "customers", {"name": ["a"]})]
    entity = _entity(
        value_sources=[{"ref": "customers.name", "table_id": None, "column_name": None}]
    )
    declared = [_fed(1, "crm", "customers", "name")]
    inputs = held_inputs([entity], declared, [], [], _IDS, tables, {})
    assert held_whole([], tables, inputs, _roles("a"), {}) == frozenset()


# -- names found in text ----------------------------------------------------------------------------


@pytest.fixture
def texts(plane, monkeypatch):  # noqa: F811
    _term, ids = plane
    target = ScanTarget(ids["customers"], "pg", "public", "customers", "crm", "email")

    async def load_targets(_conn):
        return [target]

    monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
    return target


async def _a_name_of_no_text(conn) -> None:
    from provisa.core.schema_org import text_entity_names

    await conn.execute_core(
        insert(text_entity_names).values(
            entity="text_person",
            norm_value="ada lovelace",
            display_value="Ada LOVELACE",
            confidence=0.9,
            mentions=4,
            examples=["Ada LOVELACE"],
            approved=True,
            found_by="model",
        )
    )


def _reads_found(builtin: list[dict], target: ScanTarget) -> bool:
    tables = [_table(target.table_id, "crm", "customers", {"email": ["a"]})]
    ids = {(HUB, "text_person"): 911, (VALUES, "text_person"): 912}
    inputs = held_inputs([], [], builtin, [(target.table_id, "email")], ids, tables, {})
    return held_whole([], tables, inputs, _roles("a"), {}) == {("a", 911), ("a", 912)}


@pytest.mark.asyncio
async def test_a_found_name_of_no_recorded_text_is_withheld_until_a_scan_finds_it(texts):
    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
        await store.record_value_sources(conn, "text_person", ())
        assert not _reads_found(await found.builtin_held_rows(conn), texts)

        recorded = await found.record_proposals(
            conn,
            [Proposal("text_person", "Ada Lovelace", 0.7, ADD, (0, 12))],
            {("text_person", "Ada Lovelace"): "ada lovelace"},
            texts,
        )
        # Its hub row is refreshed with it: it holds the name as this text writes it.
        assert recorded.added == {"text_person"} and recorded.told
        [row] = await found.found_values(conn)
        assert (row["display_value"], row["mentions"], row["examples"]) == (
            "Ada Lovelace",
            1,
            ["Ada Lovelace"],
        )
        assert _reads_found(await found.builtin_held_rows(conn), texts)


@pytest.mark.asyncio
@pytest.mark.parametrize(("approved", "whole"), [(True, False), (False, True)])
async def test_a_name_of_no_recorded_text_is_held_alone_while_it_is_approved(
    texts, approved, whole
):
    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
        await found.decide_value(conn, "text_person", "ada lovelace", approve=approved, by="s")
        await found.record_found_sources(conn, "text_person", [(texts.table_id, "email")])
        assert await found.untold_values(conn, "text_person") == ("ada lovelace",)
        rows = await found.builtin_held_rows(conn)
    assert _reads_found(rows, texts) is whole
    tables = [_table(texts.table_id, "crm", "customers", {"email": ["a"]})]
    ids = {(HUB, "text_person"): _HUB, (VALUES, "text_person"): _VALUES}
    inputs = held_inputs([], [], rows, [(texts.table_id, "email")], ids, tables, {})
    where = _where(with_held_rules([], tables, inputs, _roles("a"), {}), "a", _VALUES)
    # The entity's other found names are read; that one is not.
    assert f"'{build.FOUND_SOURCE}'" in where
    assert build.FOUND_UNTOLD not in where


@pytest.mark.asyncio
async def test_the_found_names_page_shows_only_names_of_a_recorded_text(texts, monkeypatch):
    from provisa.api import _entity_admission
    from provisa.api.admin import entity_text_router as router

    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
        await found.record_proposals(
            conn,
            [Proposal("text_person", "Grace Hopper", 0.7, ADD, (0, 12))],
            {("text_person", "Grace Hopper"): "grace hopper"},
            texts,
        )
    monkeypatch.setattr(router, "_require_reader", lambda _r: None)
    monkeypatch.setattr(router, "_is_steward", lambda _r: True)
    monkeypatch.setattr(_entity_admission.KeptReads, "texts", lambda self, scanned: bool(scanned))

    async def kept_reads(_conn, role_id):
        return _entity_admission.KeptReads(SimpleNamespace(tables=[]), role_id, None, [], {}, {})

    monkeypatch.setattr(_entity_admission, "kept_reads", kept_reads)
    page = await router.list_found_values(SimpleNamespace(state=SimpleNamespace(role="a")))
    assert [v["display_value"] for v in page["values"]] == ["Grace Hopper"]
    assert page["hidden_count"] == 1


@pytest.mark.asyncio
async def test_a_scan_records_its_text_before_its_names(texts):
    from provisa.api import _entity_text

    source = _entity_text.EngineTextSource(appmod.state)
    # The second name breaks a constraint of its table: the first stays.
    unscored = Proposal("text_organization", "Globex", None, ADD, (0, 6))  # type: ignore[arg-type]
    with pytest.raises(Exception, match="confidence"):
        await source.settle(
            texts, [Proposal("text_person", "Ada Lovelace", 0.9, ADD, (0, 12)), unscored]
        )
    assert source.found_in == {(texts.table_id, "email")}


@pytest.mark.asyncio
async def test_the_rules_are_read_again_once_a_names_text_is_known(texts, monkeypatch):
    from provisa.api import _entity_tables, _entity_text

    did = []

    async def refresh_entities(names, *, edges):
        did.append(names)

    async def rebuild():
        did.append("rules")

    async def nothing(_state):
        return False

    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh_entities)
    monkeypatch.setattr(appmod, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(_entity_text, "_serve_new_link_tables", nothing)
    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
    source = _entity_text.EngineTextSource(appmod.state)
    await source.settle(texts, [Proposal("text_person", "Ada Lovelace", 0.9, ADD, (0, 12))])
    await _entity_text._after_scan(appmod.state, source)
    # The hub holds the name as its text writes it before any role is shown it.
    assert did == [{"text_person"}, "rules"]


@pytest.mark.asyncio
async def test_a_clone_is_given_the_record_with_the_tables_built_from_it(plane):  # noqa: F811
    from provisa.core.env_copy import _carried_columns, copy_found_texts
    from provisa.core.schema_org import entities

    assert "value_sources" in _carried_columns(entities, False)
    assert "value_sources" not in _carried_columns(entities, True)
    _term, ids = plane
    async with appmod.state.model_db.acquire() as conn:
        await found.record_found_sources(conn, "text_person", [(ids["customers"], "email")])
        await conn.execute("CREATE SCHEMA cloned")
        await conn.execute("CREATE TABLE cloned.text_entity_sources (LIKE text_entity_sources)")
        await conn.execute("CREATE TABLE cloned.text_entity_names (LIKE text_entity_names)")
        await conn.execute("CREATE TABLE cloned.entity_hub_keys (LIKE entity_hub_keys)")
        await conn.execute("CREATE TABLE cloned.entity_row_keys (LIKE entity_row_keys)")
        await copy_found_texts(conn, "org_default", "cloned")
        rows = await conn.fetch(
            "SELECT entity, table_id, column_name FROM cloned.text_entity_sources"
        )
        await conn.execute("DROP SCHEMA cloned CASCADE")
    assert [tuple(r.values()) for r in rows] == [("text_person", ids["customers"], "email")]


@pytest.mark.asyncio
async def test_a_clone_withholds_a_name_of_no_recorded_text_as_its_original_does(texts):
    from provisa.core.env_copy import copy_found_texts
    from provisa.core.schema_org import text_entity_names

    async def read(conn):
        """What decides who reads the names, and what the next build holds of them."""
        return (
            await found.builtin_held_rows(conn),
            await found.approved_values(conn, "text_person"),
            await found.untold_values(conn, "text_person"),
        )

    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
        await found.record_proposals(
            conn,
            [Proposal("text_person", "Grace Hopper", 0.9, ADD, (0, 12))],
            {("text_person", "Grace Hopper"): "grace hopper"},
            texts,
        )
        original = await read(conn)
        await conn.execute("CREATE SCHEMA cloned")
        try:
            for table in (
                "text_entity_sources",
                "text_entity_names",
                "entity_hub_keys",
                "entity_row_keys",
            ):
                await conn.execute(f"CREATE TABLE cloned.{table} (LIKE {table} INCLUDING DEFAULTS)")
            await copy_found_texts(conn, "org_default", "cloned")
            # The clone alone: the original holds no name any more, and only the clone is read.
            await conn.execute_core(text_entity_names.delete())
            async with conn.transaction():
                await conn.execute("SET LOCAL search_path TO cloned")
                cloned = await read(conn)
        finally:
            await conn.execute("DROP SCHEMA cloned CASCADE")
    held, approved, untold = cloned
    assert untold == ("ada lovelace",)
    assert not _reads_found(held, texts)
    assert [n for n, _ in approved] == ["ada lovelace", "grace hopper"]
    assert cloned == original


@pytest.mark.asyncio
async def test_recording_a_text_is_announced_to_the_other_workers(plane):  # noqa: F811
    from provisa.core.schema_org import config_stamp

    _term, ids = plane

    async def stamps(conn):
        return [tuple(r) for r in (await conn.execute_core(select(config_stamp))).fetchall()]

    async with appmod.state.model_db.acquire() as conn:
        before = await stamps(conn)
        await found.record_found_sources(conn, "text_person", [(ids["customers"], "email")])
        assert await stamps(conn) != before


# -- a deploy ---------------------------------------------------------------------------------------


@pytest.fixture
def other_plane(embedded_postgres, control_plane_template):
    from tests.pg_control_plane import clone

    other = clone(embedded_postgres, control_plane_template)
    yield other
    other.close()


@pytest.mark.asyncio
async def test_a_deploy_leaves_each_environment_its_own_record(plane, other_plane):  # noqa: F811
    from provisa.core.env_deploy import deploy_tree
    from provisa.core.env_project import project
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import entities, sources

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        await store.record_value_sources(conn, "party", ())
        assert (await store.get_entity(conn, "party"))["value_sources"]
        tree = await project(conn, "org_default")
    assert "value_sources" not in str(tree)
    db = other_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
    await deploy_tree(db, "default", None, tree, ref="one")
    mine = [{"ref": "former.email", "table_id": ids["accounts"], "column_name": "email"}]
    async with db.acquire() as conn:
        assert (await store.get_entity(conn, "party"))["value_sources"] == []
        await conn.execute_core(
            update(entities).where(entities.c.name == "party").values(value_sources=mine)
        )
    # A tree written before the record was the environment's own may still hold one.
    for body in tree.values():
        if "entity" in body:
            for block in body["entity"] if isinstance(body["entity"], list) else [body["entity"]]:
                block["value_sources"] = [
                    {"ref": "customers.email", "table_id": 1, "column_name": "email"}
                ]
    await deploy_tree(db, "default", None, tree, ref="two")
    async with db.acquire() as conn:
        assert (await store.get_entity(conn, "party"))["value_sources"] == mine


# -- the names a keyword search corrects to ---------------------------------------------------------


@pytest.mark.parametrize(("readers", "seen"), [(["a"], {"party"}), ([], frozenset())])
def test_a_search_corrects_to_the_names_of_an_entity_whose_sources_are_read(
    monkeypatch, readers, seen
):
    from provisa.api import catalog_commands
    from provisa.api.mcp import column_state
    from provisa.vector import name_vocabulary
    from tests.unit.test_text_search_name_correction import _view_row

    tables = [
        _table(1, "crm", "customers", {"name": ["a"]}),
        _table(2, "hr", "people", {"name": readers}),
    ]
    declared = [_fed(1, "crm", "customers", "name"), _fed(2, "hr", "people", "name")]
    inputs = held_inputs([_entity()], declared, [], [], _IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("a"), {})
    columns = [(c, "varchar") for c in ("display_name", "norm_name", "value")]
    gov = SimpleNamespace(
        rls_rules={r["table_id"]: r["filter_expr"] for r in rules},
        all_columns={_HUB: columns, _VALUES: columns},
        visible_columns={_HUB: None, _VALUES: None},  # no column hidden
        masking_rules={},
        member_reads={},
    )
    monkeypatch.setattr(catalog_commands, "_role_governance", lambda state, role: gov)
    monkeypatch.setattr(column_state, "column_state", lambda gov, table_id, column: "plain")
    state = SimpleNamespace(
        tables=[_view_row(HUB, "party", _HUB), _view_row(VALUES, "party", _VALUES)],
        entity_held_whole=held_whole([], tables, inputs, _roles("a"), {}),
        meta_roles={},
    )
    assert name_vocabulary.readable_entities(state, "a") == seen


# -- the entity's own page ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("recorded", "fed", "shown"),
    [
        ([], [], True),  # no column ever fed it: no value an alias could be
        ([{"ref": "gone", "table_id": None, "column_name": None}], [], False),
        ([{"ref": "was.name", "table_id": 5, "column_name": "name"}], [], False),
        ([], [_fed(5, "crm", "was", "name")], False),
    ],
)
def test_aliases_are_shown_where_every_column_they_may_be_of_is_read(recorded, fed, shown):
    from provisa.api._entity_admission import KeptReads

    reads = KeptReads(
        SimpleNamespace(tables=[]), "a", None, fed, {"party": []}, {"party": recorded}
    )
    assert reads.aliases("party") is shown


@pytest.mark.asyncio
async def test_the_columns_an_entity_reads_are_recorded_with_its_views(plane):  # noqa: F811
    """No build of a view then moves the model a worker holds, which leaves it refusing to replace
    the rows of a view the model redefined."""
    from provisa.core import config_stamp
    from provisa.entities import store, views

    term_id, ids = plane
    await _create(term_id)
    await ground_name(ids["customers"])
    async with appmod.state.model_db.acquire() as conn:
        await views.sync(conn)
        [party] = [e for e in await store.list_entities(conn) if e["name"] == "party"]
    recorded = {(r["table_id"], r["column_name"]) for r in party["value_sources"]}
    # Its groundings: the name, and the e-mail address each table identifies it by.
    assert recorded == {
        (ids["customers"], "name"),
        (ids["customers"], "email"),
        (ids["accounts"], "email"),
    }
    stamps = await config_stamp.read(appmod.state.model_db)
    await views._record_sources(appmod.state, "party", ())
    assert await config_stamp.read(appmod.state.model_db) == stamps


@pytest.mark.asyncio
async def test_a_text_no_name_was_found_in_is_recorded_with_the_views_of_a_built_in(
    plane,  # noqa: F811
    monkeypatch,
):
    from dataclasses import replace

    from provisa.core import config_stamp
    from provisa.entities import views
    from provisa.entities.text.scope import ScanTarget

    _term, ids = plane
    scanned = ScanTarget(ids["customers"], "pg", "public", "customers", "crm", "email")
    async with appmod.state.model_db.acquire() as conn:
        await found.record_proposals(
            conn,
            [Proposal("text_person", "Ada Lovelace", 0.9, ADD, (0, 12))],
            {("text_person", "Ada Lovelace"): "ada lovelace"},
            scanned,
        )

        async def load_targets(_conn):
            return [scanned, replace(scanned, column_name="id")]

        monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
        await views.sync(conn)
    stamps = await config_stamp.read(appmod.state.model_db)
    await views._record_sources(appmod.state, "text_person", ())
    assert await config_stamp.read(appmod.state.model_db) == stamps


@pytest.mark.asyncio
async def test_a_build_records_its_sources_as_a_change_of_the_model(plane, monkeypatch):  # noqa: F811
    from contextlib import asynccontextmanager

    from provisa.core import model_change
    from provisa.entities import views

    term_id, ids = plane
    await _create(term_id)
    await ground_name(ids["customers"])
    scopes = []

    @asynccontextmanager
    async def scope(label):
        scopes.append(label)
        yield

    monkeypatch.setattr(model_change, "scope", scope)
    await views._record_sources(appmod.state, "party", ())
    assert scopes == ["sources of entity party"]
