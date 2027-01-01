# Copyright (c) 2026 Kenneth Stott
# Canary: 63547ea2-3d2f-487b-af31-0b071b674fb1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2340: one form sends a role request and column requests. The role request goes to the
holders of user_management and, accepted, creates the role and assigns it; each column request is
held until then, and goes to the data steward of its domain. Against a real tenant DB, through the
REST handlers the UI calls."""

# Requirements: REQ-2340, REQ-2180

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.api.admin import access_requests as access
from provisa.api.admin import access_requests_router as router
from provisa.api.admin import creation_requests_router as queue
from provisa.api.admin import data_product_offers_router as offers_router
from provisa.api.errors import ApiError
from provisa.api.org_runtime import OrgRuntime
from provisa.core import offer_contracts, offer_hooks
from provisa.core.repositories import data_product_offer as offers
from provisa.core.repositories import role as role_repo
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.core.schema_org import (
    data_product_bids,
    data_product_offers,
    data_products,
    domains,
    registered_tables,
    roles,
    sources,
    table_columns,
    user_directory,
    user_role_assignments,
)
from provisa.entitlements import store
from provisa.entitlements.owners import set_domain_stewards
from provisa.entitlements.runtime import entitlements_scope

pytestmark = pytest.mark.unit

#: bea holds only Data buyer; ben stewards sales, sam ops2; una manages the org's people.
BEA, BEN, SAM, UNA = "bea", "ben", "sam", "una"
_ROLES: dict[str, tuple[list[str], list[str]]] = {
    "data_buyer": (["data_product_read"], ["hr"]),
    "stewards": (["domain_steward"], ["*"]),
    "people": (["user_management"], ["*"]),
    "explorer": (["usage"], ["*"]),
}
_HOLDS = {BEA: "data_buyer", BEN: "stewards", SAM: "stewards", UNA: "people"}

#: id, domain, table, its columns with their scopes
_TABLES: tuple[tuple[int, str, str, dict[str, str]], ...] = (
    (1, "sales", "orders", {"id": "listed", "amount": "listed", "margin": "domain"}),
    (2, "ops2", "jobs", {"id": "listed"}),
    (3, "lone", "strays", {"id": "listed"}),
)


class _Admin:
    """The platform store: the org joins no one by rule, and settles no setting of its own."""

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _stmt: Any) -> Any:
        return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [], scalar=lambda: None)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    def send(self, message: Any) -> None:
        self.sent.append(message)


@pytest.fixture
def acme():
    """The org the requests are made in, its runtime bound; what patches that runtime."""
    patch = pytest.MonkeyPatch()
    patch.setitem(appmod.state.org_registry._runtimes, "acme", OrgRuntime(org_id="acme"))
    token = set_current_org("acme")
    yield patch
    patch.undo()
    reset_current_org(token)


@pytest.fixture
async def db(acme, control_plane):
    org = control_plane.org()
    async with org.acquire() as conn:
        for domain_id in ("sales", "ops2", "lone", "hr"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for tid, domain_id, name, columns in _TABLES:
            await conn.execute_core(
                insert(registered_tables).values(
                    id=tid,
                    source_id="pg",
                    domain_id=domain_id,
                    schema_name="public",
                    table_name=name,
                )
            )
            for column, scope in columns.items():
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=tid, column_name=column, data_type="integer", scope=scope
                    )
                )
        for role_id, (capabilities, reach) in _ROLES.items():
            await conn.execute_core(
                insert(roles).values(
                    id=role_id, capabilities=capabilities, domain_access=reach, parents=[]
                )
            )
        for user, role_id in _HOLDS.items():
            await conn.execute_core(
                insert(user_role_assignments).values(user_id=user, role_id=role_id, domain_id="*")
            )
            await conn.execute_core(
                insert(user_directory).values(user_id=user, email=f"{user}@example.com")
            )
        async with conn.transaction():
            await set_domain_stewards(conn, "sales", [BEN], set_by="root")
            await set_domain_stewards(conn, "ops2", [SAM], set_by="root")
        held = await store.load_held(conn)

    async def rebuild(*_args: Any, **_kwargs: Any) -> bool:
        async with org.acquire() as conn:
            appmod.state.roles = {r["id"]: r for r in await role_repo.list_all(conn)}
        return True

    for name, value in {
        "model_db": org,
        "names_table": None,
        "held_entitlements": held,
        "idp_entitlements": {},
        "role_owner_rows": {},
        "auth_config": {"provider": "simple", "assignments_source": "provisa"},
        "admin_db": _Admin(),
        "config": SimpleNamespace(
            mail=SimpleNamespace(provider="smtp", base_url="https://provisa.example.com")
        ),
    }.items():
        acme.setattr(appmod.state, name, value, raising=False)
    acme.setattr(appmod.state, "roles", {}, raising=False)
    acme.setattr(appmod, "_rebuild_schemas", rebuild)
    await rebuild()
    return org


@pytest.fixture(autouse=True)
def mailer(monkeypatch) -> _Sender:
    sender = _Sender()
    monkeypatch.setattr("provisa.core.mail.email_sender", lambda _cfg: sender)

    async def record(_db: Any, _attempt: Any) -> None:
        return None

    monkeypatch.setattr("provisa.core.mail_stats.record", record)
    return sender


async def _as(user_id: str) -> Any:
    """``user_id``'s request, acting as every role they hold now."""
    async with appmod.state.model_db.acquire() as conn:
        identity = await offers_router.principal_identity(conn, appmod.state, user_id)
    return SimpleNamespace(
        state=SimpleNamespace(identity=identity, active_org_id="acme", role=None),
        headers={},
        method="POST",
        url=SimpleNamespace(path="/admin/access-requests"),
    )


