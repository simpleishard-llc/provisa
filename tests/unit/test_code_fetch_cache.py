# Copyright (c) 2026 Kenneth Stott
# Canary: 320c25ea-7d89-452a-9dde-f201e571e171
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2267 (amended 2026-12-07, ATTACHED READS HONOUR THE TTL): an attached built-in code read
(openapi, graphql_remote) keeps its pushed request's answer in the cache store, keyed by the
source and the pushed request, held for the table's cache_ttl: a read within the TTL sends no
request to the code. The sidecar's every call is run by the bridge, which these tests drive as the
sidecar does, over a socket pair."""

# Requirements: REQ-2267

from __future__ import annotations

import json
import socket
from types import SimpleNamespace

import pytest

from provisa.cache.store import NoopCacheStore, RedisCacheStore
from provisa.codehost import front
from provisa.codesource import fetch_cache
from provisa.codesource.fetch_cache import FetchCache
from provisa.codesource.pgwire_sidecar import _Bridge

pytestmark = pytest.mark.unit

_TYPES = {"hasura": "graphql_remote", "shop": "python"}
_CONTEXT = {"filters": [{"column": "id", "op": "in", "value": [1, 3]}], "columns": ["id"]}


class _Worker:
    """The source's worker: each call it is asked counted, its rows two IPC batches."""

    def __init__(self, second: bytes = b"batch-2") -> None:
        self.calls: list[tuple] = []
        self.second = second

    def batches(self, export, kind, args, names, *, schema, takes, context):
        self.calls.append((export, kind, args, names, context))
        yield b"batch-1:" + json.dumps(context).encode()
        yield self.second


@pytest.fixture
def state(monkeypatch):
    """The app state a sidecar call reads, in the org its sidecar was prepared for: one remote
    GraphQL table ``albums`` (cache_ttl 300) and one ``tracks`` that declares none."""
    from provisa.api import app
    from provisa.core.redis_factory import make_redis

    # The embedded store is one per process: each test starts from an empty one.
    make_redis(None, decode_responses=False).client().flushall()
    held = SimpleNamespace(
        source_cache={"hasura": {"cache_ttl": None}, "shop": {"cache_ttl": 300}},
        tables=[
            {"id": 7, "source_id": "hasura", "table_name": "albums", "cache_ttl": 300},
            {"id": 8, "source_id": "hasura", "table_name": "tracks", "cache_ttl": None},
            {"id": 9, "source_id": "shop", "table_name": "orders", "cache_ttl": None},
        ],
        response_cache_store=RedisCacheStore(None),  # the embedded store (REQ-829)
        model_stamp=1,
    )
    monkeypatch.setattr(app, "state", held)
    return held


def _call(call_id: int, export: str, context: dict = _CONTEXT, kind: str = "table") -> dict:
    return {
        "op": "call",
        "id": call_id,
        "window": 8,
        "export": export,
        "kind": kind,
        "args": [],
        "names": [],
        "schema": "s",
        "context": context,
    }


class _Sidecar:
    """The sidecar's end of one connection: sends calls, reads each one's answer to its end."""

    def __init__(
        self,
        worker: _Worker,
        source_id: str,
        content_hash: str = "h1",
        reads_with: str = "account-a",
    ) -> None:
        self.mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.bridge = _Bridge(
            theirs,
            lambda: worker,
            {"op": "hello"},
            "test-bridge",
            lambda: {},
            FetchCache("acme", "prod", source_id, _TYPES[source_id], content_hash, reads_with),
        )
        assert json.loads(front.read_body(self.mine)[1:])["op"] == "hello"

    def ask(self, message: dict) -> list[bytes]:
        self.mine.sendall(front.frame(message))
        rows: list[bytes] = []
        while True:
            body = front.read_body(self.mine)
            assert body is not None
            if body[:1] == b"J":  # a message: the call's end
                done = json.loads(body[1:])
                assert done["op"] == "end", done
                return rows
            assert body[:1] == b"A"  # a batch of rows: its call's id, then its IPC bytes
            rows.append(body[1 + 8 :])

    def close(self) -> None:
        self.bridge.close()
        self.mine.close()


@pytest.fixture
def worker():
    return _Worker()


def test_a_read_within_the_ttl_sends_no_request_to_the_code(state, worker):
    sidecar = _Sidecar(worker, "hasura")
    try:
        first = sidecar.ask(_call(1, "albums"))
        assert sidecar.ask(_call(2, "albums")) == first
    finally:
        sidecar.close()
    assert len(worker.calls) == 1
    assert first == [b"batch-1:" + json.dumps(_CONTEXT).encode(), b"batch-2"]


