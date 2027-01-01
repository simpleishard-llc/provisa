# Copyright (c) 2026 Kenneth Stott
# Canary: e92a40c7-61d3-4f5b-a8b0-7d14c6f3e259
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What belongs to a person is a signed-in person's (REQ-1058): an organization's public visitor, one
identity shared by everyone who presents no credential, is refused with 401 wherever something is
kept for or decided by a person, and two signed-in people never reach each other's. What a visitor
may do stays: reading what the organization published, in a query or in the product catalog."""

# Requirements: REQ-1058, REQ-2176, REQ-2180, REQ-2340, REQ-2411, REQ-2448

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, insert, select

from provisa.api import graph_session
from provisa.api.admin import (
    access_requests_router,
    channels_router,
    creation_requests_router,
    data_product_offers_router,
    product_suggestions_router,
)
from provisa.api.errors import ApiError
from provisa.api.mcp import status as polly_router
from provisa.core import offer_hooks
from provisa.core.schema_org import (
    channels,
    creation_requests,
    data_product_bids,
    data_product_offers,
    data_products,
    domains,
    graph_projections,
    graph_sessions,
    product_suggestions,
)
from tests.unit import org_deployment
from tests.unit.ephemeral_harness import Session
from tests.unit.test_auth_middleware_multitenancy import (  # noqa: F401 (an autouse fixture)
    _no_owner_rewrite,
)
from tests.unit.test_cypher_page_session import _MODEL, _run, _state, dbs, ended  # noqa: F401

pytestmark = pytest.mark.unit

_READS = ["data_product_read", "catalog_read"]
_ROLES = (
    {
        "id": "analyst",
        "description": "Test role.",
        "capabilities": [*_READS, "query_development"],
        "domain_access": ["*"],
    },
    # The most an organization may publish to its visitors, and what the offers page needs.
    {"id": "public", "description": "Visitors.", "capabilities": _READS, "domain_access": ["*"]},
)

_BID = {
    "product_id": "c360",
    "offer_version": 1,
    "terms": {"role_id": "analyst"},
    "purpose": "churn study",
    "hook": "local",
    "payload": {},
}


@pytest.fixture
async def served(control_plane, monkeypatch):
    """Two organizations; birch holds product c360 of domain sales, a bid of ada's and one of
    bob's for it, and a column request of ada's declined as too broad."""
    served = await org_deployment.serve(
        control_plane,
        monkeypatch,
        access_requests_router.router,
        channels_router.router,
        creation_requests_router.router,
        data_product_offers_router.router,
        polly_router.router,
        product_suggestions_router.router,
        roles=_ROLES,
    )
    async with served.stores["birch"].acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales"))
        await conn.execute_core(
            insert(data_products).values(id="c360", domain_id="sales", name="C360")
        )
        for person in ("ada", "bob"):
            await conn.execute_core(
                insert(data_product_bids).values(
                    request_id=f"bid-{person}", requester=person, **_BID
                )
            )
            await conn.execute_core(
                insert(product_suggestions).values(
                    domain_id="sales", suggested_by=person, reason=person, recipients=[]
                )
            )
    return served


async def _count(served: SimpleNamespace, table: Any) -> int:
    async with served.stores["birch"].acquire() as conn:
        return (await conn.execute_core(select(func.count()).select_from(table))).scalar_one()


_CHANNEL = "channel.sign_in_required"
_SUGGEST = "product_suggestion.sign_in_required"
_ACCESS = "access_request.sign_in_required"
_OFFER = "data_product.bid.sign_in_required"
_REASON = {"reason": "not mine"}

# The one kind of request the queue takes directly.
_REQUEST = {
    "request_type": "relationship",
    "payload": {
        "id": "order-customer",
        "source_table_id": "orders",
        "source_column": "customer_id",
        "target_table_id": "customers",
        "target_column": "id",
        "cardinality": "many-to-one",
    },
}

_REFUSED = [
    ("GET", "/admin/channels", None, _CHANNEL),
    ("POST", "/admin/channels", {"name": "q4"}, _CHANNEL),
    ("POST", "/admin/channels/invitations/1/accept", None, _CHANNEL),
    ("POST", "/admin/channels/invitations/1/decline", None, _CHANNEL),
    ("POST", "/admin/channels/q4/invitations", {"people": ["ada"]}, _CHANNEL),
    ("DELETE", "/admin/channels/q4/members/ada", None, _CHANNEL),
    ("POST", "/admin/channels/q4/archive", None, _CHANNEL),
    ("POST", "/admin/channels/q4/unarchive", None, _CHANNEL),
    ("POST", "/admin/channels/q4/posts", {"question": "how many", "sql": "SELECT 1"}, _CHANNEL),
    ("GET", "/admin/channels/q4/posts", None, _CHANNEL),
    (
        "POST",
        "/admin/product-suggestions",
        {"domain_id": "sales", "tables": ["orders"], "reason": "churn"},
        _SUGGEST,
    ),
    ("POST", "/admin/product-suggestions/1/outcome", {"outcome": "declined", **_REASON}, _SUGGEST),
    ("GET", "/admin/product-suggestions?domain_id=sales&table_name=orders", None, _SUGGEST),
    ("POST", "/admin/access-requests", {"reason": "reports", "new_role": "reader"}, _ACCESS),
    ("GET", "/admin/access-requests/draft?request_id=1", None, _ACCESS),
    ("GET", "/admin/access-requests/draft?bid_id=1", None, _ACCESS),
    ("GET", "/admin/data-products/c360/bids", None, _OFFER),
    (
        "POST",
        "/admin/data-products/c360/offers/1/bids",
        {"purpose": "churn", "consumer_kind": "person", "agreed": True},
        _OFFER,
    ),
    ("POST", "/admin/data-products/c360/bids/1/withdraw", _REASON, _OFFER),
    ("POST", "/admin/data-products/c360/bids/1/cancel", _REASON, _OFFER),
    (
        "POST",
        "/admin/creation-requests/",
        _REQUEST,
        "auth.authentication_required",
    ),
]


@pytest.mark.parametrize(
    ("method", "path", "body", "code"), _REFUSED, ids=[f"{m} {p}" for m, p, _, _ in _REFUSED]
)
async def test_a_public_visitor_is_refused_what_belongs_to_a_person(
    served, method, path, body, code
):
    before = [await _count(served, t) for t in (channels, creation_requests, data_product_bids)]
    response = await served.ask(method, path, user=None, org="birch", json=body)
    assert (response.status_code, response.json().get("code")) == (401, code), response.text
    after = [await _count(served, t) for t in (channels, creation_requests, data_product_bids)]
    assert after == before


@pytest.mark.parametrize("path", ["mine", "counts"])
async def test_a_public_visitor_has_no_suggestions(served, path):
    """The Tables page asks for both unconditionally: one who is not signed in is answered none."""
    async with served.stores["birch"].acquire() as conn:
        await conn.execute_core(
            insert(product_suggestions).values(
                domain_id="sales", suggested_by="public:birch", reason="x", recipients=[]
            )
        )
    response = await served.ask("GET", f"/admin/product-suggestions/{path}", user=None, org="birch")
    assert (response.status_code, response.json()) == (200, [])


async def test_a_public_visitor_reads_the_offers_the_organization_published(served):
    """REQ-1058: the visitor's read rights stay as they were."""
    response = await served.ask("GET", "/admin/data-products/c360/offers", user=None, org="birch")
    assert (response.status_code, response.json()) == (200, {"offers": []})