async def _call(user_id: str, handler: Any, *args: Any) -> Any:
    request = await _as(user_id)
    with entitlements_scope(request.state.identity):
        return await handler(*args, request)


def _col(column: str, table: str = "orders", domain: str = "sales") -> dict[str, str]:
    return {"domain_id": domain, "table_name": table, "column_name": column}


_WANTED = [_col("id"), _col("amount"), _col("id", "jobs", "ops2")]


async def _ask(user_id: str = BEA, **form: Any) -> list[dict]:
    return await _call(
        user_id,
        router.raise_access_requests,
        router.AccessRequestBody(**{"reason": "churn study", **form}),
    )


async def _with_new_role(columns: list[dict] = _WANTED) -> list[dict]:
    return await _ask(new_role="churn", columns=columns)


async def _list(request: Any) -> list[dict]:
    return await queue.list_requests(request, status=None, request_type=None)


async def _listed(user_id: str) -> dict[int, dict]:
    return {r["id"]: r for r in await _call(user_id, _list)}


async def _statuses(db) -> dict[int, tuple[str, str | None]]:
    async with db.acquire() as conn:
        rows = await conn.execute_core(select(access.creation_requests))
        return {r.id: (r.status, r.rejection_reason) for r in rows.fetchall()}


async def _readers(db) -> dict[tuple[int, str], list[str]]:
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(
                table_columns.c.table_id, table_columns.c.column_name, table_columns.c.visible_to
            )
        )
        return {(r.table_id, r.column_name): r.visible_to for r in rows.fetchall() if r.visible_to}


async def _assigned(db, user_id: str) -> set[str]:
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(user_role_assignments.c.role_id).where(
                user_role_assignments.c.user_id == user_id
            )
        )
        return {r.role_id for r in rows.fetchall()}


# -- the form --------------------------------------------------------------------------------------


async def test_one_form_raises_a_role_request_and_a_held_column_request_per_domain(db, mailer):
    role, sales, ops2 = await _with_new_role()
    assert (role["request_type"], role["status"]) == ("role", "pending")
    assert role["payload"]["name"] == "churn"
    assert [m["id"] for m in role["addressed_members"]] == [UNA]
    for held, domain, steward in ((sales, "sales", BEN), (ops2, "ops2", SAM)):
        assert (held["request_type"], held["status"]) == ("columns", "held")
        assert (held["waits_on"], held["payload"]["domain_id"]) == (role["id"], domain)
        # It names no role until the role is approved.
        assert held["payload"]["roles"] == []
        assert [m["id"] for m in held["addressed_members"]] == [steward]
    assert [m.to for m in mailer.sent] == ["una@example.com"]
    assert await _assigned(db, BEA) == {"data_buyer"}


