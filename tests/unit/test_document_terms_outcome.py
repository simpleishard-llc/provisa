# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0c9e1d-27a4-4f6b-9c38-e4d1a07f82c6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2185 (amended 2026-12-24): a document says what came of its terms -- looking, how many the last
search found and how many wait for review, none, or why it failed or was not run -- and lists the
terms found, each with its state, naming none the reader may not read. A word a passage explains is
the document's vocabulary, however everyday; one it only uses is not."""

# Requirements: REQ-2185

from __future__ import annotations

import json
import types
from typing import Any, cast

import pytest
from fastapi import Request
from sqlalchemy import insert

from provisa.api.admin import reference_library_router as router
from provisa.api.errors import ApiError
from provisa.core.schema_org import domains, glossary_term_domains, glossary_terms
from provisa.reference_library import store
from provisa.term_finding import queue, scan

SCHEMA = "org_default"
TEXT = "# Test\n\nA test helps probe valid results.\n"


def _request() -> Request:
    return cast(
        "Request",
        types.SimpleNamespace(
            state=types.SimpleNamespace(
                identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
                active_org_id="default",
            )
        ),
    )


@pytest.fixture
def db(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        for name in ("sales", "risk"):
            c.execute(insert(domains).values(id=name, description=""))
    return control_plane.org()


@pytest.fixture
def api(db, monkeypatch):
    """The library's API; ``scope`` is what the caller may read, None for everything."""
    held = types.SimpleNamespace(db=db, scope=None, jobs=[])
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_read_scope", lambda request: held.scope)
    monkeypatch.setattr(router, "_acting_role", lambda request: "steward")
    monkeypatch.setattr(router, "_launch", held.jobs.append)
    monkeypatch.setattr(router, "_require_writes", lambda request, domains: None)
    yield held
    for job in held.jobs:
        job.close()


async def _document(api) -> int:
    body = {"title": "test", "markdown": TEXT, "domains": ["sales"]}
    return (await router.add_document(body, _request()))["id"]


async def _term(api, name: str, domain: str = "sales") -> int:
    async with api.db.acquire() as conn:
        made = await conn.execute_core(
            insert(glossary_terms).values(name=name).returning(glossary_terms.c.id)
        )
        term_id = int(made.fetchone()[0])
        await conn.execute_core(
            insert(glossary_term_domains).values(term_id=term_id, domain_id=domain)
        )
    return term_id


def _candidate(name: str, match: int | None = None) -> scan.Candidate:
    return scan.Candidate(
        name=name,
        category="business concept",
        sense="",
        definition=None,
        definition_kind="missing",
        passages=[],
        variants=[],
        conflicts=[],
        match_term_id=match,
        match_kind=None if match is None else "duplicate",
    )


async def _start(api, document_id: int, domains: tuple[str, ...] = ("sales",)) -> int:
    async with api.db.acquire() as conn:
        return await queue.start_scan(
            conn,
            document_id=document_id,
            document_title="test",
            document_source="test.md",
            domains=domains,
            started_by="alice",
            model="m",
            launch="l",
        )


async def _found(api, document_id: int, *found: scan.Candidate, **start: Any) -> list[int]:
    """A finished search that found ``found``; its drafts' ids."""
    scan_id = await _start(api, document_id, **start)
    async with api.db.acquire() as conn:
        assert await queue.finish_scan(conn, scan_id, found, {})
        return [d.id for d in await queue.drafts(conn, scan_id)]


async def _decide(api, draft_id: int, status: str, term_id: int | None) -> None:
    async with api.db.acquire() as conn:
        await queue.decide(conn, draft_id, status, term_id=term_id, by="alice")


async def _came(api, document_id: int) -> dict:
    return await router.document_terms(document_id, _request())


# -- the state of the last search ------------------------------------------------------------------


async def test_a_document_never_searched_says_so(api):
    came = await _came(api, await _document(api))

    assert (came["state"], came["reason"], came["scan_id"]) == ("not_run", None, None)
    assert (came["found"], came["waiting"], list(came["terms"])) == (0, 0, [])


async def test_a_running_search_says_how_far_it_is(api):
    document = await _document(api)
    scan_id = await _start(api, document)
    async with api.db.acquire() as conn:
        await queue.record_progress(
            conn, scan_id, step="reading", batch=2, batches=5, budget_limit=None
        )

    came = await _came(api, document)

    assert came["state"] == "running"
    assert (came["step"], came["batch"], came["batches"]) == ("reading", 2, 5)


async def test_a_search_that_found_nothing_says_none(api):
    document = await _document(api)
    await _found(api, document)

    came = await _came(api, document)

    assert (came["state"], came["found"], came["waiting"]) == ("done", 0, 0)


async def test_a_finished_search_counts_what_it_found_and_what_waits_for_review(api):
    document = await _document(api)
    first, _second, _third = await _found(
        api, document, _candidate("test"), _candidate("probe"), _candidate("result")
    )
    await _decide(api, first, queue.ACCEPTED, await _term(api, "test"))

    came = await _came(api, document)

    assert (came["state"], came["found"], came["waiting"]) == ("done", 3, 2)
    async with api.db.acquire() as conn:
        counts = await queue.draft_counts(conn)
    # The count is the review queue's own, for the scan its link opens.
    assert counts[came["scan_id"]][queue.DRAFT] == came["waiting"]


async def test_a_failed_search_says_why_and_keeps_what_the_last_finished_one_found(api):
    document = await _document(api)
    await _found(api, document, _candidate("test"))
    failing = await _start(api, document)
    async with api.db.acquire() as conn:
        await queue.fail_scan(conn, failing, "The model refused the call.")

    came = await _came(api, document)

    assert (came["state"], came["reason"]) == ("failed", "The model refused the call.")
    assert [t["name"] for t in came["terms"]] == ["test"]
    assert came["scan_id"] != failing


async def test_a_search_that_was_not_run_says_why_until_one_starts(api):
    document = await _document(api)
    await _found(api, document, _candidate("test"))
    async with api.db.acquire() as conn:
        await store.set_terms_note(conn, document, "No model is configured.")

    refused = await _came(api, document)
    assert (refused["state"], refused["reason"]) == ("not_run", "No model is configured.")
    assert [t["name"] for t in refused["terms"]] == ["test"]

    await _start(api, document)
    again = await _came(api, document)
    assert (again["state"], again["reason"]) == ("running", None)


# -- the terms found -------------------------------------------------------------------------------


async def test_each_term_found_is_listed_with_its_state(api):
    document = await _document(api)
    test, client, revenue = [await _term(api, n) for n in ("test", "client", "revenue")]
    accepted, same, other, _new, _known, rejected = await _found(
        api,
        document,
        _candidate("test"),
        _candidate("Clients"),
        _candidate("customer"),
        _candidate("probe"),
        _candidate("revenue", revenue),
        _candidate("result"),
    )
    await _decide(api, accepted, queue.ACCEPTED, test)
    await _decide(api, same, queue.MERGED, client)
    await _decide(api, other, queue.MERGED, client)
    await _decide(api, rejected, queue.REJECTED, None)

    came = await _came(api, document)

    listed = {t["name"]: (t["state"], t["term_id"], t["term"]) for t in came["terms"]}
    assert listed == {
        "test": ("in_ontology", test, "test"),
        "Clients": ("in_ontology", client, "client"),
        "customer": ("other_name", client, "client"),
        "probe": ("waiting", None, None),
        "revenue": ("in_ontology", revenue, "revenue"),
    }
    # Only what waits for review links there.
    assert {t["name"] for t in came["terms"] if t["draft_id"] is not None} == {"probe", "revenue"}


async def test_no_term_the_reader_may_not_read_is_named(api):
    document = await _document(api)
    secret = await _term(api, "secret name", domain="risk")
    merged, _waiting = await _found(
        api, document, _candidate("codeword"), _candidate("probe", secret)
    )
    await _decide(api, merged, queue.MERGED, secret)

    api.scope = frozenset({"sales"})
    came = await _came(api, document)

    # The one merged into it is not listed; the one that matches it waits, without naming it.
    assert [(t["name"], t["state"], t["term_id"]) for t in came["terms"]] == [
        ("probe", "waiting", None)
    ]
    assert "secret name" not in json.dumps(came)
    assert "codeword" not in json.dumps(came)

    api.scope = None
    assert {t["term"] for t in (await _came(api, document))["terms"]} == {"secret name"}


async def test_a_search_of_domains_the_reader_may_not_read_is_not_told(api):
    document = await _document(api)
    await _found(api, document, _candidate("codeword"), domains=("risk",))

    api.scope = frozenset({"sales"})
    came = await _came(api, document)

    assert (came["state"], came["found"], list(came["terms"])) == ("not_run", 0, [])


async def test_a_document_the_reader_may_not_read_is_not_there(api):
    document = await _document(api)
    api.scope = frozenset({"risk"})

    with pytest.raises(ApiError) as refused:
        await _came(api, document)
    assert refused.value.status_code == 404


# -- a word the document explains is its vocabulary ------------------------------------------------

P = [
    scan.Passage(0, "Test", None, "A test helps probe valid results."),
    scan.Passage(1, "Where", None, "Leave the test in the office."),
]


def _mention(passage: int, name: str, quote: str, **said: Any) -> dict:
    return {
        "passage": passage,
        "name": name,
        "category": "business concept",
        "everyday": True,
        "explained": False,
        "sense": "s",
        "quote": quote,
        "explicit": False,
        "variants": [],
        **said,
    }


def _read(*mentions: dict) -> tuple[list[str], scan.LeftOut]:
    left_out = scan.LeftOut()
    found = scan.read_mentions(json.dumps({"mentions": list(mentions)}), P, 0, left_out)
    return [m.name for m in found], left_out


def test_an_everyday_word_is_kept_when_explained_and_counted_out_when_only_used():
    names, left_out = _read(
        _mention(0, "test", P[0].text, explained=True),
        _mention(1, "office", P[1].text),
        _mention(1, "probe", P[1].text, everyday=False),
        _mention(0, "result", P[0].text, explicit=True),
    )
    assert names == ["test", "probe", "result"]
    assert left_out.as_dict() == {**scan.LeftOut().as_dict(), "everyday": 1}


@pytest.mark.parametrize("missing", ["everyday", "explained"])
def test_a_mention_that_does_not_say_whether_it_is_explained_is_malformed(missing):
    said = _mention(0, "test", P[0].text)
    del said[missing]
    names, left_out = _read(said)
    assert (names, left_out.malformed) == ([], 1)


def test_the_prompt_asks_for_a_word_a_passage_explains_however_everyday():
    prompt = scan.extraction_prompt("test", P)
    assert "a word or phrase that a passage explains is the document's vocabulary" in prompt
    assert '"everyday"' in prompt
    assert '"explained"' in prompt
    schema = scan.MENTIONS.schema["properties"]["mentions"]["items"]
    assert {"everyday", "explained"} <= set(schema["required"])
