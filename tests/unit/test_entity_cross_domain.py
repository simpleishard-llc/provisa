# Copyright (c) 2026 Kenneth Stott
# Canary: 57cc25b0-1cd8-419f-9417-38c9216c3a98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-20), CROSS-DOMAIN THROUGH OPTIONAL RELATIONSHIPS: the grounded tables
of two domains grounding one entity are related to each other, both ways, through the two domains'
link tables joined on hub_key, read as one junction: a plain view served to the readers of both
link tables and to no one else. Removing a grounding removes its relationships."""

# Requirements: REQ-2281, REQ-2426

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlalchemy import delete, insert, select, update

from provisa.api import _entity_tables
from provisa.api.admin.db_queries import fetch_tables
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import glossary_term_refs, roles, table_columns
from provisa.entities import served, views
from provisa.entities.governance import without_masked_pairs
from provisa.entities.served import HUB, LINKS, PAIRS, VIEW_SCHEMA
from provisa.security.masking import MaskingRule, MaskType
from provisa.security.rights import compute_meta_row_scope
from tests.unit.test_entities_store import _conn
from tests.unit.test_entities_views import _billing_grounding, _party

pytestmark = pytest.mark.unit

_PAIR = (PAIRS, "billing__crm__entity_pairs")
_IDS = {(HUB, "customer"): 101, (LINKS, "crm"): 201, (LINKS, "billing"): 202, _PAIR: 301}


def _grounded(table_id: int, domain: str, table: str, column: str, entity="customer") -> dict:
    return {
        "entity": entity,
        "table_id": table_id,
        "table_name": table,
        "domain_id": domain,
        "column_name": column,
        "role": "identifier",
        "owned": False,
    }


_CRM = _grounded(7, "crm", "customers", "email")
_BILLING = _grounded(9, "billing", "accounts", "contact")


def _related(sources: list[dict], ids: dict = _IDS, registered: list[dict] = []) -> list[dict]:  # noqa: B006
    rels = served.relationships(
        [{"name": e} for e in sorted({s["entity"] for s in sources})],
        sources,
        registered=registered,
        naming_rules=[],
        ids=ids,
        tables={
            s["table_id"]: {
                "table_name": s["table_name"],
                "alias": None,
                "schema_name": "public",
                "domain_id": s["domain_id"],
            }
            for s in sources
        },
    )
    # All but a table's own to its hub: relationships.relationship_id leaves its domain out, so two
    # domains' same-named tables share one. The UI matches that id (relationshipQueries.ts).
    ids_ = [r["id"] for r in rels if not r["id"].startswith("entity:")]
    assert len(set(ids_)) == len(ids_)
    fields = [(r["source_table_id"], r["graphql_field"]) for r in rels]
    assert len(set(fields)) == len(fields), sorted(fields)
    return rels


def _ends(rel: dict) -> tuple[int, int]:
    return rel["source_table_id"], rel["target_table_id"]


def _between(rels: list[dict]) -> dict[tuple[int, int], dict]:
    """The relationships between grounded tables, by their ends."""
    return {
        (r["source_table_id"], r["target_table_id"]): r
        for r in rels
        if r["id"].startswith("entity-cross:")
    }


def test_two_domains_grounding_customer_relate_their_tables_both_ways():
    rels = _between(_related([_CRM, _BILLING]))
    assert set(rels) == {(7, 9), (9, 7)}
    to_accounts, to_customers = rels[(7, 9)], rels[(9, 7)]
    # One junction, read from either side: billing is the pair's first domain, crm its second.
    assert [
        (
            r["source_column"],
            r["via_source_column"],
            r["via_target_column"],
            r["target_column"],
            r["via_table_id"],
            r["via_type_column"],
            r["via_type_value"],
        )
        for r in (to_accounts, to_customers)
    ] == [
        (
            "email",
            "second_value",
            "first_value",
            "contact",
            301,
            "pair",
            "customer:accounts.contact:customers.email",
        ),
        (
            "contact",
            "first_value",
            "second_value",
            "email",
            301,
            "pair",
            "customer:accounts.contact:customers.email",
        ),
    ]
    # Named for the entity and the target table.
    assert [(r["graphql_field"], r["cypher_type"]) for r in (to_accounts, to_customers)] == [
        ("customerAccounts", "CUSTOMER_HAS_ACCOUNT"),
        ("customerCustomers", "CUSTOMER_HAS_CUSTOMER"),
    ]
    assert {(r["cardinality"], r["generated"]) for r in rels.values()} == {("one-to-many", True)}


def test_the_catalog_describes_no_table_of_a_domain_its_reader_cannot_read():
    """REQ-1132 describes a table's neighbours to its reader; these relationships describe none."""

    def table(table_id: int, domain: str) -> dict:
        return {
            "id": table_id,
            "domain_id": domain,
            "columns": [{"column_name": "c", "visible_to": ["crm_only", "both"]}],
        }

    crossing = [r for r in _related([_CRM, _BILLING]) if 101 not in _ends(r)]
    assert len(crossing) == 3  # the two tables' both ways, and the two link tables'
    tables = [table(7, "crm"), table(201, "crm"), table(9, "billing"), table(202, "billing")]
    one = {"id": "crm_only", "domain_access": ["crm"]}
    assert compute_meta_row_scope(one, tables, crossing) == {7, 201}
    two = {"id": "both", "domain_access": ["crm", "billing"]}
    assert compute_meta_row_scope(two, tables, crossing) == {7, 201, 9, 202}