async def test_a_held_request_is_decided_by_no_one_and_listed_to_its_requester_alone(db):
    _, sales, _ = await _with_new_role()
    assert sales["id"] not in await _listed(BEN)
    mine = (await _listed(BEA))[sales["id"]]
    assert (mine["can_decide"], mine["can_withdraw"]) == (False, True)
    with pytest.raises(HTTPException) as refused:
        await _call(BEN, queue.approve, sales["id"])
    assert refused.value.status_code == 409


async def test_the_accepted_role_is_created_assigned_and_grants_no_column(db):
    role, *_ = await _with_new_role()
    await _call(UNA, queue.approve, role["id"])
    assert await _assigned(db, BEA) == {"data_buyer", "churn"}
    assert appmod.state.roles["churn"]["capabilities"] == ["usage"]
    assert appmod.state.roles["churn"]["parents"] == []
    assert await _readers(db) == {}


async def test_the_accepted_role_releases_each_column_request_to_its_domains_steward(db, mailer):
    role, sales, ops2 = await _with_new_role()
    mailer.sent.clear()
    await _call(UNA, queue.approve, role["id"])
    assert sorted(m.to for m in mailer.sent) == [
        "bea@example.com",
        "ben@example.com",
        "sam@example.com",
    ]
    ben, sam = await _listed(BEN), await _listed(SAM)
    assert (ben[sales["id"]]["status"], ben[sales["id"]]["can_decide"]) == ("pending", True)
    assert ben[sales["id"]]["payload"]["roles"] == ["churn"]
    assert (ops2["id"] in ben, sales["id"] in sam) == (False, False)


async def test_the_steward_accepts_and_the_role_reads_exactly_the_columns_asked_for(db):
    role, sales, ops2 = await _with_new_role()
    await _call(UNA, queue.approve, role["id"])
    with pytest.raises(HTTPException) as refused:  # the steward of another domain
        await _call(SAM, queue.approve, sales["id"])
    assert refused.value.status_code == 403
    await _call(BEN, queue.approve, sales["id"])
    assert await _readers(db) == {(1, "id"): ["churn"], (1, "amount"): ["churn"]}
    await _call(SAM, queue.reject, ops2["id"], queue.RejectBody(reason="not for churn"))
    assert await _readers(db) == {(1, "id"): ["churn"], (1, "amount"): ["churn"]}
    mine = await _listed(BEA)
    assert [mine[r["id"]]["status"] for r in (role, sales, ops2)] == [
        "executed",
        "executed",
        "rejected",
    ]
    assert mine[ops2["id"]]["rejection_reason"] == "not for churn"


async def test_a_declined_role_ends_the_column_requests_held_on_it(db):
    role, sales, ops2 = await _with_new_role()
    await _call(UNA, queue.reject, role["id"], queue.RejectBody(reason="use explorer"))
    assert await _statuses(db) == {
        role["id"]: ("rejected", "use explorer"),
        sales["id"]: ("rejected", access.ROLE_DECLINED),
        ops2["id"]: ("rejected", access.ROLE_DECLINED),
    }
    assert "churn" not in appmod.state.roles


async def test_its_requester_may_withdraw_a_request_and_a_role_takes_its_column_requests(db):
    role, sales, ops2 = await _with_new_role()
    await _call(BEA, queue.reject, ops2["id"], queue.RejectBody(reason="withdrawn"))
    await _call(BEA, queue.reject, role["id"], queue.RejectBody(reason="withdrawn"))
    assert {s for s in (await _statuses(db)).values()} == {("rejected", access.WITHDRAWN)}
    assert len(await _statuses(db)) == 3
    assert sales["id"] in await _statuses(db)


async def test_columns_asked_for_a_role_held_go_straight_to_the_steward(db):
    (asked,) = await _ask(UNA, roles=["people"], columns=[_col("id")])
    assert (asked["status"], asked["payload"]["roles"]) == ("pending", ["people"])
    await _call(BEN, queue.approve, asked["id"])
    assert await _readers(db) == {(1, "id"): ["people"]}


