# Copyright (c) 2026 Kenneth Stott
# Canary: c1f0a6d2-53be-4e97-8d1c-7ab94e02f36d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A streamed search whose request time ends says so in its last message (REQ-1905, amended
2026-12-24, A SEARCH THAT RUNS OUT OF TIME SAYS SO).

Asked over a real HTTP connection, of the three databases of ``test_text_search_streams``: one
answers at once, one fails, one runs until its statement is cancelled. The request's clock runs out
when the test says, so no test races it."""

# Requirements: REQ-1905, REQ-2282

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
import uvicorn

from provisa.core import request_deadline
from provisa.core.request_deadline import Deadline
from provisa.vector import text_runtime
from tests.unit.test_text_search_streams import (  # noqa: F401 - fixtures
    QUESTION,
    Databases,
    app,
    databases,
    state,
)

_TIMEOUT_S = 60.0
_SETTING = "limits.request_timeout"


@pytest.fixture
def deadlines(databases, monkeypatch) -> list[Deadline]:  # noqa: F811
    """The deadline of each search asked, noted as it is set up."""
    monkeypatch.setattr("provisa.core.limits.request_timeout_for", lambda transport: _TIMEOUT_S)
    monkeypatch.setattr("provisa.core.limits.request_timeout_setting", lambda transport: _SETTING)
    noted: list[Deadline] = []
    kinds = databases.source_kinds

    async def source_kinds(conn: Any, ids: Any) -> Any:
        deadline = request_deadline.current()
        assert deadline is not None
        noted.append(deadline)
        return await kinds(conn, ids)

    monkeypatch.setattr(text_runtime, "source_kinds", source_kinds)
    return noted


def _runs_out(deadline: Deadline) -> None:
    """The request's clock has nothing left, and the watchdog acts on it as at any expiry."""
    deadline._restart_clock(0.0)


@pytest.fixture
def url(app) -> Iterator[str]:  # noqa: F811
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    until = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < until and thread.is_alive(), "the server did not start"
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/data/sql/search_text"
    server.should_exit = True
    thread.join(30)
    assert not thread.is_alive()


def _read(url: str, told: Callable[[dict], None]) -> list[dict]:
    """The messages of one search, ``told`` each as it arrives. A connection cut before its body
    ended raises here."""
    messages = []
    headers = {"x-provisa-role": "analyst"}
    with httpx.stream(
        "POST", url, json={"question": QUESTION}, headers=headers, timeout=30
    ) as answer:
        assert answer.status_code == 200
        for line in answer.iter_lines():
            if line:
                messages.append(json.loads(line.removeprefix("data: ")))
                told(messages[-1])
    return messages


def _is_the_timeout(message: dict) -> None:
    assert message == {
        "type": "error",
        "detail": f"sql_http request exceeded its {_TIMEOUT_S:g}s request timeout ({_SETTING})",
        "code": "data.query_timeout",
        "params": {"timeout_s": f"{_TIMEOUT_S:g}", "transport": "sql_http", "setting": _SETTING},
    }


def test_a_search_out_of_time_at_a_source_says_so_and_stops_it(
    databases: Databases,  # noqa: F811
    deadlines: list[Deadline],
    url: str,
) -> None:
    def told(message: dict) -> None:
        if message.get("remaining") == ["MySQL"]:
            assert databases.slow_began.wait(10)
            _runs_out(deadlines[0])

    start, *answered, last = _read(url, told)
    assert start["type"] == "start"
    rows = {m["source"]: m["rows"] for m in answered}
    assert set(rows) == {"PostgreSQL 1", "PostgreSQL 2"}
    assert [r["row_key"] for r in rows["PostgreSQL 1"]] == ["1", "2"]
    _is_the_timeout(last)
    assert databases.none_running() and databases.cancelled == ["slow"]


def test_a_search_out_of_time_between_sources_says_so(
    databases: Databases,  # noqa: F811
    deadlines: list[Deadline],
    url: str,
    monkeypatch,
) -> None:
    """The time ends while the first source's rows are shaped, in work of the request's own thread
    that no statement's cancel reaches."""
    named = text_runtime._named

    async def slowly(*args: Any) -> Any:
        assert databases.slow_began.wait(10)
        _runs_out(deadlines[0])
        ends = time.monotonic() + 1.0  # past the watchdog's first raises
        while time.monotonic() < ends:
            time.sleep(0.01)
        return await named(*args)

    monkeypatch.setattr(text_runtime, "_named", slowly)
    start, *answered, last = _read(url, lambda message: None)
    assert start["type"] == "start"
    assert "MySQL" not in [m["source"] for m in answered]
    _is_the_timeout(last)
    assert databases.none_running() and databases.cancelled == ["slow"]
