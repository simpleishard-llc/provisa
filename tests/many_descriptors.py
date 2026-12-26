# Copyright (c) 2026 Kenneth Stott
# Canary: df658098-fb06-499f-8712-84658f6236ba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A process that already holds more descriptors than ``select()`` can take.

``select()`` refuses a descriptor numbered FD_SETSIZE (1024) or higher. A server raises its
open-file limit (provisa/core/open_files.py) and reaches those numbers under load."""

from __future__ import annotations

import os
import resource
from collections.abc import Iterator

import pytest

#: The first descriptor number ``select()`` refuses.
FD_SETSIZE = 1024


@pytest.fixture
def every_low_descriptor_taken() -> Iterator[None]:
    """Whatever the test opens gets a descriptor numbered FD_SETSIZE or higher."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    held: list[int] = []
    try:
        if soft != resource.RLIM_INFINITY and soft < 4 * FD_SETSIZE:
            resource.setrlimit(resource.RLIMIT_NOFILE, (4 * FD_SETSIZE, hard))
        newest = -1
        while newest < FD_SETSIZE:  # an open takes the lowest free number
            newest = os.open(os.devnull, os.O_RDONLY)
            held.append(newest)
        yield
    finally:
        for fd in held:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
