# Copyright (c) 2026 Kenneth Stott
# Canary: 9f8ec181-8f5a-4289-bb1d-884e8da4a52c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Chat is a right of its own (REQ-2469): it opens the chat's routes and nothing else, and a person
without query_development is answered with no way to an Explore page."""

# Requirements: REQ-2469, REQ-2246, REQ-2155

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api.mcp import chat, improvement_tools, polly_pages, status
from provisa.api.mcp import tools as mcp_tools
from provisa.api.mcp.polly_person import person_of
from provisa.auth.models import AuthIdentity
from provisa.core.db import STANDARD_ROLE_RIGHTS, STANDARD_ROLES
from provisa.core.env_authority import ENVIRONMENT_OWNER_CAPABILITIES
from provisa.security.inheritance import OWN_DOMAIN_ACCESS
from provisa.security.meta_role import _role as fold_members
from provisa.security.rights import PUBLIC_READ_RIGHTS, Capability, holds_only_unreading, reads_data
from tests.role_state import RoleState
from tests.unit.test_mcp_chat import _block, _install_fake_anthropic

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_ROUTES = ("/admin/mcp/chat", "/admin/mcp/search-catalog", "/admin/mcp/call-command")
_ASKER = {
    "id": "asker",
    "description": "Asks questions.",
    "capabilities": ["chat", "usage"],
    "domain_access": ["*"],
}
_BUILDER = {
    "id": "builder",
    "description": "Writes queries.",
    "capabilities": ["query_development", "usage"],
    "domain_access": ["*"],
}


def _state(*roles: dict):
    context = SimpleNamespace(tables={}, joins={})
    return RoleState(
        contexts={r["id"]: context for r in roles},
        roles={r["id"]: dict(r) for r in roles},
        config=SimpleNamespace(roles=[], derived_roles=[]),
        multitenancy=False,
    )


def _identity(role: str) -> AuthIdentity:
    return AuthIdentity(
        user_id="ada", email=None, display_name=None, roles=[role], acting_roles=[role]
    )


def _client(monkeypatch, role: str) -> TestClient:
    import provisa.api.app as app_mod
    from provisa.api import startup_seed
    from provisa.api.errors import ApiError
    from fastapi.responses import JSONResponse

    state = _state(_ASKER, _BUILDER)
    monkeypatch.setattr(app_mod, "state", state)
    monkeypatch.setattr(startup_seed, "state", state)
    app = FastAPI()

    @app.middleware("http")
    async def _signed_in(request, call_next):
        request.state.identity = _identity(role)
        request.state.role = role
        return await call_next(request)

    @app.exception_handler(ApiError)
    async def _named(_request, exc):
        return JSONResponse({"detail": str(exc.detail)}, status_code=exc.status_code)

    app.include_router(status.router)
    return TestClient(app)


# -- the routes --------------------------------------------------------------------------------


@pytest.mark.parametrize("path", _ROUTES)
def test_a_role_without_chat_is_refused_by_name(monkeypatch, path):
    """query_development opens no chat."""
    answer = _client(monkeypatch, "builder").post(path, json={"messages": []})
    assert answer.status_code == 403, answer.text
    assert "'chat'" in answer.json()["detail"]


async def _no_news(state, _person):
    return improvement_tools.News(state, [])


@pytest.fixture
def configured(monkeypatch, tmp_path):
    cfg = tmp_path / "provisa.yaml"
    cfg.write_text(
        "sources: []\nai_models:\n  mcp_chat: {vendor: anthropic, model: claude-haiku-5-5}\n"
    )
    monkeypatch.setenv("PROVISA_CONFIG", str(cfg))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    # REQ-2467: these stand-in states hold no control plane to read a person's requests from.
    monkeypatch.setattr(improvement_tools.News, "of", _no_news)


def _step(*calls: tuple[str, dict]):
    blocks = [
        _block(type="tool_use", name=n, input=i, id=f"t{k}") for k, (n, i) in enumerate(calls)
    ]
    return SimpleNamespace(content=blocks, stop_reason="tool_use")


def _said(text: str):
    return SimpleNamespace(content=[_block(type="text", text=text)], stop_reason="end_turn")


def test_chat_alone_answers_and_opens_no_explore_page(monkeypatch, configured):
    ran = []

    async def run_sql(state, role, sql, **_kwargs):
        ran.append((role, sql))
        return {"columns": ["n"], "rows": [{"n": 3}], "row_count": 1}

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    script = [
        _step(("run_sql", {"sql": "SELECT count(*) AS n FROM sales.orders"})),
        _step(("navigate", {"route": "/sql?x=1", "state": {"sql": "SELECT 1"}})),
        _said("There are 3 orders."),
    ]
    holder = _install_fake_anthropic(monkeypatch, script)
    asked = {"messages": [{"role": "user", "content": "how many orders?"}]}
    answer = _client(monkeypatch, "asker").post("/admin/mcp/chat", json=asked)
    assert answer.status_code == 200, answer.text
    events = [json.loads(b[len("data:") :]) for b in answer.text.split("\n\n") if b.strip()]
    assert not [e for e in events if e["type"] in ("error", "awaiting_client_tools")], events
    assert "There are 3 orders." in "".join(e["text"] for e in events if e["type"] == "text")
    assert ran == [("asker", 'SELECT COUNT(*) AS "n" FROM "sales"."orders"')]
    told = holder["client"].messages.calls[-1]["messages"][-1]["content"][0]
    assert told["is_error"] and "query_development" in told["content"]


# -- what it does not widen --------------------------------------------------------------------


def test_chat_reads_no_data_of_its_own():
    assert not reads_data(["chat"])
    assert not reads_data(["chat", "command_execution"])
    assert holds_only_unreading(["chat"])
    assert holds_only_unreading(["chat", "command_execution"])
    assert reads_data(["chat", "usage"])


@pytest.mark.parametrize("held", [["chat"], ["chat", "command_execution"]])
def test_a_role_of_chat_adds_no_read_reach_to_those_it_is_held_with(held):
    reader = {
        "id": "reader",
        "description": "",
        "capabilities": ["usage"],
        "domain_access": ["sales"],
        OWN_DOMAIN_ACCESS: ["sales"],
    }
    asker = {**reader, "id": "asker", "capabilities": held, "domain_access": ["hr"]}
    asker[OWN_DOMAIN_ACCESS] = ["hr"]
    assert fold_members([reader, asker], "meta:asker+reader")["domain_access"] == ["sales"]


def test_owning_an_environment_gives_no_chat():
    """REQ-2469 (4): an administrator gives or withholds it alone."""
    assert "chat" not in ENVIRONMENT_OWNER_CAPABILITIES


# -- who holds it ------------------------------------------------------------------------------


def test_the_standard_roles_hold_chat():
    """Every one a person of an organization is given: platform_admin holds no right in one
    (REQ-1327), and the public visitor reads what is published and nothing else (REQ-1058)."""
    without = {r for r in STANDARD_ROLES if "chat" not in STANDARD_ROLE_RIGHTS[r]}
    assert without == {"platform_admin", "public"}
    assert "chat" in STANDARD_ROLES["viewer"].capabilities
    assert "chat" not in PUBLIC_READ_RIGHTS


# -- what Polly is told, and may open ----------------------------------------------------------

_EXPLORE = re.compile(
    r"(?<![\w/}.])/(?:query|schema|graph|sparql|sql|nl|grpc|jsonapi|odata|openapi|python|notebook"
    r"|science)\b(?!/)"
)


def _turn(role: dict, hosted: bool) -> tuple[list[dict], str]:
    person = person_of(_state(role), role["id"], None)
    tools = chat._tools_for(person, hosted=hosted)
    return tools, chat._system_prompt(None, person=person, tools=tools)


@pytest.mark.parametrize("hosted", [True, False])
@pytest.mark.parametrize("standard", [None, *sorted(STANDARD_ROLES)])
def test_only_who_may_open_explore_is_told_of_its_pages(standard, hosted):
    role = (
        _ASKER
        if standard is None
        else {**_ASKER, "id": standard, "capabilities": sorted(STANDARD_ROLE_RIGHTS[standard])}
    )
    tools, prompt = _turn(role, hosted)
    explores = "query_development" in role["capabilities"]
    assert ("THE QUERY SURFACES:" in prompt) is explores
    assert ("CANNOT OPEN EXPLORE" in prompt) is not explores
    if not explores:
        assert _EXPLORE.findall(prompt) == []
        assert _EXPLORE.findall(json.dumps(tools)) == []
        assert "Graph page" not in json.dumps(tools) + prompt
    # The tools themselves are the ones their rights give, as an MCP client's are (REQ-2246).
    assert {"run_sql", "generate_explore_queries", "render_graph"} <= {t["name"] for t in tools}


def _refusal(role: dict, route: str) -> str | None:
    call = {"id": "c", "name": "navigate", "input": {"route": route}}
    return chat._refused_pages(_state(role), role["id"], [call], None).get("c")


@pytest.mark.parametrize("route", sorted(polly_pages.EXPLORE_PAGES))
def test_polly_opens_no_explore_page_for_who_may_not(route):
    for written in (route, f"{route}/", f"{route}?a=b", f"{route}#x", f"https://p.test{route}"):
        refused = _refusal(_ASKER, written)
        assert refused is not None and "query_development" in refused, written
        assert _refusal(_BUILDER, written) is None


def test_polly_still_opens_the_other_pages():
    for route in ("/data-products", "/context/glossary?term=3", "/explore"):
        assert _refusal(_ASKER, route) is None


def test_the_explore_pages_are_those_the_app_gates_on_query_development():
    app = (_REPO / "provisa-ui/src/App.tsx").read_text()
    gates = {}
    for block in app.split("<Route")[1:]:
        path = re.search(r'\bpath="([^"]+)"', block)
        gate = re.search(r'capability="(\w+)"', block)
        if path and gate:
            gates[path[1]] = gate[1]
    gated = {path for path, gate in gates.items() if gate == "query_development"}
    # /python and /notebook share one mapped route; /science redirects to /python.
    assert gated | {"/python", "/notebook", "/science"} == polly_pages.EXPLORE_PAGES
    assert gates["/explore"] == "chat"


def test_the_right_is_in_the_vocabulary():
    assert Capability("chat") is Capability.CHAT
