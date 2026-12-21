# Copyright (c) 2026 Kenneth Stott
# Canary: 5e8d2b17-4c63-4a90-8f1e-7b3a9c6d0e24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2180 (amended 2026-11-11, AN OFFER'S ROLE IS ONE ITS OWNER MAY GRANT; OFFERS; REQUESTS GO
THROUGH HOOKS): who decides a bid, who may put a role in an offer or decide a request, and the
columns an offer's contract states, as the offers router asks them."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api import offer_derivation
from provisa.api.admin import data_product_offers_router as router
from provisa.entitlements.lists import HeldEntitlements, HeldList
from provisa.entitlements.runtime import entitlements_scope


def _request(user_id: str = "anonymous", role: str = "") -> Any:
    return SimpleNamespace(
        state=SimpleNamespace(identity=SimpleNamespace(user_id=user_id), role=role)
    )


def _state(**more):
    return SimpleNamespace(
        roles={"viewer": {"capabilities": []}, "owner": {"capabilities": []}},
        role_chains={"steward": ["steward", "owner"], "owner": ["owner"], "viewer": ["viewer"]},
        meta_roles={"meta:viewer+steward": ["viewer", "steward"]},
        role_owner_rows={},
        **more,
    )


#: REQ-2219 (amended 2026-11-23): pam's data_product_owner row on ``owner`` names the product; sam's
#: role holds the capability with no row; ``steward`` holds it too, and pam holds no row on it.
_OWNED = HeldEntitlements(
    lists=(HeldList("owner", "data_products", ("pets.dp",), capability="data_product_owner"),)
)


def _owner_state():
    state = _state(
        held_entitlements={"pam": _OWNED},
        data_product_refs=(("dp", "pets"), ("other", "pets")),
    )
    state.roles = {
        "viewer": {"capabilities": []},
        "owner": {"capabilities": ["data_product_owner"]},
        "steward": {"capabilities": ["data_product_owner"]},
    }
    return state


def _is_owner(user: str, acting: str, product: str = "dp", idp: dict | None = None) -> bool:
    # A set of roles acting together is bound as its members, as the auth middleware binds it.
    members = acting.removeprefix("meta:").split("+") if acting.startswith("meta:") else [acting]
    identity = SimpleNamespace(
        user_id=user,
        acting_roles=members,
        raw_claims={"entitlements": idp or {}},
        entitlements_claim="entitlements",
    )
    with entitlements_scope(identity):
        return router._is_owner(_request(user, acting), _owner_state(), {"id": product})


@pytest.mark.parametrize(
    ("user", "acting", "owner"),
    [
        ("pam", "owner", True),  # her row names it
        ("pam", "meta:viewer+owner", True),  # a set acting together, one holding her row
        ("pam", "steward", False),  # the capability, and no row of hers on that role
        ("pam", "viewer", False),  # a role without the capability
        ("sam", "owner", False),  # the capability with no row naming it
    ],
)
def test_a_bid_is_decided_by_the_products_owners(user, acting, owner):
    assert _is_owner(user, acting) is owner


def test_an_owner_of_one_product_decides_no_other_products_bids():
    assert _is_owner("pam", "owner", "other") is False


def test_an_identity_providers_list_names_an_owner():
    assert _is_owner("sam", "owner", idp={"owner": {"data_products": ["pets.dp"]}}) is True


def test_dev_mode_opens_every_gate_but_an_undefined_role():
    state = _state()
    assert router._is_owner(_request(), state, {"id": "dp"}) is True
    assert router.may_grant(_request(), state, "viewer") is None
    assert "not defined" in (router.may_grant(_request(), state, "ghost") or "")


