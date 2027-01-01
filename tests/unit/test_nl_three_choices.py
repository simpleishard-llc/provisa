# Copyright (c) 2027 Kenneth Stott
# Canary: bbb1601c-e666-4818-b915-af13dd863d2c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-603: API, SQL / Cypher, and SQL / Cypher, any join. A choice that cannot answer says why and
names the next one that can; it never answers another question in its place; and it never refuses a
question it can answer."""

# Requirements: REQ-603, REQ-1400, REQ-1586

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, get_args
from unittest.mock import patch

import pytest
import sqlglot

from provisa.agents.contract import ANY_JOIN, API, QUERY_CHOICES, SQL_CYPHER, AgentSetting
from provisa.api.data import endpoint_dev
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.compiler.stage2 import build_governance_context
from provisa.nl.approved import refuse_unapproved_joins
from provisa.nl.declined import CannotAnswer, Obstacle, declined, next_choice, with_next_choice
from provisa.nl.junctions import ends_of
from provisa.nl.loop import CompileResult, generation_loop
from provisa.nl.prompt import build_prompt
from tests.unit.test_high_security_relationship_guard import _GUARD_OFF, _MODELER
from tests.unit.test_nl_breed_path import _ROLE, _app_state, _sql_domain, demo  # noqa: F401

pytestmark = pytest.mark.unit

_NO = "CANNOT ANSWER (LANGUAGE): GraphQL divides no count by another."


# --- a question declined --------------------------------------------------------------------------


def test_a_decline_is_read_with_its_obstacle_and_a_query_never_is_one():
    said = declined(f" {_NO}\n")
    assert said is not None
    assert (said.obstacle, said.reason) == ("LANGUAGE", "GraphQL divides no count by another.")
    assert declined("SELECT 'CANNOT ANSWER (DATA): x'") is None
    assert declined("{ pets { id } }") is None


@pytest.mark.parametrize(
    ("choice", "obstacle", "any_join", "following"),
    [
        (API, "LANGUAGE", False, SQL_CYPHER),
        (API, "LANGUAGE", True, SQL_CYPHER),
        # SQL / Cypher is held to the same relationships: it is no help with a missing one.
        (API, "RELATIONSHIP", True, ANY_JOIN),
        (API, "RELATIONSHIP", False, None),
        (SQL_CYPHER, "RELATIONSHIP", True, ANY_JOIN),
        (SQL_CYPHER, "RELATIONSHIP", False, None),
        (SQL_CYPHER, "LANGUAGE", True, None),
        *((c, "DATA", True, None) for c in QUERY_CHOICES),
        *((ANY_JOIN, o, True, None) for o in get_args(Obstacle)),
    ],
)
def test_the_next_choice_is_one_that_can_and_that_the_role_has(
    choice, obstacle, any_join, following
):
    assert next_choice(choice, obstacle, any_join) == following
    said = with_next_choice(CannotAnswer(obstacle, "It is not there."), choice, any_join)
    assert said.startswith("It is not there.")
    named = [label for label in QUERY_CHOICES.values() if f"{label} can " in said]
    assert named == ([] if following is None else [QUERY_CHOICES[following]])


class _Says:
    """Replies in turn, keeping what it was asked."""

    def __init__(self, *replies: str) -> None:
        self.replies, self.prompts = list(replies), []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.replies.pop(0)


def _valid(_query: str) -> CompileResult:
    return CompileResult(valid=True)


async def _loop(model: _Says) -> tuple[str | None, str | None]:
    return await generation_loop("q", "graphql", "", _valid, model)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_first_decline_is_asked_about_and_a_query_then_written_is_the_answer():
    model = _Says(_NO, "{ pets { id } }")
    assert await _loop(model) == ("{ pets { id } }", None)
    assert "divides no count" in model.prompts[1]


@pytest.mark.asyncio
async def test_a_decline_said_twice_is_the_answer():
    model = _Says(_NO, _NO)
    with pytest.raises(CannotAnswer, match="divides no count"):
        await _loop(model)
    assert len(model.prompts) == 2


@pytest.mark.asyncio
async def test_a_decline_in_the_last_attempt_is_the_answer():
    """There is nobody left to ask again: the reader is given the reason, not what was asked."""
    model = _Says("{ a }", "{ b }", _NO)

    def _never(_query: str) -> CompileResult:
        return CompileResult(valid=False, error="unknown field")

    with pytest.raises(CannotAnswer, match="^GraphQL divides no count by another"):
        await generation_loop("q", "graphql", "", _never, model, max_iterations=3)  # type: ignore[arg-type]
    assert model.replies == []


@pytest.mark.parametrize("target", ["graphql", "cypher", "sql"])
@pytest.mark.parametrize("error", [None, "unknown field"])
def test_no_writer_is_told_to_write_the_nearest_query(target, error):
    told = build_prompt("q", target, "", error)
    assert "CANNOT ANSWER (" in told and "Whenever a query can answer" in told
    for nearest in ("closest", "best approximation", "always generate", "NOT_APPLICABLE"):
        assert nearest not in told


def test_only_any_join_lets_a_cypher_writer_relate_nodes_by_their_properties():
    held, free = (build_prompt("q", "cypher", "", None, any_join=j) for j in (False, True))
    assert "only along the relationship types" in held and "(RELATIONSHIP)" in held
    assert "compare the properties" in free and "(RELATIONSHIP)" not in free


# --- a role the relationship guard never stops ----------------------------------------------------

_JOINED = "SELECT o.id FROM sales.orders o JOIN sales.customers c ON o.customer_id = c.id"


def _state_of(role: dict) -> Any:
    from tests.unit.test_high_security_relationship_guard import _state

    return _state(role=role, security_high=False)


def test_sql_cypher_holds_a_role_that_ignores_relationships_to_the_approved_ones():
    """Its pipeline would join anything, and the choice made is of approved relationships."""
    with pytest.raises(GovernanceRefused) as refused:
        refuse_unapproved_joins("sql", _JOINED, "modeler", _state_of(_MODELER))
    assert {v.code for v in refused.value.violations} == {"V002"}
    refuse_unapproved_joins("sql", "SELECT id FROM sales.orders", "modeler", _state_of(_MODELER))


def test_sql_cypher_holds_that_role_s_cypher_too(demo):  # noqa: F811
    """Two kinds of node matched by their properties, with no relationship between them."""
    state = _app_state(demo)
    role = state.roles[_ROLE]
    role["capabilities"] = ["ignore_relationships"]
    governed = build_governance_context(_ROLE, RLSContext.empty(), {}, demo.ctx, [], role)
    pets, people = (demo.label_map.nodes[demo.types[t]].label for t in ("pets", "employees"))
    unrelated = f"MATCH (p:{pets}), (e:{people}) WHERE p.name = e.firstName RETURN p.name"
    with patch("provisa.pgwire.governed_plan.role_governance", return_value=governed):
        refuse_unapproved_joins("cypher", f"MATCH (p:{pets}) RETURN p.name", _ROLE, state)
        with pytest.raises(GovernanceRefused) as refused:
            refuse_unapproved_joins("cypher", unrelated, _ROLE, state)
    assert {v.code for v in refused.value.violations} == {"V002"}


def test_a_role_its_pipeline_holds_is_left_to_it():
    refuse_unapproved_joins("sql", _JOINED, "modeler", _state_of(_GUARD_OFF))


# --- the reported question: adopted pets divided by all pets, per breed ----------------------------

_RATE = (
    "SELECT pets.breed_name, COUNT(DISTINCT adoptions.pet_id) * 1.0 / COUNT(DISTINCT pets.id) "
    "AS rate FROM pet_store.pets LEFT JOIN pet_store.adoptions ON adoptions.pet_id = pets.id "
    "GROUP BY pets.breed_name"
)
_TOTAL = "What is the total adoption rate: adopted pets divided by total pets, per breed?"


def _offered(demo):  # noqa: F811
    every, nodes, by_name, lm = endpoint_dev._collect_nl_user_tables(demo.ctx, ["*"], None)
    return every, nodes, by_name, lm, endpoint_dev._nl_junctions(every, demo.ctx, lm, nodes)


@pytest.mark.asyncio
async def test_a_junction_s_rows_are_a_table_the_question_may_name(demo, monkeypatch):  # noqa: F811
    _, nodes, by_name, lm, junctions = _offered(demo)
    asked: list[str] = []

    class _Selector:
        def __init__(self, *_a: Any, **_k: Any) -> None: ...

        async def complete(self, prompt: str, **_k: Any) -> str:
            asked.append(prompt)
            return "pets, adoptions"

    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", _Selector)
    selected = await endpoint_dev._run_table_selection(
        nodes, _TOTAL, _sql_domain, by_name, junctions=junctions
    )
    assert asked[0].count("pet_store.adoptions") == 1
    assert {t.table_name for t in junctions if t.type_name in selected} == {"adoptions"}
    # What an API query follows to those rows is the relationship between its two ends.
    ends = {lm.nodes[t].table_name for t in ends_of(selected - lm.nodes.keys(), lm)}
    assert ends == {"pets", "users"}


@pytest.mark.parametrize("any_join", [False, True])
@pytest.mark.asyncio
async def test_sql_cypher_answers_it_through_the_junction(demo, monkeypatch, any_join):  # noqa: F811
    """Both of these choices can: neither may refuse it, or answer a count of pets alone."""
    every, _, _, _, junctions = _offered(demo)
    selected = {t.type_name for t in junctions if t.table_name == "adoptions"}
    selected |= {demo.types["pets"]}
    block, columns = endpoint_dev._build_schema_block(
        every, selected, demo.ctx, _sql_domain, [], None
    )
    assert "Table pet_store.adoptions" in block
    assert "Approved JOIN: pet_store.pets ON adoptions.pet_id = pets.id" in block
    told: list[str] = []

    class _Writer:
        def __init__(self, *_a: Any, **_k: Any) -> None: ...

        async def complete(self, prompt: str, system: str = "", **_k: Any) -> str:
            told.append(system)
            return _RATE

    async def _runs(_sql: str) -> None:
        return None

    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", _Writer)
    sql, attempts, error = await endpoint_dev._run_sql_generation_loop(
        _TOTAL, block, demo.ctx, None, {}, [], columns, check=_runs, any_join=any_join, scoped=False
    )
    # "total" is met by counting things: the right statement stands at the first attempt.
    assert (attempts, error) == (1, "")
    assert "adoptions" in sql and "/" in sql
    assert ("use ONLY the 'Approved JOIN'" in told[0]) is not any_join
    assert ("CANNOT ANSWER (RELATIONSHIP)" in told[0]) is not any_join
    assert "closest query" not in told[0] and "CANNOT ANSWER (DATA)" in told[0]


class _Repeats:
    """The SQL writer, giving these replies in turn."""

    replies: list[str] = []

    def __init__(self, *_a: Any, **_k: Any) -> None: ...

    async def complete(self, prompt: str, **_k: Any) -> str:
        return self.replies.pop(0)


async def _written(demo, monkeypatch, *replies: str, **kwargs: Any):  # noqa: F811
    every, _, _, _, _ = _offered(demo)
    block, columns = endpoint_dev._build_schema_block(
        every, {demo.types["pets"]}, demo.ctx, _sql_domain, [], None
    )
    monkeypatch.setattr(_Repeats, "replies", list(replies))
    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", _Repeats)
    return await endpoint_dev._run_sql_generation_loop(
        "q", block, demo.ctx, None, {}, [], columns, any_join=False, scoped=False, **kwargs
    )


@pytest.mark.asyncio
async def test_a_statement_declined_in_the_last_attempt_is_the_answer(demo, monkeypatch):  # noqa: F811
    wrong = "SELECT pets.no_such_column FROM pet_store.pets"
    said = "CANNOT ANSWER (RELATIONSHIP): No relationship joins pets to orders."
    with pytest.raises(CannotAnswer, match="^No relationship joins") as raised:
        await _written(demo, monkeypatch, wrong, wrong, said)
    assert raised.value.obstacle == "RELATIONSHIP"


@pytest.mark.asyncio
async def test_a_statement_that_never_keeps_to_the_relationships_is_declined(demo, monkeypatch):  # noqa: F811
    """The SQL page then names the choice that can join them, as the other surfaces do."""
    refusal = SimpleNamespace(code="V002", message="pets to employees is no relationship")
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", lambda *_a, **_k: [refusal])
    joined = "SELECT pets.id FROM pet_store.pets"
    with pytest.raises(CannotAnswer, match="is no relationship") as raised:
        await _written(demo, monkeypatch, joined, joined, joined)
    assert raised.value.obstacle == "RELATIONSHIP"


@pytest.mark.parametrize("choice", list(QUERY_CHOICES))
@pytest.mark.asyncio
async def test_the_whole_job_answers_it_or_names_the_choice_that_can(demo, choice):  # noqa: F811
    """The question's tables are pets and a junction, which no API type and no node is of."""
    from provisa.nl.job import InMemoryJobStore, NlJob, new_job_id
    from provisa.nl.runner import GUARD_OPT_OUT, run_nl_job

    _, _, _, _, junctions = _offered(demo)
    selected = {t.type_name for t in junctions if t.table_name == "adoptions"}
    selected |= {demo.types["pets"]}

    async def _select(*_a: Any, **_k: Any) -> set[str]:
        return selected

    async def _execute(_q, _target, _role, _state, *, deliver):
        return {"columns": ["rate"], "rows": [[0.5]]}

    class _Model:
        def __init__(self, *_a: Any, **_k: Any) -> None: ...

        async def complete(self, prompt: str, system: str = "", **_k: Any) -> str:
            return _RATE if "SQL generator" in system else _NO

    store, job_id = InMemoryJobStore(), new_job_id()
    await store.put(NlJob(job_id=job_id, nl_query=_TOTAL, role=_ROLE))
    with (
        patch("provisa.api.data.endpoint_dev._run_table_selection", _select),
        patch("provisa.pgwire.governed_plan.role_governance", return_value=None),
        patch("provisa.nl.executor.execute", side_effect=_execute),
        patch("provisa.llm.client.ProvisaLLMClient", _Model),
    ):
        await run_nl_job(
            job_id,
            _TOTAL,
            _ROLE,
            _app_state(demo),
            store,
            _Model(),  # type: ignore[arg-type]
            choice,
            deliver=None,
        )
    job = await store.get(job_id)
    assert job is not None
    sql = job.branches["sql"]
    if choice == API:
        assert sql.query is None
        assert "divides no count" in sql.error
        assert "SQL / Cypher can express it." in sql.error
        return
    assert sql.error is None and "adoptions" in sql.query
    assert (GUARD_OPT_OUT in sql.query) is (choice == ANY_JOIN)
    for derived in ("graphql", "jsonapi", "openapi", "grpc"):
        assert "divides no count" in job.branches[derived].error


