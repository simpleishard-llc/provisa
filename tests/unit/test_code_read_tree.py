# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a2c6e-71d4-4b9a-a05e-c2d9e81b7f46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code read's statement as a tree (REQ-913, docs/arch/connector-read-tree.md): text is parsed
once where it enters a process -- a built image's front end parses the frame's statement, the
pgwire sidecar the engine's -- and the residual reads that tree for the function's arguments, its
read context and DuckDB's run over its rows. The frame is unchanged: Provisa still sends the
statement as DuckDB text."""

# Requirements: REQ-913, REQ-2100
from __future__ import annotations

import base64
import importlib
import struct
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pytest
import sqlglot

from provisa.codehost import front
from provisa.codesource.arrow_rows import schema_text

pytestmark = pytest.mark.unit

_ROWS = pa.schema([("id", pa.int64()), ("region", pa.utf8())])


def _ipc(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as stream:
        stream.write_table(table)
    return sink.getvalue().to_pybytes()


@pytest.fixture
def beside(monkeypatch, tmp_path):
    """The image's modules as its front end loads them, top-level beside it, its DuckDB bounded."""
    monkeypatch.syspath_prepend(str(Path(front.__file__).parent))
    # Fresh modules of their own, so their DuckDB spills where this test says.
    for name in ("residual", "pgfront"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    statement = importlib.import_module("residual")
    statement.configure(memory_mb=256, threads=1, spill_cap_mb=256, spill_dir=str(tmp_path))
    return statement


@pytest.fixture
def parses(monkeypatch):
    """Every SQLGlot parse of text, counted."""
    said: list[str] = []
    real = sqlglot.parse_one

    def counted(sql, *args, **kwargs):
        said.append(sql)
        return real(sql, *args, **kwargs)

    monkeypatch.setattr(sqlglot, "parse_one", counted)
    return said


def test_the_image_front_end_parses_the_frames_statement_once(beside, parses):
    worker = object.__new__(front.Worker)
    # The lock its _attach gives it: a residual's interrupt is recorded under it (REQ-1905).
    worker._lock = threading.Lock()
    rows = pa.table({"id": [1, 2, 3], "region": ["EU", "US", "EU"]}, schema=_ROWS)
    arguments = pa.table({"as_of": ["2026"]})
    worker._frames = lambda _lane, own, credit=False: iter(  # type: ignore[method-assign]
        [{"op": "rows", "id": own, "arrow": _ipc(rows)}, {"op": "end", "id": own}]
    )
    sent: list[bytes] = []
    connection = SimpleNamespace(send=sent.append)
    lane = SimpleNamespace(send=lambda _message: None)
    sql = "SELECT id FROM main.scores WHERE region = 'EU' AND _nf_as_of = '2026' ORDER BY id"
    worker._answer(
        connection,  # type: ignore[arg-type]
        7,
        lane,  # type: ignore[arg-type]
        1,
        {
            "sql": sql,
            "dialect": "duckdb",
            "table": "scores",
            "schema": schema_text(_ROWS),
            "arguments": base64.b64encode(_ipc(arguments)).decode(),
        },
        front._Running(True, 16),
    )
    assert parses == [sql]
    answered = [
        pa.ipc.open_stream(pa.py_buffer(f[4 + 1 + 8 :])).read_all()
        for f in sent
        if f[4:5] == b"A" and struct.unpack(">Q", f[5:13])[0] == 7
    ]
    assert pa.concat_tables(answered).column("id").to_pylist() == [1, 3]


def test_the_pgwire_sidecar_parses_the_engines_statement_once(beside, parses, monkeypatch):
    pgfront = importlib.import_module("pgfront")
    rows = pa.table({"id": [1, 2, 3], "region": ["EU", "US", "EU"]}, schema=_ROWS)
    called: list[tuple] = []

    class _Worker:
        def read(self, function, args, names, schema, *, takes, context):
            called.append((function, args, names, context))
            yield _ipc(rows)

        def settle_bounds(self) -> None:
            return None

    table = {
        "parameters": [{"parameter": "as_of", "type": "text"}],
        "columns": [{"name": "id"}, {"name": "region"}],
        "schema": schema_text(_ROWS),
        "takes": ["inputs"],
    }
    catalog = SimpleNamespace(
        names={"scores": table},
        schemas=("public",),
        answered=lambda *_a: None,
        reads=lambda t: ("scores", t.name) if t.name == "scores" else None,
    )
    session = pgfront.FrontSession(_Worker())
    session.use(catalog)
    sql = 'SELECT "id" FROM "public"."scores" WHERE "region" = $1 AND "_nf_as_of" = $2'
    result = session.execute_sql(sql, ["EU", "2026"])
    answered = result.reader.read_all()
    assert parses == [sql]
    assert answered.column("id").to_pylist() == [1, 3]
    ((function, args, names, context),) = called
    # The bound values are the tree's literal nodes: the function's argument and its filter.
    assert (function, args, names) == ("scores", ["2026"], ["as_of"])
    assert context["filters"] == [{"column": "region", "op": "eq", "value": "EU"}]
