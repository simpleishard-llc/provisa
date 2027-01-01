# Copyright (c) 2026 Kenneth Stott
# Canary: a24803ce-e013-4633-9a9f-2d6ea524dd37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A step the model does may name its provider and model (REQ-2479): the turn, its helpers included,
is answered by that provider's model whatever the organization or the deployment has set, and is
refused, saying which provider, when the organization has not set it up. A step that names none is
the organization's, as before. Whoever may define an agent is offered the providers set up."""

# Requirements: REQ-2465, REQ-2479

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

import provisa.api.app as app_mod
from provisa.agents.plan import ModelStep, model_named
from provisa.api.admin import agents_admin, ai_models_router
from provisa.api.errors import ApiError
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import status as status_mod
from provisa.core import org_secrets
from provisa.core.org_secrets import AI_KEY_ENV
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)
from tests.unit.test_agents_chat_page import _agent, _anthropic, _openai, _say, _turn
from tests.unit.test_mcp_chat import _install_fake_aisuite, _install_fake_anthropic

GATEWAY = {
    "id": "gateway",
    "style": "openai",
    "base_url": "https://gateway.example/v1",
    "api_key_env": "GATEWAY_KEY",
}


def _step(**named: str) -> list[dict[str, str]]:
    return [{"name": "answer", "does": "model", **named}]


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    """``deployment(keys, chat=..., endpoints=...)``: the vendors with a key, the model assigned to
    the chat, and the custom endpoints; no other vendor has a key."""
    for variable in (*AI_KEY_ENV.values(), "GATEWAY_KEY", "PROVISA_MCP_CHAT_MODEL"):
        monkeypatch.delenv(variable, raising=False)

    def _set(*keys: str, chat: Any = None, endpoints: list[dict] | None = None) -> dict:
        for vendor in keys:
            monkeypatch.setenv(AI_KEY_ENV[vendor], f"key-{vendor}")
        cfg = {
            "sources": [],
            "ai_models": {} if chat is None else {"mcp_chat": chat},
            "ai_endpoints": endpoints or [],
        }
        path = tmp_path / "provisa.yaml"
        path.write_text(yaml.dump(cfg))
        monkeypatch.setenv("PROVISA_CONFIG", str(path))
        return cfg

    return _set


# -- what a step may name --------------------------------------------------------------------------


def test_a_step_that_names_none_is_written_as_before():
    assert _agent(plan=_step())["plan"] == _step()
    assert model_named([ModelStep(name="answer", does="model")]) is None


def test_a_step_keeps_the_provider_and_model_it_names():
    plan = _step(provider="openai", model="gpt-x")
    assert _agent(plan=plan)["plan"] == plan
    assert _turn(plan=plan).model_named() == ("openai", "gpt-x")


@pytest.mark.parametrize("named", [{"provider": "openai"}, {"model": "gpt-x"}])
def test_a_provider_and_a_model_are_named_together(named):
    with pytest.raises(ValidationError, match="a provider and a model together"):
        _agent(plan=_step(**named))


# -- the model that answers ------------------------------------------------------------------------


async def test_the_step_is_answered_by_another_vendor_than_the_organizations(
    deployment, monkeypatch
):
    deployment("anthropic", "openai", chat="claude-opus-4-8")
    # The deployment's own choice of model is another vendor's: it is not sent to this one.
    monkeypatch.setenv("PROVISA_MCP_CHAT_MODEL", "claude-sonnet-5")
    unused = _install_fake_anthropic(monkeypatch, [])
    made = _install_fake_aisuite(monkeypatch, _openai(["All is well."]))
    plan = _step(provider="openai", model="gpt-4o-mini")
    events = await _say(_turn(contract=None, plan=plan))
    assert {"type": "text", "text": "All is well."} in events
    assert [c["model"] for c in made["provider"].calls] == ["gpt-4o-mini"]
    assert unused == {}


