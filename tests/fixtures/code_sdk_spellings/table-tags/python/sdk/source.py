# Copyright (c) 2026 Kenneth Stott
# Canary: 6c80af8a-0f6a-4ab1-9345-cf7518e2663d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

from dataclasses import dataclass

from provisa_sdk import table


@dataclass
class Row:
    id: int
    name: str


@table(tags=["technical", "deprecated"])
def rows() -> list[Row]:
    """Every row."""
    return []
