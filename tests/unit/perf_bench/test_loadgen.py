# Copyright (c) 2026 Kenneth Stott
# Canary: edeeecae-d638-46b8-b31e-134e37041275
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The compiled load generator against a server in this process: what it counts, what it refuses,
and that a step's CPU is read over its window. The figures themselves are the Spot VM's."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import contextlib
import itertools
import json
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import loadgen  # noqa: E402
import nested_bench as nb  # noqa: E402

ANSWER = b'{"data":{"rows":[{"id":1}]}}'


@pytest.fixture(scope="module")
def binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return loadgen.build(tmp_path_factory.mktemp("loadgen"))


class _Server:
    def __init__(self, status: int = 200, body: bytes = ANSWER, chunked: bool = False) -> None:
        self.bodies: list[bytes] = []
        self.roles: list[str | None] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                outer.bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
                outer.roles.append(self.headers["X-Role"])
                self.send_response(status)
                if chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in (body[:5], body[5:]):
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, *args: object) -> None: ...

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/graphql"


@pytest.fixture
def server() -> Iterator[_Server]:
    made = _Server()
    yield made
    made.httpd.shutdown()


def _step(binary: Path, url: str, connections: int = 2, expect: int = len(ANSWER), **more):
    ticks = itertools.count(0.0, 0.5)
    return loadgen.step(
        binary,
        url,
        {"query": "{ rows { id } }"},
        {"X-Role": "analyst"},
        connections,
        expect,
        0.05,
        0.3,
        {"product": lambda: next(ticks)},
        **more,
    )


def test_it_counts_the_answers_of_the_window(binary: Path, server: _Server) -> None:
    got = _step(binary, server.url, during=lambda: "held")
    assert got["requests"] > 10 and got["errors"] == 0
    assert got["connections"] == 2
    assert got["during"] == "held"
    assert 0 < got["p50_ms"] <= got["p95_ms"] <= got["p99_ms"]
    assert got["rps"] == pytest.approx(got["requests"] / got["window_s"])
    assert got["cpu_seconds"] == {"product": 0.5}
    assert got["cpu_ms_per_request"]["product"] == pytest.approx(500 / got["requests"])
    assert set(server.roles) == {"analyst"}
    assert {json.loads(b)["query"] for b in server.bodies} == {"{ rows { id } }"}


def test_it_reads_a_chunked_answer(binary: Path) -> None:
    server = _Server(chunked=True)
    got = _step(binary, server.url)
    server.httpd.shutdown()
    assert got["requests"] > 10 and got["errors"] == 0


@pytest.mark.parametrize(
    ("server", "said"),
    [
        (lambda: _Server(status=500), "HTTP 500"),
        (lambda: _Server(body=b'{"errors":[{"message":"no"}]}'), "GraphQL errors"),
        (lambda: _Server(body=ANSWER + b" "), "answer of 29 bytes, the checked one was 28"),
    ],
)
def test_an_answer_that_is_not_the_checked_one_is_an_error(binary: Path, server, said) -> None:
    made = server()
    got = _step(binary, made.url)
    made.httpd.shutdown()
    assert got["requests"] == 0 and got["errors"] > 0
    assert got["error_samples"] == [said]
    assert got["p50_ms"] is None


def test_an_answers_length_is_that_before_its_timings(binary: Path) -> None:
    """REQ-2441: the figures that end an answer change in width; the rows before them do not."""
    made = _Server(body=ANSWER[:-1] + b',"extensions":{"timings":{"prep_ms":0.125}}}')
    asked = {"query": "{ rows { id } }"}, {"X-Role": "analyst"}
    for expect, right in ((len(ANSWER) - 1, True), (len(ANSWER) + 4, False)):
        got = _step(binary, made.url, expect=expect)
        assert (got["errors"] == 0) is right and (got["requests"] > 0) is right, got
    sent = [loadgen.Sent(loadgen.request_bytes(made.url, *asked))]
    _, answers = loadgen.play(binary, made.url, sent, 1, 0.0, 0.2, {}, samples=True)
    made.httpd.shutdown()
    assert {size for _, _, size, _ in answers} == {len(ANSWER) - 1}


