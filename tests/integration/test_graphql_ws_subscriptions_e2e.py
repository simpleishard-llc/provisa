# Copyright (c) 2026 Kenneth Stott
# Canary: 5d40b015-c08e-4eb3-95ad-ee6135031fe8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL subscriptions over WebSocket give the events server-sent events give (REQ-2397).

One real server over the harness's ``public.orders`` (1 east, 2 west). ``east_reader`` reads only
the east rows (a row rule); ``outsider`` reaches only a domain with no table. For each of ``org_admin`` and
``east_reader`` one graphql-transport-ws client (credentials in ``connection_init``) and one SSE
client (credentials in the HTTP headers) subscribe to the same document. A row is then inserted.
Each WebSocket client receives, as ``next`` messages, exactly the frames its SSE twin receives:
the initial result and the result after the insert, both under the role's row rule. ``outsider``
is refused at subscribe with an ``error`` message.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2397, REQ-2404

from __future__ import annotations

import json
import os
import threading
import time

import httpx
import pytest
import sqlalchemy as sa
from websockets.sync.client import connect

from tests.integration.worker_boot_harness import HTTP_LISTENERS, WorkerBoot, http_listener_env

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ADMIN, _EAST, _OUTSIDER = "org_admin", "east_reader", "outsider"
_SUBSCRIPTION = "subscription { s__orders(order_by: {id: asc}) { id region } }"
_EVENTS = 2  # the initial result, then the result after one insert
_DELIVERY_S = 90.0


@pytest.fixture(scope="module", params=HTTP_LISTENERS)
def server(request):
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        env={"PROVISA_REDIRECT_ENABLED": "false", **http_listener_env(request.param)},
        extra_config={
            "domains": [
                {"id": "sales", "description": "boot harness"},
                {"id": "elsewhere", "description": "holds no table"},
            ],
            "tables": [
                {
                    "source_id": "sales-pg",
                    "domain_id": "sales",
                    "schema": "public",
                    "table": "orders",
                    "columns": [
                        {
                            "name": name,
                            "data_type": data_type,
                            "visible_to": ["org_admin", _EAST],
                        }
                        for name, data_type in (("id", "integer"), ("region", "varchar"))
                    ],
                }
            ],
            "roles": [
                {
                    "id": _EAST,
                    "description": "Reads the east rows.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["*"],
                },
                {
                    "id": _OUTSIDER,
                    "description": "Reaches only the domain that holds no subscribed table.",
                    "capabilities": ["query_development"],
                    "domain_access": ["elsewhere"],
                },
            ],
            "rls_rules": [
                {
                    "description": "East rows only.",
                    "table_id": "orders",
                    "role_id": _EAST,
                    "filter": "region = 'east'",
                }
            ],
        },
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


class _Subscriber(threading.Thread):
    """One subscription as ``role``, collecting each delivered result until it has ``_EVENTS``."""

    def __init__(self, boot: WorkerBoot, role: str) -> None:
        super().__init__(daemon=True)
        self.port = boot.ports["http"]
        self.role = role
        self.events: list[dict] = []
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.subscribe()
        except BaseException as exc:  # reported by the test that reads it
            self.error = exc

    def subscribe(self) -> None:
        raise NotImplementedError


class _SseSubscriber(_Subscriber):
    def subscribe(self) -> None:
        deadline = time.monotonic() + _DELIVERY_S
        with httpx.Client(timeout=httpx.Timeout(30.0, read=_DELIVERY_S)) as client:
            with client.stream(
                "POST",
                f"http://127.0.0.1:{self.port}/data/graphql",
                json={"query": _SUBSCRIPTION},
                headers={"X-Provisa-Role": self.role, "Accept": "text/event-stream"},
            ) as resp:
                assert resp.status_code == 200, resp.read()
                for line in resp.iter_lines():
                    if line.startswith("data: "):
                        self.events.append(json.loads(line[len("data: ") :]))
                    if len(self.events) >= _EVENTS or time.monotonic() > deadline:
                        return


