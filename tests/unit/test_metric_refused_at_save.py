# Copyright (c) 2026 Kenneth Stott
# Canary: 1f8212c7-d094-47cd-a3af-2f3086d4d644
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No metric the next model build would refuse is stored (REQ-2438): a save of one, or a change to
the model one uses, is refused by the metric's name and stores nothing, whichever way it is written
-- the admin API, MCP, a configuration, an environment load -- and a dry run says so first."""

# Requirements: REQ-2438, REQ-1317, REQ-1319, REQ-1918, REQ-1969, REQ-2222

from __future__ import annotations

import copy
import re
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from provisa.api.admin import schema_mutation
from provisa.api.admin.types import ColumnInput, MetricInput, RelationshipInput, TableInput
from provisa.compiler.metric_expand import MetricNotCompiled
from provisa.core.models import Column, Metric
from provisa.core.repositories import metric as metric_repo
from provisa.core.schema_org import metrics, registered_tables, relationships, table_columns
from tests.unit.table_version import as_read
from tests.unit.test_metrics_compile_every_build import _config, _metric
from tests.unit.test_rebuild_overtaken import state  # noqa: F401 -- the fixture
from tests.unit.test_source_setup_outcomes import DEV, ORG, envs  # noqa: F401 -- the fixture
from tests.unit.test_table_save_atomic import _info, _served, plane  # noqa: F401 -- fixtures

NOT_COMPILED = "model.metric_not_compiled"


def _column(name: str, **more: Any) -> ColumnInput:
    return ColumnInput(name=name, data_type="integer", visible_to=["support"], **more)


def _table(name: str, *columns: ColumnInput, **more: Any) -> TableInput:
    return TableInput(
        source_id="pg",
        domain_id="sales",
        schema_name="public",
        table_name=name,
        columns=list(columns),
        **more,
    )


@pytest.fixture
async def model(plane, monkeypatch):  # noqa: F811
    """``orders``, served as ``bookings`` with its ``qty`` as ``seats``, and ``refunds`` related
    to it."""
    from provisa.api.admin import schema_mutation_ops

    async def _columns(_pool, inp):
        return [
            Column(name=c.name, data_type=c.data_type, visible_to=c.visible_to, alias=c.alias)
            for c in inp.columns
        ], None

    for module in (schema_mutation, schema_mutation_ops):
        monkeypatch.setattr(module, "_build_columns_for_input", _columns)
    for table in (
        _table("orders", _column("id"), _column("qty", alias="seats"), alias="bookings"),
        _table("refunds", _column("order_id"), _column("amount")),
    ):
        made = await schema_mutation_ops.register_table(_info(), table)
        assert made.success, made.message
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(relationships).values(
                relation_kind="identity",
                id="refund_order",
                source_table_id=await _id(conn, "refunds"),
                target_table_id=await _id(conn, "orders"),
                source_column="order_id",
                target_column="id",
                cardinality="many-to-one",
            )
        )
    return plane


async def _id(conn, name: str) -> int:
    t = registered_tables
    return (await conn.execute_core(select(t.c.id).where(t.c.table_name == name))).scalar_one()


async def _hold(db, **expressions: str) -> None:
    async with db.acquire() as conn:
        for name, expression in expressions.items():
            await metric_repo.upsert(
                conn, Metric(name=name, expression=expression, visible_to=["support"])
            )


async def _metrics(db) -> dict[str, str]:
    m = metrics
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(m.c.name, m.c.expression).where(m.c.retired.is_(False))
        )
        return {r.name: r.expression for r in rows.fetchall()}


def _refused(result, *names: str) -> None:
    assert (result.success, result.code) == (False, NOT_COMPILED), result.message
    # The reader's language words the refusal from its params: the metrics, and why each fails.
    why = re.sub(r"metric '([^']+)' does not compile against the model: ", r"\1: ", result.message)
    assert result.params == {"metrics": ", ".join(names), "reasons": why}
    assert all(f"metric '{n}'" in result.message for n in names)


# --- a metric's own save -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "expression",
    ["SUM(orders.missing)", "SUM(nowhere.qty)", "SUM(orders.qty) + SUM(nowhere.qty)"],
    ids=["column", "table", "one-of-two-tables"],
)
async def test_a_new_metric_that_does_not_compile_is_not_stored(model, expression):
    result = await schema_mutation.Mutation().create_metric(
        _info(), MetricInput(name="broken", expression=expression)
    )
    _refused(result, "broken")
    assert await _metrics(model) == {}


async def test_a_new_metric_composed_of_one_that_is_not_there_is_not_stored(model):
    """Refused before the save's transaction, where its domains are read from its expression."""
    result = await schema_mutation.Mutation().create_metric(
        _info(), MetricInput(name="broken", expression="2 * metric('nobody')")
    )
    assert not result.success and "metric 'broken'" in result.message
    assert await _metrics(model) == {}


