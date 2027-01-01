# Copyright (c) 2026 Kenneth Stott
# Canary: 7909eb30-bd6f-4268-a616-2895d079744d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where an API source's tables are read, and its login sent, is what its form says (REQ-295).

A neo4j source whose HTTPS is ticked is called over https on every path. An edit through
updateSource moves every table already registered on the source, for neo4j, sparql and
quickbooks, whose tables are called through an ``api_sources`` row built from the ``sources`` one.
Against a Neo4j: tests/integration/test_neo4j_source_login_e2e.py."""

# Requirements: REQ-295, REQ-297, REQ-2197

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import httpx
import pytest
import respx
from sqlalchemy import select

from provisa.api.admin import _neo4j_registration as reg
from provisa.api.admin import _query_api_registration as qa
from provisa.api.admin.types import SourceInput
from provisa.core.models import Column, Source, Table
from provisa.core.repositories import source as source_repo
from provisa.core.schema_org import domains, sources
from tests.unit.test_landing_ttl_admin import _mutation

_CYPHER = "MATCH (a:Adopter) RETURN a.name AS name"
_ANSWER = {"results": [{"columns": ["name"], "data": [{"row": ["Sara"]}]}], "errors": []}
_NEO4J: dict[str, Any] = {
    "type": "neo4j",
    "host": "old",
    "port": 7474,
    "database": "neo4j",
    "username": "reader",
    "password": "pw-41c7",
}
_SPARQL: dict[str, Any] = {"type": "sparql", "host": "http://old:3030/ds/query"}
_COMPANY: dict[str, Any] = {
    "type": "quickbooks",
    "database": "111",
    "username": "app",
    "password": "app-secret",
    "mapping": {"environment": "sandbox"},
}


class _Pools:
    async def remove(self, source_id: str) -> None:
        return None

    async def add(self, **_kwargs: Any) -> None:
        return None


@pytest.fixture
async def plane(control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.upsert(domains, {"id": "d"}, index_elements=["id"], update_columns=[])
    return db


async def _store(db: Any, **fields: Any) -> None:
    async with db.acquire() as conn:
        await source_repo.upsert(conn, Source(id="s", cache_ttl=60, **fields))


async def _register(db: Any, monkeypatch: Any, query: str = _CYPHER) -> None:
    """Two tables on the source, as registerTable stores their endpoints."""
    from provisa.api.app import state

    monkeypatch.setattr(state, "api_sources", {}, raising=False)
    monkeypatch.setattr(state, "api_endpoints", {}, raising=False)
    async with db.acquire() as conn:
        for name in ("adopter", "keeper"):
            model = Table(
                source_id="s",
                domain_id="d",
                schema="x",
                table=name,
                query_template=query,
                columns=[Column(name="name", data_type="text", visible_to=["org_admin"])],
            )
            assert await qa.persist_query_api_registration(conn, model) is None


async def _edit(db: Any, *, hints: dict[str, str] | None = None, **fields: Any) -> Any:
    @contextlib.asynccontextmanager
    async def _bound():
        yield

    import provisa.api.app as app_mod

    mapping = fields.pop("mapping", None)
    mutation, alone = _mutation(db)
    with (
        alone,
        patch("provisa.api.admin.capabilities.require_capability", return_value=None),
        patch("provisa.core.secrets_store.bound_to_request_org", _bound),
        patch("provisa.quickbooks.token.entered_on_save", AsyncMock()),
        patch.object(type(app_mod.state), "source_pools", PropertyMock(return_value=_Pools())),
    ):
        return await mutation.update_source(
            MagicMock(),
            SourceInput(
                id="s",
                cache_ttl=60,
                mapping_json=json.dumps(mapping) if mapping else None,
                federation_hints_json=json.dumps(hints) if hints else None,
                **fields,
            ),
        )


async def _read_at(db: Any) -> tuple[Any, set[str]]:
    """The source as a load reads it, and every address its tables are called at."""
    from provisa.api_source.loader import load_api_sources

    async with db.acquire() as conn:
        endpoints, loaded = await load_api_sources(conn, {})
    source = loaded["s"]
    assert len(endpoints) == 2
    return source, {source.base_url + e.path for e in endpoints.values()}


async def _row(db: Any) -> dict[str, Any]:
    async with db.acquire() as conn:
        found = (await conn.execute_core(select(sources).where(sources.c.id == "s"))).fetchone()
    return dict(found._mapping)


@pytest.mark.parametrize(
    ("change", "hints", "at"),
    [
        ({"host": "new"}, None, "http://new:7474/db/neo4j/tx/commit"),
        ({"port": 7999}, None, "http://old:7999/db/neo4j/tx/commit"),
        ({"database": "people"}, None, "http://old:7474/db/people/tx/commit"),
        ({}, {"use_https": "true"}, "https://old:7474/db/neo4j/tx/commit"),
    ],
    ids=["host", "port", "database", "https"],
)
async def test_an_edited_neo4j_source_moves_every_table_on_it(
    plane, monkeypatch, change, hints, at
):
    await _store(plane, **_NEO4J)
    await _register(plane, monkeypatch)
    result = await _edit(plane, hints=hints, **{**_NEO4J, **change})
    assert result.success, result.message
    assert (await _read_at(plane))[1] == {at}


async def test_https_unticked_goes_back_to_http(plane, monkeypatch):
    await _store(plane, **_NEO4J, federation_hints={"use_https": "true"})
    await _register(plane, monkeypatch)
    assert (await _read_at(plane))[1] == {"https://old:7474/db/neo4j/tx/commit"}
    assert (await _edit(plane, **_NEO4J)).success
    assert (await _read_at(plane))[1] == {"http://old:7474/db/neo4j/tx/commit"}


async def test_an_edited_sparql_source_moves_every_table_on_it(plane, monkeypatch):
    await _store(plane, **_SPARQL)
    await _register(plane, monkeypatch, "SELECT ?name WHERE { ?s ?p ?name }")
    result = await _edit(plane, type="sparql", host="https://new:8443/kg/sparql")
    assert result.success, result.message
    assert (await _read_at(plane))[1] == {"https://new:8443/kg/sparql"}


async def _company_tables(db: Any) -> None:
    from provisa.quickbooks.persist import persist_quickbooks_table
    from provisa.quickbooks.settings import parse

    held = {k: _COMPANY[k] for k in ("database", "username", "password", "mapping")}
    async with db.acquire() as conn:
        for name in ("Customer", "Invoice"):
            table = SimpleNamespace(table_name=name, columns=[], cache_ttl=60)
            await persist_quickbooks_table(conn, parse("s", **held), table)


async def test_an_edited_quickbooks_source_moves_every_table_on_it(plane):
    await _store(plane, **_COMPANY)
    await _company_tables(plane)
    changed = {
        "database": "222",
        "password": "new-secret",
        "mapping": {"environment": "production"},
    }
    result = await _edit(plane, **{**_COMPANY, **changed})
    assert result.success, result.message
    source, _ = await _read_at(plane)
    assert source.base_url == "https://quickbooks.api.intuit.com/v3/company/222"
    assert source.auth.client_secret == "new-secret"


async def test_a_quickbooks_edit_its_tables_cannot_be_read_with_stores_nothing(plane):
    await _store(plane, **_COMPANY)
    await _company_tables(plane)
    result = await _edit(plane, **{**_COMPANY, "database": "not-a-number"})
    assert (result.success, result.code) == (False, "quickbooks.source_invalid")
    assert (await _row(plane))["database"] == "111"


async def test_a_source_with_no_table_is_given_no_api_source(plane):
    from provisa.api_source.loader import load_api_sources

    await _store(plane, **_NEO4J)
    assert (await _edit(plane, **{**_NEO4J, "host": "new"})).success
    async with plane.acquire() as conn:
        assert await load_api_sources(conn, {}) == ({}, {})


@pytest.mark.parametrize(
    ("change", "hints", "base_url", "at"),
    [
        ({}, {"use_https": "true"}, "https://graph:7473", "https://graph:7473"),
        ({"host": "new"}, {"use_https": "true"}, None, "https://new:7474"),
        ({}, None, None, "http://old:7474"),
    ],
    ids=["as shown", "host", "unticked"],
)
async def test_a_configured_base_url_holds_until_the_form_changes_the_address(
    plane, monkeypatch, change, hints, base_url, at
):
    """The form shows its https ticked, and never the ``base_url`` that overrides host and port."""
    from provisa.api.admin._row_mappers import _source_from_row

    await _store(plane, **_NEO4J, base_url="https://graph:7473")
    shown = _source_from_row(await _row(plane), connection=True)
    assert json.loads(shown.federation_hints_json or "{}") == {"use_https": "true"}
    await _register(plane, monkeypatch)
    assert (await _read_at(plane))[1] == {"https://graph:7473/db/neo4j/tx/commit"}
    result = await _edit(plane, hints=hints, **{**_NEO4J, **change})
    assert result.success, result.message
    assert (await _row(plane))["base_url"] == base_url
    assert (await _read_at(plane))[0].base_url == at


@pytest.mark.parametrize(
    "said",
    [{"federation_hints": {"use_https": "true"}}, {"base_url": "https://old:7474"}],
    ids=["ticked", "base_url"],
)
async def test_no_login_goes_to_a_http_address_when_https_is_said(plane, monkeypatch, said):
    from provisa.api_source.contract import call_endpoint
    from provisa.api_source.loader import load_api_sources
    from provisa.api_source.replica_read import replica_source

    await _store(plane, **_NEO4J, **said)
    await _register(plane, monkeypatch)
    async with plane.acquire() as conn:
        endpoints, loaded = await load_api_sources(conn, {})
    endpoint, source = endpoints[("s", "adopter")], loaded["s"]
    built = replica_source(endpoint, source, [("name", "varchar")], table="s.adopter")
    assert built is not None
    with respx.mock(assert_all_called=False) as wire:
        plain = wire.route(scheme="http").mock(return_value=httpx.Response(200, json=_ANSWER))
        tls = wire.route(scheme="https").mock(return_value=httpx.Response(200, json=_ANSWER))
        async with plane.acquire() as conn:
            previewed = await reg.preview_neo4j(conn, "s", _CYPHER)
        await call_endpoint(endpoint, source, {})
        async for _batch in built.batches(10):
            pass
    assert previewed.error is None
    assert plain.call_count == 0
    assert tls.call_count == 3
    assert all("authorization" in c.request.headers for c in tls.calls)


async def test_the_direct_driver_uses_https_too():
    from provisa.executor.pool import connected
    from provisa.transpiler.bind_style import CYPHER, BoundStatement

    driver = await connected(
        "s", "neo4j", "old", 7474, "neo4j", "reader", "pw", 1, 1, extra={"use_https": "true"}
    )
    with respx.mock:
        sent = respx.post("https://old:7474/db/neo4j/tx/commit").mock(
            return_value=httpx.Response(200, json=_ANSWER)
        )
        await driver.execute(BoundStatement(_CYPHER, (), CYPHER))
    assert sent.call_count == 1


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"federation_hints": {"use_https": "yes"}}, "use_https must be 'true' or 'false'"),
        (
            {"federation_hints": {"use_https": "true"}, "base_url": "http://old:7474"},
            "give use_https or base_url, not both",
        ),
    ],
    ids=["value", "twice"],
)
def test_an_address_that_could_send_the_login_in_the_clear_is_refused(fields, said):
    with pytest.raises(ValueError, match=said):
        Source(id="s", **_NEO4J, **fields)
