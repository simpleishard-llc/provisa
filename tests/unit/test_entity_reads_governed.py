# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5b1ed8a6-a99e-4af3-acf5-43710a39d56b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-203, REQ-2281: an entity's tables hold copies of other tables' values, so a read of them is
asked for as a read of those; and a person shown the values Provisa keeps beside them is shown what
their own role reads of the columns they were copied from."""

# Requirements: REQ-203, REQ-2281

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import provisa.api.app as appmod
from provisa.api import _entity_tables
from provisa.api._entity_admission import ALIASED, BLOCKED, NAMED, VETOED, WEIGHED, KeptReads
from provisa.api.admin import entities_router, entity_alias_review_router
from provisa.api.errors import ApiError
from provisa.auth.models import AuthIdentity
from provisa.compiler.stage2 import GovernanceContext
from provisa.entities.alias_review import COLUMN, FUZZY, MENTION, Evidence
from provisa.entities import alias_review
from provisa.entities.model import EntityRefused
from provisa.entities.governance import reads_whole, value_inputs
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import HUB, LINKS, VALUES, hub_table
from provisa.pgwire._pipeline import ApprovalDenied
from tests.unit.asked_as import PERSON, _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import (  # noqa: F401
    _EAST,
    _PATHS,
    _every_path,
    _Hook,
    _install,
    two,
    viewed,
)
from tests.unit.test_entities_router import (  # noqa: F401
    _aliases_that_fold_together,
    _create,
    _refresh_builds_from_the_store,
    _request,
    _stale_alias,
    _veto,
    ground_name,
    plane,
    refused_rows,
    serve_as,
)
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

pytestmark = pytest.mark.asyncio

# --- a statement reading an entity's table --------------------------------------------------------

#: The two ways the model in force says what an entity table was copied from: the inputs its rules
#: are derived from (a link or edge table), and the tables its values come from (a hub, its values).
_FROM_ORDERS = {
    "a link or edge table": ("entity_link_inputs", [SimpleNamespace(link_table_id=2, table_id=1)]),
    "a hub or values table": ("entity_value_inputs", {2: frozenset({1})}),
}
_every_kind = pytest.mark.parametrize("kind", list(_FROM_ORDERS))


@pytest.fixture
def copied(two):  # noqa: F811
    """``sales.payments`` (2) is an entity's table, its values copied from ``sales.orders`` (1),
    which alone the hook covers."""

    def of(kind: str):
        name, held = _FROM_ORDERS[kind]
        setattr(two.state, name, held)
        return two

    return of


@_every_path
@_every_kind
async def test_an_entity_table_is_asked_for_with_the_tables_it_was_copied_from(copied, kind, path):
    p = copied(kind)
    hook = _install(p.state, _Hook(), (1,))
    await _PATHS[path](p, "SELECT id FROM sales.payments")
    assert [(r.tables, r.user, r.operation) for r in hook.asked] == [(["1", "2"], PERSON, "query")]
    _install(p.state, _Hook(approved=False), (1,))
    with pytest.raises(p.mod.ApprovalDenied):
        await _PATHS[path](p, "SELECT id FROM sales.payments")


@_every_path
@_every_kind
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM sales.payments",
        "SELECT id FROM sales.payments UNION ALL SELECT id FROM sales.orders WHERE false",
        "SELECT p.id FROM sales.payments p WHERE EXISTS (SELECT 1 FROM sales.orders)",
    ],
)
async def test_a_filter_on_a_table_refuses_the_entity_rows_copied_from_it(copied, kind, path, sql):
    p = copied(kind)
    _install(p.state, _Hook(additional_filter=_EAST), (1,))
    with pytest.raises(p.mod.ApprovalDenied, match="entity values copied from a table"):
        await _PATHS[path](p, sql)


@_every_path
async def test_a_view_of_an_entity_table_is_asked_for_as_the_table_is(viewed, path):  # noqa: F811
    p = viewed("plain")
    p.state.entity_value_inputs = {1: frozenset({2})}
    hook = _install(p.state, _Hook(), (2,))
    await _PATHS[path](p, "SELECT id FROM sales.v")
    assert [r.tables for r in hook.asked] == [["1", "2", "3"]]


@_every_path
async def test_an_entity_table_copied_from_a_view_is_asked_for_the_tables_behind_it(
    viewed,  # noqa: F811
    path,
):
    p = viewed("plain")
    p.state.entity_value_inputs = {2: frozenset({3})}
    hook = _install(p.state, _Hook(), (1,))
    await _PATHS[path](p, "SELECT id FROM sales.payments")
    assert [r.tables for r in hook.asked] == [["1", "2", "3"]]


@_every_path
async def test_a_table_no_entity_is_copied_from_is_not_asked_for(copied, path):
    p = copied("a hub or values table")
    p.state.entity_value_inputs = {2: frozenset({9})}
    hook = _install(p.state, _Hook(), (1,))
    await _PATHS[path](p, "SELECT id FROM sales.payments")
    assert hook.asked == []


def _source(table_id: int, domain_id: str, role: str, lookup: dict | None = None) -> dict:
    return {
        "entity": "party",
        "table_id": table_id,
        "domain_id": domain_id,
        "role": role,
        "lookup": lookup,
    }


async def test_every_table_feeding_an_entity_is_where_its_values_come_from():
    inputs = value_inputs(
        [
            {
                "name": "party",
                "term_id": 7,
                "alias_lists": [{"table_id": 5}],
                # REQ-2281 (amended 2026-12-14): a source its rows name that no column is known
                # for names no table.
                "value_sources": [{"ref": "gone.name", "table_id": None, "column_name": None}],
            },
            {
                # REQ-2282 (amended 2026-12-27): an entity with no grounding, its names found in
                # a text scanned now and in one scanned no more.
                "name": "company",
                "term_id": 8,
                "alias_lists": [],
                "value_sources": [
                    {"ref": "text:found", "table_id": 6, "column_name": "body"},
                    {"ref": "text:found", "table_id": 9, "column_name": "body"},
                ],
            },
        ],
        [
            _source(1, "crm", "name"),
            _source(2, "crm", "alias"),
            _source(3, "billing", "attribute", {"table_id": 4}),
        ],
        # REQ-2281 (amended 2026-12-01): each entity view by its registration's id.
        {
            (HUB, "party"): 101,
            (VALUES, "party"): 102,
            (LINKS, "crm"): 201,
            (LINKS, "billing"): 202,
            (HUB, "company"): 103,
            (VALUES, "company"): 104,
        },
    )
    feeding = frozenset({1, 2, 3, 4, 5})
    assert inputs == {
        101: feeding,
        102: feeding,
        # A name in either domain is matched as an alias the two tables hold.
        201: frozenset({2, 5}),
        202: frozenset({2, 5}),
        103: frozenset({6, 9}),
        104: frozenset({6, 9}),
    }


# --- what a role reads as it is -------------------------------------------------------------------


def _gov(**rules: Any) -> GovernanceContext:
    gov = GovernanceContext()
    gov.all_columns = {1: [("name", "varchar")], 2: [("name", "varchar")]}
    gov.visible_columns = {1: None, 2: None}
    for name, held in rules.items():
        getattr(gov, name).update(held)
    return gov


_MEMBERS = SimpleNamespace(columns={"name": [(0,), (1,)]}, resolved=lambda _column: None)

_NOT_AS_IT_IS = {
    "a row rule": {"rls_rules": {1: "region = 'east'"}},
    "a mask": {"masking_rules": {(1, "name"): ("rule", "varchar")}},
    "a column it is not served": {"visible_columns": {1: frozenset({"id"})}},
    "a column its members read differently": {"member_reads": {1: _MEMBERS}},
}


@pytest.mark.parametrize("case", list(_NOT_AS_IT_IS))
async def test_a_role_held_to_a_rule_on_a_column_does_not_read_it_whole(case):
    gov = _gov(**_NOT_AS_IT_IS[case])
    assert not reads_whole(1, {"name"}, gov)
    assert reads_whole(2, {"name"}, gov)


async def test_a_table_the_role_is_not_served_is_not_read_whole():
    assert not reads_whole(9, {"name"}, _gov())


def _kept(state: Any, gov: GovernanceContext | None, **lists: list[dict]) -> KeptReads:
    sources = [
        {**_source(1, "crm", "name"), "column_name": "name"},
        {**_source(2, "crm", "identifier"), "column_name": "name"},
    ]
    return KeptReads(state, "analyst", gov, sources, {"party": [], **lists}, {"party": []})


async def test_a_number_counted_over_a_domain_needs_every_column_counted(two):  # noqa: F811
    masked = _gov(**_NOT_AS_IT_IS["a mask"])
    reads = _kept(two.state, masked)
    assert not reads.domain("party", "crm", BLOCKED)
    # A row naming its table needs that table's columns alone.
    assert reads.table("party", "crm", "payments", VETOED)
    assert not reads.table("party", "crm", "orders", VETOED)
    assert not reads.table("party", "crm", "nowhere", VETOED)
    assert not _kept(two.state, None).domain("party", "crm", BLOCKED)


async def test_an_alias_list_out_of_service_withholds_what_is_counted_with_it(two):  # noqa: F811
    listed = {"table_id": 9, "canonical_column": "a", "alias_column": "b"}
    assert _kept(two.state, _gov()).domain("party", "crm", ALIASED)
    assert not _kept(two.state, _gov(), party=[listed]).domain("party", "crm", ALIASED)


async def test_kept_values_are_asked_for_as_a_read_of_their_tables(two):  # noqa: F811
    hook = _install(two.state, _Hook(), (2,))
    reads = _kept(two.state, _gov())
    await reads.approved("a read")  # nothing admitted: nothing to ask
    assert hook.asked == []
    assert reads.domain("party", "crm", VETOED)
    await reads.approved("a read")
    [asked] = hook.asked
    assert (asked.tables, asked.columns, asked.user, asked.operation, asked.roles) == (
        ["1", "2"],
        ["name"],
        PERSON,
        "query",
        ["analyst"],
    )


@pytest.mark.parametrize("answer", [{"approved": False}, {"additional_filter": "id = 1"}])
async def test_a_denial_or_a_filter_refuses_kept_values(two, answer):  # noqa: F811
    _install(two.state, _Hook(**answer), (1, 2))
    reads = _kept(two.state, _gov())
    assert reads.domain("party", "crm", VETOED)
    with pytest.raises(ApprovalDenied):
        await reads.approved("a read")


# --- the stewards' endpoints ----------------------------------------------------------------------


async def _vetoes() -> dict:
    return await entities_router.vetoed_pairs(_request("entity_steward"))


async def _blocks() -> dict:
    return await entities_router.oversized_blocks(_request("entity_steward"))


async def _conflicts() -> dict:
    return await entities_router.alias_conflicts(_request("entity_steward"))


async def _review() -> dict:
    return await entity_alias_review_router.review(_request("entity_steward"))


async def _explanation() -> dict:
    return await entities_router.name_explanation(_request("entity_steward"), "party", "a", "b")


async def _held() -> dict:
    return await entities_router.held_hub_rows(_request("entity_steward"))


_LISTED = {
    "vetoes": _vetoes,
    "blocks": _blocks,
    "held": _held,
    "conflicts": _conflicts,
    "suggestions": _review,
}


@pytest.fixture
async def steward(plane, monkeypatch):  # noqa: F811
    """Each kept table holding rows of crm's customers; ``serve(**rules)`` sets what the steward
    reads of them."""
    from provisa.entities.weights import NameWeight

    term_id, ids = plane
    await _create(term_id)
    await ground_name(ids["customers"])
    # REQ-2281 (amended 2026-12-01): the party hub, a registered view of the build's tables.
    hub, held = 9001, {"all_columns": {}, "visible_columns": {}, "rls_rules": {}}
    held["all_columns"][hub] = []
    held["visible_columns"][hub] = None
    # REQ-2281 (amended 2026-12-14): every role's read of a hub is held to its sources.
    held["rls_rules"][hub] = "display_source IN ('customers.name')"

    async def vetoes(_name, _domains):
        return [_veto("crm")]

    async def blocks(name, _domains):
        return [{"entity": name, "domain_id": "crm", "block_key": "first_token", "size": 12}]

    async def held_hub_rows(name, _domains):
        gathers = {"domains": [{"domain_id": "crm", "name": "Bob"}], "identifiers": []}
        return [{"entity": name, "hub_key": "k1", "size": 12, "size_limit": 10, **gathers}]

    async def column_aliases(name, _domains):
        at = {"entity": name, "domain_id": "crm", "table_name": "customers"}
        return [
            {**at, "alias": "a", "canonical": c, "conflict": True, "stewards": False}
            for c in ("b", "c")
        ]

    async def alias_evidence(_entity, _domains, _found):
        at = ("crm", "customers", "name")
        return [
            Evidence(COLUMN, "A1", "a1", "b", "b", (("agreement", 0.5),), *at),
            Evidence(FUZZY, "A2", "a2", "b", "b", (("match", 0.5),), *at),
            Evidence(MENTION, "A3", "a3", "b", "b", (("similarity", 0.5),)),
        ]

    async def name_weights(_name, domains, names):
        return {n: NameWeight(n, 1, 2, 0.5, 0.9, 0, 1.0, 0.5, True) for n in names if domains}

    for read in (vetoes, blocks, held_hub_rows, column_aliases, alias_evidence, name_weights):
        monkeypatch.setattr(_entity_tables, read.__name__, read)

    async def found_texts(_conn):
        # REQ-2281 (amended 2026-12-14): billing's accounts.name is the one text a found name may
        # have come from.
        return [(ids["accounts"], "name")]

    monkeypatch.setattr("provisa.entities.text.found.found_texts", found_texts)

    async def found_values(_conn, _entity=None):
        # The name the evidence says was found in text, its text recorded.
        at = {"entity": "text_person", "approved": True, "text_recorded": True}
        return [{**at, "display_value": "A3"}]

    monkeypatch.setattr("provisa.entities.text.found.found_values", found_values)

    def serve(whole: bool = True, **rules: Any) -> int:
        """``whole``: the steward reads every source of the hub's rows whole, so its rule on the
        hub withholds no row of a known source (``governance.held_whole``)."""
        for field, entries in held.items():
            rules[field] = {**entries, **rules.get(field, {})}
        serve_as(monkeypatch, ids, **rules)
        monkeypatch.setattr(
            appmod.state,
            "entity_held_whole",
            frozenset({("entity_steward", hub)}) if whole else frozenset(),
            raising=False,
        )
        view = hub_table("party")
        appmod.state.tables.append(
            {
                "id": hub,
                "source_id": DERIVED_SOURCE_ID,
                "schema_name": view.schema_name,
                "table_name": view.table_name,
                "alias": view.alias,
                "domain_id": view.domain_id,
                "columns": [],
            }
        )
        return ids["customers"]

    def hooked(hook: _Hook) -> _Hook:
        for name in (
            "approval_hook",
            "approval_hook_config",
            "table_approval_hooks",
            "source_approval_hooks",
        ):
            monkeypatch.setattr(appmod.state, name, None, raising=False)
        installed = _install(appmod.state, hook, (ids["customers"],))
        assert installed is not None
        return installed

    serve()
    return SimpleNamespace(
        serve=serve, hooked=hooked, hub=hub, customers=ids["customers"], texts=ids["accounts"]
    )


@pytest.mark.parametrize("listed", list(_LISTED))
async def test_a_steward_is_shown_kept_values_and_asked_for_them(steward, listed):
    hook = steward.hooked(_Hook())
    out = await _LISTED[listed]()
    assert out[listed] and out["hidden_count"] == 0
    [asked] = hook.asked
    assert str(steward.customers) in asked.tables
    assert (asked.user, asked.roles, asked.operation) == (PERSON, ["entity_steward"], "query")


@pytest.mark.parametrize("answer", [{"approved": False}, {"additional_filter": "id = 1"}])
@pytest.mark.parametrize("read", [*_LISTED.values(), _explanation])
async def test_a_denial_or_a_filter_refuses_a_stewards_read(steward, read, answer, monkeypatch):
    recorded = AsyncMock(return_value=None)
    monkeypatch.setattr("provisa.audit.pipeline.write_denial", recorded)
    steward.hooked(_Hook(**answer))
    with pytest.raises(ApprovalDenied):
        await read()
    assert recorded.await_count == 1  # REQ-1386


_HELD_BACK = {
    "a row rule": lambda t: {"rls_rules": {t: "region = 'east'"}},
    "a mask": lambda t: {"masking_rules": {(t, "name"): ("rule", "varchar")}},
    "a column it is not served": lambda t: {"visible_columns": {t: frozenset({"id"})}},
}


@pytest.mark.parametrize("case", list(_HELD_BACK))
@pytest.mark.parametrize("listed", ["vetoes", "blocks", "conflicts"])
async def test_values_a_steward_does_not_read_as_they_are_are_counted(steward, listed, case):
    steward.serve(**_HELD_BACK[case](steward.customers))
    hook = steward.hooked(_Hook())
    out = await _LISTED[listed]()
    assert out[listed] == [] and out["hidden_count"] >= 1
    assert hook.asked == []


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_a_review_holds_back_the_names_a_steward_does_not_read(steward, case):
    steward.serve(**_HELD_BACK[case](steward.customers))
    out = await _review()
    # The name found in text is beside the hub's own, which the steward reads.
    assert [s["alias"] for s in out["suggestions"]] == ["A3"] and out["hidden_count"] == 2
    with pytest.raises(ApiError) as refused:
        await _explanation()
    assert refused.value.code == "entity.name_not_weighted"


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_a_review_names_no_name_found_in_a_text_the_steward_does_not_read(steward, case):
    # REQ-2281 (amended 2026-12-14): a name found in text records no text it came from, so it is
    # shown only to a steward reading every text it may have come from whole.
    steward.serve(**_HELD_BACK[case](steward.texts))
    out = await _review()
    assert [s["alias"] for s in out["suggestions"]] == ["A1", "A2"] and out["hidden_count"] == 1


async def test_a_review_names_no_hub_row_the_steward_is_not_served(steward):
    steward.serve(visible_columns={steward.hub: frozenset()})
    out = await _review()
    assert [s["alias"] for s in out["suggestions"]] == ["A1"] and out["hidden_count"] == 2


async def test_a_review_names_no_hub_row_of_a_source_the_steward_does_not_read_whole(steward):
    # REQ-2281 (amended 2026-12-14): the steward's rule on the hub withholds rows of a source it
    # does not read whole, so the hub's names are not shown as a whole read of it.
    steward.serve(whole=False)
    out = await _review()
    assert [s["alias"] for s in out["suggestions"]] == ["A1"] and out["hidden_count"] == 2


async def test_a_meta_role_is_shown_hub_names_when_every_member_reads_every_source_whole(
    steward, monkeypatch
):
    # REQ-2281 (amended 2026-12-14), REQ-1620: a row is read as the members that admit it, so the
    # hub's names are shown to a set of roles each reading every source of the hub whole.
    from provisa.api._entity_admission import kept_reads

    meta = "meta:auditor+entity_steward"
    monkeypatch.setitem(appmod.state.meta_roles, meta, ("auditor", "entity_steward"))
    db: Any = appmod.state.model_db

    async def shown(*whole: str) -> bool:
        held = frozenset((role, steward.hub) for role in whole)
        monkeypatch.setattr(appmod.state, "entity_held_whole", held)
        async with db.acquire() as conn:
            return (await kept_reads(conn, meta)).hub_names("party")

    assert await shown("auditor", "entity_steward")
    assert not await shown("entity_steward")
    assert not await shown("auditor")
    assert not await shown()


@pytest.fixture
def acting(steward, monkeypatch):
    """``await acting(whole, *roles)``: the review read as all of ``roles`` at once, those in
    ``whole`` reading every source of the hub whole."""
    reach = {"billing_steward": ["entities", "billing"], "second_steward": ["entities", "crm"]}
    for role, domains in reach.items():
        access = {"own_domain_access": domains, "domain_access": domains}
        held = {"id": role, "capabilities": ["table_registration"], **access}
        monkeypatch.setitem(appmod.state.roles, role, held)

    async def read(whole: set[str], *roles: str) -> tuple[list[str], int]:
        meta = "meta:" + "+".join(roles)
        monkeypatch.setitem(appmod.state.meta_roles, meta, roles)
        held = frozenset((role, steward.hub) for role in whole)
        monkeypatch.setattr(appmod.state, "entity_held_whole", held)
        request = _request(meta)
        request.state.identity = AuthIdentity(
            user_id=PERSON, email=None, display_name=None, roles=[*roles], acting_roles=[*roles]
        )
        out = await entity_alias_review_router.review(request)
        return [s["alias"] for s in out["suggestions"]], out["hidden_count"]

    return read


@pytest.mark.parametrize("other", ["entity_reader", "second_steward", "billing_steward"])
async def test_a_role_added_takes_no_suggestion_away(acting, other):
    # REQ-2281 (amended 2026-12-30): one role that may be shown a suggestion alone is enough.
    alone = await acting({"entity_steward"}, "entity_steward")
    assert alone == (["A1", "A2", "A3"], 0)
    assert await acting({"entity_steward"}, "entity_steward", other) == alone
    assert await acting({"entity_steward"}, other, "entity_steward") == alone


async def test_what_several_roles_read_is_not_put_together(acting):
    # The reader of every source is no steward, so no suggestion is its to be shown.
    seen = await acting({"entity_reader"}, "entity_steward", "entity_reader")
    assert seen == (["A1"], 2)
    # One steward reaches crm, the other reads the hub's names: neither alone is shown the crm
    # name beside the hub's (A2); the second is shown the one found in text.
    seen = await acting({"billing_steward"}, "entity_steward", "billing_steward")
    assert seen == (["A1", "A3"], 1)


async def test_the_hook_is_asked_as_the_role_a_suggestion_is_shown_to(steward, acting):
    hook = steward.hooked(_Hook())
    await acting({"entity_steward"}, "second_steward", "entity_steward")
    assert {tuple(a.roles) for a in hook.asked} == {("second_steward",), ("entity_steward",)}
    hook.asked.clear()
    await acting({"entity_steward"}, "entity_reader", "entity_steward")
    assert {tuple(a.roles) for a in hook.asked} == {("entity_steward",)}


async def test_unmatched_rows_are_the_stewards_own_read(plane, monkeypatch):  # noqa: F811
    """Counted as the system, shown as the steward's role reads the link table, and only in the
    domains it reaches."""
    await _create(plane[0])
    asked: list[tuple[str, str]] = []

    def row(domain: str, raw: str) -> dict:
        return {"domain_id": domain, "raw_value": raw}

    async def unmatched(_name, _domains):
        return [row("crm", "x"), row("crm", "y"), row("billing", "z")]

    async def governed(sql: str, role_id: str) -> list[tuple]:
        asked.append((sql, role_id))
        return [("customers", "name", "***", "name", None, None)]

    monkeypatch.setattr(_entity_tables, "unmatched", unmatched)
    monkeypatch.setattr(_entity_tables, "_governed_rows", governed)
    out = await entities_router.unmatched_rows(_request("entity_steward"), "party")
    assert out["hidden_count"] == 2
    [shown] = out["unmatched"]
    assert (shown["domain_id"], shown["raw_value"], shown["score"]) == ("crm", "***", None)
    [(sql, role_id)] = asked
    assert role_id == "entity_steward" and "match = 'unmatched'" in sql and "crm" in sql


# --- a source that is a view ----------------------------------------------------------------------


def _of_view(state: Any, **rules: Any) -> KeptReads:
    """A read as ``analyst`` of an entity whose names come from ``sales.v`` (3), a view of
    ``sales.orders`` (1), held to ``rules`` on the tables behind it."""
    from provisa.compiler.stage2 import context_table_map

    gov = _gov(**rules)
    gov.all_columns[3] = [("id", "integer")]
    gov.visible_columns[3] = None
    gov.table_map = context_table_map(state.contexts["analyst"])
    sources = [{**_source(3, "crm", "name"), "column_name": "id"}]
    return KeptReads(state, "analyst", gov, sources, {"party": []}, {"party": []})


async def test_kept_values_of_a_view_are_asked_for_with_the_tables_behind_it(viewed):  # noqa: F811
    p = viewed("plain")
    reads = _of_view(p.state)
    assert reads.domain("party", "crm", NAMED)
    hook = _install(p.state, _Hook(approved=False), (1,))
    with pytest.raises(ApprovalDenied):
        await reads.approved("a read")
    [asked] = hook.asked
    assert asked.tables == ["1", "3"]


@pytest.mark.parametrize("case", list(_NOT_AS_IT_IS))
async def test_a_rule_behind_a_view_withholds_its_kept_values(viewed, case):  # noqa: F811
    p = viewed("plain")
    assert not _of_view(p.state, **_NOT_AS_IT_IS[case]).domain("party", "crm", NAMED)


async def test_a_view_over_a_table_the_role_is_not_served_withholds_its_kept_values(
    viewed,  # noqa: F811
):
    p = viewed("plain")
    reads = _of_view(p.state)
    del reads._gov.all_columns[1]  # type: ignore[union-attr]
    assert not reads.domain("party", "crm", NAMED)


# --- numbers counted over every domain ------------------------------------------------------------


async def test_a_number_counted_over_an_entity_needs_every_domain_feeding_it(two):  # noqa: F811
    sources = [
        {**_source(1, "crm", "name"), "column_name": "name"},
        {**_source(2, "billing", "name"), "column_name": "name"},
    ]
    held = KeptReads(
        two.state, "analyst", _gov(**_NOT_AS_IT_IS["a mask"]), sources, {"party": []}, {"party": []}
    )
    assert held.domain("party", "billing", WEIGHED)
    assert not held.entity("party", WEIGHED)
    assert KeptReads(two.state, "analyst", _gov(), sources, {"party": []}, {"party": []}).entity(
        "party", WEIGHED
    )


async def test_a_names_weight_needs_the_identifiers_it_is_counted_over(two):  # noqa: F811
    # m and m_pairs count the pairs of rows that share an identifier.
    sources = [
        {**_source(2, "crm", "name"), "column_name": "name"},
        {**_source(1, "crm", "identifier"), "column_name": "name"},
    ]
    masked = _gov(**_NOT_AS_IT_IS["a mask"])
    assert not KeptReads(
        two.state, "analyst", masked, sources, {"party": []}, {"party": []}
    ).entity("party", WEIGHED)
    assert KeptReads(two.state, "analyst", _gov(), sources, {"party": []}, {"party": []}).entity(
        "party", WEIGHED
    )


@pytest.fixture
async def two_domains(steward, plane):  # noqa: F811
    """The entity fed by billing's accounts as well, which the steward reaches not."""
    await ground_name(plane[1]["accounts"])
    return SimpleNamespace(**vars(steward), accounts=plane[1]["accounts"])


