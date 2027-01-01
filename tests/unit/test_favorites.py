# Copyright (c) 2026 Kenneth Stott
# Canary: 0f3b8e27-9a64-4c1d-b5e2-7d19a6c4f853
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Favorites (REQ-2425), first piece, on a control plane: a person keeps favorites of queries, views,
metrics and reports on the server; reads, renames and removes only their own; and a favorite grants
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

from provisa.api.admin import favorites_router
from provisa.api.errors import ApiError
from provisa.core.repositories import favorite as favorite_repo
from provisa.core.schema_org import (
    data_products,
    domains,
    favorites,
    glossary_terms,
    metrics,
    registered_tables,
    sources,
)
from tests.unit import org_deployment
from tests.unit.test_auth_middleware_multitenancy import (  # noqa: F401 (an autouse fixture)
    _no_owner_rewrite,
)

pytestmark = pytest.mark.unit

_SQL = "SELECT id, region FROM sales.orders"


class _Reads:
    """What the caller reads: the table ids, metric names, domains, relationships and entities in it."""

    def __init__(self) -> None:
        self.tables: set[int] = set()
        self.metrics: set[str] = set()
        self.domains: set[str] = set()
        self.relationships: set[str] = set()
        self.entities: set[str] = set()
        self.terms: set[int] = set()
        self.products: set[str] = set()

    def reader(self) -> favorite_repo.FavoriteReader:
        return favorite_repo.FavoriteReader(
            table=lambda table_id: table_id in self.tables,
            metric=lambda row: row["name"] in self.metrics,
            domain=lambda domain_id: domain_id in self.domains,
            relationship=self._relationship,
            entities=self._entities,
            terms=self._terms,
            products=self._products,
        )

    async def _terms(self, _conn) -> set[int]:
        return self.terms

    async def _products(self, _conn) -> set[str]:
        return self.products

    async def _entities(self) -> set[str]:
        return self.entities

    async def _relationship(self, _conn, relationship_id: str) -> bool:
        return relationship_id in self.relationships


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


async def test_a_person_reads_only_their_own_favorites(model):
    async with model.db.acquire() as conn:
        mine = await favorite_repo.create(
            conn, "ada", "query", "Orders", language="sql", text=_SQL, reader=model.reads.reader()
        )
        await favorite_repo.create(
            conn, "bob", "query", "Bob's", language="sql", text=_SQL, reader=model.reads.reader()
        )
        held = await favorite_repo.mine(conn, "ada")
    assert [p.id for p in held] == [mine.id]
    assert (held[0].kind, held[0].label, held[0].language, held[0].text) == (
        "query",
        "Orders",
        "sql",
        _SQL,
    )


async def test_renaming_and_removing_reach_only_the_persons_own_favorite(model):
    async with model.db.acquire() as conn:
        favorite = await favorite_repo.create(
            conn, "ada", "query", "Orders", language="sql", text=_SQL, reader=model.reads.reader()
        )
        renamed = await favorite_repo.rename(conn, "ada", favorite.id, "  Orders by region ")
        assert renamed.label == "Orders by region"
        # Another person's favorite does not exist for them.
        with pytest.raises(favorite_repo.FavoriteRefused) as refused:
            await favorite_repo.rename(conn, "bob", favorite.id, "mine now")
        assert refused.value.code == "favorite.not_found"
        with pytest.raises(favorite_repo.FavoriteRefused) as refused:
            await favorite_repo.remove(conn, "bob", favorite.id)
        assert refused.value.code == "favorite.not_found"
        assert [p.label for p in await favorite_repo.mine(conn, "ada")] == ["Orders by region"]
        await favorite_repo.remove(conn, "ada", favorite.id)
        assert await favorite_repo.mine(conn, "ada") == []


async def test_a_blank_label_is_refused(model):
    async with model.db.acquire() as conn:
        with pytest.raises(favorite_repo.FavoriteRefused) as refused:
            await favorite_repo.create(
                conn, "ada", "query", "  ", language="sql", text=_SQL, reader=model.reads.reader()
            )
    assert refused.value.code == "favorite.label_required"


async def test_a_query_favorite_keeps_a_language_and_text_and_an_object_favorite_an_object(model):
    async with model.db.acquire() as conn:
        for kwargs in (
            {"kind": "query", "language": "sql", "text": "  "},
            {"kind": "query", "language": "prolog", "text": _SQL},
            {"kind": "query", "language": "sql", "text": _SQL, "object_id": "1"},
            {"kind": "view", "object_id": str(model.view), "language": "sql"},
            {"kind": "metric"},
            {"kind": "dashboard", "object_id": "x"},
        ):
            with pytest.raises(favorite_repo.FavoriteRefused) as refused:
                await favorite_repo.create(
                    conn, "ada", label="x", reader=model.reads.reader(), **kwargs
                )
            assert refused.value.code == "favorite.target_invalid", kwargs


