# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0f5c1b-2a7e-4f0e-9d0c-8f6f4b1c2e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The webhook and unix socket approval hooks keep their connections between calls (REQ-203,
REQ-2404), and no approval is lost or assumed for it.

Each test asks a real HTTP service on this machine, and each call runs on an event loop of its
own, as a request's does (REQ-1882)."""

# Requirements: REQ-203, REQ-204, REQ-246, REQ-2404

from __future__ import annotations

import json
import os
import shutil
import socket
import socketserver
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.app import AppState
from provisa.api.app_loaders import _setup_approval_hook
from provisa.auth import approval_hook
from provisa.auth.approval_hook import ApprovalRequest, ApprovalResponse, create_hook
from provisa.core import request_deadline
from provisa.core.connection_loop import connection_loop, run_on_connection_loop


class _Service:
    """An approval service. ``answer(user, nth)`` is what it says to the ``nth`` question of one
    connection: the body to answer, or None to end the connection without answering."""

    def __init__(self, unix: bool, address: Any = None) -> None:
        self.answer: Callable[[str, int], dict | None] = lambda user, nth: {"approved": True}
        self.closes_after_answering = False
        self.connections = 0
        self.asked: list[str] = []
        self.cookies: list[str | None] = []
        self._open: list[socket.socket] = []
        self._dir = tempfile.mkdtemp(prefix="hook") if unix and address is None else None
        service = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self) -> None:
                super().setup()
                self.nth = 0
                service.connections += 1
                service._open.append(self.connection)

            def address_string(self) -> str:
                return "client"

            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.nth += 1
                service.asked.append(asked["user"])
                service.cookies.append(self.headers["Cookie"])
                said = service.answer(asked["user"], self.nth)
                if said is None:
                    self.close_connection = True
                    return
                body = json.dumps(said).encode()
                self.send_response(200)
                self.send_header("Set-Cookie", f"asked-by={asked['user']}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = service.closes_after_answering

            def log_message(self, format, *args) -> None:  # noqa: A002 -- the base method's name
                pass

        kind = socketserver.ThreadingUnixStreamServer if unix else socketserver.ThreadingTCPServer

        class _Server(kind):  # type: ignore[misc, valid-type]
            daemon_threads = True
            allow_reuse_address = True
            request_queue_size = 64

            def handle_error(self, request, client_address) -> None:
                pass  # a caller that stopped waiting

        if address is None:
            address = os.path.join(str(self._dir), "s") if unix else ("127.0.0.1", 0)
        self._server = _Server(address, _Handler)
        self.address = self._server.server_address
        self.where = (
            {"type": "unix_socket", "socket_path": self.address}
            if unix
            else {"type": "webhook", "url": f"http://127.0.0.1:{self.address[1]}/evaluate"}
        )
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        for conn in self._open:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already ended

    def remove(self) -> None:
        self.stop()
        if self._dir is not None:
            shutil.rmtree(self._dir)


@pytest.fixture(params=[False, True], ids=["webhook", "unix"])
def unix(request) -> bool:
    return request.param


@pytest.fixture
def service(unix):
    served = _Service(unix)
    yield served
    served.remove()


def _hook(service: _Service, **settings) -> Any:
    block = {**service.where, "timeout_ms": 5000, **settings}
    config = approval_hook.load_approval_hook_config(block)
    assert config is not None
    return create_hook(config)


def _ask(hook: Any, user: str = "ann") -> ApprovalResponse:
    """One request's question, on a loop and a thread of its own."""
    request = ApprovalRequest(user, ["analyst"], ["1"], ["id"], "query")
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(_on_own_loop, hook, request).result()


def _on_own_loop(hook: Any, request: ApprovalRequest) -> ApprovalResponse:
    with connection_loop():
        return run_on_connection_loop(hook.evaluate(request))


def _failures(hook: Any) -> int:
    return hook._breaker._consecutive_failures


def test_requests_one_after_another_use_one_connection(service):
    hook = _hook(service)
    assert all(_ask(hook).approved for _ in range(10))
    assert (service.connections, len(service.asked)) == (1, 10)


def test_requests_at_once_each_get_their_own_answer(service):
    """Denied, filtered and approved side by side, on no more connections than requests at once."""

    def answer(user: str, nth: int) -> dict:
        n = int(user)
        time.sleep(0.002 * (n % 3))
        return {"approved": n % 3 != 0, "reason": user, "additional_filter": f"id = {n}"}

    service.answer = answer
    hook = _hook(service)
    with ThreadPoolExecutor(8) as requests:
        answers = list(requests.map(lambda n: _ask(hook, str(n)), range(120)))
    for n, said in enumerate(answers):
        assert said == ApprovalResponse(n % 3 != 0, str(n), f"id = {n}")
    assert sorted(map(int, service.asked)) == list(range(120))
    assert service.connections <= 8


def test_a_connection_the_service_closed_while_idle_is_opened_again(service):
    service.closes_after_answering = True
    hook = _hook(service, fallback="deny")
    for _ in range(5):
        assert _ask(hook) == ApprovalResponse(True)
        time.sleep(0.02)
    assert len(service.asked) == 5
    assert _failures(hook) == 0


@pytest.mark.parametrize("approved", [True, False])
def test_a_question_a_closing_connection_lost_is_asked_again(service, approved):
    """The service ends each connection at its second question. The answer is the service's, never
    the fallback's, whichever the two say."""
    service.answer = lambda user, nth: (
        {"approved": approved, "reason": "said"} if nth == 1 else None
    )
    hook = _hook(service, fallback="deny" if approved else "allow")
    for _ in range(4):
        assert _ask(hook) == ApprovalResponse(approved, "said")
    assert _failures(hook) == 0


@pytest.mark.parametrize("fallback", ["allow", "deny"])
def test_a_service_that_never_answers_is_asked_once_more_at_most(service, fallback):
    """Every connection ends unanswered: the fallback decides, and each request is one failure."""
    hook = _hook(service, fallback=fallback)
    assert _ask(hook).approved
    service.answer = lambda user, nth: None
    for failed in (1, 2):
        said = _ask(hook)
        assert (said.approved, said.reason[:8]) == (fallback == "allow", "fallback")
        assert _failures(hook) == failed
    # The first had a kept connection to lose, and the second had none.
    assert len(service.asked) == 1 + 2 + 1


def test_a_late_answer_is_nobody_elses(service):
    """Ann's approval comes after her request stopped waiting. Bob's answer is his own."""

    def answer(user: str, nth: int) -> dict:
        if user == "ann":
            time.sleep(0.4)
        return {"approved": user != "bob", "reason": user}

    service.answer = answer
    hook = _hook(service, timeout_ms=200, fallback="deny")
    assert _ask(hook, "cy").reason == "cy"
    assert _ask(hook, "ann").reason.startswith("fallback deny")
    assert _ask(hook, "bob") == ApprovalResponse(False, "bob")
    time.sleep(0.4)
    assert _ask(hook, "bob") == ApprovalResponse(False, "bob")
    assert service.asked == ["cy", "ann", "bob", "bob"]


def test_a_service_that_went_down_and_came_back_is_asked_again(service, unix):
    hook = _hook(service, fallback="deny")
    assert _ask(hook).approved
    service.stop()
    if unix:
        os.unlink(service.address)
    assert _ask(hook).reason.startswith("fallback deny")
    back = _Service(unix, service.address)
    try:
        back.answer = lambda user, nth: {"approved": False, "reason": "back"}
        assert _ask(hook) == ApprovalResponse(False, "back")
        assert _failures(hook) == 0
    finally:
        back.remove()


def test_no_cookie_goes_from_one_users_call_to_the_next(service):
    hook = _hook(service)
    _ask(hook, "ann")
    _ask(hook, "bob")
    assert service.connections == 1
    assert service.cookies == [None, None]


def test_a_request_out_of_time_ends_and_assumes_nothing(service):
    """Its own deadline, shorter than the hook's timeout, is not a failure of the service."""
    release = threading.Event()
    service.answer = lambda user, nth: {"approved": release.wait(5)}
    hook = _hook(service, fallback="allow")
    request = ApprovalRequest("ann", ["analyst"], ["1"], ["id"], "query")
    began = time.monotonic()
    with connection_loop(), pytest.raises(TimeoutError):
        with request_deadline.within(0.2):
            run_on_connection_loop(hook.evaluate(request))
    assert time.monotonic() - began < 2
    release.set()
    assert _failures(hook) == 0
    assert _ask(hook, "bob") == ApprovalResponse(True)


def test_idle_connections_are_few_and_not_kept_for_long(service, monkeypatch):
    monkeypatch.setattr(approval_hook, "_MAX_IDLE", 3)
    together = threading.Barrier(6)

    def answer(user: str, nth: int) -> dict:
        if user == "burst":
            together.wait(5)
        return {"approved": True}

    service.answer = answer
    hook = _hook(service)
    with ThreadPoolExecutor(6) as requests:
        assert all(a.approved for a in requests.map(lambda _: _ask(hook, "burst"), range(6)))
    assert service.connections == 6
    assert len(hook._idle) == 3
    monkeypatch.setattr(approval_hook, "_IDLE_TTL_S", 0.05)
    time.sleep(0.1)
    assert _ask(hook).approved
    assert len(hook._idle) == 1  # the one just used


def test_the_hook_and_the_flags_change_while_requests_run(service, unix):
    """A request under way is answered by the service it asked. Changed flags keep the hook and
    its connection; a changed hook asks the new service from its first call."""
    other = _Service(unix)
    other.answer = lambda user, nth: {"approved": False, "reason": "other"}
    asked, release = threading.Event(), threading.Event()

    def answer(user: str, nth: int) -> dict:
        if user == "slow":
            asked.set()
            release.wait(5)
        return {"approved": True, "reason": "first"}

    service.answer = answer
    st: Any = AppState()

    def configure(where: _Service, hooked: dict[str, bool]) -> Any:
        block = {**where.where, "timeout_ms": 5000}
        st.config = SimpleNamespace(auth=SimpleNamespace(approval_hook=block))
        _setup_approval_hook(st, hooked, {})
        return st.approval_hook

    try:
        first = configure(service, {"1": True})
        assert _ask(first).reason == "first"
        assert configure(service, {"2": True}) is first
        assert st.table_approval_hooks == {"2": True}
        with ThreadPoolExecutor(1) as running:
            under_way = running.submit(_ask, first, "slow")
            assert asked.wait(5)
            second = configure(other, {"2": True})
            assert _ask(second) == ApprovalResponse(False, "other")
            release.set()
            assert under_way.result() == ApprovalResponse(True, "first")
        assert service.connections == 1
    finally:
        release.set()
        other.remove()
