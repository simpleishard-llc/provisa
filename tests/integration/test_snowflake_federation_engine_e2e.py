# Copyright (c) 2026 Kenneth Stott
# Canary: 712607bd-8647-461a-beab-2f359744b78d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: Snowflake as the federation engine through the REAL query pipeline (REQ-988).

Mirrors the Databricks engine e2e: drive the real pipeline (compile → govern → catalog-physical →
transpile(..., "snowflake")) and execute the governed Snowflake SQL against a live account via the
Arrow read path (fetch_arrow_all / fetch_arrow_batches). SKIPPED here — no Snowflake account creds and
snowflake-connector-python is not installed in this environment (REQ-988). Set SNOWFLAKE_ACCOUNT /
SNOWFLAKE_USER / SNOWFLAKE_PASSWORD (and install the connector) to enable.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

# Skips when the driver is absent (current dev/CI) — the reason is explicit, never a silent pass.
pytest.importorskip("snowflake.connector", reason="snowflake-connector-python not installed")

_ENV = ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD")
_HAVE_CREDS = all(os.environ.get(v) for v in _ENV)
pytestmark.append(pytest.mark.skipif(not _HAVE_CREDS, reason=f"not set: {unset(*_ENV)}"))

from provisa.compiler.context import build_context  # noqa: E402
from provisa.compiler.introspect import ColumnMetadata  # noqa: E402
from provisa.compiler.parser import parse_query  # noqa: E402
from provisa.compiler.rls import RLSContext  # noqa: E402
from provisa.compiler.schema_gen import SchemaInput, generate_schema  # noqa: E402
from provisa.compiler.sql_gen import compile_query  # noqa: E402
from tests.sql_text import rewrite_semantic_to_catalog_physical  # noqa: E402
from provisa.compiler.stage2 import build_governance_context  # noqa: E402
from tests.sql_text import apply_governance  # noqa: E402
from provisa.federation.snowflake_runtime import SnowflakeFederationRuntime  # noqa: E402
from provisa.transpiler.transpile import transpile  # noqa: E402
from tests.integration.live_teardown import run_every, run_name  # noqa: E402
from tests.helpers import ALL_DATA_CAPABILITIES, registry_write_ops, registry_write_returns_rows  # noqa: E402

_ADMIN = {
    "description": "Test role.",
    "id": "admin",
    "capabilities": ALL_DATA_CAPABILITIES,
    "domain_access": ["*"],
}
# The run's own source id, so its own database (REQ-254): teardown drops exactly this run's.
_SRC = run_name("e2e-sf", "-")
_SCHEMA = "public"
_TABLE = "orders"


def _col(n: str, d: str = "varchar", nl: bool = True) -> ColumnMetadata:
    return ColumnMetadata(column_name=n, data_type=d, is_nullable=nl)


def _schema_input() -> SchemaInput:
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": _SRC,
                "domain_id": "sales",
                "schema_name": _SCHEMA,
                "table_name": _TABLE,
                "write_ops": registry_write_ops("snowflake"),
                "write_returns_rows": registry_write_returns_rows("snowflake"),
                "write_refused_forms": [],
                "columns": [
                    {"column_name": c, "visible_to": ["admin"]} for c in ("id", "region", "amount")
                ],
            }
        ],
        relationships=[],
        column_types={1: [_col("id", "integer", False), _col("region"), _col("amount", "double")]},
        naming_rules=[],
        role=_ADMIN,
        domains=[{"id": "sales", "description": "Sales"}],
        source_types={_SRC: "snowflake"},
    )


def _compile_to_snowflake(si: SchemaInput, gql: str, rls: RLSContext | None = None) -> str:
    schema = generate_schema(si)
    ctx = build_context(si)
    compiled = compile_query(parse_query(schema, gql, {}, ctx=ctx), ctx)[0]
    sql = compiled.sql
    if rls is not None:
        gov_ctx = build_governance_context("admin", rls, {}, ctx, si.tables, role=_ADMIN)
        sql = apply_governance(sql, gov_ctx)
    return transpile(rewrite_semantic_to_catalog_physical(sql, ctx), "snowflake", generated=True)


_CATALOG = _SRC.replace("-", "_")  # compiler catalog for source id (e2e_sf_<run>)


