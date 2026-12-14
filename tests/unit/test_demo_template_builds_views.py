# Copyright (c) 2026 Kenneth Stott
# Canary: 74800ae1-c24c-45cf-88e4-849ea2fa217f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo template is ready with every view its sandboxes are handed built (REQ-2006), and a view
another region keeps is listed with the build that region records (REQ-1921).

Sixteen demos opened with views listed as never built for as long as a visitor stayed within the
refresh interval (demo-bundles run 49241011688): a template's replicas are copied from its bundle's
seed, so no table its views read ever changed, and nothing built them."""

# Requirements: REQ-2006, REQ-1921

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from provisa.mv.coordination import record_build
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry

pytestmark = pytest.mark.unit

_ORG = "sbxtplshop"


def _mv(name: str, region: str | None = None) -> MVDefinition:
    return MVDefinition(
        id=f"view-views.{name}",
        source_tables=[],
        target_catalog="mat_store",
        target_schema="mvs",
        target_table=f"mv_views__{name}",
        sql="SELECT 1 AS x",
        view_schema="views",
        view_table=name,
        status=MVStatus.STALE,
        region=region,
    )


@pytest.fixture
def template(control_plane, monkeypatch):
    """A template's runtime: ``gold`` reads ``silver``, and neither is built."""
    from provisa.api import app, demo_replicas
    from provisa.events import nodes
    from provisa.mv import refresh
    from provisa.reference_library import domain_tables

    gold, silver = _mv("gold"), _mv("silver")
    registry = MVRegistry()
    registry.register(gold)
    registry.register(silver)
    db = control_plane.org()
    state = SimpleNamespace(
        mv_registry=registry,
        federation_engine=object(),
        model_db=db,
        tenant_db=db,
        owned_view_reads=set(),
    )
    ran: list[str] = []
    failing: dict[str, str] = {}

    async def _refresh(_engine, mv, reg, *, store, ledger):
        ran.append(mv.id)
        if mv.id in failing:
            reg.mark_refresh_failed(mv.id, failing[mv.id])
            return
        await record_build(ledger, mv.id, row_count=1)

    async def _no_library(_state):
        return []

    monkeypatch.setattr(app, "state", state)
    monkeypatch.setattr(refresh, "refresh_mv", _refresh)
    monkeypatch.setattr(domain_tables, "first_builds", _no_library)
    monkeypatch.setattr(
        demo_replicas,
        "built_view_tables",
        lambda _config: {mv.id: mv.target_table for mv in (gold, silver)},
    )
    monkeypatch.setattr(
        nodes,
        "lineage_graph",
        lambda _views, _state, _refuse: {
            nodes.view_node(gold): {nodes.view_node(silver)},
            nodes.view_node(silver): {"pg/public.bronze"},
        },
    )
    return SimpleNamespace(ran=ran, failing=failing)


async def test_each_view_is_built_after_the_views_it_reads(template):
    from provisa.api.demo_template_views import build_views

    assert await build_views(_ORG, object()) == []
    assert template.ran == ["view-views.silver", "view-views.gold"]


async def test_a_view_that_cannot_be_built_is_named_with_why(template):
    from provisa.api.demo_template_views import build_views

    template.failing["view-views.gold"] = "no column total"
    assert await build_views(_ORG, object()) == ["view-views.gold: no column total"]


class _Unreachable:
    def acquire(self):
        raise OperationalError("SELECT", {}, OSError("connection refused"))


async def test_a_view_another_region_keeps_is_listed_with_that_regions_build(control_plane):
    """The retail demo's three EU views were listed as never built on the US node its visitors
    use, though the EU had built each one and every read of it answered."""
    from provisa.federation.query_residency import home_view_builds

    eu = control_plane.org()
    await record_build(eu, "view-views.audience", row_count=20)
    state = SimpleNamespace(
        foreign_regions={
            "eu": SimpleNamespace(state_db=eu),
            "apac": SimpleNamespace(state_db=_Unreachable()),
        }
    )
    here, built, unbuilt, away = (
        _mv("orders"),
        _mv("audience", "eu"),
        _mv("review", "eu"),
        _mv("stock", "apac"),
    )
    builds = await home_view_builds(state, [here, built, unbuilt, away])

    assert sorted(builds) == sorted([built.id, unbuilt.id, away.id])
    assert (builds[built.id]["status"], builds[built.id]["row_count"]) == ("fresh", 20)
    assert builds[built.id]["last_refresh_at"] is not None
    assert builds[unbuilt.id]["status"] == "stale" and builds[unbuilt.id]["last_error"] is None
    assert "'apac'" in builds[away.id]["last_error"]
    assert "cannot be reached" in builds[away.id]["last_error"]