async def test_an_object_the_person_does_not_read_cannot_be_kept(model):
    async with model.db.acquire() as conn:
        for kind, object_id in (
            ("view", str(model.secret)),
            ("report", "999999"),
            ("metric", "margin"),
        ):
            with pytest.raises(favorite_repo.FavoriteRefused) as refused:
                await favorite_repo.create(
                    conn, "ada", kind, "x", object_id=object_id, reader=model.reads.reader()
                )
            assert refused.value.code == "favorite.target_not_found"
        assert await favorite_repo.mine(conn, "ada") == []


async def test_a_favorite_whose_target_is_gone_or_unread_is_unavailable(model):
    reader = model.reads.reader()
    async with model.db.acquire() as conn:
        query = await favorite_repo.create(
            conn, "ada", "query", "Orders", language="sql", text=_SQL, reader=reader
        )
        view = await favorite_repo.create(
            conn, "ada", "view", "CTRs", object_id=str(model.view), reader=reader
        )
        metric = await favorite_repo.create(
            conn, "ada", "metric", "Revenue", object_id="revenue", reader=reader
        )
        held = await favorite_repo.mine(conn, "ada")
        assert await favorite_repo.targets(conn, held, reader) == {
            query.id: "Orders",
            view.id: "view_ctr_required",
            metric.id: "revenue",
        }
        # The view is withdrawn from the person, and the metric retired: both stay, unavailable.
        model.reads.tables.clear()
        await conn.execute_core(
            update(metrics).where(metrics.c.name == "revenue").values(retired=True)
        )
        held = await favorite_repo.mine(conn, "ada")
        assert [p.id for p in held] == [query.id, view.id, metric.id]
        assert await favorite_repo.targets(conn, held, model.reads.reader()) == {query.id: "Orders"}


async def test_a_favorite_copied_from_a_browser_twice_is_kept_once(model):
    """Two tabs, or a visit after a lost answer, send the same browser favorite again."""
    reader = model.reads.reader()

    async def copy(conn, person: str, label: str, copied_from: str, of: str = "Orders"):
        return await favorite_repo.create(
            conn,
            person,
            "query",
            label,
            language="cypher",
            text=f"MATCH (n:{of}) RETURN n",
            copied_from=copied_from,
            reader=reader,
        )

    async with model.db.acquire() as conn:
        first = await copy(conn, "ada", "Orders", "1-a")
        await favorite_repo.rename(conn, "ada", first.id, "Renamed since")
        again = await copy(conn, "ada", "Orders", "1-a")
        assert (again.id, again.label) == (first.id, "Renamed since")
        # The same query under another browser id is the same item.
        assert (await copy(conn, "ada", "Orders again", "3-c")).id == first.id
        other = await copy(conn, "ada", "Other", "2-b", of="Customers")
        bobs = await copy(conn, "bob", "Orders", "1-a")
        assert [f.id for f in await favorite_repo.mine(conn, "ada")] == [first.id, other.id]
        assert [f.id for f in await favorite_repo.mine(conn, "bob")] == [bobs.id]


async def test_an_item_already_kept_answers_its_favorite(model):
    """REQ-2425: the same item is never kept twice."""
    reader = model.reads.reader()
    view = {"kind": "view", "object_id": str(model.view)}
    metric = {"kind": "metric", "object_id": "revenue"}
    query = {"kind": "query", "language": "sql", "text": _SQL}
    async with model.db.acquire() as conn:

        async def keep(person: str = "ada", label: str = "Mine", **item):
            return (await favorite_repo.create(conn, person, label=label, reader=reader, **item)).id

        kept = [await keep(**item) for item in (view, metric, query)]
        assert len(set(kept)) == 3
        await favorite_repo.rename(conn, "ada", kept[0], "Renamed since")
        assert [await keep(label="Again", **item) for item in (view, metric, query)] == kept
        assert await keep(**{**query, "text": f"\n{_SQL}  "}) == kept[2]
        held = await favorite_repo.mine(conn, "ada")
        assert [f.label for f in held] == ["Renamed since", "Mine", "Mine"]
        # Another text, another language and another person's are other items.
        assert await keep(**{**query, "text": f"{_SQL} LIMIT 5"}) not in kept
        assert await keep(**{**query, "language": "graphql"}) not in kept
        assert await keep("bob", **view) not in kept
        # Removed, it can be kept again.
        await favorite_repo.remove(conn, "ada", kept[0])
        assert await keep(**view) not in kept


async def test_two_presses_at_once_keep_one(model, monkeypatch):
    """Both find the item not held; the store keeps one."""

    async def none_held(*_args):
        return None

    monkeypatch.setattr(favorite_repo, "_kept_already", none_held)
    reader = model.reads.reader()
    async with model.db.acquire() as conn:
        first, second = [
            await favorite_repo.create(
                conn, "ada", "view", "CTRs", object_id=str(model.view), reader=reader
            )
            for _ in range(2)
        ]
        assert first.id == second.id
        assert len(await favorite_repo.mine(conn, "ada")) == 1


