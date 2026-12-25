# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 1c4b88b0-b8f4-4640-b95d-0ff4ed145143
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled load generator (loadgen.rs) and what is read of the product while it runs
(REQ-2396: the restricted-role and scaling tables).

``build`` compiles it with the host's ``rustc``; ``step`` plays one request, and ``play`` a sequence
of them (the nested tables', whose values change), at one concurrency and reads the CPU of the named cgroups as the window begins and ends, so a step's CPU per request is
that of the window's requests alone. The generator runs on the harness's CPUs (it inherits the
affinity of this process) and its own CPU is reported, so a step it limited is marked.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

SOURCE = Path(__file__).resolve().parent / "loadgen.rs"
# A request's limit, and how long after a window one sent in it is still waited for, where a caller
# states neither.
LIMIT_S = 600.0
# A part using this share of its CPUs or more may be what limits a step.
LIMIT_SHARE = 0.9
# How far from its end an answer's closing member is looked for (loadgen.rs, SCAN).
SCAN = 4096


def data_size(body: bytes) -> int:
    """The bytes of an answer before its closing ``extensions`` member, all of them when it has
    none. Provisa ends every answer with the request's phase timings (REQ-2441,
    ``extensions.timings``), whose figures change in width from one request to the next; the
    rows before them do not."""
    at = body.rfind(b',"extensions":', max(0, len(body) - SCAN))
    return len(body) if at < 0 else at


def build(directory: Path) -> Path:
    binary = directory / "loadgen"
    subprocess.run(["rustc", "--edition", "2021", "-O", "-o", str(binary), str(SOURCE)], check=True)
    return binary


def request_bytes(url: str, body: Mapping[str, Any], headers: Mapping[str, str]) -> bytes:
    """The HTTP/1.1 request as it is sent, the same bytes every time."""
    at = urlsplit(url)
    document = json.dumps(dict(body)).encode()
    head = {
        "Host": at.netloc,
        "Content-Type": "application/json",
        "Accept": "*/*",
        "Content-Length": str(len(document)),
        **headers,
    }
    lines = "".join(f"{name}: {value}\r\n" for name, value in head.items())
    return f"POST {at.path} HTTP/1.1\r\n{lines}\r\n".encode() + document


@dataclass(frozen=True)
class Sent:
    """One request of a sequence: its bytes, the length its answer must have before its
    ``extensions`` (``data_size``; 0: any, the first answer's from then on) and the text whose
    occurrences in the answer are its rows."""

    request: bytes
    expect_bytes: int = 0
    marker: bytes = b""


def spec_bytes(
    url: str,
    requests: Sequence[Sent],
    connections: int,
    warmup_s: float,
    window_s: float,
    samples: bool,
    limit_s: float = LIMIT_S,
    grace_s: float = LIMIT_S,
    keep_bytes: int = 0,
) -> bytes:
    head = (
        f"address {urlsplit(url).netloc}\n"
        f"connections {connections}\n"
        f"warmup_ms {round(warmup_s * 1000)}\n"
        f"window_ms {round(window_s * 1000)}\n"
        f"limit_ms {round(limit_s * 1000)}\n"
        f"grace_ms {round(grace_s * 1000)}\n"
        f"samples {int(samples)}\n"
        f"keep_bytes {keep_bytes}\n"
        f"requests {len(requests)}\n"
    ).encode()
    return head + b"".join(
        b"expect_bytes %d\nmarker %d\n%brequest %d\n%b"
        % (s.expect_bytes, len(s.marker), s.marker, len(s.request), s.request)
        for s in requests
    )


def step(
    binary: Path,
    url: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    connections: int,
    expect_bytes: int,
    warmup_s: float,
    window_s: float,
    cpu: Mapping[str, Callable[[], float]],
    during: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """One step of one request: ``play`` with nothing but it, its answer of ``expect_bytes``."""
    sent = [Sent(request_bytes(url, body, headers), expect_bytes)]
    row, _ = play(binary, url, sent, connections, warmup_s, window_s, cpu, during)
    return row


@dataclass(frozen=True)
class Differing:
    """Two answers to one request whose lengths before their ``extensions`` differ, each up to
    its first ``keep_bytes``: the checked one (empty where the caller stated its length and no answer
    had it) and the other."""

    request: int
    checked: bytes
    answered: bytes

    def told(self) -> str:
        """Where the two part, with what stands around it, and whether they say the same, their
        ``extensions`` (each request's own timings) apart."""
        at = next(
            (i for i, (a, b) in enumerate(zip(self.checked, self.answered)) if a != b),
            min(len(self.checked), len(self.answered)),
        )
        around = slice(max(0, at - 40), at + 40)
        try:
            said = [json.loads(body) for body in (self.checked, self.answered)]
        except ValueError:
            alike = "not both whole JSON"
        else:
            for document in said:
                document.pop("extensions", None)
            alike = "the same JSON value" if said[0] == said[1] else "different JSON values"
        checked, answered = (
            b[around].decode(errors="replace") for b in (self.checked, self.answered)
        )
        return f"request {self.request}, {alike}, from byte {at}: {checked!r} and {answered!r}"


def _differing(out: IO[bytes], count: int) -> list[Differing]:
    def number(name: str) -> int:
        said, value = out.readline().decode().split()
        if said != name:
            raise RuntimeError(f"the load generator said {said!r}, not {name!r}")
        return int(value)

    return [
        Differing(number("request"), out.read(number("checked")), out.read(number("answered")))
        for _ in range(count)
    ]


# One answer of a window: the request's number in the sequence, its milliseconds, bytes and rows.
Sample = tuple[int, float, int, int]


def play(
    binary: Path,
    url: str,
    requests: Sequence[Sent],
    connections: int,
    warmup_s: float,
    window_s: float,
    cpu: Mapping[str, Callable[[], float]],
    during: Callable[[], Any] | None = None,
    samples: bool = False,
    limit_s: float = LIMIT_S,
    grace_s: float = LIMIT_S,
    keep_bytes: int = 0,
) -> tuple[dict[str, Any], list[Sample]]:
    """``requests`` in order, over and over, shared by ``connections`` connections: the
    generator's figures, requests a second, and each of ``cpu``'s seconds over the window and
    milliseconds a request, and with ``samples`` every answer of the window. ``during`` is read as
    the window ends, the connections still open. A request with no whole answer ``limit_s`` after it
    was sent has timed out: it is counted in ``timeouts``, and its connection closed. One sent in the
    window and still open at its end counts as nothing, and is given up ``grace_s`` later. With ``keep_bytes``, the
    row's ``differing`` holds a few answers of another length than their request's checked one, each
    with that one (``Differing``); not for a timed window, whose answers it copies."""
    proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(
        spec_bytes(
            url,
            requests,
            connections,
            warmup_s,
            window_s,
            samples,
            limit_s,
            grace_s,
            keep_bytes,
        )
    )
    proc.stdin.close()

    def until(word: str) -> None:
        said = proc.stdout.readline().decode().strip()  # type: ignore[union-attr]
        if said != word:
            raise RuntimeError(f"the load generator said {said!r}, not {word!r}: {proc.wait()}")

    until("open")
    until("measure")
    before = {name: read() for name, read in cpu.items()}
    until("end")
    after = {name: read() for name, read in cpu.items()}
    seen = during() if during is not None else None
    figures = json.loads(proc.stdout.readline())
    figures["differing"] = _differing(proc.stdout, figures["differing"])
    if not keep_bytes:
        del figures["differing"]
    answers = [
        (int(number), int(ns) / 1e6, int(size), int(rows))
        for number, ns, size, rows in (line.split() for line in proc.stdout)
    ]
    if proc.wait() != 0:
        raise RuntimeError(f"the load generator failed with exit code {proc.returncode}")
    answered = figures["requests"] + figures["errors"] + figures["timeouts"]
    used = {name: after[name] - before[name] for name in cpu}
    row = {
        "connections": connections,
        **figures,
        "rps": figures["requests"] / figures["window_s"],
        "cpu_seconds": used,
        "cpu_ms_per_request": {
            name: (s * 1000 / answered if answered else None) for name, s in used.items()
        },
        "during": seen,
    }
    return row, answers


def limits(row: Mapping[str, Any], cpus: Mapping[str, int]) -> list[str]:
    """The parts of ``row`` that used ``LIMIT_SHARE`` of their CPUs or more: the product when it
    is the limit, PostgreSQL or the generator (``harness``) when the step compares them instead."""
    used = {**row["cpu_seconds"], "harness": row["cpu_s"]}
    return [name for name, n in cpus.items() if used[name] >= LIMIT_SHARE * row["window_s"] * n]
