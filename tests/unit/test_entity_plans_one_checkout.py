# Copyright (c) 2026 SimpleIsHard LLC
# Canary: ceb8ebb0-d4bb-438f-b4df-ad51ee0a480f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1900, REQ-2281: an entity view's build reads its plans on the one control-plane connection
it holds. The table node of each grounded column was resolved through the registry by a second
checkout taken while the first was held: on a busy pool the build waited on a connection its own
holder kept, and was refused ``PoolBusy`` (the demo image's provisioning template, Build Provisa
Packages run 51129160593: ``entity_hub__product ... failed to produce``). On a pool of one, the
plans are read with no second checkout."""

# Requirements: REQ-1900, REQ-2281

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import insert
from sqlglot import exp

from provisa.core import database
from provisa.core.environments import org_schema
from provisa.core.schema_org import domains, registered_tables, sources
from provisa.entities import plans, views
from provisa.entities.runner import ScanBook
from provisa.federation.engine import build_engine
from provisa.federation.runtime import EngineRuntime

SOURCE, SCHEMA, TABLE = "shop_pg", "public", "products"


def _pool_of_one(control_plane) -> database.Database:
    schema = org_schema("default")
    engine = control_plane.engine(
        f"{control_plane.url}?options=-csearch_path%3D{schema}", pool_size=1, max_overflow=0
    )
    with engine.begin() as c:
        c.execute(insert(domains).values(id="shop", description=""))
        c.execute(insert(sources).values(id=SOURCE, type="postgresql"))
        c.execute(
            insert(registered_tables).values(
                source_id=SOURCE, domain_id="shop", schema_name=SCHEMA, table_name=TABLE
            )
        )
    return database.Database(engine, name="org-model", search_path=schema)


async def test_an_entity_views_plans_are_read_on_the_connection_it_holds(
    control_plane, monkeypatch
):
    resolved: list[exp.Table] = []

    async def load_plans(_conn, table_node):
        # As plans.load_plans does for each grounded column: its table's engine node.
        resolved.append(
            await table_node({"source_id": SOURCE, "schema_name": SCHEMA, "table_name": TABLE})
        )
        return []

    monkeypatch.setattr(plans, "load_plans", load_plans)
    state = SimpleNamespace(
        model_db=_pool_of_one(control_plane),
        view_sql_map={},
        catalog_for={SOURCE: SOURCE}.__getitem__,
    )
    state.federation_engine = EngineRuntime(build_engine("duckdb"), state)

    with database.checkout_wait(1.0):
        assert await views._plans(state, ScanBook(), ["product"]) == []

    assert [(t.catalog, t.db, t.name) for t in resolved] == [(SOURCE, SCHEMA, TABLE)]
