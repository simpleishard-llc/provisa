# Copyright (c) 2026 Kenneth Stott
# Canary: 4cd39cb1-ecc7-4db7-99cc-53f595189542
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stand-in label map ends with its test: a module that copies ``_build_label_map`` and is first
imported under the stand-in still reads the real builder once the patch is undone."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

from tests.unit.label_map_stand_in import COPYING

ROOT = Path(__file__).resolve().parents[2]

# A fresh interpreter, so no copying module is imported before the stand-in is applied.
_PROBE = """
import importlib, json
from _pytest.monkeypatch import MonkeyPatch
from provisa.api.rest import cypher_exec
from tests.unit.label_map_stand_in import COPYING, stand_in_label_map

real = cypher_exec._build_label_map
mp = MonkeyPatch()
stand_in_label_map(mp, lambda *_a: "stand-in")
for name in COPYING:  # first imported under the patch, as create_app() or a string setattr does
    importlib.import_module(name)
mp.undo()
print(json.dumps({
    name: importlib.import_module(name)._build_label_map is real for name in COPYING
} | {"cypher_exec": cypher_exec._build_label_map is real}))
"""


def test_copying_modules_read_the_real_label_map_after_the_stand_in():
    done = subprocess.run(
        [sys.executable, "-c", _PROBE], cwd=ROOT, capture_output=True, text=True, timeout=300
    )
    assert done.returncode == 0, done.stderr
    real = json.loads(done.stdout.strip().splitlines()[-1])
    assert real == {name: True for name in (*COPYING, "cypher_exec")}


def _copies(path: Path) -> bool:
    """Whether ``path`` binds ``_build_label_map`` from cypher_exec at module level."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "provisa.api.rest.cypher_exec"
        and any(alias.name == "_build_label_map" for alias in node.names)
        for node in tree.body
    )


def test_copying_lists_every_module_that_binds_the_builder_at_import():
    found = {
        ".".join(path.relative_to(ROOT).with_suffix("").parts)
        for path in (ROOT / "provisa").rglob("*.py")
        if "_build_label_map" in path.read_text(encoding="utf-8") and _copies(path)
    }
    assert found == set(COPYING)
