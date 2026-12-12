# Copyright (c) 2026 Kenneth Stott
# Canary: 81da9732-b735-4ddd-aba0-f511a1c90aa9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the boot's once-per-launch work is done from (REQ-1900, amended 2026-12-11).

A restart whose inputs are those of the last completed launch skips that work
(``provisa.core.boot_lock``), so everything the work reads is named here: an input left out is a
change a restart would not apply."""

# Requirements: REQ-1900, REQ-2403

from __future__ import annotations

import functools
import hashlib
import os
from pathlib import Path
from typing import Any

import provisa


@functools.cache
def package_fingerprint() -> str:
    """A hash of the installed package's files: the control-plane schema, the built-in seed and
    the code that applies them. The whole package, because the seed is built from modules all over
    it; a release, a patch or an edit is a new fingerprint."""
    root = Path(provisa.__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(f"{path.relative_to(root)}\0{path.stat().st_size}\0".encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _redone_every_launch() -> bool:
    """Whether this deployment has once-per-launch work that is every launch's by its own rule: a
    demo organisation starts as its file says (DEMO ORGANISATIONS ARE THEIR CONFIG, REQ-1919), the
    graphql demo is registered in the background after the launch is recorded, the hosted sandbox
    org's invite and seats are put back, the sandbox tier builds its templates, and an engine this
    deployment provisions has its address recorded after its wake."""
    from provisa.api.sandbox_tier import serves_sandboxes
    from provisa.core import commerce
    from provisa.core.demo import is_demo
    from provisa.federation.k8s_provisioner import provisioning_available

    graphql_demo = os.environ.get("GRAPHQL_DEMO_ENABLED", "").lower() in ("1", "true", "yes")
    return (
        is_demo()
        or graphql_demo
        or serves_sandboxes()
        or commerce.enabled()
        or provisioning_available()
    )


def _identity_provider() -> dict[str, Any] | None:
    """The identity provider the environment names, and whether the config file still lacks
    anything it calls for (a first configuration, or a key to reconcile)."""
    from provisa.api.setup_router import _idp_config_update, _idp_override

    provider = _idp_override()
    if provider is None:
        return None
    return {"provider": provider, "to_write": _idp_config_update(provider) is not None}


def generation_inputs(state: Any, launch: str, config_path: Path) -> dict[str, Any]:
    """Everything the once-per-launch work of the deployment's org is derived from. Where the work
    cannot be another launch's, ``launch`` is itself the input."""
    from provisa.core.config_loader import load_control_plane, read_config_with_includes
    from provisa.core.demo_secrets import declared, launched_directory
    from provisa.core.env_repo import history_started
    from provisa.core.environments import PROD
    from provisa.core.local_install import local_address

    from provisa.federation.engine import configured_engine_endpoint

    always = {
        "package": package_fingerprint(),
        "config": read_config_with_includes(config_path) if config_path.exists() else None,
        "engine": state.federation_engine.name,
    }
    if _redone_every_launch():
        return {**always, "launch": launch}
    return {
        **always,
        "secrets": declared(launched_directory(config_path)),
        "engine_endpoint": configured_engine_endpoint(),
        # Host, port, database, user: what the seed records of the control plane (no password).
        "control_plane": load_control_plane(str(config_path)).tenant_parts()[:4],
        "region": os.environ.get("PROVISA_REGION"),
        "identity_provider": _identity_provider(),
        "local_address": local_address(),
        # REQ-1543: the org's history is on this node's disk, not in the control plane that holds
        # the record. A node without it starts it again.
        "history": True if history_started(state.org_id, PROD) else launch,
    }
