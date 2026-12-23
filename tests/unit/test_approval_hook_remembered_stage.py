# Copyright (c) 2026 Kenneth Stott
# Canary: 9d2c4a71-5e0b-4c38-8f16-b7a3e0d52c98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The approval stage of every statement with remembered approvals on (REQ-203): a statement
approved, filtered or refused by a remembered answer is treated as one asked, its filter applied
each time, and the statement's audit row is told the approval was a remembered one."""

# Requirements: REQ-203

from __future__ import annotations

import pytest

from provisa.auth import approval_hook
from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalRequest, ApprovalResponse
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_every_path import _PATHS, _no_response_cache, asked_of  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401


@pytest.fixture(autouse=True)
def _remembering_for_5_seconds(monkeypatch):
    """The operator's remembering time (auth.approval_hook.remember_s), set by its variable."""
    monkeypatch.setenv("PROVISA_APPROVAL_HOOK_REMEMBER_S", "5")


class _Remembering(approval_hook._ServiceHook):
    """A service hook whose service answers ``answer``, remembering for 5 seconds."""

    def __init__(self, answer: ApprovalResponse) -> None:
        super().__init__(ApprovalHookConfig())
        self.asked: list[ApprovalRequest] = []
        self.answer = answer

    async def _ask_service(self, request: ApprovalRequest) -> ApprovalResponse:
        self.asked.append(request)
        return self.answer


_every_path = pytest.mark.parametrize("path", list(_PATHS))


@pytest.mark.asyncio
@_every_path
async def test_a_remembered_approval_is_not_asked_again_and_is_noted(pipeline, asked_of, path):  # noqa: F811
    hook = asked_of(_Remembering(ApprovalResponse(True, "yes")))
    run = _PATHS[path]
    first = await run(pipeline)
    assert first.approval_remembered is False
    second = await run(pipeline)
    assert second.sql == first.sql
    assert second.approval_remembered is True
    assert len(hook.asked) == 1


@pytest.mark.asyncio
@_every_path
async def test_a_remembered_filter_is_applied_each_time(pipeline, asked_of, path):  # noqa: F811
    hook = asked_of(_Remembering(ApprovalResponse(True, "yes", "region = 'us-east'")))
    run = _PATHS[path]
    assert "us-east" in (await run(pipeline)).sql
    assert "us-east" in (await run(pipeline)).sql
    assert len(hook.asked) == 1


@pytest.mark.asyncio
@_every_path
async def test_a_remembered_refusal_is_recorded_as_remembered(
    pipeline,  # noqa: F811
    asked_of,  # noqa: F811
    path,
    monkeypatch,
):
    noted: list[bool] = []

    async def _denial(sql, role_id, *_args, approval_remembered=False, **_named):
        noted.append(approval_remembered)

    monkeypatch.setattr("provisa.audit.pipeline.write_denial", _denial)
    hook = asked_of(_Remembering(ApprovalResponse(False, "no")))
    for _ in range(2):
        with pytest.raises(pipeline.mod.ApprovalDenied, match="no"):
            await _PATHS[path](pipeline)
    assert noted == [False, True]
    assert len(hook.asked) == 1


@pytest.mark.asyncio
async def test_a_statement_after_a_remembered_one_is_not_noted_as_one(pipeline, asked_of):  # noqa: F811
    """A connection's next statement, which no hook covers, says nothing of the last one's."""
    asked_of(_Remembering(ApprovalResponse(True, "yes")))
    run = _PATHS["raw"]
    await run(pipeline)
    assert (await run(pipeline)).approval_remembered is True
    asked_of(None)
    assert (await run(pipeline)).approval_remembered is False
