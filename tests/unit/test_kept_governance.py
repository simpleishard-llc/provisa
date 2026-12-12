# Copyright (c) 2026 Kenneth Stott
# Canary: 2c8f51d3-6b94-4e07-9a1d-d7350be6f84a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403: a role's rights, row filters and masks are decided once per statement, role and model
version, and kept with the plan.

A repeat by ANY caller of the role -- another person, or the same one under a refreshed token,
whose claims are session variables -- is a lookup: nothing is validated, no governance context is
built and no row filter or mask is applied again. A row filter that names a session variable still
reads each caller's own value: the value is written into the kept governed statement, which is
kept for that value. A new model version, or another role, decides again. Both stages of the one
pipeline are held to it: compiled statements (GraphQL, Cypher, REST, gRPC) and SQL text."""

# Requirements: REQ-2403, REQ-1877, REQ-1682, REQ-1176

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import pytest

from provisa.auth.derived_roles import session_vars_scope
from provisa.compiler.rls import RLSContext
from provisa.pgwire import _pipeline
from tests.unit.test_req_913_compiled_repeat_no_copy import _plan, planning  # noqa: F401
from tests.unit.test_req_913_one_parse import (
    CUSTOMERS,
    GOVERNED_JOIN,
    _graphql_compiled,
    as_rule,
)

_Run = Callable[[], Awaitable]


def _caller(user: str, **attributes: str):
    """The session variables one caller's request binds (``principal_session_vars``): the claims
    of its own token among them, new in every token."""
    return session_vars_scope({"user_id": user, "role": "analyst", **attributes})


def _filter_customers(state, predicate: str) -> None:
    state.rls_contexts = {"analyst": RLSContext(rules={CUSTOMERS: as_rule(predicate)})}


@pytest.fixture(params=["compiled", "sql"])
def governed(request, planning, monkeypatch):  # noqa: F811
    """``(state, run, calls)`` for one stage: ``run`` plans the stage's statement for the bound
    caller, ``calls`` counts each derivation of governance."""
    from provisa.compiler import sql_validator, stage2

    calls = {"context": 0, "govern": 0, "validate": 0}

    def count(module, name: str, key: str) -> None:
        real = getattr(module, name)

        def counted(*args, **kwargs):  # type: ignore[no-untyped-def]
            calls[key] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(module, name, counted)

    count(stage2, "build_governance_context", "context")
    count(stage2, "govern", "govern")
    count(sql_validator, "validate_sql", "validate")

    if request.param == "compiled":
        compiled = _graphql_compiled(planning)

        async def run():  # type: ignore[no-untyped-def]
            return await _plan(planning, compiled)
    else:

        async def run():  # type: ignore[no-untyped-def]
            return await _pipeline._govern_and_route(GOVERNED_JOIN, "analyst")

    return planning, run, calls


_NOTHING = {"context": 0, "govern": 0, "validate": 0}


def _reset(calls: dict[str, int]) -> None:
    calls.update(_NOTHING)


async def test_a_repeat_by_any_caller_of_the_role_derives_nothing(governed):
    _state, run, calls = governed
    with _caller("alice", jti="t-1"):
        first = await run()
    assert calls == {"context": 1, "govern": 1, "validate": 1}
    _reset(calls)
    with _caller("alice", jti="t-1"):
        again = await run()
    with _caller("alice", jti="t-2"):  # her token refreshed
        refreshed = await run()
    with _caller("bob", jti="t-3", department="claims"):
        other = await run()
    assert first.sql == again.sql == refreshed.sql == other.sql
    assert "EU" in first.sql and "***" in first.sql, "the role's filter and mask are in the plan"
    assert calls == _NOTHING


async def test_a_filter_on_a_session_variable_reads_each_callers_value(governed):
    state, run, calls = governed
    _filter_customers(state, "region = current_setting('provisa.team')")
    with _caller("alice", team="north"):
        alice = await run()
    assert calls == {"context": 1, "govern": 1, "validate": 1}
    _reset(calls)
    with _caller("bob", team="south"):
        bob = await run()
    with _caller("carol"):  # no value bound: NULL, which matches nothing
        carol = await run()
    with _caller("alice", team="north", jti="t-2"):
        again = await run()
    assert "'north'" in alice.sql and "'south'" not in alice.sql
    assert "'south'" in bob.sql and "'north'" not in bob.sql
    assert "'north'" not in carol.sql and "'south'" not in carol.sql and "NULL" in carol.sql
    assert again.sql == alice.sql
    assert all("current_setting" not in p.sql.lower() for p in (alice, bob, carol))
    assert calls == _NOTHING, "a caller's value re-derived the role's governance"


async def test_a_variable_of_several_values_reads_as_the_callers_list(governed):
    """REQ-2188: ``acting_roles`` in an IN is one literal per role the caller acts as."""
    state, run, calls = governed
    _filter_customers(state, "region IN (current_setting('provisa.acting_roles'))")
    with _caller("alice", acting_roles="analyst,auditor"):
        two = await run()
    _reset(calls)
    with _caller("bob", acting_roles="analyst"):
        one = await run()
    assert "'auditor'" in two.sql and "'analyst'" in two.sql
    assert "'analyst,auditor'" not in two.sql
    assert "'analyst'" in one.sql and "'auditor'" not in one.sql
    assert calls == _NOTHING


@pytest.mark.parametrize("change", ["model version", "row filter", "mask", "rights"])
async def test_a_model_change_derives_again(governed, change):
    state, run, calls = governed
    with _caller("alice"):
        await run()
    _reset(calls)
    if change == "model version":
        state.schema_version += 1
    elif change == "row filter":
        _filter_customers(state, "region = 'US'")
    elif change == "mask":
        state.masking_rules = {}
    else:
        state.roles = {"analyst": {**state.roles["analyst"]}}
    with _caller("alice"):
        plan = await run()
    assert calls["context"] == 1 and calls["govern"] == 1, calls
    if change == "row filter":
        assert "'US'" in plan.sql and "'EU'" not in plan.sql
    if change == "mask":
        assert "***" not in plan.sql


async def test_a_value_kept_under_an_old_model_is_not_served(governed):
    state, run, calls = governed
    _filter_customers(state, "region = current_setting('provisa.team')")
    with _caller("alice", team="north"):
        await run()
    _filter_customers(state, "region <> current_setting('provisa.team')")
    with _caller("alice", team="north"):
        plan = await run()
    assert "<> " in plan.sql


async def test_every_caller_of_a_kept_statement_is_given_a_stamp_of_its_own(planning):  # noqa: F811
    """REQ-1176: a provenance stamp is issued per plan. What callers share is the decisions, never
    the stamp -- nor when the statement's first callers arrive at once, and the later finds the
    earlier's bound form kept."""
    _filter_customers(planning, "region = current_setting('provisa.team')")

    async def governed_for(user: str):  # type: ignore[no-untyped-def]
        with _caller(user, team="north"):
            return await _pipeline.govern_statement(GOVERNED_JOIN, "analyst")

    at_once = await asyncio.gather(*(governed_for(user) for user in ("alice", "bob", "carol")))
    later = [await governed_for("bob"), await governed_for("alice")]
    stamps = [g.stamp for g in (*at_once, *later)]
    assert len(set(stamps)) == len(stamps)
    assert all(_pipeline.stamp_is_valid(stamp) for stamp in stamps)