@pytest.fixture(scope="module", autouse=True)
def _warehouse_left_as_found():
    """The module's statements resume the Snowflake warehouse if it is suspended; it is suspended
    again after the module however it ends, unless it was running before (REQ-254). Module-scoped
    autouse: its state is read before, and the suspend runs after, every other fixture here."""
    from tests.integration.snowflake_warehouse import warehouse_in_use

    with warehouse_in_use(os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH")):
        yield


@pytest.fixture(scope="module")
def runtime():
    acct = os.environ["SNOWFLAKE_ACCOUNT"]
    user = os.environ["SNOWFLAKE_USER"]
    pw = os.environ["SNOWFLAKE_PASSWORD"]
    wh = os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH")
    # Percent-encode credentials: passwords may contain URL-reserved characters
    # (e.g. '#', '@', '/', ':') that would otherwise corrupt DSN parsing.
    url = (
        f"snowflake://{quote(user, safe='')}:{quote(pw, safe='')}"
        f"@{acct}/{_CATALOG}/{_SCHEMA}?warehouse={wh}"
    )
    rt = SnowflakeFederationRuntime(url=url)
    # Snowflake is a READ engine (REQ-988): seed the source table directly so the governed query has
    # data to read at the compiler's physical name (database=source catalog, schema, table).
    # The compiler emits quoted-lowercase physical names (e.g. "e2e_sf"."public"."orders");
    # Snowflake treats quoted identifiers as case-sensitive, so the seed DDL must quote them
    # too — unquoted DDL would fold to uppercase (E2E_SF) and the governed query wouldn't resolve.
    fq = f'"{_CATALOG}"."{_SCHEMA}"."{_TABLE}"'
    try:
        cur = rt.connection.cursor()
        try:
            cur.execute(f'CREATE DATABASE IF NOT EXISTS "{_CATALOG}"')
            cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{_CATALOG}"."{_SCHEMA}"')
            cur.execute(
                f'CREATE OR REPLACE TABLE {fq} ("id" NUMBER, "region" STRING, "amount" FLOAT)'
            )
            cur.execute(f"INSERT INTO {fq} VALUES (1,'west',100),(2,'east',200)")
        finally:
            cur.close()
        yield rt
    finally:
        from tests.integration.snowflake_warehouse import drop_database

        # Drop the whole database the fixture created (cascades schema + table), read back gone,
        # so runs never leak databases into the account -- also when the seed itself failed.
        run_every(
            [
                (f"drop database {_CATALOG}", lambda: drop_database(rt.connection, _CATALOG)),
                ("close the runtime", rt.close),
            ]
        )


@pytest.mark.asyncio
async def test_snowflake_engine_governed_query_round_trip(runtime):
    sql = _compile_to_snowflake(_schema_input(), "{ orders { id region amount } }")
    table = runtime.run_arrow(sql)
    assert table.num_rows == 2


@pytest.mark.asyncio
async def test_snowflake_engine_applies_rls(runtime):
    rls = RLSContext(rules={1: "region = 'west'"}, domain_rules={})
    sql = _compile_to_snowflake(_schema_input(), "{ orders { id region amount } }", rls=rls)
    assert "WHERE" in sql.upper()
    table = runtime.run_arrow(sql)
    assert all(r == "west" for r in table.column("region").to_pylist())


@pytest.mark.parametrize("terminal", ["arrow", "arrow stream", "rows"])
def test_snowflake_engine_binds_a_statements_values(runtime, terminal):
    """REQ-913: a statement with two values over a registered table, run as the engine runs it
    (``bound_physical``, then the backend's own terminal). Each value is bound where its ``$N``
    stood; a ``$2`` or a ``%`` inside a string is that string's, never a value or a column."""
    from provisa.federation.engine import build_snowflake_engine

    si = _schema_input()
    gql = '{ orders(where: { region: { eq: "east" }, amount: { gt: 150 } }) { id region amount } }'
    ctx = build_context(si)
    compiled = compile_query(parse_query(generate_schema(si), gql, {}, ctx=ctx), ctx)[0]
    assert sorted(compiled.params, key=str) == [150, "east"]
    rls = RLSContext(
        rules={1: "region <> '$2' AND region NOT LIKE '%w%' AND region <> '%(p1)s'"},
        domain_rules={},
    )
    gov_ctx = build_governance_context("admin", rls, {}, ctx, si.tables, role=_ADMIN)
    physical_pg = rewrite_semantic_to_catalog_physical(apply_governance(compiled.sql, gov_ctx), ctx)

    backend = build_snowflake_engine().backend
    backend._runtime = runtime  # the fixture's database, which holds the registered table
    tree = backend.lower_physical(backend.statement(physical_pg), generated=True)
    state = SimpleNamespace(config=None)
    statement = backend.bound_physical(tree, compiled.params)
    assert "'$2'" in statement.text
    if terminal == "arrow":
        rows = backend.execute_arrow(state, statement).to_pylist()
    elif terminal == "arrow stream":
        _schema, batches = backend.execute_stream(state, statement)
        rows = [row for batch in batches for row in batch.to_pylist()]
    else:
        result = backend.execute_sync(state, statement)
        rows = [dict(zip(result.column_names, row)) for row in result.iter_rows()]
    assert [(int(r["id"]), r["region"], float(r["amount"])) for r in rows] == [(2, "east", 200.0)]


@pytest.mark.asyncio
async def test_snowflake_export_view_exists_where_the_export_addresses_it(runtime):
    """REQ-1912: the reconcile publishes a SECURE VIEW of each replica in the export schema; the
    Horizon export shares and comments the object at the address it is handed for that table.
    Both are one address, so the export finds the view — and nothing is created at the table's
    registered address."""
    from provisa.api.metadata_export.model import AssetKind, AssetRef
    from provisa.api.metadata_export.snowflake_horizon import PublishedAddresses, _object_kind
    from provisa.federation.replica_address import export_view_address, replica_address

    identity = {"source_id": "evt-api", "schema_name": _SCHEMA, "table_name": "events"}
    replica = replica_address(org_id="itest", **identity)
    view = export_view_address(org_id="itest", **identity)
    columns = [("id", "integer"), ("kind", "text")]
    await runtime.reconcile_replica(
        schema=replica.schema, table=replica.table, columns=columns, pk_columns=["id"]
    )
    await runtime.publish_replica_view(
        view_schema=view.schema,
        view_table=view.table,
        schema=replica.schema,
        table=replica.table,
        replace=False,
    )
    await runtime.land_table(
        schema=replica.schema,
        table=replica.table,
        columns=columns,
        rows=[{"id": 1, "kind": "shipped"}, {"id": 2, "kind": "placed"}],
    )

    database = runtime.ensure_materialize_attached()
    addresses = PublishedAddresses(
        landing_database=database,
        export_views={("evt-api", _SCHEMA, "events"): (view.schema, view.table)},
    )
    published = addresses.table(
        AssetRef(kind=AssetKind.TABLE, parts=("evt-api", _SCHEMA, "events"))
    )

    assert published == (database, "org_itest_export", "evt-api__public__events")
    assert _object_kind(runtime, published) == "VIEW"
    assert (
        _object_kind(runtime, (database, _SCHEMA, "events")) is None
    )  # not the registered address
    count = runtime.run_sync(
        f'SELECT COUNT(*) FROM "{published[0]}"."{published[1]}"."{published[2]}"'
    ).rows
    assert count[0][0] == 2


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


@pytest.mark.asyncio
async def test_whether_a_table_is_landed_is_read_from_the_landing_databases_catalog(runtime):
    """REQ-318: absent is False, landed is True, and a catalog that cannot be read raises --
    never read as a table that is not there."""
    columns = [("id", "integer")]
    # A replica's DDL is reconciled before it is landed, which overwrites its rows.
    await runtime.reconcile_replica(schema=_SCHEMA, table="lte_landed", columns=columns)
    await runtime.land_table(schema=_SCHEMA, table="lte_landed", columns=columns, rows=[{"id": 1}])
    try:
        assert await runtime.landed_table_exists(schema=_SCHEMA, table="lte_landed") is True
        assert await runtime.landed_table_exists(schema=_SCHEMA, table="lte_never") is False
    finally:
        database = runtime.ensure_materialize_attached()
        cur = runtime.connection.cursor()
        try:
            cur.execute(f'DROP TABLE IF EXISTS "{database}"."{_SCHEMA}"."lte_landed"')
        finally:
            cur.close()
    acct, user, pw = (os.environ[v] for v in _ENV)
    broken = SnowflakeFederationRuntime(
        url=f"snowflake://{quote(user, safe='')}:{quote(pw, safe='')}@{acct}/{_CATALOG}/{_SCHEMA}"
    )
    broken.close()
    with pytest.raises(Exception):  # noqa: B017 -- the driver's own error, whatever its class
        await broken.landed_table_exists(schema=_SCHEMA, table="lte_landed")
