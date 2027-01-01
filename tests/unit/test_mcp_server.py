# Copyright (c) 2026 Kenneth Stott
# Canary: 3fe86373-c89c-48e7-8759-1280e7074782
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for the MCP protocol adapter (REQ-1008, phase 1).

Covers deterministic drill-down (list_schemas / list_tables / describe_table),
governed run_sql / explain_sql routing through _govern_and_route, the row cap,
and the fail-loud role rules (no role / unknown role / PermissionError never
becomes a silent empty result or an admin default).
"""

from __future__ import annotations

from provisa.api import search_commands

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from provisa.api.flight.catalog import CatalogColumn, CatalogTable
from provisa.api import catalog_commands
from provisa.api.errors import ApiError
from provisa.api.mcp import tools
from provisa.compiler.sql_types import JoinMeta, TableMeta
from provisa.executor.result import QueryResult
from provisa.transpiler.router import Route
from tests.role_state import RoleState
from tests.unit.label_map_stand_in import stand_in_label_map
from tests.unit.mcp_described import serve_whole
from tests.unit.mcp_local_principal import act_for

pytestmark = pytest.mark.asyncio


# --- fixtures ---------------------------------------------------------------

_CATALOG = [
    CatalogTable(
        domain_id="sales",
        table_name="orders",
        description="Order records",
        columns=[
            CatalogColumn("id", "integer", False, "Primary key"),
            CatalogColumn("customer_id", "integer", True, "FK to customers"),
        ],
    ),
    CatalogTable(
        domain_id="sales",
        table_name="line_items",
        description="Order lines",
        columns=[CatalogColumn("id", "integer", False, "")],
    ),
    CatalogTable(
        domain_id="crm",
        table_name="customers",
        description="Customer master",
        columns=[CatalogColumn("id", "integer", False, "")],
    ),
]


@pytest.fixture(autouse=True)
def _no_stored_ai_keys(monkeypatch):
    """Listing the tools asks whether the organization has a Jev key (REQ-1395); the states
    here hold no model store to ask, so the organization is said to have stored none."""

    async def stored(_db):
        return {}

    monkeypatch.setattr("provisa.core.org_secrets.read_org_api_keys", stored)


def _make_state():
    """Fake AppState: a role context with one FK join + config domains."""
    orders_meta = TableMeta(
        table_id=1,
        field_name="orders",
        type_name="Orders",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="orders",
        domain_id="sales",
    )
    customers_meta = TableMeta(
        table_id=2,
        field_name="customers",
        type_name="Customers",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="customers",
        domain_id="crm",
    )
    ctx = SimpleNamespace(
        tables={"orders": orders_meta, "customers": customers_meta},
        joins={
            ("Orders", "customer"): JoinMeta(
                source_column="customer_id",
                target_column="id",
                source_column_type="integer",
                target_column_type="integer",
                target=customers_meta,
                cardinality="many-to-one",
            ),
        },
    )
    config = SimpleNamespace(
        domains=[
            SimpleNamespace(id="sales", description="Sales domain"),
            SimpleNamespace(id="crm", description="CRM domain"),
        ]
    )
    return RoleState(
        contexts={"analyst": ctx},
        roles={"analyst": {"id": "analyst"}},
        config=config,
        model_db=(_one_db := object()),
        tenant_db=_one_db,  # _catalog() only checks truthiness; _build_catalog_tables_async is mocked
    )


@pytest.fixture
def state():
    return _make_state()


@pytest.fixture(autouse=True)
def _patch_catalog(monkeypatch):
    """_build_catalog_tables_async normally hits tenant_db; feed the fixed catalog."""

    async def _fake(_state, _role_id=None):
        return list(_CATALOG)

    monkeypatch.setattr(tools, "_build_catalog_tables_async", _fake)


@pytest.fixture(autouse=True)
def _no_masks(monkeypatch):
    """The fake state's role is served every column of each table its context holds, and holds
    no mask: its governance context (what describe_table reads each column's state from)."""
    serve_whole(monkeypatch)


# --- drill-down -------------------------------------------------------------


async def test_list_schemas(state):
    result = await catalog_commands.list_schemas(state, "analyst")
    assert result == [
        {"schema": "crm", "description": "CRM domain", "table_count": 1},
        {"schema": "sales", "description": "Sales domain", "table_count": 2},
    ]


async def test_list_tables(state):
    result = await catalog_commands.list_tables(state, "analyst", "sales")
    assert result == [
        {"table": "line_items", "description": "Order lines", "column_count": 1},
        {"table": "orders", "description": "Order records", "column_count": 2},
    ]


async def test_list_tables_unknown_schema(state):
    with pytest.raises(ApiError) as refused:
        await catalog_commands.list_tables(state, "analyst", "nope")
    assert (refused.value.status_code, refused.value.code) == (404, "schema.domain_not_found")


async def test_describe_table(state):
    result = await catalog_commands.describe_table(state, "analyst", "sales", "orders")
    assert result["schema"] == "sales"
    assert result["table"] == "orders"
    assert result["columns"] == [
        {"name": "id", "type": "integer", "description": "Primary key", "state": "plain"},
        {
            "name": "customer_id",
            "type": "integer",
            "description": "FK to customers",
            "state": "plain",
        },
    ]
    assert result["foreign_keys"] == [
        {
            "column": "customer_id",
            "references_schema": "crm",
            "references_table": "customers",
            "references_column": "id",
        }
    ]
    assert result["time_travel"] is None  # orders keeps no versions


async def test_describe_table_says_how_a_bitemporal_table_travels_in_time(state, monkeypatch):
    """REQ-1163: an agent is told the arguments the relation's reference takes."""
    from provisa.api.mcp import tools as mcp_tools

    monkeypatch.setattr(
        "provisa.mv.time_travel.relation_kinds",
        lambda _state, rows: {r["id"]: "bitemporal" for r in rows},
    )
    meta = mcp_tools._find_role_table(state.contexts["analyst"], "sales", "orders")
    monkeypatch.setattr(state, "tables", [{"id": meta.table_id}], raising=False)
    result = await catalog_commands.describe_table(state, "analyst", "sales", "orders")
    assert result["time_travel"] == {"kind": "bitemporal", "arguments": ["as_of", "as_recorded"]}


@pytest.mark.parametrize("ontology_table", ["_terms", "_term_refs", "_term_edges"])
async def test_describe_table_says_an_ontology_table_takes_as_of_alone(
    state, monkeypatch, ontology_table
):
    """REQ-2401: an ontology table is read from the model's commits, at one instant: as_of."""
    from provisa.api.mcp import tools as mcp_tools
    from provisa.core.models import ADMIN_SOURCE_ID

    meta = mcp_tools._find_role_table(state.contexts["analyst"], "sales", "orders")
    row = {
        "id": meta.table_id,
        "source_id": ADMIN_SOURCE_ID,
        "domain_id": "ontology",
        "schema_name": "org_default",
        "table_name": ontology_table,
    }
    monkeypatch.setattr(state, "tables", [row], raising=False)
    result = await catalog_commands.describe_table(state, "analyst", "sales", "orders")
    assert result["time_travel"] == {"kind": "history", "arguments": ["as_of"]}


async def test_describe_table_says_a_snapshot_table_takes_as_recorded_alone(state, monkeypatch):
    """REQ-1163: an Iceberg or Delta table travels by its snapshots."""
    from provisa.api.mcp import tools as mcp_tools

    monkeypatch.setattr(
        "provisa.mv.time_travel.relation_kinds",
        lambda _state, rows: {r["id"]: "snapshot" for r in rows},
    )
    meta = mcp_tools._find_role_table(state.contexts["analyst"], "sales", "orders")
    monkeypatch.setattr(state, "tables", [{"id": meta.table_id}], raising=False)
    result = await catalog_commands.describe_table(state, "analyst", "sales", "orders")
    assert result["time_travel"] == {"kind": "snapshot", "arguments": ["as_recorded"]}


async def test_describe_table_not_found(state):
    with pytest.raises(ApiError) as refused:
        await catalog_commands.describe_table(state, "analyst", "sales", "ghost")
    assert (refused.value.status_code, refused.value.code) == (404, "schema.table_not_found")


# --- semantic name normalization -------------------------------------------
# Raw domain ids (kebab) and domain-prefixed field names must NOT leak: an agent
# must be handed the exact schema.table the SQL engine accepts, or its plan fails
# to execute ("schema doesn't exist"). See provisa.compiler.sql_rewrite naming.


def _make_prefixed_state():
    """A role context whose domain is kebab-cased ('pet-store') and whose field names
    carry the domain acronym prefix ('ps__users'), mirroring the real leak."""
    users_meta = TableMeta(
        table_id=10,
        field_name="ps__users",
        type_name="PS__Users",
        source_id="ps",
        catalog_name="ps",
        schema_name="public",
        table_name="users",
        domain_id="pet-store",
    )
    pets_meta = TableMeta(
        table_id=11,
        field_name="ps__pets",
        type_name="PS__Pets",
        source_id="ps",
        catalog_name="ps",
        schema_name="public",
        table_name="pets",
        domain_id="pet-store",
    )
    ctx = SimpleNamespace(
        tables={"ps__users": users_meta, "ps__pets": pets_meta},
        joins={
            ("PS__Pets", "user"): JoinMeta(
                source_column="owner_id",
                target_column="id",
                source_column_type="integer",
                target_column_type="integer",
                target=users_meta,
                cardinality="many-to-one",
            ),
        },
        unique_constraints={},
    )
    config = SimpleNamespace(domains=[SimpleNamespace(id="pet-store", description="Pet store")])
    return RoleState(
        contexts={"analyst": ctx},
        roles={"analyst": {"id": "analyst"}},
        config=config,
        model_db=(_one_db := object()),
        tenant_db=_one_db,
    )


_PREFIXED_CATALOG = [
    CatalogTable("pet-store", "users", "Users", [CatalogColumn("id", "integer", False, "")]),
    CatalogTable(
        "pet-store",
        "pets",
        "Pets",
        [
            CatalogColumn("id", "integer", False, ""),
            CatalogColumn("owner_id", "integer", True, "FK to users"),
        ],
    ),
]


async def test_names_are_semantic_not_raw(monkeypatch):
    """schema 'pet-store' → 'pet_store'; FK target field 'ps__users' → 'users'."""

    async def _fake(_state, _role_id=None):
        return list(_PREFIXED_CATALOG)

    monkeypatch.setattr(tools, "_build_catalog_tables_async", _fake)
    state = _make_prefixed_state()

    schemas = await catalog_commands.list_schemas(state, "analyst")
    assert schemas == [{"schema": "pet_store", "description": "Pet store", "table_count": 2}]

    tables = await catalog_commands.list_tables(state, "analyst", "pet_store")
    assert {t["table"] for t in tables} == {"users", "pets"}

    described = await catalog_commands.describe_table(state, "analyst", "pet_store", "pets")
    assert described["schema"] == "pet_store"
    assert described["table"] == "pets"
    assert described["foreign_keys"] == [
        {
            "column": "owner_id",
            "references_schema": "pet_store",
            "references_table": "users",
            "references_column": "id",
        }
    ]


# --- role rules -------------------------------------------------------------


async def test_missing_role_raises(state):
    with pytest.raises(ValueError):
        await catalog_commands.list_schemas(state, "")


async def test_unknown_role_raises(state):
    with pytest.raises(PermissionError):
        await catalog_commands.list_schemas(state, "intruder")


# --- run_sql ----------------------------------------------------------------


async def test_run_sql_routes_through_govern_and_route(state, monkeypatch):
    import provisa.pgwire._pipeline as pipeline

    plan = pipeline._Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="pg",
        dialect="trino",
        physical_sql="SELECT 1",
    )
    govern = AsyncMock(return_value=plan)
    execute = AsyncMock(
        return_value=QueryResult(rows=[(1, "a"), (2, "b")], column_names=["id", "name"])
    )
    monkeypatch.setattr(pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(pipeline, "_execute_plan", execute)

    result = await tools.run_sql(state, "analyst", "SELECT * FROM sales.orders")

    govern.assert_awaited_once_with(
        "SELECT * FROM sales.orders",
        "analyst",
        session_vars=None,
        as_of=None,
        deliver=None,
        buffered=True,  # REQ-1224: an MCP tool result is buffered
        serve_cached=True,  # REQ-1897: the batch executes at the chokepoint, which serves a hit
        may_create=False,  # REQ-1926: an agent's statement creates no table
    )
    assert result["columns"] == ["id", "name"]
    assert result["rows"] == [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    assert result["total_rows"] == 2
    assert result["truncated"] is False


async def test_run_sql_invokes_registered_command(state, monkeypatch):
    # REQ-1156: a SELECT that names a registered command runs through invoke_tracked_function
    # (the shared function hook), not the table compiler.
    import provisa.pgwire._pipeline as pipeline
    import provisa.pgwire.function_call as function_call

    govern = AsyncMock()
    monkeypatch.setattr(pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(
        function_call,
        "maybe_invoke_registered_function",
        AsyncMock(return_value=QueryResult(rows=[(1, "east")], column_names=["id", "region"])),
    )

    result = await tools.run_sql(state, "analyst", "SELECT * FROM random_python_set(3)")

    govern.assert_not_awaited()  # the command hook short-circuits the table pipeline
    assert result["columns"] == ["id", "region"]
    assert result["rows"] == [{"id": 1, "region": "east"}]


async def test_run_sql_composed_command_routes_to_pipeline(state, monkeypatch):
    # REQ-1159: a command composed INLINE (joined) — not standalone — must NOT be
    # short-circuited by the standalone hook; it routes through _govern_and_route, where
    # the shared inline-localization pass (_localize_inline_commands) runs. The real hook
    # returns None for a joined statement, so govern is awaited with the composed SQL.
    import provisa.pgwire._pipeline as pipeline

    plan = pipeline._Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="pg",
        dialect="trino",
        physical_sql="SELECT 1",
    )
    govern = AsyncMock(return_value=plan)
    monkeypatch.setattr(pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(
        pipeline,
        "_execute_plan",
        AsyncMock(return_value=QueryResult(rows=[(1,)], column_names=["id"])),
    )

    composed = (
        "SELECT o.id, e.score FROM orders o JOIN enrich_orders('sales.orders') e ON o.id = e.id"
    )
    await tools.run_sql(state, "analyst", composed)

    govern.assert_awaited_once_with(
        composed,
        "analyst",
        session_vars=None,
        as_of=None,
        deliver=None,
        buffered=True,  # REQ-1224: an MCP tool result is buffered
        serve_cached=True,  # REQ-1897: the batch executes at the chokepoint, which serves a hit
        may_create=False,  # REQ-1926: an agent's statement creates no table
    )


async def test_run_sql_applies_row_cap(state, monkeypatch):
    import provisa.pgwire._pipeline as pipeline

    monkeypatch.setenv("PROVISA_MCP_MAX_ROWS", "2")
    plan = pipeline._Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.DIRECT,
        sql="SELECT 1",
        source_id="pg",
        dialect="postgres",
    )
    rows = [(i,) for i in range(10)]
    monkeypatch.setattr(pipeline, "_govern_and_route", AsyncMock(return_value=plan))
    monkeypatch.setattr(
        pipeline,
        "_execute_plan",
        AsyncMock(return_value=QueryResult(rows=rows, column_names=["n"])),
    )

    result = await tools.run_sql(state, "analyst", "SELECT n FROM t")
    assert result["row_count"] == 2
    assert result["total_rows"] == 10
    assert result["truncated"] is True


async def test_run_sql_returns_every_column_of_a_repeated_name(state, monkeypatch):
    """Issue 470: a join's ``SELECT *`` has two columns named id; each has its own value."""
    import provisa.pgwire._pipeline as pipeline

    plan = pipeline._Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.DIRECT,
        sql="SELECT 1",
        source_id="pg",
        dialect="postgres",
    )
    joined = QueryResult(
        rows=[(1, "Cat 1", 9, "Dr Lee")], column_names=["id", "name", "id", "name"]
    )
    monkeypatch.setattr(pipeline, "_govern_and_route", AsyncMock(return_value=plan))
    monkeypatch.setattr(pipeline, "_execute_plan", AsyncMock(return_value=joined))

    result = await tools.run_sql(state, "analyst", "SELECT * FROM a JOIN b ON a.id = b.a_id")
    assert result["columns"] == ["id", "name", "id_2", "name_2"]
    assert result["rows"] == [{"id": 1, "name": "Cat 1", "id_2": 9, "name_2": "Dr Lee"}]


@pytest.mark.parametrize(
    "names, written",
    [
        (["id", "name"], ["id", "name"]),
        (["id", "id", "id"], ["id", "id_2", "id_3"]),
        (["id", "id", "id_2"], ["id", "id_3", "id_2"]),
    ],
)
def test_a_repeated_column_name_is_numbered_past_the_results_own(names, written):
    assert tools.told_apart(names) == written


async def test_run_sql_permission_error_propagates(state, monkeypatch):
    import provisa.pgwire._pipeline as pipeline

    monkeypatch.setattr(
        pipeline,
        "_govern_and_route",
        AsyncMock(side_effect=PermissionError("denied for role analyst")),
    )
    exec_mock = AsyncMock()
    monkeypatch.setattr(pipeline, "_execute_plan", exec_mock)

    with pytest.raises(PermissionError):
        await tools.run_sql(state, "analyst", "SELECT * FROM secret")
    exec_mock.assert_not_awaited()  # never a silent empty result


async def test_run_sql_missing_role(state):
    with pytest.raises(ValueError):
        await tools.run_sql(state, "", "SELECT 1")


# --- explain_sql ------------------------------------------------------------


async def test_explain_sql_returns_plan_without_executing(state, monkeypatch):
    import provisa.pgwire._pipeline as pipeline

    plan = pipeline._Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="pg",
        dialect="trino",
        physical_sql="SELECT 1 /*physical*/",
    )
    govern = AsyncMock(return_value=plan)
    execute = AsyncMock()
    monkeypatch.setattr(pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(pipeline, "_execute_plan", execute)

    result = await tools.explain_sql(state, "analyst", "SELECT * FROM sales.orders")

    govern.assert_awaited_once()
    execute.assert_not_awaited()  # explain is plan-only
    # Physical is internal: no physical_sql, no raw source_id, no dialect ever leaks.
    assert result == {"ok": True}
    assert "physical_sql" not in result
    assert "source_id" not in result


async def test_explain_sql_permission_error_propagates(state, monkeypatch):
    import provisa.pgwire._pipeline as pipeline

    monkeypatch.setattr(
        pipeline,
        "_govern_and_route",
        AsyncMock(side_effect=PermissionError("nope")),
    )
    with pytest.raises(PermissionError):
        await tools.explain_sql(state, "analyst", "SELECT 1")


# --- server wiring ----------------------------------------------------------


async def test_build_mcp_server_registers_tools():
    from provisa.api.mcp.server import build_mcp_server

    mcp = build_mcp_server(_make_state())
    names = {t.name for t in await mcp.list_tools()}
    assert {
        "list_schemas",
        "list_tables",
        "describe_table",
        "run_sql",
        "explain_sql",
        "search_catalog",
        "search_reference_library",  # REQ-2185
        # REQ-1857: the naming/generation tools and the capability-gated write tools are all
        # available on the real MCP server now, not just Polly's in-app chat tool list.
        "graphql_field_names",
        "cypher_field_names",
        "generate_explore_queries",
        "list_native_tables",
        "describe_native_table",
        "list_glossary_terms",
        "create_glossary_term",
        "update_glossary_term",
        "delete_glossary_term",
        "add_glossary_term_edge",
        "remove_glossary_term_edge",
        "list_data_products",
        "create_data_product",
        "delete_data_product",
        "upsert_metric",
        "delete_metric",
    } <= names
    # navigate/present_choice/refresh_mv are browser-actuation tools with no meaning for a
    # headless MCP client — never registered here (Polly-only, via chat.py's _CLIENT_TOOLS).
    assert not ({"navigate", "present_choice", "refresh_mv"} & names)


class _FakeConn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakePool:
    def acquire(self):
        return _FakeConn()


async def test_stdio_capability_tool_succeeds_when_the_pinned_role_holds_the_capability(
    monkeypatch,
):
    # REQ-1857: stdio has no bearer token/identity at all — _capability_request must build a
    # synthetic identity naming just the pinned role, and require_capability_request must
    # resolve capabilities from it correctly, with no real Request object anywhere in the call.
    from unittest.mock import AsyncMock, patch

    from provisa.api.mcp.server import build_mcp_server

    monkeypatch.setenv("PROVISA_MCP_ROLE", "curator")
    fake_state = _make_state()
    fake_state.contexts["curator"] = fake_state.contexts[
        "analyst"
    ]  # require_role just needs it known
    fake_state.roles = {"curator": {"capabilities": ["data_product_read"]}}
    fake_state.tenant_db = _FakePool()
    fake_state.model_db = fake_state.tenant_db
    # require_capability_request reads the provisa.api.app module-level `state` singleton, not
    # whatever object build_mcp_server was given — same as production, where they're one object.
    monkeypatch.setattr("provisa.api.app.state", fake_state)
    act_for(monkeypatch, fake_state)
    mcp = build_mcp_server(fake_state)

    with patch("provisa.core.repositories.data_product.list_all", AsyncMock(return_value=[])):
        result = await mcp.call_tool("list_data_products", {})
    content, structured = result
    assert content == []
    assert structured == {"result": []}


async def test_stdio_capability_tool_refuses_when_the_pinned_role_lacks_the_capability(
    monkeypatch,
):  # REQ-1857
    from provisa.api.mcp.server import build_mcp_server

    monkeypatch.setenv("PROVISA_MCP_ROLE", "viewer")
    fake_state = _make_state()
    fake_state.contexts["viewer"] = fake_state.contexts["analyst"]
    fake_state.roles = {"viewer": {"capabilities": []}}
    fake_state.tenant_db = _FakePool()
    fake_state.model_db = fake_state.tenant_db
    monkeypatch.setattr("provisa.api.app.state", fake_state)
    act_for(monkeypatch, fake_state)
    mcp = build_mcp_server(fake_state)

    with pytest.raises(Exception, match="data_product_read"):
        await mcp.call_tool("list_data_products", {})


async def test_a_remote_callers_environment_owner_rights_reach_a_capability_tool(monkeypatch):
    # REQ-1528: owning the environment a remote MCP session is served by confers rights, settled
    # on its identity where the environment is bound (env_routing.bind_owner_capabilities). A tool
    # carrying its own capability gate reads them as an HTTP request's gate does: the role alone
    # lacks data_product_read, the owner's rights hold it.
    from unittest.mock import AsyncMock, patch

    from provisa.api.mcp import server
    from provisa.api.mcp.server import build_mcp_server
    from provisa.auth.models import AuthIdentity

    fake_state = _make_state()
    fake_state.contexts["viewer"] = fake_state.contexts["analyst"]
    fake_state.roles = {"viewer": {"capabilities": []}}
    fake_state.auth_config = {"assignments_source": "provisa"}
    fake_state.tenant_db = _FakePool()
    fake_state.model_db = fake_state.tenant_db
    monkeypatch.setattr("provisa.api.app.state", fake_state)
    act_for(monkeypatch, fake_state)
    mcp = build_mcp_server(fake_state)
    owner = AuthIdentity(
        user_id="alice",
        email=None,
        display_name=None,
        roles=["viewer"],
        env_capabilities=frozenset({"data_product_read"}),
    )
    tokens = (
        (server._request_identity, server._request_identity.set(owner)),
        (server._request_role, server._request_role.set("viewer")),
        (server._request_may_name, server._request_may_name.set(["viewer"])),
        (server._request_org_id, server._request_org_id.set("acme")),
    )
    try:
        with patch("provisa.core.repositories.data_product.list_all", AsyncMock(return_value=[])):
            _content, structured = await mcp.call_tool("list_data_products", {})
    finally:
        for var, token in tokens:
            var.reset(token)
    assert structured == {"result": []}


async def test_a_decision_through_mcp_applies_with_no_idempotency_key(monkeypatch):
    # REQ-2216: a decide call reads its Idempotency-Key header; the request a tool hands its
    # router is the server's shim, which carries no key, so the decision is simply carried out.
    from unittest.mock import AsyncMock

    from provisa.api import idempotency
    from provisa.api.mcp import model_tools as mt
    from provisa.api.mcp.server import build_mcp_server

    monkeypatch.setenv("PROVISA_MCP_ROLE", "curator")
    fake_state = _make_state()
    fake_state.contexts["curator"] = fake_state.contexts["analyst"]
    fake_state.roles = {"curator": {"capabilities": ["dq_rw"]}}
    monkeypatch.setattr("provisa.api.app.state", fake_state)
    run = AsyncMock(return_value={"id": 9})

    async def decide(state, role, request, *args):
        return await idempotency.once(_FakePool(), request, run)  # type: ignore[arg-type]

    monkeypatch.setattr(mt, "decide_profile_constraint", decide)
    act_for(monkeypatch, fake_state)
    mcp = build_mcp_server(fake_state)
    await mcp.call_tool(
        "decide_profile_constraint",
        {"table_id": 5, "kind": "not_null", "column": "id", "status": "accepted"},
    )
    run.assert_awaited_once()


async def test_jev_tool_absent_without_api_key(monkeypatch):
    from provisa.api.mcp.server import build_mcp_server

    monkeypatch.delenv("TYPESAFEAI_API_KEY", raising=False)
    mcp = build_mcp_server(_make_state())
    names = {t.name for t in await mcp.list_tools()}
    assert "jev_evaluate" not in names


async def test_jev_tool_present_with_api_key(monkeypatch):
    from provisa.api.mcp.server import build_mcp_server

    monkeypatch.setenv("TYPESAFEAI_API_KEY", "ts_test_key")
    mcp = build_mcp_server(_make_state())
    names = {t.name for t in await mcp.list_tools()}
    assert "jev_evaluate" in names


async def test_jev_evaluate_calls_client_with_configured_key(state, monkeypatch):
    monkeypatch.setenv("TYPESAFEAI_API_KEY", "ts_test_key")
    # org_secrets.org_ai_key treats model_db=None as "no org override, env var only" — the sentinel
    # `object()` this fixture otherwise carries (for _catalog()'s truthiness check) isn't a real
    # Database and would blow up read_org_secret's `.acquire()` call.
    state.tenant_db = None
    state.model_db = state.tenant_db
    mock = AsyncMock(return_value={"answers": {"q1": {"noul": 0.7}}})
    monkeypatch.setattr("provisa.jev.client.evaluate", mock)
    result = await tools.jev_evaluate(
        state, "analyst", {"text": "hi"}, [{"id": "q1", "type": "noul"}]
    )
    assert result == {"answers": {"q1": {"noul": 0.7}}}
    mock.assert_awaited_once_with("ts_test_key", {"text": "hi"}, [{"id": "q1", "type": "noul"}])


async def test_jev_evaluate_requires_role(state, monkeypatch):
    monkeypatch.setenv("TYPESAFEAI_API_KEY", "ts_test_key")
    with pytest.raises(ValueError):
        await tools.jev_evaluate(state, "", None, [{"id": "q1", "type": "noul"}])


async def test_jev_evaluate_fails_loud_without_api_key(state, monkeypatch):
    monkeypatch.delenv("TYPESAFEAI_API_KEY", raising=False)
    state.tenant_db = None  # see note in test_jev_evaluate_calls_client_with_configured_key
    state.model_db = state.tenant_db
    from provisa.core.org_secrets import AiKeyRequired

    with pytest.raises(AiKeyRequired) as refused:
        await tools.jev_evaluate(state, "analyst", None, [{"id": "q1", "type": "noul"}])
    assert refused.value.code == "ai.key_required"


# --- REQ-1847: GraphQL field-name authority --------------------------------


async def test_graphql_field_names_returns_the_compiled_schemas_real_names(state, monkeypatch):
    from unittest.mock import patch

    with patch(
        "provisa.api.admin._graphql_field_name.resolve_graphql_field_name",
        return_value="s__orders",
    ) as resolver:
        result = await catalog_commands.graphql_field_names(state, "analyst", "sales", "orders")

    resolver.assert_called_once_with(domain_id="sales", schema_name="public", table_name="orders")
    assert result["table_field"] == "s__orders"
    assert result["grpc_query_method"] == "QuerySOrders"
    assert result["grpc_aggregate_method"] == "QuerySOrdersAggregate"
    assert result["jsonapi_path"] == "/data/jsonapi/sales/orders?page[size]=20"
    assert result["openapi_path"] == "GET /data/rest/sales/orders?limit=20"
    assert result["columns"] == [
        {"name": "id", "graphql_name": "id"},
        {"name": "customer_id", "graphql_name": "customerId"},
    ]


async def test_graphql_field_names_jsonapi_openapi_paths_use_the_raw_domain_id(state):  # REQ-1851
    # sql-safe schema name ("pet_store") differs from the raw domain id ("pet-store") the
    # JSON:API/OpenAPI routers actually key on — reproduced live: reassembling the path from the
    # sql-safe schema 404s. jsonapi_path/openapi_path must use the raw meta.domain_id instead.
    from unittest.mock import patch

    hyphen_meta = TableMeta(
        table_id=3,
        field_name="pets",
        type_name="Pets",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="pets",
        domain_id="pet-store",
    )
    state.contexts["analyst"].tables["pets"] = hyphen_meta

    async def _fake_describe(_state, _role, _schema, _table):
        return {"columns": []}

    with (
        patch(
            "provisa.api.admin._graphql_field_name.resolve_graphql_field_name",
            return_value="ps__pets",
        ),
        patch.object(catalog_commands, "describe_table", _fake_describe),
    ):
        result = await catalog_commands.graphql_field_names(state, "analyst", "pet_store", "pets")

    assert result["jsonapi_path"] == "/data/jsonapi/pet-store/pets?page[size]=20"
    assert result["openapi_path"] == "GET /data/rest/pet-store/pets?limit=20"


async def test_graphql_field_names_unknown_table_raises(state):
    with pytest.raises(ApiError) as refused:
        await catalog_commands.graphql_field_names(state, "analyst", "sales", "ghost")
    assert (refused.value.status_code, refused.value.code) == (404, "schema.table_not_found")


async def test_graphql_field_names_not_in_any_compiled_schema_raises(state):
    from unittest.mock import patch

    with patch(
        "provisa.api.admin._graphql_field_name.resolve_graphql_field_name",
        return_value=None,
    ):
        with pytest.raises(ApiError) as refused:
            await catalog_commands.graphql_field_names(state, "analyst", "sales", "orders")
    assert (refused.value.status_code, refused.value.code) == (404, "schema.table_not_in_graphql")


# --- REQ-1848: Cypher field-name authority -----------------------------------


async def test_cypher_field_names_returns_the_compiled_label_maps_real_names(state, monkeypatch):
    from unittest.mock import Mock

    fake_node = SimpleNamespace(
        label="Sales:Orders",
        id_column="id",
        physical_properties={"id": "id", "customerId": "customer_id"},
    )
    # The table's relationships are the label map's: here it has none.
    fake_label_map = SimpleNamespace(nodes={"Orders": fake_node}, aliases={})
    builder = Mock(return_value=fake_label_map)
    stand_in_label_map(monkeypatch, builder)
    result = await catalog_commands.cypher_field_names(state, "analyst", "sales", "orders")

    builder.assert_called_once()
    assert result["label"] == "Sales:Orders"
    assert result["id_property"] == "id"
    assert result["columns"] == [
        {"name": "id", "cypher_property": "id"},
        {"name": "customer_id", "cypher_property": "customerId"},
    ]
    assert result["node_pattern"] == "(n:Sales:Orders)"
    assert result["relationships"] == []


async def test_cypher_field_names_unknown_table_raises(state):
    with pytest.raises(ApiError) as refused:
        await catalog_commands.cypher_field_names(state, "analyst", "sales", "ghost")
    assert (refused.value.status_code, refused.value.code) == (404, "schema.table_not_found")


async def test_cypher_field_names_not_in_compiled_graph_schema_raises(state, monkeypatch):
    fake_label_map = SimpleNamespace(nodes={})
    stand_in_label_map(monkeypatch, lambda *_a: fake_label_map)
    with pytest.raises(ApiError) as refused:
        await catalog_commands.cypher_field_names(state, "analyst", "sales", "orders")
    assert (refused.value.status_code, refused.value.code) == (404, "schema.table_not_in_cypher")


# --- REQ-1852: full NL-pipeline generation for all Explore surfaces --------


class _FakeJobStore:
    """Minimal in-process stand-in for InMemoryJobStore/RedisJobStore — just enough for
    generate_explore_queries' put/get round trip."""

    def __init__(self):
        self.job = None

    async def put(self, job):
        self.job = job

    async def get(self, job_id):
        return self.job


async def test_generate_explore_queries_returns_per_target_queries_and_errors(state):
    from unittest.mock import patch

    from provisa.nl.job import BranchResult

    state.config.nl = SimpleNamespace(rate_limit=None)  # no rate_limiter configured -> skipped
    fake_store = _FakeJobStore()

    async def fake_run_nl_job(
        job_id,
        question,
        role,
        app_state,
        job_store,
        llm,
        strict=False,
        *,
        deliver,
        scope,
        languages,
    ):
        job = await job_store.get(job_id)
        job.branches["sql"] = BranchResult(query="SELECT 1", error=None)
        job.branches["graphql"] = BranchResult(query=None, error="NOT_APPLICABLE")

    with (
        patch("provisa.nl.job.make_job_store", return_value=fake_store),
        patch("provisa.core.org_settings.resolve_org_config", AsyncMock(return_value={})),
        patch("provisa.core.org_secrets.read_org_api_keys", AsyncMock(return_value={})),
        patch("provisa.llm.client.ProvisaLLMClient"),
        patch("provisa.nl.runner.run_nl_job", fake_run_nl_job),
    ):
        result = await search_commands.generate_explore_queries(
            state, "analyst", "top orders by revenue"
        )

    assert result["sql"] == {"query": "SELECT 1", "error": None}
    assert result["graphql"] == {"query": None, "error": "NOT_APPLICABLE"}


async def test_generate_explore_queries_enforces_the_same_nl_rate_limit(state):
    state.config.nl = SimpleNamespace(rate_limit=5)
    state.rate_limiter = SimpleNamespace(allow=AsyncMock(return_value=(False, 12.0)))

    with pytest.raises(ApiError, match="rate limit") as refused:
        await search_commands.generate_explore_queries(state, "analyst", "top orders by revenue")
    assert (refused.value.status_code, refused.value.code) == (429, "commands.nl_rate_limited")
    assert refused.value.headers == {"Retry-After": "12"}

    state.rate_limiter.allow.assert_called_once_with("rl:nl:analyst", 5, 60.0)


async def test_pinned_stdio_role_requires_env(monkeypatch):
    from provisa.api.mcp import server

    monkeypatch.delenv("PROVISA_MCP_ROLE", raising=False)
    with pytest.raises(ValueError):
        server._pinned_stdio_role()


async def test_mcp_server_not_started_in_high_security_mode(monkeypatch):
    """REQ-693: a tool call hands rows to a model as text, so the port never opens."""
    from provisa.api.mcp import server

    monkeypatch.setenv("PROVISA_MCP_PORT", "8100")
    assert server.start_mcp_server(SimpleNamespace(security_high=True)) is None


async def test_run_sql_forces_a_delivery_and_answers_its_handle(state, monkeypatch):
    """REQ-1194: ``redirect`` delivers the whole result to the results store; the tool answers the
    handle and no rows. A format that is no format is refused by name."""
    import provisa.pgwire._pipeline as pipeline

    plan = pipeline._Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="pg",
        dialect="trino",
        physical_sql="SELECT 1",
    )
    govern = AsyncMock(return_value=plan)
    handle = {"sink": "object-store", "redirect_url": "https://x/r", "row_count": 2}
    execute = AsyncMock(return_value=QueryResult(rows=[], column_names=[], redirect=handle))
    monkeypatch.setattr(pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(pipeline, "_execute_plan", execute)
    monkeypatch.setattr(
        "provisa.executor.redirect.request_redirect_config",
        lambda threshold: SimpleNamespace(default_format=None, threshold=threshold),
    )

    result = await tools.run_sql(
        state, "analyst", "SELECT * FROM sales.orders", redirect=True, redirect_format="parquet"
    )
    assert result["redirect"] == handle and result["rows"] == [] and result["total_rows"] == 2
    deliver = govern.await_args.kwargs["deliver"]
    assert deliver is not None and deliver.output_format == "parquet"

    from provisa.executor.redirect import RedirectFormatUnknown

    with pytest.raises(RedirectFormatUnknown):
        await tools.run_sql(state, "analyst", "SELECT 1", redirect=True, redirect_format="xlsx")


async def test_a_local_call_naming_a_role_beyond_its_pin_is_recorded_and_ends_its_session(
    monkeypatch, _role_probe_events, tmp_path
):  # REQ-2076
    from provisa.api.mcp import sessions
    from provisa.api.mcp.server import build_mcp_server
    from provisa.core.platform_state import mcp_sessions
    from tests.unit.mcp_session_store import session_db

    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    fake_state = _make_state()
    fake_state.org_id = "root"  # the deployment's org, which a local call is served in
    monkeypatch.setattr("provisa.api.app.state", fake_state)
    act_for(monkeypatch, fake_state)
    mcp = build_mcp_server(fake_state)
    db = fake_state.platform_state_db = session_db(tmp_path)
    opened = await mcp_sessions.find(db, await mcp_sessions.open_session(db, None), None)
    assert opened is not None
    token = sessions._current.set(opened)
    try:
        with pytest.raises(Exception, match="not among the roles this MCP server was given"):
            await mcp.call_tool("list_schemas", {"role": "admin"})
    finally:
        sessions._current.reset(token)
    [event] = _role_probe_events
    assert (event.transport, event.requested, event.endpoint) == ("stdio", "admin", "list_schemas")
    assert await mcp_sessions.find(db, opened.session_id, None) is None


async def test_a_request_in_an_ended_session_is_told_its_session_is_over(tmp_path):  # REQ-2076
    from provisa.api.mcp import sessions
    from provisa.core.platform_state import mcp_sessions
    from tests.unit.mcp_session_store import session_db

    reached: list = []

    async def _app(scope, receive, send):
        reached.append(scope)

    async def _receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    sent: list = []

    async def _send(message):
        sent.append(message)

    db = session_db(tmp_path)
    over = await mcp_sessions.open_session(db, None)
    serving = sessions.serving(
        _app,
        SimpleNamespace(platform_state_db=db),
        path="/mcp",
        principal=lambda: None,
        max_body=1024,
    )
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": [(b"mcp-session-id", over.encode())],
    }
    await serving(scope, _receive, _send)
    assert len(reached) == 1 and sent == []
    await mcp_sessions.end(db, over)
    await serving(scope, _receive, _send)
    assert len(reached) == 1 and sent[0]["status"] == 404


