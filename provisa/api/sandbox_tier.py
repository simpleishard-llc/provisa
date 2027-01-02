# Copyright (c) 2026 Kenneth Stott
# Canary: 20667f3c-7d46-446c-9a72-d68b9a8d0c5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which process serves a sandbox org (REQ-2006).

A demo sandbox is an org of its own, on an in-process DuckDB engine pinned to a file in the org's
folder (REQ-1992). Exactly one process may ever open that file, and every request for the sandbox
must reach that process: a DuckDB file is locked by the process that opens it, and the deployment's
API runs several uvicorn workers that share one listening socket, so the kernel, not Provisa, picks
which worker answers. The sandboxes therefore have a tier of their own: one single-worker process
(``PROVISA_SANDBOX_TIER=true``), reached through the UI server by the org's host (ui_server.py).

The tier is named by the org id. A sandbox's id begins ``sbx`` and a demo's template org's begins
``sbxtpl``; an ordinary org may not take either prefix (orgs_router._validate_new_org_id). Each
process builds runtimes for its own tier's orgs only (app._build_org_runtime), so a request that
reaches the other tier is refused by name rather than opening the file a second time.

(Amended 2026-11-30.) Within the tier each template and each sandbox has a process of its own,
started by the sandbox machine's supervisor (provisa/sandbox_supervisor.py) with
``PROVISA_SANDBOX_ORG`` naming its org. Such a process builds that org's runtime alone, so no
other process opens its DuckDB file and no other org's work shares its interpreter.
"""

# Requirements: REQ-2006, REQ-1992, REQ-1309

from __future__ import annotations

import re
import secrets

from provisa.api.errors import ApiError
from provisa.core.org_ids import (
    SANDBOX_PREFIX,
    TEMPLATE_PREFIX,
    is_demo_sandbox,
    is_sandbox_tier_org,
    is_template_org,
)

__all__ = [
    "SANDBOX_ENGINE_KIND",
    "SANDBOX_PREFIX",
    "TEMPLATE_PREFIX",
    "is_demo_sandbox",
    "is_minted_sandbox",
    "is_sandbox_tier_org",
    "is_template_org",
    "is_this_nodes_sandbox",
    "new_sandbox_org_id",
    "own_org",
    "require_this_tier",
    "serves_sandboxes",
    "template_org_id",
]


#: The engine every demo sandbox and demo template runs on, whatever the deployment's orgs run on
#: (app._build_org_runtime): what decides which of a demo's tables are read from a replica.
SANDBOX_ENGINE_KIND = "duckdb"


def template_org_id(demo: str) -> str:
    """The template org of the named demo ``demo`` (demo/named/<demo>/)."""
    return f"{TEMPLATE_PREFIX}{demo}"


#: The demo a visitor sandbox's own process is started for, named by its supervisor: started ahead
#: of its open, the sandbox has no record in the control plane yet. Empty: the process was started
#: for whichever demo is opened next (sandbox_supervisor.Supervisor.keep_next), which its open names.
SANDBOX_DEMO_ENV = "PROVISA_SANDBOX_DEMO"


def new_sandbox_org_id() -> str:
    """A fresh sandbox org id: ``sbx`` and 12 random hex digits (``t`` is not one, so a sandbox's
    id never begins as a template's) -- on the regions sandbox tier (REQ-2068) ``sbxr``, this
    node's region and them, so the UI server routes it to this node by its id."""
    from provisa.api.demo_region_seed import here, regional
    from provisa.core.org_ids import REGIONS_SANDBOX_PREFIX, SANDBOX_HEX_DIGITS

    prefix = f"{REGIONS_SANDBOX_PREFIX}{here()}" if regional() else SANDBOX_PREFIX
    return f"{prefix}{secrets.token_hex(SANDBOX_HEX_DIGITS // 2)}"


#: The id of a sandbox as it is minted (new_sandbox_org_id), its region's on the regions tier; a tier's
#: own deployment org (sbxrtier) and a template are named, not minted, and are no node's alone.
_MINTED = re.compile(r"sbx(r[a-z]+)?[0-9a-f]{12}")


def is_minted_sandbox(org_id: str) -> bool:
    """Whether ``org_id`` is a sandbox's id as :func:`new_sandbox_org_id` mints them."""
    return _MINTED.fullmatch(org_id) is not None


def is_this_nodes_sandbox(org_id: str) -> bool:
    """Whether sandbox ``org_id`` is this node's to serve and reap: on the regions sandbox tier,
    one this node's region minted (REQ-2068); on the other tier, any that is not the regions
    tier's."""
    from provisa.api.demo_region_seed import here, regional
    from provisa.core.org_ids import is_regions_sandbox, regions_sandbox_region

    if regional():
        return regions_sandbox_region(org_id) == here()
    return not is_regions_sandbox(org_id)


def serves_sandboxes() -> bool:
    """Whether this process is the sandbox tier. Set by the deployment (the control plane's
    provisa-sandbox service, packaging/linux/first-launch.sh), never per request."""
    from provisa.core.org_ids import serves_sandbox_tier

    return serves_sandbox_tier()


def own_org() -> str | None:
    """The one org this process serves, when the sandbox supervisor started it for one
    (``PROVISA_SANDBOX_ORG``, REQ-2006 amended 2026-11-30); None for a process serving its tier's
    orgs. Set by the supervisor, never per request."""
    import os

    org = os.environ.get("PROVISA_SANDBOX_ORG")
    if org is None:
        return None
    if not is_sandbox_tier_org(org):
        raise ValueError(f"PROVISA_SANDBOX_ORG must name a sandbox-tier org, got {org!r}")
    if not serves_sandboxes():
        raise ValueError("PROVISA_SANDBOX_ORG is set on a process that is not the sandbox tier")
    return org


def require_this_tier(org_id: str) -> None:
    """Refuse to serve ``org_id`` here when it belongs to the other tier, or, in a process of one
    org's own (:func:`own_org`), when it is any other org.

    421 Misdirected Request: the request was well formed and the org exists, but this process does
    not serve it -- a sandbox opened here would be its DuckDB file opened by a second process."""
    own = own_org()
    if own is not None and org_id != own:
        raise ApiError(
            421,
            "sandbox.wrong_process",
            f"Org {org_id!r} is served by its own process of the sandbox tier, not {own!r}'s",
            org=org_id,
        )
    sandbox = is_sandbox_tier_org(org_id)
    if sandbox == serves_sandboxes():
        if sandbox and _MINTED.fullmatch(org_id) and not is_this_nodes_sandbox(org_id):
            # REQ-2068: each sandbox's file and stores are one node's, and the demos each serves
            # are its own: built elsewhere it failed as an unpublished demo, and answered 500.
            raise ApiError(
                421,
                "sandbox.wrong_tier",
                f"Demo sandbox {org_id!r} is served by another node of the sandbox tier",
                org=org_id,
            )
        return
    raise ApiError(
        421,
        "sandbox.wrong_tier",
        (
            f"Org {org_id!r} is a demo sandbox, served by the sandbox tier only"
            if sandbox
            else f"Org {org_id!r} is not a demo sandbox; this process serves demo sandboxes only"
        ),
        org=org_id,
    )