@pytest.mark.parametrize(
    ("form", "code"),
    [
        ({"new_role": "churn", "reason": " "}, "reason_required"),
        ({"columns": [_col("id")]}, "roles_required"),
        ({"new_role": "churn", "roles": ["data_buyer"]}, "roles_required"),
        ({"roles": ["data_buyer"]}, "columns_required"),
        ({"roles": ["explorer"], "columns": [_col("id")]}, "role_not_held"),
        ({"roles": ["data_buyer"], "columns": [_col("id")]}, "role_outside_domain"),
        ({"new_role": "explorer"}, "role_name_taken"),
        ({"new_role": "churn:sales"}, "role_name_invalid"),
        ({"new_role": "churn", "columns": [_col("margin")]}, "column_not_listed"),
        ({"new_role": "churn", "columns": [_col("id", "strays", "lone")]}, "no_steward"),
    ],
)
async def test_a_form_that_asks_wrong_is_refused_by_name_and_raises_nothing(db, form, code):
    with pytest.raises(ApiError) as refused:
        await _ask(**form)
    assert refused.value.code == f"access_request.{code}"
    assert await _statuses(db) == {}


async def test_an_anonymous_caller_asks_for_nothing(db):
    request = SimpleNamespace(state=SimpleNamespace(identity=None), headers={})
    with pytest.raises(ApiError) as refused:
        await router.raise_access_requests(
            router.AccessRequestBody(reason="r", new_role="churn"),
            request,  # type: ignore[arg-type]
        )
    assert refused.value.status_code == 401


async def test_a_request_is_declined_only_with_a_reason(db):
    role, *_ = await _with_new_role()
    with pytest.raises(ApiError) as refused:
        await _call(UNA, queue.reject, role["id"], queue.RejectBody(reason="  "))
    assert refused.value.code == "access_request.reason_required"


async def test_a_column_retired_since_is_refused_by_name_and_the_request_stays_pending(db):
    (asked,) = await _ask(UNA, roles=["people"], columns=[_col("id")])
    async with db.acquire() as conn:
        await conn.execute_core(
            update(table_columns).where(table_columns.c.table_id == 1).values(retired=True)
        )
    with pytest.raises(ApiError) as refused:
        await _call(BEN, queue.approve, asked["id"])
    assert refused.value.code == "access_request.columns_gone"
    assert (await _statuses(db))[asked["id"]] == ("pending", None)


async def test_a_sensitive_column_needs_the_right_to_reveal_one(db, monkeypatch):
    async def sensitive(_conn: Any, _table_id: int) -> frozenset[str]:
        return frozenset({"amount"})

    monkeypatch.setattr("provisa.security.sensitive.sensitive_columns", sensitive)
    (asked,) = await _ask(UNA, roles=["people"], columns=[_col("id"), _col("amount")])
    with pytest.raises(ApiError) as refused:
        await _call(BEN, queue.approve, asked["id"])
    assert refused.value.code == "access_request.sensitive_columns"
    assert await _readers(db) == {}


# -- too broad -------------------------------------------------------------------------------------


async def test_the_steward_sees_how_far_the_role_reaches(db):
    appmod.state.auth_config["role_mapping"] = [
        {"claim": "groups", "type": "contains", "value": "people-team", "role": "people"}
    ]
    (asked,) = await _ask(UNA, roles=["people"], columns=[_col("id")])
    (breadth,) = (await _listed(BEN))[asked["id"]]["breadth"]
    assert breadth == {
        "role_id": "people",
        "holders": [UNA],
        "count": 1,
        "rules": [{"kind": "claim", "claim": "groups", "value": "people-team"}],
    }
    assert (await _listed(UNA))[asked["id"]]["breadth"] == []


