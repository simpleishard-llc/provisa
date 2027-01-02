# Copyright (c) 2026 Kenneth Stott
# Canary: 7b9b0c4e-52f0-4a3c-9a55-0d6a4f1c2e87
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-20), CROSS-DOMAIN THROUGH OPTIONAL RELATIONSHIPS: a relationship
generated between two domains' tables (``hide_ends_meta``) does not exist for a role that is not
served both of its ends. Its names answer as names nobody made do, and no listing holds them."""

# Requirements: REQ-2281, REQ-2426, REQ-1443

from __future__ import annotations

import re

import duckdb
import pytest

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import GraphQLValidationError, parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_types import SchemaInput
from provisa.compiler.stage2 import GovernanceContext, build_governance_context
from provisa.gql.translator_types import CypherTranslateError
from provisa.security.rights import DEFAULT_TIER_META_TABLES, META_DOMAIN_ID
from tests.unit.test_far_end_served import (
    _DEPOTS,
    _JOIN,
    _PRODUCTS,
    _ROLE,
    _THROUGH_LINES,
    _TO_PRODUCT,
    _surfaces,
)

pytestmark = pytest.mark.unit

#: orders (sales) to products (catalog), as an entity generates it.
_GENERATED = {**_TO_PRODUCT, "graphql_field": "product", "hide_ends_meta": True}


def _said(statement: str, *, relationships: tuple[dict, ...]) -> str:
    with pytest.raises(CypherTranslateError) as refused:
        _surfaces(relationships=relationships).cypher(statement)
    return f"{type(refused.value).__name__}: {refused.value}"


@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (o:Orders)-[:IS_PRODUCT]->(p) RETURN o.id",
        "MATCH (o)-[:IS_PRODUCT]-(p) RETURN o.id",
        "MATCH (o:Orders) OPTIONAL MATCH (o)-[:IS_PRODUCT]->(p) RETURN o.id",
        "MATCH (p:Products) RETURN p",
        "MATCH (p:Catalog:Products) RETURN p",
        "MATCH (o:Orders)-[]->(p:Products) RETURN o.id",
    ],
)
def test_cypher_answers_a_reader_of_one_end_as_if_nobody_made_the_relationship(statement):
    made = _said(statement, relationships=(_GENERATED,))
    assert made == _said(statement, relationships=())
    # And as it answers a name nobody made, but for the name, and for the order it offers the
    # role's own labels in: the nearest to the name written first.
    guess = statement.replace("IS_PRODUCT", "IS_NOSUCH").replace("Products", "Nosuch")
    named = made.replace("IS_PRODUCT", "IS_NOSUCH").replace("Products", "Nosuch")
    guessed = _said(guess, relationships=(_GENERATED,))
    assert sorted(re.findall(r"\w+", named)) == sorted(re.findall(r"\w+", guessed))


def test_cypher_answers_the_reader_of_the_other_end_the_same():
    """The unserved end is the source: the relationship runs both ways."""
    back = {
        **_GENERATED,
        "source_table_id": _GENERATED["target_table_id"],
        "source_column": "id",
        "target_table_id": _GENERATED["source_table_id"],
        "target_column": "product_id",
        "computed_cypher_alias": "HAS_ORDER",
    }
    statement = "MATCH (p)-[:HAS_ORDER]->(o:Orders) RETURN o.id"
    assert _said(statement, relationships=(back,)) == _said(statement, relationships=())


def test_sql_answers_a_join_along_it_as_one_along_none():
    made, none = _surfaces(relationships=(_GENERATED,)), _surfaces(relationships=())
    assert made.sql(_JOIN) == none.sql(_JOIN)


def _graphql(statement: str, *relationships: dict) -> str:
    surfaces = _surfaces(relationships=relationships)
    with pytest.raises(GraphQLValidationError) as refused:
        parse_query(surfaces.schema, statement, ctx=surfaces.ctx)
    return "; ".join(e.message for e in refused.value.errors)


@pytest.mark.parametrize(
    "statement",
    [
        "{ orders { id product { name } } }",
        "{ orders { product { name } } }",
        '{ orders(where: {product: {name: {_eq: "x"}}}) { id } }',
    ],
)
def test_graphql_answers_a_reader_of_one_end_as_if_nobody_made_the_relationship(statement):
    assert _graphql(statement, _GENERATED) == _graphql(statement)


def test_a_reader_of_both_ends_follows_it():
    both = _surfaces("public", (_ROLE,), relationships=(_GENERATED,))
    assert both.cypher("MATCH (o:Orders)-[:IS_PRODUCT]->(p) RETURN o.id") == []
    parse_query(both.schema, "{ orders { id product { name } } }", ctx=both.ctx)


def test_a_reader_of_both_ends_and_not_the_junction_has_it_left_out():
    """A reader masked the values it joins by is served no key map (without_masked_pairs), and is
    served both ends: the relationship is left out for it, as any other is (REQ-2426)."""
    unread = {"via_table_id": _DEPOTS, "via_source_column": "id", "via_target_column": "id"}
    through = {**_THROUGH_LINES, **unread, "hide_ends_meta": True, "graphql_alias": "product"}
    served = _surfaces("public", (_ROLE,), relationships=(through,))
    assert served.ctx.left_out_fields == {("Orders", "product"): (through["id"], _PRODUCTS)}


# --- the catalog's listings -----------------------------------------------------------------------

_CUSTOMERS, _ACCOUNTS, _CRM_LINKS, _BILLING_LINKS, _KEY_MAP, _HUB = 7, 9, 201, 202, 301, 101
_NAMES, _TAGS, _TAG_ROWS = 50, 51, 52
_CRM, _BILLING, _BOTH, _CRM_HUB = "crm_alone", "billing_reader", "both_reader", "crm_entities"
_DOMAINS = {
    _CRM: ["crm"],
    _BILLING: ["billing"],
    _BOTH: ["crm", "billing"],
    _CRM_HUB: ["crm", "entities"],
}


def _table(table_id: int, domain: str, name: str, columns: tuple[str, ...], readers, scope) -> dict:
    return {
        "id": table_id,
        "domain_id": domain,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": name,
        "columns": [
            {
                "column_name": c,
                "visible_to": list(readers),
                "scope": scope,
                "native_filter_type": None,
                "data_type": "varchar",
                "is_primary_key": c == "id",
            }
            for c in columns
        ],
        "write_ops": [],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


_NAME_COLUMNS = ("id", "object_kind", "table_id", "physical_name", "name")
_TAG_COLUMNS = ("tag_id", "table_id", "table_name")
#: Those its rows are read by (stage2.tag_row_predicate), and the object each is about.
_TAG_ROW_COLUMNS = (
    *("object_kind", "object_key", "object_id", "domain_id"),
    *("read_all_domains", "read_any_domains", "read_term_domains", "read_roles"),
)


def _model() -> list[dict]:
    every = tuple(_DOMAINS)
    return [
        _table(_CUSTOMERS, "crm", "customers", ("id",), every, "domain"),
        _table(_ACCOUNTS, "billing", "accounts", ("id",), every, "domain"),
        _table(_CRM_LINKS, "crm", "crm_links", ("id",), every, "domain"),
        _table(_BILLING_LINKS, "billing", "billing_links", ("id",), every, "domain"),
        {
            **_table(_KEY_MAP, "billing", "key_map", ("id",), (_BOTH,), "public"),
            "generated_kind": "entity_pairs",
        },
        _table(_HUB, "entities", "party", ("id",), every, "domain"),
        _table(_NAMES, META_DOMAIN_ID, "model_names_meta", _NAME_COLUMNS, every, "public"),
        _table(_TAGS, META_DOMAIN_ID, "derived_tags", _TAG_COLUMNS, every, "public"),
        _table(_TAG_ROWS, META_DOMAIN_ID, "tag_instances", _TAG_ROW_COLUMNS, every, "public"),
    ]


def _between(rel_id: str, source: int, target: int, field: str, *, hidden: bool = True) -> dict:
    return {
        "id": rel_id,
        "source_table_id": source,
        "target_table_id": target,
        "source_column": "id",
        "target_column": "id",
        "cardinality": "one-to-many",
        "alias": rel_id.upper(),
        "graphql_alias": field,
        "graphql_field": field,
        "computed_cypher_alias": None,
        "hide_target_meta": False,
        "hide_ends_meta": hidden,
        "generated": True,
    }


_RELATIONSHIPS = [
    _between("party_has_account", _CUSTOMERS, _ACCOUNTS, "partyAccounts"),
    _between("party_has_customer", _ACCOUNTS, _CUSTOMERS, "partyCustomers"),
    _between("same_entity_as", _BILLING_LINKS, _CRM_LINKS, "crmLinks"),
    # The hub's own, which no user made: they describe neither end (REQ-1132).
    _between("has_account", _HUB, _ACCOUNTS, "accounts", hidden=False),
    _between("is_party", _CUSTOMERS, _HUB, "party", hidden=False),
]


def _governance(role_id: str, relationships: list[dict]) -> GovernanceContext:
    """What ``role_id`` reads the meta tables under."""
    tables = _model()
    role = {
        "id": role_id,
        "description": "",
        "domain_access": _DOMAINS[role_id],
        "capabilities": ["usage", "query_development", "catalog_read"],
        "acting_chain": [role_id],
    }
    ctx = build_context(
        SchemaInput(
            tables=tables,
            relationships=relationships,
            column_types={
                t["id"]: [ColumnMetadata(c["column_name"], "varchar", True) for c in t["columns"]]
                for t in tables
            },
            naming_rules=[],
            role=role,
            domains=[{"id": d} for d in ("crm", "billing", "entities", META_DOMAIN_ID)],
        )
    )
    return build_governance_context(
        role_id,
        RLSContext(rules={}, domain_rules={}, action_rules={}),
        {},
        ctx,
        tables,
        role,
        relationships=relationships,
    )


def _rule(role_id: str, table_id: int) -> str:
    """The row rule ``role_id`` reads meta table ``table_id`` by, as SQL."""
    return _governance(role_id, _RELATIONSHIPS).rls_rules[table_id].sql(dialect="duckdb")


def _names_read(role_id: str) -> set[str]:
    """The relationship names ``role_id`` reads in ``meta.model_names``."""
    rows = [
        (r["source_table_id"], r["graphql_field"], name)
        for r in _RELATIONSHIPS
        for name in (r["graphql_field"], r["alias"])
    ]
    with duckdb.connect() as conn:
        conn.execute(
            "CREATE TABLE n (object_kind TEXT, table_id BIGINT, physical_name TEXT, name TEXT)"
        )
        conn.executemany("INSERT INTO n VALUES ('relationship', ?, ?, ?)", rows)
        # A column of the same table and physical name is no relationship.
        conn.execute("INSERT INTO n VALUES ('column', 7, 'partyAccounts', 'a column')")
        found = conn.execute(f"SELECT name FROM n WHERE {_rule(role_id, _NAMES)}").fetchall()
    return {name for (name,) in found}


def test_the_names_table_lists_a_reader_of_one_end_none_of_its_names():
    """Nor any of the hub's, a table neither role reads."""
    assert _names_read(_CRM) == {"a column"}
    assert _names_read(_BILLING) == set()


