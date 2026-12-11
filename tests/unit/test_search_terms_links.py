# Copyright (c) 2026 Kenneth Stott
# Canary: 5b7e1c94-2d6a-4f38-9e0b-c41a8d27f6e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2385 (amended 2026-12-08, AN AGENT SEES THE LINKS THAT DO NOT GROUND): each search_terms
hit carries its links that conduct no grounding, each with its type, the other term's id, name and
grounding. Narrowing and synonym edges stay out of it, and so does an other end the caller may not
read or an agent may not see by name."""

# Requirements: REQ-2385

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert

from provisa.api import search_commands
from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, sources

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        for d in ("sales", "hr"):
            c.execute(insert(domains).values(id=d, description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


def _tbl(domain: str, name: str, columns: list[str]) -> Table:
    return Table(
        source_id="__derived__",
        domain_id=domain,
        schema_name="s",
        table_name=name,
        columns=[Column(name=c, data_type="text", visible_to=[]) for c in columns],
        view_sql="SELECT 1",
    )


async def _approved(conn, name: str) -> int:
    tid = next(t["id"] for t in await glossary_repo.list_terms(conn) if t["name"] == name)
    await glossary_repo.set_definition(conn, tid, f"The {name}.")
    await glossary_repo.approve_term(conn, tid, by=None)
    return tid


async def _graph(conn) -> dict[str, int]:
    await table_repo.upsert(conn, _tbl("sales", "orders", ["order_dt", "ship_dt", "customer_id"]))
    await table_repo.upsert(conn, _tbl("hr", "staff", ["hire_dt"]))
    ids = {
        n: await _approved(conn, n) for n in ("order date", "ship date", "customer", "hire date")
    }
    # Grounding edges: a broader term and a synonym, both conducting, so never listed here.
    ids["business date"] = await glossary_repo.create_abstract_term(
        conn, "business date", definition="A date of business.", domains={"sales"}
    )
    await glossary_repo.approve_term(conn, ids["business date"], by=None)
    await glossary_repo.add_edge(conn, ids["order date"], ids["business date"], "KIND_OF")
    ids["purchase date"] = await glossary_repo.create_abstract_term(
        conn, "purchase date", definition="When it was bought.", domains={"sales"}
    )
    await glossary_repo.approve_term(conn, ids["purchase date"], by=None)
    await glossary_repo.add_edge(conn, ids["purchase date"], ids["order date"], "SYNONYM_OF")
    # Links that ground nothing, both directions.
    await glossary_repo.add_edge(conn, ids["order date"], ids["ship date"], "ANTONYM_OF")
    await glossary_repo.add_edge(conn, ids["customer"], ids["order date"], "RELATED_TO")
    # An other end in a domain the caller may not read.
    await glossary_repo.add_edge(conn, ids["order date"], ids["hire date"], "DERIVED_FROM")
    # An other end no agent may see by name: an abstract draft on no path to data.
    ids["delivery date"] = await glossary_repo.create_abstract_term(
        conn, "delivery date", definition="When it arrived.", domains={"sales"}
    )
    await glossary_repo.add_edge(conn, ids["delivery date"], ids["order date"], "REPLACES")
    return ids


async def test_a_hit_carries_its_links_that_do_not_ground(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _graph(conn)
        [hit] = await glossary_repo.search_terms(conn, "order date", domains=frozenset({"sales"}))
        assert hit["grounding"] == "grounded"
        assert hit["links_not_grounding"] == [
            {
                "type": "ANTONYM_OF",
                "direction": "outgoing",
                "term_id": ids["ship date"],
                "name": "ship date",
                "grounding": "grounded",
            },
            {
                "type": "RELATED_TO",
                "direction": "incoming",
                "term_id": ids["customer"],
                "name": "customer",
                "grounding": "grounded",
            },
        ]


async def test_narrowing_and_synonym_edges_are_not_listed(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _graph(conn)
        [hit] = await glossary_repo.search_terms(conn, "order date", domains=None)
        listed = {link["term_id"] for link in hit["links_not_grounding"]}
        assert ids["business date"] not in listed
        assert ids["purchase date"] not in listed
        assert {link["type"] for link in hit["links_not_grounding"]} <= {
            "ANTONYM_OF",
            "RELATED_TO",
            "DERIVED_FROM",
            "REPLACES",
            "TRANSLATION_OF",
            "PREFERRED_TERM_FOR",
        }


async def test_an_other_end_the_caller_may_not_read_is_left_out(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _graph(conn)
        [narrow] = await glossary_repo.search_terms(
            conn, "order date", domains=frozenset({"sales"})
        )
        assert ids["hire date"] not in {link["term_id"] for link in narrow["links_not_grounding"]}
        [unlimited] = await glossary_repo.search_terms(conn, "order date", domains=None)
        assert {
            "type": "DERIVED_FROM",
            "direction": "outgoing",
            "term_id": ids["hire date"],
            "name": "hire date",
            "grounding": "grounded",
        } in unlimited["links_not_grounding"]


async def test_an_other_end_no_agent_may_see_by_name_is_left_out(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _graph(conn)
        [hit] = await glossary_repo.search_terms(conn, "order date", domains=None)
        assert ids["delivery date"] not in {link["term_id"] for link in hit["links_not_grounding"]}


async def test_the_links_round_trip_through_the_command_rows(control_plane):
    async with _conn(control_plane) as conn:
        await _graph(conn)
        [hit] = await glossary_repo.search_terms(conn, "order date", domains=None)
    rows = search_commands.terms_to_rows([hit])
    assert isinstance(rows[0]["links_not_grounding"], str)
    assert search_commands.terms_from_rows(rows) == [hit]