async def test_a_change_that_does_not_compile_leaves_the_metric_as_it_was(model):
    await _hold(model, booked="SUM(bookings.seats)")
    result = await schema_mutation.Mutation().update_metric(
        _info(), MetricInput(name="booked", expression="SUM(bookings.missing)")
    )
    _refused(result, "booked")
    assert await _metrics(model) == {"booked": "SUM(bookings.seats)"}


@pytest.mark.parametrize(
    "expression",
    ["SUM(orders.qty)", "SUM(bookings.seats)", "SUM(bookings.seats) - SUM(refunds.amount)"],
)
async def test_a_metric_that_compiles_is_stored(model, expression):
    result = await schema_mutation.Mutation().create_metric(
        _info(), MetricInput(name="booked", expression=expression)
    )
    assert result.success, result.message
    assert await _metrics(model) == {"booked": expression}


async def test_a_metric_over_a_withdrawn_table_is_stored(model):
    """It is answered again when its table is put back (REQ-1921), as the build keeps it."""
    async with model.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == "refunds")
            .values(withdrawn=True)
        )
    result = await schema_mutation.Mutation().create_metric(
        _info(), MetricInput(name="net", expression="SUM(bookings.seats - refunds.amount)")
    )
    assert result.success, result.message


async def test_a_change_a_view_composed_of_the_metric_cannot_follow_stores_nothing(model):
    from provisa.api.admin import schema_mutation_ops

    made = await schema_mutation_ops.register_table(_info(), _table("fees", _column("id")))
    assert made.success, made.message
    await _hold(model, booked="SUM(bookings.seats)")
    async with model.acquire() as conn:
        await conn.execute_core(
            insert(registered_tables).values(
                source_id="pg",
                domain_id="sales",
                schema_name="views",
                table_name="booked_by_id",
                view_sql="SELECT 1 AS id",
                view_metrics={"metrics": ["booked"], "dimensions": ["orders.id"]},
            )
        )
    # It compiles, but no relationship reaches the view's dimension from it.
    result = await schema_mutation.Mutation().update_metric(
        _info(), MetricInput(name="booked", expression="SUM(fees.id)")
    )
    assert not result.success and "orders.id" in result.message, result.message
    assert await _metrics(model) == {"booked": "SUM(bookings.seats)"}


async def test_another_metric_that_does_not_compile_does_not_hold_up_a_good_one(model):
    await _hold(model, broken="SUM(orders.missing)")
    result = await schema_mutation.Mutation().create_metric(
        _info(), MetricInput(name="booked", expression="SUM(orders.qty)")
    )
    assert result.success, result.message


def _mcp(db) -> Any:
    from tests.role_state import RoleState

    return RoleState(
        contexts={"support": object()},
        roles={"support": {"id": "support", "domain_access": ["*"], "capabilities": []}},
        model_db=db,
        config=SimpleNamespace(mail=SimpleNamespace(provider="")),
    )


def _request() -> Any:
    return SimpleNamespace(state=SimpleNamespace(active_org_id="default", identity=None))


