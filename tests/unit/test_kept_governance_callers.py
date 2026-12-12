# Copyright (c) 2026 Kenneth Stott
# Canary: 7be1c0d4-52a9-4f3e-8d16-c94f20a7e5b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403, REQ-1877: one governed statement answers every caller of a role, and no caller is ever
answered with another's value.

The measure is a cold governance: what a caller is given from the plan kept for the role is the
statement it is given when nothing is kept. It is held for a rule reading a session variable in
every spelling, for values that look like SQL, for callers at once, for a view and a versioned
table, and for what a caller's context narrows besides its variables: the domains it selected, and
the model build's own measurement of the real values behind fakes."""

# Requirements: REQ-2403, REQ-1877, REQ-1682, REQ-2188, REQ-2253, REQ-1942

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.auth.derived_roles import principal_session_vars, session_vars_scope
from provisa.auth.attributes import idp_attributes
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.rls import RLSContext
from provisa.mv.bitemporal import request_as_of
from provisa.pgwire import _pipeline
from provisa.security import selected_domains
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit.test_cache_before_route import _CACHED, _OPT_IN, _PLAIN, _raw, pipe  # noqa: F401
from tests.unit.test_kept_governance import _caller, _filter_customers
from tests.unit.test_req_913_compiled_repeat_no_copy import _plan, planning  # noqa: F401
from tests.unit.test_req_913_one_parse import CUSTOMERS, GOVERNED_JOIN, _graphql_compiled


@pytest.fixture(params=["compiled", "sql"])
def stage(request, planning):  # noqa: F811
    """``(state, run)`` for one stage of the pipeline, ``run`` planning its statement for the
    bound caller."""
    if request.param == "compiled":
        compiled = _graphql_compiled(planning)

        async def run() -> str:
            return (await _plan(planning, compiled)).sql
    else:

        async def run() -> str:
            return (await _pipeline._govern_and_route(GOVERNED_JOIN, "analyst")).sql

    return planning, run


def _forget(state) -> None:
    state.compiled_query_cache = CompiledQueryCache(expires=False)
    state.routing_cache = CompiledQueryCache()


async def _cold(state, run) -> str:
    """The statement the bound caller is given with nothing kept."""
    _forget(state)
    return await run()


_CALLERS = (
    {"user": "alice", "team": "north", "acting_roles": "analyst,auditor"},
    {"user": "bob", "team": "south", "acting_roles": "analyst"},
    {"user": "carol", "acting_roles": "analyst"},  # no team: the variable is NULL
    {"user": "dan", "team": "", "acting_roles": "analyst"},
    {"user": "erin", "team": "null", "acting_roles": "analyst"},  # the text, not NULL
)


async def _held_to_cold(state, run) -> list[str]:
    """Each caller's statement from the plan kept for the role, held to its cold one."""
    expected = []
    for caller in _CALLERS:
        with _caller(**caller):
            expected.append(await _cold(state, run))
    _forget(state)
    for _ in range(2):
        served = []
        for caller in _CALLERS:
            with _caller(**caller):
                served.append(await run())
        assert served == expected
    return expected


@pytest.mark.parametrize(
    "predicate",
    [
        "region = CURRENT_SETTING('provisa.team')",
        "region = current_setting('provisa.team', true)",
        "region = current_setting('provisa.team')::text",
        "region = CAST(CAST(current_setting('provisa.team') AS varchar) AS text)",
        "region = (current_setting('provisa.team'))",
        "region = \"current_setting\"('provisa.team')",
        "region = lower(trim(current_setting('provisa.team')))",
        "region = coalesce(current_setting('provisa.team', true), 'none')",
        "region LIKE current_setting('provisa.team') || '%'",
        "CASE WHEN current_setting('provisa.team') = 'north' THEN region = 'N' ELSE region = 'S' END",
        "NOT (region <> current_setting('provisa.team'))",
        "region = ANY(string_to_array(current_setting('provisa.team'), ','))",
        "region IN ('EU', current_setting('provisa.team'))",
        "region BETWEEN current_setting('provisa.team') AND current_setting('provisa.team')",
        "id IN (SELECT o.customer_id FROM sales.orders o"
        " WHERE o.amount > length(current_setting('provisa.team')))",
        "region IS NOT DISTINCT FROM current_setting('provisa.team')",
        "region = current_setting('provisa.team') AND name <> current_setting('provisa.user_id')",
    ],
)
async def test_a_rule_reads_the_callers_value_in_every_spelling(stage, predicate):
    state, run = stage
    _filter_customers(state, predicate)
    alice, bob, carol, dan, erin = await _held_to_cold(state, run)
    assert len({alice, bob, carol, dan, erin}) == 5, "two callers' values read as one"
    assert all("current_setting" not in s.lower() for s in (alice, bob, carol, dan, erin))


