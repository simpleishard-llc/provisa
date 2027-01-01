# Copyright (c) 2026 Kenneth Stott
# Canary: 25c505e1-2b6c-4d9b-a355-fcf779754a8b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Ask your data as an agent beside the query generator alone, on the weblogs demo (REQ-2465).

The page used to send a question to the generator (POST /query/nl) and show what came back. As an
agent, a model reads the question, calls that same generator and says what its rows show. Both are
asked the demo's questions here, each question on its own, with the same model for every call. For
each way it reports how many answers hold the known answer (read from the demo with SQL), how long
the answer took, and the tokens and calls it cost. Every call goes to OpenRouter through a counter
in this process, so both are counted alike.

It needs the live model, so it runs where OPENROUTER_API_KEY is set (the e2e lane). OpenRouter
holds back a call while the key's other calls in flight (other CI runs share it) would exceed its
credit, saying when to ask again; a question so held back is asked again that way once that time has
passed, within a bounded wait for the run. Any other refusal fails the comparison.
"""

# Requirements: REQ-2465, REQ-2427

from __future__ import annotations

import json
import os
import statistics
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import yaml

from tests.integration.polly_bakeoff_questions import WEBLOGS
from tests.integration.test_polly_bakeoff_e2e import _expected, _names
from tests.integration.test_weblogs_demo import _DEMO, WeblogsStack, await_logs_landed

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not os.environ.get("OPENROUTER_API_KEY"),
        reason="OPENROUTER_API_KEY not set: the comparison needs the live model",
    ),
    # Eleven questions, each asked two ways of a live model.
    pytest.mark.timeout(3000),
]

_MODEL = "anthropic/claude-haiku-5.5"
_UPSTREAM = "https://openrouter.ai"
_HEADERS = {"X-Provisa-Role": "org_admin"}
#: OpenRouter's reason for a call held back until the key's calls in flight settle.
_IN_FLIGHT = "in_flight_budget_exhausted"
#: The most seconds the whole run waits for held-back calls to settle. The test's 3000 s timeout
#: holds a normal run (about six minutes) and this many seconds of waiting with room for the asks.
_SETTLE_BUDGET_S = 1200


@dataclass
class _Spent:
    calls: int = 0
    #: Why a tool refused the model, as the model was told in its latest call.
    refusals: list[str] = field(default_factory=list)
    input: int = 0
    output: int = 0


class _Counter:
    """OpenRouter behind a local address, counting what each call is billed for."""

    def __init__(self, upstream: str = _UPSTREAM) -> None:
        self._lock = threading.Lock()
        self._spent = _Spent()
        #: Calls the model provider itself refused (out of credit, say): no comparison was made.
        self.upstream_failures: list[str] = []
        #: Calls held back until the key's calls in flight settle, since last asked: what the
        #: provider said, and the seconds it said to wait.
        self._held: list[tuple[str, float]] = []
        counter = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the base class's name for it
                asked = self.rfile.read(int(self.headers["Content-Length"]))
                kept = ("authorization", "content-type", "accept")
                headers = {k: v for k, v in self.headers.items() if k.lower() in kept}
                url = f"{upstream}{self.path}"
                with httpx.stream("POST", url, content=asked, headers=headers, timeout=300) as got:
                    self.send_response(got.status_code)
                    self.send_header("Content-Type", got.headers["content-type"])
                    self.send_header("Connection", "close")
                    self.end_headers()
                    body = b""
                    for part in got.iter_bytes():
                        body += part
                        self.wfile.write(part)
                        self.wfile.flush()
                if got.status_code != 200:
                    counter.refused_upstream(got.status_code, body, got.headers.get("retry-after"))
                    return
                counter.count(asked, body)

            def log_message(self, format: str, *args: Any) -> None:
                """Nothing: the comparison prints its own lines."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/api/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def count(self, asked: bytes, body: bytes) -> None:
        told = [m["content"] for m in json.loads(asked)["messages"] if m["role"] == "tool"]
        text = body.decode()
        if text.lstrip().startswith("{"):
            said = [json.loads(text)]
        else:
            lines = (line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
            said = [json.loads(line) for line in lines if line != "[DONE]"]
        usage = [event["usage"] for event in said if event.get("usage")]
        with self._lock:
            self._spent.calls += 1
            self._spent.refusals = [t for t in map(str, told) if "Error" in t[:40]]
            if usage:  # a stream's last word on it is the whole call's
                self._spent.input += usage[-1]["prompt_tokens"]
                self._spent.output += usage[-1]["completion_tokens"]

    def refused_upstream(self, status: int, body: bytes, retry_after: str | None) -> None:
        text = body.decode(errors="replace")
        said = f"{status}: {text[:200]}"
        wait = _in_flight_wait(status, text, retry_after)
        with self._lock:
            if wait is None:
                self.upstream_failures.append(said)
            else:
                self._held.append((said, wait))

    def held_back(self) -> list[tuple[str, float]]:
        """The calls held back for calls in flight since this was last asked."""
        with self._lock:
            held, self._held = self._held, []
            return held

    def taken(self) -> _Spent:
        """What was spent since this was last asked."""
        with self._lock:
            spent, self._spent = self._spent, _Spent()
            return spent

    def close(self) -> None:
        self._server.shutdown()


def _in_flight_wait(status: int, text: str, retry_after: str | None) -> float | None:
    """The seconds OpenRouter said to wait when it held a call back for the key's calls in flight;
    None for any other refusal, and for one that does not say when to ask again."""
    if status != 402 or not text.lstrip().startswith("{"):
        return None
    error = json.loads(text).get("error") or {}
    metadata = error.get("metadata") or {}
    if metadata.get("reason") != _IN_FLIGHT:
        return None
    said = retry_after or (metadata.get("headers") or {}).get("Retry-After")
    return None if said is None else float(said)


class _Patience:
    """What is left of the run's wait for held-back calls to settle."""

    def __init__(self, seconds: float) -> None:
        self.left = seconds


def _asked_settled(
    ask: Callable[[], "_Answer"],
    counter: _Counter,
    patience: _Patience,
    sleep: Callable[[float], None] = time.sleep,
) -> "_Answer":
    """``ask``'s answer, and what it spent, from an ask no call of which was held back for the
    key's calls in flight. A held-back ask is dropped, whatever it answered, and asked again once
    the longest wait the provider gave has passed. A wait past ``patience`` is not taken: its
    refusals join the counter's upstream failures, which fail the comparison."""
    while True:
        answer = ask()
        answer.spent = counter.taken()
        held = counter.held_back()
        if not held:
            return answer
        wait = max(seconds for _, seconds in held)
        if wait > patience.left:
            counter.upstream_failures.extend(said for said, _ in held)
            return answer
        patience.left -= wait
        print(f"\n  held back for calls in flight ({len(held)} calls): asked again in {wait:.0f} s")
        sleep(wait)


@dataclass
class _Answer:
    rows: list[dict[str, Any]] | None = None
    seconds: float = 0.0
    error: str | None = None
    summary: str = ""
    spent: _Spent = field(default_factory=_Spent)
    right: bool = False


@pytest.fixture(scope="module")
def counter():
    counting = _Counter()
    try:
        yield counting
    finally:
        counting.close()


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    demo = WeblogsStack(tmp_path_factory.mktemp("weblogs"))
    try:
        demo.up()
        yield demo
    finally:
        demo.down()


@pytest.fixture(scope="module")
def server(stack, counter, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    config: dict[str, Any] = yaml.safe_load((_DEMO / "config.yaml").read_text())
    config["ai_endpoints"] = [
        {
            "id": "openrouter",
            "style": "openai",
            "base_url": counter.base_url,
            "api_key_env": "OPENROUTER_API_KEY",
        }
    ]
    model = {"vendor": "openrouter", "model": _MODEL}
    config["ai_models"] = {"mcp_chat": model, "sql_generation": model}
    path = tmp_path_factory.mktemp("ask") / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = IsolatedServer(
        "ask_your_data",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        env={
            **stack.env,
            "PROVISA_LOGS_ALLOWED_ROOTS": str(stack.home / "logs"),
            "PROVISA_DATA_DIR": str(stack.home / "provisa"),
        },
    )
    srv.start(timeout=300)
    try:
        await_logs_landed(srv, stack.home / "logs")
        yield srv
    except BaseException:
        print(srv.dump_stderr_debug()[-6000:])
        raise
    finally:
        srv.stop_process()


def _events(resp: httpx.Response) -> Iterator[dict[str, Any]]:
    assert resp.status_code == 200, resp.read()
    for line in resp.iter_lines():
        if line.startswith("data:"):
            yield json.loads(line[5:].strip())


def _by_the_generator(server: Any, question: str) -> _Answer:
    """As the page did: its answer is the SQL's rows, or the Cypher's where SQL has none."""
    answer, started = _Answer(), time.monotonic()
    asked = httpx.post(
        f"{server.base_url}/query/nl",
        json={"q": question, "strict": "api"},
        headers=_HEADERS,
        timeout=60,
    )
    assert asked.status_code in (200, 202), asked.text
    url = f"{server.base_url}/query/nl/{asked.json()['job_id']}/stream"
    branches = {}
    with httpx.stream("GET", url, headers=_HEADERS, timeout=300) as resp:
        for event in _events(resp):
            if "target" in event:
                branches[event["target"]] = event
                if event["target"] == "sql" and event["query"] is not None:
                    answer.seconds = time.monotonic() - started
    by = next((b for t in ("sql", "cypher") if (b := branches[t])["query"] is not None), None)
    if by is None:
        answer.error = branches["sql"]["error"]
    else:
        answer.rows = by["result"]["rows"]
    answer.seconds = answer.seconds or time.monotonic() - started
    return answer


def _by_the_agent(server: Any, question: str) -> _Answer:
    answer, started = _Answer(), time.monotonic()
    with httpx.stream(
        "POST",
        f"{server.base_url}/admin/mcp/chat",
        json={"agent": "ask_your_data", "messages": [{"role": "user", "content": question}]},
        headers=_HEADERS,
        timeout=300,
    ) as resp:
        said = []
        for event in _events(resp):
            if event["type"] == "results":
                results = event["version"]["results"]
                answer.rows = results["answer"]["value"]
                answer.summary = results["summary"]["value"]
                answer.seconds = time.monotonic() - started
            elif event["type"] == "text":
                said.append(event["text"])
            elif event["type"] == "error":
                answer.error = event["error"]
    if answer.rows is None:
        answer.error = answer.error or "".join(said)
        answer.seconds = time.monotonic() - started
    return answer


def _report(name: str, answers: list[_Answer]) -> str:
    seconds = sorted(a.seconds for a in answers)
    n = len(answers)
    return (
        f"{name}: right {sum(a.right for a in answers)}/{n}, "
        f"no answer {sum(a.rows is None for a in answers)}, "
        f"time median {statistics.median(seconds):.1f} s, longest {seconds[-1]:.1f} s, "
        f"per question: {sum(a.spent.input for a in answers) / n:.0f} tokens in, "
        f"{sum(a.spent.output for a in answers) / n:.0f} out, "
        f"{sum(a.spent.calls for a in answers) / n:.1f} calls"
    )


def test_the_agent_answers_the_demos_questions_as_the_generator_alone_does(server, counter, capsys):
    ways = {"generator": _by_the_generator, "agent": _by_the_agent}
    answers: dict[str, list[_Answer]] = {way: [] for way in ways}
    lines = []
    counter.taken()
    counter.held_back()
    patience = _Patience(_SETTLE_BUDGET_S)
    for i, question in enumerate(WEBLOGS):
        known = _expected(server, question)
        # Each goes first in turn, so neither gains by what the other left warm.
        for way in sorted(ways, reverse=bool(i % 2)):
            answer = _asked_settled(partial(ways[way], server, question.text), counter, patience)
            told = json.dumps(answer.rows, default=str)
            answer.right = answer.rows is not None and any(_names(told, k) for k in known)
            answers[way].append(answer)
            lines.append(
                f"  [{'right' if answer.right else 'WRONG'}] {way}, {answer.seconds:.1f} s, "
                f"{answer.spent.input}+{answer.spent.output} tokens, {answer.spent.calls} calls: "
                f"{question.text} (known: {known[:3]})"
                + (f" error: {answer.error}" if answer.error else "")
                + "".join(f"\n      refused: {r[:400]}" for r in answer.spent.refusals)
                + ("" if answer.right else f" rows: {told[:300]}")
            )
    with capsys.disabled():
        print("\nAsk your data, as an agent and by the generator alone, on", _MODEL)
        print("\n".join(lines))
        for way, given in answers.items():
            print(_report(way, given))
    # A question the provider would not answer was asked of neither way: the figures say nothing.
    assert not counter.upstream_failures, counter.upstream_failures
    right = {way: sum(a.right for a in given) for way, given in answers.items()}
    # A live model does not answer alike twice, so the two are held to within two questions.
    assert right["agent"] >= right["generator"] - 2, right
    summarized = [a.summary for a in answers["agent"] if a.rows is not None]
    assert all(s.strip() for s in summarized), summarized
