# Copyright (c) 2026 Kenneth Stott
# Canary: 3f038833-aab4-4e03-96ee-a4770d577e77
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): a process per demo template and per visitor sandbox, ~40 on the
sandbox VM, so what each one holds is the VM's budget (tests/integration/sandbox_rss.py): a
demo template or sandbox builds no role surface its org's requests do not ask for, and no API process
imports a client library at startup that only one rarely used call needs."""

# Requirements: REQ-2006

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from typing import Any, cast

import pytest

from provisa.api import app as app_module
from provisa.api import app_loaders, rebuild_trace


def _warm_up_step(org_id: str) -> Any:
    steps = app_module._after_answer_steps(  # pyright: ignore[reportPrivateUsage]
        runtime=cast("Any", SimpleNamespace(org_id=org_id, role_build_inputs=None)),
        env="prod",
        announce=False,
        checked={},
        names=None,
        build=cast("Any", None),
    )
    return steps[rebuild_trace.WARM_UP]


@pytest.fixture
def warmed(monkeypatch) -> list[object]:
    calls: list[object] = []

    async def _record(runtime: object, inputs: object, *, build: object, serving: object) -> None:
        calls.append(runtime)

    monkeypatch.setattr(app_loaders, "warm_role_surfaces", _record)
    return calls


async def test_a_supervised_childs_build_warms_no_role(monkeypatch, warmed):
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbxtplweblogs")
    await _warm_up_step("sbxtplweblogs")()
    assert warmed == []


async def test_a_process_serving_every_org_of_its_tier_warms_its_own_orgs_roles_only(
    monkeypatch, warmed
):
    """One process of every demo's template and sandbox held every role's surface of each: the demo
    image's check grew past its machine's memory (Docker Image run 49225080847)."""
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.delenv("PROVISA_SANDBOX_ORG", raising=False)
    for org_id in ("sbxtplweblogs", "sbx0123456789ab"):
        await _warm_up_step(org_id)()
    assert warmed == []
    await _warm_up_step("demoimage")()
    assert len(warmed) == 1


def test_importing_the_export_and_hive_modules_loads_no_snowflake_or_aws_client():
    # A fresh interpreter: this session has imported both libraries already.
    probe = (
        "import sys\n"
        "import provisa.api.metadata_export.snowflake_horizon, provisa.hive.fetch\n"
        "print(sorted(m for m in ('snowflake', 'pandas', 'boto3', 'botocore') if m in sys.modules))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]", done.stdout
