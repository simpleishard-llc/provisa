# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 01e50193-1f5f-4936-9a40-b5d9049bb4f1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The name a governed relation carries a join key under (``domain_policy.KEY_MARK``) is one of
Provisa's own names (REQ-266): a statement that gives or reads one is refused naming V008, an
approved join on the key answers (REQ-603), and the name is in no text a client is sent or a
record keeps (REQ-039)."""

# Requirements: REQ-039, REQ-266, REQ-603

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot.expressions as exp

from provisa.api.engine_error_names import client_text
from provisa.compiler.governed_relation import OWN_IDENTIFIER
from provisa.compiler.sql_types import JoinMeta
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.core import domain_policy
from provisa.core.domain_policy import KEY_MARK
from provisa.executor import stats
from provisa.executor.explain import explained_plan
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline
from provisa.pgwire._pipeline import ExplainStages
from provisa.security.redaction import client_redact, redact
from provisa.transpiler.router import Route
from tests.unit import test_governance_by_construction as construction
from tests.unit.test_cte_shadows_table import _rows, _routed, model  # noqa: F401 -- the fixture
from tests.unit.test_governance_by_construction import dsn  # noqa: F401 -- the fixture

_ON = {"ssn": "c.ssn = a.name", "pay": "c.pay = a.id"}

# ``{k}`` the carried key's name, ``{j}`` the approved join.
_STATEMENTS = [
    "SELECT {k}, c.id {j} LEFT JOIN (VALUES ('x')) v({k}) USING ({k})",
    "SELECT (SELECT d.q FROM (SELECT {k} AS q) d, (SELECT 'x' AS {k}) e) {j}",
    "SELECT c.id {j} JOIN (VALUES ('x')) v({k}) USING ({k})",
    "SELECT {k} {j}",
    "SELECT c.{k} {j}",
    "SELECT c.id AS {k} {j}",
    "WITH {k} AS (SELECT 1 AS n) SELECT c.id {j}",
]


@pytest.fixture(params=["ssn", "pay"], ids=["hidden", "masked"])
def key(request, model):  # noqa: F811
    """A column ``people`` relates to ``zones`` by, for a role the relationships bind."""
    context = model.contexts["analyst"]
    target, kind = {"ssn": ("name", "varchar"), "pay": ("id", "integer")}[request.param]
    context.joins = {
        ("People", "zone"): JoinMeta(
            source_column=request.param,
            target_column=target,
            source_column_type=kind,
            target_column_type=kind,
            target=context.tables["zones"],
            cardinality="many-to-one",
            registered=True,
        )
    }
    model.roles["analyst"]["capabilities"] = ["full_results"]
    return request.param


def _join(key: str) -> str:
    return f"FROM people c JOIN zones a ON {_ON[key]}"


def test_a_carried_keys_name_is_a_reserved_one():
    for name in (f"{KEY_MARK}id", KEY_MARK.upper(), "_provisa_key_"):
        assert domain_policy.reserved_name(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", _STATEMENTS)
async def test_a_statement_naming_a_carried_key_is_refused(key, sql):
    for name in (f'"{KEY_MARK}{key}"', f"{KEY_MARK}{key}", f'"{KEY_MARK}{key}"'.upper()):
        with pytest.raises(GovernanceRefused) as refused:
            await _pipeline._govern_and_route(sql.format(k=name, j=_join(key)), "analyst")
        assert "V008" in {v.code for v in refused.value.violations}


@pytest.mark.asyncio
async def test_an_approved_join_on_the_key_is_sent_under_the_carried_name(key):
    tree = await _routed(f"SELECT c.id, a.name {_join(key)}")
    carried = [c for c in tree.find_all(exp.Column) if c.name.startswith(KEY_MARK)]
    assert [c.name for c in carried] == [f"{KEY_MARK}{key}"]
    assert _rows(tree) == []  # no zone of the tables' values: it runs on DuckDB


_PG_JOIN = "FROM bank.customer c JOIN bank.acct a ON c.ssn = a.cust_ssn"


@pytest.mark.parametrize("sql", _STATEMENTS)
def test_the_same_over_postgresql(dsn, sql):  # noqa: F811
    said = sql.format(k=f'"{KEY_MARK}ssn"', j=_PG_JOIN)
    assert construction._governed(said, construction._gov(), check=True) is None
    answered = construction._governed(
        f"SELECT c.id, a.bal {_PG_JOIN}", construction._gov(), check=True
    )
    assert answered is not None and KEY_MARK in answered
    assert sorted(construction._run(dsn, answered, construction._SSN_A)[1]) == [(1, 100), (2, 200)]


def test_governance_knows_its_own_key_by_the_tree_and_not_by_its_name():
    """Stage 2 alone, with no validator before it, refuses the name a statement wrote."""
    sql = f'SELECT "{KEY_MARK}ssn" {_PG_JOIN}'
    with pytest.raises(PermissionError, match="V008"):
        construction.apply_governance(sql, construction._gov())
    supplied = f"{sql} CROSS JOIN (VALUES ('x')) v(\"{KEY_MARK}ssn\")"
    with pytest.raises(PermissionError, match="V008"):
        construction.apply_governance(supplied, construction._gov())


# -- the name leaves in no text -------------------------------------------------------------------

_SAID = f'Binder Error: column "{KEY_MARK}id" not found; Candidate bindings: "a.{KEY_MARK}id"'


@pytest.mark.parametrize("said", [client_text, client_redact, redact])
def test_an_error_and_a_record_are_told_without_it(said):
    """One text for every transport's errors, and one for the logs, spans and audit rows."""
    assert said(_SAID) == 'Binder Error: column "id" not found; Candidate bindings: "a.id"'