def test_two_answers_say_the_same_whatever_their_timings() -> None:
    timed = b',"extensions":{"timings":{"prep_ms":%s}}}'
    one, two = b'{"data":{"a":{"b":1}}' + timed % b"0.1", b'{"data":{"a":{"b" : 1}}' + timed % b"12"
    assert "the same JSON value" in loadgen.Differing(0, one, two).told()
    other = two.replace(b"1}}", b"2}}")
    assert "different JSON values" in loadgen.Differing(0, one, other).told()


def test_the_request_is_the_same_bytes_every_time() -> None:
    made = loadgen.request_bytes("http://127.0.0.1:80/v1/graphql", {"query": "{a}"}, {"r": "x"})
    head, body = made.split(b"\r\n\r\n")
    assert head.startswith(b"POST /v1/graphql HTTP/1.1\r\nHost: 127.0.0.1:80\r\n")
    assert b"\r\nr: x" in head and f"Content-Length: {len(body)}".encode() in head
    assert json.loads(body) == {"query": "{a}"}


def test_a_part_near_all_its_cpus_is_named_as_the_limit() -> None:
    row = {"window_s": 10.0, "cpu_s": 5.0, "cpu_seconds": {"product": 39.0, "postgresql": 36.0}}
    cpus = {"product": 4, "postgresql": 8, "harness": 6}
    assert loadgen.limits(row, cpus) == ["product"]
    assert loadgen.limits(row | {"cpu_s": 58.0}, cpus) == ["product", "harness"]


def test_a_sequence_is_sent_in_order_and_each_answer_is_named_with_its_rows(binary: Path) -> None:
    server = _Server(body=b'{"data":{"rows":[{"id":1},{"id":2},{"other":3}]}}')
    sent = [
        loadgen.Sent(loadgen.request_bytes(server.url, {"query": str(n)}, {}), marker=b'"id"')
        for n in range(5)
    ]
    row, answers = loadgen.play(binary, server.url, sent, 1, 0.0, 1.5, {}, samples=True)
    server.httpd.shutdown()
    played = [int(json.loads(b)["query"]) for b in server.bodies]
    assert played == [n % 5 for n in range(len(played))]
    assert row["errors"] == 0 and len(answers) == row["requests"] > 10
    assert {number for number, *_ in answers} == set(range(5))
    assert {(size, rows) for _, _, size, rows in answers} == {(49, 2)}
    assert all(ms > 0 for _, ms, _, _ in answers)


def test_an_answer_of_another_length_than_the_request_had_before_is_an_error(binary: Path) -> None:
    server = _Server()
    lengths = itertools.chain([ANSWER], itertools.repeat(ANSWER + b" "))
    handler = server.httpd.RequestHandlerClass

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        body = next(lengths)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    handler.do_POST = do_POST  # type: ignore[attr-defined]
    sent = [loadgen.Sent(loadgen.request_bytes(server.url, {"query": "{a}"}, {}))]
    row, _ = loadgen.play(binary, server.url, sent, 1, 0.0, 0.2, {}, samples=True)
    server.httpd.shutdown()
    assert row["requests"] == 1 and row["errors"] > 0


def _alternating(checked: bytes, other: bytes) -> _Server:
    """A server that answers ``checked`` once, and then ``other``."""
    server = _Server()
    answers = itertools.chain([checked], itertools.repeat(other))

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        body = next(answers)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    server.httpd.RequestHandlerClass.do_POST = do_POST  # type: ignore[attr-defined]
    return server


SPACED = b'{"data":{"rows":[{"id" : 1}]}}'