def test_another_pushed_request_is_its_own_entry(state, worker):
    sidecar = _Sidecar(worker, "hasura")
    other = {"filters": [{"column": "id", "op": "eq", "value": 2}], "columns": ["id"]}
    try:
        sidecar.ask(_call(1, "albums"))
        sidecar.ask(_call(2, "albums", other))
        sidecar.ask(_call(3, "albums", other))
    finally:
        sidecar.close()
    assert [c[4] for c in worker.calls] == [_CONTEXT, other]


def test_the_entry_is_held_for_the_tables_ttl_in_the_orgs_place(state):
    kept = FetchCache("acme", "prod", "hasura", _TYPES["hasura"], "h1", "account-a").plan(
        _call(1, "albums")
    )
    assert kept is not None
    assert kept.ttl == 300
    assert kept.tenant.startswith("acme")
    assert kept.key.startswith("fetch:")


def test_a_table_with_no_ttl_asks_its_code_every_read(state, worker):
    sidecar = _Sidecar(worker, "hasura")
    try:
        sidecar.ask(_call(1, "tracks"))
        sidecar.ask(_call(2, "tracks"))
    finally:
        sidecar.close()
    assert len(worker.calls) == 2


def test_a_code_source_not_built_in_is_not_kept(state):
    """Only the built-in types the amendment names (openapi, graphql_remote) are kept, and gRPC,
    read live by default through its built-in code (REQ-2491 (4))."""
    assert fetch_cache.FETCH_CACHED_TYPES == frozenset({"openapi", "graphql_remote", "grpc_remote"})
    assert (
        FetchCache("acme", "prod", "shop", _TYPES["shop"], "h1", "account-a").plan(
            _call(1, "orders")
        )
        is None
    )


def test_a_stream_call_is_not_kept(state):
    assert (
        FetchCache("acme", "prod", "hasura", _TYPES["hasura"], "h1", "account-a").plan(
            _call(1, "albums", kind="stream")
        )
        is None
    )


def test_a_cache_store_that_keeps_nothing_keeps_no_answer(state, worker):
    state.response_cache_store = NoopCacheStore()
    sidecar = _Sidecar(worker, "hasura")
    try:
        sidecar.ask(_call(1, "albums"))
        sidecar.ask(_call(2, "albums"))
    finally:
        sidecar.close()
    assert len(worker.calls) == 2


def test_the_model_stamp_moving_keeps_the_entry(state, worker):
    """A read itself may advance the model stamp: the next read within the TTL still finds it."""
    sidecar = _Sidecar(worker, "hasura")
    try:
        sidecar.ask(_call(1, "albums"))
        state.model_stamp = 2
        sidecar.ask(_call(2, "albums"))
    finally:
        sidecar.close()
    assert len(worker.calls) == 1


def test_a_changed_ttl_reads_a_new_entry(state, worker):
    sidecar = _Sidecar(worker, "hasura")
    try:
        sidecar.ask(_call(1, "albums"))
        state.tables[0]["cache_ttl"] = 60
        sidecar.ask(_call(2, "albums"))
    finally:
        sidecar.close()
    assert len(worker.calls) == 2


def test_the_code_changed_reads_a_new_entry(state, worker):
    first, second = _Sidecar(worker, "hasura", "h1"), _Sidecar(worker, "hasura", "h2")
    try:
        first.ask(_call(1, "albums"))
        second.ask(_call(2, "albums"))
    finally:
        first.close()
        second.close()
    assert len(worker.calls) == 2


def test_the_credential_changed_reads_a_new_entry(state):
    """The same code called as another account: the rows kept of the one before never answer it,
    and the first account's read within the TTL still finds its own."""
    old, new = _Worker(b"account-a"), _Worker(b"account-b")
    first = _Sidecar(old, "hasura", reads_with="account-a")
    second = _Sidecar(new, "hasura", reads_with="account-b")
    try:
        before = first.ask(_call(1, "albums"))
        after = second.ask(_call(2, "albums"))
        assert first.ask(_call(3, "albums")) == before
        assert second.ask(_call(4, "albums")) == after
    finally:
        first.close()
        second.close()
    assert before[1] == b"account-a" and after[1] == b"account-b"
    assert len(old.calls) == len(new.calls) == 1


def test_encode_and_decode_keep_each_batch():
    ipcs = [b"", b"a", b"\x00" * 70000]
    assert fetch_cache.decode(fetch_cache.encode(ipcs)) == ipcs