def test_a_reader_of_the_hub_is_told_no_name_of_a_source_it_does_not_read():
    assert _names_read(_CRM_HUB) == {"party", "IS_PARTY", "a column"}


def test_the_names_table_lists_a_reader_of_both_ends_every_one():
    assert _names_read(_BOTH) == {
        *("partyAccounts", "PARTY_HAS_ACCOUNT", "partyCustomers", "PARTY_HAS_CUSTOMER"),
        *("crmLinks", "SAME_ENTITY_AS", "a column"),
    }


_META = {_NAMES, _TAGS, _TAG_ROWS}


@pytest.mark.parametrize(
    ("role_id", "described"),
    [
        (_CRM, {_CUSTOMERS, _CRM_LINKS}),
        (_BILLING, {_ACCOUNTS, _BILLING_LINKS}),
        (_BOTH, {_CUSTOMERS, _ACCOUNTS, _CRM_LINKS, _BILLING_LINKS, _KEY_MAP}),
        (_CRM_HUB, {_CUSTOMERS, _CRM_LINKS, _HUB}),
    ],
)
def test_the_catalog_describes_no_table_through_the_hub(role_id, described):
    """The scope meta's rows and the SQL catalog's (pg_catalog, information_schema) are read by."""
    scope = _governance(role_id, _RELATIONSHIPS).meta_scope
    assert scope is not None
    assert {int(i) for i in scope.strip("{}").split(",")} - _META == described