async def test_a_block_counted_over_a_domain_the_steward_does_not_read_is_counted(two_domains):
    two_domains.serve(**_HELD_BACK["a mask"](two_domains.accounts))
    out = await _blocks()
    assert out["blocks"] == [] and out["hidden_count"] == 1


async def test_a_name_weighed_over_a_domain_the_steward_does_not_read_is_not_explained(
    two_domains,
):
    two_domains.serve(**_HELD_BACK["a row rule"](two_domains.accounts))
    with pytest.raises(ApiError) as refused:
        await _explanation()
    assert refused.value.code == "entity.name_not_weighted"


async def test_a_veto_names_no_node_of_a_domain_the_steward_does_not_read(two_domains):
    shown = (await _vetoes())["vetoes"]
    assert [p["joined_by"] for p in shown] == ["n||bob"]
    two_domains.serve(**_HELD_BACK["a mask"](two_domains.accounts))
    shown = (await _vetoes())["vetoes"]
    assert [p["joined_by"] for p in shown] == [None]
    assert shown[0]["rows"]


async def test_an_alias_agreement_is_a_share_of_the_statements_shown(steward, monkeypatch):
    async def alias_evidence(_entity, _domains, _found):
        return [
            Evidence(COLUMN, "A1", "a1", "b", "b", (("agreement", 0.5),), "crm", "customers", "n"),
            Evidence(
                COLUMN, "A1", "a1", "c", "c", (("agreement", 0.5),), "billing", "accounts", "n"
            ),
        ]

    monkeypatch.setattr(_entity_tables, "alias_evidence", alias_evidence)
    [shown] = (await _review())["suggestions"]
    assert [(o["canonical"], o["signals"]) for o in shown["options"]] == [("b", {"agreement": 1.0})]


