# Copyright (c) 2026 Kenneth Stott
# Canary: 1eae9d40-666d-4075-bda6-8bc27722749e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: Databricks as the federation engine through the REAL query pipeline (REQ-987).

Drives the actual Provisa primitives — generate_schema/compile_query, apply_governance (RLS),
rewrite_semantic_to_catalog_physical, transpile(..., "databricks") — then MATERIALIZES demo rows into
the live Databricks warehouse via ``DatabricksFederationRuntime.land_table`` (columnar bulk
write, per-source Unity Catalog matching the compiler's physical name) and executes the governed
Databricks SQL on the warehouse via the Arrow read path, asserting on the returned rows. If governance
were not applied, or the landed name did not match the compiler's, these fail.

Requires a live SQL Warehouse: DATABRICKS_SERVER_HOSTNAME / DATABRICKS_HTTP_PATH / DATABRICKS_TOKEN.
In a TLS-intercepting dev environment, point SSL_CERT_FILE at a CA bundle that includes the proxy CA
(the connector otherwise cannot complete the handshake). Skipped when creds are absent (CI-safe).
"""

from __future__ import annotations

import os

import pytest

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

pytest.importorskip("databricks.sql", reason="databricks-sql-connector required")

_ENV = ("DATABRICKS_SERVER_HOSTNAME", "DATABRICKS_HTTP_PATH", "DATABRICKS_TOKEN")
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
from provisa.core.catalog import _to_catalog_name  # noqa: E402
from provisa.federation.databricks_runtime import DatabricksFederationRuntime  # noqa: E402
from provisa.transpiler.transpile import transpile  # noqa: E402
from tests.integration import databricks_uc, r2_objects  # noqa: E402
from tests.integration.databricks_warehouse import warehouse_running  # noqa: E402
from tests.integration.live_teardown import run_every, run_name  # noqa: E402
from tests.helpers import ALL_DATA_CAPABILITIES, registry_write_ops, registry_write_returns_rows  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def _warehouse_awake():
    """A suspended serverless warehouse rejects OpenSession outright -- wake it before anything in
    this module connects, and stop it again after the module however it ends, if this module
    started it (REQ-254). Module-scoped autouse: set up before, and torn down after, every other
    fixture of the module, so the stop never cuts a connection still in use."""
    with warehouse_running():
        yield


_ADMIN = {
    "description": "Test role.",
    "id": "admin",
    "capabilities": ALL_DATA_CAPABILITIES,
    "domain_access": ["*"],
}
# source id → the module's own Unity Catalog (compiler naming: hyphen → underscore), carrying the
# run's suffix (REQ-254) so teardown drops exactly this run's catalog.
_SRC = run_name("e2e-dbx", "-")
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
                "write_ops": registry_write_ops("databricks"),
                "write_returns_rows": registry_write_returns_rows("databricks"),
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
        source_types={_SRC: "databricks"},
    )


def _compile_to_databricks(si: SchemaInput, gql: str, rls: RLSContext | None = None) -> str:
    """Run the real pipeline: compile → (govern) → catalog-physical → transpile(databricks)."""
    schema = generate_schema(si)
    ctx = build_context(si)
    compiled = compile_query(parse_query(schema, gql, {}, ctx=ctx), ctx)[0]
    sql = compiled.sql
    if rls is not None:
        gov_ctx = build_governance_context("admin", rls, {}, ctx, si.tables, role=_ADMIN)
        sql = apply_governance(sql, gov_ctx)
    return transpile(rewrite_semantic_to_catalog_physical(sql, ctx), "databricks", generated=True)


@pytest.fixture(scope="module")
def runtime():
    url = (
        f"databricks://token:{os.environ['DATABRICKS_TOKEN']}"
        f"@{os.environ['DATABRICKS_SERVER_HOSTNAME']}"
        f"?http_path={os.environ['DATABRICKS_HTTP_PATH']}"
        # the suite's own Unity Catalog — the name the governed SQL gives the table's catalog
        f"&catalog={_to_catalog_name(_SRC)}"
    )
    credential_existed = _HAVE_R2 and databricks_uc.credential_exists(r2_objects.bucket())
    rt = DatabricksFederationRuntime(url=url)
    try:
        yield rt
    finally:
        # Clean the e2e catalog so runs are repeatable and nothing is left behind. Drop the whole
        # per-source Unity Catalog (CASCADE takes its schema + table) — dropping only the table would
        # leak the catalog the engine auto-created on first write.
        # Then the external locations the COPY-INTO stage installed over the run's stage prefix
        # (its catalog names the staged objects' directory), the bucket's storage credential if
        # this run created it, and the run's staged objects. Every step attempted, read back.
        cat = _to_catalog_name(_SRC)
        steps = [
            (f"drop catalog {cat}", lambda: databricks_uc.drop_catalog(rt.connection, cat)),
            ("close the runtime", rt.close),
        ]
        if _HAVE_R2:
            bucket = r2_objects.bucket()
            stage_root = _stage_url() + f"{cat}/"
            steps += [
                (
                    f"delete external locations under {stage_root}",
                    lambda: databricks_uc.remove_locations_under(stage_root),
                ),
                (
                    f"delete storage credential for {bucket} if this run created it",
                    lambda: databricks_uc.remove_credential(bucket, existed=credential_existed),
                ),
                (
                    f"delete R2 objects under {_STAGE_PREFIX}{cat}/",
                    lambda: r2_objects.remove_prefix(f"{_STAGE_PREFIX}{cat}/"),
                ),
            ]
        run_every(steps)


_ROWS = [
    {"id": 1, "region": "west", "amount": 100.0},
    {"id": 2, "region": "east", "amount": 200.0},
    {"id": 3, "region": "west", "amount": 300.0},
]


async def _materialize(runtime, rows):
    cols = [("id", "bigint"), ("region", "text"), ("amount", "double")]
    await runtime.land_table(
        schema=_SCHEMA, table=_TABLE, columns=cols, rows=rows, change_signal="ttl"
    )


@pytest.mark.asyncio
async def test_databricks_engine_governed_query_round_trip(runtime):
    """Materialize demo rows, then read them back via the governed pipeline's Databricks SQL."""
    await _materialize(runtime, _ROWS)
    sql = _compile_to_databricks(_schema_input(), "{ orders { id region amount } }")
    # The governed physical name must equal where the runtime landed (per-source Unity Catalog).
    assert f"`{_to_catalog_name(_SRC)}`.`{_SCHEMA}`.`{_TABLE}`" in sql
    table = runtime.run_arrow(sql)
    assert table.num_rows == 3
    assert set(table.column_names) == {"id", "region", "amount"}


@pytest.mark.asyncio
async def test_databricks_engine_applies_rls(runtime):
    """An RLS predicate filters rows when executed on the live warehouse (governance not bypassed)."""
    await _materialize(runtime, _ROWS)
    rls = RLSContext(rules={1: "region = 'west'"}, domain_rules={})
    sql = _compile_to_databricks(_schema_input(), "{ orders { id region amount } }", rls=rls)
    assert "WHERE" in sql.upper()  # the predicate made it into the governed SQL
    table = runtime.run_arrow(sql)
    regions = table.column("region").to_pylist()
    assert regions and all(r == "west" for r in regions)  # RLS removed the 'east' row
    assert table.num_rows == 2


_R2 = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ENDPOINT_OVERRIDE",
    "CLOUDFLARE_ACCOUNT_ID",
)
_HAVE_R2 = all(os.environ.get(v) for v in _R2)
_COPY_SCHEMA = f"{_SCHEMA}_copy"  # its own schema so the COPY-INTO test never collides
_STAGE_PREFIX = "provisa_stage/"


