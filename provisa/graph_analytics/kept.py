# Copyright (c) 2026 Kenneth Stott
# Canary: e38697af-8cbe-42d5-a966-05586f0e0cad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The copies of projections this worker keeps between calls (REQ-2448), as compiled graphs, which
no garbage collection walks and no call copies. The control plane's row is the record: a copy is
given only for the version its row names now (:mod:`.catalog` asks at each call), so one whose row
another worker changed is never served, and only to the principal whose row it is.
"""

# Requirements: REQ-2448

from __future__ import annotations

from typing import Any

from provisa._encoders import graph as compiled

#: The most memory the copies of one worker take together, in bytes: the least used is let go
#: first. A projection larger than this is read from its row at each call. (docs/arch/graph.md)
LIMIT_BYTES = 512 * 2**20

copies = compiled.Kept(LIMIT_BYTES)


def owner(engine: Any, schema: str, user_id: str) -> str:
    """Whose copies they are: the principal ``user_id`` of the org whose control plane is
    ``schema`` of ``engine``'s database."""
    return f"{id(engine):x}/{schema}/{user_id}"
