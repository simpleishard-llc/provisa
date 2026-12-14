# Copyright (c) 2026 Kenneth Stott
# Canary: 24c4eebc-7bf1-43f8-9a87-e8404b2ecad1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: BigQuery as a federation engine through the REAL query pipeline + a zero-copy GCS external link.

Drives the actual Provisa primitives (compile → govern → catalog-physical → transpile(bigquery)),
MATERIALIZES demo rows into a BigQuery dataset via ``land_table`` (columnar load
job), reads them back via the Arrow path (Storage Read API), and asserts RLS filters on the live
warehouse. A second test seeds a Parquet file on GCS and drives the ATTACH connector's
``attach_source`` — a BigQuery EXTERNAL TABLE over the GCS object (``table_type = EXTERNAL``), read
zero-copy. Skipped without GCP creds (GOOGLE_CLOUD_PROJECT + GOOGLE_APPLICATION_CREDENTIALS)."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

pytest.importorskip("google.cloud.bigquery", reason="google-cloud-bigquery required")

_HAVE = bool(
    os.environ.get("GOOGLE_CLOUD_PROJECT") and os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
)
pytestmark.append(
    pytest.mark.skipif(
        not _HAVE,
        reason=f"not set: {unset('GOOGLE_CLOUD_PROJECT', 'GOOGLE_APPLICATION_CREDENTIALS')}",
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
from provisa.federation.bigquery_runtime import BigQueryFederationRuntime  # noqa: E402
from provisa.transpiler.transpile import transpile  # noqa: E402
from tests.integration.live_teardown import none_remain, run_every, run_name  # noqa: E402
from tests.helpers import ALL_DATA_CAPABILITIES, registry_write_ops, registry_write_returns_rows  # noqa: E402

_PROJ = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
_ADMIN = {
    "description": "Test role.",
    "id": "admin",
    "capabilities": ALL_DATA_CAPABILITIES,
    "domain_access": ["*"],
}
_SRC = "bq-e2e"
# The run's own datasets and GCS prefix (REQ-254): teardown removes exactly these.
_DS = run_name("provisa_e2e_it")
_EXT_DS = run_name("provisa_ext_it_ds")
_GCS_PREFIX = run_name("provisa_ext_it") + "/"


def _col(n, d="varchar", nl=True):
    return ColumnMetadata(column_name=n, data_type=d, is_nullable=nl)


def _si():
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": _SRC,
                "domain_id": "s",
                "schema_name": _DS,
                "table_name": "orders",
                "write_ops": registry_write_ops("bigquery"),
                "write_returns_rows": registry_write_returns_rows("bigquery"),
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
        source_types={_SRC: "bigquery"},
        source_catalogs={_SRC: _PROJ},  # BigQuery: catalog is the project (project.dataset.table)
    )


def _compile(rls=None):
    s = _si()
    ctx = build_context(s)
    compiled = compile_query(
        parse_query(generate_schema(s), "{ orders { id region amount } }", {}, ctx=ctx), ctx
    )[0]
    sql = compiled.sql
    if rls is not None:
        sql = apply_governance(
            sql, build_governance_context("admin", rls, {}, ctx, s.tables, role=_ADMIN)
        )
    return transpile(rewrite_semantic_to_catalog_physical(sql, ctx), "bigquery", generated=True)


@pytest.fixture(scope="module")
def runtime():
    rt = BigQueryFederationRuntime(url=f"bigquery://{_PROJ}?location=US")
    try:
        yield rt
    finally:
        # Drop the whole per-source datasets (CASCADE takes their tables) — dropping only the
        # table would leak the dataset land_table auto-created. Covers both the landed
        # dataset and the external-link dataset; each read back gone, every step attempted.
        run_every(
            [(f"drop dataset {ds}", lambda ds=ds: _drop_dataset(rt, ds)) for ds in (_DS, _EXT_DS)]
            + [("close the runtime", rt.close)]
        )


def _drop_dataset(rt, ds: str) -> None:
    rt.connection.query(f"DROP SCHEMA IF EXISTS `{_PROJ}`.`{ds}` CASCADE").result()
    left = [d.dataset_id for d in rt.connection.list_datasets(_PROJ) if d.dataset_id == ds]
    none_remain("BigQuery datasets", left)


@pytest.mark.asyncio
async def test_bigquery_engine_land_govern_read_and_rls(runtime):
    await runtime.land_table(
        schema=_DS,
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
    assert f"`{_PROJ}`.`{_DS}`.`orders`" in sql  # governed name == where the runtime landed
    table = runtime.run_arrow(sql)
    assert table.num_rows == 3

    rls = runtime.run_arrow(_compile(RLSContext(rules={1: "region = 'west'"}, domain_rules={})))
    assert rls.num_rows == 2  # RLS removed the 'east' row on the live warehouse
    assert set(rls.column("region").to_pylist()) == {"west"}


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["arrow", "arrow stream", "rows", "async rows"])
async def test_bigquery_engine_binds_a_statements_values(runtime, terminal):
    """REQ-913: a statement with two values over a registered table, run as the engine runs it
    (``bound_physical``, then the backend's own terminal). Each value is bound where its ``$N``
    stood; a ``$2``, a ``%`` or an ``@p1`` inside a string is that string's, never a value."""
    from provisa.federation.engine import build_bigquery_engine

    await runtime.land_table(
        schema=_DS,
        table="orders",
        columns=[("id", "bigint"), ("region", "text"), ("amount", "double")],
        rows=[
            {"id": 1, "region": "west", "amount": 100.0},
            {"id": 2, "region": "east", "amount": 200.0},
            {"id": 3, "region": "east", "amount": 50.0},
        ],
    )
    si = _si()
    gql = '{ orders(where: { region: { eq: "east" }, amount: { gt: 150 } }) { id region amount } }'
    ctx = build_context(si)
    compiled = compile_query(parse_query(generate_schema(si), gql, {}, ctx=ctx), ctx)[0]
    assert sorted(compiled.params, key=str) == [150, "east"]
    rls = RLSContext(
        rules={1: "region <> '$2' AND region NOT LIKE '%w%' AND region <> '@p1'"},
        domain_rules={},
    )
    gov_ctx = build_governance_context("admin", rls, {}, ctx, si.tables, role=_ADMIN)
    physical_pg = rewrite_semantic_to_catalog_physical(apply_governance(compiled.sql, gov_ctx), ctx)

    backend = build_bigquery_engine().backend
    backend._runtime = runtime  # the fixture's project, which holds the registered table
    tree = backend.lower_physical(backend.statement(physical_pg), generated=True)
    state = SimpleNamespace(config=None)
    statement = backend.bound_physical(tree, compiled.params)
    assert "'$2'" in statement.text and "'%w%'" in statement.text
    if terminal == "arrow":
        rows = backend.execute_arrow(state, statement).to_pylist()
    elif terminal == "arrow stream":
        _schema, batches = backend.execute_stream(state, statement)
        rows = [row for batch in batches for row in batch.to_pylist()]
    elif terminal == "rows":
        result = backend.execute_sync(state, statement)
        rows = [dict(zip(result.column_names, row)) for row in result.iter_rows()]
    else:
        result = await backend.execute(state, statement)
        rows = [dict(zip(result.column_names, row)) for row in result.rows]
    assert [(int(r["id"]), r["region"], float(r["amount"])) for r in rows] == [(2, "east", 200.0)]


@pytest.mark.asyncio
async def test_bigquery_types_a_null_and_an_empty_list_by_the_statement(runtime):
    """REQ-913: a null or an empty list says no type of its own, and is sent with the type its
    column gives it in the statement, beside values that do say theirs. One the statement gives
    no type is refused, its parameter named."""
    from google.api_core.exceptions import BadRequest

    await runtime.land_table(
        schema=_DS,
        table="typed",
        columns=[("id", "bigint"), ("region", "text"), ("placed", "date")],
        rows=[
            {"id": 1, "region": "west", "placed": "2026-01-01"},
            {"id": 2, "region": None, "placed": "2026-01-02"},
            {"id": 3, "region": "east", "placed": None},
        ],
    )

    def ids(where: str, params: dict) -> list[int]:
        sql = f"SELECT id FROM `{_PROJ}`.`{_DS}`.`typed` WHERE {where} ORDER BY id"
        return runtime.run_arrow(sql, params).column("id").to_pylist()

    assert ids("region IS NOT DISTINCT FROM @p1", {"p1": None}) == [2]
    assert ids("placed IS NOT DISTINCT FROM @p1 AND id > @p2", {"p1": None, "p2": 1}) == [3]
    assert ids("region = @p1", {"p1": None}) == []
    assert ids("region IN UNNEST(@p1)", {"p1": []}) == []
    assert ids("id NOT IN UNNEST(@p1) AND id < @p2", {"p1": [], "p2": 3}) == [1, 2]
    with pytest.raises(BadRequest, match="parameter p1"):
        runtime.run_arrow("SELECT x FROM UNNEST(@p1) AS x", {"p1": []})
    with pytest.raises(BadRequest, match="parameter p1"):
        ids("region IN UNNEST(@p1)", {"p1": None})


@pytest.mark.asyncio
async def test_bigquery_gcs_external_link_is_zero_copy(runtime):
    import io

    import pyarrow as pa
    import pyarrow.parquet as pq

    from google.cloud import storage
    from provisa.core.models import SourceType

    bucket = os.environ.get("BIGQUERY_TEST_GCS_BUCKET")
    if not bucket:
        pytest.skip("BIGQUERY_TEST_GCS_BUCKET not set")
    buf = io.BytesIO()
    pq.write_table(
        pa.table(
            {"id": [1, 2, 3], "region": ["west", "east", "west"], "amount": [10.0, 20.0, 30.0]}
        ),
        buf,
    )
    gcs = storage.Client(project=_PROJ).bucket(bucket)
    uri = f"gs://{bucket}/{_GCS_PREFIX}orders.parquet"
    ext_ds = _EXT_DS
    try:
        gcs.blob(f"{_GCS_PREFIX}orders.parquet").upload_from_string(buf.getvalue())
        src = SimpleNamespace(
            id="bq-ext",
            type=SourceType.parquet,
            schema_name=ext_ds,
            table_name="orders",
            path=uri,
            federation_hints={},
        )
        runtime.attach_source(src)  # creates a BigQuery EXTERNAL TABLE over the GCS parquet
        table = runtime.run_arrow(
            f"SELECT id, region, amount FROM `{_PROJ}`.`{ext_ds}`.`orders` ORDER BY id"
        )
        assert table.num_rows == 3
        rows = list(
            runtime.connection.query(
                f"SELECT table_type FROM `{_PROJ}`.`{ext_ds}`.INFORMATION_SCHEMA.TABLES WHERE table_name='orders'"
            ).result()
        )
        assert rows and rows[0][0] == "EXTERNAL"  # a link, not a copy
    finally:
        # The external table goes with the run's dataset in the fixture; the run's objects here.
        run_every([(f"delete gs://{bucket}/{_GCS_PREFIX}", lambda: _remove_prefix(gcs))])


def _remove_prefix(gcs) -> None:
    for blob in gcs.list_blobs(prefix=_GCS_PREFIX):
        blob.delete()
    none_remain(
        f"GCS objects under {_GCS_PREFIX}", [b.name for b in gcs.list_blobs(prefix=_GCS_PREFIX)]
    )


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


@pytest.mark.asyncio
async def test_whether_a_table_is_landed_is_read_from_the_regions_listing(runtime):
    """REQ-318: absent is False -- a dataset that does not exist as well as a table -- landed is
    True, and a listing that cannot be read raises. The fixture drops the dataset after."""
    await runtime.land_table(
        schema=_DS, table="lte_landed", columns=[("id", "bigint")], rows=[{"id": 1}]
    )
    assert await runtime.landed_table_exists(schema=_DS, table="lte_landed") is True
    assert await runtime.landed_table_exists(schema=_DS, table="lte_never") is False
    assert await runtime.landed_table_exists(schema="provisa_no_such_ds", table="x") is False
    # A project the credentials cannot read: its listing is refused, never read as empty.
    broken = BigQueryFederationRuntime(url="bigquery://provisa-no-such-project-0?location=US")
    try:
        with pytest.raises(Exception):  # noqa: B017 -- the client's own error, whatever its class
            await broken.landed_table_exists(schema=_DS, table="lte_landed")
    finally:
        broken.close()
