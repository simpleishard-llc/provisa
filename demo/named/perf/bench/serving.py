# Copyright (c) 2026 Kenneth Stott
# Canary: 79a3d351-6bec-4116-975b-8509f709b2d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Who answered Provisa's requests, read from its worker processes (REQ-2396, REQ-2404): the
compiled path, a plan kept in Python, or a request that compiled. Each worker runs the probe in
``server_probe/`` and is asked over its socket; the counts of a window are two readings' difference.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import os
import socket
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

PROBE = Path(__file__).resolve().parent / "server_probe"
COUNTS = ("rust", "python", "python_compiled", "keep_compiles")
REASONS = ("compiled_for", "not_kept")


def environment(directory: Path, env: Mapping[str, str] = os.environ) -> dict[str, str]:
    """What the server is started with for its workers to run the probe."""
    paths = [str(PROBE), *filter(None, [env.get("PYTHONPATH")])]
    return {"PYTHONPATH": os.pathsep.join(paths), "PROVISA_BENCH_PROBE": str(directory)}


def ask(path: Path, word: str) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(120)
        s.connect(str(path))
        s.sendall(word.encode())
        s.shutdown(socket.SHUT_WR)
        return json.loads(b"".join(iter(lambda: s.recv(1 << 16), b"")))


class Workers:
    """The probes of the server's workers, armed. The directory may hold the sockets of processes
    that are gone, and of the server's others (its supervisor), which serve nothing."""

    def __init__(self, directory: Path, pids: Iterable[int], expected: int) -> None:
        sockets = [directory / f"{pid}.sock" for pid in sorted(pids)]
        self._paths = [p for p in sockets if p.exists() and ask(p, "arm")["armed"]]
        if len(self._paths) != expected:
            raise RuntimeError(
                f"{len(self._paths)} of the server's {expected} workers answer the probe in "
                f"{directory} (of {[p.name for p in sockets]})"
            )

    def read(self) -> dict[str, Any]:
        total: dict[str, Any] = {c: 0 for c in COUNTS} | {r: Counter() for r in REASONS}
        for path in self._paths:
            got = ask(path, "read")
            for c in COUNTS:
                total[c] += got[c]
            for r in REASONS:
                total[r].update(got[r])
        return total


def between(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """The requests of a window by who answered them, and why any was compiled or not kept."""
    n = {c: after[c] - before[c] for c in COUNTS}
    gained = {r: after[r] - before[r] for r in REASONS}
    return {
        "rust": n["rust"],
        "python_kept": n["python"] - n["python_compiled"],
        "compiled": n["python_compiled"],
        "keep_compiles": n["keep_compiles"],
        **{r: dict(gained[r].most_common(20)) for r in REASONS},
    }


def said(window: Mapping[str, Any]) -> str:
    """One word for a window: the part that answered nearly all of it, else each part's share."""
    parts = {"Rust": "rust", "Python, kept plan": "python_kept", "compiled": "compiled"}
    total = sum(window[k] for k in parts.values())
    if total == 0:
        return "no request"
    shares = {name: window[k] / total for name, k in parts.items()}
    for name, share in shares.items():
        if share >= 0.999:
            return name
    return ", ".join(f"{name} {share:.1%}" for name, share in shares.items() if share)