# --- the router -----------------------------------------------------------------------------


@pytest.fixture
async def api(model, monkeypatch):
    # Sign-in on: the deployment has an auth section (state.auth_config, read by AuthMiddleware's
    # wiring); `None` is a deployment that signs nobody in.
    state = SimpleNamespace(
        model_db=model.db, auth_config={"provider": "basic"}, auth_middleware_active=True
    )
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    monkeypatch.setattr(favorites_router, "_reader", lambda _request: model.reads.reader())
    caller: dict[str, Any] = {"user": "ada"}
    # The identity each request carried once its route answered.
    seen: list[str | None] = []

    app = FastAPI()
    app.include_router(favorites_router.router)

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


async def test_favorites_are_kept_listed_renamed_and_removed_over_rest(api):
    made = await api.client.post(
        "/admin/favorites",
        json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL},
    )
    assert made.status_code == 200, made.text
    query = made.json()
    assert query["available"] is True and query["target"] is None
    view = (
        await api.client.post(
            "/admin/favorites",
            json={"kind": "view", "label": "CTRs", "objectId": str(api.model.view)},
        )
    ).json()
    assert view["target"] == "view_ctr_required"

    listed = (await api.client.get("/admin/favorites")).json()["favorites"]
    assert [(p["kind"], p["label"], p["available"]) for p in listed] == [
        ("query", "Orders", True),
        ("view", "CTRs", True),
    ]
    assert listed[0]["language"] == "sql" and listed[0]["text"] == _SQL

    renamed = await api.client.patch(f"/admin/favorites/{query['id']}", json={"label": "By region"})
    assert renamed.json()["label"] == "By region"
    gone = await api.client.delete(f"/admin/favorites/{query['id']}")
    assert gone.json() == {"deleted": query["id"]}
    assert [p["id"] for p in (await api.client.get("/admin/favorites")).json()["favorites"]] == [
        view["id"]
    ]


async def test_a_favorite_copied_twice_over_rest_answers_the_one_kept(api):
    body = {
        "kind": "query",
        "label": "Orders",
        "language": "cypher",
        "text": "MATCH (n:Orders) RETURN n",
        "copiedFrom": "1-a",
    }
    first = await api.client.post("/admin/favorites", json=body)
    again = await api.client.post("/admin/favorites", json=body)
    assert first.status_code == again.status_code == 200, again.text
    assert again.json() == first.json()
    assert len((await api.client.get("/admin/favorites")).json()["favorites"]) == 1


async def test_another_persons_favorite_is_not_found_over_rest(api):
    favorite = (
        await api.client.post(
            "/admin/favorites",
            json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL},
        )
    ).json()
    api.caller["user"] = "bob"
    assert (await api.client.get("/admin/favorites")).json() == {"favorites": []}
    for response in (
        await api.client.patch(f"/admin/favorites/{favorite['id']}", json={"label": "mine"}),
        await api.client.delete(f"/admin/favorites/{favorite['id']}"),
    ):
        assert response.status_code == 404
        assert response.json()["code"] == "favorite.not_found"
    async with api.model.db.acquire() as conn:
        kept = (await conn.execute_core(select(favorites.c.user_id, favorites.c.label))).all()
    assert [tuple(r) for r in kept] == [("ada", "Orders")]


async def test_an_unavailable_favorite_names_nothing_of_its_target_over_rest(api):
    await api.client.post(
        "/admin/favorites", json={"kind": "view", "label": "CTRs", "objectId": str(api.model.view)}
    )
    api.model.reads.tables.clear()
    (listed,) = (await api.client.get("/admin/favorites")).json()["favorites"]
    assert listed["available"] is False
    assert listed["target"] is None
    assert listed["label"] == "CTRs"


async def test_keeping_what_the_caller_does_not_read_is_not_found_over_rest(api):
    response = await api.client.post(
        "/admin/favorites", json={"kind": "view", "label": "x", "objectId": str(api.model.secret)}
    )
    assert response.status_code == 404
    assert response.json()["code"] == "favorite.target_not_found"


async def test_an_anonymous_caller_keeps_no_favorites(api):
    api.caller["user"] = None
    response = await api.client.get("/admin/favorites")
    assert response.status_code == 401
    assert response.json()["code"] == "favorite.sign_in_required"
    response = await api.client.post(
        "/admin/favorites", json={"kind": "query", "label": "x", "language": "sql", "text": _SQL}
    )
    assert response.status_code == 401