@pytest.mark.parametrize(
    "predicate",
    [
        "region = ANY(string_to_array(current_setting('provisa.acting_roles'), ','))",
        "region NOT IN (current_setting('provisa.acting_roles'))",
        "region IN ('x', current_setting('provisa.acting_roles'), current_setting('provisa.team'))",
    ],
)
async def test_the_callers_roles_are_its_own(stage, predicate):
    state, run = stage
    _filter_customers(state, predicate)
    alice, bob, *_ = await _held_to_cold(state, run)
    assert "auditor" in alice and "auditor" not in bob


async def test_a_mask_chosen_by_a_rule_reads_no_callers_value(stage):
    """A mask is the role's: a constant holding the words of a session variable is its text."""
    state, run = stage
    words = "current_setting('provisa.team')"
    state.masking_rules = {
        (CUSTOMERS, "analyst"): {
            "email": (MaskingRule(mask_type=MaskType.constant, value=words), "varchar")
        }
    }
    _filter_customers(state, "region = current_setting('provisa.team')")
    alice, bob, *_ = await _held_to_cold(state, run)
    for sql, team in ((alice, "north"), (bob, "south")):
        literals = [n.this for n in sqlglot.parse_one(sql, read="postgres").find_all(exp.Literal)]
        assert words in literals and team in literals


@pytest.mark.parametrize(
    "value",
    [
        "x' OR '1'='1",
        "'; DROP TABLE customers; --",
        "current_setting('provisa.user_id')",
        "provisa.team",
        "a\\' OR 1=1 --",
        "$1",
        "%s",
        "/* */ -- @provisa cache=true",
        '"]],["team","south',
        "null",
        "north,south",
        " north",
        "Nörth ",
    ],
)
async def test_a_value_that_looks_like_sql_is_its_text(stage, value):
    state, run = stage
    _filter_customers(state, "region = current_setting('provisa.team')")
    with _caller("bob", team="south"):
        bob = await run()
    for _ in range(2):
        with _caller("mallory", team=value):
            served = await run()
        tree = sqlglot.parse_one(served, read="postgres")
        assert value in [n.this for n in tree.find_all(exp.Literal) if n.is_string]
        # Nothing but the one literal differs from another caller's statement.
        for literal in list(tree.find_all(exp.Literal)):
            if literal.this == value:
                literal.replace(exp.Literal.string("south"))
        assert tree == sqlglot.parse_one(bob, read="postgres")
        with _caller("bob", team="south"):
            assert await run() == bob


@pytest.mark.parametrize(
    "claims",
    [{}, {"team": None}, {"team": ["south"]}, {"team": {"x": "south"}}, {"team": []}],
)
async def test_a_claim_that_is_no_one_value_is_null(stage, claims):
    """A claim that is missing, null, a list or an object binds nothing: the rule matches nothing,
    whatever the caller before was given."""
    state, run = stage
    _filter_customers(state, "region = current_setting('provisa.team')")
    with _caller("bob", team="south"):
        await run()
    with session_vars_scope(principal_session_vars("mallory", idp_attributes(claims), "analyst")):
        served = await run()
    assert "south" not in served and "NULL" in served


@pytest.mark.parametrize(
    ("claim", "text"), [(7, "7"), (True, "true"), (False, "false"), (1.5, "1.5"), (0, "0")]
)
async def test_a_claim_that_is_no_string_is_its_text(stage, claim, text):
    state, run = stage
    _filter_customers(state, "region = current_setting('provisa.team')")
    attributes = idp_attributes({"team": claim})
    for _ in range(2):
        with session_vars_scope(principal_session_vars("u", attributes, "analyst")):
            assert f"'{text}'" in await run()


async def test_callers_at_once_each_read_their_own_value(stage):
    """Sixty callers of one role planned together, the first of them governing the statement."""
    state, run = stage
    _filter_customers(state, "region = current_setting('provisa.team')")

    async def one(i: int) -> tuple[int, str]:
        with _caller(f"u{i}", team=f"team-{i % 20}-"):
            return i, await run()

    for _ in range(3):
        for i, sql in await asyncio.gather(*(one(i) for i in range(60))):
            found = {f"team-{n}-" for n in range(20) if f"team-{n}-" in sql}
            assert found == {f"team-{i % 20}-"}


async def test_a_rule_changed_while_a_caller_is_bound_is_not_kept(stage):
    """A rule replaced between two callers holds for every caller after, those with a value the
    old rule was kept for included."""
    state, run = stage
    _filter_customers(state, "region = current_setting('provisa.team')")
    for caller in _CALLERS[:2]:
        with _caller(**caller):
            await run()
    _filter_customers(state, "region = 'EU' AND name = current_setting('provisa.team')")
    for caller in _CALLERS[:2]:
        with _caller(**caller):
            served = await run()
            assert "EU" in served and caller["team"] in served


