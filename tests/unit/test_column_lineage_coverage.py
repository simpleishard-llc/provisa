# Copyright (c) 2026 SimpleIsHard LLC
# Canary: d9291c5a-4413-4562-b0fa-774ec07e3b01
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (DERIVED BY LINEAGE): what a column traces to, carried unchanged, beyond a plain
SELECT's FROM and joins.

- a definition with a common table expression or a subquery, read on its parsed tree;
- a statement command's write, as the model build recorded it (lineage_edges, via_kind command);
- a copy an OpenLineage event reported (its columnLineage facet, an identity transformation).

A computed column traces to nothing on every path. A real tenant DB, seeded row by row.
"""

# Requirements: REQ-2141

from __future__ import annotations

import contextlib
from datetime import datetime, timezone

import pytest
from sqlalchemy import insert

from provisa.core.column_lineage import Trace, reading_tables, traced_columns
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    domains,
    lineage_edges,
    openlineage_run_datasets,
    registered_tables,
    sources,
    table_columns,
    tracked_functions,
)

pytestmark = pytest.mark.asyncio

CUSTOMERS, COPY = 1, 2
_COLUMNS = ("id", "region", "customer_name")


@contextlib.asynccontextmanager
async def _conn(control_plane):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await conn.execute_core(insert(domains).values(id="shop", description=""))
            await conn.execute_core(
                insert(sources).values(
                    id="pg", type="postgresql", host="db.example", port=5432, database="sales"
                )
            )
            await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgres"))
            await _table(conn, CUSTOMERS, "pg", "customers", _COLUMNS)
            yield conn
    finally:
        await db.close()


async def _table(
    conn,
    table_id: int,
    source_id: str,
    name: str,
    columns: tuple[str, ...],
    view_sql: str | None = None,
) -> None:
    await conn.execute_core(
        insert(registered_tables).values(
            id=table_id,
            source_id=source_id,
            domain_id="shop",
            schema_name="public",
            table_name=name,
            view_sql=view_sql,
        )
    )
    for column in columns:
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id, domain_id="shop", column_name=column, data_type="varchar"
            )
        )


async def _view(conn, sql: str, columns: tuple[str, ...]) -> None:
    await _table(conn, COPY, DERIVED_SOURCE_ID, "view_customers", columns, view_sql=sql)


# --- a common table expression or a subquery ---------------------------------------------------


async def test_a_column_traces_through_a_common_table_expression(control_plane):
    async with _conn(control_plane) as conn:
        await _view(
            conn,
            "WITH c AS (SELECT id, region AS area, UPPER(customer_name) AS shout "
            'FROM "shop"."customers") SELECT c.id, c.area AS zone, c.shout FROM c',
            ("id", "zone", "shout"),
        )
        assert await traced_columns(conn, COPY) == {
            "id": Trace(table_id=CUSTOMERS, column="id"),
            "zone": Trace(table_id=CUSTOMERS, column="region"),
        }


async def test_a_column_traces_through_a_chain_of_ctes_and_a_star(control_plane):
    async with _conn(control_plane) as conn:
        await _view(
            conn,
            'WITH a AS (SELECT * FROM "shop"."customers"), b AS (SELECT region FROM a) '
            "SELECT region FROM b",
            ("region",),
        )
        assert await traced_columns(conn, COPY) == {
            "region": Trace(table_id=CUSTOMERS, column="region")
        }


async def test_a_column_traces_through_a_subquery(control_plane):
    async with _conn(control_plane) as conn:
        await _view(
            conn,
            "SELECT s.id, s.area, s.n FROM (SELECT c.id, c.region AS area, COUNT(*) AS n "
            'FROM "shop"."customers" AS c GROUP BY c.id, c.region) AS s '
            'WHERE s.id IN (SELECT id FROM "shop"."customers")',
            ("id", "area", "n"),
        )
        assert await traced_columns(conn, COPY) == {
            "id": Trace(table_id=CUSTOMERS, column="id"),
            "area": Trace(table_id=CUSTOMERS, column="region"),
        }


async def test_a_grouped_view_with_scalar_subqueries_traces_only_its_carried_columns(control_plane):
    """The groupexposure demo's view_group_exposure shape: a column carried through a LEFT JOIN
    traces to the joined table; a COALESCE, an aggregate and arithmetic over a scalar subquery
    trace to nothing, so the joined table's own refs stay where they are."""
    async with _conn(control_plane) as conn:
        await _table(conn, 3, "pg", "owner_group", ("region", "group_entity", "group_name"))
        await _view(
            conn,
            "SELECT COALESCE(g.group_name, c.customer_name) AS group_name, g.group_entity, "
            "COUNT(DISTINCT c.id) AS customers, "
            '100 * COUNT(*) / (SELECT COUNT(*) FROM "shop"."customers" LIMIT 1) AS pct, '
            'COUNT(*) > 0.25 * (SELECT COUNT(*) FROM "shop"."customers" LIMIT 1) AS over_limit '
            'FROM "shop"."customers" AS c '
            'LEFT JOIN "shop"."owner_group" AS g ON g.region = c.region '
            "GROUP BY COALESCE(g.group_name, c.customer_name), g.group_entity",
            ("group_name", "group_entity", "customers", "pct", "over_limit"),
        )
        assert await traced_columns(conn, COPY) == {
            "group_entity": Trace(table_id=3, column="group_entity"),
        }
        assert await reading_tables(conn, 3) == {COPY}


