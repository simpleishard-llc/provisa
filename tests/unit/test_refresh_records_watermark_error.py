# Copyright (c) 2026 Kenneth Stott
# Canary: 1aecf8dc-47bb-4e2f-a711-50a134150caa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A watermark that cannot be read fails the refresh as any refresh failure does.

``gather_input_signals`` raises ``WatermarkReadError`` when an input's declared watermark column
cannot be read (REQ-260, REQ-862). Its callers read the signals before a refresh is claimed or
anything is built, so the failure is recorded where every refresh failure is -- the view's status
and error, the entity's (or the entity graph's) scan status the UI shows as FAILED with its
message -- and nothing is built. No retry and no stand-in signal."""

# Requirements: REQ-543, REQ-862, REQ-2281

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from provisa.core.request_context import current_org
from provisa.mv import input_signals
from provisa.entities.runner import EntityRefreshFailed
from provisa.mv.input_signals import WatermarkReadError
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from tests.helpers import RendersTrees, build_through_a_stand_in_pipeline, hold_registered_tables

_UNREAD = "watermark src/public.events.updated_at could not be read: relation gone"


async def _unreadable(*_a, **_k):
    raise WatermarkReadError(_UNREAD)


class _Engine(RendersTrees):
    """Records every statement; a refresh that fails on its watermark sends none."""

    name = "test-engine"
    dialect = "duckdb"

    def __init__(self) -> None:
        self.sqls: list[str] = []

    def engine_physical(self, tree):
        return tree

    async def execute_engine(self, statement, *a, **k):
        sql = self.ran(statement)
        self.sqls.append(sql)
        raise AssertionError(f"nothing is built: {sql}")

    def supports(self, cap) -> bool:
        return False


async def test_a_view_whose_watermark_cannot_be_read_is_marked_failed_and_not_built(monkeypatch):
    from provisa.mv.refresh import refresh_failure, refresh_mv

    build_through_a_stand_in_pipeline(monkeypatch)
    hold_registered_tables(monkeypatch, "orders")
    monkeypatch.setattr(input_signals, "gather_input_signals", _unreadable)
    mv = MVDefinition(
        id="mv-x",
        source_tables=["orders"],
        target_catalog="postgresql",
        target_schema="mv_cache",
        sql="SELECT id, qty FROM orders",
        refresh_interval=300,
    )
    registry = MVRegistry()
    registry.register(mv)
    refreshing: list[str] = []
    monkeypatch.setattr(registry, "mark_refreshing", refreshing.append)
    engine = _Engine()

    await refresh_mv(engine, mv, registry)

    assert mv.status is MVStatus.STALE
    assert refresh_failure(mv) == _UNREAD
    assert refreshing == []  # never claimed as refreshing
    assert engine.sqls == []


class _Conn:
    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


@contextlib.asynccontextmanager
async def _acquire():
    yield _Conn()


class _Store:
    """An entity store holding nothing yet: each view is created empty and never stands."""

    async def prepare(self) -> None:
        return None

    async def run(self, _statement) -> None:
        return None

    async def exists(self, _table) -> bool:
        return False

    def node(self, table):
        from sqlglot import exp

        return exp.to_table(f"views.{table.table_name}")


def _registered(*views) -> MVRegistry:
    """The views' builds, registered as a schema build registers each entity view's."""
    registry = MVRegistry()
    for view in views:
        registry.register(
            MVDefinition(
                id=view.mv_id,
                source_tables=[],
                target_catalog="store",
                target_schema="views",
                target_table=f"store_{view.table_name}",
                sql="SELECT 1",
                entity_view=(view.kind, view.key),
            )
        )
    return registry


@pytest.fixture
def entity_refresh(monkeypatch):
    """refresh_entities over one entity, ``party``, fed by domains d1 and d2, and the graph's edges
    in domain e1, each a registered materialized view refreshed by the view machinery (REQ-2281,
    amended 2026-12-01), whose refresh records a build's failure as the view's error. d2's and
    e1's watermark reads fail; the builders record whether they ran."""
    from provisa.api import _entity_tables, app
    from provisa.entities import plans, runner, served, views

    token = current_org.set("acme")
    built: list[str] = []
    # REQ-2281 (amended 2026-12-08): the tables whose change refreshes the entity, its sources'
    # and its alias lists' (``EntityPlan.signalled``).
    plan = SimpleNamespace(
        entity=SimpleNamespace(name="party"),
        signalled=[
            SimpleNamespace(domain_id="d1", source_id="crm-db", table_id=7),
            SimpleNamespace(domain_id="d2", source_id="crm-db", table_id=8),
        ],
        checks=(),
        broader=(),
        domains=set(),
    )
    # The graph's own plan, so the tables whose change refreshes it are the ones it names
    # (``EdgePlan.signalled``: the declared ones and, REQ-2281 rule 13, the documents').
    edge_plan = plans.EdgePlan(
        declared=[SimpleNamespace(domain_id="e1", source_id="crm-db", table_id=9)],
        types=[],
        entities={},
        feeding={},
        exclusions=[],
        hub_exclusions=[],
    )

    async def load_plans(_conn, _ref):
        return [plan]

    async def load_edge_plan(_conn, _ref):
        return edge_plan

    async def refresh_plan(*_a, **_k):
        built.append("party")

    async def refresh_edges(*_a, **_k):
        built.append("edges")

    async def signal(_state, domain_id, _tagged):
        if domain_id in ("d2", "e1"):
            raise WatermarkReadError(_UNREAD)
        return "v1"

    async def unchanged(_conn) -> bool:
        return False

    async def current(**_kwargs) -> bool:
        # The worker already holds the model as stored: nothing to load.
        return False

    async def refresh_mv(state, mv) -> None:
        # As mv.refresh.refresh_mv runs an entity view's build: its failure is the view's error.
        try:
            await views.build(state, *mv.entity_view)
        except Exception as exc:
            state.mv_registry.mark_refresh_failed(mv.id, str(exc))

    # The org's app state, as far as an entity refresh reads it before its builders run.
    monkeypatch.setattr(
        app,
        "state",
        SimpleNamespace(
            model_db=SimpleNamespace(acquire=_acquire),
            tenant_db=None,
            federation_engine=object(),
            mv_registry=_registered(served.hub_table("party"), served.edge_table("e1")),
        ),
        raising=False,
    )
    monkeypatch.setattr(app, "_rebuild_schemas", current)
    monkeypatch.setattr(plans, "load_plans", load_plans)
    monkeypatch.setattr(plans, "load_edge_plan", load_edge_plan)
    monkeypatch.setattr(runner, "refresh_plan", refresh_plan)
    monkeypatch.setattr(runner, "refresh_edges", refresh_edges)
    monkeypatch.setattr(views, "sync", unchanged)
    monkeypatch.setattr(views, "_refresh", refresh_mv)
    monkeypatch.setattr(views, "entity_store", lambda _s, _r: _Store())
    monkeypatch.setattr(_entity_tables, "_signal", signal)
    yield _entity_tables, built
    _entity_tables._BOOKS.pop(_entity_tables.bound(), None)
    current_org.reset(token)


async def test_an_entity_whose_watermark_cannot_be_read_is_marked_failed_and_not_built(
    entity_refresh,
):
    tables, built = entity_refresh

    with pytest.raises(EntityRefreshFailed) as failed:
        await tables.refresh_entities({"party"}, edges=False)
    assert isinstance(failed.value.__cause__, WatermarkReadError)
    assert failed.value.entity_name == "party"

    status = tables.scan_book().status("party")
    assert (status.state, status.error) == ("failed", _UNREAD)
    assert built == []  # no domain of it built, the one whose signal read included


async def test_the_entity_graph_whose_watermark_cannot_be_read_is_marked_failed_and_not_built(
    entity_refresh,
):
    tables, built = entity_refresh

    with pytest.raises(WatermarkReadError):
        await tables.refresh_entities(set(), edges=True)

    edges = tables.scan_book().edges
    assert (edges.state, edges.error) == ("failed", _UNREAD)
    assert built == []
