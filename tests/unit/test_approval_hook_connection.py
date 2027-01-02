# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0f5c1b-2a7e-4f0e-9d0c-8f6f4b1c2e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The webhook (over HTTP or TLS) and unix socket approval hooks keep their connections between calls (REQ-203,
REQ-2404), and no approval is lost, assumed or taken for another question's.

Each test asks a real HTTP service on this machine, and each call runs on an event loop of its
own, as a request's does (REQ-1882)."""

# Requirements: REQ-203, REQ-204, REQ-246, REQ-2404

from __future__ import annotations

import json
import os
import datetime
import ipaddress
import shutil
import socket
import socketserver
import ssl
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
from tests.deadline_clock import DeadlineClock

# How long anything that does come is waited for, so that a fault ends a test rather than hangs it.
# No test passes or fails by how much of it a slow machine uses.
_HANG_S = 60.0


class _Service:
    """An approval service. ``answer(user, nth)`` is what it says to the ``nth`` question of one
    connection: the body to answer, or None to end the connection without answering. Each answer
    names its question unless ``names_question`` is off. ``sends``, when set, writes what the
    service sends to a question itself: ``sends(connection, user, question_id, nth)``. With
    ``tls``, a certificate and its key in PEM, it is served over TLS."""

    def __init__(
        self, unix: bool, address: Any = None, tls: tuple[bytes, bytes] | None = None
    ) -> None:
        self.answer: Callable[[str, int], dict | None] = lambda user, nth: {"approved": True}
        self.sends: Callable[[socket.socket, str, str, int], None] | None = None
        self.names_question = True
        self.closes_after_answering = False
        self.connections = 0
        self.asked: list[str] = []
        self.ids: list[str] = []
        self.cookies: list[str | None] = []
        self._open: list[socket.socket] = []
        self._dir = tempfile.mkdtemp(prefix="hook") if (unix and address is None) or tls else None
        secured: ssl.SSLContext | None = None
        if tls is not None:
            secured = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            files = [os.path.join(str(self._dir), name) for name in ("c.pem", "k.pem")]
            for path, pem in zip(files, tls, strict=True):
                with open(path, "wb") as out:
                    out.write(pem)
            secured.load_cert_chain(*files)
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
                question = self.headers["X-Provisa-Question-Id"]
                service.ids.append(question)
                if service.sends is not None:
                    service.sends(self.connection, asked["user"], question, self.nth)
                    return
                said = service.answer(asked["user"], self.nth)
                if said is None:
                    self.close_connection = True
                    return
                body = json.dumps(said).encode()
                self.send_response(200)
                self.send_header("Set-Cookie", f"asked-by={asked['user']}")
                if service.names_question:
                    self.send_header("X-Provisa-Question-Id", question)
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

            def get_request(self) -> tuple[socket.socket, Any]:
                connection, client = super().get_request()
                if secured is None:
                    return connection, client
                return secured.wrap_socket(connection, server_side=True), client

        if address is None:
            address = os.path.join(str(self._dir), "s") if unix else ("127.0.0.1", 0)
        self._server = _Server(address, _Handler)
        self.address = self._server.server_address
        scheme = "http" if tls is None else "https"
        self.where = (
            {"type": "unix_socket", "socket_path": self.address}
            if unix
            else {"type": "webhook", "url": f"{scheme}://127.0.0.1:{self.address[1]}/evaluate"}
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


def _self_signed() -> tuple[bytes, bytes]:
    """A certificate for 127.0.0.1 and its key, in PEM."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


@pytest.fixture(params=["webhook", "unix", "tls"])
def any_service(request, monkeypatch: pytest.MonkeyPatch):
    """A service over HTTP, a unix socket or TLS; over TLS the hook trusts its certificate."""
    tls = _self_signed() if request.param == "tls" else None
    if tls is not None:
        trusted = ssl.create_default_context(cadata=tls[0].decode())
        monkeypatch.setattr(approval_hook.httpx, "create_ssl_context", lambda: trusted)
    served = _Service(request.param == "unix", tls=tls)
    yield served
    served.remove()


def _hook(service: _Service, **settings) -> Any:
    block = {**service.where, "timeout_ms": int(_HANG_S * 1000), **settings}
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


def test_a_late_answer_is_nobody_elses(service, monkeypatch):
    """Ann's approval comes after her request stopped waiting. Bob's answer is his own, both before
    hers is sent and after.

    Only ann is given a short timeout, and hers is not answered until bob has been. The hook's own
    clock stands still, so the whole of each timeout is for the wait on the service."""
    asked, release, sent = threading.Event(), threading.Event(), threading.Event()

    def sends(connection: socket.socket, user: str, question: str, nth: int) -> None:
        if user == "ann":
            asked.set()
            release.wait(_HANG_S)
            try:
                connection.sendall(_message({"approved": True, "reason": "ann"}, question))
            except OSError:
                pass  # her request stopped waiting and closed it
            sent.set()
        else:
            connection.sendall(_message({"approved": user != "bob", "reason": user}, question))

    service.sends = sends
    monkeypatch.setattr(approval_hook, "time", SimpleNamespace(monotonic=lambda: 0.0))
    hook = _hook(service, timeout_ms=200, fallback="deny")
    anns_timeout = hook._timeout
    try:
        hook._timeout = _HANG_S
        assert _ask(hook, "cy").reason == "cy"
        hook._timeout = anns_timeout
        assert _ask(hook, "ann").reason.startswith("fallback deny")
        assert asked.wait(_HANG_S)
        hook._timeout = _HANG_S
        assert _ask(hook, "bob") == ApprovalResponse(False, "bob")
        assert not sent.is_set()
        release.set()
        assert sent.wait(_HANG_S)
        assert _ask(hook, "bob") == ApprovalResponse(False, "bob")
    finally:
        release.set()
    assert service.asked == ["cy", "ann", "bob", "bob"]
    assert service.connections == 2  # cy's, which ann's question went on, and bob's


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
    release, answered = threading.Event(), threading.Event()

    def answer(user: str, nth: int) -> dict:
        approved = release.wait(_HANG_S)
        answered.set()
        return {"approved": approved}

    service.answer = answer
    hook = _hook(service, fallback="allow")
    request = ApprovalRequest("ann", ["analyst"], ["1"], ["id"], "query")
    with connection_loop(), pytest.raises(TimeoutError):
        with request_deadline.within(0.2):
            run_on_connection_loop(hook.evaluate(request))
    assert not answered.is_set()  # it ended while the service still had not answered
    release.set()
    assert _failures(hook) == 0
    assert _ask(hook, "bob") == ApprovalResponse(True)


def test_idle_connections_are_few_and_not_kept_for_long(service, monkeypatch):
    monkeypatch.setattr(approval_hook, "_MAX_IDLE", 3)
    together = threading.Barrier(6)

    def answer(user: str, nth: int) -> dict:
        if user == "burst":
            together.wait(_HANG_S)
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
            release.wait(_HANG_S)
        return {"approved": True, "reason": "first"}

    service.answer = answer
    st: Any = AppState()

    def configure(where: _Service, hooked: dict[str, bool]) -> Any:
        block = {**where.where, "timeout_ms": int(_HANG_S * 1000)}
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
            assert asked.wait(_HANG_S)
            second = configure(other, {"2": True})
            assert _ask(second) == ApprovalResponse(False, "other")
            release.set()
            assert under_way.result() == ApprovalResponse(True, "first")
        assert service.connections == 1
    finally:
        release.set()
        other.remove()


# --- an answer is used only for the question it was given to --------------------------------------


def _message(said: dict, question: str | None = None, status: str = "200 OK") -> bytes:
    """One whole HTTP answer, naming ``question`` when given."""
    body = json.dumps(said).encode()
    named = "" if question is None else f"X-Provisa-Question-Id: {question}\r\n"
    return f"HTTP/1.1 {status}\r\n{named}Content-Length: {len(body)}\r\n\r\n".encode() + body


_ANNS = {"approved": True, "reason": "ann's", "additional_filter": "owner = 'ann'"}
_BOBS = {"approved": False, "reason": "bob's"}


def _extra(kind: str, question: str) -> bytes:
    """What a service sends on a connection beyond the one answer it was asked for."""
    return {
        "again": _message(_ANNS, question),
        "again, naming nothing": _message(_ANNS),
        "unasked": _message({}, status="408 Request Timeout"),
        "part of one": b"HTTP/1.1 200",
    }[kind]


@pytest.mark.parametrize("fallback", ["allow", "deny"])
@pytest.mark.parametrize("kind", ["again", "again, naming nothing", "unasked", "part of one"])
def test_what_follows_an_answer_in_its_packet_is_nobodys_answer(service, kind, fallback):
    def sends(connection: socket.socket, user: str, question: str, nth: int) -> None:
        if user == "ann":
            connection.sendall(_message(_ANNS, question) + _extra(kind, question))
        else:
            connection.sendall(_message(_BOBS, question))

    service.sends = sends
    hook = _hook(service, fallback=fallback)
    assert _ask(hook, "ann") == ApprovalResponse(**_ANNS)
    assert _ask(hook, "bob") == ApprovalResponse(**_BOBS)
    assert (service.connections, service.asked) == (2, ["ann", "bob"])
    assert _failures(hook) == 0


def _first_then_own(service: _Service, kind: str) -> None:
    """Bob's question, on the connection ann's was answered on, is met by ``kind`` and then by his
    own answer."""

    def sends(connection: socket.socket, user: str, question: str, nth: int) -> None:
        if user == "bob":
            if nth == 2:
                connection.sendall(_extra(kind, service.ids[0]))
                time.sleep(0.05)
            connection.sendall(_message(_BOBS, question))
        else:
            connection.sendall(_message(_ANNS, question))

    service.sends = sends


@pytest.mark.parametrize("fallback", ["allow", "deny"])
def test_a_second_answer_after_the_next_question_went_out_is_not_used(any_service, fallback):
    """It names ann's question, on bob's kept connection: as one naming none, it is not used, that
    connection is closed, and bob's question is asked once more on a new one. Bob gets his own
    answer, never ann's approval or filter, nor the fallback's."""
    service = any_service
    _first_then_own(service, "again")
    hook = _hook(service, fallback=fallback)
    assert _ask(hook, "ann") == ApprovalResponse(**_ANNS)
    assert _ask(hook, "bob") == ApprovalResponse(**_BOBS)
    assert (service.connections, service.asked) == (2, ["ann", "bob", "bob"])
    assert _failures(hook) == 0


@pytest.mark.parametrize("fallback", ["allow", "deny"])
@pytest.mark.parametrize("kind", ["again, naming nothing", "unasked"])
def test_an_answer_naming_nothing_on_a_kept_connection_is_not_used(service, kind, fallback):
    """It may be anyone's, so the question is asked again on a new connection."""
    _first_then_own(service, kind)
    hook = _hook(service, fallback=fallback)
    assert _ask(hook, "ann") == ApprovalResponse(**_ANNS)
    assert _ask(hook, "bob") == ApprovalResponse(**_BOBS)
    assert (service.connections, service.asked) == (2, ["ann", "bob", "bob"])
    assert _failures(hook) == 0


def test_a_service_that_returns_no_id_gets_a_new_connection_each_time(
    service, monkeypatch: pytest.MonkeyPatch
):
    read: list[int] = []
    certificates = approval_hook.httpx.create_ssl_context
    monkeypatch.setattr(
        approval_hook.httpx, "create_ssl_context", lambda: read.append(1) or certificates()
    )
    service.names_question = False
    hook = _hook(service)
    assert all(_ask(hook) == ApprovalResponse(True) for _ in range(5))
    assert (service.connections, len(service.asked), len(read)) == (5, 5, 1)
    assert _failures(hook) == 0


@pytest.mark.parametrize("fallback", ["allow", "deny"])
def test_an_answer_naming_another_question_on_a_new_connection_is_a_failed_answer(
    any_service, fallback
):
    service = any_service
    service.sends = lambda connection, user, question, nth: connection.sendall(
        _message(_ANNS, "0" * len(question))
    )
    hook = _hook(service, fallback=fallback)
    for failed in (1, 2):
        said = _ask(hook, "bob")
        assert (said.approved, said.additional_filter) == (fallback == "allow", None)
        assert said.reason.startswith(f"fallback {fallback}")
        assert _failures(hook) == failed
    assert (service.connections, len(service.asked)) == (2, 2)


def test_each_question_has_an_id_of_its_own(service):
    service.answer = lambda user, nth: {"approved": True} if nth < 3 else None
    hook = _hook(service)
    assert all(_ask(hook).approved for _ in range(6))
    assert len(service.asked) > 6  # those a closing connection lost were asked again
    assert all(service.ids)
    assert len(set(service.ids)) == len(service.asked)


def test_a_connection_in_steady_use_is_opened_again_past_its_age(service, monkeypatch):
    hook = _hook(service)
    assert _ask(hook).approved
    assert _ask(hook).approved
    assert service.connections == 1
    monkeypatch.setattr(approval_hook, "_MAX_AGE_S", 0.05)
    time.sleep(0.1)
    assert _ask(hook).approved
    assert service.connections == 2
    assert len(hook._idle) == 1


def _answers_within(hook: Any, seconds: float) -> list[ApprovalResponse]:
    """What a request whose own deadline is ``seconds`` away uses, having ended in its timeout."""
    used: list[ApprovalResponse] = []
    request = ApprovalRequest("ann", ["analyst"], ["1"], ["id"], "query")
    with connection_loop(), pytest.raises(TimeoutError):
        with request_deadline.within(seconds):
            used.append(run_on_connection_loop(hook.evaluate(request)))
    return used


@pytest.mark.parametrize("fallback", ["allow", "deny"])
def test_an_approval_past_the_requests_own_deadline_is_not_used(
    service, fallback, deadline_clock: DeadlineClock
):
    """Its head comes in time and its last bytes do not: the deadline passes between the two."""

    def sends(connection: socket.socket, user: str, question: str, nth: int) -> None:
        whole = _message(_ANNS, question)
        connection.sendall(whole[:-5])
        deadline_clock.advance(_HANG_S)
        connection.sendall(whole[-5:])

    service.sends = sends
    hook = _hook(service, fallback=fallback)
    assert _answers_within(hook, _HANG_S) == []
    assert service.asked == ["ann"]
    assert _failures(hook) == 0


@pytest.mark.parametrize("fails", [False, True])
def test_a_grpc_approval_past_the_requests_own_deadline_is_not_used(
    fails, deadline_clock: DeadlineClock
):
    """Nor is the fallback's, for a call that the request's own deadline ended."""
    config = approval_hook.load_approval_hook_config(
        {"type": "grpc", "url": "unused", "timeout_ms": 5000, "fallback": "allow"}
    )
    assert config is not None
    hook: Any = create_hook(config)
    given: list[float] = []

    def evaluate(question: Any, timeout: float) -> Any:
        given.append(timeout)
        deadline_clock.advance(0.125)
        if fails:
            raise RuntimeError("deadline exceeded")
        return SimpleNamespace(approved=True, reason="", additional_filter="")

    hook._channel, hook._stub = object(), SimpleNamespace(Evaluate=evaluate)
    assert _answers_within(hook, 0.125) == []
    assert given == [0.125]
    assert _failures(hook) == 0
