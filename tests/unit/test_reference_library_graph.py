# Copyright (c) 2026 Kenneth Stott
# Canary: 40a81e22-7fb2-4acd-a7c1-2294eafa4b7a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2185 (GRAPH RETRIEVAL): governed retrieval that follows the glossary -- the walk's weights,
decay and cutoff, the passages each reached term offers, their place in the passage budget, what a
role may read, the terms' embeddings kept current, the assistant's tool, and the bank secrecy demo's
questions: one nearness alone answers with the aggregation rule, and one only the walk answers,
with the suspicious activity report a customer's deposits just under $10,000 call for."""

# Requirements: REQ-2185

from __future__ import annotations

from provisa.api import search_commands

import json
import math
import re
import struct
import types
from pathlib import Path
from typing import Any, cast

import duckdb
import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy import insert, select, update

from provisa.api.admin import reference_library_router as router
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_drafts,
    glossary_term_scans,
    glossary_term_vectors,
    glossary_terms,
)
from provisa.reference_library import graph, library, retrieve, store, terms
from provisa.vector.text_search import NOT_READY
from tests.unit.library_sections_double import caller_library, sections_of


SCHEMA = "org_default"
ROOT = Path(__file__).resolve().parents[2]

# -- the walk -----------------------------------------------------------------------------------


def _priorities(reached: list[graph.Reached]) -> dict[int, float]:
    return {r.term_id: r.priority for r in reached}


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-14)


def test_each_relationship_type_weighs_as_the_requirement_says():
    assert dict(graph.WEIGHTS) == {
        "SYNONYM_OF": 1.0,
        "PREFERRED_TERM_FOR": 1.0,
        "KIND_OF": 0.8,
        "PART_OF": 0.8,
        "VALID_VALUE_OF": 0.8,
        "DERIVED_FROM": 0.6,
        "REPLACES": 0.6,
        "RELATED_TO": 0.4,
    }
    assert graph.CUTOFF == 0.25
    for rel_type, weight in graph.WEIGHTS.items():
        reached = _priorities(graph.walk([1], [(1, 2, rel_type)], [1, 2]))
        assert _close(reached[1], 1.0) and _close(reached[2], weight)


@pytest.mark.parametrize("rel_type", ["TRANSLATION_OF", "ANTONYM_OF"])
def test_a_translation_or_an_antonym_conducts_nothing(rel_type):
    reached = graph.walk([1], [(1, 2, rel_type), (2, 3, "SYNONYM_OF")], [1, 2, 3])
    assert [r.term_id for r in reached] == [1]


def test_priority_is_the_product_along_the_path_and_falls_with_each_hop():
    edges = [
        (1, 2, "SYNONYM_OF"),
        (3, 2, "PART_OF"),  # walked against its direction: the walk goes either way
        (3, 4, "KIND_OF"),
        (4, 5, "RELATED_TO"),
    ]
    reached = graph.walk([1], edges, [1, 2, 3, 4, 5])
    priorities = _priorities(reached)
    assert _close(priorities[2], 1.0)
    assert _close(priorities[3], 0.8)
    assert _close(priorities[4], 0.64)
    assert _close(priorities[5], 0.256)  # 0.8 * 0.8 * 0.4, just above the cutoff
    assert [r.term_id for r in reached] == [1, 2, 3, 4, 5]
    assert [s.term_id for s in reached[-1].steps] == [2, 3, 4, 5]


def test_the_walk_stops_below_the_cutoff():
    # 0.6 * 0.4 = 0.24: below 0.25, so 3 is not reached, nor anything beyond it
    edges = [(1, 2, "DERIVED_FROM"), (2, 3, "RELATED_TO"), (3, 4, "SYNONYM_OF")]
    assert [r.term_id for r in graph.walk([1], edges, [1, 2, 3, 4])] == [1, 2]
    # two RELATED_TO hops: 0.16
    assert [
        r.term_id for r in graph.walk([1], [(1, 2, "RELATED_TO"), (2, 3, "RELATED_TO")], [1, 2, 3])
    ] == [1, 2]


def test_a_term_is_reached_by_its_best_path():
    # 4 by RELATED_TO from the seed is 0.4; by two KIND_OF hops it is 0.64
    edges = [(1, 4, "RELATED_TO"), (1, 2, "KIND_OF"), (2, 4, "KIND_OF")]
    (four,) = [r for r in graph.walk([1], edges, [1, 2, 4]) if r.term_id == 4]
    assert _close(four.priority, 0.64)
    assert [(s.term_id, s.rel_type) for s in four.steps] == [(2, "KIND_OF"), (4, "KIND_OF")]


def test_every_seed_starts_at_one_and_a_term_is_reached_once():
    edges = [(1, 3, "RELATED_TO"), (2, 3, "PART_OF")]
    reached = graph.walk([1, 2, 1], edges, [1, 2, 3])
    assert [r.term_id for r in reached] == [1, 2, 3]
    assert reached[2].seed == 2 and _close(reached[2].priority, 0.8)


def test_the_walk_keeps_to_the_terms_it_is_given():
    # 2 is not readable: neither reached nor walked through
    edges = [(1, 2, "SYNONYM_OF"), (2, 3, "SYNONYM_OF")]
    assert [r.term_id for r in graph.walk([1, 2], edges, [1, 3])] == [1]


