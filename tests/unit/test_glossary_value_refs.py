# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8c51a7-9d24-4b6f-a0e3-5c71f2d84b19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2385 (amended 2026-12-08, A TERM BINDS A COLUMN AT A VALUE): a value ref binds a term to one
value of a column. It is accepted only when the column is bound, whole, to a term the value term
is VALID_VALUE_OF; one term per column value. Grounding counts it as data for its term. Value refs
are bound and unbound through the glossary API; the whole-column refs are unchanged.
"""

# Requirements: REQ-2385

from __future__ import annotations

import types
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

import pytest
from sqlalchemy import insert, select

if TYPE_CHECKING:
    from fastapi import Request

from provisa.api.admin import glossary_router
from provisa.api.admin import reference_library_router as library_api
from provisa.api.errors import ApiError
from provisa.api.metadata_export.builder import _published_value_terms
from provisa.core.env_deploy import _decompose, _existing_ids, _roles_after
from provisa.core.env_merge import requirements
from provisa.core.env_project import project
from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    registered_tables,
    sources,
)
from tests.unit.gate_identity import serve_every_column

SCHEMA = "org_default"


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which columns a caller may read is REQ-2152's own tests."""
    serve_every_column(monkeypatch)


def _request(body: dict | None = None) -> "Request":
    fake = types.SimpleNamespace(
        headers={},
        state=types.SimpleNamespace(
            identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
            active_org_id="acme",
        ),
    )

    async def _json():
        return body

    cast(Any, fake).json = _json
    return cast("Request", fake)


async def _embed_terms(org_id: str) -> None:
    return None


@asynccontextmanager
async def _surface(control_plane, monkeypatch):
    """accounts(id, status) in ``sales``, status bound whole to account status; the terms
    Lifecycle, Inactive and Active."""
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values(id="sales", description=""))
        c.execute(insert(sources).values(id="__derived__", type="derived"))
    db = control_plane.org()
    notified: list[str] = []

    async def _pool():
        return db

    async def _notify(org_id: str, reason: str) -> None:
        notified.append(reason)

    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_notify", _notify)
    monkeypatch.setattr(library_api, "embed_terms", _embed_terms)
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_glossary_rw", lambda request: None)
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)
    monkeypatch.setattr(glossary_router, "_curate_authority", lambda request: None)
    monkeypatch.setattr(glossary_router, "_is_org_curator", lambda request: False)
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await table_repo.upsert(
            conn,
            Table(
                source_id="__derived__",
                domain_id="sales",
                schema_name="s",
                table_name="accounts",
                columns=[
                    Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
                    Column(name="status", data_type="text", visible_to=[]),
                ],
                view_sql="SELECT 1",
            ),
        )
        ids["accounts"] = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "accounts")
            )
        ).scalar_one()
        # The table's sync binds status, whole, to the term it derives: account status.
        ids["Account Status"] = (
            await conn.execute_core(
                select(glossary_term_refs.c.term_id).where(
                    (glossary_term_refs.c.table_id == ids["accounts"])
                    & (glossary_term_refs.c.column_name == "status")
                )
            )
        ).scalar_one()
        for name in ("Lifecycle", "Inactive", "Active"):
            ids[name] = await glossary_repo.create_abstract_term(conn, name, domains={"sales"})
    yield db, ids, notified


async def _bind(ids: dict[str, int], term: str, value: str) -> dict:
    return await glossary_router.bind_term_value(
        _request({"table_id": ids["accounts"], "column_name": "status", "value": value}),
        ids[term],
    )


async def _unbind(ids: dict[str, int], term: str, value: str) -> dict:
    return await glossary_router.unbind_term_value(
        _request(), ids[term], table_id=ids["accounts"], column_name="status", value=value
    )


