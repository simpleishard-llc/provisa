# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6a93be-47d2-4c18-a5e9-6b13d82c70f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2450 (amended 2026-12-23): the record view of one record of an entity.

Entity customer is keyed by sales.users; crm.contacts holds Bob Martinez as Bobby Martinez, an alias
a steward wrote. Its hub, links and values are built by the entity build's own statements on DuckDB,
and every read is governed by the rules and masks the schema build derives for the reader's role
(``entities.governance``), applied by governance itself (``stage2.apply_governance``)."""

# Requirements: REQ-2450, REQ-2281, REQ-2375, REQ-2394

from __future__ import annotations

import json
import re
import types
import uuid
from typing import Any

import duckdb
import pyarrow as pa
import pytest
import sqlglot
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.api.admin import entity_record_router as router
from provisa.api.errors import ApiError
from provisa.compiler.stage2 import GovernanceContext, apply_governance
from provisa.core import domain_policy
from provisa.core.models import DERIVED_SOURCE_ID, Column, GoldenRecord, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.entities import crosswalk_store, groundings, hub_keys, record_view, store
from provisa.entities.crosswalk import COLUMNS, Crosswalk
from provisa.entities.governance import (
    held_inputs,
    link_inputs,
    with_held_masks,
    with_held_rules,
    with_link_masks,
    with_link_rules,
)
from provisa.entities.build import Grounding
from provisa.entities.record_view import RowLink
from provisa.entities.served import (
    HUB,
    LINKS,
    VALUES,
    hub_table,
    link_table,
    served_ids,
    values_table,
)
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.transpile import transpile
from tests import helpers as build_helpers
from tests.unit import test_entities_build as build


def _role(name: str, reached: list[str], *capabilities: str) -> dict:
    return {
        "id": name,
        "capabilities": list(capabilities),
        "own_domain_access": reached,
        "domain_access": reached,
    }


ROLES = {
    r["id"]: r
    for r in (
        _role("steward", ["entities", "sales", "crm"], "table_registration", "create_view"),
        _role("no_crm", ["entities", "sales"]),
        _role("no_crm_name", ["entities", "sales", "crm"]),
        _role("no_key", ["entities", "sales", "crm"]),
        _role("outsider", ["sales"]),
    )
}
_ALL = list(ROLES)

#: Each source table: its domain, and its columns with their types and readers.
_TABLES = {
    "users": (
        "sales",
        {
            "id": ("integer", [r for r in _ALL if r != "no_key"]),
            "name": ("varchar", _ALL),
            "city": ("varchar", _ALL),
        },
    ),
    "contacts": (
        "crm",
        {
            "code": ("varchar", _ALL),
            "cname": ("varchar", [r for r in _ALL if r != "no_crm_name"]),
        },
    ),
}
_KEYS = {"users": "id", "contacts": "code"}


def _request(role_id: str) -> Any:
    identity = types.SimpleNamespace(
        user_id=f"u-{role_id}", roles=[role_id], acting_roles=[role_id]
    )
    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id)
    )


async def _model(conn) -> dict[str, int]:
    """Entity customer in the control plane, its sources grounded, with a steward's alias."""
    await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
    ids: dict[str, int] = {}
    for domain in sorted({domain for domain, _columns in _TABLES.values()}):
        await conn.execute_core(insert(domains).values(id=domain))
    for name, (domain, columns) in _TABLES.items():
        ids[name] = await conn.insert_returning(
            registered_tables,
            {
                "source_id": "pg",
                "domain_id": domain,
                "schema_name": "public",
                "table_name": name,
            },
            returning="id",
        )
        for column, (kind, _readers) in columns.items():
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=ids[name],
                    domain_id=domain,
                    column_name=column,
                    data_type=kind,
                    is_primary_key=column == _KEYS[name],
                )
            )
    term = await glossary_repo.create_abstract_term(
        conn, "customer", definition="Someone who buys", domains={"entities"}
    )
    for table, column, role in (
        ("users", "id", "key"),
        ("users", "name", "name"),
        ("contacts", "cname", "name"),
    ):
        await conn.execute_core(
            insert(glossary_term_refs).values(term_id=term, table_id=ids[table], column_name=column)
        )
        await groundings.confirm_role(conn, ids[table], column, role=role, key_space=None, by="s")
    await store.create_entity(conn, term, kind="keyed", fuzzy_threshold=0.7, by="s")
    await store.add_alias(conn, "customer", "Bobby Martinez", canonical="Bob Martinez", by="s")
    ids["golden_customer"] = await table_repo.upsert(
        conn,
        Table(
            source_id=DERIVED_SOURCE_ID,
            domain_id="sales",
            schema_name="views",
            table_name="golden_customer",
            view_sql="SELECT h.hub_key FROM entities.customer AS h",
            materialize=True,
            mv_refresh_interval=900,
            columns=[
                Column(name=n, data_type="varchar", visible_to=_ALL)
                for n in ("hub_key", "display_name")
            ],
            golden_record=GoldenRecord(
                entity="customer", made_by="ann", made_at="2026-12-20T10:00:00+00:00"
            ),
        ),
    )
    return ids


