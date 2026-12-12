# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.audit (rust/ops/audit), the audit queue.

from typing import final

@final
class Limits:
    """The queue's bounds. ValueError for a queue or a batch of no records, or a wait that is not
    a length of time."""

    def __new__(
        cls, *, capacity: int, batch: int, batch_wait_s: float, no_deadline_wait_s: float
    ) -> Limits: ...
