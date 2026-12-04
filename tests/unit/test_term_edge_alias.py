# Copyright (c) 2026 Kenneth Stott
# Canary: fb262e34-a0eb-4f74-90c5-fb515c06bf7f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-2281 rule 3 (amended 2026-12-03): a PART_OF or RELATED_TO term edge takes an optional
alias, a Cypher-convention name read from its from term to its to term, the name its entity edges
are served under and the entity map labels it by. Another type takes none; a name that is not
upper snake case is refused; a retype keeps the alias while the new type takes one; the term's
detail lists it; a configuration and an environment tree carry it."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest

from provisa.core.glossary import edge_alias_refusal
from provisa.core.models import GlossaryTermEdgeConfig
from provisa.core.repositories import glossary as glossary_repo
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_glossary_class_grounding import _surface


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


async def _term(conn, name: str) -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition="Defined.", domains={"sales"}
    )


def test_only_part_of_and_related_to_take_an_upper_snake_case_alias():
    assert edge_alias_refusal("RELATED_TO", "WORKS_FOR") is None
    assert edge_alias_refusal("PART_OF", "LINE_OF") is None
    assert edge_alias_refusal("KIND_OF", None) is None
    assert "only a PART_OF or RELATED_TO" in str(edge_alias_refusal("KIND_OF", "IS_A"))
    for bad in ("worksFor", "WORKS FOR", "_WORKS", "1WORKS", "works_for"):
        assert "upper snake case" in str(edge_alias_refusal("RELATED_TO", bad))


def test_a_config_edge_carries_its_alias_and_refuses_one_its_type_takes_not():
    assert GlossaryTermEdgeConfig(to="b", rel_type="RELATED_TO", alias="WORKS_FOR").alias == (
        "WORKS_FOR"
    )
    with pytest.raises(ValueError, match="only a PART_OF or RELATED_TO"):
        GlossaryTermEdgeConfig(to="b", rel_type="KIND_OF", alias="IS_A")


@pytest.mark.asyncio
async def test_an_alias_is_set_listed_kept_by_a_retype_and_cleared(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            a = await _term(conn, "employee")
            b = await _term(conn, "employer")
            await glossary_repo.add_edge(conn, a, b, "RELATED_TO", "WORKS_FOR")
            assert await glossary_repo.edge_alias(conn, a, b, "RELATED_TO") == "WORKS_FOR"
            detail = await glossary_repo.get_term(conn, a)
            [out] = detail["edges_out"]
            assert (out["rel_type"], out["alias"]) == ("RELATED_TO", "WORKS_FOR")
            # A retype to another type that takes an alias keeps it; to one that does not, drops it.
            assert await glossary_repo.retype_edge(conn, a, b, "RELATED_TO", "PART_OF")
            assert await glossary_repo.edge_alias(conn, a, b, "PART_OF") == "WORKS_FOR"
            assert await glossary_repo.retype_edge(conn, a, b, "PART_OF", "KIND_OF")
            assert await glossary_repo.edge_alias(conn, a, b, "KIND_OF") is None
            with pytest.raises(ValueError, match="only a PART_OF or RELATED_TO"):
                await glossary_repo.set_edge_alias(conn, a, b, "KIND_OF", "IS_A")
            await glossary_repo.add_edge(conn, b, a, "RELATED_TO")
            assert await glossary_repo.set_edge_alias(conn, b, a, "RELATED_TO", "EMPLOYS")
            assert await glossary_repo.edge_alias(conn, b, a, "RELATED_TO") == "EMPLOYS"
            with pytest.raises(ValueError, match="upper snake case"):
                await glossary_repo.set_edge_alias(conn, b, a, "RELATED_TO", "employs")
            assert await glossary_repo.set_edge_alias(conn, b, a, "RELATED_TO", None)
            assert await glossary_repo.edge_alias(conn, b, a, "RELATED_TO") is None
            # No such edge.
            assert not await glossary_repo.set_edge_alias(conn, a, b, "PART_OF", "X_OF")
