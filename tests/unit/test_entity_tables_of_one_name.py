# Copyright (c) 2026 Kenneth Stott
# Canary: 4e97c1d2-6b08-4f3a-8d5c-a27f90e3b614
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES, and 2026-12-28, THE GOLDEN RECORD
NAMES ITS SOURCES): two source tables of one registered name joined on a column of one name, which
only one of them grounds. A reader of that one is told neither the other's name nor its values, in
the values table or a link table. And a column that only refers to a lookup table is not a source
whose reader is shown the broader entities' rows."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest
from sqlalchemy import insert, update
from sqlglot import exp

from provisa.core.schema_org import registered_tables, relationships
from provisa.entities import groundings, served, store
from provisa.entities.build import Grounding, Lookup, referring_ref
from provisa.entities.governance import (
    entity_value_sources,
    held_inputs,
    link_inputs,
    with_held_rules,
    with_link_rules,
)
from tests.helpers import KEYRING
from tests.unit import test_entities_build as build
from tests.unit import test_entity_value_visibility as vis
from tests.unit.test_entities_build import con  # noqa: F401
from tests.unit.test_entity_attributes_from_term import _conn, _ref, _table, _term

_LINKS = 903


def _told(con, declared, tables, role, recorded=()) -> set[tuple]:  # noqa: F811
    """The (role, value, source_ref) rows of the values table ``role`` is shown."""
    inputs = held_inputs(
        [vis._entity(value_sources=list(recorded))], declared, vis._IDS, tables, {}
    )
    rules = with_held_rules([], tables, inputs, vis._roles("a", "b", "c"), {})
    where = vis._where(rules, role, vis._VALUES)
    return set(
        con.execute(f'SELECT role, value, source_ref FROM "values_party" WHERE {where}').fetchall()
    )


def _people(con, open_id: int = 2) -> None:  # noqa: F811
    con.execute("CREATE SCHEMA s1")
    con.execute("CREATE SCHEMA s2")
    con.execute("CREATE TABLE s1.people2 (id INTEGER, pid VARCHAR, email VARCHAR)")
    con.execute("CREATE TABLE s2.people2 (id INTEGER, pid VARCHAR)")
    con.execute("INSERT INTO s1.people2 VALUES (1, 'P1', 'a@x.com'), (3, 'P3', 'c@x.com')")
    con.execute(f"INSERT INTO s2.people2 VALUES ({open_id}, 'P1')")


def _located(con, secret_domain: str, *, aliased: bool = True) -> tuple[list[dict], list[dict]]:  # noqa: F811
    """s1.people2 (secret_people) grounds its email and is joined by pid to s2.people2
    (open_people), which grounds the pid alone; role b reads only the second. Built; the declared
    sources and the tables."""
    _people(con)

    def grounded(domain, schema, column, alias, role, space) -> Grounding:
        return Grounding(
            domain_id=domain,
            table_name="people2",
            table_ref=exp.table_("people2", db=schema, quoted=True),
            column_name=column,
            role=role,
            key_space=space,
            key_columns=("id",),
            table_alias=alias if aliased else None,
            locators=(("pid", "people2.pid"),),
        )

    build._refresh(
        con,
        [
            grounded(secret_domain, "s1", "email", "secret_people", "identifier", "email_address"),
            grounded("crm", "s2", "pid", "open_people", "locator", None),
        ],
    )
    declared = [
        {**vis._fed(1, secret_domain, "people2", "email", "identifier"), **_STORED},
        {**vis._fed(2, "crm", "people2", "pid", "locator"), **_STORED},
    ]
    tables = [
        vis._table(1, secret_domain, "people2", {"email": ["a"], "pid": ["a"]}),
        vis._table(2, "crm", "people2", {"pid": ["a", "b"]}),
    ]
    return declared, tables


_STORED = {"formula": None, "suggested": ()}


@pytest.mark.parametrize("secret_domain", ["crm", "billing"], ids=["one domain", "two domains"])
def test_a_reader_of_a_located_table_is_not_told_the_other_of_its_name(con, secret_domain):  # noqa: F811
    declared, tables = _located(con, secret_domain)
    told = _told(con, declared, tables, "b")
    assert {(v, ref) for role, v, ref in told if role == "source"} == {
        ("open_people", "people2.pid")
    }
    assert "secret_people" not in str(told)
    both = _told(con, declared, tables, "a")
    assert {v for role, v, _ in both if role == "source"} == {"open_people", "secret_people"}


