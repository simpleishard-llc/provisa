# Copyright (c) 2026 Kenneth Stott
# Canary: e9b0c8cf-33db-4ecb-9c13-6fb94e850009
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 HUB AND LINKS, served (amended 2026-12-01): each entity's hub and values table is a
registered view of the Entities domain and each source domain's link and edge table a registered
view of that domain, served under its model name and stored as a materialized view is; the
relationships the groundings generate join each grounded table to the hub through its domain's
link view, by the ids the registered views hold."""

# Requirements: REQ-2281

from __future__ import annotations

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.view_builds import view_build_id
from provisa.entities.served import (
    EDGE_TABLE,
    EDGES,
    HUB,
    LINK_TABLE,
    LINKS,
    VALUES,
    VIEW_SCHEMA,
    edge_table,
    hub_table,
    junction_name,
    link_table,
    registered_type,
    relationships,
    served_ids,
    values_table,
    view_of,
)

DECLARED = [
    {
        "entity": "party",
        "table_id": 7,
        "table_name": "customers",
        "source_id": "pg",
        "schema_name": "public",
        "domain_id": "crm",
        "column_name": "email",
        "data_type": "varchar",
        "role": "identifier",
        "key_space": "email_address",
        "owned": False,
    },
    {
        "entity": "party",
        "table_id": 9,
        "table_name": "accounts",
        "source_id": "pg",
        "schema_name": "public",
        "domain_id": "billing",
        "column_name": "email",
        "data_type": "varchar",
        "role": "identifier",
        "key_space": "email_address",
        "owned": False,
    },
]
ENTITIES = [{"name": "party", "term_id": 3}]

#: The registered views' ids, as a schema build's tables hold them.
IDS = {
    (HUB, "party"): 101,
    (VALUES, "party"): 102,
    (LINKS, "crm"): 201,
    (LINKS, "billing"): 202,
}


def _row(view, table_id: int) -> dict:
    """``view`` as a registered table's row."""
    return {
        "id": table_id,
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": view.schema_name,
        "table_name": view.table_name,
        "alias": view.alias,
        "domain_id": view.domain_id,
    }


def test_the_hub_is_a_table_of_the_entities_domain_keyed_by_hub_key():
    hub = hub_table("party")
    assert (hub.domain_id, hub.schema_name, hub.alias) == ("entities", VIEW_SCHEMA, "party")
    assert hub.primary == "hub_key"
    cols = dict(hub.columns)
    assert registered_type(cols["hub_key"]) == "varchar"
    assert registered_type(cols["first_seen"]) == "timestamp"
    assert set(cols) >= {
        "display_name",
        "display_source",
        "display_reason",
        "norm_name",
        "last_seen",
        "retired",
        "excluded",
    }
    # Its build registered under its view's build id, as every registered view's is.
    assert hub.mv_id == view_build_id(VIEW_SCHEMA, hub.table_name)


def test_each_domains_link_table_is_its_own_domains_table():
    crm = link_table("crm")
    assert (crm.domain_id, crm.schema_name) == ("crm", VIEW_SCHEMA)
    cols = {name: registered_type(kind) for name, kind in crm.columns}
    assert cols["score"] == "double"
    assert cols["match"] == "varchar"
    assert cols["role"] == "varchar"
    # REQ-2281 (amended 2026-12-04): the rung that resolved each link and its key space.
    assert cols["rung"] == "varchar"
    assert cols["rung_key_space"] == "varchar"
    assert link_table("billing").table_name != crm.table_name


def test_each_domains_link_and_edge_tables_are_served_under_its_domains_name():
    # Two domains' link and edge tables never share a GraphQL name (REQ-2281).
    assert link_table("crm").alias == "crm_entity_links"
    assert link_table("catalog").alias == "catalog_entity_links"
    assert edge_table("crm").alias == "crm_entity_edges"
    assert edge_table("gleif").alias == "gleif_entity_edges"
    # The stored name is the registration's, unique in the environment.
    assert link_table("crm").table_name != LINK_TABLE
    assert link_table("crm").table_name != edge_table("crm").table_name
    # A hub is served under its entity's name.
    assert hub_table("party").alias == "party"
    assert values_table("party").alias == "party__values"