def _ws(port: int):
    return connect(
        f"ws://127.0.0.1:{port}/data/graphql",
        subprotocols=["graphql-transport-ws"],  # type: ignore[list-item]
        open_timeout=30,
    )


def _init(ws, role: str) -> None:
    ws.send(
        json.dumps({"type": "connection_init", "payload": {"headers": {"X-Provisa-Role": role}}})
    )
    assert json.loads(ws.recv(timeout=30)) == {"type": "connection_ack"}


class _WsSubscriber(_Subscriber):
    def subscribe(self) -> None:
        deadline = time.monotonic() + _DELIVERY_S
        with _ws(self.port) as ws:
            assert ws.subprotocol == "graphql-transport-ws"
            _init(ws, self.role)
            ws.send(
                json.dumps({"id": "s1", "type": "subscribe", "payload": {"query": _SUBSCRIPTION}})
            )
            while len(self.events) < _EVENTS and time.monotonic() < deadline:
                message = json.loads(ws.recv(timeout=_DELIVERY_S))
                assert message["type"] == "next" and message["id"] == "s1", message
                self.events.append(message["payload"])
            ws.send(json.dumps({"id": "s1", "type": "complete"}))


def _wait_for(subs: list[_Subscriber], count: int) -> None:
    deadline = time.monotonic() + _DELIVERY_S
    while any(len(s.events) < count for s in subs):
        for s in subs:
            assert s.error is None, (s.role, type(s).__name__, s.error)
            assert s.is_alive() or len(s.events) >= count, (s.role, s.events)
        assert time.monotonic() < deadline, [(s.role, s.events) for s in subs]
        time.sleep(0.2)


def _ids(event: dict) -> list[tuple[int, str]]:
    return [(r["id"], r["region"]) for r in event["data"]["s__orders"]]


def test_websocket_and_sse_clients_receive_the_same_events_for_each_role(server):
    subs: list[_Subscriber] = [
        cls(server, role) for role in (_ADMIN, _EAST) for cls in (_SseSubscriber, _WsSubscriber)
    ]
    for s in subs:
        s.start()
    _wait_for(subs, 1)
    # Each subscription is listening once its initial result is out; give the LISTEN a moment.
    time.sleep(3)
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(sa.text("INSERT INTO public.orders VALUES (3, 'east')"))
    finally:
        engine.dispose()
    _wait_for(subs, _EVENTS)
    for s in subs:
        s.join(30)
        assert s.error is None, (s.role, type(s).__name__, s.error)

    by_role = {
        role: {type(s).__name__: s.events for s in subs if s.role == role}
        for role in (_ADMIN, _EAST)
    }
    for role, events in by_role.items():
        assert events["_WsSubscriber"] == events["_SseSubscriber"], (role, events)

    admin = by_role[_ADMIN]["_WsSubscriber"]
    assert [_ids(e) for e in admin] == [
        [(1, "east"), (2, "west")],
        [(1, "east"), (2, "west"), (3, "east")],
    ], admin
    east = by_role[_EAST]["_WsSubscriber"]
    assert [_ids(e) for e in east] == [[(1, "east")], [(1, "east"), (3, "east")]], east


def test_a_role_without_access_is_refused_at_subscribe(server):
    with _ws(server.ports["http"]) as ws:
        _init(ws, _OUTSIDER)
        ws.send(json.dumps({"id": "s1", "type": "subscribe", "payload": {"query": _SUBSCRIPTION}}))
        message = json.loads(ws.recv(timeout=60))
        assert message["type"] == "error" and message["id"] == "s1", message
        assert message["payload"] and all("message" in e for e in message["payload"]), message
        # The socket stays open for the client's next operation.
        ws.send(json.dumps({"type": "ping"}))
        assert json.loads(ws.recv(timeout=30)) == {"type": "pong"}
