# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1f0c52-9d3e-4a86-b0f4-2c6e8d15a973
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A load of a table whose alias differs between two environments renames it (REQ-1490, REQ-1496).

A registered table is known by its source, schema and table name; its file's path follows its alias
and its domain. A merge, a pull, a deploy, an undo and a redo that hold it at another path therefore
move the table the environment has: it keeps its id and what is on it, and what refers to it by path
follows. What names it in SQL by the old name cannot follow, and the load is refused naming it, with
nothing written. Each goes through its route here, over the real store of two environments.
"""

# Requirements: REQ-1490, REQ-1496, REQ-1506, REQ-1526, REQ-1548, REQ-1555, REQ-2248

from __future__ import annotations

import copy
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from provisa.api.admin import environments_router as er
from provisa.api.errors import ApiError
from provisa.core import env_approvals, env_files
from provisa.core.env_conflicts import against_base
from provisa.core.env_deploy import DeployError, deploy_tree, plan_deploy
from provisa.core.env_merge import merge_model, merged_tree, plan_merge
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    data_product_tables,
    data_products,
    domains,
    erd_layout_tables,
    erd_layouts,
    metrics,
    registered_tables,
    relationships,
    rls_rules,
    table_columns,
    tag_assignments,
    tags,
)
from tests.unit.test_environment_materialize_right import (  # noqa: F401 -- fixtures
    _request,
    envs,
    moves,
)

ORG = "default"
LOADS = ["merge", "pull", "deploy", "approve"]
STEPS = ["undo", "redo"]

#: The alias each environment gives one table: prod's, then the one loaded into it.
RENAMES = {
    "given": (None, "Sales Order"),
    "taken away": ("Sales Order", None),
    "changed": ("Order One", "Order Two"),
}


async def _set(store: Any, table_name: str, **values: Any) -> None:
    async with store.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == table_name)
            .values(**values)
        )


async def _add(store: Any, table: Any, **values: Any) -> Any:
    async with store.acquire() as conn:
        result = await conn.execute_core(
            insert(table).values(**values).returning(*table.primary_key.columns)
        )
        return result.fetchone()[0]


async def _table(store: Any, name: str, **values: Any) -> int:
    held = {"source_id": "pg", "domain_id": "sales", "schema_name": "public", "table_name": name}
    return await _add(store, registered_tables, **{**held, **values})


async def _view(store: Any, name: str, sql: str, **values: Any) -> int:
    view = {"source_id": DERIVED_SOURCE_ID, "schema_name": "views", "view_sql": sql, **values}
    return await _table(store, name, **view)


async def _rows(store: Any, table: Any) -> list[dict[str, Any]]:
    async with store.acquire() as conn:
        found = await conn.execute_core(select(table))
        return [dict(r._mapping) for r in found.fetchall()]


async def _registered(store: Any) -> dict[str, dict[str, Any]]:
    """The tables of ``store`` this file makes, by table name; each there once."""
    rows = [
        r
        for r in await _rows(store, registered_tables)
        if r["source_id"] in ("pg", DERIVED_SOURCE_ID)
    ]
    assert len({r["table_name"] for r in rows}) == len(rows)
    return {r["table_name"]: r for r in rows}


async def _load(moves: Any, door: str, *, tree: dict | None = None) -> dict:  # noqa: F811
    """dev's model, or ``tree``, brought to prod through ``door``."""
    incoming = tree if tree is not None else await moves.model(moves.dev)
    moves.monkeypatch.setattr(env_files, "load", lambda _files: copy.deepcopy(incoming))
    return await moves.through(door, "materializer")


async def _refused(moves: Any, door: str, *named: str) -> None:  # noqa: F811
    """The load is refused through ``door`` naming ``named``, and prod is as it was."""
    before = await moves.model()
    with pytest.raises(ApiError) as refused:
        await _load(moves, door)
    assert (refused.value.status_code, refused.value.code) == (
        422,
        "environments.tree_does_not_hold",
    )
    for name in named:
        assert name in refused.value.detail
    assert await moves.model() == before


# -- the table is renamed ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["table", "view"])
@pytest.mark.parametrize("rename", RENAMES)
@pytest.mark.parametrize("door", [*LOADS, *STEPS])
async def test_a_table_under_another_alias_is_renamed(moves, door, rename, kind):  # noqa: F811
    held, brought = RENAMES[rename]
    name = "orders"
    if kind == "view":
        name = "v_orders"
        for store in (moves.prod, moves.dev):
            await _view(store, name, "SELECT id FROM finance.ledger")
    await _set(moves.prod, name, alias=held)
    await _set(moves.dev, name, alias=brought)
    before = await _registered(moves.prod)

    await _load(moves, door)

    after = await _registered(moves.prod)
    assert set(after) == set(before)
    assert after[name]["alias"] == brought
    assert after[name]["id"] == before[name]["id"]
    assert after[name]["retired"] is False


