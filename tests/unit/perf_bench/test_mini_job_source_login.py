# Copyright (c) 2026 Kenneth Stott
# Canary: 6d1f0b52-3a7e-4c19-9b0e-5f2a8c7d4e31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The mini benchmark's job generates the source login password per round (REQ-2387)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
JOB = (BENCH / "mini-job.sh").read_text()


def _round_body() -> str:
    m = re.search(r"^round\(\) \{\n(.*?)^\}", JOB, re.S | re.M)
    assert m
    return m.group(1)


def test_job_scripts_parse() -> None:
    subprocess.run(["bash", "-n", str(BENCH / "mini-job.sh")], check=True)
    subprocess.run(["bash", "-n", str(BENCH / "mini.sh")], check=True)


def test_each_round_generates_and_exports_the_password_before_the_harness() -> None:
    body = _round_body()
    gen = body.index("PROVISA_SOURCE_PG_PASSWORD=$(openssl rand")
    exp = body.index("export PROVISA_SOURCE_PG_PASSWORD")
    assert gen < exp < body.index("harness_trial.py")


def test_the_password_has_no_default_value() -> None:
    assert not re.search(r"PROVISA_SOURCE_PG_PASSWORD=\$\{[^}]*:?[-=]", JOB)
    assert not re.search(r"PROVISA_SOURCE_PG_PASSWORD=[\"']?[A-Za-z0-9]", JOB)