async def test_a_session_lasts_while_it_is_used_and_is_deleted_once_left(tmp_path, monkeypatch):
    """REQ-1900: each use renews a session; one unused for the idle period is over, and its row
    goes when a later session opens, so abandoned sessions do not pile up."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from provisa.core.platform_state import mcp_sessions
    from provisa.core.schema_admin import mcp_sessions as rows
    from tests.unit.mcp_session_store import session_db

    clock = [datetime(2026, 1, 1, tzinfo=UTC)]
    monkeypatch.setattr(mcp_sessions, "_now", lambda: clock[0])
    db = session_db(tmp_path)
    used = await mcp_sessions.open_session(db, "alice")
    left = await mcp_sessions.open_session(db, "alice")
    nearly = mcp_sessions.IDLE - timedelta(minutes=1)
    clock[0] += nearly
    assert await mcp_sessions.find(db, used, "alice") is not None
    clock[0] += nearly
    assert await mcp_sessions.find(db, used, "alice") is not None
    assert await mcp_sessions.find(db, left, "alice") is None
    another = await mcp_sessions.open_session(db, "bob")
    async with db.acquire() as conn:
        held = {r[0] for r in (await conn.execute_core(select(rows.c.session_id))).fetchall()}
    assert held == {used, another}


async def test_a_group_added_to_a_session_that_has_ended_is_refused(tmp_path):
    from provisa.core.platform_state import mcp_sessions
    from tests.unit.mcp_session_store import session_db

    db = session_db(tmp_path)
    session = await mcp_sessions.open_session(db, None)
    await mcp_sessions.end(db, session)
    with pytest.raises(mcp_sessions.SessionOver, match="has ended"):
        await mcp_sessions.add_tool_group(db, session, "graph")


async def test_a_model_tool_acts_as_the_role_the_call_resolved_to(monkeypatch):
    # REQ-2152: the catalog a model tool reads and edits is its acting role's (catalog_scope reads
    # request.state.role), so the request the tool is handed names that role.
    from provisa.api.mcp import model_tools
    from provisa.api.mcp.server import build_mcp_server

    monkeypatch.setenv("PROVISA_MCP_ROLE", "curator")
    fake_state = _make_state()
    fake_state.contexts["curator"] = fake_state.contexts["analyst"]
    fake_state.roles = {"curator": {"capabilities": ["table_registration"]}}
    monkeypatch.setattr("provisa.api.app.state", fake_state)
    seen: list = []

    async def _fakes(state, role, request, table_id):  # noqa: ARG001
        seen.append(request)
        return {"columns": []}

    monkeypatch.setattr(model_tools, "get_table_fakes", _fakes)
    act_for(monkeypatch, fake_state)
    mcp = build_mcp_server(fake_state)
    await mcp.call_tool("get_table_fakes", {"table_id": 1})
    assert [r.state.role for r in seen] == ["curator"]