async def test_another_role_derives_its_own(governed, monkeypatch):
    state, _run, calls = governed
    state.contexts = {**state.contexts, "auditor": state.contexts["analyst"]}
    state.rls_contexts = {**state.rls_contexts, "auditor": RLSContext(rules={})}
    state.roles = {**state.roles, "auditor": {**state.roles["analyst"], "id": "auditor"}}
    state.tables = [
        {
            **t,
            "columns": [{**c, "visible_to": ["analyst", "auditor"]} for c in t["columns"]],
        }
        for t in state.tables
    ]
    analyst = await _pipeline._govern_and_route(GOVERNED_JOIN, "analyst")
    _reset(calls)
    auditor = await _pipeline._govern_and_route(GOVERNED_JOIN, "auditor")
    assert calls["context"] == 1 and calls["govern"] == 1
    assert "'EU'" in analyst.sql and "'EU'" not in auditor.sql


async def test_rows_a_command_answered_one_caller_are_never_kept(planning, monkeypatch):  # noqa: F811
    """A statement composing a registered command holds the rows the command answered this caller
    with: they are in the statement, so it is governed per call and never another caller's."""
    ran = []
    # The pre-governance stage remembers, per process and generation, a shape composing no command.
    planning.schema_boot_id = "composes-a-command"

    async def localize(_tree, _role_id, _state):  # type: ignore[no-untyped-def]
        ran.append(1)
        return True

    monkeypatch.setattr(_pipeline, "_localize_inline_commands", localize)
    for user in ("alice", "alice", "bob"):
        with _caller(user):
            await _pipeline._govern_and_route(GOVERNED_JOIN, "analyst")
    assert len(ran) == 3


async def test_a_kept_statement_is_held_to_the_selected_domains(planning):  # noqa: F811
    """REQ-2253: the domain filter's selection is asked per call, of a kept statement too."""
    from provisa.security import selected_domains

    await _pipeline._govern_and_route(GOVERNED_JOIN, "analyst")
    with (
        selected_domains.within(frozenset({"hr"})),
        pytest.raises(PermissionError, match="outside the domains selected"),
    ):
        await _pipeline._govern_and_route(GOVERNED_JOIN, "analyst")


async def test_a_new_caller_costs_what_a_repeat_costs(governed):
    """Micro-benchmark: microseconds per request of the kept plan, when every request is a new
    token's against when it is the same one's."""
    _state, run, _calls = governed

    async def per_call(jti: Callable[[int], str], n: int = 300) -> float:
        start = time.perf_counter()
        for i in range(n):
            with _caller("alice", jti=jti(i)):
                await run()
        return (time.perf_counter() - start) / n * 1e6

    await per_call(lambda _i: "warm")
    same = min([await per_call(lambda _i: "t") for _ in range(3)])
    new = min([await per_call(lambda i, r=r: f"{r}-{i}") for r in range(3)])
    print(f"\nkept governance: {same:.1f} us same token, {new:.1f} us new token per request")
    assert new < 2 * same, f"{new:.1f} us with a new token, {same:.1f} us with the same"
