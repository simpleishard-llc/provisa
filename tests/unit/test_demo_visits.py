# Copyright (c) 2026 Kenneth Stott
# Canary: bc198225-4aaf-478d-90c4-09634c582022
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each visit to a live demo is counted: which demo, which link brought it, and whether a query was
run in it. The count outlives the sandbox, holds nothing about who the visitor was, and leaves out
the sandboxes the deployment opens itself to check its demos."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI

from provisa.api import demo_sandbox, demo_sandbox_router, demo_visits
from provisa.api.errors import ApiError
from provisa.core import schema_admin
from tests.frozen_heap import heap_frozen_as_a_ready_worker_freezes_it

VISITOR_ORG = "sbx0123456789ab"
NAMED_ORG = "sbxba9876543210"


@pytest.fixture
def plane(control_plane, monkeypatch):
    """The control plane, and the heap frozen as the product freezes it before it serves. A count
    has one second (demo_visits.AT_MOST_S) and takes milliseconds; a full collection that came due
    in it walked the 3.4 million objects a shard's worker holds, 1.8 to 2.3 s (run 52895909922)."""
    monkeypatch.setattr("provisa.api.admin.orgs_router._admin_pool", lambda: control_plane.platform)
    with heap_frozen_as_a_ready_worker_freezes_it():
        yield control_plane


def _visits(plane) -> list[dict]:
    with plane.engine().connect() as conn:
        return [dict(r) for r in conn.execute(sa.select(schema_admin.demo_visits)).mappings()]


@pytest.fixture
def post(plane, monkeypatch):
    """POST the open as the tier serves it, the sandbox's own build stood in for."""

    async def _open(name, *, kind, user_id=None, ticket=None):
        return demo_sandbox.OpenedSandbox(org_id=VISITOR_ORG, demo=name, user_id="v", token="tok")

    async def _here(_request):
        return False

    async def _warm(*_args):
        return None

    monkeypatch.setattr("provisa.api.sandbox_tier.serves_sandboxes", lambda: True)
    monkeypatch.setattr(demo_sandbox, "open_sandbox", _open)
    monkeypatch.setattr(demo_sandbox, "warm", _warm)
    monkeypatch.setattr(demo_sandbox_router, "_visitor_left", _here)
    app = FastAPI()
    app.include_router(demo_sandbox_router.router)

    async def _post(query: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(f"/public/demos/sonnets{query}")

    return _post


async def test_an_open_from_the_demo_page_is_counted_with_its_link(plane, post):
    assert (await post("?from=hn")).status_code == 200
    (visit,) = _visits(plane)
    assert (visit["demo"], visit["came_from"]) == ("sonnets", "hn")
    assert visit["opened_at"] is not None
    assert visit["queried_at"] is None


async def test_an_open_that_names_no_link_is_the_deployments_own_and_not_counted(plane, post):
    assert (await post("")).status_code == 200
    assert _visits(plane) == []


async def test_a_link_label_is_a_short_plain_word(plane, post):
    for label in ("a%20b", "x" * 65, "someone%40bank.com"):
        assert (await post(f"?from={label}")).status_code == 422, label
    assert _visits(plane) == []


async def test_a_visit_that_cannot_be_counted_still_opens_the_demo(
    plane, post, monkeypatch, caplog
):
    async def _refused(*_args):
        raise RuntimeError("no such table")

    monkeypatch.setattr(demo_visits, "record_open", _refused)
    answer = await post("?from=hn")
    assert answer.status_code == 200
    assert answer.json()["token"] == "tok"
    assert "not counted" in caplog.text
    assert "no such table" in caplog.text


@contextlib.contextmanager
def _locked(plane, seconds: float) -> Iterator[None]:
    """demo_visits locked against every other connection for ``seconds``."""
    held = threading.Event()

    def hold() -> None:
        with plane.engine().begin() as conn:
            conn.execute(sa.text("LOCK TABLE demo_visits IN ACCESS EXCLUSIVE MODE"))
            held.set()
            time.sleep(seconds)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        yield
    finally:
        holder.join()


async def test_a_locked_table_does_not_hold_the_demo_open(plane, post, caplog):
    with _locked(plane, 6):
        began = time.monotonic()
        answer = await post("?from=hn")
        took = time.monotonic() - began
    assert answer.status_code == 200
    assert took < 4
    assert "not counted" in caplog.text
    assert (await post("?from=hn")).status_code == 200
    assert len(_visits(plane)) == 1  # the next open is counted: the pool still serves


@pytest.mark.parametrize(
    "statement",
    [
        lambda: demo_visits.record_open(VISITOR_ORG, "sonnets", "hn"),
        lambda: demo_visits.record_query(VISITOR_ORG),
        lambda: demo_visits.forget_old(),
    ],
    ids=["record_open", "record_query", "forget_old"],
)
async def test_each_statement_gives_up_on_a_locked_table(plane, statement):
    with _locked(plane, 6):
        began = time.monotonic()
        with pytest.raises(TimeoutError):
            await statement()
        took = time.monotonic() - began
    assert took < 4


async def test_a_visit_is_deleted_after_twelve_months(plane):
    now = datetime.now(UTC)
    with plane.engine().begin() as conn:
        for org, age in (("sbxold", 366), ("sbxkept", 364)):
            conn.execute(
                sa.insert(schema_admin.demo_visits).values(
                    org_id=org, demo="sonnets", came_from="hn", opened_at=now - timedelta(days=age)
                )
            )
    await demo_visits.forget_old()
    assert [v["org_id"] for v in _visits(plane)] == ["sbxkept"]


def test_a_visit_holds_nothing_about_who_the_visitor_was():
    assert set(schema_admin.demo_visits.c.keys()) == {
        "org_id",
        "demo",
        "came_from",
        "opened_at",
        "queried_at",
    }


async def test_a_visit_outlives_its_sandbox(plane):
    with plane.engine().begin() as conn:
        conn.execute(sa.insert(schema_admin.orgs).values(id=VISITOR_ORG, name="s"))
    await demo_visits.record_open(VISITOR_ORG, "sonnets", "hn")
    with plane.engine().begin() as conn:
        conn.execute(sa.delete(schema_admin.orgs).where(schema_admin.orgs.c.id == VISITOR_ORG))
    assert len(_visits(plane)) == 1


@pytest.fixture
def queried(plane, monkeypatch):
    monkeypatch.setattr("provisa.api.sandbox_tier.serves_sandboxes", lambda: True)

    def call(org: str, user_id: str):
        monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: org)
        request = SimpleNamespace(state=SimpleNamespace(identity=SimpleNamespace(user_id=user_id)))
        return demo_sandbox_router.queried(request)  # type: ignore[arg-type]

    return call


