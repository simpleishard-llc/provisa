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
from sqlglot import exp

from provisa.api import _meta_views
from provisa.api.admin import reference_library_router as router
from provisa.api.admin import term_finding_router as finding
from provisa.api.errors import ApiError
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.stage2 import GovernanceContext
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import domains, registered_tables, sources
from tests.sql_text import statement_tree
from provisa.mv.coordination import record_build
from provisa.mv.view_read import statement_as_read
from tests.sql_text import semantic_statement
from provisa.reference_library import domain_tables, library
from provisa.transpiler.transpile import transpile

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
        return types.SimpleNamespace(
            stored_table=lambda: exp.table_(f"{kind}_{domain}", quoted=True)
        )

    async def built(self, mv: Any) -> bool:
        return True

    async def run(self, statement: exp.Expr) -> None:
        sql = transpile(statement, "duckdb", generated=False)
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
    await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    async with api.db.acquire() as conn:
        assert await domain_tables.sync(conn)
        held = await domain_tables.registered(conn)
        assert set(held) == {
            (k, d) for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS) for d in ("a", "b")
        }
        assert not await domain_tables.sync(conn)  # nothing to change

        rows = (
            await conn.execute_core(
                select(registered_tables.c.domain_id, registered_tables.c.alias).where(
                    registered_tables.c.source_id == DERIVED_SOURCE_ID
                )
            )
        ).all()
    assert sorted((r.domain_id, r.alias) for r in rows) == [
        ("a", "a_library_documents"),
        ("a", "a_library_sections"),
        ("b", "b_library_documents"),
        ("b", "b_library_sections"),
    ]


async def test_each_sections_table_body_carries_natural_language_applied_by_the_system(
    api, monkeypatch
):
    """REQ-2282 (amended 2026-12-01): documents are scanned by the same rule as any prose column,
    so each domain's sections table carries natural_language on its body, applied by the system."""
    from provisa.core.schema_org import tag_assignments

    await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    async with api.db.acquire() as conn:
        assert await domain_tables.sync(conn)
        held = await domain_tables.registered(conn)
        rows = (
            await conn.execute_core(
                select(
                    tag_assignments.c.tag_id,
                    tag_assignments.c.table_id,
                    tag_assignments.c.column_name,
                ).where(tag_assignments.c.base_tag_id == "natural_language")
            )
        ).all()
    assert sorted((r.tag_id, r.table_id, r.column_name) for r in rows) == sorted(
        ("natural_language", held[(domain_tables.SECTIONS, d)], "body") for d in ("a", "b")
    )


async def test_a_domain_whose_last_document_leaves_keeps_its_tables_and_their_rules(
    api, monkeypatch
):
    """Lead decision 2026-11-30: once created, a domain's tables stay registered when its last
    document leaves -- empty, with the masks and row rules its stewards set on them."""
    from provisa.core.schema_org import rls_rules, roles

    doc = await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    async with api.db.acquire() as conn:
        assert await domain_tables.sync(conn)
        held = await domain_tables.registered(conn)
        sections_a = held[(domain_tables.SECTIONS, "a")]
        await conn.execute_core(insert(roles).values(id="a_reader"))
        await conn.execute_core(
            insert(rls_rules).values(
                table_id=sections_a,
                role_id="a_reader",
                filter_expr=b"heading = 'Payments'",
                description="a_reader reads the payments section alone.",
            )
        )

        await library.set_domains(conn, doc, ["b"])  # a's last document leaves it
        assert not await domain_tables.sync(conn)  # nothing added, nothing removed
        assert await domain_tables.registered(conn) == held
        kept = (
            await conn.execute_core(
                select(rls_rules.c.filter_expr).where(rls_rules.c.table_id == sections_a)
            )
        ).all()
        assert [bytes(r.filter_expr) for r in kept] == [b"heading = 'Payments'"]

        # Its rows leave at the document's refresh; its tables stay, empty.
        store = _Store()
        builds = {
            (k, d): store.build(k, d)
            for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS)
            for d in ("a", "b")
        }
        await library.set_domains(conn, doc, ["a", "b"])
        await _fill(conn, store, builds, doc, {"a", "b"})
        await library.set_domains(conn, doc, ["b"])
        await domain_tables.apply(
            conn, doc, {"a", "b"}, builds=lambda k, d: builds.get((k, d)), store=store
        )
    for kind in (domain_tables.DOCUMENTS, domain_tables.SECTIONS):
        assert store.ids(kind, "a") == []
        assert store.ids(kind, "b") == [doc]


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
        view=_VIEW, semantic_sql=_DEFINITION, region=None, enabled=True, target_table="mv_x",
        bitemporal=None, read_sources=frozenset({"pg"}),
    )  # fmt: skip
    return types.SimpleNamespace(
        mv_registry={"view-views.library_sections__a": mv},
        tables=[],
        role_build_inputs={"withdrawn_tables": []},
        stored_view_reads={_VIEW},
        view_context=CompilationContext(),
        owned_view_reads={_VIEW} if owned else set(),
        bitemporal_view_reads={},
        federation_engine=types.SimpleNamespace(dialect="duckdb"),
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
        statement_tree("SELECT body FROM library_sections__a"),
        stored,
        _state(owned=True),
        _reader(),
    )
    assert "meta." not in touched.sql(dialect="postgres")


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
        decided = await requests_router.approve(raised["id"], admin)
    finally:
        reset_current_org(token)
    assert decided["status"] == "executed"
    async with api.db.acquire() as conn:
        assert await domain_tables.document_domains(conn, doc) == {"b"}
    assert api.refreshes[-1] == (doc, {"a"})  # the same document, refreshed from {a}


