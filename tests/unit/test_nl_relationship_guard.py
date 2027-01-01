# Copyright (c) 2026 Kenneth Stott
# Canary: dfa6030b-21cf-4ce5-9c64-97b947757659
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-603: the SQL of SQL / Cypher, any join carries the relationship guard's opt-out, so a role whose flag allows
the bypass runs a join outside the approved relationships and a role whose flag does not is still
refused V002 -- one bypass rule, no NL-only one. No other choice's carries it. Governed for real:
the pipeline's own V002 check over a two-table domain with no approved join."""

# Requirements: REQ-603

from __future__ import annotations

import pytest

from provisa.agents.contract import ANY_JOIN, API, SQL_CYPHER
from provisa.nl.runner import GUARD_OPT_OUT, choice_in_force, nl_may_bypass, written_sql
from tests.unit.test_high_security_relationship_guard import (
    _GUARD_OFF,
    _UNAPPROVED_JOIN,
    _ctx,
    _route,
    _state,
)

pytestmark = pytest.mark.asyncio

_GUARDED = {"id": "modeler", "capabilities": [], "domain_access": ["*"]}


async def _governs(monkeypatch, role: dict, sql: str) -> str:
    """'' when the statement clears governance, else the refusal (this state stops short of a
    route, so a statement that clears governance still raises -- with no V002)."""
    with pytest.raises(Exception) as raised:  # noqa: PT011 -- asserting which refusal it is
        await _route(monkeypatch, role=role, security_high=False, sql=sql)
    return str(raised.value)


async def test_only_any_join_opts_out_of_the_guard():
    assert written_sql(_UNAPPROVED_JOIN, _ctx(), any_join=True).splitlines()[0] == GUARD_OPT_OUT
    assert "relationship-guard" not in written_sql(_UNAPPROVED_JOIN, _ctx(), any_join=False)


async def test_any_join_runs_an_unapproved_join_for_a_role_whose_flag_allows_it(monkeypatch):
    sql = written_sql(_UNAPPROVED_JOIN, _ctx(), any_join=True)
    assert "V002" not in await _governs(monkeypatch, _GUARD_OFF, sql)


async def test_any_join_is_refused_v002_for_a_role_whose_flag_does_not(monkeypatch):
    sql = written_sql(_UNAPPROVED_JOIN, _ctx(), any_join=True)
    assert "V002" in await _governs(monkeypatch, _GUARDED, sql)


@pytest.mark.parametrize("role", [_GUARD_OFF, _GUARDED], ids=["bypass-allowed", "guarded"])
async def test_sql_cypher_is_refused_v002_whatever_the_flag(monkeypatch, role):
    sql = written_sql(_UNAPPROVED_JOIN, _ctx(), any_join=False)
    assert "V002" in await _governs(monkeypatch, role, sql)


async def test_only_a_role_that_may_bypass_is_answered_with_any_join():
    allowed = _state(role=_GUARD_OFF, security_high=False)
    guarded = _state(role=_GUARDED, security_high=False)
    high = _state(role=_GUARD_OFF, security_high=True)
    assert nl_may_bypass("modeler", allowed) and not nl_may_bypass("modeler", guarded)
    assert not nl_may_bypass("modeler", high)
    assert choice_in_force(ANY_JOIN, "modeler", allowed) == ANY_JOIN
    for held in (guarded, high):
        assert choice_in_force(ANY_JOIN, "modeler", held) == SQL_CYPHER
    for choice in (API, SQL_CYPHER):
        assert choice_in_force(choice, "modeler", allowed) == choice


async def test_a_v002_refusal_names_the_two_tables_it_is_for(monkeypatch):
    """The refusal is a GovernanceRefused (a PermissionError as before) whose V002 names the pair
    of registered tables, so the NL retry can be given the path between them."""
    from provisa.compiler.sql_validator import GovernanceRefused

    with pytest.raises(GovernanceRefused) as raised:
        await _route(monkeypatch, role=_GUARDED, security_high=False, sql=_UNAPPROVED_JOIN)
    (v002,) = [v for v in raised.value.violations if v.code == "V002"]
    assert v002.tables is not None and len(set(v002.tables)) == 2


async def test_the_retry_is_given_the_path_the_refused_tables_have(monkeypatch):
    """The runner reads the refusal's pairs against the role's graph: the registered path, or
    that there is none -- what the model is given back with the refusal."""
    from types import SimpleNamespace

    from provisa.compiler.sql_validator import GovernanceRefused, ValidationViolation
    from provisa.nl import runner
    from tests.unit.test_nl_relationship_hints import _LM

    monkeypatch.setattr(runner, "role_surface", lambda _state, _role: SimpleNamespace(context=None))
    monkeypatch.setattr(runner, "_build_cypher_label_map", lambda _ctx, _role, _state: _LM)
    refused = GovernanceRefused([ValidationViolation("V002", "Invalid JOIN: ...", tables=(1, 3))])
    assert runner._relationship_hints(refused, "modeler", SimpleNamespace()) == [
        "sales.orders and sales.regions are related along a registered relationship: "
        "JOIN sales.customers ON orders.customer_id = customers.id "
        "JOIN sales.regions ON customers.region_id = regions.id"
    ]