async def test_the_first_query_of_a_visit_is_kept_and_a_later_one_changes_nothing(plane, queried):
    await demo_visits.record_open(VISITOR_ORG, "sonnets", "hn")
    visitor = demo_sandbox.visitor_user_id(VISITOR_ORG)
    await queried(VISITOR_ORG, visitor)
    (first,) = _visits(plane)
    assert first["queried_at"] is not None
    await asyncio.sleep(0.01)
    await queried(VISITOR_ORG, visitor)
    assert _visits(plane) == [first]


async def test_only_a_visitor_says_a_query_was_run_in_their_own_sandbox(plane, queried):
    await demo_visits.record_open(VISITOR_ORG, "sonnets", "hn")
    for org, user in ((VISITOR_ORG, "alice"), (NAMED_ORG, "alice")):
        with pytest.raises(ApiError) as refused:
            await queried(org, user)
        assert refused.value.status_code == 403
    assert _visits(plane)[0]["queried_at"] is None


async def test_the_counts_are_by_demo_and_link(plane):
    for n, (demo, link) in enumerate((("sonnets", "hn"), ("sonnets", "hn"), ("files", "direct"))):
        await demo_visits.record_open(f"sbx{n:012x}", demo, link)
    await demo_visits.record_query("sbx" + "0" * 12)
    sql = (Path(__file__).resolve().parents[2] / "scripts" / "demo-visits.sql").read_text()
    with plane.engine().connect() as conn:
        rows = [tuple(r)[:4] for r in conn.exec_driver_sql(sql)]
    assert rows == [("sonnets", "hn", 2, 1), ("files", "direct", 1, 0)]
