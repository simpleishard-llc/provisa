# Copyright (c) 2026 Kenneth Stott
# Canary: 2289abc8-19cb-4d0d-9cea-0a234018f8ac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Loading the models loads no request deadline (REQ-1882).

Every process that reads a config loads ``provisa.core.models``, the data quality worker among them.
The models took a source's default pool size from the pool itself, which brought the request
deadline with it: anyio, and a patch of the process's import machinery."""

# Requirements: REQ-1882

from __future__ import annotations

import subprocess
import sys

import pytest

pytestmark = [pytest.mark.unit]

# In a process of its own: this one has imported them already.
_LOADED = """
import sys
import provisa.core.models
held = ("anyio", "provisa.core.request_deadline", "provisa.core.sync_pool")
print(sorted(name for name in held if name in sys.modules))
"""


def test_the_models_load_without_the_request_deadline():
    ran = subprocess.run([sys.executable, "-c", _LOADED], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "[]"