@pytest.mark.asyncio
async def test_binding_a_valid_value_grounds_it_and_unbinding_ungrounds_it(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, notified):
        async with db.acquire() as conn:
            await glossary_repo.add_edge(
                conn, ids["Inactive"], ids["Account Status"], "VALID_VALUE_OF"
            )
            assert ids["Inactive"] not in await glossary_repo.grounded_ids(conn)
        assert await _bind(ids, "Inactive", "inactive") == {
            "ok": True,
            "term_id": ids["Inactive"],
            "table_id": ids["accounts"],
            "column_name": "status",
            "value": "inactive",
        }
        async with db.acquire() as conn:
            assert ids["Inactive"] in await glossary_repo.grounded_ids(conn)
            assert (await glossary_repo.grounding(conn))[ids["Inactive"]] == "grounded"
        listed = await glossary_router.list_term_values(_request(), ids["Inactive"])
        assert [(v["table_name"], v["column_name"], v["value"]) for v in listed] == [
            ("accounts", "status", "inactive")
        ]
        # The whole-column ref is unchanged by the value ref.
        async with db.acquire() as conn:
            whole = (
                await conn.execute_core(
                    select(glossary_term_refs.c.term_id).where(
                        (glossary_term_refs.c.table_id == ids["accounts"])
                        & (glossary_term_refs.c.column_name == "status")
                    )
                )
            ).scalar_one()
            assert whole == ids["Account Status"]
        assert await _unbind(ids, "Inactive", "inactive") == {"ok": True}
        async with db.acquire() as conn:
            assert ids["Inactive"] not in await glossary_repo.grounded_ids(conn)
        assert await glossary_router.list_term_values(_request(), ids["Inactive"]) == []
        with pytest.raises(ApiError) as err:
            await _unbind(ids, "Inactive", "inactive")
        assert (err.value.status_code, err.value.code) == (404, "glossary.value_ref_not_found")
        assert notified == ["ontology value bound", "ontology value unbound"]


@pytest.mark.asyncio
async def test_a_column_not_bound_whole_to_the_parent_is_refused(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, notified):
        async with db.acquire() as conn:
            await glossary_repo.add_edge(conn, ids["Inactive"], ids["Lifecycle"], "VALID_VALUE_OF")
        # status is bound whole to account status, not to Lifecycle, the term Inactive is a value of.
        with pytest.raises(ApiError) as err:
            await _bind(ids, "Inactive", "inactive")
        assert (err.value.status_code, err.value.code) == (409, "glossary.not_valid_value_of")
        assert err.value.params == {
            "term": "inactive",
            "column_term": "account status",
            "column": "status",
        }
        # With no whole-column ref at all, the refusal names the unbound column.
        async with db.acquire() as conn:
            await conn.execute_core(
                glossary_term_refs.delete().where(glossary_term_refs.c.table_id == ids["accounts"])
            )
        with pytest.raises(ApiError) as err:
            await _bind(ids, "Inactive", "inactive")
        assert (err.value.status_code, err.value.code) == (409, "glossary.value_column_not_bound")
        assert err.value.params == {"table": "__derived__.s.accounts", "column": "status"}
        async with db.acquire() as conn:
            assert ids["Inactive"] not in await glossary_repo.grounded_ids(conn)
        assert notified == []


