# Copyright (c) 2026 Kenneth Stott
# Canary: 2af91d96-b052-415a-bb12-3efa9e836989
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A published demo's sandbox for a browser to walk its tour in (REQ-2010, REQ-2068).

    python -m tests.integration.demo_tour_tier retail

The ``test`` instance, as the visitor walk starts it: the demo's bundle built from this checkout, a
sandbox tier of its own serving it (a regions tier node for a demo that names regions, else the
plain tier, as on the cloud), and one visitor's sandbox opened on it. Prints
``SANDBOX {"url": ..., "token": ..., "org_id": ...}`` once the sandbox is open, serves until it is
told to stop (SIGTERM or SIGINT), then takes everything down. Used by
provisa-ui/e2e/demo-tour-walk.spec.ts.
"""

# Requirements: REQ-2010, REQ-2068

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from tests.integration.regions_tier import serves_on_regions_tier
from tests.integration.test_sandbox_visitor_walk import (
    _NAMED,
    _bundle,
    _open_sandbox,
    _plain_tier,
    _regions_tier,
)


@contextlib.contextmanager
def _plain_tier_of_its_own(demo: str, bundle: Path, work: Path) -> Iterator[tuple[Any, Path]]:
    """The plain sandbox tier on a control plane of its own, in a PostgreSQL started here: the
    Playwright lane runs no session that exports one, as the integration lanes' does."""
    from tests.embedded_pg import start_local_postgres
    from tests.pg_control_plane import build_template, clone

    postgres = start_local_postgres()
    try:
        plane = clone(postgres, build_template(postgres))
        with _plain_tier(demo, bundle, work, control_plane=plane) as served:
            yield served
    finally:
        postgres.stop()


def _as_published(demo: str, work: Path) -> Path:
    """The directory of named demos ``demo`` is built from: this checkout's, or for one not
    published yet a copy of it saying it is, since a tier serves published demos alone."""
    spec = _NAMED / demo / "demo.yaml"
    unpublished = "\npublished: false\n"
    if unpublished not in spec.read_text():
        return _NAMED
    named = work / "named"
    shutil.copytree(_NAMED / demo, named / demo)
    (named / demo / "demo.yaml").write_text(
        spec.read_text().replace(unpublished, "\npublished: true\n")
    )
    return named


def sandbox_ai_env() -> dict[str, str]:
    """The sandbox AI the demos site's tier names (scripts/deploy-cloud.sh, REQ-2006): OpenRouter,
    its key the node's own OPENROUTER_API_KEY, named and never written. A tour acts with it -- a
    find_terms step starts a scan, which the server refuses with no model for finding terms."""
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise RuntimeError(
            "OPENROUTER_API_KEY is unset: a demo's sandbox reaches its AI with the tier's key, as "
            "the demos site's does (scripts/deploy-cloud.sh)"
        )
    return {
        "PROVISA_SANDBOX_AI_BASE_URL": "https://openrouter.ai/api/v1",
        "PROVISA_SANDBOX_AI_API_KEY": "${env:OPENROUTER_API_KEY}",
    }


def serve(demo: str) -> None:
    tier = _regions_tier if serves_on_regions_tier(_NAMED / demo) else _plain_tier_of_its_own
    # The demos site's tier names its public address (PROVISA_PUBLIC_URL, scripts/deploy-cloud.sh), as
    # every subject's IRI starts with it: unset, the vocabulary a table's panel reads is refused.
    os.environ["PROVISA_PUBLIC_URL"] = "https://demos.provisa.example"
    os.environ.update(sandbox_ai_env())
    with tempfile.TemporaryDirectory(prefix=f"tour-{demo}-") as tmp:
        work = Path(tmp)
        bundle = _bundle(demo, work / "built", _as_published(demo, work))
        version = bundle.name.removeprefix(f"{demo}-").removesuffix(".tar.gz")
        try:
            with tier(demo, bundle, work) as (server, bundles):
                server.demo = demo
                server.directory = bundles / demo / version
                opened = _open_sandbox(server)
                visit = {
                    "url": server.base_url,
                    "token": opened["token"],
                    "org_id": opened["org_id"],
                }
                print(f"SANDBOX {json.dumps(visit)}", flush=True)
                try:
                    while True:
                        signal.pause()
                finally:
                    print(server.dump_stderr_debug()[-20000:], file=sys.stderr)
        finally:
            subprocess.run(
                ["docker", "compose", "-p", f"provisa-demo-{demo}-{version}", "down", "-v"],
                check=False,
            )


if __name__ == "__main__":
    # A stop, whenever it comes, unwinds what has been started so far.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    serve(sys.argv[1])
