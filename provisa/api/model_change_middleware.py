# Copyright (c) 2026 Kenneth Stott
# Canary: d27d97fa-9bb1-4b64-b047-bd8257b6fc4f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One HTTP request is one model change (REQ-1524).

The request runs inside a change scope (:mod:`provisa.core.model_change`). What it writes to an
environment's model is committed once, when its response is about to start — so a caller that
reads the environment's history after the answer finds the commit there — and again at its end
for anything a streamed response wrote after it started.
"""

# Requirements: REQ-1524

from __future__ import annotations

import logging
import time
from contextlib import AbstractAsyncContextManager
from typing import Any

from provisa.api.admin._platform_guard import is_unsecured_user
from provisa.core import model_change

log = logging.getLogger(__name__)
#: A commit past this is named in the log, at WARNING as a hosted tier logs (REQ-2006).
_SLOW_COMMIT_S = 2.0


def _actor(scope: dict) -> str | None:
    """The member the request was made by, or None for an act no member signed (the system
    author stands in, :data:`provisa.core.env_repo.SYSTEM_AUTHOR`)."""
    identity = (scope.get("state") or {}).get("identity")
    user_id = getattr(identity, "user_id", None)
    return None if is_unsecured_user(user_id) else user_id


def request_change(scope: Any) -> AbstractAsyncContextManager[Any]:
    """The change scope one HTTP request runs inside."""
    label = f"{scope.get('method', '')} {scope.get('path', '')}"
    return model_change.scope(label, actor=lambda: _actor(scope))


async def commit_before_answer(change: Any) -> None:
    """Commit what the request wrote so far: called as its response is about to start."""
    started = time.monotonic()
    await model_change.flush(change)
    took = time.monotonic() - started
    if took >= _SLOW_COMMIT_S:
        log.warning("model commit of %s took %.1fs", change.label, took)


class ModelChangeMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        async with request_change(scope) as change:

            async def _send(message: dict) -> None:
                if message["type"] == "http.response.start":
                    await commit_before_answer(change)
                await send(message)

            await self.app(scope, receive, _send)
