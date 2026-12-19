# Copyright (c) 2026 Kenneth Stott
# Canary: ec2f15a6-4445-4f72-b77c-f4984234ecb7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The governed writes this worker has admitted and not yet finished (REQ-1895, REQ-1914).

A governed write is asked whether a source it writes has moved once it holds its engine's attach
still (``execution_auth.write_held``); from then until it ends it is counted here. A worker that
takes up a moved source records that it knows only once every write counted when it took the
source up has ended (``source_watch.SourceWatch``), and another worker moves what the workers share
only once each has recorded it: so no write admitted under the old model runs at the new place.

A write begun after the take-up is asked under the new versions, and is not waited for: a steady
stream of writes cannot hold the record back."""

# Requirements: REQ-1895, REQ-1914

from __future__ import annotations

import itertools
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_lock = threading.Lock()
_running: dict[int, threading.Event] = {}
_keys = itertools.count()


@contextmanager
def admitted() -> Iterator[None]:
    """The block a governed write runs in from the moment it is asked, counted until it ends."""
    done = threading.Event()
    with _lock:
        key = next(_keys)
        _running[key] = done
    try:
        yield
    finally:
        with _lock:
            del _running[key]
        done.set()


def under_way() -> tuple[threading.Event, ...]:
    """The writes running now, each one's event set as it ends."""
    with _lock:
        return tuple(_running.values())