# -- the builds: one full build when a table is created, never on a cadence ---------------------


@pytest.fixture
def registered(api, monkeypatch):
    """The real registration step of a schema build, over a real registry and the model store:
    the owned tables :func:`domain_tables.sync` registered, as the runtime serves them."""
    import provisa.api.app as appmod
    from provisa.api import app_rebuild
    from provisa.mv.registry import MVRegistry

    monkeypatch.setattr(app_rebuild, "compile_view_sql_to_physical", lambda sql, ctx: sql)
    monkeypatch.setattr(app_rebuild, "lower_mv_to_physical", lambda mv, ctx: None)

    async def _register() -> Any:
        # The state the library calls set (``_rights``), given what a build reads and writes.
        state = appmod.state
        state.mv_registry = MVRegistry()
        state.view_sql_map = {}
        state.bitemporal_view_reads = {}
        state.stored_view_reads = set()
        state.owned_view_reads = set()
        state.federation_engine = types.SimpleNamespace(
            materialize_store_target=lambda org: ("store", "views"),
            engine=types.SimpleNamespace(catalog_qualified=True),
        )
        state.view_context = object()
        state.active_org_id = "default"
        state.tracked_functions = {}
        state.tables = []
        state.model_db = api.db
        state.tenant_db = api.db
        async with api.db.acquire() as conn:
            assert await domain_tables.sync(conn)
            await app_rebuild._register_user_views_in_state(conn, None, [], [])
        return state

    return _register


async def test_no_periodic_full_rebuild_is_scheduled_for_a_domain_table(
    api, registered, monkeypatch
):
    """Lead decision 2026-11-30: the per-document refresh is the design; no weekly (or any)
    full rebuild of a domain's library table is scheduled."""
    from provisa.core.change_signal import is_poll
    from provisa.events.boot import build_processors, register_runtime, specs_from_config
    from provisa.federation.engine import build_duckdb_engine
    from tests.helpers import DsnEngine

    await _add(api, "policy.md", POLICY, ["a"], monkeypatch)
    state = await registered()
    owned = [
        state.mv_registry.get(f"view-views.{domain_tables.table_name(k, 'a')}")
        for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS)
    ]
    assert all(mv is not None for mv in owned)
    assert sorted(state.owned_view_reads) == sorted(f"views.{mv.view_table}" for mv in owned)
    for mv in owned:
        assert mv.freshness_mode == domain_tables.REFRESH_SIGNAL
        assert not is_poll(mv.freshness_mode)

    async def _run_query():
        return []

    specs = specs_from_config(
        sources=[],
        tables=[],
        mvs=owned,
        engine=build_duckdb_engine(),
        engine_runtime=DsnEngine("sqlite://"),
        source_fetch=lambda s, t: None,
        mv_columns=lambda m: [("id", "integer")],
        mv_run_query=lambda m: _run_query,
    )
    assert len(specs) == 2 and all(s.probe_factory is None for s in specs)
    procs = build_processors(
        specs, db=object(), dependents_of=lambda n: [], on_event=lambda *_: None
    )
    jobs: list[str] = []
    scheduler = types.SimpleNamespace(
        add_job=lambda fn, trigger=None, id=None, **kw: jobs.append(id)
    )
    register_runtime(scheduler, db=object(), processors=procs, specs=specs, org_id="default")
    assert not [j for j in jobs if j.startswith("poll:")], jobs


