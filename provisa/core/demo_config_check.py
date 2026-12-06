# Copyright (c) 2026 Kenneth Stott
# Canary: a0ae936f-d143-49ad-92ab-457c1fd91a9b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A named demo's config.yaml parsed as a demo open parses it (REQ-2006).

Run where a bundle is checked before it can reach a visitor: scripts/check_demo.py's ``config``
check, scripts/demo_bundle.py push, and the demo image's build (provisa.core.demo_image verify),
which runs inside the image, so this lives in the package rather than under scripts/.
"""

# Requirements: REQ-2006

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

#: A store config.yaml declares whose whole address a variable gives: ``url: ${env:NAME}``.
_ADDRESS_VAR = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def _region_store_addresses(config: dict) -> dict[str, str]:
    """For a demo in regions, each region store's address variable (a store whose ``url`` is just
    ``${env:NAME}``, named by a ``regions`` entry) that this process does not hold -- a regions
    node is given them (packaging/linux/first-launch.sh) -- as an address of the kind its region
    role needs (provisa.core.regions: a cache is Redis, every other role a PostgreSQL server), on
    a host that cannot resolve (``<name>.unset.invalid``). Nothing connects while the config is
    parsed."""
    roles: dict[str, str] = {}
    for region in config.get("regions") or []:
        for role, store in region.items():
            if role not in ("id", "engine") and isinstance(store, str):
                roles[store] = role
    addresses: dict[str, str] = {}
    for store in config.get("stores") or []:
        match = _ADDRESS_VAR.fullmatch(str(store.get("url", "")))
        if not match or store.get("id") not in roles or match.group(1) in os.environ:
            continue
        host = f"{match.group(1).lower()}.unset.invalid"
        if roles[store["id"]] == "cache":
            addresses[match.group(1)] = f"redis://{host}:6379"
        else:
            addresses[match.group(1)] = f"postgresql://{host}/check"
    return addresses


def check_config(home: Path) -> list[str]:
    """``home``'s config.yaml (a checkout's demo directory or an unpacked bundle) parsed as a demo
    open parses its template's seed (provisa.api.demo_templates._demo_config, REQ-2006), under this
    Provisa's ProvisaConfig: a model this Provisa refuses -- a relation_kind it retired (cloud-dev,
    2026-12-05: storefront's bundle still said ``association``) -- fails here, before the bundle is
    published and when it is baked into a demo image (provisa.core.demo_image), never at a
    visitor's open. The stores' data names are the build's
    (store_namespaces); a region store's address only a regions node holds is one that cannot
    resolve (_region_store_addresses). Any other variable the config reads with no default that
    this process does not hold fails the check, as it fails the open."""
    from provisa.api.demo_templates import _demo_config
    from provisa.core.demo_bundles import store_namespaces

    values = store_namespaces(home)
    values.update(_region_store_addresses(yaml.safe_load((home / "config.yaml").read_text()) or {}))
    try:
        _demo_config(f"check-{home.name}", home, values)
    except (ValueError, KeyError) as refused:  # pydantic's ValidationError is a ValueError
        return [f"config.yaml: this Provisa refuses it: {refused}"]
    return []