async def test_a_signed_in_person_whose_id_is_anonymous_keeps_their_own(api):
    """With sign-in on the id is only a name a directory holds: the favorites are that person's."""
    api.caller["user"] = "anonymous"
    made = await api.client.post(
        "/admin/favorites", json={"kind": "query", "label": "x", "language": "sql", "text": _SQL}
    )
    assert made.status_code == 200, made.text
    async with api.model.db.acquire() as conn:
        kept = (await conn.execute_core(select(favorites.c.user_id))).scalars().all()
    assert kept == ["anonymous"]


# --- sign-in off: the dev identity (REQ-2425 amended 2026-12-21) ----------------------------


async def test_with_sign_in_off_favorites_are_kept_and_listed_under_dev(api):
    api.state.auth_config, api.state.auth_middleware_active = None, False
    api.caller["user"] = "anonymous"
    made = await api.client.post(
        "/admin/favorites",
        json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL},
    )
    assert made.status_code == 200, made.text
    listed = (await api.client.get("/admin/favorites")).json()["favorites"]
    assert [(p["id"], p["label"]) for p in listed] == [(made.json()["id"], "Orders")]
    renamed = await api.client.patch(
        f"/admin/favorites/{made.json()['id']}", json={"label": "Mine"}
    )
    assert renamed.status_code == 200, renamed.text
    async with api.model.db.acquire() as conn:
        kept = (await conn.execute_core(select(favorites.c.user_id, favorites.c.label))).all()
    assert [tuple(r) for r in kept] == [("dev", "Mine")]


async def test_with_sign_in_off_the_devs_favorites_are_not_a_signed_in_persons(api):
    async with api.model.db.acquire() as conn:
        async with conn.transaction():
            await favorite_repo.create(
                conn,
                "ada",
                "query",
                "Ada's",
                language="sql",
                text=_SQL,
                reader=api.model.reads.reader(),
            )
    api.state.auth_config, api.state.auth_middleware_active = None, False
    api.caller["user"] = "anonymous"
    assert (await api.client.get("/admin/favorites")).json() == {"favorites": []}


async def test_with_sign_in_off_a_request_with_no_identity_is_still_refused(api):
    api.state.auth_config, api.state.auth_middleware_active = None, False
    api.caller["user"] = None
    response = await api.client.get("/admin/favorites")
    assert response.status_code == 401
    assert response.json()["code"] == "favorite.sign_in_required"


async def test_the_dev_identity_is_the_favorites_alone(api):
    """The dev identity names the favorites' owner and nothing else: the request keeps the server-wide
    anonymous identity, and every other route sees that identity."""
    api.state.auth_config, api.state.auth_middleware_active = None, False
    api.caller["user"] = "anonymous"
    made = await api.client.post(
        "/admin/favorites",
        json={"kind": "query", "label": "Orders", "language": "sql", "text": _SQL},
    )
    assert made.status_code == 200, made.text
    assert (await api.client.get("/whoami")).json() == {"user": "anonymous"}
    assert api.seen == ["anonymous", "anonymous"]


# --- behind the auth middleware: two people of one role, two organizations, a public visitor --------

_QUERY = {"kind": "query", "label": "Orders", "language": "sql", "text": _SQL}


@pytest.fixture
async def deployment(control_plane, monkeypatch):
    """Two organizations behind the real auth middleware (tests/unit/org_deployment.py)."""
    monkeypatch.setattr(favorites_router, "_reader", lambda _request: _Reads().reader())
    served = await org_deployment.serve(control_plane, monkeypatch, favorites_router.router)

    async def ask(method: str, path: str, *, user: str | None, org: str, **kwargs: Any):
        return await served.ask(method, f"/admin/favorites{path}", user=user, org=org, **kwargs)

    async def kept(org: str) -> list[tuple[int, str, str]]:
        async with served.stores[org].acquire() as conn:
            rows = await conn.execute_core(
                select(favorites.c.id, favorites.c.user_id, favorites.c.label)
            )
            return [tuple(r) for r in rows.fetchall()]

    return SimpleNamespace(ask=ask, kept=kept)


async def test_two_people_of_one_role_do_not_reach_each_others_favorites(deployment):
    made = await deployment.ask("POST", "", user="ada", org="birch", json=_QUERY)
    assert made.status_code == 200, made.text
    favorite = made.json()["id"]

    listed = await deployment.ask("GET", "", user="bob", org="birch")
    assert (listed.status_code, listed.json()) == (200, {"favorites": []})
    for response in (
        await deployment.ask("PATCH", f"/{favorite}", user="bob", org="birch", json={"label": "x"}),
        await deployment.ask("DELETE", f"/{favorite}", user="bob", org="birch"),
    ):
        assert (response.status_code, response.json()["code"]) == (404, "favorite.not_found")
    assert await deployment.kept("birch") == [(favorite, "ada", "Orders")]


