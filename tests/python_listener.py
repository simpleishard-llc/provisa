# Copyright (c) 2026 Kenneth Stott
# Canary: 2486e5a5-7532-4b95-893f-dce0bfe7da41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A server on uvicorn's own listener, as on Windows, where the compiled one cannot run (REQ-2404).

The product has no switch between the two. A test that runs on both launches a server whose
environment names the listener (:func:`listener_env`) and whose application module calls
:func:`as_launched` before it makes the application."""

from __future__ import annotations

import os

from provisa.api import http_listener

_LISTENER = "PROVISA_TEST_LISTENER"
LISTENERS = ("python", "compiled")


def listener_env(listener: str) -> dict[str, str]:
    """The launch environment of a server on ``listener`` (one of ``LISTENERS``)."""
    assert listener in LISTENERS
    return {_LISTENER: listener}


def as_launched() -> None:
    """Keep this process's public socket with uvicorn when its launch says so."""
    if os.environ.get(_LISTENER) == "python":
        http_listener.compiled_listener_on = lambda: False