async def test_an_alias_conflict_judged_over_a_domain_the_steward_does_not_read_is_counted(
    two_domains,
):
    assert (await _conflicts())["conflicts"]
    two_domains.serve(**_HELD_BACK["a mask"](two_domains.accounts))
    out = await _conflicts()
    assert out["conflicts"] == [] and out["hidden_count"] == 2


async def test_a_veto_names_no_node_matched_through_an_alias_list_the_steward_does_not_read(
    steward, monkeypatch
):
    from provisa.api import _entity_admission

    read = _entity_admission.kept_reads

    async def with_a_list(conn, role_id):
        reads = await read(conn, role_id)
        listed = {"table_id": 987654, "canonical_column": "a", "alias_column": "b"}
        reads._alias_lists = {name: [listed] for name in reads._alias_lists}
        return reads

    assert [p["joined_by"] for p in (await _vetoes())["vetoes"]] == ["n||bob"]
    monkeypatch.setattr(_entity_admission, "kept_reads", with_a_list)
    shown = (await _vetoes())["vetoes"]
    assert [p["joined_by"] for p in shown] == [None] and shown[0]["rows"]


# --- REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): crosswalk rows that are not applied ---


def _hook_on(monkeypatch, table_id: int, hook: _Hook) -> _Hook:
    for name in (
        "approval_hook",
        "approval_hook_config",
        "table_approval_hooks",
        "source_approval_hooks",
    ):
        monkeypatch.setattr(appmod.state, name, None, raising=False)
    installed = _install(appmod.state, hook, (table_id,))
    assert installed is not None
    return installed


