# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1d2c84-93ab-4e57-b0d8-2a7e5c41f9b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403 cold start: with OTEL_SDK_DISABLED=true, setup_otel imports no instrumentation.

The SDK's providers hand out no-op tracers when it is disabled, so an instrumentor would only
patch libraries to record spans nobody keeps; importing them (FastAPI, httpx, pymongo, gRPC,
Redis) cost about 0.6 s of every start. Each case runs in a fresh interpreter, because the unit
session may already hold the instrumentation modules.
"""

# Requirements: REQ-2403, REQ-1432

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]

_PROBE = """
import json, sys
from fastapi import FastAPI
from provisa.api import otel_setup
otel_setup.setup_otel(FastAPI())
print(json.dumps(sorted(m for m in sys.modules if m.startswith("opentelemetry.instrumentation"))))
"""


def _instrumentation_after_setup(sdk_disabled: str) -> list[str]:
    env = {**os.environ, "OTEL_SDK_DISABLED": sdk_disabled}
    env.pop("OTEL_EXPORTER_OTLP_ENDPOINT", None)
    out = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_sdk_disabled_imports_no_instrumentation():
    assert _instrumentation_after_setup("true") == []


def test_sdk_enabled_still_instruments_the_http_api():
    assert "opentelemetry.instrumentation.fastapi" in _instrumentation_after_setup("false")
