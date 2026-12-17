# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0a7c1e-93b4-4f6a-8e27-1c6b40f2d985
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One reading of the model for the entities: each question asked of it once.

What feeds an entity is derived from the model in steps that ask one another the same things (an
entity's kind-of closure, its terms' groundings, the hubs a table's columns trace to), and a schema
build asks for the whole of it several times over. Within :func:`one_reading` of a connection, a
function marked :func:`once` reads the model for given arguments once, and answers every later call
with them from that. Outside one, each call reads the model.

A reading writes nothing, and ends with its block: the next build reads the model again.
"""

# Requirements: REQ-2281

from __future__ import annotations

import contextlib
import copy
import functools
from collections.abc import Awaitable, Callable, Hashable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Concatenate, ParamSpec, TypeVar

if TYPE_CHECKING:
    from provisa.core.database import Connection

P = ParamSpec("P")
T = TypeVar("T")


@dataclass(frozen=True)
class _Reading:
    conn: Any
    answers: dict[Hashable, Any] = field(default_factory=dict)


_READING: ContextVar[_Reading | None] = ContextVar("entities_reading", default=None)


@contextlib.contextmanager
def one_reading(conn: "Connection") -> Iterator[None]:
    """Read the model on ``conn`` once for each question asked in this block; a block inside
    another on the same connection is part of it. The block writes nothing to the model."""
    standing = _READING.get()
    if standing is not None and standing.conn is conn:
        yield
        return
    token = _READING.set(_Reading(conn))
    try:
        yield
    finally:
        _READING.reset(token)


def in_one_reading(
    read: "Callable[Concatenate[Connection, P], Awaitable[T]]",
) -> "Callable[Concatenate[Connection, P], Awaitable[T]]":
    """``read``, a function of the model on a connection that writes nothing, run as one reading
    of it (:func:`one_reading`): each question its steps ask one another is read once per call."""

    @functools.wraps(read)
    async def whole(conn: "Connection", *args: P.args, **kwargs: P.kwargs) -> T:
        with one_reading(conn):
            return await read(conn, *args, **kwargs)

    return whole


def _hashable(value: Any) -> Hashable:
    if isinstance(value, list):
        return tuple(value)
    if isinstance(value, set):
        return frozenset(value)
    return value


def once(
    read: "Callable[Concatenate[Connection, P], Awaitable[T]]",
) -> "Callable[Concatenate[Connection, P], Awaitable[T]]":
    """``read``, a function of the model on a connection and its arguments, asked once per
    :func:`one_reading`. Each call is handed its own copy of the list, dict or set answered; the
    rows in it are shared, so no reader changes one."""

    @functools.wraps(read)
    async def asked(conn: "Connection", *args: P.args, **kwargs: P.kwargs) -> T:
        reading = _READING.get()
        if reading is None or reading.conn is not conn:
            return await read(conn, *args, **kwargs)
        question = (
            read,
            tuple(_hashable(a) for a in args),
            tuple(sorted((k, _hashable(v)) for k, v in kwargs.items())),
        )
        if question not in reading.answers:
            reading.answers[question] = await read(conn, *args, **kwargs)
        return copy.copy(reading.answers[question])

    return asked