async def test_a_steward_shown_refused_crosswalk_rows_is_asked_for_their_table(
    refused_rows,  # noqa: F811
    monkeypatch,
):
    xref = refused_rows.ids["party_xref"]
    serve_as(monkeypatch, refused_rows.ids)
    hook = _hook_on(monkeypatch, xref, _Hook())
    out = await entities_router.crosswalk_refusals(_request("entity_steward"))
    assert [r["master_id"] for r in out["refusals"]] == ["M-4"]
    [asked] = hook.asked
    assert str(xref) in asked.tables
    assert (asked.user, asked.roles, asked.operation) == (PERSON, ["entity_steward"], "query")


@pytest.mark.parametrize("answer", [{"approved": False}, {"additional_filter": "id = 1"}])
async def test_a_denial_or_a_filter_refuses_refused_crosswalk_rows(
    refused_rows,  # noqa: F811
    monkeypatch,
    answer,
):
    xref = refused_rows.ids["party_xref"]
    serve_as(monkeypatch, refused_rows.ids)
    recorded = AsyncMock(return_value=None)
    monkeypatch.setattr("provisa.audit.pipeline.write_denial", recorded)
    _hook_on(monkeypatch, xref, _Hook(**answer))
    with pytest.raises(ApprovalDenied):
        await entities_router.crosswalk_refusals(_request("entity_steward"))
    assert recorded.await_count == 1  # REQ-1386


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_refused_crosswalk_rows_a_steward_does_not_read_as_they_are_are_counted(
    refused_rows,  # noqa: F811
    monkeypatch,
    case,
):
    xref = refused_rows.ids["party_xref"]
    rules = _HELD_BACK[case](xref)
    if case == "a mask":
        rules = {"masking_rules": {(xref, "keys"): ("rule", "varchar")}}
    if case == "a column it is not served":
        rules = {"visible_columns": {xref: frozenset({"master_id"})}}
    serve_as(monkeypatch, refused_rows.ids, **rules)
    hook = _hook_on(monkeypatch, xref, _Hook())
    out = await entities_router.crosswalk_refusals(_request("entity_steward"))
    assert out == {"refusals": [], "hidden_count": 1}
    assert hook.asked == []


