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

# Oracle by its stock name: Provisa's dialect subclass, registered after semantic_dialect has filled
# sqlglot's shared tables, which its generator copies (REQ-2242).
from provisa.transpiler import oracle_dialect as _oracle_dialect  # noqa: E402, F401
