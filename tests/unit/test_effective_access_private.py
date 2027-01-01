# Copyright (c) 2026 Kenneth Stott
# Canary: c6774e5e-95d1-4e8a-867e-dd020e8e321f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What asking for an effective access changes, and what its answer says to whom (REQ-2211)."""

# Requirements: REQ-2211

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.errors import ApiError
from tests.region_launch import EU_US
from tests.unit.test_effective_access_parity import (  # noqa: F401
    CARD_MASK,
    ORDERS,
    PEOPLE,
    SESSION_RULE,
    _homed,
    _regional,
    _role,
    _rule,
    _table,
    build,
    endpoint,
)

SECRET = "s3cr3t-tenant"


@pytest.fixture
def declares_dept(build, monkeypatch):  # noqa: F811
    """A model of several roles whose org declares ``dept`` as a derived role."""
    import provisa.api.app as appmod

    monkeypatch.setenv("P2211_SECRET", SECRET)
    monkeypatch.setattr(
        appmod.state,
        "settings_overrides",
        {"derived_roles": [{"attribute": "dept", "description": "department"}]},
        raising=False,
    )
    readers = ["gov", "fhid", "analyst", "const"]
    built = build(
        [
            _role("gov", capabilities=["usage", "view_governance"]),
            _role("fhid"),
            _role("analyst"),
            _role("zeta", domain_access=["hr"]),
            _role("const", session_vars={"tenant": "${env:P2211_SECRET}"}),
        ],
        [
            _table(
                ORDERS,
                "finance",
                "orders",
                {"id": list(readers), "region": list(readers), "note": ["fhid"]},
                write_grants=[
                    {
                        "role": "fhid",
                        "operation": "update",
                        "columns": ["note"],
                        "rows": "id < 500",
                        "check": None,
                        "presets": [],
                    }
                ],
            ),
            _table(PEOPLE, "hr", "people", {"id": ["zeta"], "note": ["zeta"]}),
        ],
        [
            _rule("gov", SESSION_RULE, table_id=ORDERS),
            _rule("fhid", "region = 'FHID-RULE'", table_id=ORDERS),
            _rule("const", "region = current_setting('provisa.tenant')", table_id=ORDERS),
        ],
    )
    return built


def _live(state: Any) -> dict:
    """Everything a request reads that resolving a set of roles could change."""
    from provisa.core import identity_caches, model_epochs

    inputs = state.role_build_inputs
    return {
        "roles": copy.deepcopy(state.roles),
        "meta": (dict(state.meta_roles), dict(state.meta_qualifiers), dict(state.meta_resolved_at)),
        "surfaces": set(state.surfaces),
        "masks": set(state.masking_rules),
        "grants": [
            (t["id"], c.get("column_name") or c["name"], list(c["visible_to"]))
            for t in [*state.tables, *inputs["tables"]]
            for c in [*t["columns"], *t["computed_columns"]]
        ],
        "writes": [[g["role"] for g in t["write_grants"]] for t in inputs["tables"]],
        "kept": [set(cache) for cache in identity_caches._caches],
        "epoch": model_epochs.current(),
    }


def test_asking_leaves_what_requests_read_as_it_was(declares_dept):
    state = declares_dept.state
    declares_dept.explain(["analyst"])
    before = _live(state)
    for i in range(50):
        declares_dept.explain(["analyst", f"dept__v{i}"], {"dept": f"v{i}"})
    declares_dept.explain(["analyst", "zeta"])
    declares_dept.explain(["analyst", "fhid", "const"])
    assert _live(state) == before


def test_a_value_spelled_as_a_role_reads_nothing_of_that_role(declares_dept):
    """The real set {gov, fhid, dept=x} and the asked {gov, dept="x+fhid"} spell one id."""
    from provisa.security.meta_role import ensure_meta_role

    state = declares_dept.state
    real = ensure_meta_role(state, ["gov", "fhid"], ("dept", "dept__x"))
    explained = declares_dept.explain(
        ["gov", "dept__x+fhid"], {"dept": "x+fhid", "sales_region": "eu"}
    )
    assert explained["acting"] == real  # the same spelling
    [table] = explained["tables"]
    assert "FHID-RULE" not in str(table)
    assert [r["role"] for r in table["reach"]] == ["gov"]
    assert not next(c for c in table["columns"] if c["name"] == "note")["read"]
    assert table["writes"] == []