# --- REQ-2281 (amended 2026-12-14): names found in text, and an excluded link's raw value --------

_FOUND = {
    "entity": "text_person",
    "norm_value": "ada",
    "display_value": "Ada",
    "confidence": 0.9,
    "mentions": 3,
    "examples": ["Ada wrote"],
    "approved": False,
    "rejected": False,
    "found_by": "model",
    "text_recorded": True,
    "alias_of": None,
    "resolved_to": [],
}


@pytest.fixture
def found_names(steward, monkeypatch):
    async def found_values(_conn):
        return [_FOUND]

    monkeypatch.setattr("provisa.entities.text.found.found_values", found_values)
    return steward


async def _found(role: str = "entity_steward") -> dict:
    from provisa.api.admin import entity_text_router

    return await entity_text_router.list_found_values(_request(role))


async def test_a_steward_reading_every_scanned_text_whole_is_shown_found_names(
    found_names, monkeypatch
):
    hook = _hook_on(monkeypatch, found_names.texts, _Hook())
    out = await _found()
    assert [v["norm_value"] for v in out["values"]] == ["ada"] and out["hidden_count"] == 0
    [asked] = hook.asked
    assert str(found_names.texts) in asked.tables


@pytest.mark.parametrize("answer", [{"approved": False}, {"additional_filter": "id = 1"}])
async def test_a_denial_or_a_filter_refuses_found_names(found_names, answer, monkeypatch):
    monkeypatch.setattr("provisa.audit.pipeline.write_denial", AsyncMock(return_value=None))
    _hook_on(monkeypatch, found_names.texts, _Hook(**answer))
    with pytest.raises(ApprovalDenied):
        await _found()


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_found_names_of_a_text_the_steward_does_not_read_whole_are_counted(
    found_names, case, monkeypatch
):
    found_names.serve(**_HELD_BACK[case](found_names.texts))
    hook = _hook_on(monkeypatch, found_names.texts, _Hook())
    out = await _found()
    assert out["values"] == [] and out["hidden_count"] == 1
    assert hook.asked == []


