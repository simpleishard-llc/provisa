# Copyright (c) 2026 Kenneth Stott
# Canary: 49bae349-fad3-4412-996f-841de01af35f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One number for everything a plan is decided under, moved after each change (REQ-2404).

A read kept for a compiled adapter (provisa/api/http_graphql.py) is answered without Python, so
nothing compares what it was decided under when it is served. Whatever decides a governed plan
calls :func:`moved` once its change is in force: an org runtime's attributes, the registry of
runtimes, the deployment's and the orgs' settings, the materialized views, the hot tables that
answer every read (one held for the engine's reads alone decides no kept read, REQ-236), and the
debug-trace windows. The number is one for the process, as ``schema_version`` is: a change drops
the kept reads of every org here, and each is kept again by its next request.

``moved`` returns only once the watcher has been told, so no request that begins after a change is
answered as before it."""

# Requirements: REQ-2404, REQ-2403

from __future__ import annotations

import itertools
from collections.abc import Callable

_NUMBERS = itertools.count(1)
_current = 0
_watcher: Callable[[], None] | None = None


def current() -> int:
    """The number in force. Taken before what it stands for is read."""
    return _current


def moved() -> None:
    """A change a kept read may rest on is in force. Any thread; never waits for one."""
    global _current
    _current = next(_NUMBERS)
    if _watcher is not None:
        _watcher()


def watch(told: Callable[[], None] | None) -> None:
    """Call ``told`` after every change from now on; None: nothing is kept here any more."""
    global _watcher
    _watcher = told
