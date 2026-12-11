# Copyright (c) 2026 Kenneth Stott
# Canary: 2e3e981a-d5f9-469d-b016-1c25a21179ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stand-in for ``cypher_exec._build_label_map`` that does not leak past its test.

The modules in COPYING bind the name at import (``from cypher_exec import _build_label_map``).
One first imported while cypher_exec holds a stand-in keeps that stand-in after the patch is
undone, and every later test on the worker reads it. They are imported here before the patch, so
each binds the real builder; a test that reads one of them patches that module instead."""

from __future__ import annotations

import importlib
from typing import Any

#: Every provisa module that copies ``_build_label_map`` at import
#: (tests/unit/test_label_map_stand_in.py keeps this list equal to the source).
COPYING = (
    "provisa.api.rest.cypher_router",
    "provisa.api.rest.graph_tools_router",
    "provisa.api.rest.sparql_router",
)


def stand_in_label_map(monkeypatch: Any, builder: Any) -> None:
    """Patch ``cypher_exec._build_label_map`` with ``builder`` for the modules that read it at
    call time, after every copying module has bound the real one."""
    for name in COPYING:
        importlib.import_module(name)
    monkeypatch.setattr("provisa.api.rest.cypher_exec._build_label_map", builder)