async def test_the_event_loop_makes_no_library_table_its_first_build_would_take_as_built(
    api, registered, monkeypatch
):
    """The banksecrecy demo's library views were never ready (demo-bundles run 49241011688): the
    event loop's wiring made their stored tables, empty, before their first build, which takes a
    table that is there as built. They read as empty in every org opened with a library."""
    import logging

    from provisa.events.app_wiring import _reconcile_mv_store_schemas
    from provisa.events.nodes import view_node

    await _add(api, "policy.md", POLICY, ["a"], monkeypatch)
    state = await registered()
    owned = domain_tables.owned_builds(state)
    assert len(owned) == 2
    made: list[str] = []

    class _Engine:
        async def reconcile_mv_table(self, *, schema, table, columns, pk_columns):
            made.append(table)

    columns = {view_node(mv): [("id", "integer")] for mv in owned}
    await _reconcile_mv_store_schemas(_Engine(), owned, columns, logging.getLogger(__name__))
    assert made == []


async def test_a_table_an_earlier_process_built_is_fresh_and_an_unrecorded_one_is_built(
    api, registered, monkeypatch
):
    """A library table has no refresh cadence, so a runtime that finds it built says so: nothing
    later would, and it was listed as stale for good. One that is stored with no build recorded
    holds no one's rows, and is built."""
    import provisa.mv.refresh as refresh
    from provisa.mv.models import MVStatus

    await _add(api, "policy.md", POLICY, ["a"], monkeypatch)
    state = await registered()
    [recorded, unrecorded] = domain_tables.owned_builds(state)
    await record_build(api.db, recorded.id, row_count=3)

    class _Stored:
        def __init__(self, engine: Any, purpose: str) -> None:
            pass

        async def built(self, mv: Any) -> bool:
            return True

    ran: list[str] = []

    async def _refresh_mv(engine, mv, registry, **kw):
        ran.append(mv.id)

    monkeypatch.setattr(domain_tables, "OwnedStore", _Stored)
    monkeypatch.setattr(refresh, "refresh_mv", _refresh_mv)

    assert await domain_tables.first_builds(state) == ran == [unrecorded.id]
    assert (recorded.status, recorded.row_count) == (MVStatus.FRESH, 3)
    assert recorded.last_refresh_at is not None


async def test_a_table_is_built_whole_once_when_it_is_first_created(api, registered, monkeypatch):
    import provisa.mv.refresh as refresh

    await _add(api, "policy.md", POLICY, ["a", "b"], monkeypatch)
    state = await registered()
    built = {f"view-views.{domain_tables.table_name(domain_tables.DOCUMENTS, 'a')}"}
    for mv_id in built:
        await record_build(api.db, mv_id, row_count=1)
    ran: list[str] = []

    class _Built:
        def __init__(self, engine: Any, purpose: str) -> None:
            pass

        async def built(self, mv: Any) -> bool:
            return mv.id in built

    async def _refresh_mv(engine, mv, registry, **kw):
        ran.append(mv.id)
        built.add(mv.id)
        await record_build(kw["ledger"], mv.id, row_count=1)

    monkeypatch.setattr(domain_tables, "OwnedStore", _Built)
    monkeypatch.setattr(refresh, "refresh_mv", _refresh_mv)

    first = await domain_tables.first_builds(state)
    # Every owned table not built yet is built whole, and the one already built is not.
    assert (
        sorted(first)
        == sorted(ran)
        == sorted(
            f"view-views.{domain_tables.table_name(k, d)}"
            for k in (domain_tables.DOCUMENTS, domain_tables.SECTIONS)
            for d in ("a", "b")
            if (k, d) != (domain_tables.DOCUMENTS, "a")
        )
    )
    # A later build's pass rebuilds none of them.
    assert await domain_tables.first_builds(state) == []