@pytest.mark.parametrize(
    ("question", "sql", "missing"),
    [
        ("total sales", "SELECT SUM(amount) FROM t", None),
        ("total pets", "SELECT COUNT(*) FROM t", None),
        ("total pets", "SELECT id FROM t", "SUM() or COUNT()"),
        ("how many visits", "SELECT SUM(visits) FROM t", None),
        ("the highest price", "SELECT MAX(price) FROM t", None),
        ("the pet with the highest price", "SELECT n FROM t ORDER BY price DESC LIMIT 1", None),
        ("the highest price", "SELECT price FROM t", "MAX() or ORDER BY"),
        ("average price", "SELECT SUM(price) FROM t", "AVG()"),
    ],
)
def test_the_aggregate_a_phrase_implies(question, sql, missing):
    said = endpoint_dev._check_missing_aggregate(question, sqlglot.parse_one(sql, read="postgres"))
    assert said is None if missing is None else missing in said


# --- what was saved of Strict ----------------------------------------------------------------------


@pytest.mark.parametrize(("saved", "choice"), [(True, API), (False, ANY_JOIN)])
def test_an_agent_saved_with_strict_has_the_choice_it_was(saved, choice):
    held = {"name": "strict", "type": "boolean", "default": saved, "setter": "person"}
    setting = AgentSetting.model_validate(held)
    assert (setting.type, setting.default) == ("choice", choice)
    assert setting.options == list(QUERY_CHOICES)


@pytest.mark.parametrize("choice", list(QUERY_CHOICES))
def test_an_agent_is_told_nothing_is_added_to_an_api_answer(choice):
    from provisa.agents.mcp_address import _may_use

    told = _may_use(choice)
    assert QUERY_CHOICES[choice] in told
    assert ("nothing is added on top" in told) is (choice == API)
    for way in ("run_sql", "Python", "arithmetic"):
        assert (way in told) is (choice == API)


def test_the_job_keeps_its_choice():
    from provisa.nl.job import NlJob

    job = NlJob(job_id="j", nl_query="q", role="r", strict=SQL_CYPHER)
    assert NlJob.from_dict(job.to_dict()).strict == SQL_CYPHER
    assert SimpleNamespace(**NlJob(job_id="j", nl_query="q", role="r").to_dict()).strict == API
