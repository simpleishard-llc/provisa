# Copyright (c) 2026 Kenneth Stott
# Canary: e9b0c8cf-33db-4ecb-9c13-6fb94e850009
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 HUB AND LINKS, served: each entity's hub is a table of the Entities domain and each
source domain's link table a table of that domain, read from the materialize store; the
relationships the tags generate join each tagged table to the hub through its domain's links."""

# Requirements: REQ-2281

from __future__ import annotations

from provisa.compiler.ontology_classes import class_table_id, is_class_table_id
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import (
    EDGE_TABLE,
    ENTITY_SCHEMA,
    LINK_TABLE,
    build_rows,
    edge_table,
    hub_table,
    is_entity_table_id,
    link_table,
    values_table,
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


def _all_built(_table) -> bool:
    return True


def test_the_hub_is_a_table_of_the_entities_domain_keyed_by_hub_key():
    hub = hub_table("party", 3)
    assert (hub.domain_id, hub.schema_name, hub.table_name) == ("entities", ENTITY_SCHEMA, "party")
    row = hub.row(["analyst", "steward"])
    assert row["source_id"] == DERIVED_SOURCE_ID
    assert row["view_sql"] is None
    cols = {c["column_name"]: c for c in row["columns"]}
    assert cols["hub_key"]["is_primary_key"] is True
    assert cols["hub_key"]["data_type"] == "varchar"
    assert cols["first_seen"]["data_type"] == "timestamp"
    assert set(cols) >= {
        "display_name",
        "display_source",
        "display_reason",
        "norm_name",
        "last_seen",
        "retired",
        "excluded",
    }
    # Granted to every role: who reads it is who reaches its domain (rights.column_served).
    assert all(c["visible_to"] == ["analyst", "steward"] for c in row["columns"])
    assert all(c["scope"] == "domain" for c in row["columns"])


def test_each_domains_link_table_is_its_own_domains_table():
    crm = link_table("crm")
    assert (crm.domain_id, crm.schema_name, crm.table_name) == ("crm", "crm", LINK_TABLE)
    cols = {c["column_name"]: c["data_type"] for c in crm.row([])["columns"]}
    assert cols["score"] == "double"
    assert cols["match"] == "varchar"
    assert cols["role"] == "varchar"
    # REQ-2281 (amended 2026-12-04): the rung that resolved each link and its key space.
    assert cols["rung"] == "varchar"
    assert cols["rung_key_space"] == "varchar"
    assert link_table("billing").id != crm.id


def test_each_domains_link_and_edge_tables_are_served_under_its_domains_name():
    # Two domains' link and edge tables never share a GraphQL name (REQ-2281).
    assert link_table("crm").row([])["alias"] == "crm_entity_links"
    assert link_table("catalog").row([])["alias"] == "catalog_entity_links"
    assert edge_table("crm").row([])["alias"] == "crm_entity_edges"
    assert edge_table("gleif").row([])["alias"] == "gleif_entity_edges"
    # The stored name stays the one the refresh writes.
    assert link_table("crm").table_name == LINK_TABLE
    assert edge_table("crm").table_name == EDGE_TABLE
    # A hub is served under its entity's name.
    assert hub_table("party", 3).row([])["alias"] is None


def test_entity_table_ids_are_negative_stable_and_never_a_class_tables():
    hub = hub_table("party", 3)
    values = values_table("party", 3)
    assert hub.id == hub_table("party", 3).id < 0
    assert values.id == values_table("party", 3).id < 0
    assert len({hub.id, values.id, link_table("crm").id}) == 3
    assert link_table("crm").id == link_table("crm").id < 0
    for t in (hub, values, link_table("crm")):
        assert is_entity_table_id(t.id)
        assert not is_class_table_id(t.id)
    assert is_class_table_id(class_table_id(3))
    assert not is_entity_table_id(class_table_id(3))
    assert not is_entity_table_id(7)


def test_a_build_serves_each_built_hub_and_link_table_and_their_relationships():
    tables, rels = build_rows(
        ENTITIES, DECLARED, registered=[], naming_rules=[], role_ids=[], built=_all_built
    )
    by_name = {(t["domain_id"], t["table_name"]): t for t in tables}
    assert set(by_name) == {
        ("entities", "party"),
        ("entities", "party__values"),
        ("crm", LINK_TABLE),
        ("billing", LINK_TABLE),
    }
    hub_id = by_name[("entities", "party")]["id"]
    values_id = by_name[("entities", "party__values")]["id"]
    assert {(r["source_table_id"], r["target_table_id"], r["via_table_id"]) for r in rels} == {
        (values_id, hub_id, None),
        (7, hub_id, by_name[("crm", LINK_TABLE)]["id"]),
        (9, hub_id, by_name[("billing", LINK_TABLE)]["id"]),
    }
    assert all(r["generated"] for r in rels)


def test_the_values_table_relates_to_its_hub_on_hub_key():
    # A reader of both joins party__values.hub_key = party.hub_key as an approved relationship
    # (resolve_entity's governed read joins them as the caller).
    _, rels = build_rows(
        ENTITIES, DECLARED, registered=[], naming_rules=[], role_ids=[], built=_all_built
    )
    hub, values = hub_table("party", 3), values_table("party", 3)
    (rel,) = [r for r in rels if r["source_table_id"] == values.id]
    assert (rel["source_column"], rel["target_table_id"], rel["target_column"]) == (
        "hub_key",
        hub.id,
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
    _, rels = build_rows(
        ENTITIES, DECLARED, registered=[], naming_rules=[], role_ids=[], built=_all_built
    )
    by_source = {r["source_table_id"]: r for r in rels}
    values = by_source[values_table("party", 3).id]
    assert (values["alias"], values["cypher_type"]) == ("VALUE_OF", "VALUE_OF")
    assert {by_source[t]["cypher_type"] for t in (7, 9)} == {"IS_PARTY"}


def test_a_values_table_not_built_yet_relates_nothing():
    def values_unbuilt(table) -> bool:
        return table.table_name != "party__values"

    _, rels = build_rows(
        ENTITIES, DECLARED, registered=[], naming_rules=[], role_ids=[], built=values_unbuilt
    )
    assert values_table("party", 3).id not in {r["source_table_id"] for r in rels}


def test_an_entity_not_built_yet_serves_nothing():
    def hub_only_unbuilt(table) -> bool:
        return table.table_name != "party"

    tables, rels = build_rows(
        ENTITIES, DECLARED, registered=[], naming_rules=[], role_ids=[], built=hub_only_unbuilt
    )
    assert "party" not in [t["table_name"] for t in tables if t["domain_id"] == "entities"]
    assert rels == []


def test_a_domain_whose_links_are_not_built_generates_no_relationship():
    def billing_unbuilt(table) -> bool:
        return table.domain_id != "billing"

    tables, rels = build_rows(
        ENTITIES, DECLARED, registered=[], naming_rules=[], role_ids=[], built=billing_unbuilt
    )
    assert ("billing", LINK_TABLE) not in {(t["domain_id"], t["table_name"]) for t in tables}
    assert {r["source_table_id"] for r in rels} == {values_table("party", 3).id, 7}


def test_a_link_table_is_served_once_for_every_entity_its_domain_feeds():
    declared = [*DECLARED, {**DECLARED[0], "entity": "contact", "table_id": 8}]
    entities = [*ENTITIES, {"name": "contact", "term_id": 4}]
    tables, _ = build_rows(
        entities, declared, registered=[], naming_rules=[], role_ids=[], built=_all_built
    )
    links = [t for t in tables if t["table_name"] == LINK_TABLE]
    assert sorted(t["domain_id"] for t in links) == ["billing", "crm"]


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
    _, rels = build_rows(
        ENTITIES, declared, registered=[], naming_rules=[], role_ids=[], built=_all_built
    )
    assert sorted((r["source_table_id"], r["source_column"]) for r in rels) == [
        (values_table("party", 3).id, "hub_key"),
        (7, "email"),
        (9, "email"),
        (12, "ssn"),
        (13, "code"),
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
    tables, rels = build_rows(
        [{"name": "inquiry", "term_id": 5}],
        [keyed],
        registered=[],
        naming_rules=[],
        role_ids=[],
        built=_all_built,
    )
    links = {t["domain_id"]: t["id"] for t in tables if t["table_name"] == LINK_TABLE}
    [rel] = [r for r in rels if r["via_table_id"] is not None]
    assert (rel["source_table_id"], rel["source_column"], rel["target_table_id"]) == (
        21,
        "id",
        hub_table("inquiry", 5).id,
    )
    assert (rel["via_table_id"], rel["via_type_value"]) == (links["petstore"], "inquiries.id")
    assert (rel["cypher_type"], rel["generated"]) == ("IS_INQUIRY", True)


def test_the_values_table_is_a_table_of_the_entities_domain():
    values = values_table("party", 3)
    assert (values.domain_id, values.table_name) == ("entities", "party__values")
    cols = {c["column_name"]: c["data_type"] for c in values.row([])["columns"]}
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
    """A served hub's, link table's and edge table's id is below -(2^40); the stored names table
    (model_names) keeps each table row's id, so its column is 64-bit, as a 32-bit one refused the
    build's write of a built link table and ended the build's after-answer pass."""
    from sqlalchemy import BigInteger

    from provisa.core.schema_org import model_names
    from provisa.entities.served import edge_table_id, hub_table_id, link_table_id

    assert isinstance(model_names.c.table_id.type, BigInteger)
    ids = [hub_table_id(1), link_table_id("catalog"), edge_table_id("catalog")]
    assert all(-(2**63) <= i < -(2**31) for i in ids), ids
