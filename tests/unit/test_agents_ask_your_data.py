# Copyright (c) 2026 Kenneth Stott
# Canary: 1c63e1fa-fd06-42f7-bcae-5cbb4a2fac90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Ask your data is an agent, the one Provisa ships (REQ-2465, REQ-2469).

Defined by the parts every agent has, it is offered to every role over the domains each person
reaches, takes no row of the model, and can be read to be copied. A question of its chat is answered
by the one query generator: the rows are those of the query it ran, under the agent's settings, and
the page is given how it was answered beside them. No generated query reaches a person who may not
open Explore.
"""

# Requirements: REQ-2465, REQ-2469, REQ-603

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import insert, select

from provisa.agents import ask_your_data, chat_page, mcp_address
from provisa.agents.chat_page import AgentTurn
from provisa.agents.contract import (
    ANY_JOIN,
    API,
    LANGUAGES,
    QUERY_CHOICES,
    QUERY_LANGUAGES,
    SQL_CYPHER,
    STRICT,
    WIDGETS,
)
from provisa.agents.mcp_address import ServedAgent
from provisa.api import search_commands
from provisa.api.admin import agents_admin
from provisa.api.errors import ApiError
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import tool_commands
from provisa.core.models import Agent
from provisa.core.repositories import agent as agent_repo
from provisa.core.schema_org import agents, domains
from provisa.entitlements import runtime
from provisa.nl import runner
from provisa.nl.job import BranchResult, InMemoryJobStore, NlJob, new_job_id
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)
from tests.unit.test_agents_chat_page import _say, _versions, model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import (
    _hold,
    _identity,
    _request,
    org,  # noqa: F401
)
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401  (autouse)

NAME = ask_your_data.NAME


# -- its definition --------------------------------------------------------------------------------


def test_it_is_defined_as_any_agent_is():
    held = ask_your_data.definition(["finance", "meta", "sales"], ["viewer"])
    assert Agent.model_validate(held).model_dump() | {"layout": held["layout"]} == held
    assert (held["domain_id"], held["other_domains"]) == ("meta", ["finance", "sales"])
    assert {s["name"] for s in held["settings"]} == {"domains", STRICT, LANGUAGES}
    assert {r["type"] for r in held["contract"]["results"]} == {"rows", "text"}


def test_every_feature_of_the_page_it_replaces_is_a_block_of_its_layout():
    laid = [b["widget"] for b in ask_your_data.definition([], ["r"])["layout"]]
    assert {
        "guidance",
        "question_box",
        "role",
        "setting",
        "suggested_questions",
        "answer_heading",
        "text",
        "chart",
        "explanation",
        "queries",
        "conversation",
    } == set(laid)
    assert set(laid) <= {w.name for w in WIDGETS}


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ({"name": STRICT, "type": "text", "default": "yes"}, "is a choice"),
        (
            {"name": LANGUAGES, "type": "choices", "default": [], "options": ["sql", "malloy"]},
            "is made of cypher",
        ),
    ],
)
def test_a_setting_of_the_generators_is_of_its_type(setting, reason):
    given = {"name": "desk", "domain_id": "d", "roles": ["r"]}
    with pytest.raises(ValueError, match=reason):
        Agent.model_validate(given | {"settings": [setting | {"setter": "person"}]})


# -- who it is offered to --------------------------------------------------------------------------


async def _listed(role: str = "viewer") -> list[dict]:
    identity = _identity("alice", role)
    with runtime.entitlements_scope(identity):
        return (await agents_admin.list_agents(_request(identity)))["agents"]


async def _page(role: str) -> dict:
    identity = _identity("alice", role)
    with runtime.entitlements_scope(identity):
        return await agents_admin.get_page(_request(identity), NAME)


@pytest.fixture
async def shipped(org):  # noqa: F811
    # A role reads data by a right that reads (REQ-870).
    for role in ("viewer", "chatter"):
        org.state.roles[role]["capabilities"] = ["chat", "glossary_read"]
    org.state.agent_refs = (ask_your_data.ref(org.state.roles), *org.state.agent_refs)
    return org


async def test_it_comes_first_for_every_role_over_the_domains_each_reaches(shipped):
    async with shipped.db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="secret"))
    shipped.state.roles["narrow"] = {
        **shipped.state.roles["viewer"],
        "id": "narrow",
        "domain_access": ["sales"],
        "own_domain_access": ["sales"],
    }
    shipped.state.role_chains["narrow"] = ["narrow"]
    for role in ("viewer", "chatter"):
        first = (await _listed(role))[0]
        assert (first["name"], first["shipped"], first["chatPage"]) == (NAME, True, True)
        assert {"sales", "finance", "hr", "secret"} <= set(first["domains"])
    narrow = (await _listed("narrow"))[0]
    assert "sales" in narrow["domains"] and "secret" not in narrow["domains"]
    assert not any(a["shipped"] for a in (await _listed())[1:])


async def test_a_persons_list_of_agents_leaves_it_out(shipped):
    await _hold(shipped, ["sales.sales_desk"])
    assert NAME not in [a["name"] for a in await _listed()]
    identity = _identity("alice", "viewer")
    with runtime.entitlements_scope(identity), pytest.raises(ApiError) as refused:
        await agents_admin.get_page(_request(identity), NAME)
    assert refused.value.code == "agents.not_found"


async def test_it_is_no_row_of_the_model_and_its_name_is_taken(shipped):
    async with shipped.db.acquire() as conn:
        assert NAME not in [a["name"] for a in await agent_repo.list_all(conn)]
        mine = Agent(name=NAME, domain_id="sales", roles=["viewer"])
        with pytest.raises(agent_repo.AgentNameTaken, match=NAME):
            await agent_repo.upsert(conn, mine)
        assert not (await conn.execute_core(select(agents).where(agents.c.name == NAME))).all()


async def test_whoever_defines_agents_reads_it_to_copy_it(shipped):
    shipped.state.roles["definer"] = {
        **shipped.state.roles["viewer"],
        "id": "definer",
        "capabilities": ["agent_rw", "glossary_read"],
        "domain_access": ["sales"],
        "own_domain_access": ["sales"],
    }
    shipped.state.role_chains["definer"] = ["definer"]
    read = await agents_admin.get_definition(_request(_identity("bo", "definer")), NAME)
    body = {k: v for k, v in read.items() if k not in ("name", "uri", "mcpAddress")}
    copy = agents_admin._checked(  # noqa: SLF001
        "my_questions",
        agents_admin.AgentBody.model_validate(
            body | {"domainId": "sales", "otherDomains": ["finance"], "roles": ["viewer"]}
        ),
    )
    held = ask_your_data.definition([], ["viewer"])
    for part in ("instructions", "contract", "settings", "layout", "views"):
        assert copy.model_dump()[part] == Agent.model_validate(held).model_dump()[part]


# -- what a role changes of its page ---------------------------------------------------------------


@pytest.mark.parametrize("explores", [True, False])
async def test_only_who_may_open_explore_is_laid_out_the_queries(shipped, explores):
    role = shipped.state.roles["chatter"]
    role["capabilities"] = ["chat", "glossary_read", *(["query_development"] if explores else [])]
    page = await _page("chatter")
    about = [
        b
        for b in page["layout"]
        if b["widget"] == "queries" or b["parameters"].get("setting") == LANGUAGES
    ]
    assert len(about) == (2 if explores else 0)
    [languages] = [s for s in page["settings"] if s["name"] == LANGUAGES]
    assert languages["value"] == (list(QUERY_LANGUAGES) if explores else [])


@pytest.mark.parametrize("bypasses", [True, False])
async def test_any_join_is_offered_only_to_a_role_that_may_bypass_the_guard(
    shipped, monkeypatch, bypasses
):
    """REQ-603: everyone is offered API and SQL / Cypher; the page of any other role offers no any
    join, and answers what was saved of it as SQL / Cypher."""
    monkeypatch.setattr(runner, "nl_may_bypass", lambda *_: bypasses)
    identity = _identity("alice", "viewer")
    with runtime.entitlements_scope(identity):
        request = _request(identity)
        body = agents_admin.SettingValuesBody(values={STRICT: ANY_JOIN if bypasses else SQL_CYPHER})
        page = await agents_admin.save_setting_values(request, NAME, body)
        served = await agents_admin.agent_at_mcp_address(request, NAME)
    [strict] = [s for s in page["settings"] if s["name"] == STRICT]
    offered = list(QUERY_CHOICES) if bypasses else [API, SQL_CYPHER]
    assert (strict["options"], strict["fixed"], strict["default"]) == (offered, False, API)
    assert strict["value"] == served.settings[STRICT] == (ANY_JOIN if bypasses else SQL_CYPHER)


async def test_a_role_that_may_not_bypass_is_refused_any_join(shipped, monkeypatch):
    monkeypatch.setattr(runner, "nl_may_bypass", lambda *_: False)
    identity = _identity("alice", "viewer")
    body = agents_admin.SettingValuesBody(values={STRICT: ANY_JOIN})
    with runtime.entitlements_scope(identity), pytest.raises(ApiError):
        await agents_admin.save_setting_values(_request(identity), NAME, body)


async def test_any_join_is_kept_for_a_role_that_may_while_another_is_in_use(shipped, monkeypatch):
    may = {"bypass": True}
    monkeypatch.setattr(runner, "nl_may_bypass", lambda *_: may["bypass"])
    identity = _identity("alice", "viewer")

    async def _save(**values: Any) -> dict[str, Any]:
        with runtime.entitlements_scope(identity):
            body = agents_admin.SettingValuesBody(values=values)
            page = await agents_admin.save_setting_values(_request(identity), NAME, body)
        return {s["name"]: s["value"] for s in page["settings"]}

    assert (await _save(strict=ANY_JOIN))[STRICT] == ANY_JOIN
    may["bypass"] = False
    held = await _save(domains=["sales"], strict=SQL_CYPHER)
    assert (held["domains"], held[STRICT]) == (["sales"], SQL_CYPHER)
    may["bypass"] = True
    page = await _page("viewer")
    assert {s["name"]: s["value"] for s in page["settings"]}[STRICT] == ANY_JOIN


async def test_an_answer_in_another_language_stands_where_sql_has_none(model, jobs):  # noqa: F811
    jobs.made["sql"] = BranchResult(error="Not available: no table holds it")
    model.script([ASKED], [UPDATED], "The north leads.")
    [version] = _versions(await _say(AgentTurn(_served())))
    assert version["results"]["answer"]["value"] == ROWS
    assert version["results"]["answer"]["made_by"]["statement"] == CYPHER


# -- the one query generator, under its settings ---------------------------------------------------

SQL = "SELECT region, total FROM sales.orders"
CYPHER = "MATCH (o:Sales:Orders) RETURN o.region, o.total"
GRAPHQL = "{ orders { region total } }"
ROWS = [{"region": "north", "total": 12}, {"region": "south", "total": 3}]
HOW = {"tables": ["orders"], "joins": [], "model_input": {"tables_named": 3, "attempts": 1}}


def _served(**settings: Any) -> ServedAgent:
    held = ask_your_data.definition(["sales"], ["analyst"])
    values = {"domains": ["sales"], STRICT: API, LANGUAGES: list(QUERY_LANGUAGES)}
    return ServedAgent(held, ("sales",), (), values | settings)


@pytest.fixture
def jobs(monkeypatch):
    """The generator's jobs, each answered by ``made`` in place of the language model; what each
    was run with."""
    ran: list[SimpleNamespace] = []
    made: dict[str, BranchResult] = {
        "sql": BranchResult(
            query=SQL,
            result={"columns": ["region", "total"], "rows": ROWS},
            elapsed_ms=41,
            route="cache",
            how=HOW,
        ),
        "cypher": BranchResult(query=CYPHER, result={"columns": ["region"], "rows": ROWS}),
        # A protocol answers with a document of its own, not with rows.
        "graphql": BranchResult(query=GRAPHQL, result={"data": {"orders": ROWS}}),
        "openapi": BranchResult(query="GET /data/orders", result=ROWS),
        "grpc": BranchResult(error="Not available: no rpc answers it"),
    }

    async def _run(job_id, question, role, state, store, llm, *, choice, deliver, scope, languages):
        ran.append(SimpleNamespace(question=question, choice=choice, languages=languages))
        for target, branch in made.items():
            await store.update_branch(job_id, target, branch)

    monkeypatch.setattr(runner, "run_nl_job", _run)
    monkeypatch.setattr(runner, "nl_may_bypass", lambda *_: True)
    monkeypatch.setattr("provisa.nl.job.make_job_store", InMemoryJobStore)
    monkeypatch.setattr("provisa.core.org_settings.resolve_org_config", AsyncMock(return_value={}))
    monkeypatch.setattr("provisa.core.org_secrets.read_org_api_keys", AsyncMock(return_value={}))

    async def _call(state: Any, role: str, tool: str, arguments: dict) -> list[dict]:
        assert tool == "generate_explore_queries"
        given = {"with_rows": False} | arguments
        return await search_commands.generate_explore_queries_command(given, state, role)

    monkeypatch.setattr(tool_commands, "call", _call)
    return SimpleNamespace(ran=ran, made=made)


ASKED = ("generate_explore_queries", {"question": "Total by region?"})
UPDATED = (
    chat_page.UPDATE_RESULTS,
    {
        "shows": "Total by region",
        "changed": "All regions",
        "results": {"answer": 1, "summary": "The north leads with {{answer.0.total}}."},
    },
)


@pytest.mark.parametrize(
    ("settings", "choice", "languages"),
    [
        ({}, API, list(QUERY_LANGUAGES)),
        ({STRICT: ANY_JOIN, LANGUAGES: ["cypher"]}, ANY_JOIN, ["cypher"]),
    ],
)
async def test_its_settings_bind_the_generator_whatever_the_model_says(
    model,  # noqa: F811
    jobs,
    settings,
    choice,
    languages,
):
    model.script([ASKED], "Done.")
    await _say(AgentTurn(_served(**settings)))
    [ran] = jobs.ran
    assert (ran.choice, ran.languages) == (choice, languages)


async def test_outside_an_agent_the_generator_runs_as_it_did(jobs):
    state = chat_mod_state()
    found = await search_commands.generate_explore_queries(state, "analyst", "Total by region?")
    assert (jobs.ran[0].choice, jobs.ran[0].languages) == (ANY_JOIN, None)
    assert found["sql"] == {"query": SQL, "error": None}


def chat_mod_state() -> Any:
    from tests.unit.test_mcp_chat import _developer_state

    return _developer_state()


async def test_an_answer_is_the_rows_the_generator_read(model, jobs):  # noqa: F811
    """One question, one generator, one run of its query: nothing is asked or read twice."""
    model.script([ASKED], [UPDATED], "The north leads.")
    events = await _say(AgentTurn(_served()))
    [version] = _versions(events)
    answer = version["results"]["answer"]
    assert (answer["value"], answer["columns"]) == (ROWS, ["region", "total"])
    assert answer["made_by"]["statement"] == SQL
    assert version["results"]["summary"]["value"] == "The north leads with 12."
    assert len(jobs.ran) == 1
    # What the page shows beside the rows, found by the call the rows came from.
    [made] = [e for e in events if e["type"] == chat_page.MADE]
    assert made["call"] == answer["made_by"]["call"]
    assert (made["elapsed_ms"], made["route"]) == (41, "cache")
    assert made["how"]["tables"] == ["orders"]
    assert made["how"]["model_input"]["rows"] == 2  # the agent's model read them
    assert made["queries"]["cypher"]["query"] == CYPHER
    assert made["queries"]["cypher"]["result"]["rows"] == ROWS
    assert made["queries"]["graphql"]["result"] == {"data": {"orders": ROWS}}
    assert made["queries"]["openapi"]["result"] == ROWS
    assert made["queries"]["grpc"] == {
        "query": None,
        "result": None,
        "error": "Not available: no rpc answers it",
    }
    # The model is told the rows and the one query they are of.
    told = json.dumps(model.calls()[1].messages[-1], default=str)
    assert "north" in told and "elapsed_ms" not in told and "MATCH" not in told


async def test_a_question_with_no_answer_says_why_and_makes_no_result(model, jobs):  # noqa: F811
    jobs.made.clear()
    jobs.made["sql"] = BranchResult(error="Not available: no table holds it")
    model.script([ASKED], [UPDATED], "There is no answer.")
    events = await _say(AgentTurn(_served()))
    assert _versions(events) == []
    told = json.dumps(model.calls()[1].messages, default=str)
    assert "no table holds it" in told


# -- every result a generator's branch carries -----------------------------------------------------

#: A result delivered to the results store (REQ-1194, the size threshold of REQ-1224) is its
#: handle, as provisa.nl.executor.execute answers it: one written to the object store
#: (redirect.run_materialize) and one kept in the org's folder on this node (local_results.keep).
DELIVERED = {
    "object-store": {
        "redirect": {
            "sink": "object-store",
            "redirect_url": "https://results.example/r/7f3a/result.parquet?X-Amz-Signature=s",
            "row_count": 250000,
            "expires_in": 3600,
            "content_type": "application/vnd.apache.parquet",
        }
    },
    "local": {
        "redirect": {
            "sink": "local",
            "redirect_url": "https://provisa.example/data/redirect-file/7f3a.csv",
            "row_count": 120001,
            "expires_in": 600,
            "content_type": "text/csv",
        }
    },
}


@pytest.mark.parametrize("sink", sorted(DELIVERED))
@pytest.mark.parametrize("by", ["sql", "cypher"])
async def test_a_delivered_answer_says_where_its_rows_went_and_how_many(jobs, by, sink):
    """An answering language's result delivered elsewhere is no rows: the agent and the page are
    given its handle, and the agent's model read none of its rows."""
    delivered = DELIVERED[sink]
    if by == "cypher":
        jobs.made["sql"] = BranchResult(error="Not available: no table holds it")
    jobs.made[by] = BranchResult(query="the query", result=delivered, how=HOW)
    found = await search_commands.answer_with_rows(chat_mod_state(), "analyst", "Total by region?")
    assert found["answer"] == {"language": by, "query": "the query", **delivered}
    assert found["detail"]["queries"][by]["result"] == delivered
    assert found["detail"]["how"]["model_input"]["rows"] == 0


