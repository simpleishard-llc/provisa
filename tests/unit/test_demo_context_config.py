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
    """REQ-2475: one party, whom users, vets and the view of the employees each name; customer, vet
    and employee are terms, each a kind of party, and no entities."""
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
    assert set(entities) == {"pet", "party"}
    grounded = {(r.name, r.table_name, r.column_name) for r in refs}
    for term, table, name in (
        ("pet", "pets", "name"),
        ("customer", "users", "name"),
        ("vet", "vets", "name"),
        ("employee", "employee_directory", "full_name"),
        ("customer email", "users", "email"),
        ("vet email", "vets", "email"),
        ("employee email", "employee_directory", "email"),
    ):
        assert (term, table, name) in grounded
    assert {(r.name, r.of) for r in kinds} >= {
        (t, "party") for t in ("customer", "vet", "employee")
    }