def test_entity_table_ids_are_negative_stable_and_never_a_class_tables():
    # REQ-2281 (amended 2026-12-01): an entity view's id is its registration's, read back from the
    # build's tables by its stored name; "a-b" and "a_b" fold to the same letters, and the digest
    # keeps their views apart.
    assert link_table("a-b").table_name != link_table("a_b").table_name
    assert hub_table("Party").table_name != hub_table("party").table_name
    for view in (hub_table("party"), values_table("party"), link_table("crm"), edge_table("crm")):
        assert view_of(_row(view, 1)) == view
    # A person's view under ``views`` of the same stored name is not an entity view.
    assert view_of({**_row(link_table("crm"), 1), "schema_name": "views"}) is None
    assert view_of({**_row(link_table("crm"), 1), "source_id": "pg"}) is None
    rows = [
        _row(hub_table("party"), 101),
        _row(values_table("party"), 102),
        _row(link_table("crm"), 201),
        _row(edge_table("crm"), 301),
        {"id": 7, "source_id": "pg", "schema_name": "public", "table_name": "customers"},
    ]
    assert served_ids(rows) == {
        (HUB, "party"): 101,
        (VALUES, "party"): 102,
        (LINKS, "crm"): 201,
        (EDGES, "crm"): 301,
    }


def test_a_build_serves_each_built_hub_and_link_table_and_their_relationships():
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS, tables={})
    assert {(r["source_table_id"], r["target_table_id"], r["via_table_id"]) for r in rels} == {
        (102, 101, None),
        (7, 101, 201),
        (9, 101, 202),
    }
    assert all(r["generated"] for r in rels)


def test_the_values_table_relates_to_its_hub_on_hub_key():
    # A reader of both joins party__values.hub_key = party.hub_key as an approved relationship
    # (resolve_entity's governed read joins them as the caller).
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS, tables={})
    (rel,) = [r for r in rels if r["source_table_id"] == 102]
    assert (rel["source_column"], rel["target_table_id"], rel["target_column"]) == (
        "hub_key",
        101,
        "hub_key",
    )
    assert rel["cardinality"] == "many-to-one"
    assert rel["via_table_id"] is None and rel["via_table_name"] is None
    assert rel["target_table_name"] == "party"
    assert rel["cypher_type"] and rel["graphql_field"]
    # The type is pinned (VALUE_OF), so no computed alias is stored, as for a steward's pin.
    assert rel["computed_cypher_alias"] is None
    assert rel["generated"] is True


def test_the_values_table_reaches_its_hub_under_value_of_not_the_sources_type():
    # REQ-2281: a values table's relationship is pinned VALUE_OF, so MATCH (x)-[:IS_PARTY]->(:Party)
    # walks only the source tables' rows, never the values table's.
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS, tables={})
    by_source = {r["source_table_id"]: r for r in rels}
    values = by_source[102]
    assert (values["alias"], values["cypher_type"]) == ("VALUE_OF", "VALUE_OF")
    assert {by_source[t]["cypher_type"] for t in (7, 9)} == {"IS_PARTY"}


def test_a_values_table_not_built_yet_relates_nothing():
    ids = {k: v for k, v in IDS.items() if k != (VALUES, "party")}
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=ids, tables={})
    assert 102 not in {r["source_table_id"] for r in rels}


def test_an_entity_not_built_yet_serves_nothing():
    ids = {k: v for k, v in IDS.items() if k != (HUB, "party")}
    assert (
        relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=ids, tables={}) == []
    )


def test_a_domain_whose_links_are_not_built_generates_no_relationship():
    ids = {k: v for k, v in IDS.items() if k != (LINKS, "billing")}
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=ids, tables={})
    assert {r["source_table_id"] for r in rels} == {102, 7}


def test_a_link_table_is_served_once_for_every_entity_its_domain_feeds():
    # One link view per domain, whichever entities it feeds: both entities' tables of crm reach
    # their hubs through the one registered view.
    declared = [*DECLARED, {**DECLARED[0], "entity": "contact", "table_id": 8}]
    entities = [*ENTITIES, {"name": "contact", "term_id": 4}]
    ids = {**IDS, (HUB, "contact"): 103}
    rels = relationships(entities, declared, registered=[], naming_rules=[], ids=ids, tables={})
    via = {(r["source_table_id"], r["via_table_id"]) for r in rels if r["via_table_id"]}
    assert via == {(7, 201), (8, 201), (9, 202)}
    assert link_table("crm") == link_table("crm")


