# Copyright (c) 2026 Kenneth Stott
# Canary: 0f3b8e27-9a64-4c1d-b5e2-7d19a6c4f853
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pins (REQ-2425), first piece, on a control plane: a person keeps pins of queries, views,
metrics and reports on the server; reads, renames and removes only their own; and a pin grants
nothing -- one whose target they no longer read, or that was withdrawn, is listed unavailable and
names nothing of it."""

# Requirements: REQ-2425

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import insert, select, update

from provisa.api.admin import pins_router
from provisa.api.errors import ApiError
from provisa.core.repositories import pin as pin_repo
from provisa.core.schema_org import domains, metrics, pins, registered_tables, sources

pytestmark = pytest.mark.unit

_SQL = "SELECT id, region FROM sales.orders"


class _Reads:
    """What the caller reads: the table ids and metric names in it."""

    def __init__(self) -> None:
        self.tables: set[int] = set()
        self.metrics: set[str] = set()

    def reader(self) -> pin_repo.PinReader:
        return pin_repo.PinReader(
            table=lambda table_id: table_id in self.tables,
            metric=lambda row: row["name"] in self.metrics,
        )


async def _model(db) -> dict[str, Any]:
    async with db.acquire() as conn:
        async with conn.transaction():
            await conn.execute_core(insert(sources).values(id="lake", type="iceberg"))
            await conn.execute_core(insert(domains).values(id="sales"))
            view = (
                await conn.execute_core(
                    insert(registered_tables)
                    .values(
                        source_id="lake",
                        domain_id="sales",
                        schema_name="public",
                        table_name="view_ctr_required",
                    )
                    .returning(registered_tables.c.id)
                )
            ).scalar_one()
            secret = (
                await conn.execute_core(
                    insert(registered_tables)
                    .values(
                        source_id="lake",
                        domain_id="sales",
                        schema_name="public",
                        table_name="payroll",
                    )
                    .returning(registered_tables.c.id)
                )
            ).scalar_one()
            await conn.execute_core(
                insert(metrics).values(name="revenue", expression="SUM(orders.amount)")
            )
    return {"view": view, "secret": secret}


@pytest.fixture
async def model(control_plane):
    db = control_plane.org()
    ids = await _model(db)
    reads = _Reads()
    reads.tables = {ids["view"]}
    reads.metrics = {"revenue"}
    return SimpleNamespace(db=db, reads=reads, **ids)


# --- the repository -------------------------------------------------------------------------


async def test_a_person_reads_only_their_own_pins(model):
    async with model.db.acquire() as conn:
        mine = await pin_repo.create(
            conn, "ada", "query", "Orders", language="sql", text=_SQL, reader=model.reads.reader()
        )
        await pin_repo.create(
            conn, "bob", "query", "Bob's", language="sql", text=_SQL, reader=model.reads.reader()
        )
        held = await pin_repo.mine(conn, "ada")
    assert [p.id for p in held] == [mine.id]
    assert (held[0].kind, held[0].label, held[0].language, held[0].text) == (
        "query",
        "Orders",
        "sql",
        _SQL,
    )


async def test_renaming_and_removing_reach_only_the_persons_own_pin(model):
    async with model.db.acquire() as conn:
        pin = await pin_repo.create(
            conn, "ada", "query", "Orders", language="sql", text=_SQL, reader=model.reads.reader()
        )
        renamed = await pin_repo.rename(conn, "ada", pin.id, "  Orders by region ")
        assert renamed.label == "Orders by region"
        # Another person's pin does not exist for them.
        with pytest.raises(pin_repo.PinRefused) as refused:
            await pin_repo.rename(conn, "bob", pin.id, "mine now")
        assert refused.value.code == "pin.not_found"
        with pytest.raises(pin_repo.PinRefused) as refused:
            await pin_repo.remove(conn, "bob", pin.id)
        assert refused.value.code == "pin.not_found"
        assert [p.label for p in await pin_repo.mine(conn, "ada")] == ["Orders by region"]
        await pin_repo.remove(conn, "ada", pin.id)
        assert await pin_repo.mine(conn, "ada") == []


async def test_a_blank_label_is_refused(model):
    async with model.db.acquire() as conn:
        with pytest.raises(pin_repo.PinRefused) as refused:
            await pin_repo.create(
                conn, "ada", "query", "  ", language="sql", text=_SQL, reader=model.reads.reader()
            )
    assert refused.value.code == "pin.label_required"


async def test_a_query_pin_keeps_a_language_and_text_and_an_object_pin_an_object(model):
    async with model.db.acquire() as conn:
        for kwargs in (
            {"kind": "query", "language": "sql", "text": "  "},
            {"kind": "query", "language": "prolog", "text": _SQL},
            {"kind": "query", "language": "sql", "text": _SQL, "object_id": "1"},
            {"kind": "view", "object_id": str(model.view), "language": "sql"},
            {"kind": "metric"},
            {"kind": "dashboard", "object_id": "x"},
        ):
            with pytest.raises(pin_repo.PinRefused) as refused:
                await pin_repo.create(conn, "ada", label="x", reader=model.reads.reader(), **kwargs)
            assert refused.value.code == "pin.target_invalid", kwargs


async def test_an_object_the_person_does_not_read_cannot_be_pinned(model):
    async with model.db.acquire() as conn:
        for kind, object_id in (
            ("view", str(model.secret)),
            ("report", "999999"),
            ("metric", "margin"),
        ):
            with pytest.raises(pin_repo.PinRefused) as refused:
                await pin_repo.create(
                    conn, "ada", kind, "x", object_id=object_id, reader=model.reads.reader()
                )
            assert refused.value.code == "pin.target_not_found"
        assert await pin_repo.mine(conn, "ada") == []


async def test_a_pin_whose_target_is_gone_or_unread_is_unavailable(model):
    reader = model.reads.reader()
    async with model.db.acquire() as conn:
        query = await pin_repo.create(
            conn, "ada", "query", "Orders", language="sql", text=_SQL, reader=reader
        )
        view = await pin_repo.create(
            conn, "ada", "view", "CTRs", object_id=str(model.view), reader=reader
        )
        metric = await pin_repo.create(
            conn, "ada", "metric", "Revenue", object_id="revenue", reader=reader
        )
        held = await pin_repo.mine(conn, "ada")
        assert await pin_repo.targets(conn, held, reader) == {
            query.id: "Orders",
            view.id: "view_ctr_required",
            metric.id: "revenue",
        }
        # The view is withdrawn from the person, and the metric retired: both stay, unavailable.
        model.reads.tables.clear()
        await conn.execute_core(
            update(metrics).where(metrics.c.name == "revenue").values(retired=True)
        )
        held = await pin_repo.mine(conn, "ada")
        assert [p.id for p in held] == [query.id, view.id, metric.id]
        assert await pin_repo.targets(conn, held, model.reads.reader()) == {query.id: "Orders"}


# --- the router -----------------------------------------------------------------------------


@pytest.fixture
async def api(model, monkeypatch):
    # Sign-in on: the deployment has an auth section (state.auth_config, read by AuthMiddleware's
    # wiring); `None` is a deployment that signs nobody in.
    state = SimpleNamespace(model_db=model.db, auth_config={"provider": "basic"})
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    monkeypatch.setattr(pins_router, "_reader", lambda _request: model.reads.reader())
    caller: dict[str, Any] = {"user": "ada"}
    # The identity each request carried once its route answered.
    seen: list[str | None] = []

    app = FastAPI()
    app.include_router(pins_router.router)

    @app.get("/whoami")
    async def _whoami(request: Request):  # pyright: ignore[reportUnusedFunction]
        return {"user": getattr(request.state.identity, "user_id", None)}

    @app.exception_handler(ApiError)
    async def _coded(_request, exc):  # pyright: ignore[reportUnusedFunction]
        return JSONResponse(
            {"detail": exc.detail, "code": exc.code, "params": exc.params},
            status_code=exc.status_code,
        )

    @app.middleware("http")
    async def _bind(request, call_next):  # pyright: ignore[reportUnusedFunction]
        user = caller["user"]
        request.state.identity = None if user is None else SimpleNamespace(user_id=user)
        response = await call_next(request)
        seen.append(getattr(request.state.identity, "user_id", None))
        return response

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield SimpleNamespace(client=client, caller=caller, model=model, state=state, seen=seen)


async def test_pins_are_kept_listed_renamed_and_removed_over_rest(api):
    made = await api.client.post(
        "/admin/pins", json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL}
    )
    assert made.status_code == 200, made.text
    query = made.json()
    assert query["available"] is True and query["target"] is None
    view = (
        await api.client.post(
            "/admin/pins",
            json={"kind": "view", "label": "CTRs", "objectId": str(api.model.view)},
        )
    ).json()
    assert view["target"] == "view_ctr_required"

    listed = (await api.client.get("/admin/pins")).json()["pins"]
    assert [(p["kind"], p["label"], p["available"]) for p in listed] == [
        ("query", "Orders", True),
        ("view", "CTRs", True),
    ]
    assert listed[0]["language"] == "sql" and listed[0]["text"] == _SQL

    renamed = await api.client.patch(f"/admin/pins/{query['id']}", json={"label": "By region"})
    assert renamed.json()["label"] == "By region"
    gone = await api.client.delete(f"/admin/pins/{query['id']}")
    assert gone.json() == {"deleted": query["id"]}
    assert [p["id"] for p in (await api.client.get("/admin/pins")).json()["pins"]] == [view["id"]]


async def test_another_persons_pin_is_not_found_over_rest(api):
    pin = (
        await api.client.post(
            "/admin/pins",
            json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL},
        )
    ).json()
    api.caller["user"] = "bob"
    assert (await api.client.get("/admin/pins")).json() == {"pins": []}
    for response in (
        await api.client.patch(f"/admin/pins/{pin['id']}", json={"label": "mine"}),
        await api.client.delete(f"/admin/pins/{pin['id']}"),
    ):
        assert response.status_code == 404
        assert response.json()["code"] == "pin.not_found"
    async with api.model.db.acquire() as conn:
        kept = (await conn.execute_core(select(pins.c.user_id, pins.c.label))).all()
    assert [tuple(r) for r in kept] == [("ada", "Orders")]


async def test_an_unavailable_pin_names_nothing_of_its_target_over_rest(api):
    await api.client.post(
        "/admin/pins", json={"kind": "view", "label": "CTRs", "objectId": str(api.model.view)}
    )
    api.model.reads.tables.clear()
    (listed,) = (await api.client.get("/admin/pins")).json()["pins"]
    assert listed["available"] is False
    assert listed["target"] is None
    assert listed["label"] == "CTRs"


async def test_pinning_what_the_caller_does_not_read_is_not_found_over_rest(api):
    response = await api.client.post(
        "/admin/pins", json={"kind": "view", "label": "x", "objectId": str(api.model.secret)}
    )
    assert response.status_code == 404
    assert response.json()["code"] == "pin.target_not_found"


async def test_an_anonymous_caller_keeps_no_pins(api):
    api.caller["user"] = None
    response = await api.client.get("/admin/pins")
    assert response.status_code == 401
    assert response.json()["code"] == "pin.sign_in_required"
    api.caller["user"] = "anonymous"
    response = await api.client.post(
        "/admin/pins", json={"kind": "query", "label": "x", "language": "sql", "text": _SQL}
    )
    assert response.status_code == 401


# --- sign-in off: the dev identity (REQ-2425 amended 2026-12-21) ----------------------------


async def test_with_sign_in_off_pins_are_kept_and_listed_under_dev(api):
    api.state.auth_config = None
    api.caller["user"] = "anonymous"
    made = await api.client.post(
        "/admin/pins", json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL}
    )
    assert made.status_code == 200, made.text
    listed = (await api.client.get("/admin/pins")).json()["pins"]
    assert [(p["id"], p["label"]) for p in listed] == [(made.json()["id"], "Orders")]
    renamed = await api.client.patch(f"/admin/pins/{made.json()['id']}", json={"label": "Mine"})
    assert renamed.status_code == 200, renamed.text
    async with api.model.db.acquire() as conn:
        kept = (await conn.execute_core(select(pins.c.user_id, pins.c.label))).all()
    assert [tuple(r) for r in kept] == [("dev", "Mine")]


async def test_with_sign_in_off_the_devs_pins_are_not_a_signed_in_persons(api):
    async with api.model.db.acquire() as conn:
        async with conn.transaction():
            await pin_repo.create(
                conn,
                "ada",
                "query",
                "Ada's",
                language="sql",
                text=_SQL,
                reader=api.model.reads.reader(),
            )
    api.state.auth_config = None
    api.caller["user"] = "anonymous"
    assert (await api.client.get("/admin/pins")).json() == {"pins": []}


async def test_with_sign_in_off_a_request_with_no_identity_is_still_refused(api):
    api.state.auth_config = None
    api.caller["user"] = None
    response = await api.client.get("/admin/pins")
    assert response.status_code == 401
    assert response.json()["code"] == "pin.sign_in_required"


async def test_the_dev_identity_is_the_pins_alone(api):
    """The dev identity names the pins' owner and nothing else: the request keeps the server-wide
    anonymous identity, and every other route sees that identity."""
    api.state.auth_config = None
    api.caller["user"] = "anonymous"
    made = await api.client.post(
        "/admin/pins", json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL}
    )
    assert made.status_code == 200, made.text
    assert (await api.client.get("/whoami")).json() == {"user": "anonymous"}
    assert api.seen == ["anonymous", "anonymous"]