@pytest.mark.parametrize("path", ["/admin/mcp/chat", "/admin/mcp/call-command"])
async def test_a_public_visitor_holds_no_right_to_ask_polly(served, path):
    response = await served.ask("POST", path, user=None, org="birch", json={"messages": []})
    assert response.status_code == 403, response.text


async def test_two_people_have_their_own_channels(served):
    made = await served.ask(
        "POST", "/admin/channels", user="ada", org="birch", json={"name": "q4-review"}
    )
    assert made.status_code == 200, made.text
    mine = (await served.ask("GET", "/admin/channels", user="ada", org="birch")).json()
    assert [c["owner"] for c in mine["channels"]] == ["ada"]
    theirs = (await served.ask("GET", "/admin/channels", user="bob", org="birch")).json()
    assert theirs["channels"] == []
    read = await served.ask("GET", "/admin/channels/q4-review/posts", user="bob", org="birch")
    assert read.status_code == 404


async def test_two_people_read_their_own_suggestions_and_bids(served):
    for person in ("ada", "bob"):
        mine = await served.ask("GET", "/admin/product-suggestions/mine", user=person, org="birch")
        assert [s["reason"] for s in mine.json()] == [person], mine.text
        bids = await served.ask("GET", "/admin/data-products/c360/bids", user=person, org="birch")
        assert [b["requester"] for b in bids.json()] == [person], bids.text


