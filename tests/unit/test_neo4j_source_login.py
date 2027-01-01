# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c9a37-8d24-4b16-a7f2-31c6d9b80e4f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A neo4j source is read with the login it holds (REQ-295), whichever way it was saved, and the
login is stored as entered: a reference stays one, resolved at each call. A login Neo4j does not
take is refused in words that name the source and nothing of the login. The same paths against a
Neo4j that requires a login: tests/integration/test_neo4j_source_login_e2e.py."""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from provisa.api.admin import _neo4j_registration as reg
from provisa.api.admin import _query_api_registration as qa
from provisa.api_source.models import ApiColumn, ApiColumnType
from provisa.core.auth_models import ApiAuthBasic
from provisa.core.models import Column, Table
from provisa.neo4j.persist import neo4j_auth, neo4j_config_from_source
from provisa.neo4j.refusal import Neo4jLoginRefused
from provisa.neo4j.source import build_endpoint

_TX = "http://h:7474/db/neo4j/tx/commit"
_USER_REF = "${env:NEO4J_LOGIN_USER}"
_PASS_REF = "${env:NEO4J_LOGIN_PASS}"
_PASSWORD = "graph-pw-5b1e77"
_BASIC = "Basic " + base64.b64encode(f"reader:{_PASSWORD}".encode()).decode()
_LOGIN = ApiAuthBasic(username=_USER_REF, password=_PASS_REF)
_CYPHER = "MATCH (a:Adopter) RETURN a.name AS name"
_ANSWER = {"results": [{"columns": ["name"], "data": [{"row": ["Sara"]}]}], "errors": []}
_UNAUTHORIZED = {
    "errors": [
        {
            "code": "Neo.ClientError.Security.Unauthorized",
            "message": "Invalid username or password.",
        }
    ]
}


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    from provisa.core import secrets_providers

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    monkeypatch.setenv("NEO4J_LOGIN_USER", "reader")
    monkeypatch.setenv("NEO4J_LOGIN_PASS", _PASSWORD)


def _row(username: str = "", password: str = "") -> dict:
    return {
        "id": "graph",
        "type": "neo4j",
        "host": "h",
        "port": 7474,
        "database": "neo4j",
        "mapping": {},
        "username": username,
        "password_ref": password,
        "base_url": None,
        "federation_hints": {},
    }


class _Conn:
    """execute_core answers the source's row; what is stored is recorded."""

    def __init__(self, row: dict):
        self._row = row
        self.upserts: list[tuple[str, dict]] = []

    async def execute_core(self, _stmt: Any):
        return SimpleNamespace(fetchone=lambda: SimpleNamespace(_mapping=self._row))

    async def upsert(self, table: Any, values: dict, **_kw: Any) -> None:
        self.upserts.append((table.name, values))


def _read(username: str, password: str):
    """The source and endpoint a table of it is read by."""
    cfg, source = neo4j_config_from_source(
        source_id="graph",
        host="h",
        port=7474,
        database="neo4j",
        base_url=None,
        hints={},
        username=username,
        password=password,
    )
    column = ApiColumn(name="name", type=ApiColumnType.string)
    return source, build_endpoint(cfg, "adopter", _CYPHER, [column])


def test_a_login_is_held_as_entered_and_none_is_none():
    assert neo4j_auth(_USER_REF, _PASS_REF) == _LOGIN
    assert neo4j_auth("", "") is None
    assert neo4j_auth(None, None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login", "sent"), [((_USER_REF, _PASS_REF), _BASIC), (("", ""), None)], ids=["login", "none"]
)
async def test_the_preview_sends_the_login_the_source_holds(login, sent):
    with respx.mock:
        route = respx.post(_TX).mock(return_value=httpx.Response(200, json=_ANSWER))
        out = await reg.preview_neo4j(_Conn(_row(*login)), "graph", _CYPHER)  # type: ignore[arg-type]
    assert out.error is None and out.rows == [{"name": "Sara"}]
    assert route.calls.last.request.headers.get("authorization") == sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login", "said"),
    [
        (
            (_USER_REF, _PASS_REF),
            "Neo4j refused the login of source 'graph': correct it in the source's settings",
        ),
        (
            ("", ""),
            "the Neo4j of source 'graph' asks for a login and the source has none: "
            "add one in the source's settings",
        ),
    ],
    ids=["wrong", "none"],
)
async def test_a_login_not_taken_is_refused_in_plain_words_on_every_read(login, said):
    from provisa.api_source.contract import call_endpoint
    from provisa.api_source.replica_read import replica_source

    source, endpoint = _read(*login)
    built = replica_source(endpoint, source, [("name", "varchar")], table="graph.adopter")
    assert built is not None

    async def _build() -> None:
        async for _batch in built.batches(10):
            pass

    with respx.mock:
        respx.post(_TX).mock(return_value=httpx.Response(401, json=_UNAUTHORIZED))
        out = await reg.preview_neo4j(_Conn(_row(*login)), "graph", _CYPHER)  # type: ignore[arg-type]
        with pytest.raises(Neo4jLoginRefused) as called:
            await call_endpoint(endpoint, source, {})
        with pytest.raises(Neo4jLoginRefused) as copied:
            await _build()
    assert [out.error, str(called.value), str(copied.value)] == [said] * 3