@pytest.mark.parametrize(
    ("by", "result", "page"),
    [
        (
            "sql",
            {"columns": ["region", "total"], "rows": ROWS},
            {
                "columns": ["region", "total"],
                "rows": ROWS,
                "row_count": 2,
                "total_rows": 2,
                "truncated": False,
            },
        ),
        (
            "cypher",
            {"columns": ["region"], "rows": ROWS},
            {
                "columns": ["region"],
                "rows": ROWS,
                "row_count": 2,
                "total_rows": 2,
                "truncated": False,
            },
        ),
    ],
)
async def test_an_answer_of_rows_is_their_page_and_the_count_the_model_read(jobs, by, result, page):
    if by == "cypher":
        jobs.made["sql"] = BranchResult(error="Not available: no table holds it")
    jobs.made[by] = BranchResult(query="the query", result=result, how=HOW)
    found = await search_commands.answer_with_rows(chat_mod_state(), "analyst", "Total by region?")
    assert found["answer"] == {"language": by, "query": "the query", **page}
    assert found["detail"]["how"]["model_input"]["rows"] == 2


@pytest.mark.parametrize(
    ("target", "result"),
    [
        # GraphQL's document (nl.executor._execute_graphql).
        ("graphql", {"data": {"orders": ROWS}}),
        # gRPC's group-by and aggregate documents, and its masked read's rows.
        ("grpc", {"group_by": [{"region": "north", "count": 1}]}),
        ("grpc", {"aggregate": {"count": 2}, "nodes": ROWS}),
        ("grpc", {"columns": ["region", "total"], "rows": ROWS}),
        # The REST and JSON:API routes' bodies, as each answers.
        ("openapi", ROWS),
        ("jsonapi", {"data": [{"type": "orders", "id": "1", "attributes": ROWS[0]}]}),
        # Any language's result delivered to the results store.
        ("graphql", DELIVERED["object-store"]),
        ("grpc", DELIVERED["local"]),
        ("openapi", DELIVERED["local"]),
        ("jsonapi", DELIVERED["object-store"]),
    ],
)
async def test_a_language_that_does_not_answer_is_shown_as_its_result_is(jobs, target, result):
    jobs.made[target] = BranchResult(query="the query", result=result)
    found = await search_commands.answer_with_rows(chat_mod_state(), "analyst", "Total by region?")
    shown = found["detail"]["queries"][target]["result"]
    if isinstance(result, dict) and {"columns", "rows"} <= result.keys():
        assert (shown["rows"], shown["row_count"]) == (ROWS, 2)
    else:
        assert shown == result
    assert found["answer"]["language"] == "sql"


