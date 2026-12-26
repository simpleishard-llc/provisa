# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e7b1c-92f4-4a36-8c1f-e6b7a3d2094e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A preview says when applying it needs the right to define an agent (REQ-2465).

The apply of a load that creates, changes, moves or removes an agent asks for ``agent_rw``. Each
preview of one -- a dry run of a deploy, an undo, a redo or a merge, and the merge preview -- plans
against the real store here, names the agent, and refuses nothing.
"""

# Requirements: REQ-2465, REQ-1496, REQ-1504, REQ-1527

from __future__ import annotations

import copy
from typing import Any

import pytest

from provisa.api.admin import environments_router as er
from provisa.api.errors import ApiError
from provisa.core import env_approvals, env_files, env_repo
from provisa.core.env_project import project
from tests.unit.test_agents_definition import _config, _load_model, _request, _serve_roles
from tests.unit.test_library_tags_stay_with_their_environment import envs  # noqa: F401

ORG = "default"
LOADS = ["deploy", "undo", "redo"]
MERGES = ["merge", "merge-preview"]


def _answers(value: Any) -> Any:
    async def _answer(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return _answer


def _desk(**changed: Any) -> list[dict[str, Any]]:
    [desk] = _config()["agents"]
    return [{**desk, **changed}]


#: What prod holds, what is brought to it, and the domains the change is in.
CHANGES: dict[str, tuple[list, list, str]] = {
    "created": ([], _desk(), "sales"),
    "changed": (_desk(), _desk(instructions="Answer in dollars."), "sales"),
    "moved": (_desk(), _desk(domain_id="finance", other_domains=[]), "finance, sales"),
    "removed": (_desk(), [], "sales"),
}


class _Preview:
    """prod, dev, and every way of bringing dev's model to prod."""

    def __init__(self, prod: Any, dev: Any, monkeypatch: Any) -> None:
        self.prod, self.dev, self.monkeypatch = prod, dev, monkeypatch

    async def hold(self, held: list, brought: list) -> None:
        await _load_model(self.prod, self.monkeypatch, agents=held)
        tree = await _load_model(self.dev, self.monkeypatch, agents=brought)
        self.monkeypatch.setattr(env_files, "load", lambda _files: copy.deepcopy(tree))

    def protect(self) -> None:
        self.monkeypatch.setattr(env_approvals, "is_protected", _answers(True))

    async def model(self) -> dict[str, dict[str, Any]]:
        async with self.prod.acquire() as conn:
            return await project(conn, self.prod.search_path)

    async def through(
        self, door: str, role_id: str, *, dry_run: bool = True, only: list[str] | None = None
    ) -> dict:
        request: Any = _request(role_id)
        if door == "deploy":
            body = er.DeployBody(ref="dev", dry_run=dry_run)
            return await er.deploy_into_environment(request, ORG, "prod", body)
        if door == "undo":
            return await er.undo_environment(request, ORG, "prod", dry_run=dry_run)
        if door == "redo":
            return await er.redo_environment(request, ORG, "prod", dry_run=dry_run)
        if door == "merge-preview" and dry_run:
            return await er.preview_merge(
                request, ORG, "prod", from_env="dev", removals=True, select=only
            )
        merge = er.MergeBody(
            from_env="dev", removals=True, message="done", dry_run=dry_run, selection=only
        )
        return await er.merge_into_environment(request, ORG, "prod", merge)


@pytest.fixture
def preview(envs, monkeypatch) -> _Preview:  # noqa: F811
    _serve_roles(monkeypatch)
    row = {"deployed_sha": "b" * 40, "redo_sha": "c" * 40, "origin_sha": None}
    for name, value in (
        ("_guard_within", "u1"),
        ("get_env", None),
        ("_confined", None),
        ("_known", row),
        ("_member_count", 2),
    ):
        monkeypatch.setattr(er, name, _answers(value))
    monkeypatch.setattr(er, "_admin_pool", lambda: "platform")
    monkeypatch.setattr(env_approvals, "is_protected", _answers(False))
    prod, dev = envs
    monkeypatch.setattr("provisa.api.admin.orgs_router._org_model_db", _answers(prod))
    for name, value in (
        ("resolve_sha", "a" * 40),
        ("files_at", {}),
        ("parent_of", "a" * 40),
        ("step_toward", "c" * 40),
    ):
        monkeypatch.setattr(env_repo, name, lambda *_a, _value=value: _value)
    return _Preview(prod, dev, monkeypatch)


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("door", [*LOADS, *MERGES])
async def test_it_says_what_the_apply_would_refuse_and_refuses_nothing(preview, door, change):
    held, brought, domains = CHANGES[change]
    await preview.hold(held, brought)
    before = await preview.model()

    answer = await preview.through(door, "finance_steward")

    assert answer["applied"] is False and answer["requires_approval"] is False
    [note] = answer["agent_rights_needed"]
    with pytest.raises(ApiError) as refused:
        await preview.through(door, "finance_steward", dry_run=False)
    assert refused.value.code == "agents.change_not_permitted"
    assert note == {
        "needed_by": "caller",
        "message": refused.value.detail,
        "params": refused.value.params,
    }
    assert "'sales_desk'" in note["message"] and "'agent_rw'" in note["message"]
    assert note["params"] == {"name": "sales_desk", "right": "agent_rw", "domains": domains}
    assert await preview.model() == before


@pytest.mark.parametrize("door", [*LOADS, *MERGES])
async def test_it_says_nothing_to_one_who_holds_the_right(preview, door):
    await preview.hold(*CHANGES["changed"][:2])
    assert (await preview.through(door, "sales_steward"))["agent_rights_needed"] == []


@pytest.mark.parametrize("door", [*LOADS, *MERGES])
async def test_it_says_nothing_of_an_agent_it_leaves_as_it_is(preview, door):
    await preview.hold(_desk(), _desk())
    assert (await preview.through(door, "table_editor"))["agent_rights_needed"] == []


@pytest.mark.parametrize("door", MERGES)
async def test_a_merge_scoped_around_the_agent_says_nothing_of_it(preview, door):
    await preview.hold(*CHANGES["changed"][:2])
    [domain] = [p for p in await preview.model() if p.endswith("sales/domain.yaml")]
    scoped = await preview.through(door, "table_editor", only=[domain])
    assert scoped["agent_rights_needed"] == []
    whole = await preview.through(door, "table_editor", only=["agents/sales_desk.yaml"])
    assert [n["params"]["name"] for n in whole["agent_rights_needed"]] == ["sales_desk"]


@pytest.mark.parametrize("role_id", ["sales_steward", "table_editor"])
@pytest.mark.parametrize("door", [*LOADS, *MERGES])
async def test_where_another_person_approves_it_says_the_approver_needs_it(preview, door, role_id):
    """The approver is the one asked (REQ-1504), whatever the person previewing holds."""
    await preview.hold(*CHANGES["moved"][:2])
    preview.protect()

    answer = await preview.through(door, role_id)

    assert answer["requires_approval"] is True and answer["applied"] is False
    assert answer["agent_rights_needed"] == [
        {
            "needed_by": "approver",
            "message": "This would change the agent 'sales_desk': "
            "the person who approves it needs 'agent_rw' in finance, sales",
            "params": {"name": "sales_desk", "right": "agent_rw", "domains": "finance, sales"},
        }
    ]
