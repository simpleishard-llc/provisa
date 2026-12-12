# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.plans (rust/ops/plans), the registry of kept plans.

from typing import final

@final
class Epochs:
    """Every version a kept plan's decisions are made under, as Python publishes them."""

    def __new__(
        cls,
        schema_boot_id: str,
        schema_version: int,
        *,
        governance: int,
        replicas: int,
        hot: int,
        views: int,
        sources: int,
        engine: int,
    ) -> Epochs: ...