async def test_mcp_refuses_a_metric_that_does_not_compile(model, monkeypatch):
    from provisa.api.mcp import tools

    await _hold(model, booked="SUM(bookings.seats)")
    for name in ("booked", "fresh"):
        with pytest.raises(MetricNotCompiled, match=f"metric '{name}'"):
            await tools.upsert_metric(
                _mcp(model), "support", _request(), name, "SUM(bookings.missing)"
            )
    assert await _metrics(model) == {"booked": "SUM(bookings.seats)"}


async def test_a_metric_another_is_composed_of_is_not_deleted(model):
    from provisa.api.mcp import tools

    await _hold(model, booked="SUM(bookings.seats)", twice="2 * metric('booked')")
    held = await _metrics(model)
    _refused(await schema_mutation.Mutation().delete_metric(_info(), "booked"), "twice")
    with pytest.raises(MetricNotCompiled, match="metric 'twice'"):
        await tools.delete_metric(_mcp(model), "support", _request(), "booked")
    assert await _metrics(model) == held


async def test_a_retired_metric_that_no_longer_compiles_is_not_restored(model):
    await _hold(model, old="SUM(orders.missing)")
    async with model.acquire() as conn:
        assert await metric_repo.delete(conn, "old")
    _refused(await schema_mutation.Mutation().restore_model_object(_info(), "metric", "old"), "old")
    assert await _metrics(model) == {}


# --- the model a metric uses ---------------------------------------------------------------------


async def _columns(db) -> dict[str, str | None]:
    c = table_columns
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(c.c.column_name, c.c.alias).where(
                c.c.table_id == await _id(conn, "orders"), c.c.retired.is_(False)
            )
        )
        return {r.column_name: r.alias for r in rows.fetchall()}


@pytest.mark.parametrize(
    "changed",
    [
        _table("orders", _column("id"), _column("qty", alias="seats"), alias="journeys"),
        _table("orders", _column("id"), _column("qty", alias="places"), alias="bookings"),
    ],
    ids=["table", "column"],
)
async def test_a_rename_that_breaks_a_metric_is_refused(model, changed):
    await _hold(model, booked="SUM(bookings.seats)")
    result = await schema_mutation.Mutation().update_table(_info(), await as_read(model, changed))
    _refused(result, "booked")
    async with model.acquire() as conn:
        row = await conn.execute_core(
            select(registered_tables.c.alias).where(registered_tables.c.table_name == "orders")
        )
        assert row.scalar_one() == "bookings"
    assert await _columns(model) == {"id": None, "qty": "seats"}


async def test_a_rename_no_metric_notices_is_saved(model):
    await _hold(model, booked="SUM(orders.qty)")
    changed = _table("orders", _column("id"), _column("qty", alias="places"), alias="journeys")
    result = await schema_mutation.Mutation().update_table(_info(), await as_read(model, changed))
    assert result.success, result.message


@pytest.mark.parametrize("expression", ["SUM(orders.qty)", "SUM(bookings.seats)"])
async def test_dropping_a_metrics_column_is_refused_as_a_views_is(model, expression):
    """By the dependency gate, before anything is written, whichever names the metric uses."""
    await _hold(model, booked=expression)
    changed = _table("orders", _column("id"), alias="bookings")
    result = await schema_mutation.Mutation().update_table(_info(), await as_read(model, changed))
    assert not result.success and "booked" in result.message, result.message
    assert result.code != NOT_COMPILED
    assert await _columns(model) == {"id": None, "qty": "seats"}


@pytest.mark.parametrize("expression", ["COUNT(orders.id)", "SUM(bookings.seats)"])
async def test_deleting_a_metrics_table_is_refused_as_a_views_is(model, expression):
    await _hold(model, booked=expression)
    async with model.acquire() as conn:
        table = await _id(conn, "orders")
    result = await schema_mutation.Mutation().delete_table(_info(), table)
    assert (result.success, result.code) == (False, "schema.table_has_dependents")
    assert "booked" in result.message


