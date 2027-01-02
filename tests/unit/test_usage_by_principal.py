# Copyright (c) 2026 Kenneth Stott
# Canary: e81f6b35-97d4-4c02-a6bb-2f40d7c19a53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``ops.usage_by_principal`` (REQ-1174): queries, rows and bytes by principal, data product,
surface and day, summed from the audit rows every server wrote -- in a deployment of no region,
where it is a view of the model's database, and on a region's node, where the engine reads it."""

# Requirements: REQ-1174

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import insert, select

from provisa.api import region_ops_views as ops
from provisa.api._meta_views import _OPS_REPORT_VIEWS, _ops_table_usage_ddl
from provisa.api.startup_seed import _seed_view
from provisa.core import process_region
from provisa.core.model_change import ModelPlane
from provisa.core.region_stores import open_org_stores
from provisa.core.schema_org import (
    data_product_commands,
    data_product_tables,
    data_products,
    query_audit_log,
    tracked_functions,
    usage_row_key,
    user_directory,
)
from tests.unit.test_region_ops_views import (  # noqa: F401  (fixtures)
    _meta_view,
    _registered,
    _restore_region,
    model_engine,  # noqa: F811
    region_dbs,  # noqa: F811
)
from tests.unit.test_region_stores import _PLATFORM, _bind, _declare

_DAY = datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc)
_NEXT = datetime(2026, 12, 21, 0, 30, tzinfo=timezone.utc)
_COLUMNS = "day, user_id, user_name, product_id, source, stage, query_count, row_count, bytes_sent"


def _row(user: str, n_bytes: int | None, *, tables: list[int] = [], **has: Any) -> dict:  # noqa: B006
    return {
        "user_id": user,
        "role_id": "analyst",
        "query_hash": "h",
        "table_ids": tables,
        "table_names": [],
        "source": "http",
        "status_code": 200,
        "duration_ms": 1,
        "region": "default",
        "row_count": 2,
        "logged_at": _DAY,
        "bytes_sent": n_bytes,
        "stage": "production",
        **has,
    }


async def _product(model_db, name: str, *, table: int | None = None, command: str | None = None):
    async with model_db.acquire() as conn:
        await conn.execute_core(insert(data_products).values(id=name, name=name, domain_id="sales"))
        if table is not None:
            await conn.execute_core(
                insert(data_product_tables).values(product_id=name, table_id=table)
            )
        if command is not None:
            await conn.execute_core(
                insert(tracked_functions).values(name=command, domain_id="sales")
            )
            await conn.execute_core(
                insert(data_product_commands).values(product_id=name, command_name=command)
            )


async def _write(record_db, *rows: dict) -> None:
    async with record_db.acquire() as conn:
        for row in rows:
            await conn.execute_core(insert(query_audit_log).values(**row))


async def _seed(model_db, record_db) -> None:
    """Two products of the one table, a command of a third, and the rows of two servers."""
    table = await _registered(model_db)
    await _product(model_db, "orders", table=table)
    await _product(model_db, "sales", table=table)
    await _product(model_db, "tools", command="reprice")
    async with model_db.acquire() as conn:
        await conn.execute_core(
            insert(user_directory).values(user_id="ann", display_name="Ann Example")
        )
    await _write(
        record_db,
        # one server's, then another's
        _row("ann", 100, tables=[table]),
        _row("ann", 11, tables=[table], row_count=None),
        _row("ann", 7, tables=[table], logged_at=_NEXT),
        _row("ann", 5, tables=[table], source="bolt"),
        _row("bob", 3),
        _row("bob", 9, enforced={"command": {"name": "reprice"}}),
        # no answer of their own: a refusal, a GraphQL field's
        _row("bob", None, status_code=403),
        _row("ann", None, tables=[table]),
    )


_EXPECTED = sorted(
    [
        *(
            row
            for product in ("orders", "sales")
            for row in (
                ("2026-12-20", "ann", "Ann Example", product, "http", "production", 2, 2, 111),
                ("2026-12-21", "ann", "Ann Example", product, "http", "production", 1, 2, 7),
                ("2026-12-20", "ann", "Ann Example", product, "bolt", "production", 1, 2, 5),
            )
        ),
        ("2026-12-20", "bob", None, "tools", "http", "production", 1, 2, 9),
        ("2026-12-20", "bob", None, None, "http", "production", 1, 2, 3),
    ],
    key=str,
)


_IDS = "id, day, user_id, product_id, source, stage"


async def _is_keyed(model_db, rows: list[Any]) -> None:
    """Each row's id is its group's digest under the secret the model's store keeps, so any two
    servers give a row the same one and it says nothing to whoever does not hold that secret."""
    async with model_db.acquire() as conn:
        key = (await conn.execute_core(select(usage_row_key.c.key))).scalar_one()
    assert len(key) >= 32
    assert len(rows) == len(_EXPECTED) == len({row[0] for row in rows})
    for row_id, day, user, product, source, stage in rows:
        product = "" if product is None else f"{len(product)}:{product}"
        group = ":".join((day, source, stage, product, user))
        assert row_id == hashlib.md5(f"{key}:{group}".encode()).hexdigest()
        assert row_id != hashlib.md5(group.encode()).hexdigest()


async def test_no_view_shows_the_secret_of_the_row_ids():
    from provisa.api._meta_views import _META_TABLE_VIEWS, _OPS_LOG_TABLE_VIEWS

    views = {**_META_TABLE_VIEWS, **_OPS_LOG_TABLE_VIEWS, **_OPS_REPORT_VIEWS}
    naming = {name for name, ddl in views.items() if "usage_row_key" in str(ddl)}
    assert naming == {"usage_by_principal"}


async def test_usage_is_summed_by_principal_product_surface_and_day(control_plane):
    db = control_plane.org()
    await _seed(db, db)
    async with db.acquire() as conn:
        await _seed_view(conn, _ops_table_usage_ddl())
        await _seed_view(conn, _OPS_REPORT_VIEWS["usage_by_principal"])
        # Each connection's zone is its client's; the day is UTC's.
        await conn.execute_core(sa.text("SET LOCAL TIME ZONE 'Asia/Tokyo'"))
        found = (
            await conn.execute_core(sa.text(f"SELECT {_COLUMNS} FROM usage_by_principal"))
        ).fetchall()
        keyed = (
            await conn.execute_core(sa.text(f"SELECT {_IDS} FROM usage_by_principal"))
        ).fetchall()
    assert sorted(map(tuple, found), key=str) == _EXPECTED
    await _is_keyed(db, keyed)


async def test_a_regions_node_reads_the_usage_it_served(
    model_engine,  # noqa: F811
    control_plane,
    region_dbs,  # noqa: F811
    tmp_path,
):
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
    from provisa.federation.native_backend import libpq_dsn

    process_region.bind_launch(_PLATFORM, requested="eu")
    stores = open_org_stores("org_default", ModelPlane("acme", None), model_engine=model_engine)
    await _declare(stores.model_db, control_plane.pg, region_dbs)
    bound = await _bind(stores)
    await ops.lay_out(bound.record_db, ops.RECORD)
    await ops.lay_out(bound.tenant_db, ops.STATE)
    await _seed(bound.model_db, bound.record_db)
    await _meta_view(bound.model_db, "tags")  # tags_meta, which another of the views reads

    runtime = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{tmp_path / 'mat.duckdb'}")
    try:
        runtime.attach_control_plane(libpq_dsn(bound.model_db.engine.url))
        schema, attached, views = ops.engine_attachment(
            SimpleNamespace(
                model_db=bound.model_db, record_db=bound.record_db, tenant_db=bound.tenant_db
            )
        )
        runtime.attach_region_ops(ops.CATALOG, schema, attached, views)
        found = runtime._con.execute(
            f'SELECT {_COLUMNS} FROM "{ops.CATALOG}"."{schema}"."usage_by_principal"'
        ).fetchall()
        keyed = runtime._con.execute(
            f'SELECT {_IDS} FROM "{ops.CATALOG}"."{schema}"."usage_by_principal"'
        ).fetchall()
    finally:
        runtime.close()
    assert sorted(found, key=str) == _EXPECTED
    await _is_keyed(bound.model_db, keyed)


@pytest.mark.parametrize("column", ["bytes_sent"])
def test_the_statements_table_serves_the_bytes_of_each(column):
    from provisa.api._meta_views import _OPS_LOG_TABLE_VIEWS

    assert column in _OPS_LOG_TABLE_VIEWS["query_audit_log"]
