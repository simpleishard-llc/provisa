# Copyright (c) 2026 Kenneth Stott
# Canary: e405642e-b363-4cb6-8a44-d1e6682aa203
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Independent review of remembered approvals (REQ-203, amended 2026-12-14): the defects found.

Flight SQL, pgwire's socketserver worker and airport plan a statement on one run of their
connection loop and write its audit row on another (``run_on_connection_loop``: each run is a task
of its own, in a copy of the thread's context). The row must still say the approval was a
remembered one."""

# Requirements: REQ-203

from __future__ import annotations

import asyncio

import pytest

from provisa.auth import approval_hook
from provisa.auth.approval_hook import (
    ApprovalHookConfig,
    ApprovalRequest,
    ApprovalResponse,
)
from provisa.core import settings_registry
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_audit_pipeline import _CapturingState
from tests.unit.test_approval_hook_every_path import _no_response_cache, _prepared, asked_of  # noqa: F401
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


def _on_its_own_run(coro):
    """``coro`` as ``run_on_connection_loop`` runs it: a task of its own, in a copy of the
    thread's context, so nothing it sets in a ContextVar is seen by the next run."""
    return asyncio.run(coro)


def test_a_row_written_on_another_run_of_the_loop_says_the_approval_was_remembered(
    pipeline,  # noqa: F811
    asked_of,  # noqa: F811
):
    """Flight SQL's engine route: planned in one run, audited (``defer_to_drain``) in the next."""
    hook = asked_of(_Remembering(ApprovalResponse(True, "yes")))
    _on_its_own_run(_prepared(pipeline))  # asked of the service
    plan = _on_its_own_run(_prepared(pipeline))  # answered from what is remembered
    assert len(hook.asked) == 1
    assert plan.audit is not None

    _on_its_own_run(pipeline.mod.finalize_audit(plan, 200, _CapturingState(), defer_to_drain=True))
    record = plan.audit_deferred
    assert record is not None
    enforced = record.enforced() if callable(record.enforced) else record.enforced
    assert enforced.get("approval") == "remembered"


def test_a_row_written_on_the_run_that_planned_says_the_approval_was_remembered(
    pipeline,  # noqa: F811
    asked_of,  # noqa: F811
):
    """The same statement planned and audited on one run (``_execute_plan``'s terminals): the
    row says so. With the test above, it shows what the other run loses is the context."""
    hook = asked_of(_Remembering(ApprovalResponse(True, "yes")))
    _on_its_own_run(_prepared(pipeline))

    async def plan_and_audit():
        plan = await _prepared(pipeline)
        await pipeline.mod.finalize_audit(plan, 200, _CapturingState(), defer_to_drain=True)
        return plan

    plan = _on_its_own_run(plan_and_audit())
    assert len(hook.asked) == 1
    record = plan.audit_deferred
    enforced = record.enforced() if callable(record.enforced) else record.enforced
    assert enforced.get("approval") == "remembered"


@pytest.mark.parametrize("seconds", [0.5, 0.001])
@pytest.mark.parametrize("source", ["stored", "env", "config"])
def test_remember_s_below_a_second_is_refused_as_the_page_and_the_docs_say(seconds, source):
    """docs/security.md: "it can be set from 1 to 60"; the page's input takes 1 at least. The
    setting is whole seconds, so a fraction of a second, stored, in the environment or in the
    file, is refused by name rather than remembering the page cannot show."""
    s = settings_registry.setting("auth.approval_hook.remember_s")
    with pytest.raises(settings_registry.SettingInvalid, match="remember_s"):
        settings_registry.parse(s, seconds, source)