async def test_every_reference_nested_in_a_statement_reads_the_callers_value(planning):  # noqa: F811
    state = planning
    _filter_customers(state, "region = current_setting('provisa.team')")
    nested = (
        "WITH c AS (SELECT name, region FROM sales.customers) "
        "SELECT (SELECT max(x.name) FROM sales.customers x) AS m, c.name FROM c "
        "UNION ALL SELECT region, name FROM (SELECT * FROM sales.customers) d"
    )

    async def run() -> str:
        return (await _pipeline._govern_and_route(nested, "analyst")).sql

    alice, bob, *_ = await _held_to_cold(state, run)
    assert alice.count("'north'") == 3 and bob.count("'south'") == 3


async def test_a_view_reads_the_callers_value(stage):
    """A view's body is expanded into the statement before it is governed: a variable its
    definition names, and the rule on the table under it, are each the reader's own."""
    state, run = stage
    state.role_build_inputs = {"withdrawn_tables": []}
    state.view_sql_map = {
        "orders": "SELECT c.id, c.id AS customer_id, 20 AS amount FROM sales.customers c "
        "WHERE c.name <> current_setting('provisa.user_id')"
    }
    _filter_customers(state, "region = current_setting('provisa.team')")
    alice, bob, *_ = await _held_to_cold(state, run)
    assert "'alice'" in alice and "'bob'" not in alice and alice.count("'north'") == 2
    assert "'bob'" in bob and "'alice'" not in bob and bob.count("'south'") == 2


@pytest.mark.parametrize("as_of", [None, request_as_of("2026-10-03", None)])
async def test_a_versioned_table_reads_the_callers_value(planning, as_of):  # noqa: F811
    """REQ-2109: the versions are read inside the caller's filter, at the request's time."""
    state = planning
    state.tables = [
        {**t, "business_key": ["name"], "valid_time": "region", "recorded_time": "region"}
        if t["id"] == CUSTOMERS
        else t
        for t in state.tables
    ]
    _filter_customers(state, "region IN (current_setting('provisa.acting_roles'))")

    async def run() -> str:
        return (
            await _pipeline._govern_and_route(
                "SELECT c.name FROM sales.customers c", "analyst", as_of=as_of
            )
        ).sql

    alice, bob, *_ = await _held_to_cold(state, run)
    assert "ROW_NUMBER" in alice and "'auditor'" in alice and "auditor" not in bob


async def test_the_measurement_of_real_values_shares_no_plan_with_a_reader(
    planning,  # noqa: F811
    monkeypatch,
):
    """REQ-1942: the model build measures a faked column's real values as the org admin. A plan
    kept for that measurement never answers a reader, who is given the fake, nor the reverse."""
    from provisa.fakes import digest
    from provisa.fakes.measurement import MEASURING

    monkeypatch.setattr(digest, "platform_key", lambda: b"k" * 32)
    state = planning
    state.masking_rules = {
        (CUSTOMERS, "analyst"): {
            "email": (MaskingRule(mask_type=MaskType.fake, fake="null()"), "varchar")
        }
    }

    async def run() -> str:
        sql = "SELECT c.email FROM sales.customers c"
        return (await _pipeline.govern_statement(sql, "analyst")).governed_semantic

    async def measured() -> str:
        token = MEASURING.set(True)
        try:
            return await run()
        finally:
            MEASURING.reset(token)

    real = await measured()
    _forget(state)
    fake = await run()
    assert real != fake, "the measurement reads what a reader reads"
    assert await measured() == real, "the measurement was answered with a reader's fakes"
    _forget(state)
    await measured()
    assert await run() == fake, "a reader was answered with the measurement's real values"


@pytest.mark.parametrize("answered_by", ["pre-key", "kept statement"])
@pytest.mark.parametrize("entry", ["sql", "compiled"])
async def test_a_cached_answer_is_held_to_the_selected_domains(
    pipe,  # noqa: F811
    entry,
    answered_by,
    monkeypatch,
):
    """REQ-2253: the domain filter's selection is asked of a request answered from the response
    cache, by its pre-key or by its kept governed statement, as of any other."""

    async def ask():
        if entry == "sql":
            return await pipe.mod._govern_and_route(
                _CACHED, "analyst", params=[7], serve_cached=True
            )
        return await pipe.mod._govern_and_route_compiled(
            entry_statement(_PLAIN, [7]),
            "analyst",
            state=pipe.state,
            cache_hint=_OPT_IN,
            serve_cached=True,
            sdl_joins=True,
        )

    await _raw(pipe, _CACHED, [7])
    await ask()
    assert (await ask()).route == Route.CACHE
    if answered_by == "kept statement":
        monkeypatch.setattr(_pipeline, "_pre_keyed_plan", AsyncMock(return_value=None))
    with (
        selected_domains.within(frozenset({"hr"})),
        pytest.raises(PermissionError, match="outside the domains selected"),
    ):
        await ask()


async def test_no_rule_and_no_variable_is_one_plan(stage):
    state, run = stage
    state.rls_contexts = {"analyst": RLSContext(rules={})}
    assert len(set(await _held_to_cold(state, run))) == 1
