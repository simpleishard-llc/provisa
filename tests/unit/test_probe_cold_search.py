# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0c1e7a-6f0d-4f7e-9a53-2f6f7f6f1a01
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Temporary: what a process's first text search costs beside the search, on this machine."""

import os
import subprocess
import sys
import time

import pytest

from provisa.pgwire.client_statement import ClientStatement
from provisa.vector import text_runtime
from tests.unit.test_text_search_streams import QUESTION, _limit, databases, state  # noqa: F401


@pytest.mark.skipif("PROBE_INNER" not in os.environ, reason="run by the test below")
async def test_inner(databases, state, monkeypatch):  # noqa: F811
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    out = []
    asked = text_runtime._asked

    async def timed(*a, **k):
        began = time.monotonic()
        found = await asked(*a, **k)
        out.append(f"dictionary and scope {time.monotonic() - began:.2f}s")
        return found

    monkeypatch.setattr(text_runtime, "_asked", timed)
    _limit(monkeypatch, 1)
    for _ in range(2):
        modules, began = len(sys.modules), time.monotonic()
        await maybe_invoke_registered_function(
            ClientStatement(f"select * from provisa.search_text('{QUESTION}')"), "analyst", state
        )
        out.append(
            f"whole call {time.monotonic() - began:.2f}s, {len(sys.modules) - modules} imports"
        )
    raise AssertionError("PROBE " + "; ".join(out))


def test_cold():
    ran = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--no-cov",
            "-q",
            "-p",
            "no:xdist",
            f"{__file__}::test_inner",
        ],
        env={**os.environ, "PROBE_INNER": "1"},
        capture_output=True,
        text=True,
    )
    raise AssertionError([line for line in ran.stdout.splitlines() if "PROBE" in line])