def test_a_name_or_identifier_grounding_of_any_type_relates_its_table_to_the_hub():
    # REQ-2281 (amended 2026-12-01): an attribute is carried, not matched (amended 2026-12-02:
    # there is no surrogate role). A name or identifier of any data type relates its table: its
    # link rows hold the value as text, and the junction join casts the column to text where its
    # type is not (REQ-1586, sql_rewrite.join_equality). One relationship per table (its most
    # decisive grounded column), so each case is its own table: 11 is grounded by an attribute
    # only, 12 by a numeric identifier only, 13 by a text name only.
    def only(table_id, column, role, **kw):
        return {
            **DECLARED[0],
            "table_id": table_id,
            "table_name": f"t{table_id}",
            "column_name": column,
            "role": role,
            **kw,
        }

    declared = [
        *DECLARED,
        only(11, "tier", "attribute", key_space="tier"),
        only(12, "ssn", "identifier", key_space="us_ssn", data_type="integer"),
        only(13, "code", "name", data_type="varchar"),
    ]
    rels = relationships(ENTITIES, declared, registered=[], naming_rules=[], ids=IDS, tables={})
    assert sorted((r["source_table_id"], r["source_column"]) for r in rels) == [
        (7, "email"),
        (9, "email"),
        (12, "ssn"),
        (13, "code"),
        (102, "hub_key"),
    ]


def test_a_keyed_entitys_integer_key_relates_its_authoritative_table_to_the_hub():
    # REQ-2281 (amended 2026-12-03, cddda6318b): a keyed entity's authoritative key relates its
    # table to the hub through its domain's links whatever its type: its link rows hold the key
    # as text, one per authoritative row.
    keyed = {
        **DECLARED[0],
        "entity": "inquiry",
        "table_id": 21,
        "table_name": "inquiries",
        "domain_id": "petstore",
        "column_name": "id",
        "data_type": "bigint",
        "role": "key",
        "key_space": None,
    }
    ids = {(HUB, "inquiry"): 111, (VALUES, "inquiry"): 112, (LINKS, "petstore"): 211}
    rels = relationships(
        [{"name": "inquiry", "term_id": 5}],
        [keyed],
        registered=[],
        naming_rules=[],
        ids=ids,
        tables={},
    )
    [rel] = [r for r in rels if r["via_table_id"] is not None]
    assert (rel["source_table_id"], rel["source_column"], rel["target_table_id"]) == (
        21,
        "id",
        111,
    )
    assert (rel["via_table_id"], rel["via_type_value"]) == (211, "inquiries.id")
    assert (rel["cypher_type"], rel["generated"]) == ("IS_INQUIRY", True)


def test_the_values_table_is_a_table_of_the_entities_domain():
    values = values_table("party")
    assert (values.domain_id, values.alias) == ("entities", "party__values")
    cols = {name: registered_type(kind) for name, kind in values.columns}
    assert cols == {
        "hub_key": "varchar",
        "role": "varchar",
        "key_space": "varchar",
        "value": "varchar",
        "source_ref": "varchar",
        "reference": "boolean",
        "reason": "varchar",
    }


def test_stored_names_table_holds_every_served_table_id():
    """The stored names table (model_names) keeps each table row's id, an entity view's among them
    (REQ-2281, amended 2026-12-01: its registration's id), in a 64-bit column, as a 32-bit one
    refused the build's write of a built link table and ended the build's after-answer pass."""
    from sqlalchemy import BigInteger

    from provisa.core.schema_org import model_names

    assert isinstance(model_names.c.table_id.type, BigInteger)


#: The build's source tables, by id, as ``db_queries.fetch_tables`` rows hold them.
SOURCE_TABLES = {
    7: {"id": 7, "source_id": "pg", "schema_name": "public", "table_name": "customers"},
    9: {"id": 9, "source_id": "pg", "schema_name": "public", "table_name": "accounts"},
}


def _hub_to_sources(rels: list[dict]) -> dict[int, dict]:
    return {r["target_table_id"]: r for r in rels if r["source_table_id"] == 101}


