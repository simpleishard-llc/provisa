# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1e9c47-0d2a-4f83-a5c6-2e7f8d1b9a05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An operator may have the approval service's answers remembered for a short time; it is off by
default (REQ-203, amended 2026-12-14).

A remembered answer is one the service gave to the very same question: who asks, the roles, the
tables, the columns, the operation and the session values. Its filter comes back with it. A
fallback (service down, slow, circuit open) is never remembered, and commands, writes and builds
are asked every time. The store is the hook's, so a hook made for a changed configuration starts
with none. The audit row says when an approval was a remembered one. The time is an operator
setting (auth.approval_hook.remember_s), set here by its environment variable."""

# Requirements: REQ-203, REQ-247

from __future__ import annotations

import asyncio
import collections
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.app import AppState
from provisa.api.app_loaders import _setup_approval_hook
from provisa.audit.context import audit_identity_scope, note_approval
from provisa.audit.pipeline import PendingAudit, write_audit, write_denial
from provisa.auth import approval_hook
from provisa.auth.approval_hook import (
    ApprovalRequest,
    ApprovalResponse,
    RememberedApprovals,
    create_hook,
    load_approval_hook_config,
    question_bytes,
    question_key,
)
from provisa.core import settings_registry
from tests.unit.test_approval_hook_connection import _on_own_loop, _Service
from tests.unit.test_audit_pipeline import _audited, _CapturingState, captured  # noqa: F401


REMEMBER_ENV = "PROVISA_APPROVAL_HOOK_REMEMBER_S"


@pytest.fixture(autouse=True)
def _remembering_off(monkeypatch):
    """Off, as shipped, until a test sets the time; whatever a test sets is undone after it."""
    monkeypatch.setenv(REMEMBER_ENV, "0")


def _remember(seconds: int) -> None:
    """Set the operator's remembering time (undone by :func:`_remembering_off`)."""
    os.environ[REMEMBER_ENV] = str(seconds)


@pytest.fixture(params=[False, True], ids=["webhook", "unix"])
def service(request):
    served = _Service(request.param)
    yield served
    served.remove()


def _hook(service: _Service, remember_s: int | None = None, **settings: Any) -> Any:
    if remember_s is not None:
        _remember(remember_s)
    config = load_approval_hook_config({**service.where, "timeout_ms": 5000, **settings})
    assert config is not None
    return create_hook(config)


def _question(**changed: Any) -> ApprovalRequest:
    asked: dict[str, Any] = {
        "user": "ann",
        "roles": ["analyst"],
        "tables": ["1"],
        "columns": ["id"],
        "operation": "query",
        "session_vars": {"region": "us"},
    }
    asked.update(changed)
    return ApprovalRequest(**asked)


def _ask(hook: Any, request: ApprovalRequest | None = None) -> ApprovalResponse:
    """One request's question, on a loop and a thread of its own."""
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(_on_own_loop, hook, request or _question()).result()


# --- off by default ---------------------------------------------------------------------------


def test_remembering_is_off_by_default(service):
    hook = _hook(service)
    assert hook.remembered is None
    assert settings_registry.setting("auth.approval_hook.remember_s").default == 0
    for _ in range(3):
        assert _ask(hook).approved
    assert len(service.asked) == 3


def test_remember_s_is_whole_seconds_from_off_to_a_minute():
    s = settings_registry.setting("auth.approval_hook.remember_s")
    assert settings_registry.parse(s, 5, "config") == 5
    assert settings_registry.parse(s, 0, "config") == 0
    assert settings_registry.parse(s, 60, "config") == 60
    for refused in (-1, 61, True, 0.5, 2.5, "five"):
        with pytest.raises(settings_registry.SettingInvalid, match="remember_s"):
            settings_registry.parse(s, refused, "config")


# --- on: the same question is answered from what is remembered --------------------------------


def test_the_same_question_is_not_asked_again_while_remembered(service):
    hook = _hook(service, remember_s=5)
    first, second = _ask(hook), _ask(hook)
    assert service.asked == ["ann"]
    assert (first.approved, first.remembered) == (True, False)
    assert (second.approved, second.remembered) == (True, True)


@pytest.mark.parametrize(
    "changed",
    [
        {"user": "bob"},
        {"roles": ["admin"]},
        {"tables": ["1", "2"]},
        {"columns": ["id", "region"]},
        {"session_vars": {"region": "eu"}},
    ],
    ids=["user", "roles", "tables", "columns", "session_values"],
)
def test_a_question_that_differs_in_anything_the_service_is_sent_is_asked(service, changed):
    hook = _hook(service, remember_s=5)
    _ask(hook)
    assert not _ask(hook, _question(**changed)).remembered
    assert len(service.asked) == 2