@pytest.mark.asyncio
async def test_a_reference_that_names_nothing_is_the_previews_error(monkeypatch):
    monkeypatch.delenv("NEO4J_LOGIN_PASS")
    out = await reg.preview_neo4j(_Conn(_row(_USER_REF, _PASS_REF)), "graph", _CYPHER)  # type: ignore[arg-type]
    assert out.error == "Environment variable not set: NEO4J_LOGIN_PASS"


async def test_a_login_in_the_orgs_vault_is_resolved_where_the_call_is_made(monkeypatch):
    """No build bound the vault: a statement's own read, and the preview, bind the org's."""
    from provisa.api_source.contract import call_endpoint
    from provisa.core import secrets_store

    @asynccontextmanager
    async def _org_vault() -> AsyncIterator[None]:
        with secrets_store.bound_to_values("default", {"graph_login": _PASSWORD}):
            yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _org_vault)
    login = ("reader", "${secret:graph_login}")
    source, endpoint = _read(*login)
    with respx.mock:
        route = respx.post(_TX).mock(return_value=httpx.Response(200, json=_ANSWER))
        await call_endpoint(endpoint, source, {})
        out = await reg.preview_neo4j(_Conn(_row(*login)), "graph", _CYPHER)  # type: ignore[arg-type]
    assert out.error is None
    assert [c.request.headers["authorization"] for c in route.calls] == [_BASIC] * 2
    assert secrets_store.bound_org_id() is None


@pytest.mark.asyncio
async def test_a_registered_table_is_read_with_the_login_and_only_its_source_row_keeps_it(
    monkeypatch,
):
    from provisa.api.app import state

    monkeypatch.setattr(state, "api_sources", {}, raising=False)
    monkeypatch.setattr(state, "api_endpoints", {}, raising=False)
    conn = _Conn(_row(_USER_REF, _PASS_REF))
    model = Table(
        source_id="graph",
        domain_id="d",
        schema="neo4j",
        table="adopter",
        query_template=_CYPHER,
        columns=[Column(name="name", data_type="text", visible_to=["org_admin"])],
    )
    assert await qa.persist_query_api_registration(conn, model) is None  # type: ignore[arg-type]
    assert state.api_sources["graph"].auth == _LOGIN
    assert dict(conn.upserts)["api_sources"]["auth"] is None
    assert _PASSWORD not in repr(conn.upserts)


@pytest.fixture
async def plane(monkeypatch, control_plane) -> AsyncIterator[Any]:
    """An organisation's model store, bound on the app state the REST router writes through."""
    from provisa.api import org_runtime
    from provisa.api.admin import neo4j_router
    from provisa.api.app import state

    async def _uncounted(*_args: Any) -> None:
        """No model is in force here, so no move is counted against one."""

    db = control_plane.org()
    monkeypatch.setattr(state, "model_db", db)
    monkeypatch.setattr(state, "api_sources", {})
    monkeypatch.setattr(org_runtime, "count_source_moves", _uncounted)
    monkeypatch.setattr(neo4j_router, "require_capability_request", lambda _r, _c: None)
    yield db


async def _loaded(db: Any) -> dict:
    from provisa.api_source.loader import load_api_sources

    async with db.acquire() as conn:
        _, sources = await load_api_sources(conn, {})
    return sources


async def test_a_source_the_router_registers_keeps_its_login_until_registered_without_one(plane):
    from provisa.api.admin import neo4j_router
    from provisa.api.app import state

    async def _register(**login: str) -> dict:
        body = neo4j_router.Neo4jSourceRequest(source_id="graph", host="h", **login)
        return await neo4j_router.register_neo4j_source(body, SimpleNamespace())  # type: ignore[arg-type]

    answer = await _register(username=_USER_REF, password=_PASS_REF)
    assert answer == {"source_id": "graph", "base_url": "http://h:7474"}
    assert state.api_sources["graph"].auth == _LOGIN
    assert (await _loaded(plane))["graph"].auth == _LOGIN

    await _register()
    assert state.api_sources["graph"].auth is None
    assert (await _loaded(plane))["graph"].auth is None


@pytest.mark.parametrize(
    ("login", "held"), [((_USER_REF, _PASS_REF), _LOGIN), (("", ""), None)], ids=["login", "none"]
)
async def test_a_load_reads_the_login_of_the_source_row(plane, login, held):
    from provisa.api_source.persist import persist_api_source
    from provisa.core.models import Source
    from provisa.core.repositories import source as source_repo

    source, _ = _read(*login)
    row = Source(
        id="graph",
        type="neo4j",  # type: ignore[arg-type]
        host="h",
        port=7474,
        database="neo4j",
        username=login[0],
        password=login[1],
    )
    async with plane.acquire() as conn:
        await source_repo.upsert(conn, row)
        await persist_api_source(conn, source)
    assert (await _loaded(plane))["graph"].auth == held