async def test_the_step_is_answered_by_anthropic_where_the_organization_uses_another(
    deployment, monkeypatch
):
    deployment("anthropic", "openai", chat={"vendor": "openai", "model": "gpt-4o-mini"})
    unused = _install_fake_aisuite(monkeypatch, [])
    made = _install_fake_anthropic(monkeypatch, _anthropic(["All is well."]))
    await _say(_turn(contract=None, plan=_step(provider="anthropic", model="claude-haiku-5-5")))
    assert [c["model"] for c in made["client"].messages.calls] == ["claude-haiku-5-5"]
    assert unused == {}


async def test_the_step_is_answered_where_the_organization_has_no_model(deployment, monkeypatch):
    monkeypatch.setenv("GATEWAY_KEY", "k")
    deployment(endpoints=[GATEWAY])
    made = _install_fake_aisuite(monkeypatch, _openai(["All is well."]))
    await _say(_turn(contract=None, plan=_step(provider="gateway", model="llama")))
    assert [c["model"] for c in made["provider"].calls] == ["llama"]


async def test_a_step_that_names_none_is_answered_by_the_organizations(deployment, monkeypatch):
    deployment("anthropic", "openai", chat={"vendor": "openai", "model": "gpt-4o-mini"})
    made = _install_fake_aisuite(monkeypatch, _openai(["All is well."]))
    await _say(_turn(contract=None))
    assert [c["model"] for c in made["provider"].calls] == ["gpt-4o-mini"]


async def test_a_provider_that_is_not_set_up_is_refused_and_no_other_answers(
    deployment, monkeypatch
):
    deployment("anthropic", chat="claude-opus-4-8")
    asked = _install_fake_anthropic(monkeypatch, [])
    events = await _say(_turn(contract=None, plan=_step(provider="openai", model="gpt-x")))
    assert [e["type"] for e in events] == ["error", "done"]
    assert "names the provider 'openai', which is not set up" in events[0]["error"]
    assert asked == {}


@pytest.mark.parametrize("endpoints", [[], [{**GATEWAY, "enabled": False}]])
async def test_a_step_whose_endpoint_is_gone_or_off_is_refused_by_name(
    deployment, monkeypatch, endpoints
):
    monkeypatch.setenv("GATEWAY_KEY", "k")
    deployment("anthropic", chat="claude-opus-4-8", endpoints=endpoints)
    asked = _install_fake_aisuite(monkeypatch, [])
    events = await _say(_turn(contract=None, plan=_step(provider="gateway", model="llama")))
    assert [e["type"] for e in events] == ["error", "done"]
    assert "names the provider 'gateway', which is not set up" in events[0]["error"]
    assert "no enabled AI endpoint or provider named 'gateway'" in events[0]["error"]
    assert asked == {}


async def test_whether_the_page_can_chat_is_asked_of_the_steps_provider(deployment, monkeypatch):
    """The organization has no model of its own, and one agent names a provider that is set up."""
    monkeypatch.setenv("GATEWAY_KEY", "k")
    deployment(endpoints=[GATEWAY])
    held = {
        "own": _agent(plan=_step(provider="gateway", model="llama")),
        "organizations": _agent(plan=_step()),
        "missing": _agent(plan=_step(provider="openai", model="gpt-x")),
    }

    async def _held(_role: Any, name: str) -> dict:
        return held[name]

    monkeypatch.setattr(agents_admin, "agent_to_use", _held)
    monkeypatch.setattr(status_mod, "acting_role_of_request", lambda _request: "r")
    monkeypatch.setattr(status_mod, "has_capability_request", lambda _request, _right: False)
    monkeypatch.setattr(app_mod, "state", SimpleNamespace(multitenancy=False))
    answered = {n: (await status_mod.mcp_chat_status(None, n))["configured"] for n in held}
    assert answered == {"own": True, "organizations": False, "missing": False}


