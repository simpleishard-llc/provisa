# Copyright (c) 2026 Kenneth Stott
# Canary: 0d5b7e2a-9c41-4f63-8a1e-3b6f2c9d7e15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: library documents and their sections are data -- each domain a kept document relates
to owns a documents table and a sections table, materialized views of the library's system tables,
read as tables of that domain alone; a change to a document refreshes that document's rows in the
union of its domains before and after, and nothing else; relating a document to a domain, or
taking it out of one, needs the table registration right there."""

# Requirements: REQ-2282

from __future__ import annotations

import base64
import re
import types
from typing import Any, cast

import duckdb
import pytest
from fastapi import Request
from sqlalchemy import insert, select

from provisa.api import _meta_views
from provisa.api.admin import reference_library_router as router
from provisa.api.admin import term_finding_router as finding
from provisa.api.errors import ApiError
from provisa.compiler.stage2 import GovernanceContext
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import domains, registered_tables, sources
from provisa.mv.view_read import semantic_statement, statement_as_read
from provisa.reference_library import domain_tables, library

SCHEMA = "org_default"
VOCABULARY = ("client", "account", "bank", "party", "payment", "settle")


async def _embed(texts: list[str]) -> list[list[float]]:
    out = []
    for t in texts:
        words = re.findall(r"[a-z]+", t.lower())
        out.append([float(sum(w.startswith(v) for w in words)) + 0.01 for v in VOCABULARY])
    return out


EMBEDDER = library.Embedder(model="test-embed", embed=_embed)


def _request(*acting: str) -> Request:
    return cast(
        "Request",
        types.SimpleNamespace(
            state=types.SimpleNamespace(
                identity=types.SimpleNamespace(
                    user_id="alice",
                    roles=list(acting),
                    acting_roles=list(acting),
                    env_capabilities=set(),
                ),
                active_org_id="default",
            )
        ),
    )


def _upload(name: str, text: str, doms: list[str]) -> dict:
    return {
        "file_name": name,
        "content_b64": base64.b64encode(text.encode()).decode(),
        "domains": doms,
    }


@pytest.fixture
def db(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        for d in ("a", "b", "c", "d"):
            c.execute(insert(domains).values(id=d, description=""))
        c.execute(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))
        # The system tables the domain tables are defined over (seeded with meta's views).
        c.exec_driver_sql(_meta_views._library_documents_sql())
        c.exec_driver_sql(_meta_views._library_sections_sql())
    return control_plane.org()


@pytest.fixture
def api(db, monkeypatch):
    """The library API with its background work held, and the refreshes it asks for recorded."""
    jobs: list[Any] = []
    refreshes: list[tuple[int, set[str]]] = []
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(finding, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_acting_role", lambda request: "steward")
    monkeypatch.setattr(router, "_launch", jobs.append)

    async def embedder():
        return EMBEDDER

    monkeypatch.setattr(router, "_embedder", embedder)

    async def no_terms(pool, document, role, started_by):
        return None

    monkeypatch.setattr(finding, "find_terms_in", no_terms)

    async def refresh(document_id, before):
        refreshes.append((document_id, set(before)))

    monkeypatch.setattr(domain_tables, "refresh_document", refresh)
    yield types.SimpleNamespace(db=db, jobs=jobs, refreshes=refreshes)
    for job in jobs:
        job.close()


def _rights(monkeypatch, domain_access: list[str]) -> None:
    """A role ``steward`` carrying the table registration right in ``domain_access``."""
    import provisa.api.app as app

    roles = {
        "steward": {
            "id": "steward",
            "capabilities": ["table_registration", "glossary_rw"],
            "domain_access": domain_access,
        }
    }
    monkeypatch.setattr(app, "state", types.SimpleNamespace(roles=roles))


async def _add(api, name: str, text: str, doms: list[str], monkeypatch) -> int:
    _rights(monkeypatch, ["*"])
    added = await router.add_document(_upload(name, text, doms), _request("steward"))
    while api.jobs:
        await api.jobs.pop(0)
    return added["id"]


POLICY = "# Client policy\n\nA Client holds an account.\n\n# Payments\n\nA payment settles.\n"
OTHER = "# Other policy\n\nA party pays.\n"


# -- the rights ---------------------------------------------------------------------------------


async def test_moving_out_of_a_domain_needs_the_right_there(api, monkeypatch):
    doc = await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    _rights(monkeypatch, ["a", "c"])
    with pytest.raises(ApiError) as refused:
        await router.change_document(doc, {"domains": ["c"]}, _request("steward"))
    assert refused.value.status_code == 403
    assert "'b'" in str(refused.value.detail)
    async with api.db.acquire() as conn:
        assert await domain_tables.document_domains(conn, doc) == {"a", "b"}


async def test_moving_between_domains_held_needs_no_other_right(api, monkeypatch):
    doc = await _add(api, "policy.md", POLICY, ["a"], monkeypatch)
    _rights(monkeypatch, ["a", "c"])
    await router.change_document(doc, {"domains": ["c"]}, _request("steward"))
    async with api.db.acquire() as conn:
        assert await domain_tables.document_domains(conn, doc) == {"c"}
    assert api.refreshes[-1] == (doc, {"a"})


async def test_a_domain_the_document_stays_in_needs_no_right(api, monkeypatch):
    doc = await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    _rights(monkeypatch, ["a", "c"])  # not b, which it stays in
    await router.change_document(doc, {"domains": ["b", "c"]}, _request("steward"))
    async with api.db.acquire() as conn:
        assert await domain_tables.document_domains(conn, doc) == {"b", "c"}


async def test_adding_to_a_domain_without_the_right_is_refused_by_name(api, monkeypatch):
    _rights(monkeypatch, ["a"])
    with pytest.raises(ApiError) as refused:
        await router.add_document(_upload("policy.md", POLICY, ["a", "d"]), _request("steward"))
    assert "'d'" in str(refused.value.detail)


async def test_the_picker_is_offered_the_domains_holding_the_right(api, monkeypatch):
    _rights(monkeypatch, ["a", "c"])
    offered = await router.writable_domains(_request("steward"))
    assert offered == {"domains": ["a", "c"], "whole_org": False}


# -- the per-document refresh -------------------------------------------------------------------


class _Store:
    """The stored tables, each a DuckDB table, written by the refresh's statements."""

    def __init__(self) -> None:
        self.db = duckdb.connect()
        self.run_sql: list[str] = []

    def build(self, kind: str, domain: str) -> Any:
        name = f'"{kind}_{domain}"'
        columns = (
            domain_tables.DOCUMENT_COLUMNS
            if kind == domain_tables.DOCUMENTS
            else domain_tables.SECTION_COLUMNS
        )
        types_ = {"integer": "INTEGER", "varchar": "VARCHAR", "timestamp": "TIMESTAMPTZ"}
        self.db.execute(
            f"CREATE TABLE {name} ({', '.join(f'{c} {types_[t]}' for c, t in columns)})"
        )
        return types.SimpleNamespace(stored_ref=lambda: name)

    async def built(self, mv: Any) -> bool:
        return True

    async def run(self, sql: str) -> None:
        self.run_sql.append(sql)
        self.db.execute(sql)

    def ids(self, kind: str, domain: str) -> list[int]:
        key = "id" if kind == domain_tables.DOCUMENTS else "document_id"
        rows = self.db.execute(f'SELECT DISTINCT {key} FROM "{kind}_{domain}" ORDER BY 1')
        return [r[0] for r in rows.fetchall()]


