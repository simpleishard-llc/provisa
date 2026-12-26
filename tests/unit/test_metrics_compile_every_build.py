# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5b0f7c1e-2f0c-4b57-9d2a-7a1f4e9c2438
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every metric compiles against the model at each build of it (REQ-2438): one that no longer does
fails the build, naming it, and the model in force stays. The rebuild is the real one, over a
control plane, as in test_rebuild_overtaken.py."""

# Requirements: REQ-2438, REQ-1317, REQ-1318

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import delete, update

from provisa.compiler.metric_expand import MetricNotCompiled, compile_metrics
from provisa.core.models import Metric
from tests.unit.test_rebuild_overtaken import state  # noqa: F401 -- the fixture

ROLE = "reader"
_REPO = Path(__file__).resolve().parents[2]


def _table(name: str, *columns: str, **more: Any) -> dict[str, Any]:
    return {
        "source_id": "crm",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [{"name": c, "data_type": "integer", "visible_to": [ROLE]} for c in columns],
        **more,
    }


def _metric(name: str, expression: str) -> dict[str, Any]:
    return {"name": name, "expression": expression, "visible_to": [ROLE]}


#: One metric of one table, one of two tables, one composed of another, one of an aliased table by
#: its alias and one by its table name.
METRICS = {
    "revenue": "SUM(orders.amount)",
    "net": "SUM(orders.amount - refunds.amount)",
    "booked_twice": "2 * metric('booked')",
    "booked": "SUM(bookings.seats)",
    "booked_by_table": "SUM(raw_bookings.seats)",
}


def _config(*metrics: str) -> dict[str, Any]:
    return {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {"id": ROLE, "description": "T.", "capabilities": ["usage"], "domain_access": ["sales"]}
        ],
        "tables": [
            _table("orders", "id", "amount"),
            _table("refunds", "order_id", "amount"),
            _table("raw_bookings", "id", "seats", alias="bookings"),
        ],
        "relationships": [
            {
                "id": "refund_order",
                "source_table_id": "refunds",
                "target_table_id": "orders",
                "source_column": "order_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ],
        "metrics": [_metric(m, METRICS[m]) for m in metrics],
    }


async def _build(state, *metrics: str) -> dict[str, Any]:  # noqa: F811
    from provisa.api.app import _rebuild_schemas
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import sources

    raw = _config(*metrics)
    state.config = parse_config_dict(raw)
    async with state.model_db.acquire() as conn:
        await apply_config(state.config, conn)
        # The boot seeds it (startup_seed); the entities a relationship declares are its tables.
        await conn.upsert(
            sources,
            {"id": DERIVED_SOURCE_ID, "type": "duckdb"},
            index_elements=["id"],
            update_columns=["type"],
        )
    await _rebuild_schemas(raw, converge=False)
    return raw


async def _governed(sql: str) -> str:
    from provisa.pgwire._pipeline import govern_statement

    return (await govern_statement(sql, ROLE)).governed_semantic


async def _table_id(conn, name: str) -> int:
    from provisa.core.repositories import table as table_repo

    row = await table_repo.find_by_table_name(conn, name)
    assert row is not None
    return row["id"]


async def _drop_column(conn, table: str, column: str) -> None:
    from provisa.core.schema_org import table_columns as c

    await conn.execute_core(
        delete(c).where(c.c.table_id == await _table_id(conn, table), c.c.column_name == column)
    )


async def _retire_table(conn, table: str) -> None:
    from provisa.core.schema_org import registered_tables as t

    await conn.execute_core(
        update(t).where(t.c.id == await _table_id(conn, table)).values(retired=True)
    )


@pytest.mark.parametrize(
    "metrics, table, column",
    [
        (["revenue"], "orders", "amount"),
        (["net"], "refunds", "amount"),
        (["booked", "booked_twice"], "bookings", "seats"),
        (["booked"], "bookings", "seats"),
        (["revenue"], "orders", None),
    ],
    ids=["one-table", "two-tables", "of-a-metric", "aliased-table", "table-gone"],
)
async def test_a_model_change_that_breaks_a_metric_fails_the_build_naming_it(
    state,  # noqa: F811
    metrics,
    table,
    column,
) -> None:
    from provisa.api.app import _rebuild_schemas

    raw = await _build(state, *metrics)
    broken = metrics[-1]
    ask = f"SELECT value FROM metrics.{broken}"
    in_force, answered = state._active_runtime().model, await _governed(ask)
    async with state.model_db.acquire() as conn:
        if column is None:
            await _retire_table(conn, table)
        else:
            await _drop_column(conn, table, column)
    with pytest.raises(ValueError, match=f"metric '{broken}'"):
        await _rebuild_schemas(raw, converge=False)
    assert state._active_runtime().model is in_force
    assert await _governed(ask) == answered


async def test_a_metric_is_answered_by_either_name_of_an_aliased_table(state) -> None:  # noqa: F811
    await _build(state, "booked", "booked_by_table")
    for metric in ("booked", "booked_by_table"):
        said = await _governed(f"SELECT id, value FROM metrics.{metric} GROUP BY id")
        assert "FROM bookings" in said


async def test_withdrawing_a_metrics_table_does_not_fail_the_build(state) -> None:  # noqa: F811
    """As a view over one stays: it is answered again once the table is put back (REQ-1921)."""
    from provisa.api.app import _rebuild_schemas
    from provisa.cache.store import NoopCacheStore
    from provisa.core.schema_org import registered_tables as t

    state.response_cache_store = NoopCacheStore()
    raw = await _build(state, "net")
    async with state.model_db.acquire() as conn:
        await conn.execute_core(
            update(t).where(t.c.id == await _table_id(conn, "refunds")).values(withdrawn=True)
        )
    await _rebuild_schemas(raw, converge=False)
    assert "refunds" not in {row["table_name"] for row in state.tables}
    assert "net" in state.metrics


def _row(table_id: int, name: str, *columns: str) -> dict[str, Any]:
    return {
        "id": table_id,
        "table_name": name,
        "alias": None,
        "columns": [{"column_name": c, "alias": None} for c in columns],
    }


def test_a_table_of_the_same_name_in_another_domain_breaks_no_metric() -> None:
    metrics = {"revenue": Metric(name="revenue", expression="SUM(orders.amount)")}
    compile_metrics(metrics, [_row(1, "orders", "amount"), _row(2, "orders", "id")], [])


def test_every_metric_that_does_not_compile_is_named() -> None:
    metrics = {
        name: Metric(name=name, expression=expression)
        for name, expression in {
            "good": "COUNT(orders.id)",
            "gone": "SUM(orders.amount)",
            "unjoined": "SUM(orders.id * other.id)",
        }.items()
    }
    with pytest.raises(MetricNotCompiled) as refused:
        compile_metrics(metrics, [_row(1, "orders", "id"), _row(2, "other", "id")], [])
    assert "'gone'" in str(refused.value) and "'unjoined'" in str(refused.value)
    assert "'good'" not in str(refused.value)


@pytest.mark.parametrize(
    "path",
    [
        *sorted(_REPO.glob("demo/named/*/config.yaml")),
        _REPO / "config/provisa-install.yaml",
    ],
    ids=lambda p: p.parent.name,
)
def test_every_shipped_configurations_metrics_compile(path: Path) -> None:
    from provisa.core.config_loader import views_as_tables

    config = views_as_tables(yaml.safe_load(path.read_text()))
    rows = [
        {
            # A profile's result table names no table of its own: it is read by its alias.
            **_row(i, t.get("table") or t["alias"], *(c["name"] for c in t.get("columns") or [])),
            "alias": t.get("alias"),
        }
        for i, t in enumerate(config.get("tables") or [], start=1)
    ]
    ids = {name: r["id"] for r in rows for name in (r["table_name"], r["alias"]) if name}
    relationships = [
        {
            **r,
            "source_table_id": ids.get(r["source_table_id"]),
            "target_table_id": ids.get(r["target_table_id"]),
        }
        for r in config.get("relationships") or []
        if r.get("target_table_id")
    ]
    metrics = {
        m["name"]: Metric(name=m["name"], expression=m["expression"], from_fact=m.get("from_fact"))
        for m in config.get("metrics") or []
    }
    compile_metrics(metrics, rows, relationships)