def test_a_grant_is_named_by_a_role_of_the_set(declares_dept):
    """A table with no stored column rows is named from the build's own grants."""
    declares_dept.stored.grants.clear()
    explained = declares_dept.explain(["analyst", "fhid"])
    [column] = [c for c in explained["tables"][0]["columns"] if c["name"] == "id"]
    assert column["granted_by"] in {"analyst", "fhid"}


def test_asking_first_does_not_decide_what_the_real_set_reads(declares_dept):
    from provisa.security.meta_role import ensure_meta_role

    state = declares_dept.state
    declares_dept.explain(["analyst", "dept__x+zeta"], {"dept": "x+zeta"})
    real = ensure_meta_role(state, ["analyst", "zeta"], ("dept", "dept__x"))
    assert state.meta_roles[real] == ("analyst", "zeta")
    assert {m.table_id for m in state.contexts[real].tables.values()} == {ORDERS, PEOPLE}


@pytest.mark.parametrize("roles", [["const"], ["const", "gov"]])
def test_a_right_guess_of_a_secret_is_answered_as_a_wrong_one(declares_dept, roles):
    def said(guess: str) -> str:
        session = {"tenant": guess, "sales_region": guess}
        return str(declares_dept.explain(roles, session)).replace(guess, "GUESS")

    assert said(SECRET) == said("wrong")


@pytest.mark.parametrize("roles", [["const"], ["const", "gov"]])
def test_a_secret_is_named_by_its_reference_wherever_it_is_used(declares_dept, roles):
    explained = declares_dept.explain(roles)
    assert SECRET not in str(explained)
    assert "${env:P2211_SECRET}" in explained["tables"][0]["row_rule"]["bound"]


def _writer(build) -> Any:  # noqa: F811
    def grant(operation: str, columns: list[str], presets: list[dict]) -> dict:
        return {
            "role": "writer",
            "operation": operation,
            "columns": columns,
            "rows": None,
            "check": None,
            "presets": presets,
        }

    return build(
        [_role("writer", capabilities=["usage", "write"])],
        [
            _table(
                ORDERS,
                "finance",
                "orders",
                {"id": ["writer"], "region": ["writer"], "card": ["writer"], "note": ["writer"]},
                write_grants=[
                    grant("update", ["note"], []),
                    grant("insert", ["region"], [{"column": "card", "value": "x"}]),
                    grant("delete", [], []),
                ],
            )
        ],
    )


def test_without_governance_a_write_names_only_what_the_viewer_reads(build):  # noqa: F811
    [table] = _writer(build).explain(
        ["writer"], governance=False, readable=lambda _t, c: c != "note"
    )["tables"]
    assert [(w["operation"], [c["name"] for c in w["columns"]]) for w in table["writes"]] == [
        ("insert", ["region"]),
        ("delete", []),
    ]
    assert all(w["presets"] is None for w in table["writes"])
    assert "card" not in str(table["writes"])


def test_with_governance_a_write_names_its_presets(build):  # noqa: F811
    [table] = _writer(build).explain(["writer"])["tables"]
    assert {w["operation"]: w["presets"] for w in table["writes"]} == {
        "update": [],
        "insert": ["card"],
        "delete": [],
    }


def _unserved(build, monkeypatch, region_launch) -> Any:  # noqa: F811
    """A table homed in a region this node has not bound."""
    built = _regional(build, monkeypatch, region_launch, "eu")
    built.stored.tables[ORDERS].region = "apac"
    return built


def test_a_table_the_viewer_does_not_read_is_not_judged(build, monkeypatch, region_launch):  # noqa: F811
    built = _unserved(build, monkeypatch, region_launch)
    assert built.explain(["analyst"], readable=lambda _t, _c: False)["tables"] == []


def test_a_readable_table_of_a_region_not_bound_is_refused_plainly(
    build,  # noqa: F811
    monkeypatch,
    region_launch,
):
    from provisa.security.effective_access import RegionNotServed

    with pytest.raises(RegionNotServed):
        _unserved(build, monkeypatch, region_launch).explain(["analyst"])


# --- POST /admin/security/effective-access --------------------------------------------------------


