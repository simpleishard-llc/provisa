# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9d8362ce-dd8d-48c0-8c9a-2d320d339b4b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Proof that a run on the compiled build ran compiled (REQ-2242, compiled-build.yml).

``python compiled_build_plugin.py BUILD`` imports every module the build ``BUILD``
(scripts/build_sqlglot_compiled.py) lists as compiled, in the environment it was put in, and fails
naming each one Python loaded from its source instead.

As a pytest plugin (``-p compiled_build_plugin``, PROVISA_COMPILED_BUILD naming the build) it fails
a run in which any process, each xdist worker included, held a listed module loaded as Python at
the end of its tests, or in which none held a compiled one.
"""

# Requirements: REQ-2242, REQ-2404

from __future__ import annotations

import importlib
import json
import os
import sys
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path

import pytest

_HELD = pytest.StashKey[list[dict[str, list[str]]]]()


def listed(build: Path) -> list[str]:
    return json.loads((build / "compiled-build.json").read_text())["modules"]


def held(modules: list[str]) -> dict[str, list[str]]:
    """Which of ``modules`` this process holds, by how it loaded each."""
    found: dict[str, list[str]] = {"compiled": [], "python": []}
    for name in modules:
        module = sys.modules.get(name)
        if module is not None:
            compiled = str(module.__file__).endswith(tuple(EXTENSION_SUFFIXES))
            found["compiled" if compiled else "python"].append(name)
    return found


def problems(processes: list[dict[str, list[str]]]) -> list[str]:
    as_python = sorted({name for process in processes for name in process["python"]})
    if as_python:
        return [f"loaded as Python, not compiled: {name}" for name in as_python]
    if not any(process["compiled"] for process in processes):
        return ["no process held a compiled module: nothing here ran on the compiled build"]
    return []


def pytest_configure(config: pytest.Config) -> None:
    config.stash[_HELD] = []


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error) -> None:  # noqa: ARG001 -- xdist's hook names both
    """In the controller: what the worker ``node`` held. One that crashed reports nothing, and
    its test fails."""
    if "compiled_build" in getattr(node, "workeroutput", {}):
        node.config.stash[_HELD].append(node.workeroutput["compiled_build"])


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    config = session.config
    mine = held(listed(Path(os.environ["PROVISA_COMPILED_BUILD"])))
    workeroutput = getattr(config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput["compiled_build"] = mine
        return
    processes = [*config.stash[_HELD], mine]
    found = problems(processes)
    count = max(len(process["compiled"]) for process in processes)
    print(f"\ncompiled build: {len(processes)} processes, up to {count} listed modules compiled")
    for problem in found:
        print(f"::error::{problem}")
    if found:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def main(argv: list[str]) -> int:
    [build] = argv
    modules = listed(Path(build))
    for name in modules:
        importlib.import_module(name)
    process = held(modules)
    found = problems([process])
    print(f"{len(process['compiled'])} of {len(modules)} listed modules are loaded compiled")
    for problem in found:
        print(f"::error::{problem}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