@pytest.mark.parametrize("secret_domain", ["crm", "billing"], ids=["one domain", "two domains"])
def test_a_located_tables_links_hold_no_value_of_the_other_of_its_name(con, secret_domain):  # noqa: F811
    """P3 is a pid only secret_people holds."""
    declared, tables = _located(con, secret_domain)
    held = {
        domain: con.execute(f'SELECT source_ref, raw_value FROM "links_{domain}"').fetchall()
        for domain in {"crm", secret_domain}
    }
    rows = {row for of_domain in held.values() for row in of_domain}
    assert ("people2.pid", "P3") not in rows
    # Each table's rows are still linked, by what it grounds.
    assert ("people2.pid", "P1") in held["crm"]
    assert {("people2.email", "a@x.com"), ("people2.email", "c@x.com")} <= set(held[secret_domain])

    rules = with_link_rules(
        [], tables, link_inputs(declared, {"crm": _LINKS}, {}), vis._roles("a", "b")
    )
    ruled = [r for r in rules if (r["role_id"], r["table_id"]) == ("b", _LINKS)]
    where = vis._where(rules, "b", _LINKS) if ruled else "TRUE"
    shown = con.execute(f'SELECT raw_value FROM "links_crm" WHERE {where}').fetchall()
    assert {v for (v,) in shown} == {"P1"}


@pytest.mark.asyncio
@pytest.mark.parametrize("column", ["pid", "id"])
async def test_the_model_reaches_the_located_case(control_plane, con, column):  # noqa: F811
    """Declared for real: an identity relationship on ``column`` (id: each table's key) joins two
    tables of one name, built from the control plane and read by a role of the second alone."""
    from provisa.entities.plans import load_plans
    from provisa.entities.runner import EngineStore, ScanBook, refresh_plan
    from provisa.entities.served import VALUES, values_table
    from tests.unit.test_entities_runner import FakeRuntime, Signals

    async with _conn(control_plane) as conn:
        pet = await _term(conn, "pet")
        cols = [("id", "integer"), ("pid", "varchar"), ("email", "varchar")]

        async def registered(schema, alias, columns, cls=None) -> int:
            table_id = await _table(conn, "people2", (columns, []), cls=cls)
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == table_id)
                .values(schema_name=schema, alias=alias)
            )
            return table_id

        one = await registered("s1", "secret_people", cols, pet)
        two = await registered("s2", "open_people", cols[:2])
        await _ref(conn, pet, one, "email")
        await groundings.confirm_role(conn, one, "email", role="name", key_space=None, by="s")
        await _ref(conn, pet, two, column)
        await conn.execute_core(
            insert(relationships).values(
                id="same",
                relation_kind="identity",
                relation_kind_confirmed=True,
                source_table_id=one,
                source_column=column,
                target_table_id=two,
                target_column=column,
                cardinality="one-to-one",
            )
        )
        await store.create_entity(conn, pet, by="s")
        found = await groundings.entity_sources(conn, "pet")

        async def node(row):
            return exp.table_(row["table_name"], db=row["schema_name"])

        [plan] = await load_plans(conn, node)
    _people(con, open_id=1 if column == "id" else 2)
    built = EngineStore(FakeRuntime(con), catalog=None, reason="test")
    await refresh_plan(
        plan, built, book=ScanBook(), now="2026-12-12 09:00:00", signals=Signals(), keys=KEYRING
    )
    served = values_table("pet")
    at = built.table(served.schema_name, served.table_name).sql("duckdb")
    tables = [
        vis._table(one, "crm", "people2", {c: ["a"] for c in ("id", "pid", "email")}),
        vis._table(two, "crm", "people2", {c: ["a", "b"] for c in ("id", "pid")}),
    ]
    entity = {"name": "pet", "alias_lists": [], "value_sources": []}
    inputs = held_inputs([entity], found, {(VALUES, "pet"): vis._VALUES}, tables, {})
    rules = with_held_rules([], tables, inputs, vis._roles("a", "b"), {})

    def told(role: str) -> set[str]:
        where = vis._where(rules, role, vis._VALUES)
        rows = con.execute(f"SELECT value FROM {at} WHERE role = 'source' AND ({where})").fetchall()
        return {v for (v,) in rows}

    assert told("b") == {"open_people"}
    assert told("a") == {"open_people", "secret_people"}