def _build(
    entity,
    declared: list[dict],
    crosswalks: tuple[Crosswalk, ...] = (),
    contacts: tuple[tuple, ...] = (),
) -> Any:
    """The entity built on DuckDB from its sources, each table under the name a reader reads it
    by. ``contacts``: more rows of it (code, name, email, the user it says it is)."""
    con = duckdb.connect()
    con.execute("CREATE TABLE users (id INTEGER, name VARCHAR, city VARCHAR, email VARCHAR)")
    con.execute(
        "INSERT INTO users VALUES (7, 'Bob Martinez', 'Austin', 'Bob@x.com'), "
        "(8, 'Ana Ruiz', 'Waco', 'ana@x.com')"
    )
    con.execute(
        "CREATE TABLE contacts "
        "(code VARCHAR, cname VARCHAR, phone VARCHAR, mail VARCHAR, user_ref VARCHAR)"
    )
    con.execute(
        "INSERT INTO contacts (code, cname, phone) VALUES ('C-1', 'Bobby Martinez', '555-0101'), "
        "('C-2', 'Bob Martines', '555-0102')"
    )
    for row in contacts:
        con.execute(
            "INSERT INTO contacts (code, cname, mail, user_ref) VALUES (?, ?, ?, ?)", list(row)
        )
    if crosswalks:
        con.execute(
            "INSERT INTO contacts (code, cname, phone) VALUES ('C-3', 'R. M. Holdings', '555-0103')"
        )
        con.execute(f"CREATE TABLE xref ({', '.join(f'"{c}" VARCHAR' for c in COLUMNS)})")
        con.executemany(
            "INSERT INTO xref VALUES ('customer', 'G9', 'pg', ?, ?, ?)",
            [("users", '["id"]', '["007"]'), ("contacts", '["code"]', '["C-3"]')],
        )
    build._refresh(
        con,
        [
            Grounding(
                domain_id=s["domain_id"],
                table_name=s["table_name"],
                table_ref=sqlglot.exp.table_(s["table_name"], quoted=True),
                column_name=s["column_name"],
                role=s["role"],
                key_space=s["key_space"],
                key_columns=tuple(s["key_columns"]),
                locators=tuple(s["locators"]),
                survivorship=s["survivorship"],
            )
            for s in declared
        ],
        entity=entity,
        crosswalks=crosswalks,
    )
    for schema in ("entities", "sales", "crm"):
        con.execute(f"CREATE SCHEMA {schema}")
    for name, stored in (
        ("entities.customer", "hub_customer"),
        ("entities.customer__values", "values_customer"),
        (f"sales.{link_table('sales').alias}", "links_sales"),
        (f"crm.{link_table('crm').alias}", "links_crm"),
        ("sales.users", "main.users"),
        ("crm.contacts", "main.contacts"),
        *([("crm.xref", "main.xref")] if crosswalks else []),
    ):
        con.execute(f"CREATE VIEW {name} AS SELECT * FROM {stored}")
    return con


def _served_tables(ids: dict[str, int]) -> list[dict]:
    rows = [
        {
            "id": ids[name],
            "source_id": "pg",
            "domain_id": domain,
            "schema_name": "public",
            "table_name": name,
            "alias": None,
            "columns": [
                {"column_name": c, "alias": None, "visible_to": readers}
                for c, (_kind, readers) in columns.items()
            ],
        }
        for name, (domain, columns) in _TABLES.items()
    ]
    rows.append(
        {
            "id": ids["golden_customer"],
            "source_id": DERIVED_SOURCE_ID,
            "domain_id": "sales",
            "schema_name": "views",
            "table_name": "golden_customer",
            "alias": None,
            "columns": [
                {"column_name": c, "alias": None, "visible_to": _ALL}
                for c in ("hub_key", "display_name")
            ],
        }
    )
    views = (
        hub_table("customer"),
        values_table("customer"),
        link_table("sales"),
        link_table("crm"),
    )
    for table_id, view in enumerate(views, start=9001):
        rows.append(
            {
                "id": table_id,
                "source_id": DERIVED_SOURCE_ID,
                "domain_id": view.domain_id,
                "schema_name": view.schema_name,
                "table_name": view.table_name,
                "alias": view.alias,
                "columns": [
                    {"column_name": c, "alias": None, "visible_to": _ALL} for c, _ in view.columns
                ],
            }
        )
    return rows


def _governance(
    tables: list[dict], entity: dict, declared: list[dict], own: dict | None = None
) -> dict[str, Any]:
    """Each role's governance of ``tables``: its columns, and the rules and masks the schema build
    derives on the entity's own tables from ``own``, the masks of its sources."""
    ids = served_ids(tables)
    links = link_inputs(declared, {k: i for (kind, k), i in ids.items() if kind == LINKS}, {})
    held = held_inputs([entity], declared, ids, tables, {})
    roles = list(ROLES.values())
    rules = with_link_rules([], tables, links, roles)
    linked = with_link_masks(own or {}, links)
    rules = with_held_rules(rules, tables, held, roles, linked)
    masks = with_held_masks([], tables, held, roles, linked)
    out = {}
    for role in ROLES:
        gov = GovernanceContext(role_id=role)
        for t in tables:
            name = t["alias"] or t["table_name"]
            gov.table_map[f"{t['domain_id']}.{name}"] = t["id"]
            gov.all_columns[t["id"]] = [(c["column_name"], "varchar") for c in t["columns"]]
            gov.visible_columns[t["id"]] = frozenset(
                c["column_name"] for c in t["columns"] if role in c["visible_to"]
            )
        gov.rls_rules = {r["table_id"]: r["filter_expr"] for r in rules if r["role_id"] == role}
        gov.masking_rules = {
            (table_id, column): rule
            for (table_id, reader), columns in masks.items()
            if reader == role
            for column, rule in columns.items()
        }
        out[role] = gov
    return out


async def _hold_keys(conn, con) -> None:
    """The random keys the build was given, held by the org as a build's are (REQ-2394)."""
    for kind, identity, key in (
        (hub_keys.HUB, "identity", "hub_key"),
        (hub_keys.ROW, "locator", "row_key"),
    ):
        rows = con.execute(f"SELECT {identity}, {key} FROM {kind}_keys_customer").fetchall()
        of, held = (pa.array(side, pa.large_string()) for side in zip(*rows, strict=True))
        await hub_keys.settle(conn, kind, "customer", of, held)


@pytest.fixture
async def customer(monkeypatch, control_plane):
    return await _opened(monkeypatch, control_plane)


@pytest.fixture
async def referenced(monkeypatch, control_plane):
    """Customer whose contacts also hold a phone, an attribute no link holds, and whose rows an
    MDM crosswalk table of crm matches: contact C-3, under a name of its own, is user 7."""
    readers = {
        **_TABLES["contacts"][1],
        "phone": ("varchar", _ALL),
    }
    monkeypatch.setitem(_TABLES, "contacts", ("crm", readers))
    xref = {c: ("varchar", [r for r in _ALL if r != "no_key"]) for c in COLUMNS}
    monkeypatch.setitem(_TABLES, "xref", ("crm", xref))
    monkeypatch.setitem(_KEYS, "xref", None)
    return await _opened(monkeypatch, control_plane, _refer)


async def _refer(conn, ids: dict[str, int]) -> None:
    [entity] = await store.list_entities(conn)
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == ids["contacts"])
        .values(class_term_id=entity["term_id"])
    )
    phone = await glossary_repo.create_abstract_term(
        conn, "phone", definition="A phone number", domains={"entities"}
    )
    await conn.execute_core(
        insert(glossary_term_refs).values(
            term_id=phone, table_id=ids["contacts"], column_name="phone"
        )
    )
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == ids["xref"])
        .values(mdm_mapping=True)
    )


