# Copyright (c) 2026 Kenneth Stott
# Canary: a0aa80e6-3edc-4fb5-aa67-85bc8dd4d89f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# The semantic SQL keeps its null-on-failure casts at every rewrite (REQ-778): registered by each
# package that writes or rewrites it -- never by the package root, which the pg engine's fake
# functions import in a Python holding no sqlglot (REQ-1494).
from provisa.transpiler import semantic_dialect as _semantic_dialect  # noqa: E402, F401

# Provisa's dialects take sqlglot's names in its registry (REQ-2242): registered here, after the
# shared tables semantic_dialect fills, before any statement is read or written by a name.
from provisa.transpiler import dialects as _dialects  # noqa: E402, F401