async def test_a_helper_of_the_turn_is_answered_by_the_same_model(deployment, monkeypatch):
    deployment("anthropic", "openai", chat="claude-opus-4-8")
    turn = _turn(contract=None, plan=_step(provider="openai", model="gpt-4o-mini"))
    assert await chat_mod._turn_model(SimpleNamespace(), turn) == "gpt-4o-mini"
    seen: list[Any] = []

    async def _loop(*_args: Any, **turn_: Any):
        seen.append(turn_["agent"])
        yield {"type": "done"}

    given = {"state": None, "role": "r", "scope": None, "person": None, "agent": turn}
    async for _ in chat_mod._helper_conversation(_loop, "look it up", None, **given):
        pass
    assert seen == [turn]


# -- what its author is offered --------------------------------------------------------------------


@pytest.fixture
def offered(deployment, monkeypatch):
    """The two reads of the form, for a caller who may define agents and administers nothing."""
    allowed: list[str] = [agents_admin.AGENT_RW]

    def _require(_request: Any, right: str) -> None:
        if right not in allowed:
            raise ApiError(403, "auth.forbidden", "Not allowed")

    def _administers(_request: Any) -> None:
        raise ApiError(403, "auth.forbidden", "Administers nothing")

    async def _no_stored_key(_db: Any) -> dict[str, str]:
        return {}

    monkeypatch.setattr(agents_admin, "require_capability_request", _require)
    monkeypatch.setattr(ai_models_router, "require_org_settings", _administers)
    monkeypatch.setattr(org_secrets, "read_org_api_keys", _no_stored_key)
    monkeypatch.setattr(chat_mod, "read_org_api_keys", _no_stored_key)
    monkeypatch.setattr(app_mod, "state", SimpleNamespace(model_db=object(), multitenancy=False))

    def _serve(cfg: dict) -> list[str]:
        async def _config(*_args: Any) -> dict:
            return cfg

        monkeypatch.setattr(ai_models_router, "_effective_config", _config)
        monkeypatch.setattr(chat_mod, "_effective_config", _config)
        return allowed

    return _serve


async def test_the_providers_offered_are_those_set_up(deployment, offered, monkeypatch):
    monkeypatch.setenv("GATEWAY_KEY", "k")
    off = {**GATEWAY, "id": "switched_off", "enabled": False}
    no_key = {**GATEWAY, "id": "no_key", "api_key_env": "UNSET_KEY"}
    offered(
        deployment(
            "openai",
            chat={"vendor": "ollama", "model": "llama3"},
            endpoints=[GATEWAY, off, no_key],
        )
    )
    answer = await agents_admin.list_model_providers(SimpleNamespace())
    # Not anthropic, which other roles are assigned by default: it has no key.
    assert answer == {"providers": ["gateway", "ollama", "openai"]}


async def test_the_models_of_a_provider_are_offered_with_it(deployment, offered, monkeypatch):
    offered(deployment("openai"))

    async def _listed(vendor: str, api_key: str) -> list[str]:
        assert (vendor, api_key) == ("openai", "key-openai")
        return ["gpt-x", "gpt-y"]

    monkeypatch.setattr("provisa.llm.vendor_models.fetch_vendor_models", _listed)
    monkeypatch.setattr(org_secrets, "org_ai_key", _key_of)
    answer = await agents_admin.list_provider_models(SimpleNamespace(), "openai")
    assert answer == {"provider": "openai", "models": ["gpt-x", "gpt-y"]}


async def _key_of(_db: Any, vendor: str) -> str:
    return f"key-{vendor}"


async def test_only_who_may_define_an_agent_is_offered_them(deployment, offered):
    offered(deployment("openai")).clear()
    for read in (
        agents_admin.list_model_providers(SimpleNamespace()),
        agents_admin.list_provider_models(SimpleNamespace(), "openai"),
    ):
        with pytest.raises(ApiError) as refused:
            await read
        assert refused.value.status_code == 403
