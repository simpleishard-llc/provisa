# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.redis (rust/ops/redis), the response cache's Redis as a compiled
# adapter reads it. Store is missing on Windows, where no adapter answers.

from typing import final

@final
class Store:
    """``trusted``: the certificates (DER) the server's own is checked against; None when it is
    spoken to in the clear. ``most``: the connections there may be at once; past them a request
    waits its turn. OSError for an address or a certificate that is none."""

    def __new__(
        cls,
        host: str,
        port: int,
        *,
        username: str | None,
        password: str | None,
        database: int,
        trusted: list[bytes] | None,
        most: int,
    ) -> Store: ...