def test_a_signed_in_caller_grants_only_what_their_roles_list_reaches(monkeypatch):
    monkeypatch.setattr(router, "reaches_role", lambda _state, role, _caps: role == "viewer")
    monkeypatch.setattr(
        "provisa.api.admin._platform_guard.granter_capabilities",
        lambda _request: frozenset({"assign_entitlements"}),
    )
    state = _state()
    assert router.may_grant(_request("u1", "owner"), state, "viewer") is None
    refusal = router.may_grant(_request("u1", "owner"), state, "owner")
    assert refusal == "role 'owner' is outside the roles you may grant"


def test_an_external_deciders_right_is_asked_of_the_roles_they_hold(monkeypatch):
    held_by: dict[str, list[str]] = {"o1": ["owner"], "u9": ["viewer"]}

    async def held_roles(_conn, principal, _idp, _auth, _roles):
        return [SimpleNamespace(role_id=r) for r in held_by[principal]]

    monkeypatch.setattr("provisa.entitlements.roles.held_roles", held_roles)
    monkeypatch.setattr(
        "provisa.security.rights.capabilities_for_claims",
        lambda acting, _roles: {"assign_entitlements"} if "owner" in acting else set(),
    )
    from provisa.entitlements import runtime

    def reaches(_state, _role, _caps):
        bound = runtime._current.get()
        assert bound is not None  # asked of the decider, bound as they hold their roles
        return "owner" in bound.acting_roles

    monkeypatch.setattr(router, "reaches_role", reaches)
    state = _state(idp_entitlements={}, auth_config={})
    assert asyncio.run(router.principal_refusal(None, state, "o1", "viewer")) is None
    refusal = asyncio.run(router.principal_refusal(None, state, "u9", "viewer"))
    assert refusal == "role 'viewer' is outside the roles you may grant"
    assert "not defined" in (
        asyncio.run(router.principal_refusal(None, state, "o1", "ghost")) or ""
    )


def test_an_offers_contract_states_the_columns_its_role_reads(monkeypatch):
    table = {
        "id": 1,
        "domain_id": "sales",
        "columns": [
            {"column_name": "id", "data_type": "integer"},
            {"column_name": "email", "data_type": "text", "description": "Where to write"},
            {"column_name": "salary", "data_type": "numeric"},
            {"column_name": "region", "data_type": "text", "native_filter_type": "text"},
        ],
    }

    def view(state, role_id, **kw):
        assert (role_id, kw["governance"], kw["tables"]) == ("viewer", True, [table])
        return [
            {
                "columns": [
                    {"name": "id", "read": True, "mask": None},
                    {"name": "email", "read": True, "mask": {"type": "regex"}},
                    {"name": "salary", "read": False, "mask": None},  # written, not read
                ]
            }
        ]

    monkeypatch.setattr("provisa.security.effective_rights.data_view_from_state", view)
    seen = offer_derivation.seen_columns(_state(), "viewer", table)
    assert [(c.name, c.read, c.mask, c.description) for c in seen] == [
        ("id", True, None, None),
        ("email", True, "regex", "Where to write"),
        ("salary", False, None, None),
    ]


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("synthetic_needs_profiler", router.REVIEW_PROFILER_GONE),
        ("synthetic_needs_fake", router.REVIEW_FAKE_GONE),
    ],
)
def test_a_decision_refused_for_a_synthetic_need_lists_the_offer_for_review(
    monkeypatch, code, reason
):
    from provisa.core.repositories.data_product_offer import OfferRefused

    listed: list[tuple[int, str | None]] = []

    async def decide(*_a: Any, **_k: Any) -> dict:
        raise OfferRefused(code, "refused", status=409)

    async def require_request(_conn: Any, _rid: int) -> dict:
        return {"offer_id": 7}

    async def set_review(_conn: Any, offer_id: int, why: str | None) -> None:
        listed.append((offer_id, why))

    class _Tx:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_exc: Any) -> bool:
            return False

    conn = SimpleNamespace(transaction=lambda: _Tx())
    monkeypatch.setattr(router.offer_hooks, "decide", decide)
    monkeypatch.setattr(router.offer_hooks, "held_by_idp", lambda _a: True)
    monkeypatch.setattr(router.offers, "require_request", require_request)
    monkeypatch.setattr(router.offers, "set_review", set_review)
    decision = SimpleNamespace(request_id=3)
    with pytest.raises(Exception):  # the ApiError the refusal becomes
        asyncio.run(router._decide(conn, _state(auth_config={}), decision, None))
    assert listed == [(7, reason)]