def test_a_path_is_labelled_from_its_seed_over_each_relationship():
    edges = [(2, 1, "PART_OF"), (2, 3, "RELATED_TO")]
    reached = {r.term_id: r for r in graph.walk([1], edges, [1, 2, 3])}
    names = {1: "currency transaction report", 2: "multiple transactions", 3: "cash"}
    assert graph.label(reached[1], names) == "via currency transaction report"
    assert (
        graph.label(reached[2], names)
        == "via currency transaction report -> multiple transactions (part of)"
    )
    assert graph.label(reached[3], names) == (
        "via currency transaction report -> multiple transactions (part of) -> cash (related to)"
    )


def test_the_terms_a_question_names_are_found_as_whole_phrases():
    held = {
        1: terms.Term(1, "currency transaction report", None, "approved"),
        2: terms.Term(2, "cash transaction", None, "approved"),
        3: terms.Term(3, "deposit", None, "approved"),
        4: terms.Term(4, "port", None, "approved"),
    }
    question = "Which cash deposits need a Currency  Transaction Report?"
    assert retrieve.named_terms(question, held) == [3, 1]


# -- the library and the glossary in the control plane ------------------------------------------

VOCABULARY = (
    "cash",
    "deposit",
    "currency",
    "report",
    "transaction",
    "multiple",
    "branch",
    "business",
    "person",
    "financial",
    "client",
    "account",
    "dormant",
    "book",
)


def _vector(text: str) -> list[float]:
    words = re.findall(r"[a-z]+", text.lower())
    return [float(sum(w.startswith(v) for w in words)) + 0.01 for v in VOCABULARY]


calls: list[list[str]] = []


async def _embed(texts: list[str]) -> list[list[float]]:
    calls.append(list(texts))
    return [_vector(t) for t in texts]


EMBEDDER = library.Embedder(model="test-embed", embed=_embed)


async def _retrieve(conn, question, allowed, embedder, **kw) -> list[retrieve.Citation]:
    """:func:`retrieve.retrieve` over the sections a role whose domains are ``allowed`` reads,
    their companions made by ``embedder``'s model."""
    held = await caller_library(conn, allowed, embedder)
    return await retrieve.retrieve(conn, question, held, embedder, **kw)


async def _with_neighbours(conn, question, allowed, embedder, **kw) -> list[retrieve.Citation]:
    """:func:`retrieve.retrieve_with_neighbours` over the sections a role whose domains are
    ``allowed`` reads, their companions made by ``embedder``'s model."""
    held = await caller_library(conn, allowed, embedder)
    return await retrieve.retrieve_with_neighbours(conn, question, held, allowed, embedder, **kw)


