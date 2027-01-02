# Copyright (c) 2026 Kenneth Stott
# Canary: 3f7c51d8-90ae-4b62-8f1d-6a2be4c07d93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``tests.settled_main:app`` with one more route, for ``tests.perf.bolt_kept_reads``: how many Bolt
RUNs and pgwire requests were answered from a kept plan since it was last asked, whether Bolt keeps
any and lends its connections' sockets, and the processor time of the stages of a Bolt read, taken only while it is told to.

``tests.bolt_answer_main`` is not measured on: it logs each message Bolt sends."""

# Requirements: REQ-2404

from __future__ import annotations

import collections
import inspect
import itertools
import logging
import os
import time
from collections.abc import Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

import main
from provisa.api import http_graphql
from provisa.bolt import kept, server
from provisa.bolt.session import BoltSession
from provisa.core import model_epochs
from provisa.pgwire import served_plan
from tests.settled_main import WithRoutes, epoch_moves, settled

_keeps, _lends = [True], [True]
#: Counted by ``next``, which no other thread interrupts.
_bolt, _pgwire = [itertools.count()], [itertools.count()]
#: Of the RUNs answered on a lent socket, those of calls before.
_lent_before = [0]
_adapter, _observe = kept.adapter, kept.observe
_run_kept, _plan_served = BoltSession._run_kept, served_plan.served
_may_lend = BoltSession.may_lend


def _counted_kept(self: Any, message: bytes, *asked: Any) -> Any:
    answered, failure = _run_kept(self, message, *asked)
    if answered:
        next(_bolt[0])
    return answered, failure


def _counted_served(*args: Any) -> Any:
    plan = _plan_served(*args)
    if plan is not None:
        next(_pgwire[0])
    return plan


kept.adapter = lambda: _adapter() if _keeps[0] else None
kept.observe = lambda message: _observe(message) if _keeps[0] else kept.Ran()
BoltSession._run_kept = _counted_kept  # type: ignore[method-assign]
BoltSession.may_lend = lambda self: _lends[0] and _may_lend(self)  # type: ignore[method-assign]
served_plan.served = _counted_served

#: Why the latest read that was not kept was not.
_why: collections.deque[str] = collections.deque(maxlen=5)


class _Why(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        _why.append(record.getMessage())


logging.getLogger("provisa.bolt.kept").setLevel(logging.DEBUG)
logging.getLogger("provisa.bolt.kept").addHandler(_Why())

# -- the stages of a read, while they are asked for -----------------------------------------------

#: Each stage's seconds of its own thread's processor time, and how many times it ran.
_spent: collections.defaultdict[str, list[float]] = collections.defaultdict(lambda: [0.0, 0])


def _timed(name: str, call: Callable[..., Any]) -> Callable[..., Any]:
    """``call``, its thread's processor time added to ``name``. One thread's addition may be lost to
    another's: a share of the reads, never a wrong one."""

    def add(began: float) -> None:
        spent = _spent[name]
        spent[0] += time.thread_time() - began
        spent[1] += 1

    if inspect.iscoroutinefunction(call):

        async def waited(*args: Any, **kwargs: Any) -> Any:
            began = time.thread_time()
            try:
                return await call(*args, **kwargs)
            finally:
                add(began)

        return waited

    def called(*args: Any, **kwargs: Any) -> Any:
        began = time.thread_time()
        try:
            return call(*args, **kwargs)
        finally:
            add(began)

    return called


class _TimedGrants:
    """The session's grants, whose ``run`` is the whole of what Rust does for a RUN."""

    def __init__(self, grants: Any) -> None:
        self._grants = grants
        self.run = _timed("run: the core", grants.run)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._grants, name)


def _run_kept_timed(self: Any, message: bytes, *asked: Any) -> Any:
    signed_in = self._sign_in
    grants = signed_in.grants
    if grants is None:
        return _counted_kept(self, message, *asked)
    signed_in.grants = timed = _TimedGrants(grants)
    try:
        return _counted_kept(self, message, *asked)
    finally:
        if signed_in.grants is timed:
            signed_in.grants = grants


_STAGES: dict[tuple[Any, str], str] = {
    (BoltSession, "handle_packed_run"): "run",
    (BoltSession, "_admitted"): "admitted (run and pull)",
    (BoltSession, "_hold_to_reach"): "held to reach (run and pull)",
    (BoltSession, "_observe_kept"): "run: span and metrics",
    (BoltSession, "_opened"): "run: SUCCESS",
    (BoltSession, "may_pull"): "pull: may it",
    (BoltSession, "pull"): "pull: records and SUCCESS",
    (server, "_decode_message"): "pull: decode",
}
_untimed = {at: getattr(*at) for at in _STAGES}


def _time_stages(on: bool) -> None:
    for (holder, name), stage in _STAGES.items():
        call = _untimed[holder, name]
        setattr(holder, name, _timed(stage, call) if on else call)
    BoltSession._run_kept = (  # type: ignore[method-assign]
        _timed("run: from the kept plan", _run_kept_timed) if on else _counted_kept
    )


async def _told(request: Request) -> JSONResponse:
    """``{"keep": bool, "lend": bool, "stages": bool}``: what the reads that follow are; the counts
    of those since the last call. The stages timed are Python's: none is lent then."""
    told = await request.json()
    _keeps[0], _lends[0] = told["keep"], told["lend"] and not told["stages"]
    serving = http_graphql.serving_now()
    lent = 0
    if serving is not None:
        lent = serving.adapter.lent - _lent_before[0]
        _lent_before[0] += lent
        # A socket lent before is given back at its next RUN.
        serving.adapter.under(model_epochs.current() if _keeps[0] and _lends[0] else 0)
    _time_stages(told["stages"])
    stages = {name: list(spent) for name, spent in _spent.items()}
    _spent.clear()
    counts = [next(counter[0]) for counter in (_bolt, _pgwire)]
    _bolt[0], _pgwire[0] = itertools.count(), itertools.count()
    return JSONResponse(
        {
            "pid": os.getpid(),
            "bolt": counts[0] + lent,
            "lent": lent,
            "pgwire": counts[1],
            "stages": stages,
            "why": list(_why),
        }
    )


app = WithRoutes(
    main.app,
    Router(
        [
            Route("/test/settled", settled),
            Route("/test/moves", epoch_moves),
            Route("/test/reads", _told, methods=["PUT"]),
        ]
    ),
)