def test_the_two_link_tables_are_related_on_the_hub_key_the_key_map_joins_them_by():
    [links] = [r for r in _related([_CRM, _BILLING]) if r["source_table_id"] in (201, 202)]
    assert (
        links["source_table_id"],
        links["source_column"],
        links["target_table_id"],
        links["target_column"],
        links["via_table_id"],
    ) == (202, "hub_key", 201, "hub_key", None)


def test_tables_of_one_domain_are_not_related_to_each_other():
    assert _between(_related([_CRM, _grounded(8, "crm", "leads", "email")])) == {}


def test_a_table_name_two_domains_share_is_told_apart_by_its_domain():
    sales = _grounded(11, "sales", "accounts", "contact")
    ids = {
        **_IDS,
        (LINKS, "sales"): 203,
        (PAIRS, served.pair_alias("crm", "sales")): 302,
        (PAIRS, served.pair_alias("billing", "sales")): 303,
    }
    rels = _between(_related([_CRM, _BILLING, sales], ids))
    assert set(rels) == {(7, 9), (9, 7), (7, 11), (11, 7), (9, 11), (11, 9)}
    assert rels[(7, 9)]["graphql_field"] == "customerBillingAccounts"
    assert rels[(7, 11)]["graphql_field"] == "customerSalesAccounts"


def test_two_entities_grounded_in_two_tables_relate_them_once_each():
    vendor = [
        _grounded(7, "crm", "customers", "supplier", "vendor"),
        _grounded(9, "billing", "accounts", "supplier", "vendor"),
    ]
    rels = [
        r
        for r in _related([_CRM, _BILLING, *vendor], {**_IDS, (HUB, "vendor"): 102})
        if r["id"].startswith("entity-cross:") and r["source_table_id"] == 7
    ]
    assert {(r["graphql_field"], r["via_type_value"]) for r in rels} == {
        ("customerAccounts", "customer:accounts.contact:customers.email"),
        ("vendorAccounts", "vendor:accounts.supplier:customers.supplier"),
    }


def test_two_tables_a_registered_relationship_joins_on_the_same_columns_are_given_none():
    by_hand = {
        "source_table_id": 9,
        "source_column": "contact",
        "target_table_id": 7,
        "target_column": "email",
    }
    assert _between(_related([_CRM, _BILLING], registered=[by_hand])) == {}


def test_the_key_map_links_the_values_of_one_record_and_no_candidate():
    db = duckdb.connect()
    for domain in ("billing", "crm"):
        db.execute(f"CREATE SCHEMA {domain}")
        db.execute(
            f"CREATE TABLE {domain}.{domain}_entity_links "
            "(entity TEXT, hub_key TEXT, source_ref TEXT, raw_value TEXT, rung TEXT)"
        )
    db.execute(
        "INSERT INTO billing.billing_entity_links VALUES "
        "('customer', 'h1', 'accounts.contact', 'bob@x.com', 'identifier'), "
        # Two accounts of one contact are one row; a scored candidate is no match.
        "('customer', 'h1', 'accounts.contact', 'bob@x.com', 'identifier'), "
        "('customer', 'h2', 'accounts.contact', 'bob@x.com', 'probabilistic'), "
        "('customer', 'h3', 'accounts.contact', 'eve@x.com', 'unresolved')"
    )
    db.execute(
        "INSERT INTO crm.crm_entity_links VALUES "
        "('customer', 'h1', 'customers.email', 'Bob@X.com', 'identifier'), "
        "('customer', 'h2', 'customers.email', 'ann@x.com', 'identifier')"
    )
    sql = views.pair_definition("billing", "crm").sql(dialect="duckdb")
    assert db.execute(sql).fetchall() == [
        ("customer:accounts.contact:customers.email", "h1", "bob@x.com", "Bob@X.com")
    ]
    assert sqlglot.parse_one(sql).named_selects == [c for c, _ in served.PAIR_COLUMNS]


# -- as registered -----------------------------------------------------------------------------


async def _pair_row(conn) -> dict | None:
    rows = [r for r in await fetch_tables(conn) if r["alias"] == _PAIR[1]]
    return rows[0] if rows else None