async def test_a_bid_is_sent_and_read_back_with_its_purpose(served, monkeypatch):
    """REQ-2180 (amended 2026-11-14, A BID STATES A PURPOSE): ``purpose`` in the API and the
    request the hook is posted; ``reason`` is no name for it."""
    posted: list[dict] = []

    async def deliver(_target, body):
        posted.append(dict(body))

    target = offer_hooks.HookTarget(url="https://itsm.example.com/in", secret="s")
    monkeypatch.setattr(offer_hooks, "target_of", lambda _config: target)
    monkeypatch.setattr(offer_hooks, "deliver", deliver)
    async with served.stores["birch"].acquire() as conn:
        offer_id = await conn.insert_returning(
            data_product_offers, {"product_id": "c360", "name": "o", "role_id": "analyst"}, "id"
        )
    path = f"/admin/data-products/c360/offers/{offer_id}/bids"
    form = {"consumer_kind": "person", "agreed": True}
    refused = await served.ask("POST", path, user="ada", org="birch", json={**form, "reason": "x"})
    assert refused.status_code == 422, refused.text
    made = await served.ask("POST", path, user="ada", org="birch", json={**form, "purpose": "x"})
    assert made.status_code == 200, made.text
    assert (made.json()["purpose"], made.json()["reason"]) == ("x", None)
    (sent,) = posted
    assert (sent["kind"], sent["purpose"]) == ("bid", "x")
    assert "reason" not in sent


async def test_a_person_is_given_no_draft_of_another_persons_request(served):
    async with served.stores["birch"].acquire() as conn:
        made = await conn.execute_core(
            insert(creation_requests)
            .values(
                request_type="columns",
                capability="domain_steward",
                requested_by="ada",
                status="rejected",
                rejection_reason="other",
                payload={},
            )
            .returning(creation_requests.c.id)
        )
        request_id = made.scalar_one()
    path = f"/admin/access-requests/draft?request_id={request_id}"
    theirs = await served.ask("GET", path, user="bob", org="birch")
    assert (theirs.status_code, theirs.json()["code"]) == (404, "access_request.not_found")
    mine = await served.ask("GET", path, user="ada", org="birch")
    assert mine.json().get("code") != "access_request.not_found", mine.text


async def test_a_request_a_signed_in_person_raises_is_theirs(served):
    # A request's notice goes by email where the deployment has a provider; this one has none.
    served.state.config = SimpleNamespace(mail=SimpleNamespace(provider=None))
    made = await served.ask(
        "POST",
        "/admin/creation-requests/",
        user="ada",
        org="birch",
        json=_REQUEST,
    )
    assert made.status_code == 200, made.text
    for person, listed in (("ada", 1), ("bob", 0)):
        mine = await served.ask("GET", "/admin/creation-requests/", user=person, org="birch")
        assert len(mine.json()) == listed, mine.text


# --- the graph session (REQ-2176), one per person on every client ---------------------------------

_VISITOR = "public:birch"


async def _kept_graphs(dbs) -> int:  # noqa: F811
    async with dbs[1].acquire() as conn:
        held = (await conn.execute_core(select(graph_sessions))).fetchall()
        projected = (await conn.execute_core(select(graph_projections.c.name))).fetchall()
    return sum(len(r.tables) for r in held) + len(projected)


async def test_a_public_visitor_reads_a_graph_and_keeps_nothing_in_a_session(
    dbs,  # noqa: F811
    monkeypatch,
):
    h = Session(monkeypatch, _MODEL)
    state = _state(dbs, h)
    names, _ = await _run(
        state, h, "MATCH (p:Person) RETURN p.name AS name ORDER BY name", user=_VISITOR
    )
    assert names == [{"name": "Ada"}, {"name": "Bo"}]
    with pytest.raises(ApiError) as refused:
        await _run(state, h, "CREATE (:Note {text: 'left here'})", user=_VISITOR)
    assert (refused.value.status_code, refused.value.code) == (401, "auth.authentication_required")
    assert await _kept_graphs(dbs) == 0


async def test_a_public_visitor_clears_no_session(dbs, ended):  # noqa: F811
    with pytest.raises(ApiError) as refused:
        await graph_session.clear(_state(dbs), _VISITOR)
    assert refused.value.status_code == 401


async def test_a_public_visitor_projects_no_graph(dbs):  # noqa: F811
    """A projection is made by a CALL that reads, and is kept for the session's person."""
    import networkx as nx

    from provisa.graph_analytics import catalog
    from tests.unit.gds_graphs import compiled_graph

    state = _state(dbs)
    held = catalog.Projection("g", compiled_graph(nx.MultiDiGraph()), {}, {}, {})
    async with graph_session.session_for(state, _VISITOR, ["analyst"], writes=False):
        with pytest.raises(ApiError) as refused:
            await catalog.add(state, held)
    assert refused.value.status_code == 401
    async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
        await catalog.add(state, held)
        assert await catalog.names(state) == ["g"]
    async with graph_session.session_for(state, "bob", ["analyst"], writes=False):
        assert await catalog.names(state) == []
