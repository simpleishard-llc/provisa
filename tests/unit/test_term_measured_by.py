# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3b6e2a-41c7-4f58-b0a3-6e8f1c2d7a94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2243 (amended 2026-12-19, MEASURED BY): a term's answer lists, under its calculation
method, each metric that names the term, as its reader may read metrics.

The model: the term ``adoption rate`` and three metrics: ``adoption_rate`` (granted to finance)
and ``weekly_adoption`` (granted to sales) name it; ``order_count`` names no term."""

# Requirements: REQ-2243

from __future__ import annotations

import types
from typing import Any, cast

import pytest

from provisa.api.admin import glossary_router
from provisa.api.admin.read_rights import DependentsReader
from provisa.core.models import Metric
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import metric as metric_repo

pytestmark = pytest.mark.asyncio

_REQUEST = cast(Any, types.SimpleNamespace(state=types.SimpleNamespace()))


async def _model(control_plane, monkeypatch, *, role: str | None) -> int:
    """The term and its metrics; the caller reads the metrics granted to ``role`` (None: all)."""
    db = control_plane.org()
    async with db.acquire() as conn:
        term_id = await glossary_repo.create_abstract_term(
            conn, "adoption rate", definition="Share of accounts that use it.", domains=set()
        )
        await glossary_repo.create_abstract_term(
            conn, "orders", definition="Orders.", domains=set()
        )
        for metric in (
            Metric(
                name="adoption_rate",
                expression="AVG(accounts.active)",
                description="Active share of accounts",
                visible_to=["finance"],
                term="adoption rate",
            ),
            Metric(
                name="weekly_adoption",
                expression="AVG(accounts.weekly_active)",
                visible_to=["sales"],
                term="adoption rate",
            ),
            Metric(
                name="order_total",
                expression="COUNT(orders.id)",
                visible_to=["finance", "sales"],
                term="orders",
            ),
            Metric(name="order_count", expression="COUNT(orders.id)", visible_to=["finance"]),
        ):
            await metric_repo.upsert(conn, metric)

    async def _pool():
        return db

    reader = DependentsReader(
        column=lambda table_id, column: True,
        metric=lambda row: role is None or role in row["visible_to"],
        term=lambda term_domains: True,
        command=lambda name: True,
        agent=lambda row: True,
    )
    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "require_active_org_id", lambda request: "acme")
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)
    return term_id


async def test_a_term_lists_the_metrics_that_name_it(control_plane, monkeypatch):
    term_id = await _model(control_plane, monkeypatch, role=None)
    term = await glossary_router.get_term(_REQUEST, term_id)
    assert term["measured_by"] == [
        {"name": "adoption_rate", "description": "Active share of accounts"},
        {"name": "weekly_adoption", "description": None},
    ]


async def test_a_term_lists_only_the_metrics_its_reader_may_read(control_plane, monkeypatch):
    term_id = await _model(control_plane, monkeypatch, role="finance")
    term = await glossary_router.get_term(_REQUEST, term_id)
    assert [m["name"] for m in term["measured_by"]] == ["adoption_rate"]


async def test_a_term_no_readable_metric_names_lists_none(control_plane, monkeypatch):
    term_id = await _model(control_plane, monkeypatch, role="marketing")
    term = await glossary_router.get_term(_REQUEST, term_id)
    assert term["measured_by"] == []


async def test_a_retired_metric_no_longer_measures_the_term(control_plane, monkeypatch):
    term_id = await _model(control_plane, monkeypatch, role=None)
    async with control_plane.org().acquire() as conn:
        assert await metric_repo.delete(conn, "weekly_adoption", reason="replaced")
    term = await glossary_router.get_term(_REQUEST, term_id)
    assert [m["name"] for m in term["measured_by"]] == ["adoption_rate"]