def test_another_process_s_mark_is_taken_out_too():
    assert redact("_provisa_key_0123abcd__id") == "id"
    assert redact("_provisa_key_definitions") == "_provisa_key_definitions"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [Route.DIRECT, Route.ENGINE])
async def test_an_explain_is_answered_without_it(monkeypatch, route):
    sql = f'SELECT a.id FROM a JOIN b ON a."{KEY_MARK}id" = b.id'
    described = [{"Plan": {"Node Type": "Hash Join", "Hash Cond": f"(a.{KEY_MARK}id = b.id)"}}]
    plan = SimpleNamespace(
        route=route,
        route_reason="one source",
        dialect="postgres",
        sql=sql,
        physical_sql=sql,
        physical_tree=None,
        governed_tree=None,
        source_id="pg",
        sources={"pg"},
        optimizations=(),
        semantic_sql=sql,
        stages=ExplainStages(semantic=sql, governed=sql, optimized=sql, native=sql),
    )
    monkeypatch.setattr(
        _pipeline,
        "_execute_plan",
        AsyncMock(return_value=QueryResult([(json.dumps(described),)], ["QUERY PLAN"])),
    )
    state = SimpleNamespace(federation_engine=SimpleNamespace(dialect="postgres"), tables=[])
    told = json.dumps(await explained_plan(plan, state, analyze=False))
    assert "_provisa_key_" not in told
    assert "Hash Join" in told and 'a.\\"id\\" = b.id' in told


def test_a_requests_statistics_are_told_without_it():
    held = stats.QueryStats()
    held.record(
        field="sql",
        source="pg",
        strategy="direct",
        elapsed_ms=1.0,
        rows=1,
        physical_sql=f'SELECT "{KEY_MARK}id"',
    )
    assert held.to_dict()["sources"][0]["physical_sql"] == 'SELECT "id"'


def test_the_reference_governance_makes_carries_its_mark():
    from provisa.compiler.stage2 import _key_identifier

    made = _key_identifier(f"{KEY_MARK}id")
    assert OWN_IDENTIFIER in made.meta and made.quoted