async def test_a_rename_is_undone_and_redone(moves):  # noqa: F811
    await _set(moves.prod, "orders", alias="Before")
    [held] = [r["id"] for r in (await _registered(moves.prod)).values() if r["alias"] == "Before"]
    first = await moves.model()
    await _set(moves.prod, "orders", alias="After")
    second = await moves.model()

    await _load(moves, "undo", tree=first)
    assert await moves.model() == first
    await _load(moves, "redo", tree=second)
    assert await moves.model() == second
    assert (await _registered(moves.prod))["orders"]["id"] == held


@pytest.mark.parametrize("door", LOADS)
async def test_a_table_in_another_domain_is_moved_there(moves, door):  # noqa: F811
    """Its path follows its domain as it follows its alias."""
    held = (await _registered(moves.prod))["orders"]["id"]
    await _set(moves.dev, "orders", domain_id="finance")
    await _load(moves, door)
    after = (await _registered(moves.prod))["orders"]
    assert (after["id"], after["domain_id"], after["retired"]) == (held, "finance", False)


@pytest.mark.parametrize("door", LOADS)
async def test_two_tables_that_trade_aliases_keep_their_own_rows(moves, door):  # noqa: F811
    for store, first, second in ((moves.prod, "A", "B"), (moves.dev, "B", "A")):
        await _set(store, "orders", alias=first)
        await _table(store, "returns", alias=second)
    before = await _registered(moves.prod)
    await _load(moves, door)
    after = await _registered(moves.prod)
    assert {n: (r["id"], r["alias"]) for n, r in after.items() if n != "ledger"} == {
        "orders": (before["orders"]["id"], "B"),
        "returns": (before["returns"]["id"], "A"),
    }


async def test_a_table_read_from_another_schema_under_one_alias_keeps_its_row(moves):  # noqa: F811
    """A path both hold is one object still: what it is read from changed."""
    held = (await _registered(moves.prod))["orders"]["id"]
    await _set(moves.dev, "orders", schema_name="archive")
    await _load(moves, "deploy")
    after = (await _registered(moves.prod))["orders"]
    assert (after["id"], after["schema_name"]) == (held, "archive")


# -- what is on it and what refers to it follow ------------------------------------------------


async def _model_around(store: Any) -> dict[str, int]:
    """A model in ``store`` that refers to its table ``orders`` in every way a path does."""
    held = await _registered(store)
    orders, ledger = held["orders"]["id"], held["ledger"]["id"]
    await _add(store, table_columns, table_id=orders, column_name="total")
    await _add(
        store,
        relationships,
        id="ledger_orders",
        source_table_id=ledger,
        target_table_id=orders,
        source_column="order_id",
        target_column="id",
        cardinality="many-to-one",
        relation_kind="related",
        alias="order",
    )
    await _add(store, data_products, id="book", name="book", domain_id="finance")
    await _add(store, data_product_tables, product_id="book", table_id=orders)
    await _add(store, erd_layouts, name="overview", options={})
    await _add(store, erd_layout_tables, layout_name="overview", table_id=orders, x=1.0, y=2.0)
    rule = await _add(
        store, rls_rules, table_id=orders, role_id="developer", filter_expr=_filter("total > 1")
    )
    await _add(store, tags, id="reviewed")
    await _add(
        store,
        tag_assignments,
        tag_id="reviewed",
        base_tag_id="reviewed",
        object_type="rls_rule",
        rls_rule_id=rule,
        object_key=f"rls_rule:{rule}",
    )
    return {"orders": orders, "rule": rule}


def _filter(text: str) -> bytes:
    from provisa.core.repositories.rls import _encrypt_filter

    return _encrypt_filter(text)


