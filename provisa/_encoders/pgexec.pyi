# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.pgexec (rust/ops/pgexec), the PostgreSQL execute.

from typing import final

@final
class Facts:
    """What the driver read of a connection when it opened it."""

    def __new__(cls, source_id: str, *, raw_readable: bool, prepares: bool) -> Facts: ...