def test_tables_served_by_one_name_in_two_domains_are_told_apart_by_domain(con):  # noqa: F811
    """Neither has an alias, so both are served as people2, each in its own domain."""
    _located(con, "billing", aliased=False)
    links = con.execute('SELECT DISTINCT source_ref FROM "links_billing"').fetchall()
    assert links == [("people2.email",)]
    # The record only billing's table feeds (P3's) names its source by billing's column alone.
    refs = con.execute(
        "SELECT s.source_ref FROM values_party i JOIN values_party s USING (hub_key) "
        "WHERE i.value = 'c@x.com' AND s.role = 'source'"
    ).fetchall()
    assert refs == [("people2.email",)]


@pytest.mark.parametrize("state", ["never built", "built", "built, lookup withdrawn"])
def test_a_reader_of_a_referencing_column_alone_is_shown_no_broader_row(con, state):  # noqa: F811
    con.execute("CREATE TABLE pets (id INTEGER, pet_name VARCHAR, code VARCHAR)")
    con.execute("INSERT INTO pets VALUES (1, 'Rex', 'A')")
    con.execute("CREATE TABLE statuses (code VARCHAR, label VARCHAR)")
    con.execute("INSERT INTO statuses VALUES ('A', 'Adopted')")

    def grounded(column, role, space=None, lookup=None) -> Grounding:
        return Grounding(
            domain_id="crm",
            table_name="pets",
            table_ref=exp.table_("pets", quoted=True),
            key_columns=("id",),
            table_alias="animals",
            column_name=column,
            role=role,
            key_space=space,
            survivorship=None if lookup is None else "most_complete",
            lookup=lookup,
        )

    label = Lookup(
        relationship="r",
        table_name="statuses",
        table_ref=exp.table_("statuses", quoted=True),
        key_column="code",
        column_name="label",
    )
    build._refresh(
        con,
        [grounded("pet_name", "name"), grounded("code", "attribute", "statuses.label", label)],
    )
    con.execute(
        "INSERT INTO values_party (hub_key, role, key_space, value) "
        "VALUES ('h', 'broader', 'company', 'BROADER_KEY')"
    )
    looked_up = {"table_id": 2, "table_name": "statuses", "column_name": "label"}
    declared = [
        vis._fed(1, "crm", "pets", "pet_name"),
        {**vis._fed(1, "crm", "pets", "code", "attribute"), "lookup": looked_up},
    ]
    tables = [
        vis._table(1, "crm", "pets", {"pet_name": ["a", "b"], "code": ["a", "b", "c"]}),
        vis._table(2, "ref", "statuses", {"code": ["a"], "label": ["a"]}),
    ]
    # What a build records (store.record_value_sources): the referencing column too, as one.
    referring = referring_ref("pets.code")
    recorded = [
        {"ref": ref, "table_id": table_id, "column_name": column}
        for ref, columns in sorted(entity_value_sources(vis._entity(), declared, {}).items())
        for table_id, column in sorted(columns)
    ]
    refs = {r["ref"] for r in recorded}
    assert {"pets.pet_name", referring, "statuses.label"} <= refs
    assert "pets.code" not in refs
    if state == "never built":
        recorded = []
    if state == "built, lookup withdrawn":
        declared.pop()
    # c reads the referencing column alone: it is still told of the table it reads.
    assert _told(con, declared, tables, "c", recorded) == {("source", "animals", referring)}
    # b reads a source whole, the name column.
    broader = ("broader", "BROADER_KEY", None)
    assert broader in _told(con, declared, tables, "b", recorded)
    # Declared as an attribute of its own too, it is a source whose reader is shown them.
    declared.append(vis._fed(1, "crm", "pets", "code", "attribute"))
    assert broader in _told(con, declared, tables, "c", recorded)


# -- the relationships each of two such tables has ---------------------------------------------

_HUB_ID, _GOLDEN_ID = 101, 103


def _people2(table_id: int, alias: str | None) -> dict:
    """One domain's table stored as people2: another source's, or another schema's."""
    return {
        "id": table_id,
        "source_id": f"s{table_id}",
        "domain_id": "crm",
        "schema_name": "public",
        "table_name": "people2",
        "alias": alias,
    }