async def test_found_names_are_counted_for_a_reader_who_is_no_steward(found_names):
    out = await _found("entity_reader")
    assert out == {
        "can_decide": False,
        "choices": {},
        "undecided": [],
        "values": [],
        "hidden_count": 1,
    }


def _exclusion(raw: str | None) -> dict:
    return {
        "id": 1,
        "hub_key": "k1",
        "reason": "not this one",
        "excluded_by": "s",
        "reversed": False,
        "reversal_reason": None,
        "domain_id": "crm",
        "table_name": "customers",
        "column_name": "name",
        "raw_value": raw,
    }


@pytest.fixture
def excluded(steward, monkeypatch):
    from provisa.api.mcp import entity_tools
    from provisa.entities import store

    # The MCP tool reads the entity's page as its caller: the caller's schema is not under test.
    monkeypatch.setattr(entity_tools, "require_role", lambda _role, _state: None)

    async def exclusions(_conn, _name):
        return [_exclusion("bob@x.com")]

    monkeypatch.setattr(store, "exclusions", exclusions)
    return steward


async def test_an_excluded_links_raw_value_is_shown_where_its_column_is_read_whole(excluded):
    from provisa.api.mcp import entity_tools

    hook = excluded.hooked(_Hook())
    page = await entities_router.get_entity(_request("entity_steward"), "party")
    assert [e.get("raw_value") for e in page["exclusions"]] == ["bob@x.com"]
    assert str(excluded.customers) in hook.asked[0].tables
    described = await entity_tools.describe_entity(
        appmod.state, "entity_steward", _request("entity_steward"), "party"
    )
    assert [e.get("raw_value") for e in described["exclusions"]] == ["bob@x.com"]


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_an_excluded_links_raw_value_of_a_column_not_read_whole_is_hidden(excluded, case):
    from provisa.api.mcp import entity_tools

    excluded.serve(**_HELD_BACK[case](excluded.customers))
    page = await entities_router.get_entity(_request("entity_steward"), "party")
    assert page["exclusions"][0]["hidden"] and "raw_value" not in page["exclusions"][0]
    described = await entity_tools.describe_entity(
        appmod.state, "entity_steward", _request("entity_steward"), "party"
    )
    assert "raw_value" not in described["exclusions"][0]