@pytest.fixture
def db(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        for domain in ("sales", "finance", "banksecrecy"):
            c.execute(insert(domains).values(id=domain, description=""))
    calls.clear()
    return control_plane.org()


async def _add(db, conn, name: str, data: bytes, scope: list[str]) -> int:
    return await library.add(
        conn,
        library.file_content(name, data),
        source_kind=store.FILE,
        domains=scope,
        status=store.KEPT,
        added_by="alice",
        model_db=db,
    )


async def _term(
    conn, name: str, definition: str | None, scope: set[str], *, approved: bool = True
) -> int:
    result = await conn.execute_core(
        insert(glossary_terms)
        .values(name=name, definition=definition, approved=approved)
        .returning(glossary_terms.c.id)
    )
    term_id = int(result.fetchone()[0])
    await glossary_repo.set_declared_domains(conn, term_id, scope)
    return term_id


async def _cite(
    conn, term_id: int, document_id: int, ordinals: list[int], status: str = "merged"
) -> None:
    """``term_id`` cites passages ``ordinals`` of ``document_id``: a scan of the document found
    the term there, and the steward merged the draft into it (or ``status``)."""
    scan = await conn.execute_core(
        insert(glossary_term_scans)
        .values(
            document_id=document_id,
            document_title="scanned",
            document_source="scanned",
            domains="[]",
            status="done",
        )
        .returning(glossary_term_scans.c.id)
    )
    await conn.execute_core(
        insert(glossary_term_drafts).values(
            scan_id=int(scan.fetchone()[0]),
            ordinal=0,
            name="draft",
            category="concept",
            sense="",
            definition_kind="missing",
            proposal="merge",
            payload=json.dumps(
                {
                    "passages": [
                        {"ordinal": o, "section": None, "page": None, "quote": ""} for o in ordinals
                    ]
                }
            ),
            status=status,
            term_id=term_id if status in ("accepted", "merged") else None,
            match_term_id=term_id,
        )
    )


@pytest.fixture
def named_only(monkeypatch):
    """The walk seeded by the terms the question names and the one term nearest it: in a glossary
    of three terms, the three nearest are all of them."""
    monkeypatch.setattr(retrieve, "NEAREST_TERMS", 1)


def _float4(vector: list[float]) -> list[float]:
    """A vector as a companion holds it (REAL[]): each component a single-precision float."""
    return list(struct.unpack(f"{len(vector)}f", struct.pack(f"{len(vector)}f", *vector)))


def _keys(found: list[retrieve.Citation]) -> list[tuple[int, int]]:
    return [(c.document_id, c.ordinal) for c in found]


async def _by_nearness(
    conn, question: str, allowed, embedder, *, k: int = 5, budget: int | None = None
) -> list[retrieve.Citation]:
    """What passage retrieval gave, before the library had one retrieval: the ``k`` passages
    nearest the question, then their neighbours, within ``budget`` (default ``2 * k``)."""
    held = await caller_library(conn, allowed, embedder)
    hits = await retrieve.retrieve(conn, question, held, embedder, k=k)
    neighbours = retrieve._neighbours(conn, hits, held)
    return await retrieve._fill(2 * k if budget is None else budget, hits, neighbours)


# A client policy and a payments standard: the glossary relates "client" to "account" (PART_OF)
# and "account" to "payment" (RELATED_TO).
POLICY = b"""# Client policy

A client is a party the bank serves.

## Onboarding

Each client is identified before business begins.

## Statements

Statements are sent every month.
"""

ACCOUNTS = b"""# Account rules

An account is opened for one person.

## Closing

Closing needs a signature.

## Dormancy

After two years without activity a holding is dormant.

## Fees

Fees are charged quarterly.
"""


async def _library(db, conn) -> dict[str, int]:
    """Two documents, the terms client > account > ledger, and their citations."""
    policy = await _add(db, conn, "policy.md", POLICY, ["*"])
    rules = await _add(db, conn, "accounts.md", ACCOUNTS, ["*"])
    client = await _term(conn, "client", "A party the bank serves.", {"sales"})
    account = await _term(conn, "account", "Where a client's money is held.", {"sales"})
    ledger = await _term(conn, "ledger", "The books.", {"sales"})
    await glossary_repo.add_edge(conn, account, client, "PART_OF")
    await glossary_repo.add_edge(conn, ledger, account, "RELATED_TO")
    # account cites all four passages of the account rules; ledger the policy's statements
    await _cite(conn, account, rules, [0, 1, 2, 3])
    await _cite(conn, ledger, policy, [2])
    return {
        "policy": policy,
        "rules": rules,
        "client": client,
        "account": account,
        "ledger": ledger,
    }


async def test_a_reached_term_offers_at_most_two_of_its_passages_nearest_the_question_first(db):
    async with db.acquire() as conn:
        ids = await _library(db, conn)
        question = "What does the client policy say about a person's account closing?"
        found = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=6)
        via_account = [c for c in found if c.term == "account"]
        assert len(via_account) == retrieve.PASSAGES_PER_TERM == 2
        # of the four passages "account" cites, the two nearest the question not already given
        given = set(_keys(found[:1]))
        # each of the account rules' four passages is a section of its own
        bodies = {(r[1], r[2]): r[5] for r in await sections_of(conn, None)}
        scored = sorted(
            (-retrieve.cosine(_vector(question), _float4(_vector(bodies[(ids["rules"], o)]))), o)
            for o in (0, 1, 2, 3)
        )
        nearest = [(ids["rules"], o) for _, o in scored if (ids["rules"], o) not in given]
        assert _keys(via_account) == nearest[:2]
        first, second = (c.score for c in via_account)
        assert first is not None and second is not None and first >= second
        assert via_account[0].term_definition == "Where a client's money is held."


async def test_graph_candidates_come_after_the_question_s_passages_and_before_neighbours(
    db, named_only
):
    async with db.acquire() as conn:
        ids = await _library(db, conn)
        question = "Who is a client?"
        hits = await _retrieve(conn, question, None, EMBEDDER, k=1)
        assert _keys(hits) == [(ids["policy"], 0)]

        found = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=8)
        assert found[0] == hits[0]
        kinds = [
            "hit"
            if c.reached == retrieve.NEAREST_QUESTION
            else "graph"
            if c.reached.startswith("via ")
            else "neighbour"
            for c in found
        ]
        # the question's passage, then the walk's in priority order, then the neighbours
        assert kinds == sorted(kinds, key=["hit", "graph", "neighbour"].index)
        graph_found = [c for c in found if c.reached.startswith("via ")]
        assert [c.term for c in graph_found] == ["account", "account", "ledger"]
        # 1.0 * 0.8 = 0.8 for account; 0.8 * 0.4 = 0.32 for ledger
        assert graph_found[2].reached == "via client -> account (part of) -> ledger (related to)"
        # every one of the library's seven passages, each once, within the budget of eight
        assert len(set(_keys(found))) == len(found) == 7
        # the neighbours are of the question's passage first, then of the walk's
        neighbours = [c for c in found if kinds[found.index(c)] == "neighbour"]
        assert neighbours[0].reached.endswith("passage 0 in 'Client policy'")

        # the same budget cuts: the walk never displaces the question's passages
        short = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=2)
        assert _keys(short) == _keys(found)[:2]
        same = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=1)
        assert same == hits


async def test_a_domain_whose_embeddings_are_not_set_up_yet_is_answered_without(db, named_only):
    """Its sections table stands and its embeddings table does not: the question's passages, the
    citations of its terms and the passages near them come from the domains that are ready."""
    async with db.acquire() as conn:
        await _library(db, conn)
        question = "Who is a client?"
        domains = ("sales", "finance")
        ready = await caller_library(conn, None, EMBEDDER, domains=("sales",))
        waiting = await caller_library(conn, None, EMBEDDER, domains=domains, not_ready=domains[1:])
        held = await waiting.vectors()
        assert held and held == await ready.vectors()
        expected, found = [
            await retrieve.retrieve_with_neighbours(conn, question, lib, None, EMBEDDER, k=1)
            for lib in (ready, waiting)
        ]
        assert found == expected and any(c.term == "account" for c in found)


