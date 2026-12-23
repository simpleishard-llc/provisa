# Copyright (c) 2026 Kenneth Stott
# Canary: 2c7a5e91-6d3f-4b08-8e14-9a0b7f5d1c62
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Test-only tap on the SQL a real server hands to its source drivers and its engine.

Installed by ``tests.integration.driver_sql_tap_app`` after the app is imported. It changes no
behaviour: every wrapper calls straight through. It appends one JSON line per statement to
``$PROVISA_TEST_DRIVER_SQL_TAP``:

- ``source``: the statement a source's own driver receives — ``SourceHandles.execute`` (the buffered
  DIRECT read) and ``SourceHandles.open_stream`` (the streamed DIRECT read);
- ``engine``: the physical statement the federation engine receives —
  ``EngineRuntime.execute_engine`` / ``execute_engine_sync``;
- ``sqlglot``: one record per SQL tokenization (every parse starts with one) and per expression
  tree copy, with the provisa frame that asked for it — what a request spends re-deriving a
  statement it has already compiled.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from typing import Any

_out_fd: int | None = None


def _write(terminal: str, sql: Any, source_id: Any = None, params: Any = None) -> None:
    assert _out_fd is not None
    record = {
        "terminal": terminal,
        "source_id": source_id,
        "sql": str(sql),
        "params": [repr(p) for p in (params or [])],  # the values bound to the statement
    }
    os.write(_out_fd, (json.dumps(record) + "\n").encode())  # O_APPEND: one atomic write


# The provisa package directory (this file is <repo>/tests/driver_sql_tap.py).
_PACKAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "provisa")


def _provisa_caller() -> str:
    """``file:function`` of the nearest provisa-package frame on the stack (the sqlglot call's
    requester)."""
    frame = sys._getframe(3)  # past this function, _write_sqlglot and the wrapper
    while frame is not None:
        filename = frame.f_code.co_filename
        if filename.startswith(_PACKAGE + os.sep):
            return f"provisa/{os.path.relpath(filename, _PACKAGE)}:{frame.f_code.co_name}"
        frame = frame.f_back
    return "?"


def _diag_stack() -> list:
    out, frame = [], sys._getframe(3)
    while frame is not None:
        if frame.f_code.co_filename.startswith(_PACKAGE + os.sep):
            out.append(
                f"{os.path.relpath(frame.f_code.co_filename, _PACKAGE)}:{frame.f_code.co_name}"
            )
        frame = frame.f_back
    return out


def _write_sqlglot(op: str) -> None:
    assert _out_fd is not None
    record = {
        "terminal": "sqlglot",
        "op": op,
        "at": _provisa_caller(),
        "thread": threading.current_thread().name,
        "stack": _diag_stack(),
    }
    os.write(_out_fd, (json.dumps(record) + "\n").encode())


def _install_sqlglot_tap() -> None:
    from sqlglot.expressions import Expression
    from sqlglot.tokens import Tokenizer

    real_tokenize = Tokenizer.tokenize
    real_deepcopy = Expression.__deepcopy__

    def tokenize(self, sql):  # type: ignore[no-untyped-def]
        _write_sqlglot("tokenize")
        return real_tokenize(self, sql)

    def deepcopy(self, memo):  # type: ignore[no-untyped-def]
        _write_sqlglot("copy")
        return real_deepcopy(self, memo)

    Tokenizer.tokenize = tokenize  # type: ignore[method-assign]
    Expression.__deepcopy__ = deepcopy  # type: ignore[method-assign]


def install(path: str) -> None:
    """Open the tap file and wrap the source-driver and engine terminals."""
    global _out_fd
    _out_fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)

    from provisa.executor.pool import SourceHandles
    from provisa.federation.runtime import EngineRuntime

    real_execute = SourceHandles.execute
    real_open_stream = SourceHandles.open_stream
    real_engine = EngineRuntime.execute_engine
    real_engine_sync = EngineRuntime.execute_engine_sync
    real_engine_lent = EngineRuntime.execute_engine_lent

    # REQ-913: a source terminal takes a BoundStatement written for its driver; an engine
    # terminal a physical tree or a BoundStatement. Each wrapper records the text and values the
    # terminal runs and hands the real terminal that same statement, so nothing is rendered twice.
    async def execute(self, source_id, statement):  # type: ignore[no-untyped-def]
        _write("source", statement.text, source_id, statement.values)
        return await real_execute(self, source_id, statement)

    async def open_stream(self, source_id, statement):  # type: ignore[no-untyped-def]
        _write("source", statement.text, source_id, statement.values)
        return await real_open_stream(self, source_id, statement)

    async def execute_engine(self, statement, **kwargs):  # type: ignore[no-untyped-def]
        bound = self._statement(statement)
        _write("engine", bound.text, None, bound.values)
        return await real_engine(self, bound, **kwargs)

    def execute_engine_sync(self, statement, **kwargs):  # type: ignore[no-untyped-def]
        bound = self._statement(statement)
        _write("engine", bound.text, None, bound.values)
        return real_engine_sync(self, bound, **kwargs)

    def execute_engine_lent(self, statement, **kwargs):  # type: ignore[no-untyped-def]
        _write("engine", statement.text, None, statement.values)
        return real_engine_lent(self, statement, **kwargs)

    SourceHandles.execute = execute  # type: ignore[method-assign]
    SourceHandles.open_stream = open_stream  # type: ignore[method-assign]
    EngineRuntime.execute_engine = execute_engine  # type: ignore[method-assign]
    EngineRuntime.execute_engine_sync = execute_engine_sync  # type: ignore[method-assign]
    EngineRuntime.execute_engine_lent = execute_engine_lent  # type: ignore[method-assign]
    _install_sqlglot_tap()