@pytest.mark.asyncio
async def test_a_missing_valid_value_edge_is_refused(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        with pytest.raises(ApiError) as err:
            await _bind(ids, "Inactive", "inactive")
        assert (err.value.status_code, err.value.code) == (409, "glossary.not_valid_value_of")
        assert err.value.params == {
            "term": "inactive",
            "column_term": "account status",
            "column": "status",
        }
        # Another edge type is no VALID_VALUE_OF.
        async with db.acquire() as conn:
            await glossary_repo.add_edge(conn, ids["Inactive"], ids["Account Status"], "KIND_OF")
        with pytest.raises(ApiError) as err:
            await _bind(ids, "Inactive", "inactive")
        assert err.value.code == "glossary.not_valid_value_of"


@pytest.mark.asyncio
async def test_a_second_term_at_the_same_value_is_refused(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            for term in ("Inactive", "Active"):
                await glossary_repo.add_edge(
                    conn, ids[term], ids["Account Status"], "VALID_VALUE_OF"
                )
        await _bind(ids, "Inactive", "inactive")
        # The same term again changes nothing.
        await _bind(ids, "Inactive", "inactive")
        with pytest.raises(ApiError) as err:
            await _bind(ids, "Active", "inactive")
        assert (err.value.status_code, err.value.code) == (409, "glossary.value_already_bound")
        assert err.value.params == {
            "column": "status",
            "value": "inactive",
            "term_id": ids["Inactive"],
            "term_name": "inactive",
        }
        # Another value of the same column is free for another term.
        await _bind(ids, "Active", "active")
        async with db.acquire() as conn:
            assert {ids["Inactive"], ids["Active"]} <= await glossary_repo.grounded_ids(conn)


@pytest.mark.asyncio
async def test_a_missing_term_or_column_is_404(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, _notified):
        with pytest.raises(ApiError) as err:
            await glossary_router.bind_term_value(
                _request({"table_id": ids["accounts"], "column_name": "status", "value": "x"}),
                999999,
            )
        assert (err.value.status_code, err.value.code) == (404, "glossary.term_not_found")
        with pytest.raises(ApiError) as err:
            await glossary_router.bind_term_value(
                _request({"table_id": 999999, "column_name": "status", "value": "x"}),
                ids["Inactive"],
            )
        assert (err.value.status_code, err.value.code) == (404, "glossary.ref_not_found")


def test_listing_is_gated_on_read_and_binding_on_rw():
    from tests.unit.test_glossary_rights import _endpoint_gates

    gates = _endpoint_gates()
    assert gates["GET /terms/{term_id}/values"] == "glossary_read"
    assert gates["POST /terms/{term_id}/values"] == "glossary_rw"
    assert gates["DELETE /terms/{term_id}/values"] == "glossary_rw"


@pytest.mark.asyncio
async def test_the_meta_terms_view_counts_a_value_ref_as_grounding(control_plane, monkeypatch):
    from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS

    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            await glossary_repo.add_edge(
                conn, ids["Inactive"], ids["Account Status"], "VALID_VALUE_OF"
            )
        await _bind(ids, "Inactive", "inactive")
        async with db.acquire() as conn:
            for name in ("_domains", "_terms"):
                await conn.execute(ONTOLOGY_TABLE_VIEWS[name])
            rows = await conn.fetch(
                "SELECT name, grounding FROM _terms_ontology"
                " WHERE name IN ('active', 'inactive') ORDER BY name"
            )
        assert [tuple(r) for r in rows] == [
            ("active", "not_grounded"),
            ("inactive", "grounded"),
        ]


@pytest.mark.asyncio
async def test_an_environment_tree_carries_a_value_ref_and_deploys_it_back(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            await glossary_repo.add_edge(
                conn, ids["Inactive"], ids["Account Status"], "VALID_VALUE_OF"
            )
        await _bind(ids, "Inactive", "inactive")
        async with db.acquire() as conn:
            tree = await project(conn, SCHEMA)
            existing = await _existing_ids(conn, SCHEMA)
            roles = await _roles_after(conn, SCHEMA, tree)
        [path] = [p for p, b in tree.items() if b.get("table_name") == "accounts"]
        term_path = next(p for p, b in tree.items() if b.get("name") == "inactive")
        assert tree[path]["glossary_values"] == [
            {"column_name": "status", "value": "inactive", "term": term_path}
        ]
        assert term_path in requirements(path, tree[path], tree)
        rows = _decompose(tree, existing, roles)
        assert rows["glossary_term_value_refs"] == [
            {
                "table_id": ids["accounts"],
                "column_name": "status",
                "value": "inactive",
                "term_id": ids["Inactive"],
            }
        ]


def test_the_export_roots_a_value_term_only_by_a_published_column():
    from provisa.api.metadata_export.refs import column_ref

    table = Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="s",
        table_name="accounts",
        columns=[Column(name="status", data_type="text", visible_to=[])],
        view_sql="SELECT 1",
    )
    glossary = {
        "value_refs": [
            {
                "term_id": 7,
                "column_name": "status",
                "value": "inactive",
                "source_id": "__derived__",
                "schema_name": "s",
                "table_name": "accounts",
            }
        ]
    }
    published = {column_ref(table, "status").parts}
    assert _published_value_terms(glossary, [table], published) == {7}
    # Its column withheld, the value ref roots nothing.
    assert _published_value_terms(glossary, [table], set()) == set()
