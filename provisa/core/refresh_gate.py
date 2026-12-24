# Copyright (c) 2026 Kenneth Stott
# Canary: f5be61fe-4c6a-494f-9c8b-3b068edc7eff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whether this process still starts refreshes of its tables and views (REQ-1914, REQ-2006).

A process that stops first says that it no longer watches its sources (``core.source_watch.stop``),
from when every read of what the workers share is refused (``SourcesUnconfirmed``), and ends its
listeners, its scheduler and its background work after. A refresh started in between failed on
that refusal and was recorded as the view's failure. So the stop closes this gate first: no
refresh starts from then on, what asked for one stays queued for the next process, and those under
way are waited for while their sources can still be read."""

# Requirements: REQ-1905, REQ-1914, REQ-2006

from __future__ import annotations

import logging
import threading
from contextlib import AbstractContextManager

from provisa.core import request_deadline

log = logging.getLogger(__name__)

#: How long a stopping process waits for the refreshes under way.
_STOP_S = 10.0

_changed = threading.Condition()
_open = True
_under_way = 0


def refresh() -> AbstractContextManager[bool]:
    """One refresh: False when the process is stopping, and it must not start. A refresh a request
    asked for that its deadline ends is not left counted as under way (REQ-1905)."""
    return request_deadline.holding(_begin, _end)


def _begin() -> bool:
    global _under_way
    with _changed:
        if _open:
            _under_way += 1
        return _open


def _end() -> None:
    global _under_way
    with _changed:
        _under_way -= 1
        _changed.notify_all()


def close(timeout: float = _STOP_S) -> None:
    """Start no refresh from now on, and wait up to ``timeout`` seconds for those under way."""
    global _open
    with _changed:
        _open = False
        if not _changed.wait_for(lambda: _under_way == 0, timeout):
            log.warning("shutdown: %d refresh(es) did not end within %.0fs", _under_way, timeout)


def reopen() -> None:
    """Start refreshes again: the stop that closed the gate has ended, so a later start in this
    process (tests re-running the lifespan) begins clean."""
    global _open
    with _changed:
        _open = True
