# Copyright (c) 2027 Kenneth Stott
# Canary: f1a8fba1-b1ee-4c3d-956c-2b0c9a51726a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A role constant is shown as the role holds it: each answer that prints a rule's text, or a
statement with a role's constants in it, prints the constant's reference. What is run reads what
the reference resolves to, and a literal a caller wrote is the caller's own."""

# Requirements: REQ-2086, REQ-2161, REQ-2222, REQ-1519, REQ-263

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import provisa.api.app as app_mod
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.rls import RLSContext, as_rule, rule_text
from provisa.core import secrets_runtime
from provisa.executor.explain import explained_plan
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline
from provisa.pgwire._pipeline import ExplainStages
from provisa.security.meta_role import _inlined
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit.test_model_time_answers import lean  # noqa: F401
from tests.unit.test_req_913_compiled_repeat_no_copy import planning  # noqa: F401
from tests.unit.test_req_913_one_parse import CUSTOMERS, _graphql_compiled

pytestmark = pytest.mark.asyncio

VALUE = "acme-7-held"
RULE = "region = current_setting('provisa.tenant')"
REFERENCES = ["${env:PROVISA_TEST_TENANT}", "${secret:tenant}"]


@pytest.fixture(params=REFERENCES, ids=["env", "secret"])
def reference(request, monkeypatch) -> str:
    """The constant as the role holds it, resolving to ``VALUE``."""
    monkeypatch.setenv("PROVISA_TEST_TENANT", VALUE)
    held = {"tenant": VALUE}
    monkeypatch.setattr(
        secrets_runtime, "secrets_backend", lambda: SimpleNamespace(resolve=held.__getitem__)
    )
    return request.param


def _combined(reference: str):
    """A member's rule as a combined role holds it."""
    return _inlined(RULE, {"tenant": reference})


def _shows(told: object, reference: str) -> None:
    text = json.dumps(told, default=str)
    assert VALUE not in text, text
    assert reference in text, text


# --- a rule's text ---------------------------------------------------------------------------------


async def test_a_combined_role_s_access_answer(monkeypatch, reference):
    from provisa.security.effective_rights import data_view_from_state
    from tests.role_state import RoleState

    monkeypatch.setattr(
        "provisa.api.app_loaders.register_role_surface",
        lambda state, role, rls: state.rls_contexts.__setitem__(role["id"], rls),
    )
    chains = {"const": ["const"], "gov": ["gov"]}
    tables = [
        {
            "id": 1,
            "source_id": "pg",
            "domain_id": "sales",
            "table_name": "customers",
            "computed_columns": [],
            "alias": None,
            "columns": [
                {"column_name": "region", "visible_to": ["const", "gov"], "scope": "restricted"}
            ],
            "write_grants": [],
        }
    ]

    def role(rid: str, constants: dict) -> dict:
        return {
            "id": rid,
            "description": rid,
            "capabilities": ["usage"],
            "domain_access": ["sales"],
            "own_domain_access": ["sales"],
            "max_rows": None,
            "rate_limit": None,
            "session_vars": constants,
        }

    state = RoleState(
        roles={"const": role("const", {"tenant": reference}), "gov": role("gov", {})},
        rls_contexts={
            "const": RLSContext(rules={1: as_rule(RULE)}),
            "gov": RLSContext(rules={1: as_rule("region = 'west'")}),
        },
        contexts={
            r: SimpleNamespace(tables={"1": SimpleNamespace(table_id=1)}) for r in ("const", "gov")
        },
        masking_rules={},
        masked_columns=[],
        tracked_functions={},
        tracked_webhooks={},
        meta_roles={},
        meta_resolved_at={},
        meta_qualifiers={},
        role_chains=chains,
        role_build_inputs={
            "role_chains": chains,
            "tables": tables,
            "withdrawn_tables": [],
            "metrics": [],
            "functions": [],
            "webhooks": [],
        },
    )
    state.tables = tables
    view = data_view_from_state(
        state,
        "meta:const+gov",
        parents={"const": [], "gov": []},
        stored={(1, "region"): ["const", "gov"]},
        readable=lambda _t, _c: True,
        governance=True,
    )
    _shows(view, reference)
    assert "region = 'west'" in json.dumps(view)