async def _role(conn, name: str, *domains: str) -> None:
    await conn.execute_core(
        insert(roles).values(
            id=name,
            description="reads",
            capabilities=["query_development"],
            domain_access=list(domains),
        )
    )


def _readers(row: dict) -> set[str]:
    [readers] = {frozenset(c["visible_to"]) for c in row["columns"]}
    return set(readers)


@pytest.mark.asyncio
async def test_the_key_map_is_served_to_the_readers_of_both_domains_only(control_plane):
    async with _conn(control_plane) as conn:
        await _billing_grounding(conn, await _party(conn))
        await _role(conn, "crm_only", "crm")
        await _role(conn, "billing_only", "billing")
        await _role(conn, "both", "crm", "billing")
        await _role(conn, "entities_only", "entities")
        assert await views.sync(conn) is True
        row = await _pair_row(conn)
        assert row is not None
        assert row["domain_id"] == "billing"
        view = served.view_of(row)
        assert view is not None and (view.kind, view.key, view.stored) == (*_PAIR, False)
        assert {c["scope"] for c in row["columns"]} == {"public"}
        readers = _readers(row)
        assert "both" in readers
        assert readers & {"crm_only", "billing_only", "entities_only"} == set()
        # Held together, the two roles read both.
        assert "billing_only+crm_only" in readers
        assert await views.sync(conn) is False

        # A steward takes the role off crm's links: it is served the key map no longer.
        links = served.served_ids(await fetch_tables(conn))[(LINKS, "crm")]
        held = (
            await conn.execute_core(
                select(table_columns.c.id, table_columns.c.visible_to).where(
                    table_columns.c.table_id == links, table_columns.c.column_name == "raw_value"
                )
            )
        ).one()
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.id == held.id)
            .values(visible_to=[r for r in held.visible_to if r != "both"])
        )
        assert await views.sync(conn) is True
        row = await _pair_row(conn)
        assert row is not None and "both" not in _readers(row)


def _served(readers: list[str]) -> list[dict]:
    """The two link tables and their key map, as a build holds them."""

    def row(table_id: int, view: served.ServedTable) -> dict:
        return {
            "id": table_id,
            "source_id": DERIVED_SOURCE_ID,
            "schema_name": VIEW_SCHEMA,
            "table_name": view.table_name,
            "alias": view.alias,
            "domain_id": view.domain_id,
            "columns": [{"column_name": "c", "visible_to": list(readers)}],
        }

    return [
        row(201, served.link_table("crm")),
        row(202, served.link_table("billing")),
        row(301, served.pair_table("billing", "crm")),
    ]


def _masked(*readers: tuple[int, str]) -> dict:
    rule = MaskingRule(mask_type=MaskType.constant, value="*masked*")
    return {key: {"raw_value": (rule, "varchar")} for key in readers}


def _left(tables: list[dict]) -> dict[int, list[str]]:
    return {t["id"]: t["columns"][0]["visible_to"] for t in tables}


def test_a_reader_masked_the_values_it_joins_by_is_not_served_the_key_map():
    """Two masked values read alike: the map would relate records that are not one."""
    readers = ["both", "masked", "a+b", "a+masked"]
    tables = _served(readers)
    without_masked_pairs(tables, _masked((201, "masked")), {})
    # Its link tables are read as before.
    assert _left(tables) == {201: readers, 202: readers, 301: ["both", "a+b"]}


def test_a_set_of_roles_one_of_which_is_masked_is_not_served_the_key_map():
    tables = _served(["both", "open", "set of one masked", "set of none"])
    members = {"set of one masked": ("both", "masked"), "set of none": ("both", "open")}
    without_masked_pairs(tables, _masked((202, "masked")), members)
    assert _left(tables)[301] == ["both", "open", "set of none"]


def test_a_key_map_whose_link_table_is_withdrawn_has_no_reader():
    tables = [t for t in _served(["both"]) if t["id"] != 202]
    without_masked_pairs(tables, {}, {})
    assert _left(tables) == {201: ["both"], 301: []}


@pytest.mark.asyncio
async def test_removing_a_grounding_removes_its_relationships_and_the_key_map(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _party(conn)
        await _billing_grounding(conn, term_id)
        await views.sync(conn)

        async def between() -> set[tuple[str, str]]:
            tables = await fetch_tables(conn)
            named = {t["id"]: t["table_name"] for t in tables}
            rels, *_ = await _entity_tables.entity_relationships(conn, [], [], tables)
            return {(named[a], named[b]) for a, b in _between(rels)}

        assert await between() == {("party_customers", "acc"), ("acc", "party_customers")}
        acc = next(t["id"] for t in await fetch_tables(conn) if t["table_name"] == "acc")
        await conn.execute_core(
            delete(glossary_term_refs).where(glossary_term_refs.c.table_id == acc)
        )
        assert await views.sync(conn) is True
        assert await between() == set()
        assert await _pair_row(conn) is None
