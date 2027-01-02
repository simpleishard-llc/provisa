# Copyright (c) 2026 Kenneth Stott
# Canary: 33392bbe-2173-414d-897f-f4152edc90df
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2114: Polly's reach into the admin API the UI uses.

She reads the real admin GraphQL schema and runs its queries as the user (a mutation is never run
here: it is confirmed by the user and sent by their browser); she lists the UI's REST routes; she
runs the Relationships page's own discovery for one table as the user; and an Explore question
reaches all nine surfaces."""

# Requirements: REQ-2114

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, UploadFile
from pydantic import BaseModel

from provisa.api.mcp import admin_api
from provisa.api.search_commands import science_surfaces

pytestmark = pytest.mark.unit


def test_the_schema_lists_its_mutations_as_signatures_narrowed_by_a_word():
    found = admin_api.schema_fields("mutation", "relationship")
    by_name = {f["name"]: f for f in found}
    assert "createRelationship" in by_name
    assert by_name["createRelationship"]["signature"].startswith("createRelationship(input: ")
    assert all(
        "relationship" in f["name"].lower()
        or "relationship" in f["description"].lower()
        or f["takes"]
        for f in found
    )


@pytest.mark.parametrize(
    ("search", "operation"),
    [
        ("computed", "updateTable"),
        ("computed column", "updateTable"),
        ("computed column", "registerTable"),
        ("create view", "registerTable"),
        ("viewSql", "registerTable"),
    ],
)
def test_what_a_table_save_can_do_is_found_by_its_name(search, operation):
    """Polly searched for these, found nothing, and said she had no tool for them."""
    assert operation in {f["name"] for f in admin_api.schema_fields("mutation", search)}


def test_an_operation_is_told_by_what_its_resolver_says():
    listed = {f["name"]: f for f in admin_api.schema_fields("mutation")}
    assert listed["registerTable"]["description"].startswith("Register a source's table, or create")


def test_a_search_names_the_input_that_holds_the_word():
    found = {f["name"]: f for f in admin_api.schema_fields("mutation", "expression")}
    assert "ComputedColumnInput.expression" in found["registerTable"]["takes"]


def test_a_search_for_a_word_nothing_holds_finds_nothing():
    assert admin_api.schema_fields("mutation", "zzyzx view") == []


def test_a_named_input_type_is_given_in_full():
    source_input = admin_api.schema_type("SourceInput")
    assert source_input["kind"] == "input"
    assert {"id", "type"} <= {f["name"] for f in source_input["fields"]}
    with pytest.raises(ValueError, match="no type 'NoSuchType'"):
        admin_api.schema_type("NoSuchType")


async def test_a_query_runs_through_the_admin_schema_with_the_users_request():
    result = await admin_api.run_query("{ __typename }", None, request=SimpleNamespace())
    assert result == {"data": {"__typename": "Query"}, "errors": []}


async def test_a_mutation_is_never_run_here():
    with pytest.raises(ValueError, match="propose a mutation with admin_mutation"):
        await admin_api.run_query(
            'mutation { deleteSource(id: "x") { success } }', None, request=SimpleNamespace()
        )


class _Body(BaseModel):
    reason: str


def _app() -> FastAPI:
    app = FastAPI()

    @app.post("/admin/discover/candidates/{candidate_id}/reject")
    async def reject(candidate_id: int, body: _Body):
        """Reject a relationship candidate.

        More detail."""

    @app.post("/admin/code/uploads")
    async def upload(file: UploadFile):
        """Upload a code archive."""

    @app.post("/admin/orgs/{org_id}/code-uploads/archive")
    async def archive(org_id: str, filename: str):
        """Keep an archive of code; its code's content hash."""

    @app.get("/admin/graphql")
    async def graphql():
        """The GraphQL endpoint."""

    @app.get("/data/sql")
    async def data():
        """A data route."""

    return app


def test_the_uis_rest_routes_are_listed_with_their_bodies():
    routes = admin_api.rest_routes(_app())
    assert routes == [
        {
            "method": "POST",
            "path": "/admin/code/uploads",
            "summary": "Upload a code archive.",
            "query": [],
            "body": {"multipart": ["file"]},
        },
        {
            "method": "POST",
            "path": "/admin/discover/candidates/{candidate_id}/reject",
            "summary": "Reject a relationship candidate.",
            "query": [],
            "body": {"json": {"reason": "str"}},
        },
        {
            "method": "POST",
            "path": "/admin/orgs/{org_id}/code-uploads/archive",
            "summary": "Keep an archive of code; its code's content hash.",
            "query": ["filename"],
            "body": None,
        },
    ]
    assert [r["path"] for r in admin_api.rest_routes(_app(), "upload a code")] == [
        "/admin/code/uploads"
    ]


