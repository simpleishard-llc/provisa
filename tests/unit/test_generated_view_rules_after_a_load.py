# Copyright (c) 2026 Kenneth Stott
# Canary: 8c47dda6-14b6-4ca5-95d1-0aeb6419478a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1922, REQ-2281 (amended 2026-12-29): a load that writes a materialized view's definition again
from its metrics gives each column the rules and the copied tags of the source columns it gains, as a
save of the metric does. Two environments in a real control plane, read through the governed statement."""

# Requirements: REQ-1375, REQ-1922, REQ-2281, REQ-1318

from __future__ import annotations

import pytest
from sqlalchemy import delete, select, update

from provisa.api.admin._metric_views import compile_view_metrics_sql, regenerate_metric_views
from provisa.core import env_copy, env_merge, model_change
from provisa.core.database import Database
from provisa.core.env_classes import UNBOUND
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_project import project
from provisa.core.environments import org_schema
from provisa.core.models import DERIVED_SOURCE_ID, Column, Metric, Table, ViewMetricsSpec
from provisa.core.repositories import metric as metric_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import metadata, registered_tables
from provisa.mv.source_rules import copy_source_rules, stored_rules
from tests.unit.test_rebuild_overtaken import _ask, state  # noqa: F401
from tests.unit.test_source_setup_outcomes import DEV, ORG
from tests.unit.test_source_tags import PII, _tag, _tags
from tests.unit.test_view_rules_through_sql import org  # noqa: F401
from tests.unit.test_view_source_rules import (
    BOTH,
    PARTIAL,
    _column,
    _held,
    _masked,
    _raw,
    _table,
)

READ = "SELECT region, last_one FROM sales.tops"
OPEN, RULED = "MAX(customers.id)", "MAX(customers.id || customers.email)"


def _allow(_where) -> None:
    return None


async def _metric(db, expression: str) -> None:
    async with db.acquire() as conn, model_change.scope("test"):
        await metric_repo.upsert(
            conn, Metric(name="last_one", expression=expression, visible_to=[])
        )


async def _made(org):  # noqa: F811
    """Materialized view ``tops`` of metric ``last_one``, over a column without rules."""
    customers = _table(
        "customers", _column("region"), _column("id"), _column("email", _masked(PARTIAL))
    )
    raw = _raw([customers], [])
    await org.load(raw)
    db = org.state.model_db
    await _metric(db, OPEN)
    spec = ViewMetricsSpec(metrics=["last_one"], dimensions=["region"])
    async with db.acquire() as conn, model_change.scope("test"):
        await _tag(conn, "customers", "email", PII)
        before = await stored_rules(conn)
        view = await table_repo.upsert(
            conn,
            Table(
                source_id=DERIVED_SOURCE_ID,
                domain_id="sales",
                schema_name="views",
                table_name="tops",
                view_sql=await compile_view_metrics_sql(conn, spec),
                materialize=True,
                columns=[
                    Column(name=n, data_type="varchar", visible_to=BOTH)
                    for n in ("region", "last_one")
                ],
            ),
        )
        await table_repo.update_values(conn, view, {"view_metrics": spec.model_dump()})
        await copy_source_rules(conn, before, only=view)
    return raw, db


async def _dev_of(control_plane, db) -> Database:
    prod, dev = org_schema(ORG), org_schema(ORG, DEV)
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'CREATE SCHEMA "{dev}"')
        for t in metadata.sorted_tables:
            c.exec_driver_sql(
                f'CREATE TABLE "{dev}"."{t.name}" (LIKE "{prod}"."{t.name}" INCLUDING ALL)'
            )
    url = f"{control_plane.url}?options=-csearch_path%3D{dev}"
    out = Database(control_plane.engine(url), name="org-model", search_path=dev)
    await env_copy.copy_model(db, ORG, None, DEV, landing=UNBOUND)
    return out


async def _paths(db, schema: str, name: str) -> list[str]:
    async with db.acquire() as conn:
        tree = await project(conn, schema)
    return [p for p, b in tree.items() if name in (b.get("name"), b.get("table_name"))]


async def _saved(db, control_plane) -> None:
    await _metric(db, RULED)
    async with db.acquire() as conn, model_change.scope("test"):
        await regenerate_metric_views(conn, "last_one", identity=None)


async def _metric_merged(db, control_plane) -> None:
    dev = await _dev_of(control_plane, db)
    await _metric(dev, RULED)
    chosen = await _paths(dev, org_schema(ORG, DEV), "last_one")
    await env_merge.merge_model(db, ORG, DEV, None, selection=chosen, view_right=_allow)


async def _merged_without_the_view(db, control_plane) -> None:
    dev = await _dev_of(control_plane, db)
    await _metric(dev, RULED)
    async with dev.acquire() as conn:
        await conn.execute_core(
            delete(registered_tables).where(registered_tables.c.table_name == "tops")
        )
    await env_merge.merge_model(db, ORG, DEV, None, view_right=_allow)


async def _fetched(db, control_plane) -> None:
    async with db.acquire() as conn:
        tree = await project(conn, org_schema(ORG))
    [path] = await _paths(db, org_schema(ORG), "last_one")
    tree[path] = {**tree[path], "expression": RULED}
    await deploy_tree(db, ORG, None, tree, ref="0" * 40, view_right=_allow)


async def _view_merged(db, control_plane) -> None:
    """The target's own metric reads the column; its view was left as it was made."""
    dev = await _dev_of(control_plane, db)
    await _metric(db, RULED)
    async with dev.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == "tops")
            .values(description="described")
        )
    chosen = await _paths(dev, org_schema(ORG, DEV), "tops")
    await env_merge.merge_model(db, ORG, DEV, None, selection=chosen, view_right=_allow)


@pytest.mark.parametrize(
    "way", [_saved, _metric_merged, _merged_without_the_view, _fetched, _view_merged]
)
async def test_a_view_written_again_has_the_rules_of_what_it_gains(
    org,  # noqa: F811
    control_plane,
    monkeypatch,
    way,
):
    monkeypatch.setattr(env_merge, "_source_ref", lambda _org, env: env or "prod")
    monkeypatch.setattr(env_merge, "_base", lambda _org, _source, _target: None)
    raw, db = await _made(org)
    await way(db, control_plane)
    await org.build(raw)
    async with db.acquire() as conn:
        sql = (
            await conn.execute_core(
                select(registered_tables.c.view_sql).where(registered_tables.c.table_name == "tops")
            )
        ).scalar_one()
        held = await _held(conn, "tops")
        tags = await _tags(conn, "tops")
    assert "email" in sql
    assert [(m["to"], m["mask"] and m["mask"]["value"]) for m in held["last_one"][0]] == [
        (["reader"], "****"),
        (None, None),
    ]
    assert held["region"][0] == []
    assert tags == {"last_one": {PII}}  # REQ-1375
    assert "'****' AS \"last_one\"" in await _ask("reader", READ)
    assert "'****'" not in await _ask("steward", READ)
