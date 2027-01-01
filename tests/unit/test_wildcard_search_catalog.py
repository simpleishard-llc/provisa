# Copyright (c) 2026 Kenneth Stott
# Canary: 5f719694-2a4f-4f79-bcd0-52d9254c6357
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2376: a search and a schema or catalog listing are wildcards. Under the navbar domain
filter's selection each reaches only the selected domains and the system domains (ontology, meta,
ops); a named table is an explicit reference, governed by the role alone; a request with no
selection (an API client) is narrowed by nothing.

The model: three domains, ``sales`` (table ``orders``), ``crm`` (table ``customers``) and the
system domain ``meta`` (table ``data_products``).
"""

# Requirements: REQ-2376

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.api import catalog_commands, search_commands
from provisa.api.mcp import tools
from provisa.security.selected_domains import wildcard_narrowed, wildcards_within

SALES = frozenset({"sales"})


def _catalog_table(domain: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(domain_id=domain, table_name=name, description="", columns=[])


CATALOG = [
    _catalog_table("sales", "orders"),
    _catalog_table("crm", "customers"),
    _catalog_table("meta", "data_products"),
]


@pytest.fixture
def state(monkeypatch):
    async def catalog(_state, _role):
        return CATALOG

    monkeypatch.setattr(tools, "_catalog", catalog)
    monkeypatch.setattr(tools, "require_role", lambda role, _state: role)
    monkeypatch.setattr(tools, "_domain_descriptions", lambda _state: {})
    ctx = SimpleNamespace(
        tables={i: SimpleNamespace(domain_id=t.domain_id) for i, t in enumerate(CATALOG, start=1)}
    )
    return SimpleNamespace(contexts={"analyst": ctx})


def _schemas(state) -> list[str]:
    return [r["schema"] for r in asyncio.run(catalog_commands.list_schemas(state, "analyst"))]


def _tables(state, schema: str) -> list[str]:
    return [r["table"] for r in asyncio.run(catalog_commands.list_tables(state, "analyst", schema))]


class TestCatalogListings:
    def test_a_selection_lists_its_schemas_and_the_system_domains(self, state):
        with wildcards_within(SALES):
            assert _schemas(state) == ["meta", "sales"]

    def test_no_selection_lists_every_schema(self, state):
        assert _schemas(state) == ["crm", "meta", "sales"]

    def test_a_schema_outside_the_selection_lists_no_table(self, state):
        with wildcards_within(SALES):
            assert _tables(state, "crm") == []
            assert _tables(state, "sales") == ["orders"]
        assert _tables(state, "crm") == ["customers"]

    def test_a_named_table_is_described_outside_the_selection(self, state, monkeypatch):
        monkeypatch.setattr(
            tools, "_find_role_table", lambda ctx, s, t: SimpleNamespace(table_id=2)
        )
        monkeypatch.setattr(catalog_commands, "_role_governance", lambda st, role: None)
        monkeypatch.setattr(catalog_commands, "_foreign_keys", lambda *a: [])
        monkeypatch.setattr(catalog_commands, "_unique_constraints", lambda *a: [])
        monkeypatch.setattr(catalog_commands, "_time_travel", lambda *a: None)
        with wildcards_within(SALES):
            described = asyncio.run(
                catalog_commands.describe_table(state, "analyst", "crm", "customers")
            )
        assert described["table"] == "customers"

    def test_a_selection_lists_only_its_commands_and_the_system_domains(self, state, monkeypatch):
        from provisa.api.data import action_exec

        commands = [
            {"name": "sales_fn", "command": "sales_fn", "domain": "sales"},
            {"name": "crm_fn", "command": "crm_fn", "domain": "crm"},
            {"name": "s", "command": "provisa.search_text", "domain": "meta"},
        ]
        monkeypatch.setattr(action_exec, "list_visible_commands", lambda st, role, lang: commands)
        with wildcards_within(SALES):
            listed = [c["command"] for c in catalog_commands.list_commands(state, "analyst")]
        assert listed == ["sales_fn", "provisa.search_text"]
        everything = [c["command"] for c in catalog_commands.list_commands(state, "analyst")]
        assert everything == ["sales_fn", "crm_fn", "provisa.search_text"]


class TestSearchCatalog:
    @pytest.fixture
    def searched(self, state, monkeypatch):
        hits = [
            SimpleNamespace(
                schema=t.domain_id, table=t.table_name, column=None, level="table", distance=0.1
            )
            for t in CATALOG
        ]

        class Index:
            async def search(self, _text, _n):
                return hits

        async def index(_state):
            return Index()

        async def describe(_state, _role, schema, table):
            return {"columns": [], "schema": schema, "table": table}

        monkeypatch.setattr(tools, "_get_index", index)
        monkeypatch.setattr(tools, "_role_domains", lambda _state, _role: {"*"})
        monkeypatch.setattr(catalog_commands, "describe_table", describe)
        return state

    def _found(self, state) -> list[str]:
        found = asyncio.run(search_commands.search_catalog(state, "analyst", "anything", k=5))
        return [r["table"] for r in found]

    def test_a_selection_finds_only_its_tables_and_the_system_domains(self, searched):
        with wildcards_within(SALES):
            assert self._found(searched) == ["orders", "data_products"]

    def test_no_selection_finds_every_table(self, searched):
        assert self._found(searched) == ["orders", "customers", "data_products"]


class TestSearchTerms:
    @pytest.fixture
    def asked(self, monkeypatch):
        from provisa.core.repositories import glossary as glossary_repo

        seen: dict = {}

        async def search_terms(_conn, _query, *, limit, domains, commands):
            seen["domains"] = domains
            return []

        class Pool:
            def acquire(self):
                class Ctx:
                    async def __aenter__(self):
                        return object()

                    async def __aexit__(self, *exc):
                        return False

                return Ctx()

        monkeypatch.setattr(glossary_repo, "search_terms", search_terms)
        monkeypatch.setattr(tools, "require_role", lambda role, _state: role)
        state = SimpleNamespace(
            roles={"analyst": {"id": "analyst", "domain_access": ["*"]}}, model_db=Pool()
        )
        return state, seen

    def test_a_selection_searches_its_vocabulary_and_the_system_domains(self, asked):
        from provisa.security.rights import SYSTEM_DOMAINS

        state, seen = asked
        with wildcards_within(SALES):
            asyncio.run(search_commands.search_terms(state, "analyst", "x"))
        assert seen["domains"] == SALES | SYSTEM_DOMAINS

    def test_no_selection_searches_every_domain_the_role_reaches(self, asked):
        state, seen = asked
        asyncio.run(search_commands.search_terms(state, "analyst", "x"))
        assert seen["domains"] is None


class TestWildcardNarrowed:
    def test_no_selection_keeps_the_callers_domains(self):
        assert wildcard_narrowed(None) is None
        assert wildcard_narrowed(frozenset({"crm"})) == frozenset({"crm"})

    def test_a_selection_keeps_the_selected_and_system_domains_the_caller_reaches(self):
        with wildcards_within(SALES):
            assert wildcard_narrowed(frozenset({"sales", "crm", "meta"})) == frozenset(
                {"sales", "meta"}
            )


class TestSearchCatalogEndpoint:
    def _client(self, monkeypatch, seen: dict):
        import provisa.api.app as app_mod
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from provisa.api.mcp import status, tool_commands
        from provisa.security.selected_domains import wildcard_selection

        monkeypatch.setattr(app_mod, "state", SimpleNamespace(), raising=False)
        monkeypatch.setattr(status, "require_capability_request", lambda *a: None)

        async def call(_state, _role, _tool, _arguments):
            seen["selection"] = wildcard_selection()
            return []

        monkeypatch.setattr(tool_commands, "call", call)
        app = FastAPI()
        app.include_router(status.router)
        return TestClient(app)

    def test_the_selection_binds_the_search(self, monkeypatch):
        seen: dict = {}
        client = self._client(monkeypatch, seen)
        r = client.post(
            "/admin/mcp/search-catalog?domains=sales&domains=crm", json={"query": "x", "role": "r"}
        )
        assert r.status_code == 200, r.text
        assert seen["selection"] == frozenset({"sales", "crm"})

    def test_no_selection_binds_nothing(self, monkeypatch):
        seen: dict = {}
        client = self._client(monkeypatch, seen)
        r = client.post("/admin/mcp/search-catalog", json={"query": "x", "role": "r"})
        assert r.status_code == 200, r.text
        assert seen["selection"] is None