def test_the_hub_reaches_each_grounded_source_table_through_its_domains_links():
    # REQ-2281 (amended 2026-12-20, THE HUB REACHES ITS SOURCES): beside each source table's
    # many-to-one to the hub, its reverse: a one-to-many from the hub to that table through the
    # same link table and the same source_ref, named for the table.
    rels = relationships(
        ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS, tables=SOURCE_TABLES
    )
    assert {(r["source_table_id"], r["target_table_id"], r["via_table_id"]) for r in rels} == {
        (102, 101, None),
        (7, 101, 201),
        (9, 101, 202),
        (101, 7, 201),
        (101, 9, 202),
    }
    reached = _hub_to_sources(rels)
    customers = reached[7]
    assert (customers["source_column"], customers["target_column"]) == ("hub_key", "email")
    # The junction's columns swap ends; its discriminator is the forward relationship's.
    assert (customers["via_source_column"], customers["via_target_column"]) == (
        "hub_key",
        "raw_value",
    )
    assert (customers["via_type_column"], customers["via_type_value"]) == (
        "source_ref",
        "customers.email",
    )
    assert customers["cardinality"] == "one-to-many"
    assert customers["generated"] is True
    assert customers["target_table_name"] == "customers"
    assert customers["via_table_name"] == LINK_TABLE
    # Named for the table it reaches, on GraphQL and Cypher, apart from the forward IS_PARTY.
    assert {t: (r["graphql_field"], r["cypher_type"]) for t, r in reached.items()} == {
        7: ("customers", "HAS_CUSTOMER"),
        9: ("accounts", "HAS_ACCOUNT"),
    }
    assert all(r["graphql_alias"] == r["graphql_field"] for r in reached.values())
    assert len({r["id"] for r in rels}) == len(rels)


def test_the_hubs_field_to_a_source_table_follows_its_alias():
    tables = {**SOURCE_TABLES, 7: {**SOURCE_TABLES[7], "alias": "clients"}}
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS, tables=tables)
    assert _hub_to_sources(rels)[7]["graphql_field"] == "clients"


def test_two_source_tables_of_one_name_are_two_fields_of_the_hub():
    # crm.customers and billing.customers: one field each, named for its domain and table.
    declared = [DECLARED[0], {**DECLARED[1], "table_name": "customers"}]
    tables = {**SOURCE_TABLES, 9: {**SOURCE_TABLES[9], "table_name": "customers"}}
    rels = relationships(ENTITIES, declared, registered=[], naming_rules=[], ids=IDS, tables=tables)
    reached = _hub_to_sources(rels)
    assert {t: r["graphql_field"] for t, r in reached.items()} == {
        7: "crmCustomers",
        9: "billingCustomers",
    }
    assert len({r["id"] for r in reached.values()}) == 2


def test_a_relationship_registered_by_hand_is_not_doubled_either_way():
    # A steward's relationship from the hub to customers on the grounded column suppresses both
    # the generated relationship and its reverse.
    registered = {
        "id": "r1",
        "source_table_id": 101,
        "source_column": "hub_key",
        "target_table_id": 7,
        "target_column": "email",
    }
    rels = relationships(
        ENTITIES, DECLARED, registered=[registered], naming_rules=[], ids=IDS, tables=SOURCE_TABLES
    )
    assert 7 not in {r["source_table_id"] for r in rels}
    assert set(_hub_to_sources(rels)) == {9}


def test_a_source_table_the_build_does_not_serve_is_reached_by_no_field():
    tables = {9: SOURCE_TABLES[9]}
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS, tables=tables)
    assert set(_hub_to_sources(rels)) == {9}


def test_a_junction_of_an_entity_view_is_known_by_its_kinds_name_never_its_stored_name():
    # REQ-1586, REQ-2281: graph-schema names a domain's link and edge views as entity_links and
    # entity_edges, the name the Entities page tells an entity edge by, for every domain.
    for domain in ("gleif", "crm"):
        edges, links = edge_table(domain), link_table(domain)
        assert junction_name(VIEW_SCHEMA, edges.table_name) == EDGE_TABLE == "entity_edges"
        assert junction_name(VIEW_SCHEMA, links.table_name) == LINK_TABLE == "entity_links"
        assert domain not in junction_name(VIEW_SCHEMA, edges.table_name)
    # A hub is no junction, and any other junction keeps its registered name.
    assert junction_name(VIEW_SCHEMA, hub_table("lei").table_name) == hub_table("lei").table_name
    assert junction_name("public", "entity_edges__mine") == "entity_edges__mine"
    assert junction_name("ontology", "_term_edges") == "_term_edges"