async def test_a_view_through_a_cte_is_a_reading_table_of_its_source(control_plane):
    async with _conn(control_plane) as conn:
        await _view(
            conn,
            'WITH c AS (SELECT region FROM "shop"."customers") SELECT region FROM c',
            ("region",),
        )
        assert await reading_tables(conn, CUSTOMERS) == {COPY}


# --- a statement command's write ----------------------------------------------------------------


async def _command_copy(conn) -> None:
    """customers_copy, written by the statement command copy_customers: id and region carried,
    customer_name upper-cased. The edges are the ones the model build folds from its write."""
    await _table(conn, COPY, "pg", "customers_copy", _COLUMNS)
    await conn.execute_core(
        insert(tracked_functions).values(
            name="copy_customers",
            impl_kind="statement",
            kind="mutation",
            arguments=[{"name": "area", "type": "varchar"}],
            binding={
                "sql": "INSERT INTO shop.customers_copy (id, region, customer_name) "
                "SELECT c.id, c.region, UPPER(c.customer_name) FROM shop.customers AS c "
                "WHERE c.region = {{area}}"
            },
        )
    )
    for column in _COLUMNS:
        await conn.execute_core(
            insert(lineage_edges).values(
                source_relation="shop.customers",
                source_column=column,
                target_relation="shop.customers_copy",
                target_column=column,
                via="copy_customers",
                via_kind="command",
                source_table_id=CUSTOMERS,
                source_column_name=column,
                target_table_id=COPY,
                target_column_name=column,
            )
        )


async def test_a_column_a_command_writes_unchanged_traces_to_what_it_reads(control_plane):
    async with _conn(control_plane) as conn:
        await _command_copy(conn)
        assert await traced_columns(conn, COPY) == {
            "id": Trace(table_id=CUSTOMERS, column="id"),
            "region": Trace(table_id=CUSTOMERS, column="region"),
        }


async def test_a_table_a_command_writes_is_a_reading_table_of_its_source(control_plane):
    async with _conn(control_plane) as conn:
        await _command_copy(conn)
        assert await reading_tables(conn, CUSTOMERS) == {COPY}


# --- a copy an OpenLineage event reported -------------------------------------------------------


def _input(field: str, subtype: str) -> dict:
    return {
        "namespace": "postgres://db.example:5432",
        "name": "sales.public.customers",
        "field": field,
        "transform": f"DIRECT:{subtype}",
    }


async def _reported_copy(conn) -> None:
    """An Airflow job copied customers to customers_copy on the same server: id and region as
    they are (identity), customer_name transformed."""
    await _table(conn, COPY, "pg", "customers_copy", _COLUMNS)
    common = {
        "job_namespace": "airflow",
        "job_name": "copy_customers",
        "run_id": "run-1",
        "event_time": datetime(2026, 12, 10, tzinfo=timezone.utc),
        "dataset_namespace": "postgres://db.example:5432",
    }
    await conn.execute_core(
        insert(openlineage_run_datasets).values(
            **common, direction="input", dataset_name="sales.public.customers", column_lineage={}
        )
    )
    await conn.execute_core(
        insert(openlineage_run_datasets).values(
            **common,
            direction="output",
            dataset_name="sales.public.customers_copy",
            column_lineage={
                "id": [_input("id", "IDENTITY")],
                "region": [_input("region", "IDENTITY")],
                "customer_name": [_input("customer_name", "TRANSFORMATION")],
            },
        )
    )


async def test_a_column_an_openlineage_job_copied_traces_to_its_input(control_plane):
    async with _conn(control_plane) as conn:
        await _reported_copy(conn)
        assert await traced_columns(conn, COPY) == {
            "id": Trace(table_id=CUSTOMERS, column="id"),
            "region": Trace(table_id=CUSTOMERS, column="region"),
        }


async def test_a_table_an_openlineage_job_writes_is_a_reading_table_of_its_input(control_plane):
    async with _conn(control_plane) as conn:
        await _reported_copy(conn)
        assert await reading_tables(conn, CUSTOMERS) == {COPY}