#: Contacts under names of their own: C-4 has the email of user 7, C-5 says it is user 7.
_JOINED = (("C-4", "R. Martinez", "bob@X.com", None), ("C-5", "Roberto", None, "7"))


@pytest.fixture
async def joined(monkeypatch, control_plane):
    """Customer whose users and contacts hold an email, an identifier, and whose contacts a
    confirmed identity relationship joins to the users."""
    monkeypatch.setitem(
        _TABLES, "users", ("sales", {**_TABLES["users"][1], "email": ("varchar", _ALL)})
    )
    more = {"mail": ("varchar", _ALL), "user_ref": ("varchar", _ALL)}
    monkeypatch.setitem(_TABLES, "contacts", ("crm", {**_TABLES["contacts"][1], **more}))
    return await _opened(monkeypatch, control_plane, _join, _JOINED)


async def _join(conn, ids: dict[str, int]) -> None:
    [entity] = await store.list_entities(conn)
    await store.update_entity(
        conn, entity["name"], normalization={"identifier": {"email": ["lowercase", "trim"]}}
    )
    for table, column in (("users", "email"), ("contacts", "mail")):
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=entity["term_id"], table_id=ids[table], column_name=column
            )
        )
        await groundings.confirm_role(
            conn, ids[table], column, role="identifier", key_space="email", by="s"
        )
    await conn.execute_core(
        insert(relationships).values(
            id="contact-user",
            source_table_id=ids["contacts"],
            source_column="user_ref",
            target_table_id=ids["users"],
            target_column="id",
            cardinality="many-to-one",
            relation_kind="identity",
            relation_kind_confirmed=True,
        )
    )