@pytest.fixture
def asks(endpoint, monkeypatch):  # noqa: F811
    """The endpoint with ``dept`` declared, for a caller that may list derived roles or may not."""
    import provisa.api.app as appmod
    from provisa.api.admin import derived_roles_router

    monkeypatch.setattr(
        appmod.state,
        "settings_overrides",
        {"derived_roles": [{"attribute": "dept", "description": "department"}]},
        raising=False,
    )

    async def _ask(*, lists: str | None, **body: Any) -> tuple[Any, ...]:
        def _require(_request: Any, capability: str) -> None:
            if capability != lists:
                raise ApiError(403, "auth.capability_required", capability)

        monkeypatch.setattr(derived_roles_router, "require_capability_request", _require)
        monkeypatch.setattr(
            derived_roles_router, "has_capability_request", lambda _r, c: c == lists
        )
        try:
            return 200, await endpoint(**{"tables": [ORDERS], **body})
        except ApiError as refused:
            return refused.status_code, refused.code, refused.detail, refused.params

    return _ask


async def test_a_derived_role_the_caller_may_not_list_is_answered_as_an_absent_one(asks):
    def body(name: str) -> dict:
        return {"roles": ["analyst", name], "session": {"dept": "x", "clearance": "x"}}

    absent = await asks(lists=None, **body("clearance"))
    assert absent[:2] == (404, "roles.not_found")
    for name in ("dept", "dept__x"):
        assert await asks(lists=None, **body(name)) == absent
        for right in ("user_management", "access_config"):
            assert (await asks(lists=right, **body(name)))[0] == 200


async def test_a_role_no_request_can_name_is_not_found(asks):
    for value in ("a,zeta", "a ", "a,"):
        refused = await asks(
            lists="user_management", roles=["analyst", f"dept__{value}"], session={"dept": value}
        )
        assert refused[:2] == (404, "roles.not_found")


async def test_a_role_name_that_is_no_text_is_not_found(asks):
    for name in ("\ud800", "a\x00"):
        refused = await asks(lists="user_management", roles=["analyst", name])
        assert refused[:2] == (404, "roles.not_found")


async def test_a_session_value_no_statement_can_hold_is_refused(asks):
    for session in ({"sales_region": "a\x00b"}, {"sales_region": "\ud800"}, {"\ud800": "x"}):
        refused = await asks(lists=None, roles=["analyst"], session=session)
        assert refused[:2] == (422, "security.session_value_refused")


async def test_a_role_the_caller_holds_is_found_whatever_is_declared(asks, monkeypatch):
    """A value of the same name tells no one that the org derives roles from it."""
    import provisa.api.app as appmod

    monkeypatch.setattr(
        appmod.state,
        "settings_overrides",
        {"derived_roles": [{"attribute": "analyst", "description": "a role's name"}]},
        raising=False,
    )
    for right in (None, "user_management"):
        status, explained = await asks(lists=right, roles=["analyst"], session={"analyst": "x"})
        assert (status, explained["acting"]) == (200, "analyst")


async def test_an_id_no_table_can_have_is_never_looked_up(asks, monkeypatch):
    from provisa.api.admin import roles_router

    pool = roles_router._pool(None)  # pyright: ignore[reportArgumentType]
    looked_up: list[Any] = []

    class _Conn(pool.acquire):
        async def execute_core(self, statement: Any) -> Any:
            looked_up.extend(
                v
                for given in statement.compile().params.values()
                for v in (given if isinstance(given, (list, tuple)) else [given])
            )
            return await super().execute_core(statement)

    monkeypatch.setattr(roles_router, "_pool", lambda _r: SimpleNamespace(acquire=_Conn))
    refused = await asks(lists=None, roles=["analyst"], tables=[ORDERS, 10**12])
    assert refused[:2] == (404, "schema.table_not_found")
    assert ORDERS in looked_up and 10**12 not in looked_up


async def test_a_refused_region_names_no_other(asks, monkeypatch, region_launch):
    import provisa.api.app as appmod

    region_launch(EU_US, requested="us")
    monkeypatch.setattr(
        appmod.state._active_runtime(), "foreign_regions", {"eu": SimpleNamespace()}
    )
    refused = await asks(lists=None, roles=["analyst"], region="mars")
    assert refused[:2] == (422, "regions.refused")
    assert "mars" in refused[2]
    assert "eu" not in refused[2].replace("'", " ").split() and " us" not in refused[2]