async def test_the_agent_is_told_where_a_delivered_answer_went(model, jobs):  # noqa: F811
    delivered = DELIVERED["object-store"]
    jobs.made["sql"] = dataclasses.replace(jobs.made["sql"], result=delivered)
    model.script([ASKED], "The answer was delivered as a file of 250000 rows.")
    events = await _say(AgentTurn(_served()))
    told = json.dumps(model.calls()[1].messages[-1], default=str)
    assert delivered["redirect"]["redirect_url"] in told and "250000" in told
    [made] = [e for e in events if e["type"] == chat_page.MADE]
    assert made["queries"]["sql"]["result"] == delivered
    assert made["how"]["model_input"]["rows"] == 0


async def test_no_generated_query_reaches_a_person_who_may_not_open_explore(
    model,  # noqa: F811
    jobs,
    monkeypatch,
):
    def _chats_only(state: Any, role: str, request: Any) -> Any:
        person = as_told(state, role, request)
        return dataclasses.replace(person, rights=person.rights - {"query_development"} | {"chat"})

    as_told = chat_mod.person_of
    monkeypatch.setattr(chat_mod, "person_of", _chats_only)
    model.script([ASKED], [UPDATED], "The north leads.")
    events = await _say(AgentTurn(_served()))
    [version] = _versions(events)
    assert version["results"]["answer"]["value"] == ROWS
    assert SQL not in json.dumps(events) and "MATCH" not in json.dumps(events)
    # Nor what a step was given, where a statement is written.
    badges = [e for e in events if e["type"] == "tool_use"]
    assert badges and all("input" not in e for e in badges), badges
    # Nor is the model told it, which would say it when asked.
    told = json.dumps(model.calls()[1].messages[-1], default=str)
    assert "north" in told and SQL not in told