def test_a_decision_refused_for_another_reason_does_not_list_the_offer(monkeypatch):
    from provisa.core.repositories.data_product_offer import OfferRefused

    listed: list[Any] = []

    async def decide(*_a: Any, **_k: Any) -> dict:
        raise OfferRefused("role_not_found", "refused", status=409)

    async def set_review(*a: Any) -> None:
        listed.append(a)

    class _Tx:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_exc: Any) -> bool:
            return False

    conn = SimpleNamespace(transaction=lambda: _Tx())
    monkeypatch.setattr(router.offer_hooks, "decide", decide)
    monkeypatch.setattr(router.offer_hooks, "held_by_idp", lambda _a: True)
    monkeypatch.setattr(router.offers, "set_review", set_review)
    with pytest.raises(Exception):
        asyncio.run(
            router._decide(conn, _state(auth_config={}), SimpleNamespace(request_id=3), None)
        )
    assert listed == []


def test_a_bid_names_the_products_owners_as_its_approver_with_no_hook():
    """REQ-2180 (amended 2026-11-11, A BID NAMES ITS CONSUMER AND AGREES TO THE TERMS): the
    request form names who approves it -- the product's owners (REQ-2219: people), where requests
    stay local."""
    assert router.approver_of(("pam", "sam"), None) == {"via": "owner", "name": "pam, sam"}
    assert router.approver_of((), None) == {"via": "owner", "name": None}


def test_a_bid_names_the_authority_its_hook_reaches_as_its_approver():
    from provisa.core.offer_hooks import HookTarget

    target = HookTarget(
        url="https://user:pw@access.example.com:8443/requests?token=x", secret="${HOOK_SECRET}"
    )
    # The host alone: the URL's credentials, path and query are never shown to a requester.
    assert router.approver_of(("pam",), target) == {
        "via": "hook",
        "name": "access.example.com",
    }


def test_an_offer_as_listed_previews_each_contract_as_the_callers_acting_role(monkeypatch):
    # REQ-2180 (A PRODUCT PAGE PREVIEWS CONTRACTS AS THE ACTING ROLE): the contract offered stays
    # the offer's role's; its preview is the dataset as the request's acting role reads it, and a
    # dataset the last build dropped has none.
    from provisa.core.models import OfferContract, OfferTerms

    built = {"id": 1, "domain_id": "sales", "columns": []}
    asked: list[tuple[str, int]] = []
    offered = OfferContract(
        version="1.0.0",
        created_at="2026-11-23T00:00:00Z",
        terms=OfferTerms(fields=[], row_rules=[], data_level="full"),
    )

    async def contracts(_conn: Any, _offer_id: int) -> dict:
        return {1: offered, 2: offered}

    async def table_names(_conn: Any, ids: Any) -> dict:
        return {1: "sales.orders", 2: "sales.gone"}

    async def query_now(*_a: Any) -> bool:
        return False

    def preview(_state: Any, role_id: str, table: dict) -> list:
        from provisa.core.models import OfferField

        asked.append((role_id, table["id"]))
        return [OfferField(name="id", type="integer")]

    monkeypatch.setattr(router.offers, "contracts", contracts)
    monkeypatch.setattr(router.offers, "table_names", table_names)
    monkeypatch.setattr(router, "_query_now", query_now)
    monkeypatch.setattr(router, "preview", preview)
    monkeypatch.setattr(router, "_state", lambda: _state(tables=[built]))
    row = {"id": 5, "product_id": "p", "name": "default", "role_id": "viewer"}
    view = asyncio.run(
        router._offer_view(None, _request(role="meta:viewer+steward"), row, now=None)  # type: ignore[arg-type]
    )
    assert view["preview_role"] == "meta:viewer+steward"
    assert asked == [("meta:viewer+steward", 1)]
    by_table = {c["table_id"]: c for c in view["contracts"]}
    assert by_table[1]["preview"] == [
        {"name": "id", "type": "integer", "description": None, "masked": None}
    ]
    assert by_table[2]["preview"] is None
    # The contract offered is the offer's role's, untouched by the preview.
    assert by_table[1]["contract"]["terms"]["fields"] == []


