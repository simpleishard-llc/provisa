# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 82d5cc2e-71f9-4a74-be28-5bdaa369fc12
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pgwire bundle pins of a pgwire_bundles.py read from stdin, as step outputs (REQ-294).

Parsed, not imported: a restoring job may have no Python environment yet, and main's file is read
from any branch. ``key`` moves with every pin a staged bundle is fetched at; ``launchers`` are what
a staged bundle is checked by (BundleResolver.launcher_path).
"""

import ast
import hashlib
import json
import os
import sys

PINS = ("RELEASE_TAG", "CONNECTOR_RELEASE", "BUNDLE_CONNECTOR")

pins = {}
for node in ast.parse(sys.stdin.read()).body:
    if isinstance(node, ast.Assign):
        names, value = [t.id for t in node.targets if isinstance(t, ast.Name)], node.value
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        names, value = [node.target.id], node.value
    else:
        continue
    for name in names:
        if name in PINS:
            pins[name] = ast.literal_eval(value)
connectors = sorted(set(pins["BUNDLE_CONNECTOR"].values()))
versions = {c: pins["CONNECTOR_RELEASE"].get(c, pins["RELEASE_TAG"]) for c in connectors}
digest = hashlib.sha256(json.dumps(versions, sort_keys=True).encode()).hexdigest()[:16]
root = os.path.expanduser("~/.cache/provisa/runtime_deps")
print(f"key=pgwire-bundles-{pins['RELEASE_TAG']}-{digest}")
print(f"dir={root}")
print("launchers=" + " ".join(f"{root}/{v}/pgwire-{c}/bin/pgwire-{c}" for c, v in versions.items()))
