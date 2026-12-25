# Copyright (c) 2026 Kenneth Stott
# Canary: 86fe474d-bb76-4a37-a8e0-9fae88339976
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How many connections a source's pool holds when the source does not say (REQ-1882).

Apart from the pool so the models can read it: ``sync_pool`` loads the request deadline, and with it
anyio and a patch of the import machinery. This module imports nothing."""

# Requirements: REQ-1882

#: The most connections a source's pool opens in each worker when the source sets no ``pool_max``
#: (REQ-1882, amended 2026-12-14: five held one worker to about 4.7 of PostgreSQL's CPUs). The one
#: definition; provisa/core/schema.sql repeats it (tests/unit/test_source_pool_default.py).
SOURCE_POOL_MAX = 10