def _stage_url() -> str:
    """The COPY-INTO stage root. The product stages each batch under ``<catalog>/<schema>/<table>/``
    of it (databricks_store._land_via_copy_into), so the run's catalog makes the run's prefix."""
    acct = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    return f"r2://{r2_objects.bucket()}@{acct}.r2.cloudflarestorage.com/{_STAGE_PREFIX}"


@pytest.mark.asyncio
@pytest.mark.skipif(not _HAVE_R2, reason=f"not set (bulk COPY INTO path): {unset(*_R2)}")
async def test_databricks_bulk_copy_into_lands_large_batch(runtime):
    """A batch >= COPY_INTO_ROW_THRESHOLD lands via the REAL bulk COPY-INTO path (staged Parquet on R2
    → COPY INTO the Delta table), then reads back the exact row count + a sample value on the live
    warehouse. Below-threshold batches take the INSERT path (covered in unit); this pins the bulk seam."""
    from provisa.federation.databricks_store import COPY_INTO_ROW_THRESHOLD

    os.environ["PROVISA_DATABRICKS_STAGE_URL"] = _stage_url()

    n = COPY_INTO_ROW_THRESHOLD + 500  # comfortably above the gate → COPY INTO, not INSERT
    rows = [{"id": i, "region": "west" if i % 2 else "east", "amount": float(i)} for i in range(n)]
    cols = [("id", "bigint"), ("region", "text"), ("amount", "double")]
    cat = _to_catalog_name(_SRC)
    try:
        await runtime.land_table(
            schema=_COPY_SCHEMA, table=_TABLE, columns=cols, rows=rows, change_signal="ttl"
        )
        table = runtime.run_arrow(
            f"SELECT count(*) AS n, max(amount) AS mx FROM `{cat}`.`{_COPY_SCHEMA}`.`{_TABLE}`"
        )
        assert table.column("n").to_pylist()[0] == n
        assert table.column("mx").to_pylist()[0] == float(n - 1)
    finally:
        # The table goes with the run's catalog in the fixture's teardown.
        os.environ.pop("PROVISA_DATABRICKS_STAGE_URL", None)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


@pytest.mark.asyncio
async def test_whether_a_table_is_landed_is_read_from_the_catalogs_listing(runtime):
    """REQ-318: absent is False, landed is True, and a catalog that cannot be read raises --
    never read as a table that is not there. The fixture drops the whole catalog after."""
    await runtime.land_table(
        schema=_SCHEMA, table="lte_landed", columns=[("id", "bigint")], rows=[{"id": 1}]
    )
    assert await runtime.landed_table_exists(schema=_SCHEMA, table="lte_landed") is True
    assert await runtime.landed_table_exists(schema=_SCHEMA, table="lte_never") is False
    broken = DatabricksFederationRuntime(
        url=(
            f"databricks://token:{os.environ['DATABRICKS_TOKEN']}"
            f"@{os.environ['DATABRICKS_SERVER_HOSTNAME']}"
            f"?http_path={os.environ['DATABRICKS_HTTP_PATH']}"
            f"&catalog={_to_catalog_name(_SRC)}"
        )
    )
    broken.close()
    with pytest.raises(Exception):  # noqa: B017 -- the driver's own error, whatever its class
        await broken.landed_table_exists(schema=_SCHEMA, table="lte_landed")
