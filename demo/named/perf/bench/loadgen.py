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

``build`` compiles it with the host's ``rustc``; ``step`` plays one request at one concurrency and
reads the CPU of the named cgroups as the window begins and ends, so a step's CPU per request is
that of the window's requests alone. The generator runs on the harness's CPUs (it inherits the
affinity of this process) and its own CPU is reported, so a step it limited is marked.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SOURCE = Path(__file__).resolve().parent / "loadgen.rs"
# A part using this share of its CPUs or more may be what limits a step.
LIMIT_SHARE = 0.9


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


def spec_bytes(
    url: str,
    request: bytes,
    connections: int,
    warmup_s: float,
    window_s: float,
    expect_bytes: int,
) -> bytes:
    return (
        f"address {urlsplit(url).netloc}\n"
        f"connections {connections}\n"
        f"warmup_ms {round(warmup_s * 1000)}\n"
        f"window_ms {round(window_s * 1000)}\n"
        f"expect_bytes {expect_bytes}\n"
        f"request {len(request)}\n"
    ).encode() + request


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
    """One step: the generator's figures, requests a second, and each of ``cpu``'s seconds over
    the window and milliseconds a request. ``during`` is read as the window ends, the
    connections still open."""
    proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert proc.stdin is not None and proc.stdout is not None
    request = request_bytes(url, body, headers)
    proc.stdin.write(spec_bytes(url, request, connections, warmup_s, window_s, expect_bytes))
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
    figures = json.loads(proc.stdout.read())
    if proc.wait() != 0:
        raise RuntimeError(f"the load generator failed with exit code {proc.returncode}")
    answered = figures["requests"] + figures["errors"]
    used = {name: after[name] - before[name] for name in cpu}
    return {
        "connections": connections,
        **figures,
        "rps": figures["requests"] / figures["window_s"],
        "cpu_seconds": used,
        "cpu_ms_per_request": {
            name: (s * 1000 / answered if answered else None) for name, s in used.items()
        },
        "during": seen,
    }


def limits(row: Mapping[str, Any], cpus: Mapping[str, int]) -> list[str]:
    """The parts of ``row`` that used ``LIMIT_SHARE`` of their CPUs or more: the product when it
    is the limit, PostgreSQL or the generator (``harness``) when the step compares them instead."""
    used = {**row["cpu_seconds"], "harness": row["cpu_s"]}
    return [name for name, n in cpus.items() if used[name] >= LIMIT_SHARE * row["window_s"] * n]