async def _fill(conn, store: _Store, builds: dict, doc: int, domains_: set[str]) -> None:
    await domain_tables.apply(
        conn, doc, domains_, builds=lambda k, d: builds.get((k, d)), store=store
    )


async def test_a_move_refreshes_only_that_document_in_the_domains_it_leaves_keeps_and_joins(
    api, monkeypatch
):
    moved = await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    other = await _add(api, "other.md", OTHER, ["a", "b"], monkeypatch)
    store = _Store()
    builds = {
        (k, d): store.build(k, d)
        for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS)
        for d in ("a", "b", "c", "d")
    }
    async with api.db.acquire() as conn:
        await _fill(conn, store, builds, moved, {"a", "b"})
        await _fill(conn, store, builds, other, {"a", "b"})
        for kind in (domain_tables.DOCUMENTS, domain_tables.SECTIONS):
            assert store.ids(kind, "a") == sorted([moved, other])
        store.run_sql.clear()

        await library.set_domains(conn, moved, ["b", "c"])
        steps = await domain_tables.apply(
            conn, moved, {"a", "b"}, builds=lambda k, d: builds.get((k, d)), store=store
        )

    assert steps == [
        domain_tables.Step("a", False),
        domain_tables.Step("b", True),
        domain_tables.Step("c", True),
    ]
    for kind in (domain_tables.DOCUMENTS, domain_tables.SECTIONS):
        assert store.ids(kind, "a") == [other]  # deleted from a
        assert store.ids(kind, "b") == sorted([moved, other])  # kept in b
        assert store.ids(kind, "c") == [moved]  # added to c
        assert store.ids(kind, "d") == []  # never touched
    # Every statement is keyed by the moved document alone: no other document's rows are touched.
    for sql in store.run_sql:
        if sql.startswith("DELETE"):
            assert sql.endswith(f"= {moved}")
    assert not any(
        '"library_documents_d"' in s or '"library_sections_d"' in s for s in store.run_sql
    )