async def test_a_library_with_no_embeddings_set_up_yet_offers_no_passage(db):
    async with db.acquire() as conn:
        await _library(db, conn)
        held = await caller_library(conn, None, EMBEDDER, not_ready=("d",))
        assert await held.vectors() == {}
        assert (
            await retrieve.retrieve_with_neighbours(
                conn, "Who is a client?", held, None, EMBEDDER, k=1
            )
            == []
        )


async def test_a_library_answer_names_the_domains_not_set_up_yet(db, named_only):
    """An answer that left a domain out says so, so an assistant can tell the person: the
    library names each domain whose embeddings are not set up yet."""
    async with db.acquire() as conn:
        await _library(db, conn)
        waiting = await caller_library(
            conn, None, EMBEDDER, domains=("sales", "finance"), not_ready=("finance",)
        )
        found = await retrieve.retrieve_with_neighbours(
            conn, "Who is a client?", waiting, None, EMBEDDER, k=1
        )
        assert found and waiting.not_ready == ["finance"]
        ready = await caller_library(conn, None, EMBEDDER, domains=("sales",))
        await retrieve.retrieve_with_neighbours(conn, "Who is a client?", ready, None, EMBEDDER)
        assert ready.not_ready == []


async def test_a_library_with_no_embeddings_set_up_yet_names_every_domain(db):
    async with db.acquire() as conn:
        await _library(db, conn)
        held = await caller_library(conn, None, EMBEDDER, domains=("d", "e"), not_ready=("d", "e"))
        assert await retrieve.retrieve(conn, "Who is a client?", held, EMBEDDER, k=1) == []
        assert held.not_ready == ["d", "e"]


async def test_an_embeddings_table_that_stands_and_cannot_be_read_is_still_an_error(db):
    async with db.acquire() as conn:
        await _library(db, conn)
        held = await caller_library(conn, None, EMBEDDER)
        companion = held.tables[0].column.companion
        name = f'"{companion.schema_name}"."{companion.name}"'
        held._store.db.execute(f"DROP TABLE {name}")
        held._store.db.execute(f"CREATE TABLE {name} (other TEXT)")
        with pytest.raises(duckdb.Error):
            await held.vectors()


async def test_a_question_the_glossary_reaches_nothing_for_is_answered_by_nearness_alone(db):
    """ONE RETRIEVAL, NO SETTING: with in-service terms that the question does not name and that
    cite none of its passages, the walk offers nothing, and what is given is what passage
    retrieval gave: the passages nearest the question, then their neighbours."""
    async with db.acquire() as conn:
        await _add(db, conn, "policy.md", POLICY, ["*"])
        await _add(db, conn, "accounts.md", ACCOUNTS, ["*"])
        await _term(conn, "ledger", "The books.", {"sales"})
        question = "Who is a client?"
        found = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=8)
        assert found == await _by_nearness(conn, question, None, EMBEDDER, k=1, budget=8)
        assert not any(c.reached.startswith("via ") for c in found)
        assert all(c.term is None and c.term_definition is None for c in found)


async def test_the_terms_citing_the_question_s_passages_seed_the_walk(db, monkeypatch):
    monkeypatch.setattr(retrieve, "NEAREST_TERMS", 0)
    async with db.acquire() as conn:
        ids = await _library(db, conn)
        # "dormant" names no term; the question's passage is the account rules' dormancy, which
        # account cites, so account seeds the walk and offers its other passages
        question = "When is a holding dormant?"
        (hit,) = await _retrieve(conn, question, None, EMBEDDER, k=1)
        assert (hit.document_id, hit.ordinal) == (ids["rules"], 2)
        found = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=10)
        labels = [c.reached for c in found if c.reached.startswith("via ")]
        assert labels[:2] == ["via account", "via account"]
        assert "via account -> client (part of)" not in labels  # client cites nothing


async def test_the_term_nearest_the_question_seeds_the_walk(db, named_only):
    async with db.acquire() as conn:
        ids = await _library(db, conn)
        # no term is named and the question's passage is cited by none: ledger ("The books.")
        # is the term nearest it
        question = "Which books?"
        assert retrieve.named_terms(question, await terms.in_service(conn)) == []
        found = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=10)
        # the question's passage is the policy's statements, which ledger cites: not given again
        assert (found[0].document_id, found[0].ordinal) == (ids["policy"], 2)
        via = [c for c in found if c.reached.startswith("via ")]
        # from ledger the walk reaches account (0.4), which offers its passages
        assert via and {c.reached for c in via} == {"via ledger -> account (related to)"}
        assert len(set(_keys(found))) == len(found)


async def test_a_citation_of_a_passage_no_longer_held_is_not_offered(db):
    async with db.acquire() as conn:
        ids = await _library(db, conn)
        # a new version of the account rules left no passage 9; the draft still names it
        await _cite(conn, ids["client"], ids["rules"], [9])
        found = await _with_neighbours(conn, "Who is a client?", None, EMBEDDER, k=1, budget=20)
        assert (ids["rules"], 9) not in _keys(found)
        assert any(c.term == "account" for c in found)


