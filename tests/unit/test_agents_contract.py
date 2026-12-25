# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2b9f64-1c0e-4e55-8a3d-95f0b7c216aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's contract (REQ-2465): its settings, what it asks, the parts of its answer and the
layout of its page.

It is checked whichever way the agent is saved, and travels with it. One that declares nothing takes
a question and answers in text. A person's own values for the settings they may set are kept for
them, and one description of the contract is read by every surface.
"""

# Requirements: REQ-2465

from __future__ import annotations

import asyncio
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, get_args

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import select

from provisa.agents.contract import (
    QUERY_LANGUAGES,
    WIDGETS,
    AgentContract,
    LayoutBlock,
    PartKind,
    describe,
    value_refusal,
)
from provisa.api.admin import agents_admin
from provisa.api.errors import ApiError
from provisa.auth.models import public_visitor_id
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_project import project
from provisa.core.models import Agent
from provisa.core.repositories import agent as agent_repo
from provisa.core.schema_org import agent_setting_values
from provisa.nl.job import NlTarget
from provisa.security.rights import PUBLIC_ROLE
from tests.unit import test_agents_definition as definition
from tests.unit import test_apply_writes_org_naming as apply_tests
from tests.unit.test_admin_deletes_need_the_domain import plane  # noqa: F401
from tests.unit.test_agents_definition import _held, _request, _save, org  # noqa: F401
from tests.unit.test_apply_writes_org_naming import db, runtime  # noqa: F401

CONTRACT: dict[str, Any] = {
    "settings": [
        {"name": "within", "type": "domains", "setter": "person"},
        {"name": "strict", "type": "boolean", "default": True, "setter": "person"},
        {
            "name": "languages",
            "type": "choices",
            "options": ["sql", "graphql"],
            "default": ["sql"],
            "setter": "person",
        },
        {"name": "rows", "type": "number", "default": 100, "setter": "definer"},
    ],
    "ask": [
        {"name": "as_of", "type": "date"},
        {"name": "region", "type": "choice", "options": ["east", "west"], "required": True},
    ],
    "answer": [
        {"name": "sales", "kind": "table"},
        {"name": "how", "kind": "explanation"},
    ],
    "layout": [
        {"widget": "heading", "parameters": {"text": "Sales"}},
        {"widget": "question_box", "width": "half"},
        {"widget": "setting", "width": "half", "parameters": {"setting": "strict"}},
        {"widget": "table", "parameters": {"part": "sales"}},
        {"widget": "explanation", "parameters": {"part": "how", "expanded": True}},
        {"widget": "conversation"},
    ],
}


def _contract(**changed: Any) -> dict[str, Any]:
    return {**copy.deepcopy(CONTRACT), **changed}


def _stored(contract: dict[str, Any]) -> dict[str, Any]:
    return AgentContract.model_validate(contract).model_dump()


# --- what is refused ------------------------------------------------------------------------------


def _setting(**changed: Any) -> dict[str, Any]:
    setting = {"name": "strict", "type": "boolean", "default": True, "setter": "person"}
    return {"settings": [{**setting, **changed}], "layout": []}


def _block(widget: str, **parameters: Any) -> dict[str, Any]:
    return {"layout": [{"widget": widget, "parameters": parameters}]}


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        (_setting(name="Strict mode"), "Strict mode.*snake_case"),
        (_setting(type="colour"), "type"),
        (_setting(setter="anyone"), "setter"),
        (_setting(default=None), "'strict' needs a default"),
        (_setting(default="yes"), "default of 'strict' takes true or false"),
        (_setting(type="choice", default="a"), "'strict'.*needs its options"),
        (_setting(options=["a"]), "'strict'.*takes no options"),
        (_setting(type="choice", options=["a", "a"], default="a"), "each once"),
        (_setting(type="choice", options=["a"], default="b"), "takes one of 'a'"),
        (_setting(type="domains", default=["sales"]), "'strict' takes no default"),
        ({"settings": [CONTRACT["settings"][1]] * 2}, "setting strict more than once"),
        ({"ask": [{"name": "question", "type": "text"}]}, "value question more than once"),
        ({"answer": [{"name": "a", "kind": "video"}], "layout": []}, "kind"),
        ({"answer": [{"name": "a", "kind": "text"}] * 2, "layout": []}, "part a more than once"),
        (_block("carousel"), r"block 1 \(carousel\) is no widget"),
        (_block("setting", setting="tone"), r"\(setting\) names the setting 'tone'"),
        (_block("setting"), r"\(setting\) needs its 'setting'"),
        (_block("table", part="profit"), r"\(table\) names the part 'profit'"),
        (_block("chart", part="sales"), r"\(chart\) draws a part of kind chart.*is a table"),
        (_block("heading", text=" "), r"\(heading\) parameter 'text' is empty"),
        (_block("heading", text=4), r"\(heading\) parameter 'text' takes text"),
        (_block("conversation", place="left"), r"parameter 'place' takes one of"),
        (_block("domains", colour="red"), r"\(domains\) has no parameter 'colour'"),
        ({"layout": [{"widget": "domains", "width": "quarter"}]}, "width"),
        ({"code": "<App/>"}, "code"),
    ],
)
def test_a_contract_that_does_not_hold_together_is_refused_saying_why(changed, reason):
    with pytest.raises(ValidationError, match=f"(?s){reason}"):
        AgentContract.model_validate(_contract(**changed))


@pytest.mark.parametrize(
    ("type_", "good", "bad"),
    [
        ("text", ["", "a"], [1, None]),
        ("number", [1, 0.5], [True, "1", float("nan"), float("inf")]),
        ("boolean", [True, False], [0, "true"]),
        ("date", ["2026-12-25"], ["20261225", "2026-02-30", 7]),
        ("choice", ["a"], ["c", ["a"]]),
        ("choices", [[], ["a", "b"]], ["a", ["c"], ["a", "a"], [["a"]]]),
        ("domains", [[], ["sales"]], [["finance"], "sales"]),
    ],
)
def test_a_value_is_held_to_its_type(type_, good, bad):
    for value in good:
        assert value_refusal(type_, value, ["a", "b"], ["sales"]) is None, value
    for value in bad:
        assert value_refusal(type_, value, ["a", "b"], ["sales"]) is not None, value


def test_a_date_written_without_quotes_in_yaml_is_kept_as_written():
    written = yaml.safe_load("{name: since, type: date, default: 2026-12-25, setter: person}")
    [setting] = AgentContract.model_validate({"settings": [written]}).settings
    assert setting.default == "2026-12-25"
    with pytest.raises(ValidationError, match="takes a date"):
        AgentContract.model_validate(
            {"settings": [{**written, "default": yaml.safe_load("2026-12-25 10:00:00")}]}
        )


async def test_a_refused_contract_saves_nothing_and_says_which_block(org):  # noqa: F811
    with pytest.raises(ApiError) as refused:
        await _save("sales_steward", contract=_contract(**_block("table", part="profit")))
    assert (refused.value.status_code, refused.value.code) == (422, "agents.invalid")
    assert "layout block 1 (table) names the part 'profit'" in refused.value.params["reason"]
    with pytest.raises(ApiError) as refused:
        await _save("sales_steward", contract={"settings": [{"name": "strict"}]})
    assert "contract.settings.0.setter" in refused.value.params["reason"]
    assert await _held(org) is None


# --- the widgets ----------------------------------------------------------------------------------


def test_the_widget_list_is_whole():
    names = [w.name for w in WIDGETS]
    assert len(set(names)) == len(names)
    assert set(get_args(PartKind)) <= set(names)  # a plain page draws a part by its kind's widget
    for widget in WIDGETS:
        for p in widget.parameters:
            typed = p.type not in ("setting", "part")
            assert p.required or (typed and value_refusal(p.type, p.default, p.options) is None)
            assert (p.type == "part") == (p.kind is not None)


def test_the_queries_widget_offers_the_languages_queries_are_written_in():
    assert set(QUERY_LANGUAGES) == set(get_args(NlTarget))


async def test_the_widget_list_is_published_to_a_person(org):  # noqa: F811
    listed = (await agents_admin.list_widgets(_request("seller")))["widgets"]
    assert [w["name"] for w in listed] == [w.name for w in WIDGETS]
    assert json.loads(json.dumps(listed)) == listed
    with pytest.raises(ApiError) as refused:
        await agents_admin.list_widgets(_request(PUBLIC_ROLE, public_visitor_id("acme")))
    assert refused.value.code == "auth.required"


# --- what is read ---------------------------------------------------------------------------------


async def test_one_that_declares_nothing_takes_a_question_and_answers_in_text(org):  # noqa: F811
    await _save("sales_steward")
    told = await agents_admin.get_contract(_request("seller"), "sales_desk")
    assert told["settings"] == []
    assert [(v["name"], v["type"], v["required"]) for v in told["ask"]] == [
        ("question", "text", True)
    ]
    assert told["answer"] == [{"name": "answer", "kind": "text"}]
    assert told["page"] == "plain"
    assert [b["widget"] for b in told["layout"]] == ["question_box", "text", "conversation"]
    # Its page may still be laid out, from the text it answers in.
    AgentContract.model_validate(_block("text", part="answer"))


def test_a_plain_page_is_drawn_from_the_contract_and_is_itself_a_layout():
    contract = AgentContract.model_validate(_contract(layout=[]))
    told = describe(contract, ["sales"], {})
    assert told["page"] == "plain"
    assert [(b["widget"], b["parameters"].get("setting")) for b in told["layout"][:3]] == [
        ("setting", "within"),
        ("setting", "strict"),
        ("setting", "languages"),
    ]
    assert [b["widget"] for b in told["layout"][3:]] == [
        "question_box",
        "table",
        "explanation",
        "conversation",
    ]
    AgentContract.model_validate(
        _contract(layout=[LayoutBlock(**b).model_dump() for b in told["layout"]])
    )


async def test_the_description_is_whole_and_narrowed_to_the_person(org):  # noqa: F811
    await _save("sales_steward", contract=CONTRACT)
    told = await agents_admin.get_contract(_request("seller"), "sales_desk")
    assert [v["name"] for v in told["ask"]] == ["question", "as_of", "region"]
    assert told["answer"] == CONTRACT["answer"]
    assert told["page"] == "own"
    assert told["layout"][1] == {
        "widget": "question_box",
        "width": "half",
        "parameters": {"placeholder": ""},
    }
    assert told["layout"][4]["parameters"] == {"part": "how", "expanded": True}
    # The agent names sales and finance; seller reaches sales alone.
    within = told["settings"][0]
    assert (within["options"], within["default"], within["value"]) == (["sales"],) * 3
    assert {s["name"]: s["value"] for s in told["settings"]} == {
        "within": ["sales"],
        "strict": True,
        "languages": ["sql"],
        "rows": 100,
    }


async def test_a_role_not_granted_it_reads_and_sets_nothing_of_it(org):  # noqa: F811
    await _save("sales_steward", contract=CONTRACT)
    body = agents_admin.SettingValuesBody(values={"strict": False})
    for request, code in (
        (_request("outsider"), "agents.not_found"),
        (_request(PUBLIC_ROLE, public_visitor_id("acme")), "auth.required"),
    ):
        for asked in (
            agents_admin.get_contract(request, "sales_desk"),
            agents_admin.save_setting_values(request, "sales_desk", body),
        ):
            with pytest.raises(ApiError) as refused:
                await asked
            assert refused.value.code == code


# --- a person's own values ------------------------------------------------------------------------


async def _set(user: str, **values: Any) -> dict[str, Any]:
    body = agents_admin.SettingValuesBody(values=values)
    told = await agents_admin.save_setting_values(_request("seller", user), "sales_desk", body)
    return {s["name"]: s["value"] for s in told["settings"]}


async def _values(user: str) -> dict[str, Any]:
    told = await agents_admin.get_contract(_request("seller", user), "sales_desk")
    return {s["name"]: s["value"] for s in told["settings"]}


async def test_a_persons_values_are_kept_for_them_alone(org):  # noqa: F811
    await _save("sales_steward", contract=CONTRACT)
    defaults = await _values("ann")
    assert await _set("ann", strict=False, languages=["graphql"]) == {
        **defaults,
        "strict": False,
        "languages": ["graphql"],
    }
    assert await _values("ann") == {**defaults, "strict": False, "languages": ["graphql"]}
    assert await _values("bob") == defaults
    # The values sent are all of them: one left out goes back to its default.
    await _set("ann", strict=False)
    assert await _values("ann") == {**defaults, "strict": False}
    held = await _held(org)
    assert held is not None and held["contract"] == _stored(CONTRACT)


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"rows": 5}, "is set by whoever defines the agent"),
        ({"tone": "dry"}, "is not a setting of this agent"),
        ({"strict": "no"}, "takes true or false"),
        ({"languages": ["cypher"]}, "takes a list of options"),
        ({"within": ["finance"]}, "takes a list of the agent's domains"),
    ],
)
async def test_a_value_they_may_not_set_is_refused_and_none_is_saved(
    org,  # noqa: F811
    values,
    reason,
):
    await _save("sales_steward", contract=CONTRACT)
    before = await _set("ann", strict=False)
    with pytest.raises(ApiError) as refused:
        await _set("ann", **{"strict": True, **values})
    assert (refused.value.status_code, refused.value.code) == (422, "agents.setting_refused")
    assert refused.value.params["setting"] == next(iter(values))
    assert reason in refused.value.params["reason"]
    assert await _values("ann") == before


async def test_a_kept_value_the_agent_no_longer_takes_is_not_in_force(org):  # noqa: F811
    await _save("sales_steward", contract=CONTRACT)
    await _set("ann", strict=False, languages=["graphql"])
    changed = _contract(layout=[])
    changed["settings"][1]["setter"] = "definer"
    changed["settings"][2]["options"] = ["sql"]
    await _save("sales_steward", contract=changed)
    values = await _values("ann")
    assert (values["strict"], values["languages"]) == (True, ["sql"])


async def test_a_kept_list_of_domains_is_what_of_it_they_are_still_offered(org):  # noqa: F811
    await _save("sales_steward", contract=CONTRACT)
    async with org.acquire() as conn:
        await agent_repo.keep_values(conn, "sales_desk", "ann", {"within": ["sales", "finance"]})
        await agent_repo.keep_values(conn, "sales_desk", "bob", {"within": ["finance"]})
    assert (await _values("ann"))["within"] == ["sales"]
    assert (await _values("bob"))["within"] == []


async def test_two_saves_of_one_person_at_once_both_succeed(org):  # noqa: F811
    await _save("sales_steward", contract=CONTRACT)

    async def _second() -> None:
        async with org.acquire() as conn, conn.transaction():
            await agent_repo.keep_values(conn, "sales_desk", "ann", {"strict": True})

    # A statement runs on its caller's thread, so the save that waits is on a thread of its own.
    with ThreadPoolExecutor(1) as pool:
        async with org.acquire() as conn, conn.transaction():
            await agent_repo.keep_values(conn, "sales_desk", "ann", {"strict": False})
            later = pool.submit(asyncio.run, _second())
            with pytest.raises(TimeoutError):
                later.result(0.5)  # it waits on the first, which has not committed
        later.result(30)
    assert (await _values("ann"))["strict"] is True


async def test_deleting_the_agent_takes_the_values_kept_for_it(org):  # noqa: F811
    await _save("sales_steward", contract=CONTRACT)
    await _set("ann", strict=False)
    await agents_admin.delete_definition(_request("sales_steward"), "sales_desk")
    async with org.acquire() as conn:
        assert (await conn.execute_core(select(agent_setting_values))).fetchall() == []


# --- where it travels -----------------------------------------------------------------------------


def _config() -> dict[str, Any]:
    raw = definition._config()
    raw["agents"][0]["contract"] = copy.deepcopy(CONTRACT)
    return raw


async def test_a_configuration_carries_it(control_plane, monkeypatch):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.store_config import store_model, with_store_model
    from tests.unit.test_column_rules_in_config import _store

    raw = _config()
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(raw), conn)
        held = await agent_repo.get(conn, "sales_desk")
        assert held is not None and held["contract"] == _stored(CONTRACT)
        model = await store_model(conn)
        [written] = model["agents"]
        assert Agent.model_validate(written).model_dump() == held
        await apply_config(parse_config_dict(with_store_model(raw, model)), conn)
        assert await agent_repo.get(conn, "sales_desk") == held


async def test_a_deploy_carries_it_and_leaves_each_persons_values(control_plane, monkeypatch):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from tests.unit.test_column_rules_in_config import _store

    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_config()), conn)
        tree = await project(conn, definition.SCHEMA)
        await agent_repo.keep_values(conn, "sales_desk", "ann", {"strict": False})
        # A person's values are not the model's.
        assert await project(conn, definition.SCHEMA) == tree
    target = control_plane.org()  # the same store: a deploy clears its agents and writes them again
    definition._serve_roles(monkeypatch)
    right = agents_admin.agent_change_right(_request("sales_steward"))
    for strict in (False, True):  # deployed, then deployed again with the agent changed
        tree["agents/sales_desk.yaml"]["contract"]["settings"][1]["default"] = strict
        await deploy_tree(
            target, "default", None, copy.deepcopy(tree), ref="test", agent_right=right
        )
        async with target.acquire() as conn:
            held = await agent_repo.get(conn, "sales_desk")
            assert held is not None
            assert held["contract"]["settings"][1]["default"] is strict
            assert held["contract"]["layout"] == _stored(CONTRACT)["layout"]
            assert await agent_repo.kept_values(conn, "sales_desk", "ann") == {"strict": False}


async def test_a_deploy_of_a_contract_that_does_not_hold_together_is_refused(
    control_plane, monkeypatch
):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.env_deploy import DeployError
    from tests.unit.test_column_rules_in_config import _store

    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_config()), conn)
        tree = await project(conn, definition.SCHEMA)
    tree["agents/sales_desk.yaml"]["contract"]["layout"][3]["parameters"]["part"] = "profit"
    definition._serve_roles(monkeypatch)
    right = agents_admin.agent_change_right(_request("sales_steward"))
    with pytest.raises(DeployError, match="names the part 'profit'"):
        await deploy_tree(control_plane.org(), "default", None, tree, ref="test", agent_right=right)


async def test_an_import_shows_it_before_it_is_saved(
    runtime,  # noqa: F811
    db,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    definition._acts_as(runtime, monkeypatch, "sales_steward")
    answer = await apply_tests._dry_run(yaml.dump(_config()), monkeypatch, tmp_path)
    [shown] = answer.dry_run.agents
    assert shown.model_dump()["contract"] == _stored(CONTRACT)
