# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c8e27-71d4-4e0b-9a36-c2d815be7f43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A data request runs the layers outside authentication as one callable (REQ-2403).

The cost is counted, not timed: the layers entered for one ``/data/graphql`` request, and the
Python frames its answer passes through on the way out. Every answer is held equal to the one the
layers give one by one."""

# Requirements: REQ-1137, REQ-1191, REQ-1350, REQ-1452, REQ-1524, REQ-1905, REQ-1916, REQ-2403

from __future__ import annotations

import sys
from typing import Any

import pytest
from starlette.requests import ClientDisconnect, Request

_BODY = b'{"data":{"t":[{"id":1}]}}'
_START = {
    "type": "http.response.start",
    "status": 200,
    "headers": [(b"content-type", b"application/json")],
}


async def _answers(scope, receive, send):
    await receive()
    await send(dict(_START))
    await send({"type": "http.response.body", "body": _BODY})


def _scope(path: str = "/data/graphql", kind: str = "http", **headers: str) -> dict:
    named = {"host": "data.example:8000", "content-type": "application/json", **headers}
    return {
        "type": kind,
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in named.items()],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8000),
        "state": {},
    }


class _Stack:
    """create_app's own stack from the first layer on the request's thread inward, over a stub
    route; ``serve(layered=True)`` runs the layers one by one."""

    def __init__(self, app: Any) -> None:
        self.route: Any = _answers
        self.app = app

        async def route(scope, receive, send):
            await self.route(scope, receive, send)

        self.paths = [getattr(r, "path", "") for r in app.routes]
        layers = [m.cls.__name__ for m in app.user_middleware]
        app.user_middleware = app.user_middleware[layers.index("RequestThreadMiddleware") + 1 :]
        app.router = route
        self.entry = app.build_middleware_stack().app  # under Starlette's ServerErrorMiddleware

    async def serve(self, scope: dict, *, layered: bool = False, sent: Any = None) -> list[dict]:
        out: list[dict] = []

        async def receive():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def send(message):
            out.append(message)
            if sent is not None:
                sent(message)

        scope["app"] = self.app
        await (self.entry.app if layered else self.entry)(scope, receive, send)
        return out


@pytest.fixture
def stack(monkeypatch, tmp_path):
    from opentelemetry.sdk.resources import Resource

    import provisa.api.app as app_mod
    from provisa.api import otel_setup

    config = tmp_path / "provisa.yaml"
    config.write_text("{}\n")
    monkeypatch.setenv("PROVISA_CONFIG", str(config))
    # The process's one trace provider is built by its first app and kept for good: one built with
    # the SDK off would leave every later test of this process with a tracer that records nothing.
    otel_setup._process_tracer_provider(
        otel_setup._trace_detail_sampler(1.0), Resource.create({"service.name": "provisa"})
    )
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    return _Stack(app_mod.create_app())


def test_the_stack_leaves_the_process_a_tracer_that_records(stack):
    from provisa.otel_compat import get_tracer

    span: Any = get_tracer("test.data_path").start_span("after the stack")
    span.end()
    assert span.get_span_context().is_valid


# -- what it costs ---------------------------------------------------------------------------------


async def test_a_data_request_enters_one_layer_outside_authentication(stack):
    entered: list[str] = []

    def profile(frame, event, _arg):
        if event == "call" and frame.f_code.co_name == "__call__":
            entered.append(type(frame.f_locals.get("self")).__name__)

    scope = _scope()
    sys.setprofile(profile)
    try:
        await stack.serve(scope)
    finally:
        sys.setprofile(None)
    outside = list(dict.fromkeys(entered))
    assert outside[: outside.index("_OrgRoutingMiddleware")] == ["DataPathMiddleware"]


async def test_the_answer_leaves_through_one_send_and_the_deadlines(stack):
    """From the route to the server: Starlette's two, this path's one, the transport's deadline."""

    def relays(frame) -> list[str]:
        found = []
        while frame is not None and frame.f_code is not _answers.__code__:
            found.append(frame.f_code.co_name)
            frame = frame.f_back
        return found

    seen: list[list[str]] = []
    await stack.serve(_scope(), sent=lambda _m: seen.append(relays(sys._getframe(2))))
    assert len(seen) == 2
    for through in seen:
        assert [name for name in through if name not in ("sender", "send")] == [
            "checked_send",
            "answer",
        ]


# -- the same answer as the layers one by one ------------------------------------------------------


async def _both(stack, scope_of) -> tuple[list[dict], list[dict]]:
    return await stack.serve(scope_of()), await stack.serve(scope_of(), layered=True)


async def test_an_answer_is_the_layers_answer(stack):
    folded, layered = await _both(stack, _scope)
    assert folded == layered
    assert folded[0]["status"] == 200
    assert folded[1]["body"] == _BODY


