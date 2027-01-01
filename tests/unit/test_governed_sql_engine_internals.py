# Copyright (c) 2026 Kenneth Stott
# Canary: 9d4e2a71-3c5b-4f86-b1e0-7a2c8d5f9e13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SECURITY (REQ-001, REQ-266): governed raw SQL reads only registered relations.

Every raw-SQL surface (pgwire, Flight SQL, /data/sql, the Cypher/NL SQL tabs) goes through
``validate_sql`` in the one pipeline. A relation there that is not a registered table — a DuckDB
system/meta table function (``duckdb_secrets()``, ``duckdb_settings()``, ``duckdb_databases()``),
a file reader (``read_csv('/etc/passwd')``) or a quoted file path DuckDB answers with a
replacement scan — is engine internals or the engine host's filesystem, not governed data. A role
with ``domain_access: ["*"]`` skipped the unregistered-relation check entirely, so such SQL reached
the engine: on DuckDB ``duckdb_secrets()`` prints http-secret headers (the ClickHouse
X-ClickHouse-Key) in clear text, and a quoted ``".../x.csv"`` reads a host file.
"""

from __future__ import annotations

import copy
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.federation.connector_base import Capability
from provisa.federation.replica_address import ReplicaRoutes
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from tests.role_state import RoleState

pytestmark = pytest.mark.asyncio

_ORDERS = TableMeta(
    table_id=1,
    field_name="orders",
    type_name="Orders",
    source_id="pg",
    catalog_name="pg",
    schema_name="sales",
    table_name="orders",
    domain_id="sales",
)
_TABLES = [
    {
        "id": 1,
        "source_id": "pg",
        "schema_name": "sales",
        "table_name": "orders",
        "domain_id": "sales",
        "columns": [
            {
                "column_name": "id",
                "data_type": "integer",
                "embedding": False,
                "native_type": None,
                "visible_to": ["analyst"],
            }
        ],
    }
]


#: The engine the state is bound to, as governance asks of it: whose functions a statement may call,
#: and what its connectors push down.
_ENGINE = SimpleNamespace(
    dialect="duckdb",
    connector_pushdown=lambda _source: Capability(predicate_pushdown=True, join_pushdown=True),
)


def _state(domain_access: list[str]) -> SimpleNamespace:
    ctx = CompilationContext()
    # Each state holds its own copy of the registry: a test that adds a column to its state's
    # table (test_embed_fn) must not add it to every later test's on the same worker.
    orders = copy.deepcopy(_ORDERS)
    # By its domain-prefixed field name too: a domain_prefix schema exposes it as ``sa__orders``,
    # its key and its field name the one name, as the context is built (compiler/context.py).
    prefixed = dataclasses.replace(orders, field_name="sa__orders")
    ctx.tables = {"orders": orders, "sa__orders": prefixed}
    return RoleState(
        admin_db=None,  # as AppState without a control plane: no debug-trace settings
        contexts={"analyst": ctx},
        rls_contexts={"analyst": RLSContext.empty()},
        roles={"analyst": {"id": "analyst", "capabilities": [], "domain_access": domain_access}},
        masking_rules={},
        tables=copy.deepcopy(_TABLES),
        source_types={"pg": "postgresql"},
        source_catalogs={},
        relationships=[],
        metrics={},
        federation_engine=_ENGINE,
        view_sql_map={},  # as the real state: a model with no view
        security_high=False,
        schema_boot_id="test-boot",
        schema_version=1,
        compiled_query_cache=CompiledQueryCache(),
        routing_cache=CompiledQueryCache(),
        # as the schema build publishes it: no table is served from a replica (REQ-826)
        replica_routes=ReplicaRoutes(),
        model_stamp=1,  # REQ-1914: the stamp the model was built at; the audit row records it
    )


class _Routed(Exception):
    """Raised by the routing stand-in: the statement cleared governance and reached routing."""


async def _govern(monkeypatch, sql: str, domain_access: list[str]) -> None:
    await _govern_state(monkeypatch, sql, _state(domain_access))


async def _govern_state(monkeypatch, sql: str, state: SimpleNamespace) -> None:
    """Run the statement through the pipeline top. Raises ``_Routed`` when it cleared
    governance (routing is where the engine would take it), else what governance raised."""
    import provisa.api.app as app_mod
    from provisa.pgwire import _pipeline

    monkeypatch.setattr(app_mod, "state", state, raising=False)

    async def _routing(*_args, **_kwargs):
        raise _Routed

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_routing)):
        await _pipeline._govern_and_route(sql, "analyst")


_ENGINE_INTERNALS = [
    "SELECT * FROM duckdb_secrets()",
    "SELECT name, value FROM duckdb_settings()",
    "SELECT path FROM duckdb_databases()",
    "SELECT * FROM read_csv('/etc/passwd')",
    'SELECT * FROM "/etc/hosts.csv"',
    # An API source's kept copy, by its schema and by the engine's own database: on an engine whose
    # SQL has no catalog the pipeline names one it put in itself the first way (REQ-2491).
    'SELECT * FROM org_acme_api_cache."r_80425e5b9017ff36"',
    'SELECT * FROM provisa.org_acme_api_cache."r_80425e5b9017ff36"',
    "SELECT o.id, (SELECT count(*) FROM duckdb_secrets()) AS n FROM sales.orders o",
    "SELECT o.id FROM sales.orders o JOIN duckdb_databases() d ON d.path = 'x'",
]


@pytest.mark.parametrize("domain_access", [["*"], ["sales"]])
@pytest.mark.parametrize("sql", _ENGINE_INTERNALS)
async def test_engine_internals_are_refused_before_routing(monkeypatch, sql, domain_access):
    with pytest.raises(PermissionError, match="V006"):
        await _govern(monkeypatch, sql, domain_access)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT o.id FROM sales.orders o",
        "SELECT o.id FROM sa__orders o",
        "WITH x AS (SELECT o.id FROM sales.orders o) SELECT id FROM x",
        "SELECT g FROM generate_series(1, 3) AS t(g)",
    ],
)
async def test_registered_relations_ctes_and_generators_still_route(monkeypatch, sql):
    with pytest.raises(_Routed):
        await _govern(monkeypatch, sql, ["*"])
