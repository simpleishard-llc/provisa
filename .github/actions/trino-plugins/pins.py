# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 470d75c5-5080-49c3-96ce-039a532c1542
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Trino plugin pins of a trino_plugins.py read from stdin, as step outputs.

Parsed, not imported: main's file is read from any branch. ``version`` is the part of the cache key
that names the pin; ``jars`` are the paths the pinned jars are staged at.
"""

import ast
import sys

PINS = ("_TRINO_PLUGIN_VERSION", "_TRINO_PLUGINS", "_TRINO_PLUGIN_VERSIONS")

pins = {
    target.id: ast.literal_eval(node.value)
    for node in ast.parse(sys.stdin.read()).body
    if isinstance(node, ast.Assign)
    for target in node.targets
    if isinstance(target, ast.Name) and target.id in PINS
}
# A plugin named in _TRINO_PLUGIN_VERSIONS is fetched at its own version; the cache key carries each
# of those beside the pin, so moving any one of them is a new cache.
base, own = pins["_TRINO_PLUGIN_VERSION"], pins["_TRINO_PLUGIN_VERSIONS"]
versions = {n: own.get(n, base) for n in pins["_TRINO_PLUGINS"]}
print("version=" + "_".join([base, *(f"{n}-{own[n]}" for n in sorted(own))]))
print("jars=" + " ".join(f"trino/plugins/{n}/{n}-{v}.jar" for n, v in versions.items()))
