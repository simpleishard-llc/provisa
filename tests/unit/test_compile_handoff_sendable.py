# Copyright (c) 2026 Kenneth Stott
# Canary: 6e0c1a52-3f7d-4b8e-9a21-d4c7b5e8f309
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SQL the GraphQL page shows and hands to SQL Explorer is a statement the role can send
itself: the compiled statement before governance, which is applied again when it runs. It names
none of Provisa's own relations (``_provisa_source``, REQ-266), so the Explorer's run of it as
the same role is not refused V008, and governance is not shown twice."""

# Requirements: REQ-266, REQ-603

from __future__ import annotations

import pytest

import provisa.api.app as app_mod
from provisa.api.admin import dev_queries
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.params import extract_params_comment
from provisa.compiler.rls import RLSContext
from provisa.core.domain_policy import RESERVED_PREFIX
from provisa.federation.replica_address import ReplicaRoutes
from provisa.pgwire import _pipeline
from tests.role_state import RoleState
from tests.unit.test_sql_gen import _build_schema_and_ctx

pytestmark = pytest.mark.asyncio

_QUERY = "query { orders(limit: 25) { id customerId } }"


def _table(table_id: int, name: str, columns: list[str]) -> dict:
    return {
        "id": table_id,
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": name,
        "columns": [{"column_name": c, "visible_to": ["analyst"]} for c in columns],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


_TABLES = [
    _table(1, "orders", ["id", "customer_id", "amount", "region", "status", "created_at"]),
    _table(2, "customers", ["id", "name", "email"]),
]


def _state():
    schema, ctx = _build_schema_and_ctx(tables=_TABLES, role_id="analyst")
    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"], "max_rows": 50}
    return RoleState(
        schemas={"analyst": schema},
        contexts={"analyst": ctx},
        rls_contexts={"analyst": RLSContext(rules={1: "customer_id = 7"})},
        roles={"analyst": role},
        masking_rules={},
        table_path_maps={
            "analyst": {
                t["table_name"]: {"domain_id": t["domain_id"], "path_name": t["table_name"]}
                for t in _TABLES
            }
        },
        tables=_TABLES,
        relationships=[],
        source_types={"sales-pg": "postgresql"},
        source_dialects={"sales-pg": "postgres"},
        source_catalogs={},
        metrics={},
        federation_engine=None,
        view_sql_map=None,
        kafka_table_configs=None,
        security_high=False,
        admin_db=None,
        compiled_query_cache=CompiledQueryCache(),
        routing_cache=CompiledQueryCache(),
        replica_routes=ReplicaRoutes(),
        schema_boot_id="test-boot",
        schema_version=1,
        model_stamp=1,
    )


async def _handed(monkeypatch) -> str:
    monkeypatch.setattr(app_mod, "state", _state(), raising=False)
    ((result,),) = [await dev_queries.compile_query("analyst", _QUERY, None)]
    return result["semantic_sql"]


async def test_the_sql_handed_names_none_of_provisas_own(monkeypatch):
    handed = await _handed(monkeypatch)
    assert RESERVED_PREFIX not in handed.lower(), handed


async def test_the_sql_handed_is_governed_as_the_role_sending_it(monkeypatch):
    # SQL Explorer sends the text as the role's own statement: governed, never refused V008.
    sql, _params = extract_params_comment(await _handed(monkeypatch))
    governed = await _pipeline.govern_statement(sql, "analyst")
    shown = governed.tree.sql(dialect="postgres")
    # Governance applied once, by the run: the row rule is the run's.
    assert 'customer_id" = 7' in shown or "customer_id = 7" in shown, shown
