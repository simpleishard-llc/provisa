# Copyright (c) 2026 Kenneth Stott
# Canary: 2af91d96-b052-415a-bb12-3efa9e836989
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A regions demo's sandbox for a browser to walk its tour in (REQ-2010, REQ-2068).

    python -m tests.integration.demo_tour_tier retail

The ``test`` instance, as the visitor walk starts it: the demo's bundle built from this checkout, a
regions tier node of its own serving it, and one visitor's sandbox opened on it. Prints
``SANDBOX {"url": ..., "token": ..., "org_id": ...}`` once the sandbox is open, serves until it is
told to stop (SIGTERM or SIGINT), then takes everything down. Used by
provisa-ui/e2e/demo-tour-walk.spec.ts.
"""

# Requirements: REQ-2010, REQ-2068

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from tests.integration.regions_tier import serves_on_regions_tier
from tests.integration.test_sandbox_visitor_walk import (
    _NAMED,
    _bundle,
    _open_sandbox,
    _regions_tier,
)


def serve(demo: str) -> None:
    if not serves_on_regions_tier(_NAMED / demo):
        raise SystemExit(f"{demo} names no regions: it is not served by the regions tier")
    # The demos site's tier names its public address (PROVISA_PUBLIC_URL, scripts/deploy-cloud.sh), as
    # every subject's IRI starts with it: unset, the vocabulary a table's panel reads is refused.
    os.environ["PROVISA_PUBLIC_URL"] = "https://demos.provisa.example"
    with tempfile.TemporaryDirectory(prefix=f"tour-{demo}-") as tmp:
        work = Path(tmp)
        bundle = _bundle(demo, work / "built")
        version = bundle.name.removeprefix(f"{demo}-").removesuffix(".tar.gz")
        try:
            with _regions_tier(demo, bundle, work) as (server, bundles):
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
