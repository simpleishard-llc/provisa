# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c6e-9b42-4d7a-8f01-2c5e7d9a4b13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for the governed-metric projections (REQ-1319).

Covers the system commands behind the MCP tools (REQ-1008: provisa.list_metrics visible_to
filtering, provisa.query_metric semantic-SQL construction + unknown-metric error +
governed-pipeline routing, and the caller's role admitted by the command)
and the pgwire catalog projection (reserved `metrics` namespace, one relation
per visible metric with a single `value` column, pg_description text).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlglot.errors import ParseError

from provisa.api import metric_commands
from provisa.api.mcp import tool_commands
from provisa.executor.result import QueryResult
from tests.role_state import RoleState

# --- fixtures ---------------------------------------------------------------


def _metric(name: str, visible_to: list[str], **kw) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        expression=kw.get("expression", "SUM(orders.amount)"),
        datatype=kw.get("datatype"),
        description=kw.get("description"),
        ai_context=kw.get("ai_context"),
        visible_to=visible_to,
        from_fact=kw.get("from_fact"),
    )


def _make_state():
    """Fake AppState: two role contexts + the metric registry with mixed visibility."""
    registry = [
        _metric(
            "net_revenue",
            ["analyst", "hr"],  # REQ-2153: a grant names its roles
            datatype="decimal",
            description="Net revenue",
            ai_context="Revenue after refunds.",
        ),
        _metric("headcount", ["hr"], from_fact="employees", expression="COUNT(employees.id)"),
    ]
    from provisa.core.builtin_commands import declared

    # REQ-1008: the system commands, granted to the two roles as the build widens viewer's grant.
    commands = {}
    for fn in declared():
        if fn["name"] in tool_commands.COMMAND_OF.values():
            fn["visible_to"] = ["analyst", "hr"]
            commands[fn["name"]] = fn
    return RoleState(
        # Each role's compiled context: the tables and columns it is served (role_visibility).
        contexts={
            "analyst": SimpleNamespace(
                tables={
                    "orders": SimpleNamespace(table_id=1),
                    "customers": SimpleNamespace(table_id=2),
                },
                physical_to_sql={(1, "region"): "region", (2, "segment"): "segment"},
            ),
            "hr": SimpleNamespace(
                tables={
                    "orders": SimpleNamespace(table_id=1),
                    "employees": SimpleNamespace(table_id=3),
                },
                physical_to_sql={(1, "region"): "region", (3, "dept"): "dept"},
            ),
        },
        # The registry the build publishes (state.metrics): fact-derived metrics included, which
        # the loaded config never holds.
        metrics={m.name: m for m in registry},
        # The tables and relationships the build publishes, which a metric's dimensions are
        # computed from (REQ-1319).
        tables=[
            {
                "id": 1,
                "table_name": "orders",
                "columns": [
                    {"column_name": c, "is_primary_key": c == "id"}
                    for c in ("id", "customer_id", "amount", "region")
                ],
            },
            {
                "id": 2,
                "table_name": "customers",
                "columns": [
                    {"column_name": c, "is_primary_key": c == "id"} for c in ("id", "segment")
                ],
            },
            {
                "id": 3,
                "table_name": "employees",
                "columns": [
                    {"column_name": c, "is_primary_key": c == "id"} for c in ("id", "dept")
                ],
            },
        ],
        relationships=[
            {
                "source_table_id": 1,
                "source_column": "customer_id",
                "target_table_id": 2,
                "target_column": "id",
                "cardinality": "many-to-one",
                "via_table_id": None,
            }
        ],
        config=SimpleNamespace(metrics=[]),
        tracked_functions=commands,
        tracked_webhooks={},
        roles={
            r: {"id": r, "capabilities": ["catalog_read"], "domain_access": ["meta"]}
            for r in ("analyst", "hr")
        },
    )


@pytest.fixture
def state():
    return _make_state()


# --- list_metrics -----------------------------------------------------------


async def test_list_metrics_granted_to_the_role(state):
    result = await metric_commands.list_metrics({}, state, "analyst")
    assert result == [
        {
            "name": "net_revenue",
            "description": "Net revenue",
            "ai_context": "Revenue after refunds.",
            "datatype": "decimal",
            "from_fact": None,
            # REQ-1319: the server's one list -- the degenerate column and the dimension reached
            # many-to-one; never the key, the foreign key or the measure.
            "dimensions": ["orders.region", "customers.segment"],
        }
    ]


