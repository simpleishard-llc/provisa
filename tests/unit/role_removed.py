# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6cbcc9-b7b0-480d-8d07-667e03ff45d2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A role removed while a request of its runs, at each point the request reads the model.

A request reads the model through ``governed_plan.ModelView``, which asks whether a rebuild runs
just before it reads the role, and asks again before a plan is kept. Those questions are the points
another thread's removal can fall on that a test can name: the request is run once per point, with
the role removed there, until one run reaches its end with the role still in place."""

from __future__ import annotations

import importlib
import itertools
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock

from provisa.api.role_surface import install_surface
from provisa.audit import pipeline as audit
from provisa.audit.context import audit_identity_scope
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.pgwire import governed_plan


def forget_plans(state: Any) -> None:
    """Nothing kept of an earlier request: the next one works out everything."""
    state.compiled_query_cache = CompiledQueryCache()
    state.cypher_label_maps = {}


def _remove(state: Any, role_id: str) -> None:
    """As the loader removes one (app_loaders): its record, then its surface."""
    del state.roles[role_id]
    install_surface(state, role_id, None)


def _denials(written: AsyncMock) -> list[tuple[str, str]]:
    """The role and the statement's text of each 403 recorded."""
    records = [c.args[0] for c in written.await_args_list if c.args[1] == 403]
    return [(pending.role_id, pending.query_text) for pending in records]


async def denials_when_removed_at(
    monkeypatch: Any,
    state: Any,
    role_id: str,
    ask: Callable[[], Awaitable[Any]],
    at: str,
) -> list[tuple[str, str]]:
    """The denials recorded for ``ask``, with ``role_id`` removed as the request first calls the
    function ``at``, between two readings of the model. The request is refused."""
    module, name = at.rsplit(".", 1)
    real = getattr(importlib.import_module(module), name)

    def _called(*args: Any, **kwargs: Any) -> Any:
        if role_id in state.roles:
            _remove(state, role_id)
        return real(*args, **kwargs)

    with monkeypatch.context() as patched, audit_identity_scope("alice", "test"):
        written = AsyncMock(return_value=None)
        patched.setattr(audit, "write_audit", written)
        patched.setattr(at, _called)
        try:
            answer = await ask()
        except PermissionError:
            pass
        else:
            assert getattr(answer, "status_code", 200) == 403, answer
    assert role_id not in state.roles, f"the request never called {at}"
    return _denials(written)


async def outcomes(
    monkeypatch: Any,
    state: Any,
    role_id: str,
    ask: Callable[[], Awaitable[Any]],
    sent: str,
    before: Callable[[Any], None] | None = forget_plans,
    points: int | None = None,
) -> list[str]:
    """What ``ask`` came to with ``role_id`` removed at its first reading of the model, its second,
    and so on: ``"refused"`` -- the permission refusal, recorded once as a 403 denial of the role
    under ``sent``, the text of the request --
    ``"answered"``, or the status of another error response. Anything else it raises is raised here.
    ``before`` runs ahead of each. ``points``: how many of them, None for all the request has."""
    surface, role = state.surfaces[role_id], state.roles[role_id]
    came_to: list[str] = []
    for point in itertools.count(1):
        install_surface(state, role_id, surface)
        state.roles[role_id] = role
        if len(came_to) == points:
            return came_to
        if before is not None:
            before(state)
        asked = itertools.count(1)
        removed: list[int] = []

        def _rebuilding() -> bool:
            if next(asked) == point:
                _remove(state, role_id)
                removed.append(point)
            return False

        with monkeypatch.context() as patched, audit_identity_scope("alice", "test"):
            written = AsyncMock(return_value=None)
            patched.setattr(audit, "write_audit", written)
            patched.setattr(governed_plan, "_rebuild_in_progress", _rebuilding)
            try:
                answer = await ask()
            except PermissionError:
                status = 403
            else:
                status = getattr(answer, "status_code", 200)
            denied = _denials(written)
        refused = status == 403
        assert denied == ([(role_id, sent)] if refused else []), (point, denied)
        if not removed:
            install_surface(state, role_id, surface)
            state.roles[role_id] = role
            assert status == 200, "refused with the role in place"
            assert came_to, "the request never read the model through a view"
            return came_to
        came_to.append({403: "refused", 200: "answered"}.get(status) or str(status))
    raise AssertionError("unreachable")
