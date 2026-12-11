# Copyright (c) 2026 Kenneth Stott
# Canary: fde72626-cfee-4eee-995c-e96c830bbf22
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: Microsoft Fabric Warehouse as a federation engine through the REAL query pipeline.

Drives the actual Provisa primitives (compile → govern → catalog-physical → transpile(tsql)),
MATERIALIZES demo rows into a schema via ``land_table`` (T-SQL bulk insert), reads
them back via the Arrow path, and asserts RLS on the live warehouse. A second test drives the ATTACH
connector's ``attach_source`` for an S3-compatible (Cloudflare R2) source — which AUTO-PROVISIONS the
whole external-data chain (an ``AmazonS3Compatible`` connection + a lakehouse + a OneLake shortcut via
the Fabric REST API) and reads the R2 parquet zero-copy via OPENROWSET. Auth is Azure AD (``az login``).

The warehouse and its workspace are the run's own (maintainer 2026-11-21): ``scripts/fabric_e2e.py up``
creates them and hands FABRIC_SQL_SERVER / FABRIC_DATABASE / FABRIC_WORKSPACE_ID to the test steps
(tests/integration/fabric_capacity.py); ``down`` deletes them. Skipped without FABRIC_SQL_SERVER /
FABRIC_DATABASE (and, for the external link, R2 creds + FABRIC_WORKSPACE_ID). pyodbc + the Microsoft
ODBC driver (PROVISA_MSSQL_ODBC_DRIVER) must be present."""

from __future__ import annotations

import os

import pytest

from tests.env_creds import unset

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_warehouse,
    pytest.mark.requires_fabric,
]

pytest.importorskip("pyodbc", reason="pyodbc required")
pytest.importorskip("azure.identity", reason="azure-identity required")

_HAVE = bool(os.environ.get("FABRIC_SQL_SERVER") and os.environ.get("FABRIC_DATABASE"))
pytestmark.append(
    pytest.mark.skipif(
        not _HAVE, reason=f"not set: {unset('FABRIC_SQL_SERVER', 'FABRIC_DATABASE')}"
    )
)

from provisa.compiler.context import build_context  # noqa: E402
from provisa.compiler.introspect import ColumnMetadata  # noqa: E402
from provisa.compiler.parser import parse_query  # noqa: E402
from provisa.compiler.rls import RLSContext  # noqa: E402
from provisa.compiler.schema_gen import SchemaInput, generate_schema  # noqa: E402
from provisa.compiler.sql_gen import compile_query  # noqa: E402
from tests.sql_text import rewrite_semantic_to_catalog_physical  # noqa: E402
from provisa.compiler.stage2 import build_governance_context  # noqa: E402
from tests.sql_text import apply_governance  # noqa: E402
from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime  # noqa: E402
from provisa.transpiler.transpile import transpile  # noqa: E402
from tests.helpers import ALL_DATA_CAPABILITIES, registry_write_ops, registry_write_returns_rows  # noqa: E402
from tests.integration.live_teardown import none_remain, run_every, run_name  # noqa: E402

_DB = os.environ.get("FABRIC_DATABASE", "")
_ADMIN = {
    "description": "Test role.",
    "id": "admin",
    "capabilities": ALL_DATA_CAPABILITIES,
    "domain_access": ["*"],
}
_SRC = "fab-e2e"
# Every schema the module creates carries the run's own suffix (REQ-254), so its teardown drops
# exactly this run's objects and a later sweep finds any a killed run left.
_SCH = run_name("provisa_e2e_it")
_EXT_SCH = run_name("provisa_ext_it")


def _col(n, d="varchar", nl=True):
    return ColumnMetadata(column_name=n, data_type=d, is_nullable=nl)


def _si(schema=_SCH):
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": _SRC,
                "domain_id": "s",
                "schema_name": schema,
                "table_name": "orders",
                "write_ops": registry_write_ops("fabric"),
                "write_returns_rows": registry_write_returns_rows("fabric"),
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
        domains=[{"id": "s", "description": "S"}],
        source_types={_SRC: "fabric"},
        source_catalogs={_SRC: _DB},  # T-SQL: catalog is the warehouse database
    )


def _compile(rls=None, schema=_SCH):
    s = _si(schema)
    ctx = build_context(s)
    compiled = compile_query(
        parse_query(generate_schema(s), "{ orders { id region amount } }", {}, ctx=ctx), ctx
    )[0]
    sql = compiled.sql
    if rls is not None:
        sql = apply_governance(
            sql, build_governance_context("admin", rls, {}, ctx, s.tables, role=_ADMIN)
        )
    return transpile(rewrite_semantic_to_catalog_physical(sql, ctx), "tsql", generated=True)


@pytest.fixture(scope="module")
def runtime():
    """The Fabric engine on the lane's warehouse, its capacity up; the schemas the tests create
    dropped and the capacity paused after (REQ-254), however setup or the tests end.

    The runtime resumes the capacity on connect (REQ-1775), so it is built inside
    ``capacity_resumed()``: a connect that fails still pauses what it resumed."""
    from tests.integration.fabric_capacity import capacity_resumed

    with capacity_resumed():
        rt = MssqlWarehouseRuntime(
            server=os.environ["FABRIC_SQL_SERVER"], database=_DB, engine_name="fabric"
        )
        try:
            yield rt
        finally:
            # Drop the object then the schema land_table/attach auto-created -- dropping only
            # the object would leak the schema. T-SQL requires an empty schema before DROP SCHEMA.
            # Every drop is attempted, then read back, then any that failed is raised (never
            # swallowed).
            run_every(
                [
                    (f"drop {obj} [{sch}].[orders] and schema [{sch}]", _dropper(rt, sch, obj))
                    for sch, obj in ((_SCH, "TABLE"), (_EXT_SCH, "VIEW"))
                ]
                + [
                    ("read back the run's schemas", lambda: _no_schemas_left(rt)),
                    ("close the runtime", rt.close),
                ]
            )


def _no_schemas_left(rt) -> None:
    cur = rt.connection.cursor()
    try:
        cur.execute("SELECT name FROM sys.schemas WHERE name IN (?, ?)", [_SCH, _EXT_SCH])
        none_remain("Fabric schemas", [r[0] for r in cur.fetchall()])
    finally:
        cur.close()


def _dropper(rt, sch: str, obj: str):
    def drop() -> None:
        cur = rt.connection.cursor()
        try:
            cur.execute(f"DROP {obj} IF EXISTS [{sch}].[orders]")
            cur.execute(f"DROP SCHEMA IF EXISTS [{sch}]")
            rt.connection.commit()
        finally:
            cur.close()

    return drop


@pytest.mark.asyncio
async def test_fabric_engine_land_govern_read_and_rls(runtime):
    await runtime.land_table(
        schema=_SCH,
        table="orders",
        columns=[("id", "bigint"), ("region", "text"), ("amount", "double")],
        rows=[
            {"id": 1, "region": "west", "amount": 100.0},
            {"id": 2, "region": "east", "amount": 200.0},
            {"id": 3, "region": "west", "amount": 300.0},
        ],
        change_signal="ttl",
    )
    sql = _compile()
    assert f"[{_DB}].[{_SCH}].[orders]" in sql  # governed name == where the runtime landed
    assert runtime.run_arrow(sql).num_rows == 3

    rls = runtime.run_arrow(_compile(RLSContext(rules={1: "region = 'west'"}, domain_rules={})))
    assert rls.num_rows == 2 and set(rls.column("region").to_pylist()) == {"west"}


@pytest.mark.asyncio
async def test_fabric_r2_external_link_autoprovisions_shortcut(runtime):
    import io

    from types import SimpleNamespace

    r2 = (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_ENDPOINT_OVERRIDE",
        "CLOUDFLARE_ACCOUNT_ID",
        "FABRIC_WORKSPACE_ID",
    )
    if not all(os.environ.get(v) for v in r2):
        pytest.skip(f"not set: {unset(*r2)}")
    pytest.importorskip("boto3")
    import pyarrow as pa
    import pyarrow.parquet as pq

    from provisa.core.models import SourceType

    from tests.integration import fabric_external_link, r2_objects

    bucket = r2_objects.bucket()
    prefix = run_name("provisa_ext_link_test") + "/"
    acct = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    endpoint = f"https://{acct}.r2.cloudflarestorage.com"
    workspace = os.environ["FABRIC_WORKSPACE_ID"]
    # The source id names the shortcut (mssql_warehouse_runtime._resolve_bulk_path): the run's own.
    src = SimpleNamespace(
        id=run_name("fab-r2", "-"),
        type=SourceType.parquet,
        schema_name=_EXT_SCH,
        table_name="orders",
        path=f"s3://{bucket}/{prefix}orders.parquet",
        federation_hints={
            "access_key_id": os.environ["AWS_ACCESS_KEY_ID"],
            "secret_access_key": os.environ["AWS_SECRET_ACCESS_KEY"],
            "endpoint": endpoint,
        },
    )
    shortcut = "".join(c if c.isalnum() else "_" for c in f"{src.id}_{src.table_name}").strip("_")
    # The connection and lakehouse are named by the product, not the run: what exists now stays.
    before = fabric_external_link.found(workspace, endpoint)
    try:
        buf = io.BytesIO()
        pq.write_table(
            pa.table(
                {"id": [1, 2, 3], "region": ["west", "east", "west"], "amount": [10.0, 20.0, 30.0]}
            ),
            buf,
        )
        r2_objects.client().put_object(
            Bucket=bucket, Key=f"{prefix}orders.parquet", Body=buf.getvalue()
        )
        # ONE call auto-provisions: S3-compatible connection + lakehouse + OneLake shortcut + view
        runtime.attach_source(src)
        t = runtime.run_arrow(f"SELECT id, region, amount FROM [{_EXT_SCH}].[orders] ORDER BY id")
        assert t.num_rows == 3
        assert t.column("region").to_pylist() == ["west", "east", "west"]
    finally:
        # The view and its schema go with the runtime fixture; the workspace's and the bucket's
        # objects go here, shortcut before the lakehouse holding it and the connection it uses.
        run_every(
            [
                (
                    f"delete shortcut Files/{shortcut}",
                    lambda: fabric_external_link.remove_shortcut(workspace, shortcut),
                ),
                (
                    "delete the lakehouse if this run created it",
                    lambda: fabric_external_link.remove_lakehouse(workspace, before),
                ),
                (
                    "delete the connection if this run created it",
                    lambda: fabric_external_link.remove_connection(workspace, endpoint, before),
                ),
                (f"delete R2 objects under {prefix}", lambda: r2_objects.remove_prefix(prefix)),
            ]
        )


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


@pytest.mark.asyncio
async def test_whether_a_table_is_landed_is_read_from_the_databases_catalog(runtime):
    """REQ-318: absent is False, landed is True, and a catalog that cannot be read raises --
    never read as a table that is not there."""
    await runtime.land_table(
        schema=_SCH, table="lte_landed", columns=[("id", "bigint")], rows=[{"id": 1}]
    )
    try:
        assert await runtime.landed_table_exists(schema=_SCH, table="lte_landed") is True
        assert await runtime.landed_table_exists(schema=_SCH, table="lte_never") is False
    finally:
        cur = runtime.connection.cursor()
        try:
            cur.execute(f"DROP TABLE IF EXISTS [{_SCH}].[lte_landed]")
            runtime.connection.commit()
        finally:
            cur.close()
    broken = MssqlWarehouseRuntime(
        server=os.environ["FABRIC_SQL_SERVER"], database=_DB, engine_name="fabric"
    )
    broken.close()
    with pytest.raises(Exception):  # noqa: B017 -- the driver's own error, whatever its class
        await broken.landed_table_exists(schema=_SCH, table="lte_landed")
