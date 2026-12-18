# Copyright (c) 2026 Kenneth Stott
# Canary: efef3443-9adc-49d2-8e17-9b0ad030dd8d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A column grounded to an entity's Class term keeps its own property IRI (REQ-2163, amended
2026-12-17): REQ-2281 grounds pets.name (role name) and pets.id (role identifier) to the Class
term pet, so /vocab/term/pet names the class alone, never a property; only a column bound to a
plain term is published under the term's IRI."""

# Requirements: REQ-2163, REQ-2281

import dataclasses

from provisa.gql.label_map import CypherLabelMap
from provisa.sparql.reasoning import OwnTable, produced_iris
from provisa.sparql_query.vocabulary import (
    build_vocabulary,
    column_iri,
    grounding_from_refs,
    term_iri,
)
from tests.unit.test_cypher_min_hops import _node

BASE = "http://localhost:8001"
PET = term_iri(BASE, "pet")
NICKNAME = term_iri(BASE, "nickname")
PETS_NAME = column_iri(BASE, "pet-store", "pets", "name")
PETS_ID = column_iri(BASE, "pet-store", "pets", "id")
TYPES = {("Pet", "id"): "INTEGER", ("Pet", "name"): "VARCHAR", ("Pet", "nick"): "VARCHAR"}


def _model() -> CypherLabelMap:
    pets = dataclasses.replace(
        _node("Pet", "pets"),
        domain_id="pet-store",
        properties={"id": "id", "name": "name", "nick": "nick"},
    )
    return CypherLabelMap(nodes={"Pet": pets}, relationships={}, nodes_by_table={"Pet": ["Pet"]})


def _refs(lm: CypherLabelMap) -> tuple[dict[int, str], dict[tuple[int, str], list[str]]]:
    """pets grounded on the Class term pet; its name and id grounded to pet by the pet entity,
    and nick bound to the plain term nickname."""
    tid = lm.nodes["Pet"].table_id
    return {tid: "pet"}, {(tid, "name"): ["pet"], (tid, "id"): ["pet"], (tid, "nick"): ["nickname"]}


def test_the_entity_name_column_keeps_its_own_predicate_and_the_class_term_is_a_class_only():
    lm = _model()
    table_terms, column_terms = _refs(lm)
    grounding = grounding_from_refs(lm, table_terms, column_terms, set(), {})
    vocab = build_vocabulary(lm, BASE, TYPES, grounding)
    assert vocab.property_iri("Pet", "name") == PETS_NAME
    assert vocab.property_iri("Pet", "id") == PETS_ID
    assert PET in vocab.classes and vocab.classes[PET] == ["Pet"]
    assert PET not in vocab.columns
    assert PET not in vocab.edges


def test_a_column_bound_to_a_plain_term_still_takes_the_term_s_predicate():
    lm = _model()
    table_terms, column_terms = _refs(lm)
    grounding = grounding_from_refs(lm, table_terms, column_terms, set(), {})
    assert grounding.property_terms == {("Pet", "nick"): ("nickname",)}
    vocab = build_vocabulary(lm, BASE, TYPES, grounding)
    assert vocab.property_iri("Pet", "nick") == NICKNAME
    assert [cp.prop for cp in vocab.columns[NICKNAME]] == ["nick"]


def test_a_class_term_named_by_another_table_is_no_property_either():
    """pets.name grounded to the Class term breed of another table (a name-like column folded onto
    the thing a key refers to) is no more a property than its own table's Class term."""
    lm = _model()
    tid = lm.nodes["Pet"].table_id
    grounding = grounding_from_refs(
        lm, {tid: "pet", 99999: "breed"}, {(tid, "name"): ["breed"]}, set(), {}
    )
    vocab = build_vocabulary(lm, BASE, TYPES, grounding)
    assert vocab.property_iri("Pet", "name") == PETS_NAME
    assert term_iri(BASE, "breed") not in vocab.columns


def test_what_the_tables_produce_names_the_class_term_as_the_class_and_the_column_by_its_own():
    lm = _model()
    tid = lm.nodes["Pet"].table_id
    table_terms, column_terms = _refs(lm)
    tables = [
        OwnTable(tid, "pet-store", "pets", (("id", "id"), ("name", "name"), ("nick", "nick")))
    ]
    produced = produced_iris(BASE, tables, table_terms, column_terms)
    assert produced[PETS_NAME] == "pets"
    assert produced[PETS_ID] == "pets"
    assert produced[NICKNAME] == "pets"
    assert produced[PET] == "pets"
