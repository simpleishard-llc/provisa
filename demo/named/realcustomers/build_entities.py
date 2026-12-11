# Copyright (c) 2026 Kenneth Stott
# Canary: 208eeac8-3de6-4e14-87a0-0cb4c464f47b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The realcustomers demo's setup client (setup.yaml; scripts/run_demo_setup.py runs it against the
server the setup is run on): builds the customer and document entities, then the entity graph's
edges (the GLEIF parents' CHILD_OF hierarchy between customers).

Each entity is the entity block of its term in config.yaml (REQ-2281, amended 2026-12-03: an entity
is a property of its term), written into the store as the config loads; this client asks the server
to build each one and checks it built. An entity's own refresh builds its hub and links; the edges
between hub rows are the entity graph's, refreshed once every entity is built.

Environment: PROVISA_URL (the server, from run_demo_setup.py).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import yaml

URL = os.environ["PROVISA_URL"]
ADMIN = {"X-Provisa-Role": "org_admin"}
CONFIG = Path(__file__).resolve().parent / "config.yaml"


def entities(config: Path = CONFIG) -> list[str]:
    """The name of each term config.yaml declares an entity block on, in its order."""
    terms = yaml.safe_load(config.read_text())["glossary_terms"]
    return [t["name"] for t in terms if t.get("entity") is not None]


def _ok(response: httpx.Response, what: str) -> dict:
    if response.status_code != 200:
        raise SystemExit(f"{what}: HTTP {response.status_code}: {response.text}")
    return response.json()


def build(client: httpx.Client, entity: str) -> None:
    built = _ok(client.post(f"/admin/entities/{entity}/refresh"), f"refresh {entity}")
    if built["scan"]["state"] != "built":
        raise SystemExit(f"refresh {entity}: {built}")
    print(f"entity {entity}: built", flush=True)


def build_edges(client: httpx.Client) -> None:
    built = _ok(client.post("/admin/entity-graph/refresh"), "refresh the entity graph")
    if built["scan"]["state"] != "built":
        raise SystemExit(f"refresh the entity graph: {built}")
    print(f"entity edges: built in {', '.join(built['scan']['domains'])}", flush=True)


def main() -> int:
    with httpx.Client(base_url=URL, headers=ADMIN, timeout=600) as client:
        for entity in entities():
            build(client, entity)
        build_edges(client)
    return 0


if __name__ == "__main__":
    sys.exit(main())
