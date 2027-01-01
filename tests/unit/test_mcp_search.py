# Copyright (c) 2026 Kenneth Stott
# Canary: 47754850-66ea-49ab-a95f-59d4e5c634f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""MCP semantic catalog search — the "explore" surface (REQ-1008 phase 2).

Uses a deterministic bag-of-words embedding provider so the vector math is exact
and offline: cosine similarity reduces to token overlap, so the nearest chunk for
a query is the one sharing the most words.
"""

from types import SimpleNamespace

import pytest

from provisa.api.flight.catalog import CatalogColumn, CatalogTable
from provisa.api.mcp import search as search_mod
from provisa.api import search_commands
from provisa.api.errors import ApiError
from provisa.api.mcp import tools
from tests.role_state import RoleState
from tests.unit.mcp_described import metas_for, serve_whole

_VOCAB = [
    "customer",
    "email",
    "address",
    "order",
    "amount",
    "total",
    "product",
    "sku",
    "price",
    "region",
    "id",
    "created",
]


class BowProvider:
    """Bag-of-words embedder over a fixed vocab. dimensions == len(_VOCAB)."""

    async def embed(self, texts, model):
        out = []
        for t in texts:
            toks = t.lower().replace(".", " ").replace(",", " ").split()
            out.append([float(sum(1 for w in toks if w == v)) for v in _VOCAB])
        return out


def _model():
    return SimpleNamespace(id="bow", provider="bow", dimensions=len(_VOCAB), base_url=None)


def _catalog():
    return [
        CatalogTable(
            domain_id="sales",
            table_name="customers",
            description="Customer master",
            columns=[
                CatalogColumn("id", "integer", False, "customer id"),
                CatalogColumn("email", "varchar", True, "customer email address"),
                CatalogColumn("region", "varchar", True, "sales region"),
            ],
        ),
        CatalogTable(
            domain_id="sales",
            table_name="orders",
            description="Purchase orders",
            columns=[
                CatalogColumn("id", "integer", False, "order id"),
                CatalogColumn("amount", "double", True, "order total amount"),
                CatalogColumn("product_sku", "varchar", True, "product sku"),
            ],
        ),
        CatalogTable(
            domain_id="hr",
            table_name="employees",
            description="Staff",
            columns=[CatalogColumn("id", "integer", False, "employee id")],
        ),
    ]


class TestChunking:
    def test_iter_entities_covers_schemas_tables_columns(self):
        cat = _catalog()
        addrs = search_mod.iter_entities(cat)
        levels = [a[0] for a in addrs]
        assert levels.count("schema") == 2  # sales, hr
        assert levels.count("table") == 3
        assert levels.count("column") == 7  # 3 + 3 + 1

    def test_get_chunk_column_tier_is_plain_prose_with_provenance(self):
        cat = _catalog()
        txt = search_mod.get_chunk(("column", "sales", "customers", "email"), cat)
        assert "email" in txt and "customers" in txt and "sales" in txt and "varchar" in txt
        assert "#" not in txt and "*" not in txt  # not markdown

    def test_get_chunk_schema_tier_includes_description_and_tables(self):
        cat = _catalog()
        txt = search_mod.get_chunk(("schema", "sales", None, None), cat, {"sales": "Sales data"})
        assert "sales" in txt and "Sales data" in txt and "customers" in txt and "orders" in txt


@pytest.mark.asyncio
class TestIndex:
    async def test_build_and_search_finds_nearest_chunk(self):
        idx = search_mod.CatalogSearchIndex(_model(), BowProvider())
        n = await idx.build(_catalog())
        assert n == len(search_mod.iter_entities(_catalog()))
        hits = await idx.search("customer email address", k=3)
        assert hits, "expected at least one hit"
        top = hits[0]
        # The email column chunk shares the most words with the query.
        assert top.schema == "sales" and top.table == "customers"
        assert top.column == "email"


def _state():
    """Fake AppState: config with roles + vector_models, and a role context for FK lookup."""
    roles = [
        SimpleNamespace(id="analyst", domain_access=["sales"]),
        SimpleNamespace(id="hr_only", domain_access=["hr"]),
        SimpleNamespace(id="admin", domain_access=["*"]),
    ]
    vms = [
        SimpleNamespace(
            id="bow", provider="bow", dimensions=len(_VOCAB), base_url=None, enabled=True
        )
    ]
    config = SimpleNamespace(roles=roles, vector_models=vms, domains=[])
    ctx = SimpleNamespace(tables=metas_for(_catalog()), joins={})
    return RoleState(
        config=config,
        contexts={"analyst": ctx, "hr_only": ctx, "admin": ctx},
        roles={r.id: {"id": r.id, "domain_access": r.domain_access} for r in roles},
        mcp_catalog_index=None,
    )


@pytest.mark.asyncio
class TestSearchCatalogTool:
    async def _prime(self, monkeypatch, state):
        async def fake_catalog(_s, _role):
            return _catalog()

        monkeypatch.setattr(tools, "_catalog", fake_catalog)
        serve_whole(monkeypatch)
        await tools.build_catalog_index(state, BowProvider())

    async def test_resolves_up_to_table_branch_with_columns(self, monkeypatch):
        state = _state()
        await self._prime(monkeypatch, state)
        res = await search_commands.search_catalog(state, "analyst", "customer email address", k=3)
        assert res
        top = res[0]
        assert top["schema"] == "sales" and top["table"] == "customers"
        assert top["matched_on"]["column"] == "email"
        assert {c["name"] for c in top["branch"]["columns"]} == {"id", "email", "region"}
        assert top["breadcrumb"] == "sales > customers"

    async def test_role_domain_filter_hides_inaccessible_schemas(self, monkeypatch):
        state = _state()
        await self._prime(monkeypatch, state)
        # hr_only may not see the sales branch even though the query targets it.
        res = await search_commands.search_catalog(state, "hr_only", "customer email address", k=5)
        assert all(r["schema"] == "hr" for r in res)

    async def test_missing_embedding_model_fails_loud(self, monkeypatch):
        state = _state()
        state.config.vector_models = []  # none enabled/registered
        monkeypatch.setattr(tools, "_catalog", lambda _s: _catalog_async())
        with pytest.raises(ValueError, match="embedding model"):
            await search_commands.search_catalog(state, "analyst", "anything", k=3)

    async def test_blank_query_rejected(self, monkeypatch):
        state = _state()
        await self._prime(monkeypatch, state)
        with pytest.raises(ApiError, match="query is required") as refused:
            await search_commands.search_catalog(state, "analyst", "   ", k=3)
        assert (refused.value.status_code, refused.value.code) == (
            400,
            "commands.argument_required",
        )


async def _catalog_async():
    return _catalog()


class TestSearchCatalogEndpoint:
    """The browser-facing REST wrapper /admin/mcp/search-catalog."""

    def _client(self, monkeypatch, fake_search, *, verified_role: str | None = None):
        import provisa.api.app as app_mod
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from provisa.api.mcp import tool_commands
        from provisa.api.mcp.status import router

        monkeypatch.setattr(
            app_mod, "state", SimpleNamespace(auth_middleware_active=False), raising=False
        )

        # REQ-1008: the route calls the system command provisa.search_catalog as the caller.
        async def call(state, role, tool, arguments):
            assert tool == "search_catalog"
            found = await fake_search(state, role, arguments["query"], k=arguments["k"])
            return [
                {
                    "schema": r["schema"],
                    "table": r["table"],
                    "breadcrumb": f"{r['schema']} > {r['table']}",
                    "matched_level": "table",
                    "matched_column": None,
                    "score": 1.0,
                    "branch": "{}",
                }
                for r in found
            ]

        monkeypatch.setattr(tool_commands, "call", call)
        app = FastAPI()
        if verified_role is not None:
            # Stand-in for AuthMiddleware setting request.state.role after verifying the caller
            # actually holds it (REQ-1799) — this test only needs the RESULT of that step.
            @app.middleware("http")
            async def _set_verified_role(request, call_next, _role=verified_role):
                request.state.role = _role
                return await call_next(request)

        app.include_router(router)
        return TestClient(app)

    def test_passes_verified_state_role_and_returns_results(self, monkeypatch):
        # REQ-1799: role comes from request.state.role (AuthMiddleware-verified), never trusted
        # from a raw client header. Simulate the middleware's job with a tiny pass-through here.
        seen = {}

        async def fake_search(state, role, query, k=5):
            seen["role"] = role
            seen["query"] = query
            seen["k"] = k
            return [{"schema": "sales", "table": "customers"}]

        client = self._client(monkeypatch, fake_search, verified_role="analyst")
        r = client.post(
            "/admin/mcp/search-catalog",
            json={"query": "customer email", "k": 3},
            headers={"x-provisa-role": "someone-else"},  # must be ignored, not trusted
        )
        assert r.status_code == 200
        assert r.json()["results"][0]["table"] == "customers"
        assert seen == {"role": "analyst", "query": "customer email", "k": 3}

    def test_raw_header_alone_is_not_trusted_as_role(self, monkeypatch):  # REQ-1799
        # No middleware sets request.state.role here — a spoofed x-provisa-role header alone
        # must NOT reach the tool as the role; only the body fallback (or state.role) may.
        seen = {}

        async def fake_search(state, role, query, k=5):
            seen["role"] = role
            return []

        client = self._client(monkeypatch, fake_search)
        r = client.post(
            "/admin/mcp/search-catalog",
            json={"query": "x"},
            headers={"x-provisa-role": "admin"},
        )
        assert r.status_code == 200
        assert seen["role"] == ""

    def test_permission_error_maps_to_403(self, monkeypatch):
        async def fake_search(state, role, query, k=5):
            raise PermissionError("No schema for role 'ghost'")

        client = self._client(monkeypatch, fake_search)
        r = client.post(
            "/admin/mcp/search-catalog",
            json={"query": "x"},
            headers={"x-provisa-role": "ghost"},
        )
        assert r.status_code == 403

    def test_value_error_maps_to_400(self, monkeypatch):
        async def fake_search(state, role, query, k=5):
            raise ValueError("role is required for every MCP tool call")

        client = self._client(monkeypatch, fake_search)
        r = client.post("/admin/mcp/search-catalog", json={"query": "x"})
        assert r.status_code == 400