async def test_sections_carry_their_heading_body_and_content_fingerprint(api, monkeypatch):
    doc = await _add(api, "policy.md", POLICY, ["a"], monkeypatch)
    store = _Store()
    builds = {
        (k, "a"): store.build(k, "a") for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS)
    }
    async with api.db.acquire() as conn:
        await _fill(conn, store, builds, doc, {"a"})
    rows = store.db.execute(
        'SELECT ordinal, heading, body, content_sha256 FROM "library_sections_a" ORDER BY ordinal'
    ).fetchall()
    from provisa.reference_library.citations import text_hash

    assert [(r[0], r[1]) for r in rows] == [(0, "Client policy"), (1, "Payments")]
    assert "A Client holds an account." in rows[0][2]
    assert rows[0][3] == text_hash(rows[0][2])


async def test_a_proposed_document_is_in_no_domain_table(api, monkeypatch):
    doc = await _add(api, "policy.md", POLICY, ["a"], monkeypatch)
    store = _Store()
    builds = {
        (k, "a"): store.build(k, "a") for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS)
    }
    async with api.db.acquire() as conn:
        await _fill(conn, store, builds, doc, {"a"})
        from provisa.reference_library import store as lib_store

        await lib_store.set_status(conn, doc, lib_store.PROPOSED)
        await _fill(conn, store, builds, doc, {"a"})
    assert store.ids(domain_tables.DOCUMENTS, "a") == []
    assert store.ids(domain_tables.SECTIONS, "a") == []


def test_a_whole_org_document_relates_to_every_data_domain():
    assert domain_tables.reached(["*"], {"a", "b"}) == {"a", "b"}
    assert domain_tables.reached(["a", "x"], {"a", "b"}) == {"a"}


# -- the registrations --------------------------------------------------------------------------


async def test_each_related_domain_owns_a_documents_and_a_sections_table(api, monkeypatch):
    doc = await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    async with api.db.acquire() as conn:
        assert await domain_tables.sync(conn)
        held = await domain_tables._registered(conn)
        assert set(held) == {
            (k, d) for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS) for d in ("a", "b")
        }
        assert not await domain_tables.sync(conn)  # nothing to change

        await library.set_domains(conn, doc, ["b"])
        assert await domain_tables.sync(conn)
        assert {d for _, d in await domain_tables._registered(conn)} == {"b"}
        rows = (
            await conn.execute_core(
                select(registered_tables.c.domain_id, registered_tables.c.alias).where(
                    registered_tables.c.source_id == DERIVED_SOURCE_ID
                )
            )
        ).all()
    assert sorted((r.domain_id, r.alias) for r in rows) == [
        ("b", "b_library_documents"),
        ("b", "b_library_sections"),
    ]


def test_a_persons_view_of_the_same_name_is_not_owned():
    row = {
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": domain_tables.VIEW_SCHEMA,
        "domain_id": "a",
        "table_name": domain_tables.table_name(domain_tables.DOCUMENTS, "a"),
        "view_sql": domain_tables.view_sql(domain_tables.DOCUMENTS, "a"),
    }
    assert domain_tables.owned_kind(row) == domain_tables.DOCUMENTS
    assert domain_tables.owned_kind({**row, "view_sql": "SELECT 1 AS id"}) is None
    assert domain_tables.owned_kind({**row, "domain_id": "b"}) is None