async def test_a_draft_awaiting_review_cites_nothing(db):
    async with db.acquire() as conn:
        rules = await _add(db, conn, "accounts.md", ACCOUNTS, ["*"])
        account = await _term(conn, "account", None, {"sales"})
        await _cite(conn, account, rules, [1], status="draft")
        assert await terms.citations(conn, [rules]) == {}
        await _cite(conn, account, rules, [2], status="accepted")
        assert await terms.citations(conn, [rules]) == {account: [(rules, 2)]}


async def test_a_role_walks_only_the_terms_relationships_and_documents_it_may_read(db, named_only):
    async with db.acquire() as conn:
        ids = await _library(db, conn)
        secret = await _add(
            db, conn, "secret.md", b"# Secret\n\nA client account ledger secret.", ["finance"]
        )
        hidden = await _term(conn, "vault", "A finance-only term.", {"finance"})
        await glossary_repo.add_edge(conn, hidden, ids["client"], "SYNONYM_OF")
        await glossary_repo.add_edge(conn, hidden, ids["ledger"], "SYNONYM_OF")
        await _cite(conn, ids["account"], secret, [0])
        await _cite(conn, hidden, ids["rules"], [1])
        question = "Who is a client?"

        everyone = await _with_neighbours(conn, question, None, EMBEDDER, k=1, budget=20)
        # unscoped, the finance term conducts: ledger is reached through it at 1.0
        assert any(c.term == "vault" for c in everyone)
        assert any(
            c.reached == "via client -> vault (synonym of) -> ledger (synonym of)" for c in everyone
        )
        assert secret in {c.document_id for c in everyone}

        sales = await _with_neighbours(
            conn, question, frozenset({"sales"}), EMBEDDER, k=1, budget=20
        )
        assert sales
        # the finance term is neither a seed, nor reached, nor walked through
        assert not any(c.term == "vault" or "vault" in c.reached for c in sales)
        assert {c.reached for c in sales if c.term == "ledger"} == {
            "via client -> account (part of) -> ledger (related to)"
        }
        # nor is a passage of a document the role may not read offered, though account cites it
        assert secret not in {c.document_id for c in sales}

        finance = await _with_neighbours(
            conn,
            question,
            frozenset({"finance"}),
            EMBEDDER,
            k=1,
            budget=20,
        )
        # the sales terms are out of reach for finance: only its own and the whole org's
        assert {c.term for c in finance if c.term} <= {"vault"}


# -- the terms' embeddings ----------------------------------------------------------------------


async def _held_vectors(conn) -> dict[int, tuple[str, str]]:
    rows = await conn.execute_core(
        select(
            glossary_term_vectors.c.term_id,
            glossary_term_vectors.c.embedding_model,
            glossary_term_vectors.c.digest,
        )
    )
    return {r[0]: (r[1], r[2]) for r in rows.fetchall()}


async def _term_indexes(conn) -> set[str]:
    rows = await conn.execute_core(
        sa.text(
            "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema() "
            "AND tablename = 'glossary_term_vectors'"
        )
    )
    return {r[0] for r in rows.fetchall() if r[0].startswith("glossary_term_vectors_vector_")}


async def test_the_terms_are_embedded_by_name_and_definition_under_a_vector_index(db):
    async with db.acquire() as conn:
        client = await _term(conn, "client", "A party the bank serves.", {"sales"})
        bare = await _term(conn, "account", None, {"sales"})
        held = await terms.in_service(conn)
        assert await terms.refresh(conn, held, EMBEDDER) == 2
        assert calls[-1] == ["client\nA party the bank serves.", "account"]
        assert set(await _held_vectors(conn)) == {client, bare}
        assert await _term_indexes(conn) == {f"glossary_term_vectors_vector_{len(VOCABULARY)}"}
        # nothing changed: nothing embedded again
        assert await terms.refresh(conn, await terms.in_service(conn), EMBEDDER) == 0

        nearest = await terms.nearest_terms(conn, _vector("bank party"), [client, bare], 1)
        assert [t for t, _ in nearest] == [client]
        search = terms.nearest_terms_tree(_vector("bank party"), [client, bare], 1)
        async with conn.transaction():
            await conn.execute_core(sa.text("SET LOCAL enable_seqscan = off"))
            explained = await conn.execute_core(
                sa.text("EXPLAIN " + search.sql(dialect="postgres"))
            )
            plan = "\n".join(r[0] for r in explained.fetchall())
        assert f"glossary_term_vectors_vector_{len(VOCABULARY)}" in plan


async def test_a_term_is_embedded_again_when_its_name_or_definition_changes(db):
    async with db.acquire() as conn:
        client = await _term(conn, "client", "A party the bank serves.", {"sales"})
        account = await _term(conn, "account", "Where money is held.", {"sales"})
        await terms.refresh(conn, await terms.in_service(conn), EMBEDDER)
        before = await _held_vectors(conn)

        await glossary_repo.set_definition(conn, client, "A customer of the bank.")
        assert await terms.refresh(conn, await terms.in_service(conn), EMBEDDER) == 1
        assert calls[-1] == ["client\nA customer of the bank."]
        await glossary_repo.rename_term(conn, account, "deposit account")
        assert await terms.refresh(conn, await terms.in_service(conn), EMBEDDER) == 1
        after = await _held_vectors(conn)
        assert after[client] != before[client] and after[account] != before[account]

        # retiring a term removes its embedding: it seeds nothing
        await conn.execute_core(
            update(glossary_terms).where(glossary_terms.c.id == account).values(retired=True)
        )
        assert await terms.refresh(conn, await terms.in_service(conn), EMBEDDER) == 0
        assert set(await _held_vectors(conn)) == {client}


