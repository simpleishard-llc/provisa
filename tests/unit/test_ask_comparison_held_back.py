# Copyright (c) 2026 Kenneth Stott
# Canary: 00a8a627-eae6-4500-bc26-81f2cc1027b3
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ask-your-data comparison's model counter, before a stub of OpenRouter (REQ-2465).

A call OpenRouter holds back until the key's calls in flight settle is asked again once the wait
it gives has passed, within the run's bound; every other refusal still fails the comparison.
"""

# Requirements: REQ-2465

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from tests.e2e.test_ask_your_data_comparison_e2e import _Answer, _asked_settled, _Counter, _Patience

_ANSWERED = (
    200,
    {
        "choices": [{"message": {"content": "200"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
    },
    {},
)


def _refused(reason: str | None, retry_after: str | None) -> tuple[int, dict, dict]:
    metadata: dict[str, Any] = {} if reason is None else {"reason": reason}
    if retry_after is not None:
        metadata["headers"] = {"Retry-After": retry_after}
    error = {"message": "This request would exceed your available credits", "code": 402}
    return 402, {"error": {**error, "metadata": metadata}}, {}


_IN_FLIGHT = _refused("in_flight_budget_exhausted", "120")


class _Upstream:
    """OpenRouter's place: each call is answered with the next of ``replies``, the last repeated."""

    def __init__(self, replies: list[tuple[int, dict, dict]]) -> None:
        self.replies = replies
        self.calls = 0
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the base class's name for it
                self.rfile.read(int(self.headers["Content-Length"]))
                status, body, headers = upstream.replies[
                    min(upstream.calls, len(upstream.replies) - 1)
                ]
                upstream.calls += 1
                said = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(said)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(said)

            def log_message(self, format: str, *args: Any) -> None:
                """Nothing."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()


@pytest.fixture
def ask() -> Iterator[Any]:
    made: list[tuple[_Upstream, _Counter]] = []

    def start(replies: list[tuple[int, dict, dict]]) -> tuple[_Counter, Any]:
        upstream = _Upstream(replies)
        counter = _Counter(upstream=upstream.url)
        made.append((upstream, counter))

        def asked() -> _Answer:
            got = httpx.post(
                f"{counter.base_url}/chat/completions",
                json={"messages": [{"role": "user", "content": "How many customers?"}]},
                timeout=10,
            )
            if got.status_code != 200:
                return _Answer(error=got.text)
            return _Answer(rows=[{"n": got.json()["choices"][0]["message"]["content"]}])

        return counter, asked

    yield start
    for upstream, counter in made:
        counter.close()
        upstream.close()


def test_a_call_held_back_for_calls_in_flight_is_asked_again_after_the_wait_it_gives(ask):
    counter, asked = ask([_IN_FLIGHT, _ANSWERED])
    waited: list[float] = []
    answer = _asked_settled(asked, counter, _Patience(1200), sleep=waited.append)
    assert waited == [120.0]
    assert answer.rows == [{"n": "200"}]
    assert (answer.spent.calls, answer.spent.input, answer.spent.output) == (1, 10, 2)
    assert counter.upstream_failures == []


def test_a_wait_past_the_runs_patience_fails_the_comparison(ask):
    counter, asked = ask([_IN_FLIGHT])
    waited: list[float] = []
    answer = _asked_settled(asked, counter, _Patience(200), sleep=waited.append)
    assert waited == [120.0]
    assert answer.rows is None
    assert len(counter.upstream_failures) == 1
    assert "in_flight_budget_exhausted" in counter.upstream_failures[0]


def test_the_wait_is_read_from_the_retry_after_header_when_the_body_gives_none(ask):
    counter, asked = ask(
        [(402, _refused("in_flight_budget_exhausted", None)[1], {"Retry-After": "30"}), _ANSWERED]
    )
    waited: list[float] = []
    answer = _asked_settled(asked, counter, _Patience(1200), sleep=waited.append)
    assert waited == [30.0]
    assert answer.rows == [{"n": "200"}]
    assert counter.upstream_failures == []


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(_refused(None, None), id="out-of-credit"),
        pytest.param(_refused("in_flight_budget_exhausted", None), id="in-flight-no-wait-given"),
        pytest.param(
            (429, {"error": {"message": "rate limited"}}, {"Retry-After": "5"}), id="rate-limited"
        ),
        pytest.param((500, {"error": {"message": "upstream down"}}, {}), id="server-error"),
    ],
)
def test_any_other_refusal_fails_the_comparison_without_asking_again(ask, reply):
    counter, asked = ask([reply, _ANSWERED])
    waited: list[float] = []
    answer = _asked_settled(asked, counter, _Patience(1200), sleep=waited.append)
    assert waited == []
    assert answer.rows is None
    assert len(counter.upstream_failures) == 1