# --- REQ-2281 (amended 2026-12-14): the entity's aliases, and the edges found in a text -----------


async def _alias_of_party() -> None:
    from provisa.entities import store

    async with appmod.state.model_db.acquire() as conn:
        await store.add_negative_alias(conn, "party", "Bob", reason="noise", by=None)


async def test_an_entitys_aliases_are_shown_where_its_sources_are_read_whole(steward):
    await _alias_of_party()
    page = await entities_router.get_entity(_request("entity_steward"), "party")
    assert [a["alias"] for a in page["aliases"]] == ["Bob"] and page["hidden_aliases"] == 0


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_an_entitys_aliases_are_counted_where_a_source_is_not_read_whole(steward, case):
    await _alias_of_party()
    steward.serve(**_HELD_BACK[case](steward.customers))
    page = await entities_router.get_entity(_request("entity_steward"), "party")
    assert page["aliases"] == [] and page["hidden_aliases"] == 1


@pytest.fixture
def edges(steward, monkeypatch):
    """One edge found in the names of crm's customers."""
    from provisa.api.admin import entity_text_router

    async def list_edges(_conn):
        return [
            {
                "id": 1,
                "source_domain": "crm",
                "source_table": "customers",
                "source_column": "name",
                "section_id": "",
                "target_kind": "term",
                "target_key": "1",
                "entity": None,
                "score": 0.5,
                "mentions": 3,
                "curation_state": "found",
                "reason": None,
            }
        ]

    monkeypatch.setattr("provisa.entities.text.found.list_edges", list_edges)
    # The column's grants and the caller's domains are judged beside this rule.
    monkeypatch.setattr(entity_text_router, "_input_judge", lambda _r: lambda *_at: True)
    monkeypatch.setattr(entity_text_router, "allowed_domains_request", lambda _r: None)
    return steward


async def _edges() -> dict:
    from provisa.api.admin import entity_text_router

    return await entity_text_router.list_edges(_request("entity_steward"))


async def test_an_edge_found_in_a_text_read_whole_is_shown(edges):
    hook = edges.hooked(_Hook())
    out = await _edges()
    assert [e["mentions"] for e in out["edges"]] == [3] and out["hidden_count"] == 0
    assert str(edges.customers) in hook.asked[0].tables


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_an_edge_found_in_a_text_not_read_whole_is_counted(edges, case):
    edges.serve(**_HELD_BACK[case](edges.customers))
    out = await _edges()
    assert out["edges"] == [] and out["hidden_count"] == 1


# --- REQ-2281 (amended 2026-12-14): a value asked about is folded by the aliases its role is shown


async def _folding() -> list:
    """What each answer to a value asked about folds the alias of a name, and a negative one, to:
    a search of the hub's rows, a value resolved and a pair of names explained."""
    from provisa.api import _entity_rows, _entity_tables
    from provisa.api.mcp import entity_tools
    from provisa.entities import store

    async with appmod.state.model_db.acquire() as conn:
        await store.add_alias(conn, "party", "Robert", canonical="Bob", by=None)
        await store.add_negative_alias(conn, "party", "Nobody", reason="noise", by=None)
    read: list[str] = []

    async def governed(sql, _role):
        read.append(sql)
        return []

    async def built(_state, _kind) -> set[str]:
        return {"party"}

    weighed: list[list[str]] = []

    async def name_weights(_name, _domains, names):
        weighed.append(names)
        return {}

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(_entity_rows, "_governed", governed)
        patched.setattr(entity_tools, "_built", built)
        await _entity_rows.find_rows(appmod.state.model_db, "party", "ober", "entity_steward")
        searched = read.copy()
        await _entity_rows.find_rows(appmod.state.model_db, "party", "nobody", "entity_steward")
        negative = len(read) == len(searched)
        read.clear()
        patched.setattr(entity_tools, "_governed", governed)
        patched.setattr(entity_tools, "require_role", lambda _role, _state: None)
        patched.setattr(_entity_tables, "name_weights", name_weights)
        patched.setattr(
            _entity_tables, "entity_store", lambda *_a: SimpleNamespace(matches_fuzzy=True)
        )
        asked = (appmod.state, "entity_steward", _request("entity_steward"), "party")
        await entity_tools.resolve_entity(*asked, "Robert", min_score=0.5)
        said = await entity_tools.resolve_entity(*asked, "Nobody")
        with pytest.raises(ApiError):
            await entities_router.name_explanation(
                _request("entity_steward"), "party", "x", "Robert"
            )
    return [
        any("'bob'" in sql for sql in searched),
        negative,
        any("'bob'" in sql for sql in read),
        said.get("negative_alias", False),
        weighed[-1],
    ]


async def test_a_value_is_folded_by_the_aliases_its_role_is_shown(steward):
    hook = steward.hooked(_Hook())
    assert await _folding() == [True, True, True, True, ["bob"]]
    assert all(str(steward.customers) in asked.tables for asked in hook.asked)


@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_a_value_is_its_own_where_the_aliases_are_not_shown(steward, case):
    steward.serve(**_HELD_BACK[case](steward.customers))
    assert await _folding() == [False, False, False, False, ["robert"]]