def _other(text: str) -> list[float]:
    return [float(len(text)), float(text.count(" ")) + 0.5, 1.0]


async def _embed_other(texts: list[str]) -> list[list[float]]:
    return [_other(t) for t in texts]


async def test_every_term_is_embedded_again_when_the_model_changes(db):
    async with db.acquire() as conn:
        await _term(conn, "client", "A party the bank serves.", {"sales"})
        await _term(conn, "account", None, {"sales"})
        await terms.refresh(conn, await terms.in_service(conn), EMBEDDER)
        other = library.Embedder(model="other-embed", embed=_embed_other)
        assert await terms.refresh(conn, await terms.in_service(conn), other) == 2
        assert {m for m, _ in (await _held_vectors(conn)).values()} == {"other-embed"}
        # the earlier model's dimension has no embedding left: its index is dropped
        assert await _term_indexes(conn) == {"glossary_term_vectors_vector_3"}


async def test_graph_retrieval_refreshes_the_terms_before_it_seeds_from_them(db):
    async with db.acquire() as conn:
        ids = await _library(db, conn)
        await _with_neighbours(conn, "Who is a client?", None, EMBEDDER, k=1)
        assert set(await _held_vectors(conn)) == {ids["client"], ids["account"], ids["ledger"]}
        await glossary_repo.set_definition(conn, ids["ledger"], "The bank's books of account.")
        calls.clear()
        await _with_neighbours(conn, "Who is a client?", None, EMBEDDER, k=1)
        assert ["ledger\nThe bank's books of account."] in calls


# -- the assistant's tool -----------------------------------------------------------------------


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")

    async def embedder():
        return EMBEDDER

    monkeypatch.setattr(router, "_embedder", embedder)
    return db


async def test_the_assistant_s_tool_walks_the_glossary(api, monkeypatch):
    from provisa.api.mcp import tools

    async def embedder(state):
        return EMBEDDER

    monkeypatch.setattr(retrieve, "org_embedder", embedder)
    monkeypatch.setattr(tools, "require_role", lambda role, state: role)

    async def sections(state, role, model_id):
        # the analyst's sections: those of the domains it reads (searchable's work, tested in
        # test_mcp_search_text), searched by EMBEDDER's companions
        assert (role, model_id) == ("analyst", EMBEDDER.model)
        async with api.acquire() as conn:
            return await caller_library(conn, frozenset({"sales"}), EMBEDDER)

    monkeypatch.setattr(retrieve, "caller_library", sections)
    state = types.SimpleNamespace(
        model_db=api,
        roles={"analyst": {"id": "analyst", "domain_access": ["sales"], "capabilities": []}},
    )
    async with api.acquire() as conn:
        await _library(api, conn)
    question = "Who is a client?"
    found = await search_commands.search_reference_library(
        cast(Any, state), "analyst", question, k=2
    )
    via = [f for f in found if f["reached"].startswith("via ")]
    assert via and via[0]["term"] == "account"
    assert via[0]["term_definition"] == "Where a client's money is held."


@pytest.fixture
def waiting_api(api, monkeypatch):
    """The assistant's tool over a library whose finance domain has no embeddings yet, called as
    the system command provisa.search_reference_library (SQL) by the analyst."""
    from provisa.api.mcp import tools
    from provisa.core.builtin_commands import declared

    async def embedder(state):
        return EMBEDDER

    monkeypatch.setattr(retrieve, "org_embedder", embedder)
    monkeypatch.setattr(tools, "require_role", lambda role, state: role)

    async def sections(state, role, model_id):
        async with api.acquire() as conn:
            return await caller_library(
                conn, None, EMBEDDER, domains=("sales", "finance"), not_ready=("finance",)
            )

    monkeypatch.setattr(retrieve, "caller_library", sections)
    fn = next(f for f in declared() if f["name"] == "provisa.search_reference_library")
    fn["visible_to"] = ["analyst"]
    return types.SimpleNamespace(
        model_db=api,
        tracked_functions={"provisa.search_reference_library": fn},
        tracked_webhooks={},
        org_registry={},
        roles={
            "analyst": {
                "id": "analyst",
                "domain_access": ["sales", "meta"],
                "capabilities": ["catalog_read"],
            }
        },
    )


async def test_sql_names_the_library_domains_not_set_up_yet(waiting_api):
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    async with waiting_api.model_db.acquire() as conn:
        await _library(waiting_api.model_db, conn)
    sql = "select * from provisa.search_reference_library('Who is a client?', 1)"
    result = await maybe_invoke_registered_function(ClientStatement(sql), "analyst", waiting_api)
    assert result is not None
    rows = [dict(zip(result.column_names, r)) for r in result.rows]
    passages = [r for r in rows if r["not_searched"] is None]
    assert passages and all(r["quote"] for r in passages)
    (left_out,) = [r for r in rows if r["not_searched"] is not None]
    assert (left_out["domain"], left_out["not_searched"]) == ("finance", NOT_READY)
    assert left_out["quote"] is None