async def test_declined_as_too_broad_offers_a_role_request_prefilled_from_it(db):
    (asked,) = await _ask(UNA, roles=["people"], columns=[_col("id"), _col("amount")])
    await _call(BEN, queue.reject, asked["id"], queue.RejectBody(reason=access.ROLE_TOO_BROAD))
    draft = await router.narrower_role_draft(await _as(UNA), request_id=asked["id"])
    assert draft == {
        "new_role": "people_sales",
        "reason": "churn study",
        "columns": [_col("id"), _col("amount")],
    }
    role, columns = await _ask(UNA, **draft)
    assert (role["request_type"], columns["status"]) == ("role", "held")
    with pytest.raises(ApiError) as refused:  # only its requester is offered it
        await router.narrower_role_draft(await _as(BEA), request_id=asked["id"])
    assert refused.value.code == "access_request.not_found"


async def test_a_request_declined_for_another_reason_offers_no_narrower_role(db):
    (asked,) = await _ask(UNA, roles=["people"], columns=[_col("id")])
    await _call(BEN, queue.reject, asked["id"], queue.RejectBody(reason="no"))
    with pytest.raises(ApiError) as refused:
        await router.narrower_role_draft(await _as(UNA), request_id=asked["id"])
    assert refused.value.code == "access_request.not_too_broad"


async def _bid(conn: Any, status: str, why: str | None) -> int:
    """Bea's bid on the sales product, whose offer's contract states orders.id alone."""
    await conn.execute_core(insert(data_products).values(id="c360", domain_id="sales", name="C360"))
    offer = await conn.execute_core(
        insert(data_product_offers)
        .values(product_id="c360", name="default", role_id="people")
        .returning(data_product_offers.c.id)
    )
    offer_id = offer.scalar()
    stored = await offers.get_offer(conn, offer_id)
    assert stored is not None
    terms = offer_contracts.terms(
        offers.as_offer(stored),
        [offer_contracts.SeenColumn("id", "integer")],
        row_rules=[],
        sample_views=[],
        checks=[],
        profiles=[],
    )
    at = datetime(2026, 12, 11, tzinfo=UTC)
    await offers.store_contracts(conn, offer_id, {1: offer_contracts.recorded(None, terms, at=at)})
    bid = await conn.execute_core(
        insert(data_product_bids)
        .values(
            request_id="bid-1",
            product_id="c360",
            offer_id=offer_id,
            offer_version=1,
            terms={"role_id": "people"},
            requester=BEA,
            purpose="churn study",
            hook="provisa",
            payload={},
            status=status,
            decline_reason=why,
        )
        .returning(data_product_bids.c.id)
    )
    return bid.scalar()


async def test_a_products_owner_sees_how_far_the_role_a_bid_asks_for_reaches(db, monkeypatch):
    async with db.acquire() as conn:
        await _bid(conn, "pending", None)
    owns = {"now": True}
    monkeypatch.setattr(offers_router, "_is_owner", lambda *_args: owns["now"])
    (seen,) = await _call(BEA, offers_router.list_bids, "c360")
    assert (seen["breadth"]["role_id"], seen["breadth"]["holders"]) == ("people", [UNA])
    owns["now"] = False  # the bidder reads their own bid, and not who holds the role
    (own,) = await _call(BEA, offers_router.list_bids, "c360")
    assert own["breadth"] is None


async def test_a_bid_declined_as_too_broad_offers_a_role_request_for_the_offers_columns(db):
    async with db.acquire() as conn:
        bid_id = await _bid(conn, "declined", access.ROLE_TOO_BROAD)
    draft = await router.narrower_role_draft(await _as(BEA), bid_id=bid_id)
    assert draft == {"new_role": "people_c360", "reason": "churn study", "columns": [_col("id")]}
    with pytest.raises(ApiError) as refused:  # only its bidder is offered it
        await router.narrower_role_draft(await _as(UNA), bid_id=bid_id)
    assert refused.value.code == "access_request.not_found"


# -- the request hook ------------------------------------------------------------------------------


@pytest.fixture
def hook(monkeypatch) -> list[dict]:
    """The org's outbound request hook, and what was posted to it."""
    posted: list[dict] = []
    target = offer_hooks.HookTarget(url="https://itsm.example.com/in", secret="s")

    async def deliver(_target: Any, body: Any) -> None:
        posted.append(dict(body))

    monkeypatch.setattr(offer_hooks, "target_of", lambda _config: target)
    monkeypatch.setattr(offer_hooks, "deliver", deliver)
    return posted


