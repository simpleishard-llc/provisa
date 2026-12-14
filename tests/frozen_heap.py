# Copyright (c) 2026 Kenneth Stott
# Canary: 68b29ffb-b126-4bcb-a150-e3c9ed8e7a18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The heap of a test that bounds a time, as a ready worker of the product holds it."""

from __future__ import annotations

import gc
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def heap_frozen_as_a_ready_worker_freezes_it() -> Iterator[None]:
    """A worker freezes what its boot built before it serves (app_startup, REQ-1911), so a full
    collection walks only what serving allocates. Here the heap is what collecting thousands of
    tests and running the earlier ones left: unfrozen, one full collection that came due in the
    measured window walked all of it, and its time was counted as the measured code's. What that
    code allocates is still collected and counted."""
    gc.freeze()
    try:
        yield
    finally:
        gc.unfreeze()