async def test_a_table_s_access_answer(reference):
    """Each role's own rule: the variable it reads, which the role's constant fills when it runs."""
    from provisa.security.effective_rights import table_access
    from tests.unit.test_effective_data import PARENTS, STORED, _two_role_state

    state = _two_role_state()
    state.roles["steward"]["session_vars"] = {"tenant": reference}
    state.rls_contexts = {"steward": RLSContext(rules={1: as_rule(RULE)})}
    told = table_access(
        state,
        1,
        roles=["clinical_reviewer", "steward"],
        parents=PARENTS,
        stored=STORED,
        readable=lambda _t, _c: True,
        governance=True,
        standard=set(),
    )
    assert VALUE not in json.dumps(told) and RULE in json.dumps(told)


async def test_a_value_of_several_read_in_a_list(monkeypatch):
    from provisa.core.request_context import OWNED_PRODUCTS_VAR, session_vars_for
    from provisa.core.session_terms import expand_list_settings

    monkeypatch.setenv("PROVISA_TEST_TENANT", "p-1,p-2")
    constants = {"session_vars": {OWNED_PRODUCTS_VAR: REFERENCES[0]}}
    rule = as_rule(f"product IN (current_setting('provisa.{OWNED_PRODUCTS_VAR}'))").copy()
    expand_list_settings(rule, session_vars_for(constants))
    assert rule.sql() == "product IN ('p-1', 'p-2')"
    assert rule_text(rule) == f"product IN ('{REFERENCES[0]}', '{REFERENCES[0]}')"


async def test_a_command_test_s_enforcement(reference):
    from provisa.api.data.action_governance import govern_action_rows
    from tests.unit.test_action_governance import FN, ROWS, _state

    rules = {"customer_lookup": _inlined(RULE, {"tenant": reference})}
    state = _state({"analyst": RLSContext(rules={}, domain_rules={}, action_rules=rules)})
    rows, enforcement = await govern_action_rows(
        [*ROWS, {"id": 4, "region": VALUE, "ssn": "4", "amount": 1.0}], FN, "analyst", state
    )
    assert enforcement is not None
    assert [r["id"] for r in rows] == [4], "the rule reads what the reference resolves to"
    _shows(enforcement.as_dict(), reference)


async def test_the_audit_s_row_filters(reference):
    from provisa.audit.provenance import enforced_summary

    gov = SimpleNamespace(
        rls_rules={1: _combined(reference)},
        masking_rules={},
        visible_columns={},
        all_columns={},
        limit_ceiling=None,
        table_ceilings={},
        sample_size=None,
    )
    summary = enforced_summary(gov, None)  # pyright: ignore[reportArgumentType]
    _shows(summary["row_filters"], reference)


async def test_a_literal_the_rule_s_author_wrote_is_shown_as_it_is(reference):
    both = as_rule(f"note = '{VALUE}'").and_(_combined(reference))
    assert rule_text(both) == f"note = '{VALUE}' AND region = '{reference}'"
    assert VALUE in _combined(reference).sql(), "what is run is not what is shown"


# --- a compiled statement --------------------------------------------------------------------------


async def test_a_compile_answer(monkeypatch, reference):
    from provisa.api.admin import dev_queries
    from tests.unit.test_compile_handoff_sendable import _state

    state = _state()
    state.rls_contexts = {"analyst": RLSContext(rules={1: _combined(reference)})}
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    for flat in (False, True):
        [told] = await dev_queries.compile_query(
            "analyst", "query { orders(limit: 25) { id customerId } }", None, flat_sql=flat
        )
        assert reference in told["sql"]
        _shows(told, reference)


# --- an explained statement ------------------------------------------------------------------------

_SQL = "SELECT c.id, c.name FROM sales.customers c WHERE c.name <> 'x' ORDER BY c.id"


def _planned(filter_text: str) -> str:
    """A plan as both an engine's JSON and PostgreSQL's print one, its filter with its literal."""
    scan = {
        "Node Type": "Seq Scan",
        "Relation Name": "customers",
        "Filter": filter_text,
        "Plan Rows": 3,
        "name": "SEQ_SCAN",
        "extra_info": {"Filters": filter_text, "Estimated Cardinality": "3"},
        "children": [],
    }
    return json.dumps([{"Plan": scan, **scan}])


@pytest.fixture(params=["single", "combined"])
def held(request, lean, reference):  # noqa: F811
    """The lean model, its role holding the constant: read by the role's own rule, or written in
    a member's rule by the combined role."""
    state, _calls = lean
    role = {**state.roles["analyst"]}
    if request.param == "single":
        role["session_vars"] = {"tenant": reference}
        rule = as_rule(RULE)
    else:
        rule = _combined(reference)
    state.roles = {"analyst": role}
    state.rls_contexts = {"analyst": RLSContext(rules={CUSTOMERS: rule})}
    return state


