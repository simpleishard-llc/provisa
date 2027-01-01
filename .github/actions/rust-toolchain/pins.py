# Copyright (c) 2027 SimpleIsHard LLC
# Canary: d4d51d8a-1340-409a-96cd-cdaa03aaeeb4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Rust toolchain's pins in a code_runtimes.py read from stdin, as step outputs (REQ-2227).

Parsed, not imported: a restoring job may have no Python environment yet, and main's file is read
from any branch. ``key`` moves with the version and the pinned digest of every component and with
nothing else in the file; ``files`` are what a kept toolchain is checked by (each component's
executable, CodeRuntimeResolver.executable).
"""

import ast
import hashlib
import json
import sys

#: What ensure_toolchain resolves on a Linux x86_64 runner: the compiler, cargo, and the standard
#: library of the runner and of the static target a host is built for.
COMPONENTS = ("rustc", "cargo", "rust-std", "rust-std-x86_64-unknown-linux-musl")
PLATFORM = "LINUX_X64"

[runtimes] = [
    node.value
    for node in ast.parse(sys.stdin.read()).body
    if isinstance(node, ast.AnnAssign)
    and isinstance(node.target, ast.Name)
    and node.target.id == "RUNTIMES"
]
pinned = dict(zip([ast.literal_eval(key) for key in runtimes.keys], runtimes.values))
pins = {}
for name in COMPONENTS:
    _, version, _, assets = pinned[name].args
    [asset] = [v for k, v in zip(assets.keys, assets.values) if k.id == PLATFORM]
    _, digest, executable = (ast.literal_eval(arg) for arg in asset.args)
    pins[name] = (ast.literal_eval(version), digest, executable)
digest = hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()[:16]
print(f"key=rust-toolchain-linux-x64-{pins['rustc'][0]}-{digest}")
print("files=" + " ".join(f"{name}/{v}/{executable}" for name, (v, _, executable) in pins.items()))