async def test_a_favorite_is_not_reached_from_another_organization(deployment):
    """The same person, a member of both organizations, reaches in each only what they kept there."""
    made = await deployment.ask("POST", "", user="ada", org="birch", json=_QUERY)
    assert made.status_code == 200, made.text
    favorite = made.json()["id"]

    listed = await deployment.ask("GET", "", user="ada", org="default")
    assert (listed.status_code, listed.json()) == (200, {"favorites": []})
    for response in (
        await deployment.ask(
            "PATCH", f"/{favorite}", user="ada", org="default", json={"label": "x"}
        ),
        await deployment.ask("DELETE", f"/{favorite}", user="ada", org="default"),
    ):
        assert (response.status_code, response.json()["code"]) == (404, "favorite.not_found")
    assert await deployment.kept("birch") == [(favorite, "ada", "Orders")]
    assert await deployment.kept("default") == []


async def test_a_public_visitor_keeps_no_favorites(deployment):
    """A request with no credential on an organization's host is its public visitor (REQ-1058), one
    identity for every visitor and no signed-in person: each act is refused, and nothing is kept."""
    for method, path, body in (
        ("GET", "", None),
        ("POST", "", _QUERY),
        ("PATCH", "/1", {"label": "x"}),
        ("DELETE", "/1", None),
    ):
        response = await deployment.ask(method, path, user=None, org="birch", json=body)
        assert (response.status_code, response.json().get("code")) == (
            401,
            "favorite.sign_in_required",
        ), method
    assert await deployment.kept("birch") == []


# --- a diagram: the ERD as it was left (REQ-2425 amended 2026-12-25) ------------------------


@pytest.fixture
async def erd(api):
    """The caller reads orders' view in sales and payroll in hr: two tables in two domains."""
    async with api.model.db.acquire() as conn:
        async with conn.transaction():
            await conn.execute_core(insert(domains).values(id="hr"))
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == api.model.secret)
                .values(domain_id="hr")
            )
    reads = api.model.reads
    reads.tables = {api.model.view, api.model.secret}
    reads.domains = {"sales", "hr"}
    reads.relationships = {"rel-hr"}
    return api


def _state(api, **changed: Any) -> dict[str, Any]:
    place = {"selected": True, "x": 10.0, "y": 20.0}
    box = {"selected": True, "collapsed": False, "x": 0.0, "y": 0.0, "w": 300.0, "h": 200.0}
    return {
        "options": {
            "view": "tables",
            "columnDetail": "all",
            "edgeRouting": "taxi",
            "gridSnap": 10,
            "showOrphans": False,
        },
        "domains": [{"domainId": "sales", **box}, {"domainId": "hr", **box}],
        "tables": [
            {"tableId": api.model.view, **place},
            {"tableId": api.model.secret, **place},
        ],
        "entities": [],
        "notDrawn": [],
        "filter": "ctr",
        "panel": {"kind": "table", "id": str(api.model.secret)},
        "showWithdrawn": True,
        "includeParameterized": True,
        "tickedDomains": ["sales", "hr"],
        **changed,
    }


async def _keep(api, state: dict[str, Any], page: str = "tables") -> httpx.Response:
    return await api.client.post(
        "/admin/favorites",
        json={"kind": "diagram", "label": "CTR filing", "objectId": page, "state": state},
    )