async def test_what_only_prod_has_follows_a_merged_rename(moves):  # noqa: F811
    ids = await _model_around(moves.prod)
    await _set(moves.dev, "orders", alias="Sales Order")
    await _load(moves, "merge")

    # The edge is in ledger's file, which dev has without it, so the merge retires it (REQ-2248).
    [edge] = await _rows(moves.prod, relationships)
    assert (edge["target_table_id"], edge["retired"]) == (ids["orders"], True)
    [member] = await _rows(moves.prod, data_product_tables)
    assert member["table_id"] == ids["orders"]
    [placed] = await _rows(moves.prod, erd_layout_tables)
    assert (placed["table_id"], placed["x"]) == (ids["orders"], 1.0)
    # The table's file is the source's, as in every merge; what the source has none of in it is
    # the target's to lose, but its columns, which are retired (REQ-2248).
    [column] = [c for c in await _rows(moves.prod, table_columns) if c["table_id"] == ids["orders"]]
    assert (column["column_name"], column["retired"]) == ("total", True)


async def test_what_is_on_the_table_keeps_its_ids(moves):  # noqa: F811
    ids = await _model_around(moves.prod)
    was, now = "sales/tables/orders.yaml", "sales/tables/Sales%20Order.yaml"
    files = env_files.dump(await moves.model())
    renamed = env_files.load({p.replace(was, now): t.replace(was, now) for p, t in files.items()})
    renamed[now]["alias"] = "Sales Order"
    await _load(moves, "deploy", tree=renamed)

    assert await moves.model() == renamed
    [rule] = await _rows(moves.prod, rls_rules)
    assert (rule["id"], rule["table_id"]) == (ids["rule"], ids["orders"])
    [tag] = [t for t in await _rows(moves.prod, tag_assignments) if t["tag_id"] == "reviewed"]
    assert tag["rls_rule_id"] == ids["rule"]


# -- what cannot follow refuses the load -------------------------------------------------------


async def test_a_view_only_prod_has_that_reads_the_old_name_refuses(moves):  # noqa: F811
    await _set(moves.prod, "orders", alias="booked")
    await _view(moves.prod, "v_mine", "SELECT id FROM sales.booked")
    await _refused(moves, "merge", "sales/tables/v_mine.yaml", "'booked'", "pg.public.orders")


@pytest.mark.parametrize("door", ["merge", "pull", "deploy", "undo", "redo"])
async def test_a_view_loaded_with_the_old_name_in_it_refuses(moves, door):  # noqa: F811
    """The view reads a name no table has once the load is made."""
    await _set(moves.prod, "orders", alias="booked")
    for store in (moves.prod, moves.dev):
        await _view(store, "v_ours", "SELECT id FROM sales.booked")
    await _refused(moves, door, "sales/tables/v_ours.yaml", "'booked'")


@pytest.mark.parametrize("door", ["merge", "deploy"])
async def test_a_view_loaded_with_the_new_name_in_it_lands(moves, door):  # noqa: F811
    for store, alias in ((moves.prod, "booked"), (moves.dev, "sold")):
        await _set(store, "orders", alias=alias)
        await _view(store, "v_ours", f"SELECT id FROM sales.{alias}")
    await _load(moves, door)
    assert (await _registered(moves.prod))["v_ours"]["view_sql"] == "SELECT id FROM sales.sold"


async def test_a_view_that_reads_the_registered_name_does_not_refuse(moves):  # noqa: F811
    """A table answers to its registered name whatever its alias."""
    await _set(moves.prod, "orders", alias="booked")
    await _view(moves.prod, "v_mine", "SELECT id FROM sales.orders")
    await _load(moves, "merge")
    assert (await _registered(moves.prod))["orders"]["alias"] is None


async def test_a_view_only_prod_has_is_not_left_reading_another_table(moves):  # noqa: F811
    """The old name is another table's now: the view would read it without a word."""
    for store, first, second in ((moves.prod, "a", "b"), (moves.dev, "b", "a")):
        await _set(store, "orders", alias=first)
        await _table(store, "returns", alias=second)
    await _view(moves.prod, "v_mine", "SELECT id FROM sales.a")
    await _refused(moves, "merge", "sales/tables/v_mine.yaml", "'a'")


async def test_a_metric_only_prod_has_that_reads_the_old_name_refuses(moves):  # noqa: F811
    await _set(moves.prod, "orders", alias="booked")
    await _add(moves.prod, metrics, name="revenue", expression="COUNT(booked.id)")
    await _refused(moves, "merge", "metrics/revenue.yaml", "'booked'")


async def test_a_row_rule_that_reads_the_old_name_refuses(moves):  # noqa: F811
    await _set(moves.prod, "orders", alias="booked")
    await _add(
        moves.prod,
        rls_rules,
        domain_id="finance",
        role_id="developer",
        filter_expr=_filter("id IN (SELECT id FROM sales.booked)"),
    )
    await _set(moves.dev, "orders", alias="sold")
    body = er.MergeBody(
        from_env="dev", message="done", selection=["sales/tables/sold.yaml"], dry_run=True
    )
    request: Any = _request("materializer")
    with pytest.raises(ApiError, match="finance/domain.yaml"):
        await er.merge_into_environment(request, ORG, "prod", body)


