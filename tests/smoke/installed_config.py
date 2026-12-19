# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b2a1e-9c4d-4e7a-8b15-6d2e0c9a7f41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The installed-host smoke configuration (REQ-1989, REQ-2269)."""

from __future__ import annotations

from pathlib import Path

import yaml

from provisa.core.config_loader import _merge_fragment, own_overrides

REPO = Path(__file__).resolve().parents[2]
CONFIG = "tests/smoke/smoke.yaml"


def installed_files_dir(data_dir: Path) -> Path:
    """The install's files directory: scripts/install-host.sh mounts it into the Trino container at
    this same path, so a file source Provisa names under it is one Trino reads."""
    return data_dir / "files"


def installed_smoke_config(installed: dict) -> dict:
    """The smoke configuration as one file, on the engine the install's provisa.yaml names.

    smoke.yaml includes the demo's file, which names duckdb; an include never overrides a scalar
    the including file sets (REQ-1669), so the engine cannot be added to smoke.yaml. The install's
    own configuration selects the engine (REQ-2269): its federation_engine keys replace the demo's
    here, and the demo's file is then merged into the smoke file by the loader's own rule.
    """
    engine = {k: v for k, v in installed.items() if k.startswith("federation_engine")}
    assert engine.get("federation_engine"), installed
    smoke_path = REPO / CONFIG
    smoke = yaml.safe_load(smoke_path.read_text())
    overrides = own_overrides(smoke)
    for include in smoke.pop("includes"):
        fragment_path = (smoke_path.parent / include).resolve()
        fragment = yaml.safe_load(fragment_path.read_text())
        assert "includes" not in fragment, f"{fragment_path} includes further files"
        fragment = {k: v for k, v in fragment.items() if not k.startswith("federation_engine")}
        _merge_fragment(smoke, fragment, fragment_path, overrides)
    assert not any(k.startswith("federation_engine") for k in smoke), smoke_path
    return {**smoke, **engine}


def write_installed_smoke_config(root: Path, installed: dict) -> Path:
    """Write :func:`installed_smoke_config` under ``root`` at smoke.yaml's own relative path, with
    no includes; returns its path."""
    path = root / CONFIG
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(installed_smoke_config(installed), sort_keys=False))
    return path


def _tests_imports(module: Path) -> set[str]:
    """The ``tests`` modules ``module`` imports, by dotted name."""
    import ast

    names: set[str] = set()
    for node in ast.walk(ast.parse(module.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return {n for n in names if n == "tests" or n.startswith("tests.")}


def stage_mcp_pin(root: Path) -> None:
    """Copy tests/integration/mcp_pin.py under ``root`` at its own relative path, with every
    ``tests`` module it imports and their packages' ``__init__.py``, for the installed Python
    to import as ``tests.integration.mcp_pin`` with ``root`` on its path: the install has no
    checkout, so a module the copy imports that is not staged beside it fails to import."""
    import shutil

    pending = ["tests.integration.mcp_pin"]
    staged: set[str] = set()
    while pending:
        name = pending.pop()
        if name in staged:
            continue
        staged.add(name)
        parts = name.split(".")
        module = REPO.joinpath(*parts)
        source = module / "__init__.py" if module.is_dir() else module.with_suffix(".py")
        copies = [Path(*parts[:depth]) / "__init__.py" for depth in range(1, len(parts))]
        for relative in [*copies, source.relative_to(REPO)]:
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / relative, root / relative)
            (root / relative).chmod(0o644)
        pending.extend(_tests_imports(source))
