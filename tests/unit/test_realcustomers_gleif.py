# Copyright (c) 2026 Kenneth Stott
# Canary: e2ba6e84-18c6-4f28-8b51-17f7d8e248d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The realcustomers demo's GLEIF reference data (REQ-2281, amended: reference data as registered
tables with tagged identifier columns, the hierarchy from two entity tags, and the resolution
ladder's global-identifier rung).

The extract (demo/named/realcustomers/gleif/) is whole: every parent it names is one of its
entities, and each child has one direct parent. Some CRM records carry an LEI GLEIF holds, the rest
none. The LEI columns ground the customer entity as one identifier key space; the parent's LEI is
not grounded on the parents' rows (it would make a child and its parent one customer), so the
hierarchical relationship from it to GLEIF's LEI, under the customer term's confirmed PART_OF edge
to itself, states CHILD_OF edges from each child customer to its parent."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

import csv
import re
from pathlib import Path

import yaml

from provisa.core.models import EntityBlockConfig, GlossaryTermConfig
from provisa.entities.edge_derivation import derive
from provisa.entities.graph import EdgeType

_DEMO = Path(__file__).resolve().parents[2] / "demo" / "named" / "realcustomers"
_LEI = re.compile(r"'([0-9A-Z]{20})'")


def _config() -> dict:
    return yaml.safe_load((_DEMO / "config.yaml").read_text())


def _csv(name: str) -> list[dict]:
    with (_DEMO / "gleif" / name).open(newline="") as f:
        return list(csv.DictReader(f))


def _customer() -> dict:
    [term] = [t for t in _config()["glossary_terms"] if t["name"] == "customer"]
    return term


def _crm_leis() -> list[str]:
    return _LEI.findall((_DEMO / "db" / "10-crm.sql").read_text())


def test_the_extract_is_whole():
    entities = {r["lei"] for r in _csv("gleif_entities.csv")}
    parents = _csv("gleif_parents.csv")
    assert len(entities) == len(_csv("gleif_entities.csv")) == 93
    assert len(parents) == 90
    assert {r["child_lei"] for r in parents} <= entities
    assert {r["parent_lei"] for r in parents} <= entities
    assert len({r["child_lei"] for r in parents}) == len(parents), "one direct parent each"
    assert {r["relationship_type"] for r in parents} == {"IS_DIRECTLY_CONSOLIDATED_BY"}


def test_every_entity_has_a_name_that_folds_to_something():
    # A name of no Latin letter or digit folds to the empty string (normalize.fold_name).
    for row in _csv("gleif_entities.csv"):
        assert re.search(r"[A-Za-z0-9]", row["legal_name"]), row


def test_some_crm_records_carry_an_lei_gleif_holds_and_the_rest_none():
    leis = _crm_leis()
    entities = {r["lei"] for r in _csv("gleif_entities.csv")}
    assert leis and set(leis) <= entities
    records = re.findall(r"^\s+\((\d+),", (_DEMO / "db" / "10-crm.sql").read_text(), re.M)
    assert len(leis) < len(records)


def test_the_lei_columns_ground_one_identifier_key_space():
    groundings = EntityBlockConfig.model_validate(_customer()["entity"]).groundings
    leis = {(g.table, g.column) for g in groundings if g.key_space == "lei"}
    assert leis == {
        ("customers", "lei"),
        ("gleif_entities", "lei"),
        ("gleif_parents", "child_lei"),
    }
    assert {g.role for g in groundings if g.key_space == "lei"} == {"identifier"}
    assert ("gleif_parents", "parent_lei") not in {(g.table, g.column) for g in groundings}


def test_gleifs_legal_name_is_the_first_canonical_source():
    block = EntityBlockConfig.model_validate(_customer()["entity"])
    assert (block.canonical[0].table, block.canonical[0].column) == (
        "gleif_entities",
        "legal_name",
    )


def test_the_customer_term_is_part_of_itself_as_child_of():
    term = GlossaryTermConfig.model_validate(_customer())
    assert [(e.to, e.rel_type, e.alias) for e in term.edges] == [
        ("customer", "PART_OF", "CHILD_OF")
    ]


def _tables() -> dict[str, int]:
    return {t["table"]: i for i, t in enumerate(_config()["tables"], start=1)}


def test_gleifs_parents_state_child_of_edges_between_customers():
    tables = _tables()
    block = EntityBlockConfig.model_validate(_customer()["entity"])
    keys = {
        t["table"]: tuple(c["name"] for c in t["columns"] if c.get("is_primary_key"))
        for t in _config()["tables"]
    }
    # Each grounding lands on the customer term or on the term it names (REQ-2141: the customer
    # term is crm.customers' Class): a Property on the customer's table or on a reference table
    # related to it, or a reference table's own Class. None is a kind of customer; the entity owns
    # them (REQ-2281, amended 2026-12-04), so its term covers them (groundings.entity_span).
    customer_term = 1
    term_ids = {"customer": customer_term}
    for g in block.groundings:
        if g.term is not None:
            term_ids.setdefault(g.term, len(term_ids) + 1)
    kinds_of_customer = {
        t["name"]
        for t in _config()["glossary_terms"]
        if {"to": "customer", "rel_type": "KIND_OF"} in t.get("edges", [])
    }
    assert not set(term_ids) & kinds_of_customer
    sources = [
        {
            "entity": "customer",
            "table_id": tables[g.table],
            "table_name": g.table,
            "column_name": g.column,
            "role": g.role,
            "key_space": g.key_space,
            "term_id": term_ids[g.term or "customer"],
            "key_columns": keys[g.table],
        }
        for g in block.groundings
    ]
    [rel] = [r for r in _config()["relationships"] if r["id"] == "gleif-parent"]
    row = {
        **rel,
        "table_id": tables[rel["source_table_id"]],
        "target_table_id": tables[rel["target_table_id"]],
        "via_table_id": None,
        "via_label_source": None,
        "via_type_value": None,
        "via_table_name": None,
    }
    [d] = derive(
        [row],
        sources,
        [],
        {customer_term: frozenset(term_ids.values())},
        {"customer": customer_term},
    )
    assert d.edge_type == EdgeType("CHILD_OF", "customer", "customer", hierarchical=True)
    assert d.inverted is False


def test_the_parent_chain_cypher_reads_the_hubs_display_name():
    """The demo names its fields by the default convention: a hub row's display_name is the Cypher
    property displayName, and a property the label map does not hold reads as null."""
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql
    from tests.integration.test_realcustomers_demo import PARENT_CHAIN_CYPHER
    from tests.unit.test_named_demo_tour import _surface

    _, _, label_map = _surface(_config())
    sql = cypher_to_sql(parse_cypher(PARENT_CHAIN_CYPHER, label_map), label_map, {})[0].sql()
    assert "NULL" not in sql, sql
    assert "c.\"display_name\" = 'HSBC BANK USA, NATIONAL ASSOCIATION'" in sql, sql
    assert 'p."display_name" AS parent' in sql, sql
