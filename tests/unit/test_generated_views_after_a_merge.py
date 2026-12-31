# Copyright (c) 2026 Kenneth Stott
# Canary: fd55bcba-8a14-4aad-ab0a-5a9437fc2304
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-29, A GENERATED VIEW'S SQL IS NOT EDITED), REQ-1318: a merge or a deploy
writes each generated view's definition again from what generates it in the target, in its own
transaction, and its plan names the same views and leaves nothing written. A view it would leave
with nothing to generate it refuses the load. Two environments in a real control plane."""

# Requirements: REQ-2281, REQ-1318, REQ-1496

from __future__ import annotations

import pytest
from sqlalchemy import insert, select, update

from provisa.core import env_merge
from provisa.core.env_deploy import DeployError, deploy_tree, plan_deploy
from provisa.core.env_files import kind_path
from provisa.core.env_project import KIND_DIRS, project
from provisa.core.env_repo import commit_files, ensure_repo
from provisa.core.environments import org_schema
from provisa.core.models import DERIVED_SOURCE_ID, Metric
from provisa.core.repositories import metric as metric_repo
from provisa.core.schema_org import registered_tables, sources, table_columns
from provisa.reference_library.domain_tables import table_name
from tests.unit.test_env_reference_doors import repository  # noqa: F401
from tests.unit.test_metric_refused_at_save import _stock
from tests.unit.test_source_setup_outcomes import DEV, ORG, envs  # noqa: F401

STALE = "SELECT 1 AS revenue"


def _revenue(expression: str = "SUM(orders.amount)") -> Metric:
    return Metric(name="revenue", expression=expression, visible_to=[])


async def _stock_dev(dev, *held: Metric) -> None:
    """:func:`_stock` in dev, whose schema the fixture lays out empty."""
    async with dev.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="crm", type="postgresql"))
    await _stock(dev, *held)


async def _view(db, sql: str = STALE, **given) -> int:
    """View ``sales_figures`` of domain sales, composed of metric revenue unless ``given``."""
    async with db.acquire() as conn:
        held = await conn.execute_core(
            select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID)
        )
        if held.first() is None:
            await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        return await conn.insert_returning(
            registered_tables,
            {
                "source_id": DERIVED_SOURCE_ID,
                "domain_id": "sales",
                "schema_name": "views",
                "table_name": "sales_figures",
                "view_sql": sql,
                "view_metrics": {"metrics": ["revenue"], "dimensions": [], "filters": []},
                **given,
            },
            returning="id",
        )


async def _sql(db) -> str | None:
    async with db.acquire() as conn:
        return (
            await conn.execute_core(
                select(registered_tables.c.view_sql).where(
                    registered_tables.c.table_name == "sales_figures"
                )
            )
        ).scalar_one_or_none()


async def _path(db, schema: str, name: str) -> str:
    async with db.acquire() as conn:
        tree = await project(conn, schema)
    [path] = [p for p, b in tree.items() if name in (b.get("table_name"), b.get("name"))]
    return path


async def test_a_merge_writes_a_stale_definition_again_and_its_plan_says_so(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _view(prod)
    plan = await env_merge.plan_merge(prod, ORG, None, DEV)
    assert await _sql(dev) is None  # a plan leaves nothing written
    report = await env_merge.merge_model(prod, ORG, None, DEV)
    written = await _sql(dev)
    assert written is not None and written != STALE and "amount" in written
    assert len(report.regenerated) == 1 and "sales_figures" in report.regenerated[0]
    assert plan.regenerated == report.regenerated
    assert plan.as_dict()["regenerated"] == report.regenerated


async def test_a_view_is_generated_from_the_targets_own_metric(envs):  # noqa: F811
    """A selection leaves the target's metric as it is, so the source's SQL is not the view's."""
    prod, dev = envs
    await _stock(prod, _revenue())
    await _stock_dev(dev, _revenue("AVG(orders.amount)"))
    await _view(prod, "SELECT SUM(orders.amount) AS revenue FROM orders")
    path = await _path(prod, org_schema(ORG), "sales_figures")
    await env_merge.merge_model(prod, ORG, None, DEV, selection=[path])
    written = await _sql(dev)
    assert written is not None and "AVG" in written and "SUM" not in written


