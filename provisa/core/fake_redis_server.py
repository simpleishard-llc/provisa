# Copyright (c) 2026 Kenneth Stott
# Canary: 63a49cca-4099-4a71-8e5d-988b44c22f39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A fakeredis server of its own process, for the runs that start throwaway region nodes (REQ-2068):
a demo in regions names a cache store by URL (``stores: cache``), which those nodes share -- the
bundle build's seeding nodes (scripts/demo_bundle.py) and the demo image's check of the regions
tier (provisa.api.demo_template_prepare)."""

# Requirements: REQ-2068

from __future__ import annotations

import subprocess
import sys


class FakeRedisServer:
    """Started when made, on a leased loopback port; :attr:`url` names it until :meth:`stop`."""

    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        [port] = lease_ports(1)
        self.url = f"redis://127.0.0.1:{port}/0"
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, fakeredis; fakeredis.TcpFakeServer(('127.0.0.1', int(sys.argv[1])), "
                "server_type='redis').serve_forever()",
                str(port),
            ]
        )

    def stop(self) -> None:
        self._process.terminate()
        self._process.wait(timeout=30)