async def _opened(monkeypatch, control_plane, more=None, contacts=()) -> Any:
    db = control_plane.org()

    async def node(table: dict) -> sqlglot.exp.Table:
        return sqlglot.exp.table_(table["table_name"], quoted=True)

    async with db.acquire() as conn:
        ids = await _model(conn)
        if more is not None:
            await more(conn, ids)
        declared = await groundings.entity_sources(conn, "customer")
        [entity] = await store.list_entities(conn)
        built = await store.entity_for_build(conn, "customer")
        walks, _fed = await crosswalk_store.crosswalks_of(
            await crosswalk_store.marked_tables(conn),
            declared,
            await crosswalk_store.mapped_tables(conn, declared, node),
            node,
            # The only entity in service lists the rows naming none (plans.load_plans).
            (entity["name"],),
        )
        con = _build(built, declared, walks, contacts)
        await _hold_keys(conn, con)
    tables = _served_tables(ids)
    governance = _governance(tables, entity, declared)
    read: list[tuple[str, str]] = []

    async def governed(sql: str, role: str) -> list[tuple]:
        read.append((role, sql))
        tree = sqlglot.parse_one(sql, read="postgres")
        return con.execute(
            transpile(apply_governance(tree, governance[role]), "duckdb", generated=False)
        ).fetchall()

    def published_as(_state, role: str, table_id: int):
        [row] = [t for t in tables if t["id"] == table_id]
        served = governance[role].visible_columns[table_id]
        if row["domain_id"] not in ROLES[role]["domain_access"] or not served:
            return None
        return f'"{row["domain_id"]}"."{row["table_name"]}"', {c: c for c in served}

    async def is_built(_state, kind: str) -> set[str]:
        return {HUB: {"customer"}, VALUES: {"customer"}, LINKS: {"sales", "crm"}}[kind]

    async def no_column_aliases(_name, _domains):
        return []

    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)
    monkeypatch.setattr(appmod.state, "tables", tables, raising=False)
    monkeypatch.setattr(appmod.state, "role_build_inputs", {"withdrawn_tables": []}, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    monkeypatch.setattr("provisa.api.mcp.entity_tools._governed", governed)
    monkeypatch.setattr("provisa.api.mcp.entity_tools._built", is_built)
    monkeypatch.setattr("provisa.discovery.gather._published_as", published_as)
    monkeypatch.setattr("provisa.api.role_surface.role_surface", lambda _state, role: role)
    monkeypatch.setattr(
        "provisa.pgwire.governed_plan.role_governance", lambda _state, _surface, r: governance[r]
    )
    monkeypatch.setattr("provisa.api._entity_tables.column_aliases", no_column_aliases)
    [(key,)] = con.execute(
        "SELECT hub_key FROM hub_customer WHERE display_name = 'Bob Martinez'"
    ).fetchall()
    return types.SimpleNamespace(
        key=key,
        ids=ids,
        con=con,
        read=read,
        db=db,
        tables=tables,
        governance=governance,
        declared=declared,
        entity=entity,
        masks={},
    )


async def _record(customer, role: str) -> dict:
    return await router.record(_request(role), "customer", customer.key)


#: A random key's text (REQ-2394): a v4 UUID, lowercase.
_RANDOM_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _told(record: dict) -> str:
    """``record`` as its reader is told it, lowercased, each random key in it replaced: a key's
    text can hold a withheld value's by chance (``...c-1...``), and a key tells nothing of a row."""
    return _RANDOM_KEY.sub("<key>", json.dumps(record).lower())


def _rows(record: dict) -> list[tuple]:
    return [
        (
            r["domain_id"],
            r["table_name"],
            r["key"] and {k["column_name"]: k["value"] for k in r["key"]},
        )
        for r in record["sources"]
    ]


async def test_a_record_shows_its_golden_record_its_rows_and_what_matched_each(customer):
    shown = await _record(customer, "steward")
    assert shown["display_name"] == "Bob Martinez"
    # Each kept value with the table it came from and the rule that kept it.
    kept = {
        v["column"]: (
            v["value"],
            v["reason"],
            [(s["table_name"], s["column_name"]) for s in v["sources"]],
        )
        for v in shown["golden"]["values"]
    }
    assert kept["display_name"] == ("Bob Martinez", "canonical", [("users", "name")])
    assert kept["authoritative_key"] == ("7", "authoritative", [("users", "id")])
    # Both source rows, each with its system, table, key and values, and what matched it.
    assert _rows(shown) == [
        ("crm", "contacts", {"code": "C-1"}),
        ("sales", "users", {"id": "7"}),
    ]
    [contact, user] = shown["sources"]
    assert {r["source_id"] for r in shown["sources"]} == {"pg"}
    assert (user["evidence"]["rung"], user["evidence"]["key_space"]) == ("key", "users")
    assert user["evidence"]["alias"] is None
    assert contact["evidence"]["rung"] == "name"
    assert 0 < contact["evidence"]["score"] <= 1
    assert contact["evidence"]["alias"] == {
        "alias": "Bobby Martinez",
        "canonical": "bob martinez",
        "stewards": True,
        "sources": [],
    }
    assert [(v["column_name"], v["value"]) for v in contact["values"]] == [
        ("cname", "Bobby Martinez")
    ]
    # The golden record of the domain that adopted it, each column with its place in lineage.
    [view] = shown["golden"]["views"]
    assert (view["domain_id"], view["table_name"]) == ("sales", "golden_customer")
    assert {c["name"]: c["lineage"] for c in view["columns"]} == {
        "hub_key": "sales.golden_customer.hub_key",
        "display_name": "sales.golden_customer.display_name",
    }
    assert set(shown["details"]) == {
        "norm_name",
        "first_seen",
        "last_seen",
        "retired",
        "excluded",
    }


async def test_a_role_that_cannot_read_crm_sees_only_the_users_row(customer):
    shown = await _record(customer, "no_crm")
    assert _rows(shown) == [("sales", "users", {"id": "7"})]
    assert shown["display_name"] == "Bob Martinez"
    told = _told(shown)
    for withheld in ("crm", "contacts", "cname", "bobby", "c-1"):
        assert withheld not in told, withheld


async def test_a_withheld_value_is_looked_for_beside_keys_that_hold_its_text(
    monkeypatch, control_plane
):
    """Every random key holds ``c-1``, a withheld row's key lowercased: the record still tells
    nothing of that row, and the check does not read the keys as telling it."""
    made = iter(range(1, 1 << 20))
    monkeypatch.setattr(
        build_helpers,
        "uuid",
        types.SimpleNamespace(
            uuid4=lambda: uuid.UUID(f"{(n := next(made)):07x}c-1000-4000-8000-{n:012x}")
        ),
    )
    monkeypatch.setattr(build_helpers.KEYRING, "held", {})
    monkeypatch.setattr(build_helpers.KEYRING, "rows", {})
    customer = await _opened(monkeypatch, control_plane)
    shown = await _record(customer, "no_crm")
    assert "c-1" in json.dumps(shown)
    assert _rows(shown) == [("sales", "users", {"id": "7"})]
    told = _told(shown)
    for withheld in ("crm", "contacts", "cname", "bobby", "c-1"):
        assert withheld not in told, withheld


async def test_a_row_drawn_from_a_column_the_role_is_not_served_is_not_shown(customer):
    shown = await _record(customer, "no_crm_name")
    assert _rows(shown) == [("sales", "users", {"id": "7"})]
    told = _told(shown)
    for withheld in ("contacts", "cname", "bobby", "c-1"):
        assert withheld not in told, withheld


async def test_a_records_mentions_in_text_are_shown_to_the_readers_of_the_text(customer):
    # REQ-2281 (amended 2026-12-27, ONE KIND OF ENTITY): each mention with its text and score.
    customer.con.execute(
        "INSERT INTO links_crm (entity, hub_key, source_ref, source_table, source_column, "
        "raw_value, norm_value, score, match) VALUES "
        "('text:entity:customer', ?, 'contacts.cname', 'contacts', 'cname', 'Bob rang', 'bob', "
        "0.8, 'mention'), "
        "('text:entity:customer', ?, 'contacts.cname', 'contacts', 'cname', 'Bob Martinez came', "
        "'bob martinez', 0.95, 'mention'), "
        "('text:entity:customer', 'another', 'contacts.cname', 'contacts', 'cname', 'Ann', 'ann', "
        "1.0, 'mention')",
        [customer.key, customer.key],
    )
    shown = await _record(customer, "steward")
    assert [
        (m["table_name"], m["column_name"], m["text"], m["score"]) for m in shown["mentions"]
    ] == [
        ("contacts", "cname", "Bob Martinez came", 0.95),
        ("contacts", "cname", "Bob rang", 0.8),
    ]
    assert shown["text_type"] is None
    # Neither a reader of no domain of the text nor one not served its column is shown one.
    for role in ("no_crm", "no_crm_name"):
        assert (await _record(customer, role))["mentions"] == []


async def test_a_row_under_a_random_key_has_its_unlinked_value_and_its_cross_reference(referenced):
    linked = referenced.con.execute(
        "SELECT row_key, source_table FROM links_crm WHERE raw_value = 'R. M. Holdings'"
    ).fetchall()
    shown = await _record(referenced, "steward")
    [contact] = [r for r in shown["sources"] if (r["key"] or [{}])[0].get("value") == "C-3"]
    assert [(contact["row"], contact["table_name"])] == linked
    # The phone is in no link: the row itself was read and told by its key.
    assert {v["column_name"]: v["value"] for v in contact["values"]} == {
        "cname": "R. M. Holdings",
        "phone": "555-0103",
    }
    assert contact["evidence"]["rung"] == "locator"
    reference = contact["evidence"]["reference"]
    assert {k: reference[k] for k in ("table_name", "master_id", "keys")} == {
        "table_name": "xref",
        "master_id": "G9",
        "keys": '["C-3"]',
    }
    # Every row's key is random, and nothing told is a digest of what it locates.
    told = json.dumps(shown)
    assert not re.search(r"\b[0-9a-f]{32}\b", told)
    for table, column, value in (("contacts", "code", "C-3"), ("users", "id", "7")):
        assert record_view.row_key("customer", table, {column: value}) not in told


async def test_a_role_not_served_the_cross_reference_is_told_no_row_of_it(referenced):
    shown = await _record(referenced, "no_key")
    [contact] = [r for r in shown["sources"] if (r["key"] or [{}])[0].get("value") == "C-3"]
    assert contact["evidence"]["rung"] == "locator"
    assert contact["evidence"]["key_space"] is None
    assert contact["evidence"]["reference"] is None
    assert "G9" not in json.dumps(shown)


async def test_a_row_the_org_holds_no_key_for_has_none_and_is_given_none(customer):
    held = record_view.row_key("customer", "users", {"id": "7"})
    unheld = record_view.row_key("customer", "users", {"id": "99"})
    [(key,)] = customer.con.execute(
        "SELECT row_key FROM row_keys_customer WHERE locator = ?", [held]
    ).fetchall()
    async with customer.db.acquire() as conn:
        for _ in range(2):
            answered = await hub_keys.of_rows(conn, "customer", [held, unheld, held])
            assert answered == {held: key}
        assert await hub_keys.of_rows(conn, "person", [held]) == {}
        assert await hub_keys.of_rows(conn, "customer", []) == {}


async def test_a_row_whose_key_the_role_is_not_served_is_shown_without_it(customer):
    shown = await _record(customer, "no_key")
    [user] = [r for r in shown["sources"] if r["table_name"] == "users"]
    assert user["key"] is None
    assert [(v["column_name"], v["value"]) for v in user["values"]] == [("name", "Bob Martinez")]
    # Neither the key nor the table column it is matched by is told.
    assert user["evidence"]["key_space"] is None
    assert "authoritative_key" not in {v["column"] for v in shown["golden"]["values"]}


async def test_a_name_from_a_source_the_role_cannot_read_is_withheld_and_said_to_be(customer):
    customer.con.execute(
        "UPDATE hub_customer SET display_name = 'Bobby Martinez', display_source = 'contacts.cname'"
    )
    shown = await _record(customer, "no_crm")
    assert (shown["display_name"], shown["golden"]["name_withheld"]) == (None, True)
    assert "display_name" not in {v["column"] for v in shown["golden"]["values"]}
    assert (await _record(customer, "steward"))["golden"]["name_withheld"] is False


async def test_a_proposed_row_is_not_one_of_the_records(customer):
    proposed = customer.con.execute(
        "SELECT match FROM links_crm WHERE raw_value = 'Bob Martines' AND hub_key = ?",
        [customer.key],
    ).fetchall()
    assert proposed and {m for (m,) in proposed}.isdisjoint({"exact", "name"})
    assert "Bob Martines" not in json.dumps(await _record(customer, "steward"))


async def test_every_read_is_governed_as_the_reader(customer):
    await _record(customer, "no_crm")
    assert {role for role, _sql in customer.read} == {"no_crm"}


async def test_the_records_tab_counts_under_the_readers_own_rights(customer, monkeypatch):
    asked = []

    async def suggested(_request, name):
        asked.append(name)
        return {"can_decide": len(asked) == 1, "suggestions": [{}, {}], "hidden_count": 0}

    monkeypatch.setattr("provisa.api.admin.entity_alias_review_router.suggested", suggested)
    assert await router.records(_request("steward"), "customer") == {
        "built": True,
        "records": 2,
        "source_rows": 3,
        "review": 2,
    }
    # crm's row is not counted, and one who decides no suggestion is told of none.
    assert await router.records(_request("no_crm"), "customer") == {
        "built": True,
        "records": 2,
        "source_rows": 2,
        "review": None,
    }
    assert asked == ["customer", "customer"]


async def test_the_records_tab_of_an_entity_never_built_says_so(customer, monkeypatch):
    async def nothing_built(_state, _kind):
        return set()

    monkeypatch.setattr("provisa.api.mcp.entity_tools._built", nothing_built)
    assert await router.records(_request("steward"), "customer") == {
        "built": False,
        "records": 0,
        "source_rows": 0,
        "review": None,
    }
    assert customer.read == []


async def test_a_record_needs_the_entities_domain_and_is_refused_by_name(customer):
    for read in (router.record(_request("outsider"), "customer", customer.key),
                 router.records(_request("outsider"), "customer")):  # fmt: skip
        with pytest.raises(ApiError) as refused:
            await read
        assert refused.value.status_code == 403
    for name, key, code in (
        ("nothing", customer.key, "entity.not_found"),
        ("customer", "no-such-key", "entity.record_not_found"),
    ):
        with pytest.raises(ApiError) as unknown:
            await router.record(_request("steward"), name, key)
        assert (unknown.value.status_code, unknown.value.code) == (404, code)


# --- REQ-2375: why each row belongs, and by what evidence ------------------------------------------


def _held(v: dict) -> str:
    return f"{v['domain_id']}.{v['table_name']}.{v['column_name']} {v['value']}"


def _equals(spellings: list[dict], own: list[int], i: int) -> list[str]:
    """Where a row belonging by the spellings ``own`` is told the equals of its ``i``-th are: every
    spelling of the same number that another row holds, as the record view reads the answer."""
    number = spellings[i]["equals"]
    return [
        _held(s)
        for n, s in enumerate(spellings)
        if number is not None and s["equals"] == number and s["rows"] > (n in own)
    ]


def _why(record: dict) -> dict[str, tuple]:
    """Each row's rule, and the values it belongs by with where else each is held, by its key."""
    spelled = record["spellings"]
    return {
        (r["key"] or [{"value": "?"}])[0]["value"]: (
            r["evidence"]["rule"],
            [
                (_held(spelled[i]), _equals(spelled, r["evidence"]["values"], i))
                for i in r["evidence"]["values"]
            ],
        )
        for r in record["sources"]
    }


def _mask(customer, role: str, table: str, column: str) -> None:
    """``role`` reads ``column`` masked, in its table and, as the schema build derives it, in every
    table of the entity's that holds its values."""
    rule = MaskingRule(mask_type=MaskType.constant, value="***")
    customer.masks.setdefault((customer.ids[table], role), {})[column] = (rule, "varchar")
    customer.governance.update(
        _governance(customer.tables, customer.entity, customer.declared, customer.masks)
    )


async def test_each_row_says_the_rule_the_evidence_and_the_score_it_belongs_by(joined):
    shown = await _record(joined, "steward")
    assert _why(shown) == {
        # The authoritative row the record was made for.
        "7": ("key", [("sales.users.id 7", [])]),
        "C-1": (
            "alias",
            [("crm.contacts.cname Bobby Martinez", ["sales.users.name Bob Martinez"])],
        ),
        # An email compared as the identifier's rules fold it, each told as its own row holds it.
        "C-4": ("identifier", [("crm.contacts.mail bob@X.com", ["sales.users.email Bob@x.com"])]),
        # An identity relationship's value is in no link: it is read of the row itself.
        "C-5": ("identity_relationship", [("crm.contacts.user_ref 7", ["sales.users.id 7"])]),
    }
    assert all(0 < r["evidence"]["score"] <= 1 for r in shown["sources"])
    spaces = {r["key"][0]["value"]: r["evidence"]["key_space"] for r in shown["sources"]}
    assert (spaces["C-4"], spaces["C-5"]) == ("email", "contacts.user_ref")


async def test_evidence_in_a_table_the_role_cannot_read_is_not_told(joined):
    shown = await _record(joined, "no_crm")
    assert _why(shown) == {"7": ("key", [("sales.users.id 7", [])])}
    for withheld in ("contacts", "roberto", "bobby", "user_ref"):
        assert withheld not in _told(shown), withheld
    # A reader of crm who is not served the users' key is told the contact's own value alone.
    shown = await _record(joined, "no_key")
    hidden = {r["values"][0]["value"]: r["evidence"] for r in shown["sources"]}
    # The space is its own column, which it is served; the users' key it joins is not told.
    assert hidden["Roberto"]["key_space"] == "contacts.user_ref"
    spelled, own = shown["spellings"], hidden["Roberto"]["values"]
    assert [(_held(spelled[i]), _equals(spelled, own, i)) for i in own] == [
        ("crm.contacts.user_ref 7", [])
    ]


async def test_a_masked_value_is_told_masked_and_never_said_to_equal_another(joined):
    _mask(joined, "steward", "users", "email")
    why = _why(await _record(joined, "steward"))
    # The contact's own email is the reader's to read; that the user's is its equal is not told.
    assert why["C-4"] == ("identifier", [("crm.contacts.mail bob@X.com", [])])
    _mask(joined, "steward", "contacts", "mail")
    shown = await _record(joined, "steward")
    assert _why(shown)["C-4"] == ("identifier", [("crm.contacts.mail ***", [])])
    assert "bob@x.com" not in _told(shown)


async def test_a_row_alone_in_its_record_says_so(customer):
    customer.con.execute("UPDATE links_sales SET rung = 'unresolved', rung_key_space = NULL")
    shown = await _record(customer, "no_crm")
    assert _why(shown) == {"7": ("surrogate", [])}


def test_every_rung_that_makes_a_row_a_member_has_a_rule():
    from provisa.entities.build import RUNG_UNRESOLVED, RUNGS

    assert set(record_view.RULES) == {*RUNGS.values(), RUNG_UNRESOLVED}
    assert record_view.rule_of("name", aliased=True) == "alias"
    # A row an identifier resolved belongs by it, whatever alias its name also is.
    assert record_view.rule_of("identifier", aliased=True) == "identifier"


def _at(row: str, value: str, column: str = "mail", **given) -> record_view.Evidence:
    held = {"compared_as": ("identifier", "email", "a@x"), "decides": True, **given}
    return record_view.Evidence(row, 1, column, value, **held)


def test_a_value_many_rows_hold_is_told_once_for_each_column():
    rows = [_at(f"r{i}", "a@x") for i in range(1000)]
    listed, by_row = record_view.spellings([*rows, _at("other", "A@x")])
    assert [(s.column, s.value, s.rows, s.equals) for s in listed] == [
        ("mail", "A@x", 1, 0),
        ("mail", "a@x", 1000, 0),
    ]
    assert (by_row["r0"], by_row["other"]) == ([1], [0])


def test_rows_all_spelled_differently_are_told_once_each():
    """What a record's evidence holds grows with its rows, not with their square."""
    listed, by_row = record_view.spellings([_at(f"r{i}", f"a{i}@x") for i in range(1000)])
    assert len(listed) == 1000 and {s.equals for s in listed} == {0}
    assert sum(len(held) for held in by_row.values()) == 1000


def test_what_one_row_holds_twice_and_what_is_masked_are_told_as_held():
    listed, by_row = record_view.spellings(
        [
            _at("r1", "a@x"),
            _at("r1", "a@x", "other_mail"),
            _at("r2", "***", compared_as=None),
            # A value no row belongs by, and none that does equals, is not listed.
            _at("r2", "555", "phone", compared_as=("attribute", "phone", "555"), decides=False),
        ]
    )
    # Each is held by its one row, so the row is told no equal of either.
    assert [(s.column, s.rows, s.equals) for s in listed] == [
        ("mail", 1, 0),
        ("other_mail", 1, 0),
        ("mail", 1, None),
    ]
    assert by_row == {"r1": [0, 1], "r2": [2]}


def test_rows_linked_by_one_column_are_asked_for_by_one_list():
    table = record_view.SourceTable('"crm"."contacts"', {"mail": "mail"}, frozenset({"mail"}))
    rows = [[_link(source_column="mail", raw_value=f"{i}@x")] for i in (1, 2, 2)]
    sql = record_view.source_rows_sql(table, rows, ["mail"])
    assert sql is not None and sql.endswith("WHERE \"mail\" IN ('1@x', '2@x')")


async def _references(customer, monkeypatch, role: str) -> dict:
    """What the MCP tool answers ``role`` of the record."""
    from provisa.api.mcp import entity_tools

    async def none_hidden(*_asked):
        return 0

    monkeypatch.setattr(entity_tools, "_hidden_links", none_hidden)
    # The role's compiled schema is the fixture's governance here.
    monkeypatch.setattr(entity_tools, "require_role", lambda role, _state: role)
    return await entity_tools.entity_references(
        appmod.state, role, _request(role), "customer", customer.key
    )


@pytest.mark.parametrize("unread", ["crm.contacts", "entities.customer__values"])
@pytest.mark.parametrize(
    "failure",
    [
        PermissionError("[V005] Column 'cname' is masked and may not appear in a WHERE clause"),
        RuntimeError('relation "public.contacts" does not exist'),
        TimeoutError("statement deadline"),
    ],
)
async def test_the_mcp_tool_answers_a_record_whose_reasons_cannot_be_read(
    joined, monkeypatch, unread, failure
):
    from provisa.api.mcp import entity_tools

    whole = await _references(joined, monkeypatch, "steward")
    read = entity_tools._governed

    async def failing(sql: str, role: str) -> list[tuple]:
        if unread in sql.replace('"', ""):
            raise failure
        return await read(sql, role)

    monkeypatch.setattr(entity_tools, "_governed", failing)
    told = await _references(joined, monkeypatch, "steward")
    answered = ("entity", "hub_key", "references", "mentions", "hidden_count")
    assert {k: told[k] for k in answered} == {k: whole[k] for k in answered}
    assert told["references"]["crm"]["contacts"]["cname"]
    # The reasons are said to be unread, in words that name nothing.
    assert (told["rows"], told["spellings"]) == (None, None)
    assert told["rows_unread"] == "Why the source rows belong could not be read."
    assert whole["rows_unread"] is None and str(failure) not in json.dumps(told)


async def test_a_records_answer_grows_with_its_rows_however_they_are_spelled(
    monkeypatch, control_plane
):
    """120 contacts hold the user's email, each spelled its own way: why they belong costs the
    record view less than the rows themselves, and the MCP tool less than nine times as much."""
    word = "bob@xcom.com"
    at = [i for i, c in enumerate(word) if c.isalpha()][:7]
    spelled = [
        "".join(c.upper() if i in at and n >> at.index(i) & 1 else c for i, c in enumerate(word))
        for n in range(120)
    ]
    rows = tuple((f"M-{n}", f"Other {n}", mail, None) for n, mail in enumerate(spelled))
    more = {"mail": ("varchar", _ALL), "user_ref": ("varchar", _ALL)}
    users = {**_TABLES["users"][1], "email": ("varchar", _ALL)}
    monkeypatch.setitem(_TABLES, "users", ("sales", users))
    monkeypatch.setitem(_TABLES, "contacts", ("crm", {**_TABLES["contacts"][1], **more}))
    opened = await _opened(monkeypatch, control_plane, _join, rows)
    [(opened.key,)] = opened.con.execute(
        "SELECT DISTINCT hub_key FROM links_crm WHERE raw_value = ?", [word]
    ).fetchall()

    shown = await _record(opened, "steward")
    assert len(shown["sources"]) == 120
    whole = len(json.dumps(shown))
    shown.pop("spellings", None)
    for r in shown["sources"]:
        del r["evidence"]["values"]
    assert whole < 2 * len(json.dumps(shown))

    told = await _references(opened, monkeypatch, "steward")
    assert len(told["rows"]) == 120
    whole = len(json.dumps(told))
    for why in ("rows", "spellings", "rows_unread"):
        told.pop(why, None)
    assert whole < 10 * len(json.dumps(told))


async def test_the_mcp_tool_names_a_space_to_a_reader_served_it_alone(referenced, monkeypatch):
    def spaces(told: dict) -> set[tuple]:
        return {
            (lk["raw_value"], lk["rung"], lk["rung_key_space"])
            for tables in told["references"].values()
            for columns in tables.values()
            for links in columns.values()
            for lk in links
        }

    steward = await _references(referenced, monkeypatch, "steward")
    assert ("R. M. Holdings", "locator", "crosswalk:crm.xref") in spaces(steward)
    [row] = [r for r in steward["rows"] if r["key"] == {"code": "C-3"}]
    assert (row["key_space"], row["master_id"]) == ("crosswalk:crm.xref", "G9")
    # The crosswalk table's columns are not served to this role: nothing tells it of the table.
    hidden = await _references(referenced, monkeypatch, "no_key")
    assert ("R. M. Holdings", "locator", None) in spaces(hidden)
    assert "xref" not in json.dumps(hidden)


async def test_the_mcp_tool_names_an_identity_relationships_column_to_its_reader(
    joined, monkeypatch
):
    told = await _references(joined, monkeypatch, "steward")
    [link] = [
        lk for lk in told["references"]["crm"]["contacts"]["cname"] if lk["raw_value"] == "Roberto"
    ]
    assert (link["rung"], link["rung_key_space"]) == ("locator", "contacts.user_ref")


async def test_the_mcp_tool_tells_each_row_why_it_belongs(joined, monkeypatch):
    told = await _references(joined, monkeypatch, "steward")
    by_key = {next(iter(r["key"].values())): r for r in told["rows"]}
    assert set(by_key) == {"7", "C-1", "C-4", "C-5"}
    place = {"domain_id": "crm", "table_name": "contacts", "column_name": "mail"}
    assert by_key["C-4"] == {
        "domain_id": "crm",
        "table_name": "contacts",
        "key": {"code": "C-4"},
        "rule": "identifier",
        "key_space": "email",
        "score": 1.0,
        "evidence": by_key["C-4"]["evidence"],
        "alias_of": None,
        "master_id": None,
    }
    [own] = by_key["C-4"]["evidence"]
    spelled = told["spellings"]
    number = spelled[own]["equals"]
    assert spelled[own] == {**place, "value": "bob@X.com", "rows": 1, "equals": number}
    assert _equals(spelled, [own], own) == ["sales.users.email Bob@x.com"]
    assert (by_key["C-1"]["rule"], by_key["C-1"]["alias_of"]) == ("alias", "bob martinez")
    # A role that cannot read crm is told of no row of it.
    told = await _references(joined, monkeypatch, "no_crm")
    assert [r["table_name"] for r in told["rows"]] == ["users"]
    assert "roberto" not in json.dumps(told).lower()


async def _rules(joined, role: str, columns: dict, domain: str, *, values: bool = True) -> dict:
    """What a catalog published as ``role`` is told of ``domain``'s rows, by rule and column."""
    from provisa.api.mcp.entity_tools import _domain_table, _governed, _hub, _values
    from provisa.entities import record_rules
    from provisa.entities.served import link_table

    sql = record_rules.rules_sql(
        _domain_table(link_table(domain)),
        (_hub("customer"), _values("customer")) if values else None,
        "customer",
        columns,
    )
    rows = [dict(zip(record_rules.RULES_READ, r, strict=True)) for r in await _governed(sql, role)]
    return {
        (record_view.rule_of(r["rung"], aliased=r["aliased"]), r["decided_by"]): (
            r["matched_rows"],
            r["rung_key_space"],
        )
        for r in rows
    }


async def test_a_catalog_is_told_how_many_rows_each_rule_matched(joined):
    crm = {"contacts": {"code", "cname", "mail", "user_ref"}}
    told = await _rules(joined, "steward", crm, "crm")
    # C-1 by its alias, C-4 by its email, C-5 by the identity relationship; C-2 as it was built.
    assert told[("alias", "cname")] == (1, None)
    assert told[("identifier", "mail")] == (1, "email")
    assert told[("identity_relationship", None)][0] == 1
    # A role not served the values table is told no alias.
    assert ("alias", "cname") not in await _rules(joined, "steward", crm, "crm", values=False)
    # Of columns the role is not served, nothing.
    only = await _rules(joined, "steward", {"contacts": {"cname"}}, "crm")
    assert ("identifier", "mail") not in only


# --- a row matched by a column's alias, and by an MDM crosswalk row -------------------------------


def _link(**given) -> RowLink:
    return RowLink(
        **{
            "row_key": "r",
            "source_ref": "contacts.cname",
            "source_table": "contacts",
            "source_column": "cname",
            "role": "name",
            "key_space": None,
            "raw_value": "Bobby",
            "norm_value": "bobby",
            "score": 0.9,
            "rung": "name",
            "rung_key_space": None,
            **given,
        }
    )


async def _reader(customer, role: str) -> Any:
    async with customer.db.acquire() as conn:
        declared = await groundings.entity_sources(conn, "customer")
    return router._Reader(role, declared, frozenset(ROLES[role]["domain_access"]))


async def test_a_columns_alias_names_its_column_only_for_the_name_it_stands_for(
    customer, monkeypatch
):
    async def column_aliases(_name, _domains):
        return [{"alias": "bobby", "canonical": "bob", "conflict": False}]

    monkeypatch.setattr("provisa.api._entity_tables.column_aliases", column_aliases)
    matched = record_view.matched_names(
        [{"role": "name", "source_ref": "contacts.cname matched by users.name", "value": "bob"}]
    )
    judge = await router._stands_for("customer", matched, ["crm"])
    reader = await _reader(customer, "steward")
    told = router._alias(reader, [_link()], matched, judge)
    assert told is not None
    assert (told["alias"], told["canonical"], told["stewards"]) == ("Bobby", "bob", False)
    assert [(s["table_name"], s["column_name"]) for s in told["sources"]] == [("users", "name")]
    # Another row of the same column holding the name itself was matched by no alias.
    own = _link(raw_value="Bob", norm_value="bob")
    assert router._alias(reader, [own], matched, judge) is None


MARKED_ID = 9100


def _matched_by_crosswalk(customer, *rows: tuple, hidden: str | None = None) -> None:
    """The users row matched by a row of ``crm.mdm_rows``, a table marked as an MDM mapping that
    holds ``rows`` for it; ``hidden`` is a column of it no role is served."""
    declared = ", ".join(f'"{c}" VARCHAR' for c in COLUMNS)
    customer.con.execute(f"CREATE TABLE crm.mdm_rows ({declared})")
    customer.con.executemany(
        "INSERT INTO crm.mdm_rows VALUES ('customer', ?, 'pg', 'users', ?, ?)", list(rows)
    )
    customer.con.execute(
        "UPDATE links_sales SET rung = 'locator', rung_key_space = 'crosswalk:crm.mdm_rows'"
    )
    customer.tables.append(
        {
            "id": MARKED_ID,
            "source_id": DERIVED_SOURCE_ID,
            "domain_id": "crm",
            "schema_name": "views",
            "table_name": "mdm_rows",
            "alias": None,
            "columns": [{"column_name": c, "alias": None, "visible_to": _ALL} for c in COLUMNS],
        }
    )
    for gov in customer.governance.values():
        gov.table_map["crm.mdm_rows"] = MARKED_ID
        gov.all_columns[MARKED_ID] = [(c, "varchar") for c in COLUMNS]
        gov.visible_columns[MARKED_ID] = frozenset(c for c in COLUMNS if c != hidden)


async def _user_reference(customer, role: str) -> dict | None:
    shown = await _record(customer, role)
    [user] = [r for r in shown["sources"] if r["table_name"] == "users"]
    assert user["evidence"]["rung"] == "locator"
    return user["evidence"]["reference"]


@pytest.mark.parametrize("keys", ["[7]", '["7"]', '["007"]'])
async def test_a_crosswalk_row_is_told_to_a_role_served_its_columns(customer, keys):
    _matched_by_crosswalk(customer, ("M-8", '["id"]', "[17]"), ("M-9", '["id"]', keys))
    told = await _user_reference(customer, "steward")
    assert told is not None
    # The key is compared as the build compares it: 007 is row 7, and 17 is another.
    assert (told["master_id"], told["keys"]) == ("M-9", keys)
    assert (told["domain_id"], told["table_name"], told["column_name"]) == (
        "crm",
        "mdm_rows",
        "master_id",
    )


async def test_a_crosswalk_row_may_name_its_record_by_columns_that_feed_nothing(customer):
    _matched_by_crosswalk(
        customer,
        ("M-8", '["name","city"]', '["Bob Martinez","Waco"]'),
        ("M-9", '["name","city"]', '["Bob Martinez","Austin"]'),
    )
    told = await _user_reference(customer, "steward")
    assert told is not None and told["master_id"] == "M-9"
    # What was read only to find it is no value of the record.
    [user] = [
        r for r in (await _record(customer, "steward"))["sources"] if r["table_name"] == "users"
    ]
    assert "city" not in {v["column_name"] for v in user["values"]}


@pytest.mark.parametrize("hidden", [None, "keys"])
async def test_a_crosswalk_row_is_not_told_to_a_role_not_served_its_columns(customer, hidden):
    _matched_by_crosswalk(customer, ("M-9", '["id"]', "[7]"), hidden=hidden)
    role = "no_crm" if hidden is None else "steward"
    assert await _user_reference(customer, role) is None
    assert "M-9" not in json.dumps(await _record(customer, role))


async def test_a_match_space_naming_an_unserved_column_is_not_told(customer):
    steward, no_crm = await _reader(customer, "steward"), await _reader(customer, "no_crm")
    for reader in (steward, no_crm):
        for s in reader.sources:
            s["locators"] = (("code", "contacts.code"),) if s["table_name"] == "contacts" else ()
    assert steward.space("locator", "contacts.code") == "contacts.code"
    assert no_crm.space("locator", "contacts.code") is None
    assert no_crm.space("identifier", "lei") == "lei"


def test_a_row_key_hashes_as_the_build_does():
    from provisa.entities.sql_tree import query, row_key_expr

    con = duckdb.connect()
    con.execute("CREATE TABLE t (b INTEGER, a VARCHAR, c VARCHAR)")
    con.execute("INSERT INTO t VALUES (4, 'x', NULL)")
    sql = query([row_key_expr("e", "t", ["b", "a", "c"])], sqlglot.exp.table_("t"))
    [(built,)] = con.execute(sql.sql("duckdb")).fetchall()
    assert record_view.row_key("e", "t", {"a": "x", "b": "4", "c": None}) == built


async def test_the_registered_ids_are_the_tables(customer):
    async with customer.db.acquire() as conn:
        held = (await conn.execute_core(select(registered_tables.c.id))).fetchall()
    assert set(customer.ids.values()) <= {r.id for r in held}