async def test_a_relationship_a_metric_joins_over_is_not_deleted(model):
    await _hold(model, net="SUM(bookings.seats) / SUM(refunds.amount - bookings.seats)")
    async with model.acquire() as conn:
        # The one relationship its two tables are joined over.
        from provisa.api.admin._metric_compile import stored_uncompiled

        assert await stored_uncompiled(conn) == {}
    _refused(await schema_mutation.Mutation().delete_relationship(_info(), "refund_order"), "net")
    async with model.acquire() as conn:
        held = await conn.execute_core(
            select(relationships.c.id).where(relationships.c.retired.is_(False))
        )
        assert [r.id for r in held.fetchall()] == ["refund_order"]


async def test_a_relationship_change_that_breaks_a_metric_is_refused(model):
    """Moved to another table, it no longer joins the two the metric reads."""
    from provisa.api.admin import schema_mutation_ops

    made = await schema_mutation_ops.register_table(_info(), _table("fees", _column("id")))
    assert made.success, made.message
    await _hold(model, net="SUM(refunds.amount - bookings.seats)")
    result = await schema_mutation._save_relationship_as_caller(
        _info(),
        RelationshipInput(
            id="refund_order",
            source_table_id="refunds",
            target_table_id="fees",
            source_column="order_id",
            target_column="id",
            cardinality="many-to-one",
        ),
        creating=False,
    )
    _refused(result, "net")


# --- a configuration, an environment -------------------------------------------------------------


async def test_a_configuration_carrying_a_metric_that_does_not_compile_stores_nothing(state):  # noqa: F811
    from provisa.core.config_loader import apply_config, parse_config_dict

    raw = _config("revenue")
    raw["metrics"].append(_metric("broken", "SUM(orders.missing)"))
    async with state.model_db.acquire() as conn:
        with pytest.raises(MetricNotCompiled, match="metric 'broken'"):
            await apply_config(parse_config_dict(raw), conn)
        assert (await conn.execute_core(select(registered_tables.c.id))).fetchall() == []
    assert await _metrics(state.model_db) == {}


#: Over an entity's hub, joined to a table over the relationship its grounding generates, and over
#: a Class table.
OVER_ENTITIES = {
    "parties": "COUNT(party.hub_key)",
    "per_party": "SUM(customers.id) / COUNT(DISTINCT party.hub_key)",
    "accounts_held": "COUNT(account.account)",
}


async def _bring_entities(db, **metrics_: str) -> None:
    """Apply a configuration that declares an entity and metrics over it at once."""
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import sources
    from tests.unit.test_entities_in_config import ENTITY, _raw

    raw = _raw(copy.deepcopy(ENTITY))
    raw["metrics"] = [
        {"name": n, "expression": e, "visible_to": ["r"]} for n, e in metrics_.items()
    ]
    async with db.acquire() as conn:
        await conn.upsert(  # the boot seeds it (startup_seed)
            sources,
            {"id": DERIVED_SOURCE_ID, "type": "duckdb"},
            index_elements=["id"],
            update_columns=["type"],
        )
        await apply_config(parse_config_dict(raw), conn)


async def test_a_configuration_brings_an_entity_and_metrics_over_it_together(state):  # noqa: F811
    """The next build registers the entity's views, and only then compiles the metrics."""
    from provisa.entities.views import registered

    await _bring_entities(state.model_db, **OVER_ENTITIES)
    assert await _metrics(state.model_db) == OVER_ENTITIES
    async with state.model_db.acquire() as conn:
        assert await registered(conn) == {}  # the check stored none of them


async def test_a_metric_naming_no_column_of_an_entitys_view_is_refused(state):  # noqa: F811
    with pytest.raises(MetricNotCompiled, match="metric 'lost'"):
        await _bring_entities(state.model_db, lost="COUNT(party.nothing)")


async def test_an_environment_load_brings_an_entity_and_metrics_over_it(envs):  # noqa: F811
    from provisa.core import env_merge

    prod, dev = envs
    await _bring_entities(prod, **OVER_ENTITIES)
    await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
    assert await _metrics(dev) == OVER_ENTITIES


