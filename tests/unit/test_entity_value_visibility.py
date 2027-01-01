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
    value_inputs,
    with_held_masks,
    with_held_rules,
)
from provisa.entities.served import HUB, VALUES
from provisa.entities.text import decisions, found
from provisa.entities.text.ner import ADD, REVIEW, Proposal
from provisa.entities.text.scope import ScanTarget
from provisa.security.masking import mask_expression
from tests.helpers import hub_key_of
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


def _shown(con, entity, declared, tables, role, of="name"):  # noqa: F811
    """The values of role ``of`` that ``role`` is shown, and the hub's names."""
    inputs = held_inputs([entity], declared, _IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("a", "b"), {})
    values = con.execute(
        f'SELECT value FROM "values_party" WHERE role = ? AND ({_where(rules, role, _VALUES)})',
        [of],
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
    # The table it reads is the one source it is told of (amended 2026-12-28).
    assert _shown(con, entity, declared, tables, "b", of="source")[0] == {"orders"}
    values, _hub = _shown(con, entity, declared, tables, "a")
    assert {"ibm", _FULL} <= values


def _two_of_one_name(con, first: str, second: str) -> list[build.Grounding]:  # noqa: F811
    """Two tables ``people`` of one domain in two schemas, told apart by their aliases, each
    holding one row's email in the column given."""
    groundings = []
    for schema, column, alias in (("s1", first, "sales_people"), ("s2", second, "secret_people")):
        con.execute(f"CREATE SCHEMA {schema}")
        con.execute(f"CREATE TABLE {schema}.people (id INTEGER, {column} VARCHAR)")
        row = 1 if schema == "s1" else 2
        con.execute(f"INSERT INTO {schema}.people VALUES ({row}, '{schema}@x.com')")
        groundings.append(
            build.Grounding(
                domain_id="crm",
                table_name="people",
                table_ref=sqlglot.exp.table_("people", db=schema, quoted=True),
                column_name=column,
                role="identifier",
                key_space="email_address",
                key_columns=("id",),
                table_alias=alias,
            )
        )
    return groundings


def test_a_reader_of_one_of_two_tables_of_one_name_is_told_of_it_alone(con):  # noqa: F811
    """REQ-2281 (amended 2026-12-28): each row carries its own table's name, so a reader is never
    told the name of the other."""
    build._refresh(con, _two_of_one_name(con, "email", "mail"))
    declared = [
        _fed(1, "crm", "people", "email", "identifier"),
        _fed(2, "crm", "people", "mail", "identifier"),
    ]
    tables = [
        _table(1, "crm", "people", {"email": ["a", "b"]}),
        _table(2, "crm", "people", {"mail": ["a"]}),
    ]
    assert _shown(con, _entity(), declared, tables, "b", of="source")[0] == {"sales_people"}
    both = {"sales_people", "secret_people"}
    assert _shown(con, _entity(), declared, tables, "a", of="source")[0] == both


def test_two_tables_of_one_name_and_column_each_name_their_own_records(con):  # noqa: F811
    build._refresh(con, _two_of_one_name(con, "email", "email"))
    held = con.execute(
        "SELECT i.value, s.value FROM values_party i JOIN values_party s USING (hub_key) "
        "WHERE i.role = 'identifier' AND s.role = 'source' ORDER BY ALL"
    ).fetchall()
    assert held == [("s1@x.com", "sales_people"), ("s2@x.com", "secret_people")]
    declared = [_fed(t, "crm", "people", "email", "identifier") for t in (1, 2)]
    tables = [
        _table(1, "crm", "people", {"email": ["a", "b"]}),
        _table(2, "crm", "people", {"email": ["a"]}),
    ]
    # Their column goes by one name, so only a role that reads it in both is told of either.
    assert _shown(con, _entity(), declared, tables, "b", of="source")[0] == set()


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
    inputs = held_inputs([entity], declared, _IDS, tables, {})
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


def _reads_found(entities: list[dict], target: ScanTarget) -> bool:
    """Whether a reader of the text reads every row of entity person, all found in text."""
    tables = [_table(target.table_id, "crm", "customers", {"email": ["a"]})]
    ids = {(HUB, "person"): 911, (VALUES, "person"): 912}
    inputs = held_inputs(entities, [], ids, tables, {})
    return held_whole([], tables, inputs, _roles("a"), {}) == {("a", 911), ("a", 912)}


def test_a_name_given_to_an_entity_is_read_only_with_the_text_it_came_from(con):  # noqa: F811
    con.execute("CREATE TABLE orders (order_id INTEGER, buyer VARCHAR)")
    con.execute("INSERT INTO orders VALUES (1, 'IBM')")
    build._refresh(
        con, [build._g("sales", "orders", "buyer", "name")], found=[("globex", "Globex")]
    )
    # The name is a hub row of the entity, beside its source's, under the key its mentions take.
    hub = con.execute('SELECT display_name, hub_key FROM "hub_party" ORDER BY 1').fetchall()
    assert hub == [
        ("Globex", hub_key_of("party", "n||globex")),
        ("IBM", hub_key_of("party", "n||ibm")),
    ]
    entity = _entity(
        value_sources=[{"ref": build.FOUND_SOURCE, "table_id": 3, "column_name": "note"}]
    )
    tables = [
        _table(1, "sales", "orders", {"buyer": ["a", "b"]}),
        _table(3, "sales", "notes", {"note": ["a"]}),
    ]
    declared = [_fed(1, "sales", "orders", "buyer")]
    assert _shown(con, entity, declared, tables, "a")[0] == {"ibm", "globex"}
    values, rows = _shown(con, entity, declared, tables, "b")
    assert values == {"ibm"} and "Globex" not in str(rows)
    # The approval hook is asked for the text's table too.
    assert value_inputs([entity], declared, _IDS)[_HUB] == {1, 3}


@pytest.mark.asyncio
async def test_a_found_name_of_no_recorded_text_is_no_row_until_a_scan_finds_it(texts):
    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
        assert await store.list_entities(conn) == []

        recorded = await found.record_proposals(
            conn,
            [Proposal("text_person", "Ada Lovelace", 0.7, ADD, (0, 12))],
            {("text_person", "Ada Lovelace"): "ada lovelace"},
            texts,
        )
        # Its hub row is built then: it holds the name as this text writes it.
        assert recorded.added == {"person"} and recorded.sourced
        [row] = await found.found_values(conn)
        assert (row["display_value"], row["mentions"], row["examples"]) == (
            "Ada Lovelace",
            1,
            ["Ada Lovelace"],
        )
        assert await found.names_given(conn, "person") == ["Ada Lovelace"]
        assert _reads_found(await store.list_entities(conn), texts)


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_a_name_of_no_recorded_text_is_no_row_whatever_a_steward_decides(texts, approved):
    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
        await found.record_proposals(
            conn,
            [Proposal("text_person", "Grace Hopper", 0.7, ADD, (0, 12))],
            {("text_person", "Grace Hopper"): "grace hopper"},
            texts,
        )
        await decisions.settle_as_type(
            conn, [("text_person", "ada lovelace")], keep=approved, by="s"
        )
        # The entity's other found names are read; that one is not among them.
        assert await found.names_given(conn, "person") == ["Grace Hopper"]
        assert _reads_found(await store.list_entities(conn), texts)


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
async def test_a_steward_decides_several_found_names_at_once_or_none(texts, monkeypatch):
    from provisa.api import _entity_tables, _entity_text
    from provisa.api.admin import entity_text_router as router
    from provisa.api.errors import ApiError

    names = [("text_person", "ada"), ("text_organization", "data act")]
    async with appmod.state.model_db.acquire() as conn:
        await found.record_proposals(
            conn,
            [Proposal(entity, name, 0.7, REVIEW, (0, 3)) for entity, name in names],
            {(entity, name): name for entity, name in names},
            texts,
        )
    monkeypatch.setattr(router, "_require_steward", lambda _r: None)
    refreshed: list[set[str]] = []

    async def after(names: set[str]) -> None:
        if names:
            refreshed.append(names)

    async def told() -> None:
        return None

    monkeypatch.setattr(_entity_tables, "after_grounding_change", after)
    monkeypatch.setattr(_entity_text, "terms_changed", told)

    async def decide(items: list[tuple[str, str]]) -> dict:
        async def body() -> dict:
            return {
                "items": [{"entity": e, "norm_value": n} for e, n in items],
                "decision": "keep",
            }

        return await router.decide_found_values(
            SimpleNamespace(json=body, state=SimpleNamespace(role="a"))
        )

    async def approved() -> list[bool]:
        async with appmod.state.model_db.acquire() as conn:
            return [r["approved"] for r in await found.found_values(conn)]

    with pytest.raises(ApiError) as refused:
        await decide([*names, ("text_person", "nobody")])
    assert refused.value.status_code == 404
    assert (await approved(), refreshed) == ([False, False], [])

    assert await decide(names) == {"decided": 2}
    # REQ-2282 (amended 2026-12-27): the first name of each type makes its entity, built then.
    assert (await approved(), refreshed) == ([True, True], [{"person", "organization"}])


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

    async def no_hub(_state, _name):
        return (), ()

    async def told():
        did.append("terms")

    monkeypatch.setattr(_entity_text, "_serve_new_link_tables", nothing)
    # The entity made for the name has no hub until it is refreshed.
    monkeypatch.setattr(_entity_text, "_hub_rows", no_hub)
    monkeypatch.setattr(_entity_text, "terms_changed", told)
    async with appmod.state.model_db.acquire() as conn:
        await _a_name_of_no_text(conn)
    source = _entity_text.EngineTextSource(appmod.state)
    await source.settle(texts, [Proposal("text_person", "Ada Lovelace", 0.9, ADD, (0, 12))])
    await _entity_text._after_scan(appmod.state, source)
    # A name of no known text is no hub row, so the rule judging it by its text is read first and
    # the hub holds it, as that text writes it, only then.
    assert did == ["rules", {"person"}, "terms"]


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
        """Each name with whether its text is known, the names the next build holds, and what
        decides who reads them."""
        return (
            {v["norm_value"]: v["text_recorded"] for v in await found.found_values(conn)},
            await found.names_given(conn, "person"),
            await store.list_entities(conn),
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
            # The model copy carries the entities and their terms.
            for table in ("entities", "glossary_terms"):
                await conn.execute(f"CREATE TABLE cloned.{table} AS TABLE {table}")
            await copy_found_texts(conn, "org_default", "cloned")
            # The clone alone: the original holds no name any more, and only the clone is read.
            await conn.execute_core(text_entity_names.delete())
            async with conn.transaction():
                await conn.execute("SET LOCAL search_path TO cloned")
                cloned = await read(conn)
        finally:
            await conn.execute("DROP SCHEMA cloned CASCADE")
    known, rows, held = cloned
    assert known == {"ada lovelace": False, "grace hopper": True}
    assert rows == ["Grace Hopper"] and _reads_found(held, texts)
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
    inputs = held_inputs([_entity()], declared, _IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("a"), {})
    columns = [(c, "varchar") for c in ("display_name", "norm_name", "value")]
    gov = SimpleNamespace(
        rls_rules={r["table_id"]: r["filter_expr"] for r in rules},
        all_columns={_HUB: columns, _VALUES: columns},
        visible_columns={_HUB: None, _VALUES: None},  # no column hidden
        masking_rules={},
        computed_columns={},
        computed_withheld=frozenset(),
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
    await views._record_sources(appmod.state, "person", ())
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
