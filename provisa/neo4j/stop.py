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
"""

# Requirements: REQ-1905, REQ-2282

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
import uuid
from collections.abc import Iterator, Mapping
from typing import Any

import httpx

from provisa.core import request_deadline

log = logging.getLogger(__name__)

#: The parameter that names a request's statement.
MARK = "provisa_statement"
_SECONDS = 5.0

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
) -> None:
    """End the transaction whose statement carries ``mark``, if it is still running."""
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
    guard = threading.Lock()
    ended = False

    def cancel() -> None:
        nonlocal ended
        with guard:
            if ended:
                return
            ended = True
        context.run(terminate, url, mark, headers=headers, auth=auth)

    try:
        with request_deadline.cancel_on_deadline(cancel):
            yield {MARK: mark}
    except BaseException as exc:
        # The request's coroutine can be cancelled a moment before its deadline is acted on, and
        # the cancel is then registered no longer; the call's own time limit, shorter than the
        # request's, ends the wait and not the statement.
        dl = request_deadline.current()
        gave_up = not isinstance(exc, Exception) or isinstance(
            exc, TimeoutError | httpx.ReadTimeout
        )
        if gave_up or (dl is not None and dl.fired):
            try:
                cancel()
            except Exception:  # the request reports why it ended, not that its cancel failed
                log.exception("cancelling a Neo4j statement of an ended request failed")
        raise