def test_the_key_is_the_digest_of_the_question_as_the_service_is_sent_it():
    """Plain bytes a compiled adapter can make from the same question: canonical JSON, SHA-256."""
    import hashlib
    import json

    request = _question()
    sent = json.loads(question_bytes(request))
    assert sent == approval_hook._request_to_dict(request)
    assert (
        question_bytes(request)
        == json.dumps(sent, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    )
    assert question_key(request) == hashlib.sha256(question_bytes(request)).digest()


def test_a_filter_is_remembered_with_its_approval_and_comes_back_with_it(service):
    service.answer = lambda user, nth: {"approved": True, "additional_filter": "region = 'us'"}
    hook = _hook(service, remember_s=5)
    _ask(hook)
    again = _ask(hook)
    assert (again.remembered, again.approved, again.additional_filter) == (
        True,
        True,
        "region = 'us'",
    )
    assert len(service.asked) == 1


def test_a_refusal_is_remembered_for_the_same_time(service):
    service.answer = lambda user, nth: {"approved": False, "reason": "not today"}
    hook = _hook(service, remember_s=5)
    _ask(hook)
    again = _ask(hook)
    assert (again.approved, again.reason, again.remembered) == (False, "not today", True)
    assert len(service.asked) == 1


def test_an_answer_is_asked_for_again_once_its_time_is_past(service, monkeypatch):
    clock = [10**12]
    monkeypatch.setattr(approval_hook.time, "monotonic_ns", lambda: clock[0])
    hook = _hook(service, remember_s=2)
    _ask(hook)
    clock[0] += 1_999_999_999
    assert _ask(hook).remembered
    clock[0] += 1
    assert not _ask(hook).remembered
    assert len(service.asked) == 2


@pytest.mark.parametrize(
    "asked",
    [
        {"operation": "mutation"},
        {"operation": "build"},
        {"operation": "command", "tables": [], "columns": [], "command": "pay", "arguments": {}},
    ],
    ids=["mutation", "build", "command"],
)
def test_commands_writes_and_builds_are_asked_every_time(service, asked):
    hook = _hook(service, remember_s=5)
    for _ in range(3):
        assert not _ask(hook, _question(**asked)).remembered
    assert len(service.asked) == 3
    assert len(hook.remembered) == 0


# --- a fallback is never remembered ------------------------------------------------------------


@pytest.mark.parametrize("fallback", ["allow", "deny"])
def test_a_service_that_is_down_is_never_remembered(service, fallback):
    hook = _hook(service, remember_s=5, fallback=fallback)
    service.stop()
    down = _ask(hook)
    assert down.fallback and down.reason.startswith(f"fallback {fallback}")
    assert len(hook.remembered) == 0
    assert _ask(hook).fallback  # asked again, and still down


@pytest.mark.parametrize("fallback", ["allow", "deny"])
def test_a_slow_service_is_never_remembered(service, fallback):
    release = threading.Event()

    def slow(user: str, nth: int) -> dict:
        release.wait(5)
        return {"approved": False, "reason": "too late"}

    service.answer = slow
    hook = _hook(service, remember_s=5, fallback=fallback, timeout_ms=200)
    try:
        late = _ask(hook)
    finally:
        release.set()
    assert late.fallback and late.approved is (fallback == "allow")
    assert len(hook.remembered) == 0


def test_an_open_circuit_is_never_remembered(service):
    hook = _hook(service, remember_s=5, circuit_breaker_threshold=1)
    service.stop()
    _ask(hook)
    opened = _ask(hook)
    assert opened.fallback and "circuit breaker open" in opened.reason
    assert len(hook.remembered) == 0


def test_the_store_holds_no_fallback():
    with pytest.raises(AssertionError, match="fallback"):
        RememberedApprovals(5).put(b"k", ApprovalResponse(True, "fallback allow", fallback=True))


def test_the_store_keeps_at_most_its_bound_newest_last(monkeypatch):
    monkeypatch.setattr(RememberedApprovals, "MAX_ENTRIES", 3)
    store = RememberedApprovals(5)
    for key in (b"a", b"b", b"c", b"d"):
        store.put(key, ApprovalResponse(True, key.decode()))
    assert len(store) == 3
    assert store.get(b"a") is None
    assert store.get(b"d") == ApprovalResponse(True, "d")


class _NotScanned(collections.OrderedDict):
    """A store's entries that refuse to be read through: a put reads only the front."""

    def _scanned(self, *_args):
        raise AssertionError("a put read the whole store")

    __iter__ = keys = values = items = _scanned  # type: ignore[assignment]


def _unscanned(store: RememberedApprovals) -> None:
    held = _NotScanned()
    for key, entry in dict.items(store._entries):
        collections.OrderedDict.__setitem__(held, key, entry)
    store._entries = held


def test_a_put_into_a_full_store_never_reads_the_whole_store(monkeypatch):
    """The time is the same for every entry, so the order they were put in is the order they
    expire in: a put drops from the front only, in constant time, under the lock."""
    monkeypatch.setattr(RememberedApprovals, "MAX_ENTRIES", 3)
    store = RememberedApprovals(5)
    _unscanned(store)
    for key in (b"a", b"b", b"c", b"d", b"e"):
        store.put(key, ApprovalResponse(True, key.decode()))
    assert len(store) == 3
    assert [store.get(k) is None for k in (b"a", b"b", b"c", b"d", b"e")] == [
        True,
        True,
        False,
        False,
        False,
    ]


def test_a_put_drops_the_expired_answers_from_the_front(monkeypatch):
    clock = [10**12]
    monkeypatch.setattr(approval_hook.time, "monotonic_ns", lambda: clock[0])
    store = RememberedApprovals(2)
    _unscanned(store)
    store.put(b"a", ApprovalResponse(True, "a"))
    store.put(b"b", ApprovalResponse(True, "b"))
    clock[0] += 1_000_000_000
    store.put(b"c", ApprovalResponse(True, "c"))
    assert len(store) == 3
    clock[0] += 1_000_000_000  # a and b are past their time; c is not
    store.put(b"d", ApprovalResponse(True, "d"))
    assert len(store) == 2
    assert store.get(b"c") == ApprovalResponse(True, "c")


# --- the hook's configuration and flags change while requests run ------------------------------


def test_a_changed_configuration_drops_what_was_remembered(service):
    """Unchanged, the hook (and what it remembers) is kept; changed, the new hook remembers
    nothing of the old, while a request already under way gets its own service's answer."""
    st: Any = AppState()
    asked, release = threading.Event(), threading.Event()
    service.answer = lambda user, nth: {"approved": True, "reason": "first"}

    def configure(hooked: dict[str, bool], **settings: Any) -> Any:
        block = {**service.where, "timeout_ms": 5000, **settings}
        st.config = SimpleNamespace(auth=SimpleNamespace(approval_hook=block))
        _setup_approval_hook(st, hooked, {})
        return st.approval_hook

    _remember(5)
    first = configure({"1": True})
    _ask(first)
    assert configure({"1": True, "2": True}) is first  # flags changed: kept
    assert _ask(first).remembered

    def answer(user: str, nth: int) -> dict:
        if user == "slow":
            asked.set()
            release.wait(5)
        return {"approved": False, "reason": "second"}

    service.answer = answer
    try:
        with ThreadPoolExecutor(1) as running:
            under_way = running.submit(_ask, first, _question(user="slow"))
            assert asked.wait(5)
            second = configure({"1": True}, timeout_ms=4000)
            assert second is not first
            fresh = _ask(second)
            assert (fresh.remembered, fresh.reason) == (False, "second")
            release.set()
            assert under_way.result().reason == "second"
        _remember(0)
        off = configure({"1": True})
        assert off.remembered is None
        assert not _ask(off).remembered
    finally:
        release.set()


def test_requests_at_once_each_get_the_answer_to_their_own_question(service):
    service.answer = lambda user, nth: {"approved": user != "eve", "reason": user}
    hook = _hook(service, remember_s=5)
    users = ["ann", "bob", "eve"] * 20
    with ThreadPoolExecutor(12) as pool:
        answers = list(pool.map(lambda u: _ask(hook, _question(user=u)), users))
    for user, answer in zip(users, answers, strict=True):
        assert (answer.reason, answer.approved) == (user, user != "eve")
    assert sorted(set(service.asked)) == ["ann", "bob", "eve"]


# --- the audit row says when an approval was remembered ----------------------------------------


@pytest.mark.parametrize("remembered", [True, False])
def test_the_audit_row_says_an_approval_was_remembered(captured, remembered):  # noqa: F811
    pending = PendingAudit(
        "alice",
        "pgwire",
        "analyst",
        "SELECT 1",
        [7],
        0.0,
        1,
        {},
        language="sql",
        approval_remembered=remembered,
    )
    with audit_identity_scope("alice", "pgwire"):
        _audited(write_audit(pending, 200, _CapturingState()))
    (row,) = captured
    assert ("approval" in row["enforced"]) is remembered
    if remembered:
        assert row["enforced"]["approval"] == "remembered"


def test_a_graphql_request_row_says_its_approval_was_remembered(captured):  # noqa: F811
    pending = PendingAudit(
        "alice",
        "graphql",
        "analyst",
        "{ a }",
        [7],
        0.0,
        1,
        {},
        language="graphql",
        approval_remembered=True,
    )
    with audit_identity_scope("alice", "graphql"):
        _audited(write_audit(pending, 200, _CapturingState()))
    assert captured[0]["enforced"] == {"approval": "remembered"}


def test_a_refusal_row_says_it_was_remembered(captured):  # noqa: F811
    with audit_identity_scope("alice", "pgwire"):
        _audited(
            write_denial(
                "SELECT 1", "analyst", None, None, _CapturingState(), approval_remembered=True
            )
        )
    (row,) = captured
    assert row["enforced"] == {"approval": "remembered"}


def test_a_request_audit_notes_a_remembered_approval_of_any_of_its_fields():
    from provisa.audit.context import bind_request_audit

    async def run() -> bool:
        outcome = bind_request_audit()

        async def field(remembered: bool) -> None:
            note_approval(remembered)

        await asyncio.gather(field(False), field(True))
        return outcome.approval_remembered

    assert asyncio.run(run()) is True
