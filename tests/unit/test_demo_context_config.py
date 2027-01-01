# Copyright (c) 2026 Kenneth Stott
# Canary: 3bf4d2e4-a8c2-434b-b36b-38331d03764b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282, REQ-2281: the default demo (config/provisa-install.yaml, the pet store) declares what
its Context pages show from a fresh start: the columns searched by meaning and by word, and its
entities. Loaded as a deployment loads it, into a real control plane (embedded PostgreSQL), twice,
as a restart reloads it."""

# Requirements: REQ-2281, REQ-2282, REQ-2475

from __future__ import annotations

import contextlib
import sqlite3

import pytest
from sqlalchemy import select

from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from provisa.core.schema_org import (
    glossary_term_edges,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
)
from provisa.federation.engine import build_engine
from tests.unit.test_demo_class_grounding import _REPO, launched, plane  # noqa: F401 - fixtures

_CONFIG = _REPO / "config" / "provisa-install.yaml"


@pytest.fixture
async def loaded(plane):  # noqa: F811
    # The engine the demo runs on: it settles the name each landed table is registered under, which
    # a tag's table_ref must state.
    engine = build_engine("duckdb")
    for _boot in range(2):
        async with plane.acquire() as conn:
            await apply_config(parse_config_dict(read_config_with_includes(_CONFIG)), conn, engine)
    return plane


async def test_sentence_columns_are_searched_in_two_domains_each_by_a_declared_key(loaded):
    from provisa.entities.text.scope import load_targets
    from provisa.vector.text_runtime import declared_keys

    async with loaded.acquire() as conn:
        targets = await load_targets(conn)
        keys = await declared_keys(conn, [t.table_id for t in targets])
    found = {(t.domain_id, t.table_name, t.column_name): keys.get(t.table_id) for t in targets}
    assert found == {
        ("shelter", "animal_breeds", "description"): ["name"],
        ("pet-store", "inquiries", "message"): ["id"],
    }


async def test_the_demo_s_entities_are_named_by_their_tables(loaded):
    """REQ-2475: one party, whom users, vets and employees each name; customer, vet
    and employee are terms, each a kind of party, and no entities. The employee's own table is the
    roster, and the directory view only refers to it."""
    from provisa.entities import store

    narrower, broader = glossary_terms.alias(), glossary_terms.alias()
    async with loaded.acquire() as conn:
        entities = {e["name"]: e for e in await store.list_entities(conn)}
        refs = (
            await conn.execute_core(
                select(
                    glossary_terms.c.name,
                    registered_tables.c.table_name,
                    glossary_term_refs.c.column_name,
                )
                .join(glossary_term_refs, glossary_term_refs.c.term_id == glossary_terms.c.id)
                .join(registered_tables, registered_tables.c.id == glossary_term_refs.c.table_id)
            )
        ).fetchall()
        kinds = (
            await conn.execute_core(
                select(narrower.c.name, broader.c.name.label("of"))
                .join(glossary_term_edges, glossary_term_edges.c.from_term_id == narrower.c.id)
                .join(broader, glossary_term_edges.c.to_term_id == broader.c.id)
                .where(glossary_term_edges.c.rel_type == "KIND_OF")
            )
        ).fetchall()
        classes = {
            r.table_name: r.name
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.table_name, glossary_terms.c.name).join(
                        glossary_terms, glossary_terms.c.id == registered_tables.c.class_term_id
                    )
                )
            ).fetchall()
        }
    assert classes["employees"] == classes["employee"] == "employee"
    assert "employee_directory" not in classes
    assert set(entities) == {"pet", "party"}
    grounded = {(r.name, r.table_name, r.column_name) for r in refs}
    for term, table, name in (
        ("pet", "pets", "name"),
        ("customer", "users", "name"),
        ("vet", "vets", "name"),
        ("employee", "employees", "full_name"),
        ("customer", "users", "email"),
        ("vet email", "vets", "email"),
        ("employee email", "employees", "email"),
    ):
        assert (term, table, name) in grounded
    assert {(r.name, r.of) for r in kinds} >= {
        (t, "party") for t in ("customer", "vet", "employee")
    }


#: Each term edge beyond the parts and kinds, as the glossary reads it (TERM_EDGE_MEANINGS).
_MORE_EDGES = {
    ("veterinarian", "SYNONYM_OF", "vet"),
    ("adoption inquiry", "VALID_VALUE_OF", "inquiry type"),
    ("adoption rate", "DERIVED_FROM", "adoption inquiry"),
}


async def test_the_demo_s_terms_are_joined_by_more_than_parts_and_kinds(loaded):
    """REQ-2281, REQ-2371: a synonym, a valid value and a derivation, each confirmed, between
    approved terms that reach data, so none leaves a term a steward has to look at."""
    from provisa.core.glossary_findings import FINDERS
    from provisa.core.repositories import glossary as glossary_repo

    async with loaded.acquire() as conn:
        terms = {t["id"]: t for t in await glossary_repo.list_terms(conn)}
        name = {i: t["name"] for i, t in terms.items()}
        edges = {(name[a], rel, name[b]) for a, b, rel in await glossary_repo.term_edges(conn)}
        found = {(name[i], kind) for kind, finder in FINDERS.items() for i in await finder(conn)}
        refs = {
            (name[i], ref["column"])
            for i in terms
            for ref in await glossary_repo.term_column_refs(conn, i)
        }
    assert edges >= _MORE_EDGES, (sorted(edges), sorted(refs), sorted(found))
    joined = {end for a, _, b in _MORE_EDGES for end in (a, b)}
    held = {t["name"]: (t["approved"], t["grounding"]) for t in terms.values()}
    assert {n: held[n] for n in joined} == dict.fromkeys(joined, (True, "grounded"))
    assert {f for f in found if f[0] in joined} == set()
    # The value is one the column the broader term means holds.
    assert ("inquiry type", "pet-store.inquiries.inquiry_type") in refs, sorted(refs)


def test_an_adoption_inquiry_is_one_of_the_types_the_demo_s_inquiries_hold():
    with contextlib.closing(sqlite3.connect(_REPO / "demo/files/inquiries.sqlite")) as held:
        types = {t for (t,) in held.execute("SELECT DISTINCT inquiry_type FROM inquiries")}
    assert types == {"adoption", "general"}
