# Copyright (c) 2026 Kenneth Stott
# Canary: ccb65204-e7f3-4781-bf04-4f489c791651
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An MCP session on a server of two worker processes (REQ-1900).

Every request is sent on a connection of its own, so the kernel gives each to either worker. A
session holds whichever worker a request of it reaches, through its end.
"""

# Requirements: REQ-1900, REQ-2246

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
# Enough that all of them reaching one of the two workers is no accident that happens (2^-23).
_REQUESTS = 24


@pytest.fixture(scope="module")
def two_workers() -> Iterator[WorkerBoot]:
    boot = WorkerBoot(2, pg_host=_PG_HOST, pg_port=_PG_PORT)
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


class _Client:
    """One MCP session, each request of it on a new connection."""

    def __init__(self, port: int) -> None:
        self._url = f"http://127.0.0.1:{port}/mcp?tools=sip"
        self._headers = {"accept": "application/json, text/event-stream"}
        self._id = 0
        opened = self.post(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "two-workers", "version": "1"},
            },
        )
        assert opened.status_code == 200, opened.text
        self._headers["mcp-session-id"] = opened.headers["mcp-session-id"]

    def post(self, method: str, params: dict[str, Any] | None = None) -> httpx.Response:
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        return httpx.post(self._url, json=body, headers=self._headers, timeout=60)

    def ask(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        answer = self.post(method, params)
        assert answer.status_code == 200, (method, answer.status_code, answer.text)
        messages = [
            json.loads(line[len("data:") :])
            for line in answer.text.splitlines()
            if line.startswith("data:")
        ]
        [result] = [m["result"] for m in messages if m.get("id") == self._id]
        return result

    def tools(self) -> set[str]:
        return {t["name"] for t in self.ask("tools/list")["tools"]}

    def delete(self) -> int:
        return httpx.delete(self._url, headers=self._headers, timeout=60).status_code


def test_a_session_is_served_by_both_workers_until_it_ends(two_workers):
    assert len(two_workers.listeners(two_workers.ports["mcp"])) == 2
    client = _Client(two_workers.ports["mcp"])
    sql = {"name": "run_sql", "arguments": {"sql": "SELECT id FROM sales.orders ORDER BY id"}}
    for _ in range(_REQUESTS):
        answer = client.ask("tools/call", sql)
        assert not answer.get("isError"), answer
        assert json.loads(answer["content"][0]["text"])["row_count"] == 2

    assert "describe" not in client.tools()
    client.ask("tools/call", {"name": "tool_groups", "arguments": {"add": "statistics"}})
    assert all("describe" in client.tools() for _ in range(_REQUESTS))

    assert client.delete() == 200
    assert {client.post("ping").status_code for _ in range(_REQUESTS)} == {404}
