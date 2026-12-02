# Copyright (c) 2026 Kenneth Stott
# Canary: e9b0c8cf-33db-4ecb-9c13-6fb94e850009
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 HUB AND LINKS, served (amended 2026-12-01): each entity's hub and values table is a
registered view of the Entities domain and each source domain's link and edge table a registered
view of that domain, served under its model name; the relationships the groundings generate join
each grounded table to the hub through its domain's link view, by the ids the registered views
hold."""

# Requirements: REQ-2281

from __future__ import annotations

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import (
    HUB,
    LINKS,
    VALUES,
    VIEW_SCHEMA,
    edge_table,
    hub_table,
    link_table,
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


def test_the_hub_is_a_view_of_the_entities_domain_keyed_by_hub_key_served_as_its_entity():
    hub = hub_table("party")
    assert (hub.domain_id, hub.schema_name, hub.alias) == ("entities", VIEW_SCHEMA, "party")
    assert hub.primary == "hub_key"
    cols = dict(hub.columns)
    assert set(cols) >= {
        "hub_key",
        "display_name",
        "display_source",
        "display_reason",
        "norm_name",
        "first_seen",
        "last_seen",
        "retired",
        "excluded",
    }
    # Stored as a materialized view is: mv_<its registered name>, its build registered as
    # view-<its registered name>.
    assert hub.target_table == f"mv_{hub.table_name}"
    assert hub.mv_id == f"view-{hub.table_name}"


def test_each_domains_link_table_is_its_own_domains_view():
    crm = link_table("crm")
    assert (crm.domain_id, crm.schema_name) == ("crm", VIEW_SCHEMA)
    assert dict(crm.columns)["score"] == "DOUBLE PRECISION"
    assert link_table("billing").table_name != crm.table_name


def test_each_domains_link_and_edge_tables_are_served_under_its_domains_name():
    # Two domains' link and edge tables never share a GraphQL name (REQ-2281).
    assert link_table("crm").alias == "crm_entity_links"
    assert link_table("catalog").alias == "catalog_entity_links"
    assert edge_table("crm").alias == "crm_entity_edges"
    assert edge_table("gleif").alias == "gleif_entity_edges"
    assert values_table("party").alias == "party__values"


def test_stored_names_are_unique_per_entity_and_domain_even_when_their_slugs_meet():
    # "a-b" and "a_b" fold to the same letters; the digest keeps their views apart.
    assert link_table("a-b").table_name != link_table("a_b").table_name
    assert hub_table("Party").table_name != hub_table("party").table_name


def test_a_registered_row_is_read_back_as_its_view_and_no_other_table_is():
    for view in (hub_table("party"), values_table("party"), link_table("crm"), edge_table("crm")):
        assert view_of(_row(view, 1)) == view
    # A person's view under ``views`` of the same stored name is not an entity view.
    persons = {**_row(link_table("crm"), 1), "schema_name": "views"}
    assert view_of(persons) is None
    assert view_of({**_row(link_table("crm"), 1), "source_id": "pg"}) is None


def test_served_ids_are_the_registered_views_ids_by_kind_and_key():
    rows = [
        _row(hub_table("party"), 101),
        _row(values_table("party"), 102),
        _row(link_table("crm"), 201),
        {"id": 7, "source_id": "pg", "schema_name": "public", "table_name": "customers"},
    ]
    assert served_ids(rows) == {(HUB, "party"): 101, (VALUES, "party"): 102, (LINKS, "crm"): 201}


def test_a_build_relates_each_grounded_table_to_the_hub_through_its_domains_link_view():
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS)
    assert {(r["source_table_id"], r["target_table_id"], r["via_table_id"]) for r in rels} == {
        (102, 101, None),
        (7, 101, 201),
        (9, 101, 202),
    }
    assert all(r["generated"] for r in rels)


def test_the_values_table_relates_to_its_hub_on_hub_key():
    # A reader of both joins party__values.hub_key = party.hub_key as an approved relationship
    # (resolve_entity's governed read joins them as the caller).
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=IDS)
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
    assert rel["computed_cypher_alias"] == rel["cypher_type"]
    assert rel["generated"] is True


def test_a_values_view_not_registered_relates_nothing():
    ids = {k: v for k, v in IDS.items() if k != (VALUES, "party")}
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=ids)
    assert 102 not in {r["source_table_id"] for r in rels}


def test_an_entity_whose_hub_is_not_registered_relates_nothing():
    ids = {k: v for k, v in IDS.items() if k != (HUB, "party")}
    assert relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=ids) == []


def test_a_domain_whose_link_view_is_not_registered_generates_no_relationship():
    ids = {k: v for k, v in IDS.items() if k != (LINKS, "billing")}
    rels = relationships(ENTITIES, DECLARED, registered=[], naming_rules=[], ids=ids)
    assert {r["source_table_id"] for r in rels} == {102, 7}


def test_only_a_text_name_identifier_or_surrogate_grounding_relates_its_table_to_the_hub():
    # REQ-2281 (amended 2026-12-01): an attribute is carried, not matched; a surrogate of another
    # type than text locates its rows by row key and joins no text raw value.
    # One relationship per table (its most decisive grounded column), so each case is its own
    # table: 11 is grounded by an attribute only, 12 by a non-text surrogate only, 13 by a text
    # surrogate only.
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
        only(12, "id", "surrogate", data_type="integer"),
        only(13, "code", "surrogate", data_type="varchar"),
    ]
    rels = relationships(ENTITIES, declared, registered=[], naming_rules=[], ids=IDS)
    assert sorted((r["source_table_id"], r["source_column"]) for r in rels) == [
        (7, "email"),
        (9, "email"),
        (13, "code"),
        (102, "hub_key"),
    ]


def test_the_values_table_is_a_view_of_the_entities_domain():
    values = values_table("party")
    assert values.domain_id == "entities"
    assert [name for name, _ in values.columns] == [
        "hub_key",
        "role",
        "key_space",
        "value",
        "source_ref",
        "reference",
        "reason",
    ]
