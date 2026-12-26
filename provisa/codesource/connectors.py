# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c7a83-41d6-4b9f-9a27-c3f81d6e02b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The built-in connectors' Rust worker (REQ-2267): one program, compiled from rust/connectors into
the provisa package for each platform (pyproject.toml), which speaks a code source's worker protocol
(provisa/codesource/worker.py) and serves a source from its saved operations. They are data, given on
its standard input: saving a source compiles nothing."""

# Requirements: REQ-2267
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The compiled worker, beside the module the wheel's other Rust code is in.
PROGRAM = Path(__file__).resolve().parent.parent / "provisa-connectors"


def connector_command(directory: Path, operations: dict, manifest: Manifest) -> HostCommand:
    """How the worker serves ``operations``, a source's whose code ``directory`` holds: unsandboxed,
    its API called directly, and Provisa's services -- its credential, read at each call -- through
    the process's services-only egress proxy (REQ-2267, amended 2026-11-30)."""
    import certifi

    from provisa.codesource.manifest import discovered_handlers
    from provisa.codesource.sandbox import egress_proxy
    from provisa.codesource.worker import HostCommand, private_environment

    return HostCommand(
        argv=lambda address: [str(PROGRAM), address],
        env=private_environment(
            # The roots every TLS connection is checked against, as the Go host is given them.
            PROVISA_CERTIFICATES=certifi.where(),
            # An empty allow-list: the proxy answers Provisa's services and refuses every host.
            **egress_proxy(()).services_environment(),
        ),
        cwd=directory,
        discovered=discovered_handlers(manifest),
        stdin=json.dumps(operations),
    )
