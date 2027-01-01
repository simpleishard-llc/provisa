# Copyright (c) 2026 Kenneth Stott
# Canary: 04e920b8-4a2f-4c77-8d61-a3b68096053d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Stopping a statement sent to Neo4j's HTTP transaction API (REQ-1905, REQ-2282).

Neo4j does not end a statement because the client that sent it has gone, and the API answers a
statement only when it is done. A request's statement therefore carries a parameter of its own,
:data:`MARK`, that its Cypher does not use; the cancel finds the transaction holding that value
(``SHOW TRANSACTIONS``) and ends it (``TERMINATE TRANSACTIONS``), which any user may do to their
own transactions.

A request can end while its statement is still on its way: Neo4j lists the transaction only once
it has begun, so a look that comes first finds nothing and the statement would then run to its
end. The cancel is therefore done only when it has found the transaction, and looks again until
then, after the request has been answered if need be, for as long as a statement may take to begin.
"""

# Requirements: REQ-1905, REQ-2282

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import httpx

from provisa.core import request_deadline
from provisa.core.connection_loop import BackgroundShuttingDown, spawn_background

log = logging.getLogger(__name__)

#: The parameter that names a request's statement.
MARK = "provisa_statement"
_SECONDS = 5.0
# How long a statement sent before its request ended may take to be listed, and the time between
# two looks for it.
_LISTED_WITHIN = 5.0
_LOOK_AGAIN = 0.1

_FIND = (
    f"SHOW TRANSACTIONS YIELD transactionId, parameters WHERE parameters.{MARK} = $of "
    "RETURN transactionId"
)
_END = "TERMINATE TRANSACTIONS $ids"


def _answer(client: httpx.Client, url: str, cypher: str, parameters: dict[str, Any]) -> list[Any]:
    """The first column of ``cypher``'s rows."""
    body = {"statements": [{"statement": cypher, "parameters": parameters}]}
    response = client.post(url, json=body)
    response.raise_for_status()
    answered = response.json()
    if answered["errors"]:
        raise RuntimeError(f"neo4j could not cancel a statement: {answered['errors']}")
    return [entry["row"][0] for entry in answered["results"][0]["data"]]


def terminate(
    url: str, mark: str, *, headers: Mapping[str, str] | None, auth: tuple[str, str] | None
) -> bool:
    """End the transaction whose statement carries ``mark``. Whether Neo4j listed one: it does not
    when the statement has ended, and when it has not begun yet."""
    from provisa.security import sandbox_egress

    with httpx.Client(
        headers=headers,
        auth=auth,
        timeout=_SECONDS,
        event_hooks=sandbox_egress.http_sync_event_hooks(),
    ) as client:
        running = _answer(client, url, _FIND, {"of": mark})
        if running:
            ended = _answer(client, url, _END, {"ids": running})
            log.info("neo4j transactions of an ended request terminated: %s", ended)
        return bool(running)


async def _end_once_listed(look: Callable[[], bool]) -> None:
    """Look again for the statement of a request that has ended, until it is found or has had the
    time to begin (then it was never sent, or was done)."""
    until = time.monotonic() + _LISTED_WITHIN
    while time.monotonic() < until:
        await asyncio.sleep(_LOOK_AGAIN)
        if look():
            return


@contextlib.contextmanager
def cancellable(
    url: str, *, headers: Mapping[str, str] | None = None, auth: tuple[str, str] | None = None
) -> Iterator[dict[str, str]]:
    """The enclosed call sends one statement to ``url`` (``/db/<database>/tx/commit``) with the
    parameters yielded here beside its own, and the request's deadline ends it in Neo4j. Outside a
    request nothing cancels it and no parameter is added."""
    if request_deadline.current() is None:
        yield {}
        return
    mark = uuid.uuid4().hex
    context = contextvars.copy_context()  # the org the request is for, on the cancelling thread
    ended = answered = False

    def look() -> bool:
        """One look at a time: a call ends only once the cancel its deadline sent has returned."""
        nonlocal ended
        if not ended:
            ended = context.copy().run(terminate, url, mark, headers=headers, auth=auth)
        return ended

    def cancel() -> None:
        look()

    try:
        with request_deadline.cancel_on_deadline(cancel):
            yield {MARK: mark}
            answered = True  # the statement is done: there is nothing to look for
    except BaseException as exc:
        # The request's coroutine can be cancelled a moment before its deadline is acted on, and
        # the cancel is then registered no longer; the call's own time limit, shorter than the
        # request's, ends the wait and not the statement.
        dl = request_deadline.current()
        gave_up = not isinstance(exc, Exception) or isinstance(
            exc, TimeoutError | httpx.ReadTimeout
        )
        if not answered and (gave_up or (dl is not None and dl.fired)):
            try:
                cancel()
            except Exception:  # the request reports why it ended, not that its cancel failed
                log.exception("cancelling a Neo4j statement of an ended request failed")
            if not ended:
                try:
                    spawn_background(_end_once_listed(look), name="neo4j-cancel")
                except BackgroundShuttingDown:
                    log.warning("a Neo4j statement was not found before the process stopped")
        raise