@pytest.mark.parametrize("door", ["merge", "pull", "deploy", "undo"])
async def test_a_name_another_table_holds_refuses(moves, door):  # noqa: F811
    """A retired table's name stays taken too (REQ-2248)."""
    await _table(moves.prod, "returns", alias="booked")
    await _set(moves.dev, "orders", alias="booked")
    await _refused(moves, door, "sales/tables/booked.yaml", "pg.public.returns", "pg.public.orders")


async def test_a_request_whose_load_is_refused_since_is_stale(moves):  # noqa: F811
    """It is still listed, and approving it says why it cannot land."""
    await _set(moves.prod, "orders", alias="booked")
    asked = await env_approvals.request_merge(
        moves.platform, moves.prod, ORG, source_env="dev", target_env="prod", requested_by="dev"
    )
    assert await env_approvals.effective_state(moves.prod, ORG, asked) == env_approvals.REQUESTED
    await _view(moves.prod, "v_mine", "SELECT id FROM sales.booked")
    assert await env_approvals.effective_state(moves.prod, ORG, asked) == env_approvals.STALE
    request: Any = _request("materializer")
    with pytest.raises(ApiError, match="v_mine") as refused:
        await er.decide_merge_request(request, ORG, asked["id"], er.DecideBody(approve=True))
    assert refused.value.code == "environments.tree_does_not_hold"


async def test_a_plan_refuses_what_the_load_refuses(moves):  # noqa: F811
    await _set(moves.prod, "orders", alias="booked")
    await _view(moves.prod, "v_mine", "SELECT id FROM sales.booked")
    with pytest.raises(DeployError, match="v_mine"):
        await plan_merge(moves.prod, ORG, "dev", None)


async def test_a_tree_that_registers_one_table_twice_is_refused(moves):  # noqa: F811
    """What a text merge of two renames leaves."""
    tree = await moves.model(moves.dev)
    body = tree["sales/tables/orders.yaml"]
    tree["sales/tables/again.yaml"] = {**body, "alias": "again"}
    before = await moves.model()
    with pytest.raises(DeployError, match="again.yaml.*orders.yaml") as refused:
        await deploy_tree(moves.prod, ORG, None, tree, ref="test")
    assert "pg.public.orders" in str(refused.value)
    assert await moves.model() == before


# -- scope, report and conflicts ---------------------------------------------------------------


async def test_a_merge_that_does_not_carry_the_table_does_not_rename_it(moves):  # noqa: F811
    await _set(moves.dev, "orders", alias="sold")
    await _set(moves.dev, "ledger", description="ours")
    request: Any = _request("materializer")
    body = er.MergeBody(from_env="dev", message="m", selection=["finance/tables/ledger.yaml"])
    await er.merge_into_environment(request, ORG, "prod", body)
    after = await _registered(moves.prod)
    assert (after["orders"]["alias"], after["ledger"]["description"]) == (None, "ours")


@pytest.mark.parametrize("named", ["sold", "orders"])
async def test_a_merge_of_the_table_alone_renames_it(moves, named):  # noqa: F811
    """Named as the source has it or as the target does: it is one table."""
    await _set(moves.dev, "orders", alias="sold")
    request: Any = _request("materializer")
    path = f"sales/tables/{named}.yaml"
    body = er.MergeBody(from_env="dev", message="m", selection=[path], removals=True)
    await er.merge_into_environment(request, ORG, "prod", body)
    after = (await _registered(moves.prod))["orders"]
    assert (after["alias"], after["retired"]) == ("sold", False)


async def _edge_to_orders(store: Any) -> None:
    held = await _registered(store)
    await _add(
        store,
        relationships,
        id="ledger_orders",
        source_table_id=held["ledger"]["id"],
        target_table_id=held["orders"]["id"],
        source_column="order_id",
        target_column="id",
        cardinality="many-to-one",
        relation_kind="related",
        alias="order",
    )


