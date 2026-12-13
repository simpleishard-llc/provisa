# Copyright (c) 2026 Kenneth Stott
# Canary: 722c73f8-23a8-44df-b456-d713b93eaddb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: a refresh that fails records the entity's scan status as failed with this refresh's
error -- never an earlier one's -- and is raised by the entity's name
(:class:`provisa.entities.runner.EntityRefreshFailed`), which the refresh endpoint answers by
code, not as a 500."""

# Requirements: REQ-2281

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from provisa.core.request_context import current_org
from provisa.entities.runner import EntityRefreshFailed, ScanStatus


@contextlib.asynccontextmanager
async def _acquire():
    yield object()


@pytest.fixture
def tables(monkeypatch):
    """refresh_entities over one entity, ``party``, whose plan, signals and build the test sets."""
    from provisa.api import _entity_tables, app
    from provisa.entities import plans, runner

    token = current_org.set("acme")
    plan = SimpleNamespace(
        entity=SimpleNamespace(name="party"),
        grounded=[SimpleNamespace(domain_id="d1")],
        signalled=[SimpleNamespace(domain_id="d1")],
        checks=(),
        broader=(),
    )

    async def load_plans(_conn, _ref):
        return [plan]

    async def signal(_state, _domain_id, _tagged):
        return "v1"

    monkeypatch.setattr(
        app,
        "state",
        SimpleNamespace(model_db=SimpleNamespace(acquire=_acquire), federation_engine=object()),
        raising=False,
    )
    monkeypatch.setattr(plans, "load_plans", load_plans)
    monkeypatch.setattr(_entity_tables, "entity_store", lambda _s, _r: object())
    monkeypatch.setattr(_entity_tables, "_signal", signal)
    book = _entity_tables.scan_book()
    # An earlier refresh failed with another error.
    book.statuses["party"] = ScanStatus(
        "failed", "2026-12-07 09:00:00", (), "an earlier failure", "2026-12-06 09:00:00"
    )
    yield SimpleNamespace(tables=_entity_tables, plans=plans, runner=runner, book=book)
    _entity_tables._BOOKS.pop(_entity_tables._bound(), None)
    current_org.reset(token)


async def test_a_failure_before_the_build_records_this_refresh_not_an_earlier_one(
    tables, monkeypatch
):
    async def signal(*_a, **_k):
        raise RuntimeError("the source is unreachable")

    monkeypatch.setattr(tables.tables, "_signal", signal)
    with pytest.raises(EntityRefreshFailed) as failed:
        await tables.tables.refresh_entities({"party"}, edges=False)
    assert failed.value.entity_name == "party"
    status = tables.book.status("party")
    assert (status.state, status.error) == ("failed", "the source is unreachable")
    assert status.refreshed_at != "2026-12-07 09:00:00"
    assert status.built_at == "2026-12-06 09:00:00"


async def test_a_build_failure_is_raised_by_the_entitys_name(tables, monkeypatch):
    async def refresh_plan(plan, _store, *, book, now, signals):
        del signals
        book.statuses[plan.entity.name] = ScanStatus("failed", now, (), "no such table", None)
        raise RuntimeError("no such table")

    monkeypatch.setattr(tables.runner, "refresh_plan", refresh_plan)
    with pytest.raises(EntityRefreshFailed) as failed:
        await tables.tables.refresh_entities({"party"}, edges=False)
    assert (failed.value.entity_name, failed.value.error) == ("party", "no such table")
    assert tables.book.status("party").error == "no such table"


async def test_a_plan_that_cannot_be_loaded_records_the_named_entity_as_failed(tables, monkeypatch):
    async def load_plans(_conn, _ref):
        raise RuntimeError("the model cannot be read")

    monkeypatch.setattr(tables.plans, "load_plans", load_plans)
    with pytest.raises(EntityRefreshFailed):
        await tables.tables.refresh_entities({"party"}, edges=False)
    status = tables.book.status("party")
    assert (status.state, status.error) == ("failed", "the model cannot be read")