async def _opened(api, favorite_id: int) -> dict[str, Any]:
    response = await api.client.get(f"/admin/favorites/{favorite_id}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("page", ["tables", "relationships", "views", "schema", "entities"])
async def test_a_diagram_favorite_opens_with_the_state_it_was_kept_with(erd, page):
    made = await _keep(erd, _state(erd), page)
    assert made.status_code == 200, made.text
    opened = await _opened(erd, made.json()["id"])
    assert (opened["kind"], opened["objectId"], opened["available"]) == ("diagram", page, True)
    assert opened["state"] == _state(erd)
    # The list says which diagrams there are; a state is read as its favorite is opened.
    (listed,) = (await erd.client.get("/admin/favorites")).json()["favorites"]
    assert "state" not in listed and listed["available"] is True


async def test_what_a_role_lost_since_the_save_never_comes_back_from_the_state(erd):
    made = (
        await _keep(erd, _state(erd, notDrawn=[{"tableId": erd.model.secret, "selected": True}]))
    ).json()
    reads = erd.model.reads
    reads.tables, reads.domains = {erd.model.view}, {"sales"}
    response = await erd.client.get(f"/admin/favorites/{made['id']}")
    state = response.json()["state"]
    assert [t["tableId"] for t in state["tables"]] == [erd.model.view]
    assert [d["domainId"] for d in state["domains"]] == ["sales"]
    assert state["tickedDomains"] == ["sales"]
    assert state["notDrawn"] == []
    assert state["panel"] is None
    renamed = await erd.client.patch(f"/admin/favorites/{made['id']}", json={"label": "Mine"})
    listed = await erd.client.get("/admin/favorites")
    for answer in (response, renamed, listed):
        assert '"hr"' not in answer.text and "payroll" not in answer.text


async def test_a_ticked_domain_is_kept_by_a_table_read_in_it(erd):
    """A domain outside the caller's reach is listed to it by a table it is served there."""
    erd.model.reads.domains = {"sales"}
    made = (await _keep(erd, _state(erd))).json()
    assert (await _opened(erd, made["id"]))["state"]["tickedDomains"] == ["sales", "hr"]


async def test_a_relationships_panel_the_role_lost_is_left_out(erd):
    panel = {"kind": "relationship", "id": "rel-hr"}
    made = (await _keep(erd, _state(erd, panel=panel), "relationships")).json()
    assert (await _opened(erd, made["id"]))["state"]["panel"] == panel
    erd.model.reads.relationships.clear()
    assert (await _opened(erd, made["id"]))["state"]["panel"] is None


def _entities_view(api) -> dict[str, Any]:
    """The Entities view (REQ-2459): customer expanded and focused, payee collapsed, its panel open."""
    box = {"x": 5.0, "y": 6.0, "w": None, "h": None}
    state = _state(api)
    return {
        **state,
        "options": {**state["options"], "view": "entities"},
        "tables": [
            {"tableId": t, "selected": False, "x": None, "y": None}
            for t in (api.model.view, api.model.secret)
        ],
        "entities": [
            {"name": "customer", "selected": True, "expanded": True, **box},
            {"name": "payee", "selected": False, "expanded": False, **box},
        ],
        "panel": {"kind": "entity", "id": "payee"},
    }


async def test_an_entities_view_opens_as_it_was_kept_less_the_entities_lost_since(erd):
    erd.model.reads.entities = {"customer", "payee"}
    state = _entities_view(erd)
    made = await _keep(erd, state, "entities")
    assert made.status_code == 200, made.text
    path = f"/admin/favorites/{made.json()['id']}"
    assert (await erd.client.get(path)).json()["state"] == state

    erd.model.reads.entities = {"customer"}
    response = await erd.client.get(path)
    opened = response.json()["state"]
    assert [e["name"] for e in opened["entities"]] == ["customer"]
    assert opened["panel"] is None
    assert opened["options"]["view"] == "entities"
    assert "payee" not in response.text


async def test_an_entity_the_caller_does_not_read_is_not_kept(erd):
    erd.model.reads.entities = {"customer"}
    made = (await _keep(erd, _entities_view(erd), "entities")).json()
    erd.model.reads.entities = {"customer", "payee"}
    state = (await _opened(erd, made["id"]))["state"]
    assert [e["name"] for e in state["entities"]] == ["customer"]


async def test_a_diagram_kept_before_the_erd_had_two_views_opens_in_tables(erd):
    made = (await _keep(erd, _state(erd))).json()
    before = _state(erd)
    del before["entities"], before["options"]["view"]
    async with erd.model.db.acquire() as conn:
        await conn.execute_core(
            update(favorites).where(favorites.c.id == made["id"]).values(state=before)
        )
    assert (await _opened(erd, made["id"]))["state"] == _state(erd)


async def test_a_diagram_with_no_table_left_is_unavailable_and_holds_nothing(erd):
    """A table known at the save but not drawn does not keep the diagram open."""
    drawn = [t for t in _state(erd)["tables"] if t["tableId"] == erd.model.secret]
    made = (
        await _keep(
            erd,
            _state(erd, tables=drawn, notDrawn=[{"tableId": erd.model.view, "selected": False}]),
        )
    ).json()
    erd.model.reads.tables = {erd.model.view}
    opened = await _opened(erd, made["id"])
    assert (opened["available"], opened["state"], opened["target"]) == (False, None, None)
    (listed,) = (await erd.client.get("/admin/favorites")).json()["favorites"]
    assert listed["available"] is False


async def test_a_retired_table_is_left_out_of_a_diagram(erd):
    made = (await _keep(erd, _state(erd))).json()
    async with erd.model.db.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == erd.model.secret)
            .values(retired=True)
        )
    state = (await _opened(erd, made["id"]))["state"]
    assert [t["tableId"] for t in state["tables"]] == [erd.model.view]