async def test_discovery_runs_for_the_named_table_as_a_stored_run_jev_asked_by_name(
    monkeypatch, tmp_path
):
    """REQ-413, REQ-1789: MCP's table-scope discovery is a run of the table's domain: every
    proposal it read is stored with the run, and Jev is asked about the tables and columns by
    name with their context, its score shown beside the model's, which decides."""
    import json

    from provisa.api.admin import discovery
    from tests.unit.test_discovery_run_api import (
        _REQUEST,
        _World,
        _named,
        _store,
        _suggestion,
        _table,
    )

    db = await _store(f"sqlite+pysqlite:///{tmp_path / 'store.db'}")
    await _table(
        db, 7, "sales", "orders", [("id", "integer", True), ("customer_id", "integer", False)]
    )
    await _table(db, 8, "sales", "customers", [("id", "integer", True), ("name", "text", False)])
    await _table(db, 9, "crm", "leads", [("id", "integer", True)])
    world = _World(
        monkeypatch,
        db,
        config={"ai_models": {"relationship_inference": {"vendor": "openai", "model": "gpt-t"}}},
        api_keys={"openai": "k"},
    )
    # customers.id holds both customers orders name and two of the three orders' ids: the first
    # pair measures contained in a key, the second under the threshold (REQ-413).
    world.measured.values[("customers", "id")] = [1, 2, 4]
    world.answers = [
        json.dumps(
            [
                _suggestion((7, "customer_id"), (8, "id"), 0.95),
                _suggestion((7, "id"), (8, "id"), 0.3),
            ]
        )
    ]
    asked: list[tuple[dict, list[dict]]] = []

    async def jev_key(pool, vendor):
        assert vendor == "jev"
        return "ts-key"

    async def evaluate(api_key, state, questions):
        asked.append((state, questions))
        return {"answers": {q["id"]: {"noul": 0.31} for q in questions}}

    monkeypatch.setattr("provisa.core.org_secrets.org_ai_key_or_none", jev_key)
    monkeypatch.setattr("provisa.jev.client.evaluate", evaluate)
    state = SimpleNamespace(
        model_db=db,
        tables=[
            {"id": 7, "domain_id": "sales", "schema_name": "public", "table_name": "orders"},
            {"id": 8, "domain_id": "sales", "schema_name": "public", "table_name": "customers"},
        ],
    )
    found = await admin_api.discover_relationships(state, "sales", "orders", request=_REQUEST)

    # A run of the table's domain, its scope stored as the dialog's is.
    run = (await discovery.get_run(_REQUEST, found["run_id"]))["run"]
    assert run["status"] == "done"
    assert run["scope"]["source_domains"] == ["sales"]
    # The model's 0.95 makes a suggestion though Jev gave 0.31; it is the candidate to accept.
    assert [(c["source_column"], c["target_column"]) for c in found["candidates"]] == [
        ("customer_id", "id")
    ]
    assert found["semantics"]["suggested"] == 1
    # Jev re-scores every semantic proposal of the model, before the band is judged on the
    # model's confidence (REQ-413, amended 2026-11-16), and scored both under the threshold.
    assert (found["semantics"]["scored"], found["semantics"]["scored_below_threshold"]) == (2, 2)
    # Every proposal it read is stored with the run, with both scores.
    stored = (await discovery.list_proposals(_REQUEST, found["run_id"]))["proposals"]
    assert found["proposals"] == stored
    named = _named(stored)
    assert [(r["source_column"], r["confidence"], r["scored"], r["reason"]) for r in named] == [
        ("customer_id", 0.95, 0.31, None),
        ("id", 0.3, 0.31, "below_threshold"),
    ]
    # The column pair of a listed table pair the model did not name is listed too, scored zero
    # (REQ-413, amended 2026-11-18): orders' own id and customer_id. The model stated no
    # confidence for it, so its Confidence is empty, never 0 (REQ-413, amended 2026-11-28).
    assert [
        (
            r["source_table_id"],
            r["source_column"],
            r["target_table_id"],
            r["target_column"],
            r["confidence"],
            r["reason"],
        )
        for r in stored
        if r not in named
    ] == [(7, "id", 7, "customer_id", None, "below_threshold")]
    # Jev was asked with the tables and columns by name and their context, no sample values.
    ((jev_state, questions),) = asked
    assert [t["table"]["name"] for t in jev_state["tables"]] == ["orders", "customers"]
    assert "column 'customer_id' of table 'orders' (id 7)" in questions[0]["instructions"]
    assert "sample_values" not in json.dumps(jev_state)

    with pytest.raises(ValueError, match="names 0 registered tables"):
        await admin_api.discover_relationships(state, "sales", "returns", request=_REQUEST)


def test_an_explore_question_reaches_the_nl_python_and_notebook_surfaces():
    sql = {"query": 'SELECT "id" FROM "sales"."orders"', "error": None}
    surfaces = science_surfaces("top customers", sql)
    assert surfaces["nl"] == {"query": "top customers", "error": None}
    assert surfaces["python"]["query"] == (
        "import provisa_client\n"
        "provisa_client.sign_in()\n"
        'df = provisa_client.query(\'SELECT "id" FROM "sales"."orders"\')\n'
        "df"
    )
    # REQ-2071 (amended 2026-12-01): the kernel already has the cell magics; no setup cell.
    assert surfaces["notebook"] == {
        "cells": ['%%sql\nSELECT "id" FROM "sales"."orders"'],
        "error": None,
    }