_ONE_NAME = {1: _people2(1, None), 2: _people2(2, "old_people")}
_BILLED = {**_people2(3, None), "domain_id": "billing", "table_name": "accounts"}


def _one_name_relationships() -> list[dict]:
    """What an entity both tables ground generates, and a billing table grounding it too."""
    tables = {**_ONE_NAME, 3: _BILLED}
    return served.relationships(
        [{"name": "party"}],
        [
            {
                "entity": "party",
                "table_id": t["id"],
                "table_name": t["table_name"],
                "domain_id": t["domain_id"],
                "column_name": "email",
                "role": "identifier",
                "owned": False,
            }
            for t in tables.values()
        ],
        registered=[],
        naming_rules=[],
        ids={
            (served.HUB, "party"): _HUB_ID,
            (served.GOLDEN, "party"): _GOLDEN_ID,
            (served.LINKS, "crm"): _LINKS,
            (served.LINKS, "billing"): _LINKS + 1,
            (served.PAIRS, served.pair_alias("billing", "crm")): _LINKS + 2,
        },
        tables=tables,
    )


def _one_name_mentions() -> list[dict]:
    """What a text column of each, naming one entity, generates: to its hub and to the view a
    domain adopted its golden records as."""
    return served.mention_relationships(
        [
            {
                "table_id": t["id"],
                "table_name": t["table_name"],
                "domain_id": "crm",
                "column_name": "note",
                "entity": "party",
                "source_ref": "people2.note",
            }
            for t in _ONE_NAME.values()
        ],
        [],
        naming_rules=[],
        ids={(served.HUB, "party"): _HUB_ID, (served.LINKS, "crm"): _LINKS},
        tables=_ONE_NAME,
        adopted=[served.GoldenView("party", _GOLDEN_ID, "crm", "golden_party", "golden_party")],
    )


@pytest.mark.parametrize(
    ("generated", "others"),
    [
        (_one_name_relationships, {_HUB_ID, _GOLDEN_ID, 3}),
        (_one_name_mentions, {_HUB_ID, _GOLDEN_ID}),
    ],
    ids=["groundings", "mentions"],
)
def test_two_tables_of_one_name_in_one_domain_each_keep_their_relationships(generated, others):
    """Neither replaces the other where relationships are held by id or by field name."""
    rels = generated()
    by_id = {r["id"]: r for r in rels}
    by_field = {(r["source_table_id"], r["graphql_field"]): r for r in rels}
    for held in (by_id, by_field):
        ends = {(r["source_table_id"], r["target_table_id"]) for r in held.values()}
        for table_id in _ONE_NAME:
            assert {t for s, t in ends if s == table_id} == others
            assert {s for s, t in ends if t == table_id} == others
        assert len(held) == len(rels)


def test_a_hub_reaches_each_of_two_tables_of_one_name_over_grpc():
    """The proto holds a relationship's field name by its id, so two of one id took one field."""
    from provisa.compiler import naming
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput
    from provisa.grpc.proto_gen import generate_proto

    def table(row: dict, column: str) -> dict:
        return {
            **row,
            "columns": [{"column_name": column, "visible_to": ["admin"]}],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }

    hub = {**_people2(_HUB_ID, "party"), "table_name": "party_hub"}
    links = {**_people2(_LINKS, "links"), "table_name": "party_links"}
    columns = {1: "email", 2: "email", _HUB_ID: "hub_key", _LINKS: "hub_key"}
    rows = {**_ONE_NAME, _HUB_ID: hub, _LINKS: links}
    naming.configure(gql="snake")
    proto = generate_proto(
        SchemaInput(
            tables=[table(rows[i], c) for i, c in columns.items()],
            relationships=[
                r
                for r in _one_name_relationships()
                if {r["source_table_id"], r["target_table_id"]} <= {1, 2, _HUB_ID}
            ],
            column_types={
                i: [ColumnMetadata(column_name=c, data_type="text", is_nullable=True)]
                for i, c in columns.items()
            },
            naming_rules=[],
            role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "crm", "description": "CRM"}],
            source_types={r["source_id"]: "postgresql" for r in rows.values()},
        )
    )
    [message] = [m for m in proto.split("message ") if m.startswith("Party {")]
    fields = [line.split()[1:3] for line in message.splitlines() if "repeated" in line]
    assert sorted(fields) == [["Old_people", "old_people"], ["People2", "people2"]], message