# -- REQ-2180 (amended 2026-12-20, OFFERS ONLY ON A LIVE PRODUCT) -----------------------------------


class _Acquire:
    def __init__(self, conn: Any) -> None:
        self.conn = conn

    async def __aenter__(self) -> Any:
        return self.conn

    async def __aexit__(self, *_exc: Any) -> bool:
        return False


def _offer_routes(monkeypatch, status: str) -> list[str]:
    """The router wired to a product of ``status``; returns the names of the offers saved."""
    from provisa.core.models import DataProductOffer

    saved: list[str] = []
    conn = SimpleNamespace(transaction=lambda: _Acquire(None))
    state = _state(model_db=SimpleNamespace(acquire=lambda: _Acquire(conn)))

    async def product(_conn: Any, product_id: str) -> dict:
        return {"id": product_id, "domain_id": "sales", "status": status}

    async def save(_conn: Any, _pid: str, body: DataProductOffer, **_kw: Any) -> dict:
        saved.append(body.name)
        return {"id": 9, "name": body.name}

    async def derive(*_a: Any) -> None:
        return None

    async def offer_view(_conn: Any, _request: Any, row: dict, **_kw: Any) -> dict:
        return {"id": row["id"], "name": row["name"]}

    async def list_offers(_conn: Any, _pid: str) -> list[dict]:
        return [{"id": 4, "name": "made-while-live"}]

    monkeypatch.setattr(router, "_state", lambda: state)
    monkeypatch.setattr(router, "_product", product)
    monkeypatch.setattr(router, "require_right_in_domains_request", lambda *_a: None)
    monkeypatch.setattr(router, "require_capability_request", lambda *_a: None)
    monkeypatch.setattr(router, "require_active_org_id", lambda *_a: None)
    monkeypatch.setattr(router, "published", lambda _s: None)
    monkeypatch.setattr(router.offers, "save", save)
    monkeypatch.setattr(router.offers, "list_offers", list_offers)
    monkeypatch.setattr(router, "derive", derive)
    monkeypatch.setattr(router, "_offer_view", offer_view)
    return saved


def _new_offer() -> Any:
    from provisa.core.models import DataProductOffer

    return DataProductOffer(name="default", role_id="viewer")


@pytest.mark.parametrize("status", ["draft", "deprecated", "retired"])
def test_an_offer_is_refused_on_a_product_that_is_not_live(monkeypatch, status):
    from provisa.api.errors import ApiError

    saved = _offer_routes(monkeypatch, status)
    with pytest.raises(ApiError) as refused:
        asyncio.run(router.add_offer("dp", _new_offer(), _request()))
    assert refused.value.status_code == 409
    assert refused.value.code == "data_product.offer.product_not_live"
    assert "only on a live data product" in str(refused.value.detail)
    assert status in str(refused.value.detail)
    assert saved == []


def test_an_offer_is_made_on_a_live_product(monkeypatch):
    saved = _offer_routes(monkeypatch, "live")
    made = asyncio.run(router.add_offer("dp", _new_offer(), _request()))
    assert made == {"id": 9, "name": "default"}
    assert saved == ["default"]


def test_a_deprecated_products_existing_offers_are_still_listed(monkeypatch):
    _offer_routes(monkeypatch, "deprecated")
    listed = asyncio.run(router.list_offers("dp", _request()))
    assert listed == {"offers": [{"id": 4, "name": "made-while-live"}]}