async def test_a_definition_that_does_not_differ_is_not_written(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    view = await _view(prod)
    await env_merge.merge_model(prod, ORG, None, DEV)
    async with prod.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == view)
            .values(view_sql=await _sql(dev))
        )
    assert (await env_merge.merge_model(prod, ORG, None, DEV)).regenerated == []


async def test_a_deploy_writes_it_again_too(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _view(prod)
    async with prod.acquire() as conn:
        tree = await project(conn, org_schema(ORG))
    report = await deploy_tree(prod, ORG, DEV, tree, ref="test")
    assert len(report.regenerated) == 1
    assert await _sql(dev) != STALE


async def test_a_load_that_leaves_a_view_without_its_metric_is_refused(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod)
    await _stock_dev(dev, _revenue())
    await _view(dev)
    path = await _path(dev, org_schema(ORG, DEV), "revenue")
    for merge in (env_merge.plan_merge, env_merge.merge_model):
        with pytest.raises(DeployError, match="sales_figures.*unknown metric 'revenue'"):
            await merge(prod, ORG, None, DEV, removals=True, selection=[path])
    async with dev.acquire() as conn:
        assert [m["name"] for m in await metric_repo.list_all(conn)] == ["revenue"]


async def test_a_view_that_could_not_be_generated_before_does_not_refuse_a_load(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _stock_dev(dev)
    await _view(dev, view_metrics={"metrics": ["lost"], "dimensions": [], "filters": []})
    await env_merge.merge_model(prod, ORG, None, DEV)
    assert await _sql(dev) == STALE


async def test_an_adopted_view_is_refused_without_its_entity(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod)
    await _view(
        prod,
        "SELECT h.hub_key FROM entities.party AS h",
        view_metrics=None,
        materialize=True,
        golden_record={"entity": "party", "made_by": "ann", "made_at": "2026-12-30T10:00:00+00:00"},
    )
    for merge in (env_merge.plan_merge, env_merge.merge_model):
        with pytest.raises(DeployError, match="sales_figures.*entity 'party'"):
            await merge(prod, ORG, None, DEV)
    assert await _sql(dev) is None


async def test_a_selected_view_brings_the_metric_it_is_composed_of(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _view(prod)
    path = await _path(prod, org_schema(ORG), "sales_figures")
    report = await env_merge.merge_model(prod, ORG, None, DEV, selection=[path])
    assert any(p.endswith("revenue.yaml") for p in report.pulled_in)
    async with dev.acquire() as conn:
        assert [m["name"] for m in await metric_repo.list_all(conn)] == ["revenue"]


def test_a_selected_adopted_view_brings_its_entitys_term():
    party, order = (kind_path(KIND_DIRS["glossary_terms"], n) for n in ("party", "order"))
    view = "sales/tables/golden_party.yaml"
    source = {
        view: {"table_name": "golden_party", "golden_record": {"entity": "party"}},
        party: {"name": "party", "entity": [{"name": "party"}]},
        order: {"name": "order"},
    }
    needed = env_merge.requirements(view, source[view], source)
    assert party in needed and order not in needed


OWN = "SELECT amount AS revenue FROM orders"


async def _unmarked_tree(prod, dev, sql: str) -> dict:
    """dev holds the generated view; the tree is dev's with that view's file as ``sql`` alone."""
    await _stock(prod, _revenue())
    await _view(prod)
    await env_merge.merge_model(prod, ORG, None, DEV)
    async with dev.acquire() as conn:
        tree = await project(conn, org_schema(ORG, DEV))
    path = await _path(dev, org_schema(ORG, DEV), "sales_figures")
    tree[path] = {k: v for k, v in tree[path].items() if k != "view_metrics"} | {"view_sql": sql}
    return tree


async def _marked(db) -> bool:
    async with db.acquire() as conn:
        return bool(
            (
                await conn.execute_core(
                    select(registered_tables.c.view_metrics).where(
                        registered_tables.c.table_name == "sales_figures"
                    )
                )
            ).scalar_one()
        )


async def test_a_commit_a_fetch_brought_does_not_end_a_views_generation(envs, repository):  # noqa: F811
    """Its own SQL is not used, and both the plan and the load name the view."""
    prod, dev = envs
    tree = await _unmarked_tree(prod, dev, OWN)
    generated = await _sql(dev)
    plan = await plan_deploy(prod, ORG, DEV, tree, ref="0" * 40)
    report = await deploy_tree(prod, ORG, DEV, tree, ref="0" * 40)
    assert len(report.kept_generated) == 1 and "sales_figures" in report.kept_generated[0]
    assert plan.as_dict()["kept_generated"] == report.kept_generated
    assert await _sql(dev) == generated and await _marked(dev)


async def test_a_fetched_file_with_the_generated_sql_is_not_named(envs, repository):  # noqa: F811
    prod, dev = envs
    tree = await _unmarked_tree(prod, dev, OWN)
    [path] = [p for p, b in tree.items() if b.get("table_name") == "sales_figures"]
    tree[path]["view_sql"] = await _sql(dev)
    report = await deploy_tree(prod, ORG, DEV, tree, ref="0" * 40)
    assert report.kept_generated == [] and await _marked(dev)


async def test_a_commit_of_this_control_plane_ends_it(envs, repository):  # noqa: F811
    """The view was removed and a person's own registered under its name: a save already judged."""
    prod, dev = envs
    tree = await _unmarked_tree(prod, dev, OWN)
    own = commit_files(ensure_repo(ORG), "dev", {"a.yaml": "a: 1\n"}, "edit", None)
    assert own
    report = await deploy_tree(prod, ORG, DEV, tree, ref=own)
    assert report.kept_generated == [] and report.regenerated == []
    assert await _sql(dev) == OWN and not await _marked(dev)


# --- a load that renames ---------------------------------------------------------------------------


async def _alias(db, table_name: str, alias: str) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == table_name)
            .values(alias=alias)
        )


async def _orders_as(db, alias: str) -> None:
    """Table orders under ``alias``, and metric revenue over it by that name. The table answers to
    its registered name whatever its alias, so only an alias is a name it can lose."""
    await _alias(db, "orders", alias)
    async with db.acquire() as conn:
        await metric_repo.upsert(conn, _revenue(f"SUM({alias}.amount)"))


async def test_a_fetched_rename_is_followed_by_a_view_whose_file_lost_its_marker(
    envs,  # noqa: F811
    repository,  # noqa: F811
):
    """The view keeps its generator and the SQL held here, which names the table as it was: that
    SQL is written again, so it refuses nothing."""
    prod, dev = envs
    await _stock(prod, _revenue())
    await _orders_as(prod, "booked")
    await _view(prod)
    await env_merge.merge_model(prod, ORG, None, DEV)
    held = await _sql(dev)
    assert held is not None and "booked" in held
    await _orders_as(prod, "bookings")
    async with prod.acquire() as conn:
        tree = await project(conn, org_schema(ORG))
    [path] = [p for p, b in tree.items() if b.get("table_name") == "sales_figures"]
    tree[path] = {k: v for k, v in tree[path].items() if k != "view_metrics"} | {"view_sql": OWN}
    report = await deploy_tree(prod, ORG, DEV, tree, ref="0" * 40)
    assert len(report.kept_generated) == 1 and len(report.regenerated) == 1
    written = await _sql(dev)
    assert written is not None and "bookings" in written and "booked" not in written
    assert await _marked(dev)


async def test_a_merged_rename_is_followed_by_a_view_only_the_target_holds(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _orders_as(prod, "booked")
    await env_merge.merge_model(prod, ORG, None, DEV)
    await _view(dev, "SELECT SUM(booked.amount) AS revenue FROM booked")
    await _orders_as(prod, "bookings")
    report = await env_merge.merge_model(prod, ORG, None, DEV)
    assert len(report.regenerated) == 1
    written = await _sql(dev)
    assert written is not None and "bookings" in written and "booked" not in written


async def test_a_view_of_ones_own_still_refuses_the_rename(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _orders_as(prod, "booked")
    await env_merge.merge_model(prod, ORG, None, DEV)
    await _view(dev, "SELECT amount AS revenue FROM booked", view_metrics=None)
    await _orders_as(prod, "bookings")
    with pytest.raises(DeployError, match="sales_figures.*names 'booked'"):
        await env_merge.merge_model(prod, ORG, None, DEV)


async def test_a_view_renamed_in_a_fetched_commit_stays_generated(envs, repository):  # noqa: F811
    prod, dev = envs
    await _unmarked_tree(prod, dev, OWN)
    generated = await _sql(dev)
    await _alias(prod, "sales_figures", "figures")
    async with prod.acquire() as conn:
        tree = await project(conn, org_schema(ORG))
    [path] = [p for p, b in tree.items() if b.get("table_name") == "sales_figures"]
    tree[path] = {k: v for k, v in tree[path].items() if k != "view_metrics"} | {"view_sql": OWN}
    report = await deploy_tree(prod, ORG, DEV, tree, ref="0" * 40)
    assert len(report.kept_generated) == 1 and "figures" in report.kept_generated[0]
    assert await _sql(dev) == generated and await _marked(dev)
    async with dev.acquire() as conn:
        alias = await conn.execute_core(
            select(registered_tables.c.alias).where(
                registered_tables.c.table_name == "sales_figures"
            )
        )
        assert alias.scalar_one() == "figures"


LIBRARY = "library_documents"

NOT_WRITTEN = {
    "metric it lacks": {"view_metrics": {"metrics": ["lost"], "dimensions": [], "filters": []}},
    "another table's name": {"view_metrics": None, "generated_kind": LIBRARY},
}


async def _another_booked(db) -> None:
    async with db.acquire() as conn:
        other = await conn.insert_returning(
            registered_tables,
            {
                "source_id": "crm",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "salaries",
                "alias": "booked",
            },
            returning="id",
        )
        await conn.execute_core(
            insert(table_columns).values(
                table_id=other, column_name="amount", data_type="integer", visible_to=[]
            )
        )


@pytest.mark.parametrize("reused", [False, True], ids=["alias gone", "alias reused"])
@pytest.mark.parametrize("given", NOT_WRITTEN.values(), ids=NOT_WRITTEN)
async def test_a_view_the_load_does_not_write_again_refuses_the_rename(
    envs,  # noqa: F811
    given,
    reused,
):
    """Its marker does not say that its SQL is written again: it would keep the old name."""
    prod, dev = envs
    await _stock(prod, _revenue())
    await _orders_as(prod, "booked")
    await env_merge.merge_model(prod, ORG, None, DEV)
    held = "SELECT amount AS revenue FROM booked"
    await _view(dev, held, **given)
    await _orders_as(prod, "bookings")
    if reused:
        await _another_booked(prod)
    with pytest.raises(DeployError, match="sales_figures.*names 'booked'"):
        await env_merge.merge_model(prod, ORG, None, DEV)
    assert await _sql(dev) == held


@pytest.mark.parametrize("given", NOT_WRITTEN.values(), ids=NOT_WRITTEN)
async def test_a_commit_that_renames_is_refused_by_it_too(envs, repository, given):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _orders_as(prod, "booked")
    await env_merge.merge_model(prod, ORG, None, DEV)
    held = "SELECT amount AS revenue FROM booked"
    await _view(dev, held, **given)
    async with dev.acquire() as conn:
        carried = await project(conn, org_schema(ORG, DEV))
    path = await _path(dev, org_schema(ORG, DEV), "sales_figures")
    await _orders_as(prod, "bookings")
    async with prod.acquire() as conn:
        tree = {**await project(conn, org_schema(ORG)), path: carried[path]}
    with pytest.raises(DeployError, match="sales_figures.*names 'booked'"):
        await deploy_tree(prod, ORG, DEV, tree, ref="0" * 40)
    assert await _sql(dev) == held


async def test_a_domains_library_table_follows_the_rename(envs):  # noqa: F811
    prod, dev = envs
    await _stock(prod, _revenue())
    await _orders_as(prod, "booked")
    await env_merge.merge_model(prod, ORG, None, DEV)
    name = table_name(LIBRARY, "sales")
    held = "SELECT amount AS revenue FROM booked"
    await _view(dev, held, view_metrics=None, generated_kind=LIBRARY, table_name=name)
    await _orders_as(prod, "bookings")
    report = await env_merge.merge_model(prod, ORG, None, DEV)
    assert len(report.regenerated) == 1 and name in report.regenerated[0]
