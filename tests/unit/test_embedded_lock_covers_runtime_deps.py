# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8e1f52-9a47-4b0d-b6e2-71d5a0c94f38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The airgap mirror lock pins every runtime dependency of ``provisa[embedded]`` (REQ-1130).

packaging/pypi/requirements-embedded.lock is what an airgapped mirror seeds from, so a runtime
dependency missing from it is a package the mirror never holds and ``pip install provisa[embedded]``
fails offline. python-pptx became a runtime dependency (the reference library reads slides) while the
lock still lacked it. Every name in pyproject.toml's dependencies and its embedded extra, with the
extras it names of provisa itself, is pinned in the lock, at uv.lock's version: the mirror seeds the
set CI tests and the packagers ship (scripts/relock_embedded_mirror.py regenerates it so).
provisa-notebook is the one exception: built from this repository, it has no hash to pin, and
packaging/pypi/MIRROR-CHECKLIST.md seeds it from PyPI at provisa's own version.
"""

# Requirements: REQ-1130

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

_ROOT = Path(__file__).resolve().parents[2]
_LOCK = _ROOT / "packaging/pypi/requirements-embedded.lock"
#: Seeded beside the lock, at provisa's version (MIRROR-CHECKLIST.md): it is built from this repo.
_SEEDED_SEPARATELY = {"provisa-notebook"}


def _runtime_requirements() -> list[Requirement]:
    """pyproject's dependencies and the embedded extra, each self-reference expanded to its extras."""
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    own = canonicalize_name(project["name"])
    pending = [Requirement(d) for d in project["dependencies"] + extras["embedded"]]
    seen_extras = {"embedded"}
    found: list[Requirement] = []
    while pending:
        req = pending.pop()
        if canonicalize_name(req.name) != own:
            found.append(req)
            continue
        for extra in sorted(req.extras - seen_extras):
            seen_extras.add(extra)
            pending.extend(Requirement(d) for d in extras[extra])
    return found


def _lock_pins() -> list[tuple[str, str]]:
    text = _LOCK.read_text(encoding="utf-8")
    return [
        (canonicalize_name(n), v)
        for n, v in re.findall(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", text, re.M)
    ]


def _locked_names() -> set[str]:
    return {n for n, _ in _lock_pins()} | _SEEDED_SEPARATELY


def test_the_embedded_lock_pins_every_runtime_dependency():
    locked = _locked_names()
    missing = sorted(
        str(r) for r in _runtime_requirements() if canonicalize_name(r.name) not in locked
    )
    assert not missing, f"{_LOCK.relative_to(_ROOT)} lacks runtime dependencies: {missing}"


def test_the_self_reference_expands_to_the_vector_extra():
    names = {canonicalize_name(r.name) for r in _runtime_requirements()}
    assert {"sentence-transformers", "torch", "fakeredis"} <= names
    assert "provisa" not in names


def test_the_embedded_lock_pins_uv_locks_versions():
    uv_lock = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))
    tested: dict[str, set[str]] = {}
    for package in uv_lock["package"]:
        tested.setdefault(canonicalize_name(package["name"]), set()).add(package["version"])
    drifted = sorted(
        f"{name}=={version} (uv.lock: {sorted(tested[name]) if name in tested else 'absent'})"
        for name, version in _lock_pins()
        if name not in tested or version not in tested[name]
    )
    assert not drifted, f"{_LOCK.relative_to(_ROOT)} drifts from uv.lock: {drifted}"


def test_the_embedded_lock_holds_only_hash_pinned_packages():
    # The mirror seed downloads the lock with --require-hashes, which refuses a local path.
    assert not re.search(r"^-e ", _LOCK.read_text(encoding="utf-8"), re.M)
    assert _SEEDED_SEPARATELY <= {canonicalize_name(r.name) for r in _runtime_requirements()}