async def test_a_selection_that_refers_to_the_renamed_table_carries_the_rename(moves):  # noqa: F811
    held = (await _registered(moves.prod))["orders"]["id"]
    await _set(moves.dev, "orders", alias="sold")
    await _edge_to_orders(moves.dev)
    report = await merge_model(
        moves.prod, ORG, "dev", None, selection=["finance/tables/ledger.yaml"]
    )
    assert report.pulled_in == ["sales/tables/sold.yaml"]
    after = (await _registered(moves.prod))["orders"]
    assert (after["id"], after["alias"]) == (held, "sold")
    [edge] = await _rows(moves.prod, relationships)
    assert edge["target_table_id"] == held


async def test_a_selection_is_not_joined_to_another_table_at_the_path(moves):  # noqa: F811
    """What the selection refers to has, in the target, the path of another table."""
    await _set(moves.dev, "orders", alias="sold")
    await _edge_to_orders(moves.dev)
    await _table(moves.prod, "returns", alias="sold")
    before = await moves.model()
    with pytest.raises(DeployError, match="pg.public.returns"):
        await merge_model(moves.prod, ORG, "dev", None, selection=["finance/tables/ledger.yaml"])
    assert await moves.model() == before


async def test_a_row_rule_in_postgresql_does_not_refuse_a_rename(moves):  # noqa: F811
    """A rule is read as its save reads it."""
    text = "region ~* '^e' AND owner = current_setting('provisa.user')::text"
    await _add(
        moves.prod, rls_rules, domain_id="finance", role_id="developer", filter_expr=_filter(text)
    )
    await _set(moves.dev, "orders", alias="sold")
    await _load(moves, "merge")
    assert (await _registered(moves.prod))["orders"]["alias"] == "sold"


@pytest.mark.parametrize("change", [{"alias": "sold"}, {"domain_id": "finance"}])
async def test_the_report_calls_it_changed_and_nothing_removed(moves, change):  # noqa: F811
    await _set(moves.dev, "orders", **change)
    for report in (
        await plan_merge(moves.prod, ORG, "dev", None),
        await plan_deploy(moves.prod, ORG, None, await moves.model(moves.dev), ref="test"),
    ):
        [renamed] = [p for p in report.delta.changed if p.startswith(("sales/t", "finance/t"))]
        assert renamed in ("sales/tables/sold.yaml", "finance/tables/orders.yaml")
        assert not [p for p in (*report.delta.added, *report.delta.removed) if "/tables/" in p]


def test_two_renames_of_one_table_are_one_conflict(monkeypatch):
    def tree(alias: str) -> dict[str, dict[str, Any]]:
        body = {"source_id": "pg", "schema_name": "public", "table_name": "orders", "alias": alias}
        return {f"sales/tables/{alias}.yaml": body}

    monkeypatch.setattr("provisa.core.env_repo.files_at", lambda *_a: {})
    monkeypatch.setattr(env_files, "load", lambda _files: tree("first"))
    [conflict] = against_base(ORG, "b" * 40, tree("theirs"), tree("ours"))
    assert conflict.as_dict() == {
        "path": "sales/tables/theirs.yaml",
        "source": "changed",
        "target": "changed",
    }
    assert against_base(ORG, "b" * 40, tree("theirs"), tree("first")) == []


def test_an_agent_that_draws_a_renamed_view_draws_it_still():
    """As a rename of the view itself leaves it (REQ-2465)."""

    def view(alias: str) -> dict[str, Any]:
        return {
            "source_id": DERIVED_SOURCE_ID,
            "schema_name": "views",
            "table_name": "v",
            "alias": alias,
            "view_sql": "SELECT 1 AS n",
        }

    def agent(name: str) -> dict[str, Any]:
        source = {"kind": "view", "name": name}
        return {"domain_id": "sales", "layout": [{"parameters": {"source": source}}]}

    source = {"sales/tables/new.yaml": view("new")}
    target = {"sales/tables/old.yaml": view("old"), "agents/a.yaml": agent("sales.old")}
    merged = merged_tree(source, target, {*source, *target}, False)
    assert merged == {**source, "agents/a.yaml": agent("sales.new")}


async def test_a_table_whose_domain_the_source_retired_is_retired_with_it(moves):  # noqa: F811
    """A retired domain's tables are under its own key (REQ-2248): another path of the same table."""
    held = (await _registered(moves.prod))["orders"]["id"]
    key = "sales~retired~abc"
    stamp = {"retired": True, "status_reason": "gone"}
    await _add(moves.dev, domains, id=key, retired_id="sales", **stamp)
    await _set(moves.dev, "orders", domain_id=key, **stamp)
    await _load(moves, "merge")
    after = (await _registered(moves.prod))["orders"]
    assert (after["id"], after["domain_id"], after["retired"]) == (held, key, True)
