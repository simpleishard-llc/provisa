# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1e7a3d-92b4-4f0e-8d16-3a7b0c9e42f1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 (amended 2026-12-02): a request's SQL travels the pipeline as one SQLGlot expression.

The SQL parses of one request are counted: every SQLGlot parse goes through
``Dialect.parse`` / ``Dialect.parse_into`` (``parse_one``, ``parse``, ``maybe_parse`` of text,
``transpile``, ``exp.condition`` of text all do), so those two are counted, and the statement's
plan is built cold (every per-process memo cleared) through the one pipeline to its route.

Two requests: a governed multi-join statement as a client sends it over pgwire (a row rule and a
mask on the joined table), parsed once, and the statement the GraphQL compiler generates for a
nested query, handed over as the tree it built and parsed never.
"""

# Requirements: REQ-913

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot.expressions as exp
from graphql import parse
from sqlglot.dialects.dialect import Dialect

from tests.sql_text import entry_statement
from provisa.audit.context import audit_identity_scope
from provisa.cache.store import NoopCacheStore
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_gen import compile_query
from provisa.federation.replica_address import ReplicaRoutes
from provisa.pgwire import _pipeline, governed_plan
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.bind_style import DOLLAR
from tests.role_state import RoleState
from tests.unit.test_sql_gen import _build_schema_and_ctx
from tests.bound_statements import handed

pytestmark = pytest.mark.asyncio

ORDERS, CUSTOMERS = 1, 2

GOVERNED_JOIN = (
    "SELECT o.id, o.amount, c.name, c.email FROM sales.orders o "
    "JOIN sales.customers c ON c.id = o.customer_id "
    "WHERE o.amount > 10 ORDER BY o.id LIMIT 50"
)
GRAPHQL = "{ orders(limit: 50) { id amount customer { name email } } }"


def _tables() -> list[dict]:
    def table(table_id: int, name: str, columns: tuple[str, ...]) -> dict:
        return {
            "id": table_id,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "sales",
            "table_name": name,
            "columns": [{"column_name": c, "visible_to": ["analyst"]} for c in columns],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }

    return [
        table(ORDERS, "orders", ("id", "customer_id", "amount")),
        table(CUSTOMERS, "customers", ("id", "name", "email", "region")),
    ]


def _state():
    from provisa.compiler.introspect import ColumnMetadata

    tables = _tables()
    column_types = {
        ORDERS: [
            ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
            ColumnMetadata(column_name="customer_id", data_type="integer", is_nullable=False),
            ColumnMetadata(column_name="amount", data_type="decimal(10,2)", is_nullable=False),
        ],
        CUSTOMERS: [
            ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
            ColumnMetadata(column_name="name", data_type="varchar(100)", is_nullable=False),
            ColumnMetadata(column_name="email", data_type="varchar(100)", is_nullable=False),
            ColumnMetadata(column_name="region", data_type="varchar(10)", is_nullable=False),
        ],
    }
    schema, ctx = _build_schema_and_ctx(
        tables=tables,
        relationships=[
            {
                "id": "ord-cust",
                "source_table_id": ORDERS,
                "target_table_id": CUSTOMERS,
                "source_column": "customer_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ],
        role_id="analyst",
        column_types=column_types,
    )
    state = RoleState(
        admin_db=None,
        schemas={"analyst": schema},
        contexts={"analyst": ctx},
        rls_contexts={"analyst": RLSContext(rules={CUSTOMERS: as_rule("region = 'EU'")})},
        roles={"analyst": {"id": "analyst", "capabilities": [], "domain_access": ["*"]}},
        masking_rules={
            (CUSTOMERS, "analyst"): {
                "email": (MaskingRule(mask_type=MaskType.constant, value="***"), "varchar")
            }
        },
        tables=tables,
        relationships=[],
        metrics={},
        source_types={"sales-pg": "postgresql"},
        source_dialects={"sales-pg": "postgres"},
        source_catalogs={"sales-pg": "sales_pg"},
        source_pools=handed(
            SimpleNamespace(
                source_ids=["sales-pg"],
                bind_style=lambda _sid: DOLLAR,
                has=lambda sid: sid == "sales-pg",
            )
        ),
        response_cache_store=NoopCacheStore(),
        federation_engine=None,
        view_sql_map=None,
        security_high=False,
        schema_boot_id="parse-count",
        schema_version=1,
        compiled_query_cache=CompiledQueryCache(),
        routing_cache=CompiledQueryCache(),
        replica_routes=ReplicaRoutes(),
        model_stamp=1,
        schema_build_cache={"column_types": column_types},
    )
    # As the runtime of a production environment holding every source bound.
    state._active_runtime = lambda: SimpleNamespace(
        unbound_sources=frozenset(), env="prod", mutation_handling=None
    )
    return state


_STATEMENTS = (exp.Query, exp.Insert, exp.Update, exp.Delete, exp.Merge)


@contextmanager
def _counting() -> Iterator[Counter[str]]:
    """Every SQLGlot parse of a statement made inside, by the pipeline module and line that asked
    for it. A parse into a type name or a column (a builder's ``exp.cast(x, "int")``) is no
    statement and not counted."""
    import inspect

    counts: Counter[str] = Counter()
    real_parse, real_into = Dialect.parse, Dialect.parse_into

    def where() -> str:
        for frame in inspect.stack()[2:]:
            name = frame.filename
            if "/provisa/" in name and "/sqlglot/" not in name:
                return f"{name.split('/provisa/', 1)[1]}:{frame.lineno}"
        return "?"

    def count(parsed: list) -> list:
        if any(isinstance(tree, _STATEMENTS) for tree in parsed):
            counts[where()] += 1
        return parsed

    def parse_(self, sql, **opts):
        return count(real_parse(self, sql, **opts))

    def parse_into_(self, expression_type, sql, **opts):
        return count(real_into(self, expression_type, sql, **opts))

    Dialect.parse, Dialect.parse_into = parse_, parse_into_  # type: ignore[method-assign]
    try:
        yield counts
    finally:
        Dialect.parse, Dialect.parse_into = real_parse, real_into  # type: ignore[method-assign]


def _cold(state) -> None:
    """The plan stores emptied and the generation moved on: the request is planned cold."""
    state.compiled_query_cache = CompiledQueryCache()
    state.routing_cache = CompiledQueryCache()
    state.schema_version += 1


@pytest.fixture
def planning(monkeypatch):
    import provisa.api.app as app_mod

    state = _state()
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    with audit_identity_scope("u-1", "test"):
        yield state


async def _plan_sql(state):
    _cold(state)
    return await _pipeline._govern_and_route(GOVERNED_JOIN, "analyst")


def _graphql_compiled(state):
    return compile_query(parse(GRAPHQL), state.contexts["analyst"])[0]


async def _plan_graphql(state, compiled):
    _cold(state)
    return await _pipeline._govern_and_route_compiled(
        entry_statement(compiled.sql),
        "analyst",
        state=state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=True,
        compiled=compiled,
    )


async def test_a_governed_join_parses_once(planning):
    await _plan_sql(planning)  # the modules a request imports, imported (their templates parsed)
    with _counting() as counts:
        plan = await _plan_sql(planning)
    assert plan.sql
    print(f"\nSQL request: {sum(counts.values())} parses: {dict(counts)}")
    assert sum(counts.values()) == 1, dict(counts)


async def test_a_graphql_statement_is_never_parsed(planning):
    # The compiler hands its statement over as the tree it built (CompiledQuery.statement_tree):
    # the pipeline governs that tree and parses no SQL text of the request.
    compiled = _graphql_compiled(planning)
    assert compiled.statement_tree is not None
    await _plan_graphql(planning, compiled)  # the modules a request imports, imported
    with _counting() as counts:
        plan = await _plan_graphql(planning, compiled)
    assert plan.sql
    print(f"\nGraphQL request: {sum(counts.values())} parses: {dict(counts)}")
    assert sum(counts.values()) == 0, dict(counts)