async def test_the_mcp_tool_names_the_library_domains_not_set_up_yet(waiting_api):
    from provisa.api.mcp.chat import _dispatch_tool

    async with waiting_api.model_db.acquire() as conn:
        await _library(waiting_api.model_db, conn)
    found = await _dispatch_tool(
        waiting_api,
        "analyst",
        "search_reference_library",
        {"question": "Who is a client?", "k": 1},
        scope=None,
    )
    assert found["passages"] and all("not_searched" not in p for p in found["passages"])
    assert found["not_searched"] == [{"domain": "finance", "reason": NOT_READY}]


# -- acceptance: the bank secrecy demo (REQ-2185, GRAPH RETRIEVAL) ------------------------------

ECFR = ROOT / "tests" / "fixtures" / "ecfr"
DEMO = ROOT / "demo" / "named" / "banksecrecy"

#: The bank's library: the currency transaction report's filing obligation, aggregation rule,
#: filing, identification and exemptions; structuring and its prohibition; the definitions; and the
#: suspicious activity report -- 31 CFR sections as eCFR's API serves them (tests/fixtures/ecfr).
SECTIONS = (
    "1010.100",
    "1010.306",
    "1010.311",
    "1010.312",
    "1010.313",
    "1010.314",
    "1020.315",
    "1020.320",
)

#: The demo's vector model, sentence-transformers/all-MiniLM-L6-v2, as it embedded every text the
#: cases embed -- the sections' passages, the demo's terms and the questions -- computed once with
#: the model by scripts/gen_ecfr_minilm_vectors.py and kept beside the sections, so the cases run
#: offline.
MINILM: dict[str, list[float]] = json.loads((ECFR / "banksecrecy-minilm.json").read_text())


async def _minilm(texts: list[str]) -> list[list[float]]:
    return [MINILM[t] for t in texts]


DEMO_MODEL = library.Embedder(model="sentence-transformers/all-MiniLM-L6-v2", embed=_minilm)
ROLE = frozenset({"banksecrecy"})


async def _demo_glossary(conn) -> dict[str, int]:
    """The demo's glossary as its config.yaml declares it: its terms, definitions, domains and
    relationships."""
    declared = yaml.safe_load((DEMO / "config.yaml").read_text())["glossary_terms"]
    ids = {
        t["name"]: await _term(
            conn,
            t["name"],
            t.get("definition"),
            set(t["domains"]),
            approved=t.get("approve", False),
        )
        for t in declared
    }
    for t in declared:
        for edge in t.get("edges", ()):
            await glossary_repo.add_edge(conn, ids[t["name"]], ids[edge["to"]], edge["rel_type"])
    return ids


async def _ecfr(db, conn, section: str) -> int:
    """31 CFR ``section`` as eCFR's API serves it, read into the library as the demo's scans do."""
    url = (
        "https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml"
        f"?part={section.split('.')[0]}&section={section}"
    )
    data = (ECFR / f"31-cfr-{section}.xml").read_bytes()
    return await library.add(
        conn,
        library.Content(data, "application/xml", None, url),
        source_kind=store.URL,
        domains=["banksecrecy"],
        status=store.KEPT,
        added_by="alice",
        model_db=db,
    )


async def _passage(conn, document_id: int, opening: str) -> tuple[int, int]:
    """The passage of ``document_id`` that opens with ``opening``."""
    (ordinal,) = [
        p.ordinal for p in await store.passages(conn, document_id) if p.text.startswith(opening)
    ]
    return document_id, ordinal


async def _section(conn, passage: tuple[int, int]) -> tuple[int, int]:
    """The section holding ``passage``, as a citation names it (its document and ordinal)."""
    return (await store.passage_sections(conn, [passage[0]]))[passage]


#: Where the scans found each term, as (section, the cited passage's opening): each passage names
#: its term, and each term's definition is drawn from its passages.
CITED = {
    "currency transaction report": (("1010.311", "Each financial institution other than"),),
    "multiple transactions": (("1010.313", "(b) Multiple transactions."),),
    "structuring": (
        ("1010.100", "(xx) Structure (structuring)."),
        ("1010.314", "No person shall for the purpose of evading"),
    ),
    "suspicious activity report": (
        ("1020.320", "(a) General. (1) Every bank shall file"),
        ("1020.320", "(b) Filing procedures"),
    ),
}


async def _demo_library(db, conn) -> dict[str, tuple[int, int]]:
    """The demo's glossary, the bank's library and the scans' citations; the section holding each
    cited passage, by the passage's CFR section and opening."""
    ids = await _demo_glossary(conn)
    documents = {section: await _ecfr(db, conn, section) for section in SECTIONS}
    keys: dict[str, tuple[int, int]] = {}
    for name, cited in CITED.items():
        for section, opening in cited:
            passage = await _passage(conn, documents[section], opening)
            keys[f"{section} {opening}"] = await _section(conn, passage)
            await _cite(conn, ids[name], passage[0], [passage[1]])
    return keys


