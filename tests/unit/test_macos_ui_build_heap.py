# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9c8d7753-3aa4-47ff-bb82-3c4a9d221d51
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The macOS installer's UI build runs with an explicit Node heap.

`npm run build` is `tsc -b && vite build`. On the macos-15-arm64 runner (7 GB RAM) Node's
default heap is about 2040 MB; the 519 release's UI type check needs about 2.2 GB
(measured: `tsc -b` aborts at --max-old-space-size=2040 and passes at 2200), so the
Core and Container DMG legs of build run 50323350826 died with "JavaScript heap out of
memory" (exit 134). Linux runners pass because their default heap is about 4 GB.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "packaging" / "macos" / "build-dmg.sh"

# The heap must clear the measured 2.2 GB need with room for growth.
_MIN_HEAP_MB = 4096


def _build_ui_body() -> str:
    text = _SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"^build_ui\(\) \{\n(.*?)^\}", text, re.MULTILINE | re.DOTALL)
    assert match, "build-dmg.sh defines build_ui()"
    return match.group(1)


def test_ui_build_sets_node_heap() -> None:
    body = _build_ui_body()
    build_lines = [
        line
        for line in body.splitlines()
        if "npm run build" in line and not line.lstrip().startswith("#")
    ]
    assert build_lines, "build_ui runs npm run build"
    for line in build_lines:
        heap = re.search(r"NODE_OPTIONS=\"?--max-old-space-size=(\d+)", line)
        assert heap, f"npm run build runs without an explicit Node heap: {line.strip()}"
        assert int(heap.group(1)) >= _MIN_HEAP_MB, line.strip()
