# Copyright (c) 2026 Kenneth Stott
# Canary: b81d05f7-3e62-4a9c-9c14-5ad7e2f60b39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ingest endpoint writes a registered table, so the approval hook is asked for it as for any
write (REQ-203, amended 2026-12-13): before a row is written, with the filter held on every row."""

# Requirements: REQ-203, REQ-335

from __future__ import annotations

import copy
import dataclasses

import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool

from provisa.audit.context import audit_identity_scope
from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalResponse
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401


class _Hook:
    def __init__(self, approved=True, additional_filter=None) -> None:
        self.asked: list = []
        self._answer = (approved, "closed for the night", additional_filter)

    async def evaluate(self, request):
        self.asked.append(request)
        return ApprovalResponse(*self._answer)


@pytest.fixture
def ingest(pipeline):  # noqa: F811
    """``push(hook, body)`` to the table ``events(ext_id, region)`` of the ingest source ``pushed``,
    and ``rows()``, what its backing table holds."""
    from provisa.ingest.router import router

    state = pipeline.state
    events = copy.deepcopy(state.tables[0])
    events.update(id=9, source_id="pushed", table_name="events")
    events["columns"] = [
        {"column_name": c, "data_type": "varchar", "visible_to": ["analyst"]}
        for c in ("ext_id", "region")
    ]
    state.tables.append(events)
    context = state.contexts["analyst"]
    context.tables["events"] = dataclasses.replace(
        context.tables["orders"],
        table_id=9,
        source_id="pushed",
        field_name="events",
        type_name="Events",
        table_name="events",
    )
    engine = sa.create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    with engine.begin() as conn:
        conn.execute(
            sa.text("CREATE TABLE events (ext_id text, region text, _received_at, _updated_at)")
        )
    state.ingest_engines = {"pushed": engine}
    state.ingest_tables = {
        "pushed": {"events": [{"column_name": "ext_id"}, {"column_name": "region"}]}
    }

    app = FastAPI()
    app.include_router(router)

    @app.middleware("http")
    async def _as_alice(request: Request, call_next):
        request.state.role = "analyst"
        with audit_identity_scope("alice@x", "http"):
            return await call_next(request)

    @app.exception_handler(PermissionError)
    async def _refused(_request: Request, exc: PermissionError):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    client = TestClient(app)

    class _Ingest:
        tables = {9: True}

        def push(self, hook, body):
            state.approval_hook = hook
            state.approval_hook_config = ApprovalHookConfig()
            state.table_approval_hooks = self.tables
            state.source_approval_hooks = {}
            return client.post("/data/ingest/pushed/events", json=body)

        def rows(self) -> list[tuple]:
            with engine.connect() as conn:
                return [
                    tuple(r) for r in conn.execute(sa.text("SELECT ext_id, region FROM events"))
                ]

        def take_out_of_service(self) -> None:
            state.tables.remove(events)

    return _Ingest()


_EAST = {"ext_id": "e", "region": "east"}
_WEST = {"ext_id": "w", "region": "west"}


def test_a_denied_push_writes_nothing(ingest):
    hook = _Hook(approved=False)
    answer = ingest.push(hook, [_EAST, _WEST])
    assert answer.status_code == 403 and "closed for the night" in answer.text, answer.text
    assert ingest.rows() == []
    (asked,) = hook.asked
    assert (asked.user, asked.roles, asked.operation) == ("alice@x", ["analyst"], "mutation")
    assert (asked.tables, sorted(asked.columns)) == (["9"], ["ext_id", "region"])


def test_an_approved_push_is_asked_for_once(ingest):
    hook = _Hook()
    assert ingest.push(hook, [_EAST, _WEST]).status_code == 202
    assert ingest.rows() == [("e", "east"), ("w", "west")]
    assert len(hook.asked) == 1


@pytest.mark.parametrize("predicate", ["region = 'east'", "events.region = 'east'"])
def test_a_filter_holds_on_every_row_pushed(ingest, predicate):
    hook = _Hook(additional_filter=predicate)
    for body in ([_EAST, _WEST], _WEST, {"ext_id": "x"}):
        assert ingest.push(hook, body).status_code == 403
        assert ingest.rows() == []
    assert ingest.push(hook, _EAST).status_code == 202
    assert ingest.rows() == [("e", "east")]


@pytest.mark.parametrize("predicate", ["tenant = 1", "orders.region = 'east'", "SELECT 1"])
def test_a_filter_the_table_cannot_hold_refuses(ingest, predicate):
    assert ingest.push(_Hook(additional_filter=predicate), _EAST).status_code == 403
    assert ingest.rows() == []


def test_each_refused_push_is_one_denial(ingest, monkeypatch):
    """REQ-1386: a row outside the hook's filter, or a table out of service."""
    recorded: list[tuple] = []

    async def _write(pending, status, *_args, **_named):
        recorded.append((status, pending.query_text, pending.table_ids, pending.role_id))

    monkeypatch.setattr("provisa.audit.pipeline.write_audit", _write)
    said = "INGEST pushed.events"
    assert ingest.push(_Hook(additional_filter="region = 'east'"), _WEST).status_code == 403
    assert recorded == [(403, said, [9], "analyst")]
    recorded.clear()
    ingest.take_out_of_service()
    assert ingest.push(_Hook(), _EAST).status_code == 403
    assert recorded == [(403, said, [], "analyst")]


def test_a_push_the_hook_denies_is_one_denial_naming_its_table(ingest, monkeypatch):
    """REQ-1386: the hook's denial is recorded by the approval stage, as for any write."""
    recorded: list[tuple] = []

    async def _write(pending, status, *_args, **_named):
        recorded.append((status, pending.query_text, pending.table_ids, pending.role_id))

    monkeypatch.setattr("provisa.audit.pipeline.write_audit", _write)
    assert ingest.push(_Hook(approved=False), _EAST).status_code == 403
    assert recorded == [(403, "INGEST pushed.events", [9], "analyst")]


def test_a_table_the_hook_does_not_cover_is_not_asked_for(ingest):
    ingest.tables = {1: True}
    hook = _Hook(approved=False)
    assert ingest.push(hook, _EAST).status_code == 202
    assert hook.asked == []


def test_a_table_out_of_service_is_not_written_past_the_hook(ingest):
    ingest.take_out_of_service()
    assert ingest.push(_Hook(), _EAST).status_code == 403
    assert ingest.rows() == []
    assert ingest.push(None, _EAST).status_code == 202


def test_a_push_with_an_item_that_is_no_object_is_refused_before_the_hook_is_asked(ingest):
    hook = _Hook()
    answer = ingest.push(hook, [_EAST, "west"])
    assert answer.status_code == 400 and "item 2" in answer.json()["detail"], answer.text
    assert hook.asked == []
    assert ingest.rows() == []


def test_an_approved_push_that_cannot_be_saved_whole_saves_none_of_it(ingest):
    hook = _Hook()
    with pytest.raises(sa.exc.SQLAlchemyError):
        ingest.push(hook, [_EAST, {"ext_id": ["no", "text"], "region": "east"}])
    assert len(hook.asked) == 1
    assert ingest.rows() == []