async def _decided(request_id: str, outcome: str, decider: str, reason: str | None = None) -> dict:
    """An external system's signed decision, past the signature check."""
    body = offers_router.DecisionBody(
        request_id=request_id,
        outcome=outcome,  # type: ignore[arg-type]
        decider=decider,
        decided_at="2026-12-11T12:00:00Z",  # type: ignore[arg-type]
        reason=reason,
    )
    raw = json.dumps({}).encode()
    request = SimpleNamespace(state=SimpleNamespace(identity=None, active_org_id="acme"))
    return await offers_router._decide_signed(body, raw, "sig", request)  # type: ignore[arg-type]


async def test_the_role_request_is_posted_to_the_hook_and_its_columns_once_released(
    db, hook, monkeypatch
):
    monkeypatch.setattr(offer_hooks, "verified", lambda *_args: True)
    role, sales, ops2 = await _with_new_role()
    assert [(p["id"], p["kind"], p["requester"]) for p in hook] == [
        (role["request_id"], "role", BEA)
    ]
    assert hook[0]["role"]["name"] == "churn"
    await _decided(role["request_id"], "accepted", UNA)
    assert await _assigned(db, BEA) == {"data_buyer", "churn"}
    assert [(p["id"], p["domain"], p["roles"]) for p in hook[1:]] == [
        (sales["request_id"], "sales", ["churn"]),
        (ops2["request_id"], "ops2", ["churn"]),
    ]
    assert hook[1]["columns"] == ["sales.orders.id", "sales.orders.amount"]
    # The decider holds no right over the domain: refused, and nothing is granted.
    with pytest.raises(HTTPException) as refused:
        await _decided(sales["request_id"], "accepted", SAM)
    assert refused.value.status_code == 403
    await _decided(sales["request_id"], "accepted", BEN)
    again = await _decided(sales["request_id"], "accepted", BEN)
    assert again["status"] == "executed"
    assert await _readers(db) == {(1, "id"): ["churn"], (1, "amount"): ["churn"]}
    await _decided(ops2["request_id"], "declined", SAM, "no")
    assert (await _statuses(db))[ops2["id"]] == ("rejected", "no")


async def test_a_signed_decision_naming_the_anonymous_caller_decides_nothing(db, hook, monkeypatch):
    monkeypatch.setattr(offer_hooks, "verified", lambda *_args: True)
    role, *_ = await _with_new_role([])
    with pytest.raises(ApiError) as refused:
        await _decided(role["request_id"], "accepted", "anonymous")
    assert refused.value.code == "access_request.decider_unknown"
    assert (await _statuses(db))[role["id"]] == ("pending", None)


async def test_a_hook_that_cannot_be_reached_raises_no_request(db, hook, monkeypatch):
    async def down(_target: Any, _body: Any) -> None:
        raise offer_hooks.HookFailed("no answer")

    monkeypatch.setattr(offer_hooks, "deliver", down)
    with pytest.raises(ApiError) as refused:
        await _with_new_role()
    assert refused.value.status_code == 502
    assert await _statuses(db) == {}


async def test_where_an_identity_provider_holds_access_an_accepted_role_is_only_recorded(db, hook):
    appmod.state.auth_config["assignments_source"] = "claims"
    appmod.state.auth_config["role_mapping"] = []
    async with db.acquire() as conn:
        held = offer_hooks.held_by_idp(appmod.state.auth_config)
        assert held
        await conn.execute_core(
            insert(access.user_idp_roles).values(user_id=UNA, role_id="people", domain_id="*")
        )
    role, *_ = await _with_new_role([])
    await _call(UNA, queue.approve, role["id"])
    assert (await _statuses(db))[role["id"]] == ("executed", None)
    assert "churn" not in appmod.state.roles
    assert await _assigned(db, BEA) == {"data_buyer"}


async def test_where_an_identity_provider_holds_access_and_there_is_no_hook_none_is_raised(db):
    appmod.state.auth_config["assignments_source"] = "claims"
    with pytest.raises(ApiError) as refused:
        await _with_new_role([])
    assert refused.value.code == "access_request.no_request_hook"
    assert await _statuses(db) == {}