async def test_list_metrics_fact_dimensions(state):
    result = await metric_commands.list_metrics({}, state, "hr")
    dims = {m["name"]: m["dimensions"] for m in result}
    assert dims["headcount"] == ["employees.dept"]
    # REQ-1958: hr is not served customers, so customers.segment is never named to it.
    assert dims["net_revenue"] == ["orders.region"]


async def test_list_metrics_role_scoped_visibility(state):
    names = [m["name"] for m in await metric_commands.list_metrics({}, state, "hr")]
    assert names == ["net_revenue", "headcount"]


async def test_list_metrics_missing_role_raises(state):
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="no acting role"):
        await tool_commands.call(state, "", "list_metrics", {})


async def test_list_metrics_unknown_role_raises(state):
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="no acting role"):
        await tool_commands.call(state, "intruder", "list_metrics", {})


# --- _metric_sql ------------------------------------------------------------


def test_metric_sql_dimensions_and_filters():
    sql = metric_commands.metric_sql("net_revenue", ["region", "year"], "year >= 2024")
    assert sql == (
        "SELECT region, year, value FROM metrics.net_revenue "
        "WHERE year >= 2024 GROUP BY region, year"
    )


def test_metric_sql_no_dimensions_single_row():
    assert (
        metric_commands.metric_sql("net_revenue", [], None)
        == "SELECT value FROM metrics.net_revenue"
    )


def test_metric_sql_filters_without_dimensions():
    sql = metric_commands.metric_sql("net_revenue", [], "region = 'EU'")
    assert sql == "SELECT value FROM metrics.net_revenue WHERE region = 'EU'"


def test_metric_sql_filter_may_be_a_subquery():
    """A condition to SQL, though no Condition node to sqlglot."""
    sql = metric_commands.metric_sql("net_revenue", ["region"], "(SELECT TRUE)")
    assert sql == (
        "SELECT region, value FROM metrics.net_revenue WHERE (SELECT TRUE) GROUP BY region"
    )


@pytest.mark.parametrize(
    "filters",
    [
        "1 = 1; DELETE FROM sales.orders",
        "1 = 1; 2 = 2",
        "year = 1 UNION SELECT 1",
        "DELETE FROM sales.orders",
    ],
)
def test_metric_sql_refuses_filters_that_are_not_one_condition(filters):
    """Anything more was written into the metric's statement: a second statement ran with it."""
    with pytest.raises(ParseError):
        metric_commands.metric_sql("net_revenue", [], filters)


@pytest.mark.parametrize(
    "filters",
    [
        "1 = 1; DELETE FROM sales.orders",
        "1 = 1; 2 = 2",
        "year = 1 UNION SELECT 1",
        "DELETE FROM sales.orders",
    ],
)
def test_view_metrics_refuses_filters_that_are_not_one_condition(filters):
    """A view spec's filter is one condition too: anything more was written into the view's SQL."""
    from provisa.compiler.metric_expand import generate_view_metrics_sql
    from provisa.core.models import Metric, ViewMetricsSpec

    spec = ViewMetricsSpec(metrics=["order_count"], dimensions=["region"], filters=[filters])
    metrics = {"order_count": Metric(name="order_count", expression="COUNT(orders.id)")}
    tables = {"orders": {"id": 1, "columns": ["id", "region", "year"]}}
    with pytest.raises(ValueError, match="unparseable filter") as refused:
        generate_view_metrics_sql(spec, metrics, tables, [])
    assert isinstance(refused.value.__cause__, ParseError)


# --- query_metric -----------------------------------------------------------


def _call(metric: str, dimensions: str = "", filters: str | None = None) -> dict:
    """provisa.query_metric's arguments as a call binds them."""
    return {"metric": metric, "dimensions": dimensions, "filters": filters}


async def test_query_metric_unknown_metric_is_a_named_404(state):
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="ghost") as refused:
        await metric_commands.query_metric(_call("ghost"), state, "analyst")
    assert (refused.value.status_code, refused.value.code) == (404, "schema.metric_not_found")


async def test_query_metric_invisible_metric_is_a_named_404(state):
    from provisa.api.errors import ApiError

    # headcount is visible only to hr — for analyst it is not found.
    with pytest.raises(ApiError, match="headcount") as refused:
        await metric_commands.query_metric(_call("headcount"), state, "analyst")
    assert refused.value.status_code == 404


async def test_query_metric_reads_a_fact_derived_metric_from_the_registry(state, monkeypatch):
    """A fact's metric (REQ-1320) is in the registry, never in the loaded config: it is found."""
    from provisa.api import metric_commands as mc

    executed: list[str] = []

    async def _execute(sql, role, _state):
        executed.append(sql)
        return QueryResult(rows=[(7,)], column_names=["value"])

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _execute)
    assert await mc.query_metric(_call("headcount"), state, "hr") == [{"value": 7}]
    assert executed == ["SELECT value FROM metrics.headcount"]


