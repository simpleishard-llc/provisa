# Copyright (c) 2026 Kenneth Stott
# Canary: b2b386bb-27c9-4c49-b2e7-58a8a8f0a9d2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a server that crashes in native code says where. Docker Image run 49215650220: the
demo tier ended while it opened a demo, and its log stopped with nothing to say why."""

# Requirements: REQ-2006

from __future__ import annotations

import signal
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_MAIN = Path(__file__).resolve().parents[2] / "main.py"

#: main.py as the server runs it, its app stood in for, then a read of address 0 in native code.
_CRASH = f"""
import ctypes, runpy, sys, types
app = types.ModuleType("provisa.api.app")
app.create_app = lambda: None
sys.modules["provisa.api.app"] = app
runpy.run_path({str(_MAIN)!r})
def reads_freed_memory():
    ctypes.string_at(0)
reads_freed_memory()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX signal's exit code")
def test_a_native_crash_writes_the_threads_stacks():
    crashed = subprocess.run(
        [sys.executable, "-c", _CRASH], capture_output=True, text=True, timeout=120, check=False
    )
    assert crashed.returncode == -signal.SIGSEGV, crashed.stderr
    assert "Segmentation fault" in crashed.stderr
    assert "reads_freed_memory" in crashed.stderr