async def _both(conn, question: str) -> tuple[list[retrieve.Citation], list[retrieve.Citation]]:
    """What nearness alone (passage retrieval, recorded for comparison) and the library's one
    retrieval give an assistant for ``question``, k=5."""
    by_passage = await _by_nearness(conn, question, ROLE, DEMO_MODEL)
    by_graph = await _with_neighbours(conn, question, ROLE, DEMO_MODEL)
    record = {
        mode: [f"{c.document_title} [{c.ordinal}] {c.reached}" for c in found]
        for mode, found in (("passage", by_passage), ("graph", by_graph))
    }
    print(json.dumps(record, indent=1))
    return by_passage, by_graph


def test_the_demo_glossary_relates_structuring_to_both_reports():
    declared = yaml.safe_load((DEMO / "config.yaml").read_text())["glossary_terms"]
    edges = {(t["name"], e["to"], e["rel_type"]) for t in declared for e in t.get("edges", ())}
    assert ("multiple transactions", "currency transaction report", "PART_OF") in edges
    assert ("deposits under threshold", "structuring", "PART_OF") in edges
    assert ("suspicious activity report", "structuring", "RELATED_TO") in edges


async def test_both_retrievals_answer_which_deposits_need_a_report_with_the_aggregation_rule(db):
    """Asked which cash deposits need a currency transaction report, passage retrieval already
    finds the aggregation rule, 1010.313(b): under the demo's model it is among the passages
    nearest the question, so graph retrieval holds it from there too, and the walk's offer of it
    is not given twice."""
    async with db.acquire() as conn:
        cited = await _demo_library(db, conn)
        rule = cited["1010.313 (b) Multiple transactions."]
        by_passage, by_graph = await _both(
            conn, "which cash deposits need a currency transaction report"
        )

        for found in (by_passage, by_graph):
            (held,) = [c for c in found if (c.document_id, c.ordinal) == rule]
            assert held.reached == retrieve.NEAREST_QUESTION
        assert by_passage[:5] == by_graph[:5]
        assert len(set(_keys(by_graph))) == len(by_graph)

        # The walk itself reaches the rule from the term the question names, whatever the
        # question's passages are: its candidates with none held.
        question = "which cash deposits need a currency transaction report"
        held = await caller_library(conn, ROLE, DEMO_MODEL)
        query = await retrieve._embed_question(question, DEMO_MODEL)
        offered = await retrieve._graph_candidates(
            conn, question, query, [], held, ROLE, DEMO_MODEL
        )
        (found,) = [c for c in offered if (c.document_id, c.ordinal) == rule]
        assert found.reached == "via currency transaction report -> multiple transactions (part of)"
        assert found.term == "multiple transactions"
        assert found.term_definition is not None and "1010.313(b)" in found.term_definition


async def test_graph_retrieval_finds_structuring_where_nearness_finds_only_the_report(db):
    """A customer keeps depositing cash just under $10,000. No deposit needs a currency
    transaction report, and the passages nearest the question are about cash, deposits and
    $10,000: the aggregation of deposits (1010.313, which the keyword search finds by deposit's
    word forms, REQ-2282), the exemption of businesses that deal in cash, the definitions of cash,
    and the suspicious activity report's opening section (1020.320(a), a whole section since
    passages are searched as the sections the domains' tables hold, REQ-2282). Why the bank must
    file it is in none of them: the pattern is structuring (1010.100(xx)), which 1010.314
    prohibits. Nearness reaches the definition only as a neighbour of the aggregation rule and the
    prohibition not at all. The glossary relates deposits under the threshold to structuring and
    structuring to the suspicious activity report, so the walk reaches both, and the report's
    filing procedures beside them."""
    async with db.acquire() as conn:
        cited = await _demo_library(db, conn)
        by_passage, by_graph = await _both(
            conn, "a customer keeps depositing cash just under $10,000; what must the bank do"
        )

        definition = cited["1010.100 (xx) Structure (structuring)."]
        prohibition = cited["1010.314 No person shall for the purpose of evading"]
        sar = cited["1020.320 (a) General. (1) Every bank shall file"]
        filing = cited["1020.320 (b) Filing procedures"]

        # Nearness alone gives the report's opening section; of the structuring passages, never the
        # prohibition, and the definition only as a neighbour of a passage nearest the question.
        assert sar in _keys(by_passage[:5])
        assert prohibition not in _keys(by_passage)
        assert definition not in _keys(by_passage[:5])
        assert [c.reached for c in by_passage if (c.document_id, c.ordinal) == definition] == [
            "near passage 1 in '§ 1010.313 Aggregation.'"
        ]

        # Graph retrieval gives each, labelled with the glossary path that reached it, beside the
        # question's own passages, which it keeps.
        assert by_graph[:5] == by_passage[:5]
        reached = {(c.document_id, c.ordinal): c for c in by_graph}
        to_structuring = "via deposits under threshold -> structuring (part of)"
        assert reached[definition].reached == to_structuring
        assert reached[prohibition].reached == to_structuring
        found = reached[filing]
        assert found.reached.startswith("via ") and found.term == "suspicious activity report"
        assert found.term_definition is not None and "1020.320" in found.term_definition
        assert "designed to evade" in found.term_definition
        assert len(set(_keys(by_graph))) == len(by_graph)