async def test_query_metric_routes_through_governed_pipeline(state, monkeypatch):
    import provisa.pgwire._pipeline as pipeline

    execute = AsyncMock(
        return_value=QueryResult(
            rows=[("EU", 10.5), ("US", 20.0)], column_names=["region", "value"]
        )
    )
    monkeypatch.setattr(pipeline, "execute_sql_batch", execute)

    result = await metric_commands.query_metric(
        _call("net_revenue", "region", "year >= 2024"), state, "analyst"
    )

    execute.assert_awaited_once_with(
        "SELECT region, value FROM metrics.net_revenue WHERE year >= 2024 GROUP BY region",
        "analyst",
        state,
    )
    assert result == [{"region": "EU", "value": 10.5}, {"region": "US", "value": 20.0}]


async def test_query_metric_governance_error_propagates(state, monkeypatch):
    import provisa.pgwire._pipeline as pipeline

    execute = AsyncMock(side_effect=PermissionError("denied"))
    monkeypatch.setattr(pipeline, "execute_sql_batch", execute)
    with pytest.raises(PermissionError):
        await metric_commands.query_metric(_call("net_revenue"), state, "analyst")


# --- pgwire catalog projection ----------------------------------------------


def _catalog_state(metrics: list) -> MagicMock:
    """Fake pgwire state mirroring tests/unit/pgwire/test_catalog.py, plus config metrics."""
    tm = SimpleNamespace(
        table_id=1,
        field_name="orders",
        catalog_name="provisa",
        schema_name="public",
        table_name="orders",
        domain_id="",
        source_id="",
        type_name="",
        source_type="",
        original_table_name="",
        display_name="",
        column_presets={},
    )
    ctx = MagicMock()
    ctx.tables = {"orders": tm}
    state = MagicMock()
    # A single-tenant deployment: its catalog serves the one database, provisa.
    state.multitenancy = False
    state.contexts = {"testrole": ctx}
    state.schema_build_cache = {
        "column_types": {
            1: [
                SimpleNamespace(
                    column_name="id",
                    data_type="integer",
                    is_nullable=False,
                    subtype=None,
                    native_type=None,
                )
            ]
        },
        "tables": [],
        "domains": [],
    }
    state.engine_conn = None
    state.config = SimpleNamespace(metrics=metrics)
    return state


def test_catalog_metrics_namespace_relation_and_description():
    from provisa.pgwire.catalog_populate import _build_catalog_db

    metrics = [
        _metric(
            "net_revenue",
            ["testrole"],
            datatype="decimal",
            ai_context="Revenue after refunds.",
        )
    ]
    db = _build_catalog_db("testrole", _catalog_state(metrics))

    ns = dict(db.execute("SELECT nspname, oid FROM _pg_namespace").fetchall())
    assert "metrics" in ns

    rel = db.execute(
        "SELECT oid, relnamespace FROM _pg_class WHERE relname = 'net_revenue'"
    ).fetchall()
    assert rel == [(60000, ns["metrics"])]

    cols = db.execute("SELECT attname FROM _pg_attribute WHERE attrelid = 60000").fetchall()
    assert cols == [("value",)]

    # description falls back to ai_context when no description is set (REQ-1319).
    desc = db.execute(
        "SELECT description FROM _pg_description WHERE objoid = 60000 AND objsubid = 0"
    ).fetchall()
    assert desc == [("Revenue after refunds.",)]


def test_catalog_metrics_visible_to_filters_role():
    from provisa.pgwire.catalog_populate import _build_catalog_db

    metrics = [
        _metric("net_revenue", ["testrole"]),
        _metric("headcount", ["hr"]),
    ]
    db = _build_catalog_db("testrole", _catalog_state(metrics))
    names = [r[0] for r in db.execute("SELECT relname FROM _pg_class").fetchall()]
    assert "net_revenue" in names
    assert "headcount" not in names


def test_metric_flight_info_shape():
    """REQ-1319: a metric flight descriptor carries the grain shape (dims + value)."""
    from provisa.api.flight.catalog import metric_to_flight_info

    info = metric_to_flight_info("net_revenue", ["region", "month"], description="Net revenue")
    names = [f.name for f in info.schema]
    assert names == ["region", "month", "value"]
    assert info.schema.metadata[b"metric"] == b"net_revenue"
    assert info.schema.metadata[b"description"] == b"Net revenue"
    assert [p.decode() for p in info.descriptor.path] == [
        "metrics",
        "net_revenue",
        "region",
        "month",
    ]
