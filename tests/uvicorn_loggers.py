# Copyright (c) 2026 Kenneth Stott
# Canary: d7d541b6-1415-4c1b-a602-442ba37bae16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A test leaves uvicorn's loggers as it found them.

``uvicorn.Config`` configures logging for the whole process unless it is told not to: its default
``log_config`` gives the ``uvicorn`` logger a stream of its own and stops its records from reaching
the root logger, and a ``log_level`` sets ``uvicorn.error`` and ``uvicorn.access``. After that no
later test in the same worker sees a server line in ``caplog``. So the test that changes them
fails, by name.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

_NAMES = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")

_Settings = tuple[int, bool, list[logging.Handler]]


def _settings() -> dict[str, _Settings]:
    loggers = {name: logging.getLogger(name) for name in _NAMES}
    return {name: (log.level, log.propagate, list(log.handlers)) for name, log in loggers.items()}


def _restore(settings: dict[str, _Settings]) -> None:
    for name, (level, propagate, handlers) in settings.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.propagate = propagate
        logger.handlers[:] = handlers


@pytest.fixture(autouse=True)
def _no_test_leaves_the_uvicorn_loggers_changed(request: pytest.FixtureRequest) -> Iterator[None]:
    before = _settings()
    yield
    after = _settings()
    if after != before:
        _restore(before)  # reported once, and it reaches no other test
        changed = ", ".join(name for name in _NAMES if after[name] != before[name])
        pytest.fail(
            f"{request.node.nodeid} left the process's logging changed ({changed}). Give a "
            "uvicorn.Config made in a test log_config=None and no log_level.",
            pytrace=False,
        )