# --- REQ-2281 (amended 2026-12-23): what names an alias is answered to a role shown the aliases ---


async def _refusal_of(read: str) -> ApiError:
    """The refusal of party, whose aliases its rules fold together, by each read that builds it."""
    from provisa.api import _entity_rows
    from provisa.api.mcp import entity_tools

    request = _request("entity_steward")
    asked = (appmod.state, "entity_steward", request, "party")
    db = appmod.state.model_db
    reads = {
        "a value resolved": lambda: entity_tools.resolve_entity(*asked, "x"),
        "a search": lambda: _entity_rows.find_rows(db, "party", "x", "entity_steward"),
        "every row": lambda: _entity_rows.find_rows(db, "party", "", "entity_steward"),
        "a pair explained": lambda: entities_router.name_explanation(request, "party", "x", "y"),
        "the suggestions": lambda: entity_alias_review_router.review(request),
        "an edit": lambda: entities_router.update_entity(
            _request("entity_steward", {"disclosure": "count"}), "party"
        ),
        "a refresh": lambda: entities_router.refresh_entity(request, "party"),
    }
    with pytest.raises((ApiError, EntityRefused)) as refused:
        await reads[read]()
    return refused.value  # type: ignore[return-value]


_BUILDS = [
    "a value resolved",
    "a search",
    "every row",
    "a pair explained",
    "the suggestions",
    "an edit",
    "a refresh",
]


@pytest.fixture
async def folded(steward, monkeypatch):
    """The steward of an entity two of whose aliases its name rules fold together."""
    from provisa.api.mcp import entity_tools

    await _aliases_that_fold_together(appmod.state.model_db)
    _refresh_builds_from_the_store(monkeypatch)
    monkeypatch.setattr(entity_tools, "require_role", lambda *_a: None)
    return steward


@pytest.mark.parametrize("read", _BUILDS)
async def test_aliases_that_fold_together_are_named_to_a_role_shown_them(folded, read):
    refused = await _refusal_of(read)
    assert refused.code == "entity.aliases_fold_together"
    assert refused.params == {"entity": "party", "alias": "acme inc", "other": "Acme, Inc"}


@pytest.mark.parametrize("read", _BUILDS)
async def test_a_refusal_names_the_entity_alone_to_a_role_not_shown_its_aliases(folded, read):
    folded.serve(**_HELD_BACK["a mask"](folded.customers))
    refused = await _refusal_of(read)
    assert refused.code == "entity.aliases_fold_together"
    assert refused.params == {"entity": "party"}
    assert "acme" not in str(getattr(refused, "detail", refused)).lower()


@pytest.mark.parametrize("shown", [True, False])
async def test_the_entitys_page_names_a_stale_alias_to_a_role_shown_it(steward, shown):
    await _stale_alias(appmod.state.model_db)
    if not shown:
        steward.serve(**_HELD_BACK["a mask"](steward.customers))
    with pytest.raises(ApiError) as refused:
        await entities_router.get_entity(_request("entity_steward"), "party")
    assert refused.value.code == "entity.alias_without_text"
    assert refused.value.params == {"entity": "party", **({"aliases": "bobby"} if shown else {})}
    assert ("bobby" in str(refused.value.detail)) is shown


async def test_a_failed_refresh_records_the_entity_and_no_alias(folded, monkeypatch):
    from provisa.entities import views
    from provisa.entities.runner import ScanBook

    book = ScanBook()
    monkeypatch.setattr(_entity_tables, "scan_book", lambda: book)
    with pytest.raises(EntityRefused):
        await views.refresh(appmod.state, {"party"}, edges=False)
    status = book.status("party")
    assert status.state == "failed" and "party" in str(status.error)
    assert "acme" not in str(status.error).lower()


@pytest.mark.parametrize(("disclosure", "counted"), [("count", 1), ("hidden", None)])
async def test_hidden_aliases_are_counted_as_the_entitys_disclosure_says(
    steward, monkeypatch, disclosure, counted
):
    from provisa.api.mcp import entity_tools
    from provisa.entities import store

    monkeypatch.setattr(entity_tools, "require_role", lambda _role, _state: None)
    await _alias_of_party()
    async with appmod.state.model_db.acquire() as conn:
        await store.update_entity(conn, "party", disclosure=disclosure)
    steward.serve(**_HELD_BACK["a mask"](steward.customers))
    request = _request("entity_steward")
    page = await entities_router.get_entity(request, "party")
    described = await entity_tools.describe_entity(appmod.state, "entity_steward", request, "party")
    assert [page["hidden_aliases"], described["hidden_aliases"]] == [counted, counted]


@pytest.mark.parametrize("whole", [True, False])
async def test_a_name_a_stewards_alias_alone_gives_is_shown_with_the_aliases(
    steward, monkeypatch, whole
):
    """A column alias mapped to its row's own name and to one a steward's alias gives: the second
    is an alias of the entity, which every source of it must be read whole for."""
    at = {"entity": "party", "domain_id": "crm", "table_name": "customers", "column_name": "aka"}
    rows = [
        {**at, "raw_value": "BB", "alias": "bb", "canonical": c, "conflict": True, "stewards": s}
        for c, s in (("big board", False), ("international business machines", True))
    ]

    async def column_aliases(_name, _domains):
        return rows

    async def alias_evidence(_entity, _domains, _found):
        return alias_review.conflicting(rows)

    monkeypatch.setattr(_entity_tables, "column_aliases", column_aliases)
    monkeypatch.setattr(_entity_tables, "alias_evidence", alias_evidence)
    if not whole:  # a column feeding the entity in no name's nor alias's role
        steward.serve(masking_rules={(steward.texts, "email"): ("rule", "varchar")})
    conflicts, review = await _conflicts(), await _review()
    shown = {r["canonical"] for r in conflicts["conflicts"]}
    offered = {o["canonical"] for s in review["suggestions"] for o in s["options"]}
    wanted = {"big board"} | ({"international business machines"} if whole else set())
    assert (shown, offered) == (wanted, wanted)
    assert conflicts["hidden_count"] == (0 if whole else 1)