def test_both_answers_that_differ_are_kept_where_asked_for(binary: Path) -> None:
    server = _alternating(ANSWER, SPACED)
    sent = [loadgen.Sent(loadgen.request_bytes(server.url, {"query": "{a}"}, {}), marker=b'"id"')]
    row, answers = loadgen.play(
        binary, server.url, sent, 1, 0.0, 0.2, {}, samples=True, keep_bytes=4096
    )
    server.httpd.shutdown()
    assert row["errors"] > 3 and len(row["differing"]) == 3
    assert set(row["differing"]) == {loadgen.Differing(0, ANSWER, SPACED)}
    # what follows the kept answers is read as it was
    assert [(number, size, rows) for number, _, size, rows in answers] == [(0, len(ANSWER), 1)]
    told = row["differing"][0].told()
    assert "the same JSON value, from byte 22" in told
    assert ANSWER.decode() in told and SPACED.decode() in told


def test_no_more_of_a_kept_answer_is_held_than_asked_for(binary: Path) -> None:
    server = _alternating(ANSWER, SPACED)
    sent = [loadgen.Sent(loadgen.request_bytes(server.url, {"query": "{a}"}, {}))]
    row, _ = loadgen.play(binary, server.url, sent, 1, 0.0, 0.2, {}, keep_bytes=10)
    server.httpd.shutdown()
    assert row["differing"][0] == loadgen.Differing(0, ANSWER[:10], SPACED[:10])
    assert "not both whole JSON" in row["differing"][0].told()


def test_a_warm_up_that_fails_keeps_both_answers_in_files(binary: Path, tmp_path: Path) -> None:
    server = _alternating(ANSWER, SPACED)
    stack = SimpleNamespace(
        out=tmp_path, limit_s=loadgen.LIMIT_S, workers=1, url=lambda _product: server.url
    )
    player = nb.Player(stack, SimpleNamespace(name="lean"), "hasura", binary)  # type: ignore[arg-type]
    player.warm_connections = 1
    sent = [loadgen.Sent(loadgen.request_bytes(server.url, {"query": "{a}"}, {}))]
    _, failed = player._warm_round(sent, 0.2)
    server.httpd.shutdown()
    assert failed is not None and "the same JSON value" in failed["differing"][0]
    held = tmp_path / "warm-up-answers"
    assert failed["answers"][:2] == [
        "0-lean-hasura-0.checked.json",
        "0-lean-hasura-0.answered.json",
    ]
    assert [(held / name).read_bytes() for name in failed["answers"]] == [ANSWER, SPACED] * 3
    json.dumps(failed)  # the part's table holds it


class _Slow(_Server):
    """A server whose every other answer takes ``seconds``."""

    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.httpd.daemon_threads = True
        self.httpd.block_on_close = False
        turn = itertools.count()
        answer = self.httpd.RequestHandlerClass.do_POST  # type: ignore[attr-defined]

        def do_POST(handler) -> None:  # noqa: N802, ANN001
            if next(turn) % 2:
                time.sleep(seconds)
            # the client may have given up and gone
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                answer(handler)

        self.httpd.RequestHandlerClass.do_POST = do_POST  # type: ignore[attr-defined]


def _play(binary: Path, server: _Server, window_s: float, **more: float):
    sent = [loadgen.Sent(loadgen.request_bytes(server.url, {"query": "{a}"}, {}))]
    return loadgen.play(binary, server.url, sent, 1, 0.0, window_s, {}, samples=True, **more)


def test_a_request_past_its_limit_is_a_timeout_and_no_error(binary: Path) -> None:
    server = _Slow(5.0)
    row, answers = _play(binary, server, 1.0, limit_s=0.2, grace_s=0.1)
    server.httpd.shutdown()
    assert row["errors"] == 0 and row["timeouts"] in (3, 4, 5)
    assert row["requests"] == len(answers) >= row["timeouts"]
    assert row["p95_ms"] < 200


def test_a_request_open_at_the_end_of_the_window_is_given_up_and_counts_as_nothing(
    binary: Path,
) -> None:
    server = _Slow(20.0)
    began = time.monotonic()
    row, _ = _play(binary, server, 0.3, limit_s=10.0, grace_s=0.2)
    server.httpd.shutdown()
    assert time.monotonic() - began < 5
    assert (row["requests"], row["errors"], row["timeouts"]) == (1, 0, 0)