async def test_a_diagram_keeps_a_known_page_and_a_whole_state(erd):
    state = _state(erd)
    unknown = await _keep(erd, state, "dashboard")
    assert (unknown.status_code, unknown.json()["code"]) == (422, "favorite.target_invalid")
    without = await erd.client.post(
        "/admin/favorites", json={"kind": "diagram", "label": "x", "objectId": "tables"}
    )
    assert (without.status_code, without.json()["code"]) == (422, "favorite.target_invalid")
    on_a_view = await erd.client.post(
        "/admin/favorites",
        json={"kind": "view", "label": "x", "objectId": str(erd.model.view), "state": state},
    )
    assert (on_a_view.status_code, on_a_view.json()["code"]) == (422, "favorite.target_invalid")
    # The state is checked as one document: nothing missing, nothing it does not name (zoom).
    assert (await _keep(erd, {k: v for k, v in state.items() if k != "filter"})).status_code == 422
    assert (await _keep(erd, {**state, "zoom": 2})).status_code == 422
    assert (await erd.client.get("/admin/favorites")).json() == {"favorites": []}


async def test_a_diagram_of_tables_the_caller_does_not_read_is_not_kept(erd):
    erd.model.reads.tables.clear()
    refused = await _keep(erd, _state(erd))
    assert (refused.status_code, refused.json()["code"]) == (404, "favorite.target_not_found")


async def test_another_persons_diagram_is_not_found(erd):
    made = (await _keep(erd, _state(erd))).json()
    erd.caller["user"] = "bob"
    response = await erd.client.get(f"/admin/favorites/{made['id']}")
    assert (response.status_code, response.json()["code"]) == (404, "favorite.not_found")


# --- a diagram: a 2D or 3D graph as it was left (REQ-2425 amended 2026-12-25) ----------------

_GRAPHS = ["ontology", "product-map", "term:5", "p:c360"]


@pytest.fixture
async def graphs(erd):
    """The caller also reads the terms 5 and 6 and the product c360."""
    erd.model.reads.terms = {5, 6}
    erd.model.reads.products = {"c360"}
    return erd


def _graph(**changed: Any) -> dict[str, Any]:
    settings = {
        "preset": "ontology",
        "layers": ["ontology", "columns"],
        "orphans": False,
        "rotate": False,
        "attraction": 1.5,
        "grid": True,
        "layout": "layered",
        "lateral": False,
        "domains": ["sales", "hr"],
        "edgeTypes": None,
        "hiddenStatuses": ["draft"],
        "tags": ["pii"],
        "sensitivities": [],
        "flat": False,
        "depth": "all",
        "includeParameterized": True,
        "includeViews": True,
    }
    return {
        "settings": {**settings, **changed.pop("settings", {})},
        "focus": ["term:5", "p:c360"],
        "search": "",
        "tickedDomains": ["sales", "hr"],
        **changed,
    }


@pytest.mark.parametrize("graph", _GRAPHS)
async def test_a_graph_favorite_opens_with_the_state_it_was_kept_with(graphs, graph):
    made = await _keep(graphs, _graph(), graph)
    assert made.status_code == 200, made.text
    opened = await _opened(graphs, made.json()["id"])
    assert (opened["kind"], opened["objectId"], opened["available"]) == ("diagram", graph, True)
    assert opened["state"] == _graph()


async def test_a_diagram_that_shows_the_same_is_kept_once(graphs):
    """REQ-2425: put back, a diagram stands within a pixel, and its lists come in any order."""
    view, secret = graphs.model.view, graphs.model.secret
    place = {"selected": True, "x": 10.4, "y": 19.8}
    kept = (await _keep(graphs, _state(graphs))).json()["id"]
    same = {
        "tables": [{"tableId": secret, **place}, {"tableId": view, **place}],
        "tickedDomains": ["hr", "sales"],
        # A table added since, and not drawn.
        "notDrawn": [{"tableId": view, "selected": False}],
    }
    assert (await _keep(graphs, _state(graphs, **same))).json()["id"] == kept
    for changed in (
        {"tables": [{"tableId": view, **place, "x": 40.0}, {"tableId": secret, **place}]},
        {"filter": "orders"},
        {"panel": None},
        {"tickedDomains": ["hr"]},
    ):
        assert (await _keep(graphs, _state(graphs, **changed))).json()["id"] != kept, changed
    assert (await _keep(graphs, _state(graphs), "views")).json()["id"] != kept

    graph = (await _keep(graphs, _graph(), "ontology")).json()["id"]
    again = _graph(focus=["p:c360", "term:5"], settings={"layers": ["columns", "ontology"]})
    assert (await _keep(graphs, again, "ontology")).json()["id"] == graph
    other = _graph(settings={"attraction": 1.0})
    assert (await _keep(graphs, other, "ontology")).json()["id"] != graph


async def test_an_erd_and_a_graph_are_listed_together(graphs):
    await _keep(graphs, _state(graphs))
    await _keep(graphs, _graph(), "term:5")
    listed = (await graphs.client.get("/admin/favorites")).json()["favorites"]
    assert [(f["objectId"], f["available"]) for f in listed] == [("tables", True), ("term:5", True)]