async def _explained(state, entrance: str, *, sql: str = _SQL, analyze: bool = False):
    if entrance == "sql":
        return await _pipeline._govern_and_route(sql, "analyst", explain=analyze)
    compiled = _graphql_compiled(state)
    return await _pipeline._govern_and_route_compiled(
        entry_statement(compiled.sql, compiled.params),
        "analyst",
        state=state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=True,
        compiled=compiled,
        explain=analyze,
    )


@pytest.mark.parametrize("analyze", [False, True], ids=["explain", "analyze"])
@pytest.mark.parametrize("route", [Route.DIRECT, Route.ENGINE], ids=["direct", "engine"])
@pytest.mark.parametrize("entrance", ["sql", "compiled"])
async def test_an_explain_answer(held, reference, entrance, route, analyze):
    state = held
    ran: list[str] = []
    answer = [(_planned(f"(region = '{VALUE}'::text)"),)]
    if route is Route.ENGINE:
        state.source_pools.has = lambda _sid: False

        async def _run(statement, **_kwargs):
            ran.append(state.federation_engine.ran(statement))
            return QueryResult(answer, ["explain"])

        state.federation_engine.execute_engine = _run
    else:
        state.federation_engine._rows_for = lambda sql, _params: ran.append(sql) or answer
    plan = await _explained(state, entrance, analyze=analyze)
    assert plan.route == route
    told = await explained_plan(plan, state, analyze=analyze)
    _shows(told, reference)
    for stage in ("governed", "optimized", "native"):
        assert reference in told["stages"][stage], stage
    assert reference in told["sql"] and told["sql"].startswith("EXPLAIN")
    [sent] = ran
    assert VALUE in sent and reference not in sent, "what is run reads the resolved value"
    # The plan's shape and its figures are told.
    assert [n["rows"] for n in told["plan"]] == [3.0]
    assert "rows" in told["mermaid"]


async def test_an_explain_keeps_the_literal_its_caller_wrote(held, reference):
    """Told by where the value came from: a caller's own literal is no way to learn the value."""
    state = held
    state.federation_engine._rows_for = lambda *_a: [(_planned("x"),)]
    sql = f"SELECT c.id FROM sales.customers c WHERE c.name = '{VALUE}'"
    told = await explained_plan(await _explained(state, "sql", sql=sql), state, analyze=False)
    for stage in ("governed", "optimized", "native"):
        assert told["stages"][stage].count(VALUE) == 1, stage
        assert reference in told["stages"][stage], stage


@pytest.mark.parametrize("dialect", ["trino", "mysql"])
async def test_a_plan_told_in_free_text(monkeypatch, reference, dialect):
    """An engine whose timed plan is prose prints its filters in the operators' own lines."""
    shown = f"SELECT id FROM c WHERE region = '{reference}'"
    plan = SimpleNamespace(
        route=Route.DIRECT,
        route_reason="one source",
        dialect=dialect,
        sql=f"EXPLAIN ANALYZE SELECT id FROM c WHERE region = '{VALUE}'",
        physical_sql=None,
        physical_tree=None,
        governed_tree=_combined(reference),
        source_id="pg",
        sources={"pg"},
        optimizations=(),
        semantic_sql=None,
        stages=ExplainStages(
            semantic="SELECT id FROM c", governed=shown, optimized=shown, native=shown
        ),
    )
    text = f"-> Filter: (c.region = '{VALUE}')  (cost=1 rows=3)\n    -> Table scan on c"
    monkeypatch.setattr(
        _pipeline, "_execute_plan", AsyncMock(return_value=QueryResult([(text,)], ["EXPLAIN"]))
    )
    monkeypatch.setattr("provisa.executor.explain.computed_placements", lambda *_a: [])
    state = SimpleNamespace(federation_engine=SimpleNamespace(dialect="trino"), tables=[])
    _shows(await explained_plan(plan, state, analyze=True), reference)


async def test_a_plan_with_no_reference_in_it_is_told_whole(lean):  # noqa: F811
    state, _calls = lean
    state.federation_engine._rows_for = lambda *_a: [(_planned("(region = 'EU'::text)"),)]
    told = await explained_plan(await _explained(state, "sql"), state, analyze=False)
    assert told["plan"][0]["detail"]["Filter"] == "(region = 'EU'::text)"
