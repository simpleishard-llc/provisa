# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2b4d61-7f3a-4c09-b5e8-1a6d9c0f2e73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A COPY FROM STDIN that failed on a source that cannot roll it back has written rows: what
follows a write (cached answers dropped, views over the table marked stale, its change event) runs
as it does after a load that succeeded, and the client is still told that rows may remain
(REQ-586). A load that failed whole wrote nothing, and nothing follows it."""

# Requirements: REQ-080, REQ-586

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any, cast

import pytest

from provisa.executor.drivers.row_load import RowLoad, RowsMayRemain
from provisa.pgwire import copy_handler
from provisa.pgwire.copy_handler import CopyHandler

_TABLE = SimpleNamespace(
    table_id=7,
    table_name="orders",
    source_id="src",
    schema_name="public",
    original_table_name=None,
)


class _Refused(Exception):
    sqlstate = "23505"


def _may_remain() -> RowsMayRemain:
    refused = _Refused("duplicate key")
    failure = RowsMayRemain(
        cast("RowLoad", SimpleNamespace(table="orders", standing_for=None)), refused
    )
    failure.__cause__ = refused
    return failure


@pytest.fixture
def copy(monkeypatch) -> Any:
    """A COPY FROM through every step of the handler but the source's write, which ``insert``
    stands for; ``written`` records each run of what follows a write."""
    from provisa.api import org_runtime, role_surface
    from provisa.api.data import table_written
    from provisa.compiler import write_admission
    from provisa.core import request_context
    from provisa.pgwire import governed_plan
    from provisa.security import rights

    written: list[int] = []
    run = SimpleNamespace(written=written, insert=None, after=None)

    async def _after(state, *, table_id, table_name, source_id):
        written.append(table_id)
        if run.after is not None:
            raise run.after

    async def _insert(*_args: Any, **_kwargs: Any) -> int:
        assert run.insert is not None
        raise run.insert

    monkeypatch.setattr(
        copy_handler, "state", SimpleNamespace(roles={}, surfaces={"r": None}, contexts={"r": None})
    )
    monkeypatch.setattr(org_runtime, "sources_of", lambda _state: None)
    monkeypatch.setattr(copy_handler, "_find_table_meta", lambda *_a: (_TABLE, ["id"]))
    monkeypatch.setattr(write_admission, "admit_rows", lambda *_a: None)
    monkeypatch.setattr(governed_plan, "role_governance", lambda *_a: None)
    monkeypatch.setattr(rights, "require_role", lambda *_a: None)
    monkeypatch.setattr(role_surface, "built_surface", lambda _s: None)
    monkeypatch.setattr(request_context, "session_vars_for", lambda _r: None)
    monkeypatch.setattr(CopyHandler, "_approved", lambda self, *a: None)
    monkeypatch.setattr(CopyHandler, "_send_copy_in_response", lambda self, fmt: None)
    monkeypatch.setattr(CopyHandler, "_read_copy_in", lambda self: b"1\n")
    monkeypatch.setattr(copy_handler, "_insert_rows", _insert)
    monkeypatch.setattr(
        copy_handler, "run_on_connection_loop", lambda coro, timeout: asyncio.run(coro)
    )
    monkeypatch.setattr(table_written, "after_table_written", _after)

    def _load() -> int:
        handler = CopyHandler(SimpleNamespace(rfile=io.BytesIO(), wfile=io.BytesIO()))
        ctx: Any = SimpleNamespace(session=SimpleNamespace(role_id="r"))
        return handler._handle_copy_from(
            ctx, "COPY orders FROM STDIN", None, "orders", None, "text", "r"
        )

    run.load = _load
    return run


def test_a_load_whose_rows_may_remain_is_followed_as_a_write(copy):
    copy.insert = _may_remain()
    with pytest.raises(RowsMayRemain, match="may remain"):
        copy.load()
    assert copy.written == [7]


def test_a_load_that_failed_whole_is_followed_by_nothing(copy):
    copy.insert = _Refused("duplicate key")
    with pytest.raises(_Refused):
        copy.load()
    assert copy.written == []


def test_the_client_is_told_rows_may_remain_when_what_follows_fails_too(copy, caplog):
    """The load's own error is what the client is told; the failure of what follows is logged."""
    copy.insert = _may_remain()
    copy.after = RuntimeError("cache unreachable")
    with pytest.raises(RowsMayRemain, match="may remain"):
        copy.load()
    assert copy.written == [7]
    assert "cache unreachable" in caplog.text