async def test_a_401_carries_the_challenge(stack):
    async def refuses(scope, receive, send):
        await send({"type": "http.response.start", "status": 401, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    stack.route = refuses
    folded, layered = await _both(stack, _scope)
    assert folded == layered
    assert folded[0]["headers"] == [(b"www-authenticate", b'Bearer realm="Provisa"')]


async def test_a_refusal_of_the_authentication_layer_is_the_same(stack):
    folded, layered = await _both(stack, lambda: _scope(x_provisa_role="meta:a+b"))
    assert folded == layered
    assert folded[0]["status"] == 403


async def test_warnings_and_the_license_notice_ride_on_the_answer(stack, monkeypatch):
    from types import SimpleNamespace

    from provisa.core.statement_warnings import ServerWarning, warn
    from provisa.licensing import emit

    monkeypatch.setattr(emit, "_state", SimpleNamespace(should_nag=True, nag_text="trial\nover"))

    async def warns(scope, receive, send):
        warn(ServerWarning("answer.cut", "cut", {"rows": 1}))
        await _answers(scope, receive, send)

    stack.route = warns
    folded, layered = await _both(stack, _scope)
    assert folded == layered
    headers = dict(folded[0]["headers"])
    assert headers[b"x-provisa-license-notice"] == b"trial over"
    assert b"answer.cut" in headers[b"x-provisa-warnings"]


async def test_a_client_gone_before_the_answer_is_499(stack):
    async def gone(scope, receive, send):
        raise ClientDisconnect

    stack.route = gone
    folded, layered = await _both(stack, _scope)
    assert folded == layered
    assert folded[0]["status"] == 499


async def test_a_client_gone_during_the_answer_is_raised(stack):
    async def leaves(scope, receive, send):
        await send(dict(_START))
        raise ClientDisconnect

    stack.route = leaves
    for layered in (False, True):
        with pytest.raises(ClientDisconnect):
            await stack.serve(_scope(), layered=layered)


async def test_a_coordinator_refuses_it(stack):
    from provisa.core import process_mode
    from tests.region_launch import kept_launch

    with kept_launch():
        process_mode.set_mode(process_mode.COORDINATOR)
        folded, layered = await _both(stack, _scope)
    assert folded == layered
    assert folded[0]["status"] == 503


async def test_an_answer_past_the_deadline_is_the_timeout(stack):
    from provisa.core import request_deadline

    async def late(scope, receive, send):
        deadline = request_deadline.current()
        assert deadline is not None
        assert deadline.transport == "graphql"
        with pytest.raises(TimeoutError):
            deadline.expire("test")
            deadline.check()
        await _answers(scope, receive, send)

    stack.route = late
    folded, layered = await _both(stack, _scope)
    assert [m.get("status") for m in folded] == [m.get("status") for m in layered] == [504, None]


async def test_the_orgs_bytes_are_metered_once(stack):
    from provisa.api.app import state
    from provisa.core import egress

    egress.take_pending()
    await stack.serve(_scope())
    metered = egress.take_pending()
    await stack.serve(_scope(), layered=True)
    assert metered == egress.take_pending()
    assert list(metered.values()) == [len(_BODY)]
    assert state.org_id in metered


async def test_what_the_request_wrote_is_committed_before_the_answer_starts(stack, monkeypatch):
    from provisa.core import model_change

    events: list[str] = []
    real = model_change.flush

    async def flush(change):
        events.append(f"commit {change.label}")
        await real(change)

    monkeypatch.setattr(model_change, "flush", flush)
    await stack.serve(_scope(), sent=lambda m: events.append(m["type"]))
    folded, events[:] = events[:], []
    await stack.serve(_scope(), layered=True, sent=lambda m: events.append(m["type"]))
    commit = "commit POST /data/graphql"
    assert folded == events == [commit, "http.response.start", "http.response.body", commit]


# -- what it serves --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "scope",
    [
        _scope("/health"),
        _scope("/admin/graphql"),
        _scope("/database"),
        _scope("/data/odata"),
        _scope("/data/odata/orders"),
        _scope(kind="websocket"),
    ],
    ids=lambda s: f"{s['type']}:{s['path']}",
)
async def test_everything_else_goes_through_the_layers(stack, scope):
    layers = []

    async def one_by_one(*_asgi):
        layers.append(True)

    stack.entry.app = one_by_one
    await stack.serve(scope)
    assert layers == [True]


def test_no_data_path_is_the_uis(stack):
    """QueryUiGate has nothing to refuse under /data/, so a data request does not ask it."""
    from provisa.api.query_gate import is_ui_path

    data = [p for p in stack.paths if p.startswith("/data/")]
    assert "/data/graphql" in data
    assert [p for p in data if is_ui_path(p)] == []


def test_a_layer_the_data_path_does_not_run_fails_the_build(stack):
    from provisa.api.middleware.data_path import DataPathMiddleware

    class _Added:
        def __init__(self, app: Any) -> None:
            self.app = app

    with pytest.raises(RuntimeError, match="_Added"):
        DataPathMiddleware(_Added(stack.entry.app), state=None)


# -- the request's base URI ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changed",
    [
        {},
        {"scheme": "https"},
        {"headers": []},
        {"headers": [], "server": ("10.0.0.1", 80)},
        {"headers": [], "server": None},
        {"root_path": "/provisa"},
        {"root_path": "/provisa/mounted", "app_root_path": "/provisa"},
    ],
)
def test_the_base_uri_is_starlettes(changed):
    from provisa.api.middleware.request_transport import request_base_uri

    scope = {**_scope("/data/graphql"), **changed}
    assert request_base_uri(scope) == str(Request(scope).base_url)


async def test_a_data_request_loads_no_demo_tour(stack, monkeypatch):
    """REQ-2403: whether a request is a tour's warm-up is the request thread's to say. Read off the
    tour module, the first request after ready loaded it (run 51395549043)."""
    monkeypatch.delitem(sys.modules, "provisa.api.demo_warmup", raising=False)
    monkeypatch.delattr("provisa.api.demo_warmup", raising=False)
    await stack.serve(_scope())
    assert "provisa.api.demo_warmup" not in sys.modules