async def test_its_generator_is_told_to_the_model_as_the_one_that_answers(model):  # noqa: F811
    model.script("Fine.")
    await _say(AgentTurn(_served()))
    [sent] = model.calls()
    said = sent.tools["generate_explore_queries"]["description"]
    assert "runs it under your role" in said and "Explore" not in said
    assert "run its sql query with run_sql" not in sent.system
    assert mcp_address.current() is None


@pytest.mark.parametrize("choice", list(QUERY_CHOICES))
async def test_an_agent_of_the_api_choice_is_sent_to_sql_nowhere_it_is_not_told_otherwise(
    model,  # noqa: F811
    choice,
):
    """REQ-1400: the whole of what it is told, where the page's own words and the choice's meet."""
    model.script("Fine.")
    await _say(AgentTurn(_served(**{STRICT: choice})))
    [sent] = model.calls()
    assert ("Read other data with run_sql" in sent.system) is (choice != API)
    assert ("this is followed instead" in sent.system) is (choice == API)
    assert QUERY_CHOICES[choice] in sent.system


# -- the languages a job writes --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("languages", "run", "answered"),
    [
        (None, set(QUERY_LANGUAGES), set(QUERY_LANGUAGES)),
        ([], {"sql"}, {"sql"}),
        (["cypher"], {"sql", "cypher"}, {"sql", "cypher"}),
        # gRPC is rewritten from the GraphQL, which nobody asked to see.
        (["grpc"], {"sql", "graphql", "grpc"}, {"sql", "grpc"}),
    ],
)
def test_a_job_writes_the_languages_asked_for_and_always_sql(languages, run, answered):
    ran, shown = runner._branches_for(languages)  # noqa: SLF001
    assert (set(ran), set(shown)) == (run, answered)


async def test_a_language_there_is_not_is_refused_before_the_job_begins():
    store, job_id = InMemoryJobStore(), new_job_id()
    await store.put(NlJob(job_id=job_id, nl_query="q", role="analyst"))
    with pytest.raises(ValueError, match="'malloy'"):
        await runner.run_nl_job(
            job_id, "q", "analyst", None, store, None, deliver=None, languages=["malloy"]
        )
    assert (await store.get(job_id)).state == "pending"


def test_the_role_a_set_of_roles_acts_as_is_not_among_the_roles_it_is_granted():
    """REQ-1620: it is never listed; whoever acts as it reaches the agent through its members."""
    from provisa.security.meta_role import meta_role_id

    held = ["viewer", meta_role_id(["analyst", "viewer"]), "analyst"]
    assert ask_your_data.definition([], held)["roles"] == ["viewer", "analyst"]
    assert ask_your_data.ref(held)[2] == ("viewer", "analyst")