def test_a_relationship_a_user_made_describes_its_neighbour_and_nothing_past_it():
    """REQ-1132: one hop. The neighbour's own relationship to a third table names that table."""
    made = [
        {**_between("has_account", _CUSTOMERS, _ACCOUNTS, "accounts", hidden=False)},
        {**_between("has_links", _ACCOUNTS, _BILLING_LINKS, "billingLinks", hidden=False)},
    ]
    for rel in made:
        del rel["generated"]
    gov = _governance(_CRM, made)
    assert gov.meta_scope is not None
    assert {int(i) for i in gov.meta_scope.strip("{}").split(",")} - _META == {
        *(_CUSTOMERS, _CRM_LINKS, _ACCOUNTS)
    }
    rule = gov.rls_rules[_NAMES].sql(dialect="duckdb")
    with duckdb.connect() as conn:
        conn.execute("CREATE TABLE n (object_kind TEXT, table_id BIGINT, physical_name TEXT)")
        conn.execute(
            "INSERT INTO n VALUES ('relationship', 7, 'accounts'), "
            "('relationship', 9, 'billingLinks'), ('column', 9, 'billingLinks')"
        )
        found = conn.execute(f"SELECT object_kind, physical_name FROM n WHERE {rule}").fetchall()
    assert set(found) == {("relationship", "accounts"), ("column", "billingLinks")}