# -- the read: the domain's own rules alone -----------------------------------------------------

_VIEW = "views.library_sections__a"
_DEFINITION = domain_tables.view_sql(domain_tables.SECTIONS, "a")


def _state(owned: bool) -> Any:
    mv = types.SimpleNamespace(
        semantic_sql=_DEFINITION, region=None, enabled=True, target_table="mv_x"
    )
    return types.SimpleNamespace(
        mv_registry={"view-library_sections__a": mv},
        tables=[],
        role_build_inputs={"withdrawn_tables": []},
        stored_view_reads={_VIEW},
        owned_view_reads={_VIEW} if owned else set(),
        bitemporal_view_reads={},
    )


def _reader() -> GovernanceContext:
    """A reader of domain a's sections table who reaches nothing of meta."""
    gov = GovernanceContext()
    gov.table_map = {
        _VIEW: 7,
        "library_sections__a": 7,
        "meta.library_sections": 1,
        "meta.library_documents": 2,
    }
    gov.all_columns = {7: [("body", "varchar")], 1: [("body", "varchar")], 2: [("id", "int")]}
    gov.visible_columns = {7: None, 1: frozenset(), 2: frozenset()}
    return gov


def test_an_owned_table_is_read_as_the_domains_table_with_nothing_of_meta_judged():
    stored = {_VIEW: 'SELECT * FROM "store"."mv_library_sections__a"'}
    governed, validated = semantic_statement(
        "SELECT body FROM library_sections__a", stored, _state(owned=True), _reader()
    )
    assert "meta." not in governed and "meta." not in validated
    touched = statement_as_read(
        "SELECT body FROM library_sections__a", stored, _state(owned=True), _reader()
    )
    assert "meta." not in touched


def test_a_stored_view_not_owned_is_judged_on_what_it_reads():
    stored = {_VIEW: 'SELECT * FROM "store"."mv_library_sections__a"'}
    _governed, validated = semantic_statement(
        "SELECT body FROM library_sections__a", stored, _state(owned=False), _reader()
    )
    assert "meta.library_sections" in validated


# -- a move across stewards: a request to the org admins ----------------------------------------


async def test_a_move_the_steward_may_not_make_is_requested_and_an_org_admin_applies_it(
    api, monkeypatch
):
    import provisa.api.app as app
    from provisa.api.admin import creation_requests_router as requests_router
    from provisa.api.admin import request_queue

    doc = await _add(api, "policy.md", POLICY, ["a"], monkeypatch)
    roles = {
        "steward": {
            "id": "steward",
            "capabilities": ["table_registration", "glossary_rw"],
            "domain_access": ["a"],
        },
        "org_admin": {
            "id": "org_admin",
            "capabilities": ["table_registration", "glossary_rw", "org_settings"],
            "domain_access": ["*"],
        },
    }
    monkeypatch.setattr(
        app, "state", types.SimpleNamespace(roles=roles, model_db=api.db, org_registry={})
    )

    async def unnotified(*args, **kwargs):
        return None

    monkeypatch.setattr(request_queue, "_notify", unnotified)
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org("default")
    try:
        # The steward of a alone may not take the document out of a into b...
        with pytest.raises(ApiError) as refused:
            await router.change_document(doc, {"domains": ["b"]}, _request("steward"))
        assert "'b'" in str(refused.value.detail)
        # ...so asks the org admins, naming the new domain set.
        raised = await router.request_domains(doc, {"domains": ["b"]}, _request("steward"))
        admin = _request("org_admin")
        admin.state.identity.user_id = "olga"
        decided = await requests_router._approve(raised["id"], admin)
    finally:
        reset_current_org(token)
    assert decided["status"] == "executed"
    async with api.db.acquire() as conn:
        assert await domain_tables.document_domains(conn, doc) == {"b"}
    assert api.refreshes[-1] == (doc, {"a"})  # the same document, refreshed from {a}
