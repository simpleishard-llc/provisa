# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7a64f1-93cd-4e58-8f0e-5a2c7d1be436
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The connection an engine's attach of a source was made of (REQ-1914).

An attach belongs to its connection: a source given another one has its old attach removed before
the new one is made. A backend compares :func:`connection_of`; an engine that keeps its attach
objects past the process that made them (a PostgreSQL or ClickHouse server) also carries
:func:`connection_mark` on each, so a process that starts later knows what each was made of.

An environment may read a source under prod's catalog name (a cloned environment's unchanged
sources, REQ-1529): the attach is prod's, and the environment never replaces it
(:func:`is_prods`, :class:`AttachedElsewhere`).

The engine's objects are every worker's. A worker attaches from the rows it last read, and one whose
rows are older than a change it has been told of would point them back: its walk is bound to
:class:`Attaching`, which an engine's runtime asks as it makes an object
(:func:`refuse_moved_on`)."""

# Requirements: REQ-1914, REQ-1529

from __future__ import annotations

import functools
import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

# What decides which database a source is read from, and as whom. Not its pool sizes or live-read
# cap, which size the connection and change nothing it reaches.
_FIELDS = (
    "host",
    "port",
    "base_url",
    "database",
    "username",
    "password",
    "path",
    "federation_hints",
    "mapping",
    "download_from",
)

_MARK_PREFIX = "provisa:"
_MARK_ROUNDS = 100_000


class AttachedElsewhere(RuntimeError):
    """The engine's attach of this name is of prod's connection, and the environment reading
    under it has another."""

    def __init__(self, source_id: str) -> None:
        super().__init__(
            f"source {source_id!r} is attached under prod's connection, and this environment "
            "has another; it is read again once the environment has an attach of its own"
        )


class MovedOn(RuntimeError):
    """The source's connection has changed, or may have, since this worker read its row."""

    def __init__(self, source_id: str) -> None:
        super().__init__(
            f"the connection of source {source_id!r} has changed since this server read it, or "
            "may have; it is attached once the server has read it again"
        )


@dataclass(frozen=True)
class Attaching:
    """What work on the attaches the workers share answers to (``org_runtime.attaching_of``)."""

    #: Raises :class:`MovedOn` for a source whose connection is newer than the rows the work
    #: attaches from.
    refuse: Callable[[str], None]
    #: A block no other worker is in under the same name.
    one_at_a_time: Callable[[str], AbstractContextManager[None]]


_attaching: ContextVar[Attaching | None] = ContextVar("attaching", default=None)


@contextmanager
def attaching(work: Attaching | None) -> Iterator[None]:
    """Bind ``work``: None for a state served by no runtime, which shares no engine."""
    token = _attaching.set(work)
    try:
        yield
    finally:
        _attaching.reset(token)


def refuse_moved_on(source_id: str) -> None:
    """Raise :class:`MovedOn` when the walk under way may not attach ``source_id`` from the rows it
    holds. Asked where no other worker can move the source's objects meanwhile. Work bound to no
    walk judges its source itself (a replica build, ``replica_builds.refuse_moved_source``)."""
    work = _attaching.get()
    if work is not None:
        work.refuse(source_id)


def one_at_a_time(catalog: str) -> AbstractContextManager[None]:
    """One worker at a time in the block, for the objects of ``catalog`` on an engine that has no
    lock of its own (ClickHouse)."""
    work = _attaching.get()
    return nullcontext() if work is None else work.one_at_a_time(f"provisa.attach/{catalog}")


def connection_of(source: Any) -> str:
    """``source``'s connection as one comparable text: its type and :data:`_FIELDS`, an absent
    one and an empty one the same (a configuration says '' where a row says NULL)."""
    kind = source.type.value
    held = [getattr(source, name, None) or None for name in _FIELDS]
    return json.dumps([kind, *held], sort_keys=True, default=str)


def connection_mark(source: Any) -> str:
    """What an engine object made for ``source`` carries of its resolved connection: a slow
    digest salted with the catalog name, as the engine's other users can read it and the
    connection holds a password."""
    from provisa.core.secrets import resolve_secret_fields

    # A replica build hands its source over with the hints as written; the walk resolves them.
    hints = resolve_secret_fields(getattr(source, "federation_hints", None) or {})
    fields = {name: getattr(source, name, None) or None for name in _FIELDS}
    fields["federation_hints"] = hints or None
    return _digest(json.dumps(fields, sort_keys=True, default=str), source.catalog)


def mark_at(mark: str, endpoint: str | None) -> str:
    """The connection mark ``mark`` with where the source's server listens, for an object that
    dials a server of this process's own (``endpoint``, its host and port): the object outlives the
    process, and the next one's server may listen elsewhere."""
    return mark if endpoint is None else f"{mark}@{endpoint}"


def connection_marked(held: str) -> str:
    """The connection's part of an engine object's mark, without where its server listens."""
    return held.partition("@")[0]


def catalog_mark(statement: str, catalog: str) -> str:
    """What is recorded of the statement that made the engine catalog ``catalog``, which holds its
    connection's credential: a slow digest salted with the catalog name (``attach_record``)."""
    return _digest(statement, catalog)


@functools.lru_cache(maxsize=1024)
def _digest(connection: str, catalog: str) -> str:
    made = hashlib.pbkdf2_hmac("sha256", connection.encode(), catalog.encode(), _MARK_ROUNDS)
    return _MARK_PREFIX + made.hex()


def is_prods(catalog: str) -> bool:
    """Whether ``catalog`` names an attach that is not the bound environment's own: work bound to
    an environment reads its own sources under names carrying it (``org_prefixed_catalog``)."""
    from provisa.compiler.naming import org_prefixed_catalog
    from provisa.core.environments import PROD
    from provisa.core.request_context import active_env, require_current_org

    env = active_env()
    if env == PROD:
        return False
    org = require_current_org()
    return not catalog.startswith(org_prefixed_catalog(org, "", default_org=org, env=env))
