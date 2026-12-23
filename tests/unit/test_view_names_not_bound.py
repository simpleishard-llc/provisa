# Copyright (c) 2026 Kenneth Stott
# Canary: 9d776056-e1df-472f-b308-5a4aeb9ad774
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
# ruff: noqa: F811 -- a fixture imported here is redefined by each test that takes it
"""One saved view whose names cannot be bound stops no other: it is reported and refused by its
name, and every other view is lowered, built and read. Through the real model build and the one
read pipeline, over rows in DuckDB."""

# Requirements: REQ-2204, REQ-2131, REQ-135

from __future__ import annotations

import logging

import pytest

from provisa.api import app_rebuild
from provisa.compiler.name_binding import NameNotBound
from provisa.mv.models import MVStatus
from tests.unit.test_redefined_view_refused import _model_built, _store_alone
from tests.unit.test_stored_view_readers import (  # noqa: F401 -- the fixture
    STORED,
    _Model,
    model as readers,
)
from tests.unit.test_view_builds_by_definition import (  # noqa: F401 -- the fixtures
    ALL,
    EVERY_ROW,
    TRANSFORM,
    model,
    org,
    rebuilt,
)

pytestmark = pytest.mark.unit

ALL_PEOPLE = "SELECT id, name AS customer_name FROM sales.people"
#: One name for two relations of a FROM, which PostgreSQL refuses too.
UNBOUND = (
    "SELECT p.id, p.name AS customer_name FROM sales.people p JOIN sales.people p ON p.id = p.id"
)
#: The model build's own lowering, which the ``rebuilt`` fixture stands in for.
LOWERING = {
    name: getattr(app_rebuild, name)
    for name in ("compile_view_sql_to_physical", "lower_mv_to_physical")
}
LIVE = [(7, "Ada"), (8, "Bo")]


@pytest.fixture(params=["plain", "stored", "bitemporal"])
def beside(request, readers, monkeypatch) -> _Model:  # noqa: F811
    """A model of a good view, ``sales.customer``, beside ``sales.top``, whose names cannot be
    bound: read through its SQL, from its stored rows, or bitemporal."""
    state = readers.state
    if request.param == "plain":
        state.view_sql_map = {**state.view_sql_map, "sales.top": UNBOUND}
    else:
        _store_alone(readers, monkeypatch, "sales.top", UNBOUND, request.param)
    state.view_sql_map = {**state.view_sql_map, "sales.customer": ALL_PEOPLE}
    return readers


async def test_every_other_view_is_read(beside) -> None:
    _model_built(beside)
    assert await beside.sql("analyst", "SELECT id, customer_name FROM sales.customer") == LIVE


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id, customer_name FROM sales.top",
        "SELECT c.id FROM sales.customer c JOIN sales.top t ON t.id = c.id",
    ],
)
async def test_the_view_is_refused_by_its_name(beside, sql) -> None:
    _model_built(beside)
    with pytest.raises(NameNotBound, match=r"\[V006\] view 'sales.top' cannot be read"):
        await beside.sql("analyst", sql)


async def test_the_model_build_reports_the_view_by_its_name(beside, caplog) -> None:
    state = beside.state
    with caplog.at_level(logging.ERROR):
        app_rebuild.compile_registry_mvs_to_physical(state.mv_registry, state.view_context)
        _model_built(beside)
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert said and all("sales.top" in line and "sales.customer" not in line for line in said)


async def test_a_view_over_it_is_refused_by_the_name_of_the_one_below(readers) -> None:  # noqa: F811
    state = readers.state
    state.view_sql_map = {
        **state.view_sql_map,
        "sales.customer": UNBOUND,
        "sales.top": "SELECT id, customer_name FROM sales.customer",
    }
    _model_built(readers)
    with pytest.raises(NameNotBound, match="view 'sales.customer'"):
        await readers.sql("analyst", "SELECT id FROM sales.top")


async def test_corrected_it_is_read(beside, monkeypatch) -> None:
    state = beside.state
    _model_built(beside)
    for mv in state.mv_registry.all():
        mv.semantic_sql = ALL_PEOPLE
    if not state.mv_registry.all():
        state.view_sql_map = {**state.view_sql_map, "sales.top": ALL_PEOPLE}
    _model_built(beside)
    for mv in state.mv_registry.all():
        state.mv_registry.mark_refreshed(mv.id, 2, mv.definition)
    rows = await beside.sql("analyst", "SELECT id, customer_name FROM sales.top")
    assert rows == (STORED if state.mv_registry.all() else LIVE)


@pytest.mark.parametrize("definition", [ALL, TRANSFORM], ids=["plain", "transform"])
async def test_every_other_views_build_is_registered_and_run(
    org, monkeypatch, caplog, definition
) -> None:  # noqa: F811
    for name, lowering in LOWERING.items():
        monkeypatch.setattr(app_rebuild, name, lowering)
    await org.save("sales.aside", "SELECT b.id FROM base b JOIN base b ON b.id = b.id")
    await org.save("sales.customer", definition)
    await org.build()
    with caplog.at_level(logging.ERROR):
        await org.build()  # each view registered already is lowered as it is registered again
    assert (await org.refresh("sales.customer")).status == MVStatus.FRESH
    assert [r[0] for r in org.rows("sales.customer")] == [r[0] for r in EVERY_ROW]
    assert org.mv("sales.aside").status != MVStatus.FRESH
    assert any("aside" in r.getMessage() for r in caplog.records)


async def test_the_other_stored_views_are_built_again_for_a_changed_rule(
    readers, monkeypatch
) -> None:
    from provisa.mv import transform_view_rules

    async def built_with_another(_mv, _state):
        return frozenset({"another"})

    _store_alone(readers, monkeypatch, "sales.customer", UNBOUND, "stored")
    _store_alone(readers, monkeypatch, "sales.top", ALL_PEOPLE, "stored")
    monkeypatch.setattr(readers.state, "stored_view_reads", {"sales.customer", "sales.top"})
    monkeypatch.setattr(transform_view_rules, "stored_rule_inputs", built_with_another)
    _model_built(readers)
    found = await transform_view_rules.views_to_rebuild(readers.state)
    assert [mv.view for mv in found] == ["sales.top"]


async def test_the_orgs_events_are_wired_with_every_other_view(readers, monkeypatch) -> None:
    from provisa.events.nodes import lineage_graph, view_node

    state = readers.state
    bad = _store_alone(readers, monkeypatch, "sales.top", UNBOUND, "stored")
    good = _store_alone(readers, monkeypatch, "sales.customer", ALL_PEOPLE, "stored")
    app_rebuild.compile_registry_mvs_to_physical(state.mv_registry, state.view_context)
    _model_built(readers)
    graph = lineage_graph([bad, good], state)
    assert graph[view_node(good)] == graph[view_node(bad)] == {"pg/public.people"}
