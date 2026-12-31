# Copyright (c) 2026 Kenneth Stott
# Canary: 3058b42c-d2fe-4433-9714-25f11fef4705
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The app with DuckDB on two threads, as on a host of two cores: what DuckDB needs to sort grows
with its threads, so a memory cap means the same on every machine a test runs on."""

from __future__ import annotations

import functools
from typing import Any

from provisa.core import engine_memory

_connect = engine_memory.connect


@functools.wraps(_connect)
def _on_two_threads(database: str = ":memory:", *, extra: dict | None = None, **more: Any) -> Any:
    return _connect(database, extra={**(extra or {}), "threads": 2}, **more)


engine_memory.connect = _on_two_threads  # pyright: ignore[reportAttributeAccessIssue]

from tests.integration.both_listeners_main import app  # noqa: E402, F401