async def test_the_dry_run_refuses_a_metric_that_does_not_compile(state):  # noqa: F811
    from provisa.api.apply_dry_run import check_model_build
    from tests.unit.test_metrics_compile_every_build import _build

    await _build(state, "revenue", "net", "booked")
    async with state.model_db.acquire() as conn:
        await check_model_build(conn, None)
        await metric_repo.upsert(
            conn, Metric(name="broken", expression="SUM(bookings.missing)", visible_to=["reader"])
        )
        with pytest.raises(MetricNotCompiled, match="metric 'broken'"):
            await check_model_build(conn, None)


async def _stock(db, *held: Metric) -> None:
    """A table ``orders(id, amount)`` in ``db``, with ``held``."""
    from provisa.core.schema_org import domains

    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales"))
        await conn.execute_core(
            insert(registered_tables).values(
                source_id="crm", domain_id="sales", schema_name="public", table_name="orders"
            )
        )
        table = await _id(conn, "orders")
        for name in ("id", "amount"):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=table, column_name=name, data_type="integer", visible_to=[]
                )
            )
        for metric in held:
            await metric_repo.upsert(conn, metric)


@pytest.mark.parametrize("good", [True, False], ids=["compiles", "does-not"])
async def test_an_environment_load_refuses_a_metric_that_does_not_compile(envs, good):  # noqa: F811
    from provisa.core import env_merge
    from provisa.core.env_deploy import DeployError

    prod, dev = envs
    column = "amount" if good else "missing"
    await _stock(prod, Metric(name="revenue", expression=f"SUM(orders.{column})", visible_to=[]))
    if good:
        await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
        assert await _metrics(dev) == {"revenue": "SUM(orders.amount)"}
        return
    with pytest.raises(DeployError, match="metric 'revenue'"):
        await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
    assert await _metrics(dev) == {}
    async with dev.acquire() as conn:
        assert (await conn.execute_core(select(registered_tables.c.id))).fetchall() == []


# --- the GraphQL metrics block -------------------------------------------------------------------


def _given(expression: str, **renamed: Any) -> Any:
    """A model of the table ``echo`` with one metric, ``found``."""
    from tests.unit.test_metric_class_table_same_name import _input

    given = _input()
    given.tables[0].update(renamed)
    given.metrics = [{**given.metrics[0], "name": "found", "expression": expression}]
    return given


def _block(given: Any) -> dict[int, str]:
    """The metric as compiled for each table that carries it."""
    from provisa.compiler.context import build_context

    return {table: sql.sql() for (table, _name), sql in build_context(given).metric_exprs.items()}


def test_the_graphql_block_finds_a_metric_naming_its_table_by_alias():
    from provisa.compiler.schema_gen import generate_schema

    given = _given("SUM(reply.score)", alias="reply")
    assert _block(given) == {1: 'SUM("score")'}
    assert _block(_given("SUM(echo.score)", alias="reply")) == {1: 'SUM("score")'}
    fields = {
        name
        for kind in generate_schema(given).type_map.values()
        for name in getattr(kind, "fields", {})
    }
    assert "found" in fields


def test_the_graphql_block_finds_a_metric_naming_a_column_by_alias():
    given = _given("SUM(echo.points)")
    given.tables[0]["columns"][2]["alias"] = "points"
    # Written by the name the column is published under, as every column of a compiled read is.
    assert _block(given) == {1: 'SUM("points")'}
    given.metrics[0]["expression"] = "SUM(echo.score)"
    assert _block(given) == {1: 'SUM("points")'}


def test_a_table_called_by_a_name_goes_before_one_whose_physical_name_it_is():
    """``echo`` served as ``reply``, and another table served as ``echo``: ``echo.score`` is the
    column of the table served by that name, as SQL reads it."""
    given = _given("SUM(echo.score)", alias="reply")
    other = copy.deepcopy(given.tables[0])
    other.update(id=2, table_name="shouts", alias="echo")
    given.tables.append(other)
    given.column_types[2] = given.column_types[1]
    assert _block(given) == {2: 'SUM("score")'}