def test_a_question_with_no_sql_says_why_on_its_python_and_notebook_surfaces():
    surfaces = science_surfaces("q", {"query": None, "error": "no table matches"})
    assert surfaces["python"] == {"query": None, "error": "no table matches"}
    assert surfaces["notebook"] == {"cells": None, "error": "no table matches"}


def test_the_fields_of_a_new_entity_are_shown_down_to_each_source():
    """Polly was shown no body for this route, guessed a source's fields, and got a server error."""
    from provisa.api.admin.entities_router import router

    app = FastAPI()
    app.include_router(router)
    made = next(
        r
        for r in admin_api.rest_routes(app)
        if (r["method"], r["path"]) == ("POST", "/admin/entities")
    )
    body = made["body"]["json"]
    assert body["term_id"] == "int"
    assert body["sources"][0].keys() == {
        "table_id",
        "column_name",
        "role",
        "key_space",
        "separator",
    }


def test_a_new_entity_with_a_field_missing_is_refused_by_its_name():
    from fastapi.testclient import TestClient

    from provisa.api.admin.entities_router import router

    app = FastAPI()
    app.include_router(router)
    sent = {"term_id": 1, "sources": [{"table_id": 2, "column": "full_name", "role": "name"}]}
    refused = TestClient(app).post("/admin/entities", json=sent)
    assert refused.status_code == 422
    assert [e["loc"][-1] for e in refused.json()["detail"]] == ["column_name"]


def _agent_routes(*rights: str) -> dict[tuple[str, str], dict]:
    from provisa.api.admin.agents_admin import router

    app = FastAPI()
    app.include_router(router)
    listed = admin_api.rest_routes(app, rights=frozenset(rights))
    return {(r["method"], r["path"]): r for r in listed}


_DEFINITION = "/admin/agent-definitions/{name}"


def test_every_agent_route_says_what_it_does():
    """Polly was listed the save and delete routes of an agent with nothing said of them."""
    from provisa.security.rights import Capability

    routes = _agent_routes(*(c.value for c in Capability))
    assert ("DELETE", _DEFINITION) in routes
    assert [key for key, route in routes.items() if not route["summary"]] == []
    save = routes["PUT", _DEFINITION]["summary"]
    for told in ("replace", "domain_id and roles are required", "GET /admin/agent-widgets"):
        assert told in save, told


@pytest.mark.parametrize("route", [("PUT", _DEFINITION), ("POST", f"{_DEFINITION}/page")])
def test_the_lists_of_an_agent_are_shown_as_its_models_hold_them(route):
    """The save body showed plan, layout, views, contract, settings and skills as bare lists."""
    from provisa.agents import contract, plan, skills

    body = _agent_routes("agent_rw")[route]["body"]["json"]
    steps = body["plan"][0]["one_of"]
    assert [set(step) for step in steps] == [
        set(kind.model_fields)
        for kind in (plan.ModelStep, plan.QueryStep, plan.CommandStep, plan.TextStep)
    ]
    assert [step["does"] for step in steps] == [
        f"Literal['{kind}']" for kind in ("model", "query", "command", "text")
    ]
    given = steps[1]["params"][0]["one_of"]
    assert given[:3] == [
        {"ask": "str"},
        {"setting": "str"},
        {"step": "str", "column": "str", "row": "int"},
    ]
    assert steps[2]["arguments"] == {"<str>": {"one_of": given}}
    for name, model in (
        ("layout", contract.LayoutBlock),
        ("settings", contract.AgentSetting),
        ("skills", skills.Skill),
    ):
        assert set(body[name][0]) == set(model.model_fields), name
    assert body["layout"][0]["width"] == "Literal['whole', 'half', 'third']"
    assert set(body["contract"]["ask"][0]) == set(contract.AskValue.model_fields)
    assert set(body["contract"]["results"][0]) == set(contract.AgentResult.model_fields)
    assert body["views"] == "list[Literal['results', 'chat']]"


def test_every_field_of_an_agents_body_is_one_the_agent_has():
    """The shape shown of each field is that of the agent's own field of the same name."""
    from provisa.api.admin.agents_admin import AgentBody
    from provisa.core.models import Agent

    assert AgentBody.checked_as() is Agent
    assert set(AgentBody.model_fields) == set(Agent.model_fields) - {"name"}


def test_the_definition_routes_are_listed_only_to_who_may_define_agents():
    defining = {key for key in _agent_routes("agent_rw") if key[1].startswith(_DEFINITION)}
    assert {("PUT", _DEFINITION), ("DELETE", _DEFINITION)} <= defining
    others = _agent_routes("table_registration", "chat")
    assert [key for key in others if key[1].startswith("/admin/agent-definitions")] == []