async def test_what_a_role_lost_since_the_save_never_comes_back_from_a_graph(graphs):
    made = (await _keep(graphs, _graph(), "ontology")).json()
    reads = graphs.model.reads
    reads.tables, reads.domains, reads.products = {graphs.model.view}, {"sales"}, set()
    response = await graphs.client.get(f"/admin/favorites/{made['id']}")
    state = response.json()["state"]
    assert state == _graph(
        settings={"domains": ["sales"]}, focus=["term:5"], tickedDomains=["sales"]
    )
    assert '"hr"' not in response.text and "c360" not in response.text


async def test_a_graphs_domain_is_kept_by_a_table_read_in_it(graphs):
    graphs.model.reads.domains = set()
    made = (await _keep(graphs, _graph(), "ontology")).json()
    state = (await _opened(graphs, made["id"]))["state"]
    assert (state["settings"]["domains"], state["tickedDomains"]) == (
        ["sales", "hr"],
        ["sales", "hr"],
    )


@pytest.mark.parametrize(
    ("graph", "state", "lost"),
    [
        # What the graph is of, whatever else is read.
        ("term:5", _graph(focus=["term:6"]), {"terms": {6}}),
        ("p:c360", _graph(focus=["term:5"]), {"products": set()}),
        ("ontology", _graph(focus=[]), {"terms": set()}),
        ("product-map", _graph(focus=[]), {"products": set()}),
        # Everything it was narrowed to: left out, the graph would draw the whole model instead.
        ("ontology", _graph(focus=["term:5"]), {"terms": {6}}),
        (
            "ontology",
            _graph(settings={"domains": ["hr"]}, focus=[]),
            {"domains": {"sales"}, "tables": set()},
        ),
    ],
)
async def test_a_graph_with_nothing_left_is_unavailable_and_holds_nothing(
    graphs, graph, state, lost
):
    made = await _keep(graphs, state, graph)
    assert made.status_code == 200, made.text
    for name, left in lost.items():
        setattr(graphs.model.reads, name, left)
    opened = await _opened(graphs, made.json()["id"])
    assert (opened["available"], opened["state"]) == (False, None)
    (listed,) = (await graphs.client.get("/admin/favorites")).json()["favorites"]
    assert listed["available"] is False


async def test_a_graph_narrowed_to_nothing_stays_open(graphs):
    """No focus, and every domain: nothing was chosen, so nothing chosen is lost."""
    state = _graph(settings={"domains": None}, focus=[])
    made = (await _keep(graphs, state, "ontology")).json()
    graphs.model.reads.domains = set()
    graphs.model.reads.tables = set()
    opened = await _opened(graphs, made["id"])
    assert opened["state"] == {**state, "tickedDomains": []}


async def test_a_graph_the_caller_does_not_read_is_not_kept(graphs):
    response = await _keep(graphs, _graph(), "term:7")
    assert (response.status_code, response.json()["code"]) == (404, "favorite.target_not_found")


async def test_a_diagram_keeps_the_state_of_what_it_names(graphs):
    for page, state in (("ontology", _state(graphs)), ("tables", _graph()), ("lineage", _graph())):
        response = await _keep(graphs, state, page)
        assert (response.status_code, response.json()["code"]) == (
            422,
            "favorite.target_invalid",
        ), page


async def test_the_terms_and_products_a_graph_names_are_read_by_the_callers_rights(
    model, monkeypatch
):
    """The rule of every other list of them: the right to the page, and for a term its domains; one
    deleted is read by nobody."""
    rights: set[str] = set()
    async with model.db.acquire() as conn:
        async with conn.transaction():
            await conn.execute_core(insert(domains).values(id="hr"))
            ids = [
                (
                    await conn.execute_core(
                        insert(glossary_terms).values(name=name).returning(glossary_terms.c.id)
                    )
                ).scalar_one()
                for name in ("order", "salary")
            ]
            await conn.execute_core(
                insert(data_products).values(id="c360", name="Customer 360", domain_id="sales")
            )
    scopes = {ids[0]: {"sales"}, ids[1]: {"hr"}}

    async def _term_domains(_conn):
        return scopes

    monkeypatch.setattr("provisa.core.repositories.glossary.term_domains", _term_domains)
    monkeypatch.setattr(favorites_router, "has_right", lambda _request, right: right in rights)
    monkeypatch.setattr("provisa.api.admin.catalog_scope.catalog_scope", lambda _info: None)
    monkeypatch.setattr(
        "provisa.api.admin.read_rights.reader_for_request",
        lambda _request: SimpleNamespace(
            term=lambda within: "sales" in within, metric=lambda _row: False
        ),
    )
    reader = favorites_router._reader(SimpleNamespace())
    async with model.db.acquire() as conn:
        assert (await reader.terms(conn), await reader.products(conn)) == (set(), set())
        rights |= {"glossary_read", "data_product_read"}
        assert (await reader.terms(conn), await reader.products(conn)) == ({ids[0]}, {"c360"})