@pytest.mark.parametrize(
    ("role_id", "read"),
    [
        (_CRM, {_CRM_LINKS}),
        (_BILLING, {_BILLING_LINKS}),
        (_CRM_HUB, {_CRM_LINKS}),
        (_BOTH, {_CRM_LINKS, _BILLING_LINKS, _KEY_MAP}),
    ],
)
def test_derived_tags_names_only_the_tables_the_role_reads(role_id, read):
    with duckdb.connect() as conn:
        conn.execute("CREATE TABLE d (table_id BIGINT)")
        conn.executemany(
            "INSERT INTO d VALUES (?)", [(_CRM_LINKS,), (_BILLING_LINKS,), (_KEY_MAP,)]
        )
        found = conn.execute(f"SELECT table_id FROM d WHERE {_rule(role_id, _TAGS)}").fetchall()
    assert {table_id for (table_id,) in found} == read


def test_derived_tags_is_read_with_catalog_read_as_before():
    assert "derived_tags" not in DEFAULT_TIER_META_TABLES


@pytest.mark.parametrize(
    ("role_id", "read"),
    [
        (_CRM, set()),
        (_BILLING, {"table:202", "domain:billing"}),
        (_BOTH, {"table:202", "table:301", "column:301:id", "domain:billing"}),
    ],
)
def test_the_tags_of_a_key_map_are_told_to_its_readers_alone(role_id, read):
    """The key map is a table of billing named by both domains: reaching billing tells nothing of
    crm. Every other table of billing is told as before."""
    with duckdb.connect() as conn:
        conn.execute(f"CREATE TABLE t ({', '.join(f'{c} TEXT' for c in _TAG_ROW_COLUMNS)})")
        conn.executemany(
            "INSERT INTO t (object_kind, object_key, read_all_domains, read_any_domains) "
            "VALUES (?, ?, '|billing|', '|')",
            [(k.split(":")[0], k) for k in ("table:202", "table:301", "column:301:id")]
            + [("domain", "domain:billing")],
        )
        found = conn.execute(f"SELECT object_key FROM t WHERE {_rule(role_id, _TAG_ROWS)}")
        assert {key for (key,) in found.fetchall()} == read
