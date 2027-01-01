# Copyright (c) 2026 Kenneth Stott
# Canary: 57267b6a-114e-49bc-92cd-ba8c657ddf3d
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The fetch cache of an attached built-in code read (REQ-2267, amended 2026-12-07, ATTACHED
READS HONOUR THE TTL).

An engine reads an attached OpenAPI or remote GraphQL table through the source's pgwire sidecar
(codesource/pgwire_sidecar.py), whose every call is run here: the call's request -- its function,
its arguments and what the statement pushed into it (filters, order, limit, columns) -- is what
the code sends its remote. The call's answer, the Arrow IPC batches its worker gave, is kept in
the existing cache store (Redis, REQ-544) keyed by the source, the code that answered it, what
that code reads with and the pushed request, and held for the table's ``cache_ttl``: a read within
the TTL sends no remote request. The rows kept are the source's before governance, which the engine applies on every read.

The entry is kept under the acting org's place (``cache.tenancy.cache_place``: org, environment
and region), not its loaded model: the model stamp advances with writes a read itself makes, so an
entry scoped to it would be missed by the very next read. What decides the answer is in the key
instead -- the code that answers it (its content hash, changed with the source's spec or code),
the credential it calls its remote with (REQ-1914: ``services.reads_with``, a reference the code
never holds, so another account's rows are another entry), the pushed request (the table's
columns among it) and the TTL held -- so a table whose columns or TTL change reads a new entry; an entry lives no longer than its TTL. A cache store that keeps
nothing (caching disabled) keeps no answer.

Which reads are kept. A table call (not a stream's) of a source of :data:`FETCH_CACHED_TYPES`,
whose registered tables read by that function all declare a ``cache_ttl`` above 0, their own or
their source's: the shortest is the hold. A table that declares none, or 0, asks its source on
every read; one that never expires (-1) is kept for good on its replica, never attached."""

# Requirements: REQ-2267, REQ-544
from __future__ import annotations

import asyncio
import hashlib
import json
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

#: REQ-2267 (amended 2026-12-07): the built-in code source types whose attached reads are kept.
#: REQ-2491: a gRPC source's attached reads too, as its Python client's answers were cached.
FETCH_CACHED_TYPES = frozenset({"openapi", "graphql_remote", "grpc_remote"})

#: The part of a fetch entry's key after its scope: what tells it from a response entry.
_KEY_PREFIX = "fetch:"
_LENGTH = struct.Struct(">I")


@dataclass(frozen=True)
class Kept:
    """Where one call's answer is kept: its key and scope, how long, and the tables it reads."""

    key: str
    tenant: str
    ttl: int


def request_key(source_id: str, content_hash: str, reads_with: str, ttl: int, message: dict) -> str:
    """The key of a sidecar ``call`` message's answer: the source, the code answering it, what
    that code reads with (``services.reads_with``), the TTL it is held for, and the request --
    function, kind, arguments and the pushed read context -- as the sidecar sent it."""
    request = [
        source_id,
        content_hash,
        reads_with,
        ttl,
        message["export"],
        message["kind"],
        message["args"],
        message["names"],
        message.get("context"),
    ]
    digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    return f"{_KEY_PREFIX}{digest}"


def encode(ipcs: list[bytes]) -> bytes:
    """A call's IPC batches as one value: each one's length before it."""
    return b"".join(_LENGTH.pack(len(ipc)) + ipc for ipc in ipcs)


def decode(data: bytes) -> list[bytes]:
    """The IPC batches :func:`encode` joined, in order."""
    ipcs: list[bytes] = []
    at = 0
    while at < len(data):
        (size,) = _LENGTH.unpack_from(data, at)
        at += _LENGTH.size
        ipcs.append(data[at : at + size])
        at += size
    return ipcs


def _table_ttl(state: Any, table: dict) -> int | None:
    """The table's ``cache_ttl``: its own, else its source's (``attach.answered_live`` reads the
    same)."""
    declared = table.get("cache_ttl")
    if declared is None:
        declared = state.source_cache[table["source_id"]]["cache_ttl"]
    return None if declared is None else int(declared)


class FetchCache:
    """The fetch cache of one dev-mode source's sidecar, in the org and environment it serves: the
    environment's tables give the TTL, and its place holds the entry.
    ``reads_with`` is the sidecar's own (``Prepared.reads_with``), not the source's as stored now:
    a sidecar still answering as the account before keeps its answers under that account."""

    def __init__(
        self,
        org_id: str,
        env: str,
        source_id: str,
        source_type: str,
        content_hash: str,
        reads_with: str,
    ) -> None:
        self.org_id = org_id
        self.env = env
        self.source_id = source_id
        self.source_type = source_type
        self.content_hash = content_hash
        self.reads_with = reads_with

    def _bound(self, work: Callable[[Any], Any]) -> Any:
        """``work(state)`` with this sidecar's org and environment bound: a sidecar call runs on a
        thread of its own, outside any request."""
        from provisa.api.app import state
        from provisa.core.request_context import serving

        with serving(self.org_id, self.env):
            return work(state)

    def plan(self, message: dict) -> Kept | None:
        """Where the answer of the sidecar ``call`` ``message`` is kept, or None for a call
        whose answer is not (see the module's doc)."""
        if self.source_type not in FETCH_CACHED_TYPES or message["kind"] != "table":
            return None
        return self._bound(lambda state: self._plan(state, message))

    def _plan(self, state: Any, message: dict) -> Kept | None:
        from provisa.cache.tenancy import cache_place
        from provisa.codesource.table import export_of

        if not state.response_cache_store.stores_results:
            return None  # caching disabled: the store keeps nothing
        tables = [
            t
            for t in state.tables
            if t["source_id"] == self.source_id and export_of(t) == message["export"]
        ]
        ttls = [_table_ttl(state, t) for t in tables]
        if not ttls or any(ttl is None or ttl <= 0 for ttl in ttls):
            return None
        ttl = min(ttl for ttl in ttls if ttl is not None)
        return Kept(
            key=request_key(self.source_id, self.content_hash, self.reads_with, ttl, message),
            tenant=cache_place(state),
            ttl=ttl,
        )

    def get(self, kept: Kept) -> list[bytes] | None:
        """The answer kept at ``kept``, or None when none is held."""

        def _get(state: Any) -> Any:
            return asyncio.run(state.response_cache_store.get(kept.key, tenant_id=kept.tenant))

        held = self._bound(_get)
        return None if held is None else decode(held.data)

    def put(self, kept: Kept, ipcs: list[bytes]) -> None:
        """Keep the call's answer ``ipcs`` at ``kept``, for its TTL."""

        def _put(state: Any) -> None:
            asyncio.run(
                state.response_cache_store.set(
                    kept.key, encode(ipcs), kept.ttl, tenant_id=kept.tenant
                )
            )

        self._bound(_put)
