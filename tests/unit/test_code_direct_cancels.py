# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5219f60a-fa3c-4e45-a2e5-36e64ceacdd1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source's DIRECT read stops at the request's deadline (REQ-1882, REQ-1905).

The read's function answers at once; what runs on is DuckDB applying the statement to its rows. At
the deadline the read's cancel interrupts that statement, and the read ends in the timeout rather
than when DuckDB finishes.

The worker is a real host process (the Python host, this interpreter, unsandboxed); the source's
preparation is stood in with the code's manifest, read by the real reader."""

# Requirements: REQ-1882, REQ-1905, REQ-2100
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import textwrap
import time
from types import SimpleNamespace

import pytest

from provisa.codehost import residual
from provisa.codesource import source as code_source
from provisa.codesource import worker as w
from provisa.codesource.manifest import PYTHON_RULES, read_manifest
from provisa.core import request_deadline
from provisa.python.source import HOST, READER
from provisa.transpiler.bind_style import TREE
from tests.bound_statements import bound

pytestmark = pytest.mark.unit

#: Rows enough that DuckDB's three-way join of them takes far longer than the deadline.
_ROWS = 2000
_DEADLINE_S = 1.0
#: The deadline and a margin: the interrupted statement ends well inside it, and the unbounded
#: one (the join of _ROWS rows three ways, past ten seconds) well outside it.
_ENDED_BY_S = _DEADLINE_S + 4.0

CODE = f"""
from dataclasses import dataclass


@dataclass
class Id:
    id: int


def ids() -> list[Id]:
    \"\"\"@table\"\"\"
    return [Id(i) for i in range({_ROWS})]
"""

TABLE = {
    "id": 1,
    "table_name": "ids",
    "source_id": "ids-src",
    "schema_name": "main",
    "query_template": None,
    "arguments": None,
    "columns": [
        {
            "column_name": "id",
            "name": "id",
            "data_type": "bigint",
            "path": None,
            "native_filter_type": None,
            "native_filter_required": None,
        }
    ],
}


@pytest.fixture(autouse=True)
def _bounded():
    from provisa.codesource.worker import duckdb_bounds
    from provisa.core.org_files import data_dir

    residual.configure(**duckdb_bounds(), spill_dir=str(data_dir() / "code-spill"))


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    code = tmp_path / "code"
    code.mkdir()
    (code / "ids.py").write_text(textwrap.dedent(CODE))
    done = subprocess.run(
        [sys.executable, "-I", str(READER), str(code), "ids"], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    manifest = read_manifest(json.loads(done.stdout), PYTHON_RULES)
    command = w.HostCommand(
        argv=lambda address: [sys.executable, "-I", str(HOST), address, str(code), "ids"],
        env=w.private_environment(PYTHONDONTWRITEBYTECODE="1"),
        cwd=code,
    )
    ready = code_source.Prepared("ids-src", "h1", manifest, command, "acme")
    source = SimpleNamespace(id="ids-src", type=SimpleNamespace(value="python"), mapping={})

    async def _registered(_state):
        return [source]

    async def _prepare(*_args):
        return ready

    async def _context(_state):
        return None

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _registered)
    monkeypatch.setattr(code_source, "prepare", _prepare)
    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(
        "provisa.api.app.state",
        SimpleNamespace(tables=[TABLE], source_types={"ids-src": "python"}),
    )
    yield ready
    w.pool.stop_source("ids-src")


def _driver():
    from provisa.codesource.direct import CodeDriver

    driver = CodeDriver()
    driver.bind_source("ids-src")
    return driver.reading_as(None)


def test_a_code_sources_read_stops_at_the_requests_deadline(prepared):
    # A predicate the optimizer cannot prove empty from the columns' statistics: the join of the
    # rows three ways runs whole.
    statement = bound(
        "SELECT count(*) AS n FROM main.ids AS a, main.ids AS b, main.ids AS c "
        "WHERE hash(a.id, b.id, c.id) = 0",
        style=TREE,
        dialect="duckdb",
    )
    started = time.monotonic()
    with request_deadline.within(_DEADLINE_S), pytest.raises(TimeoutError):
        asyncio.run(_driver().execute(statement))
    took = time.monotonic() - started
    assert took < _ENDED_BY_S, f"the read ran {took:.1f}s past a {_DEADLINE_S}s deadline"


def test_a_code_sources_read_within_its_deadline_answers(prepared):
    """The cancel registered for the read ends nothing that finishes in time."""
    statement = bound("SELECT count(*) AS n FROM main.ids", style=TREE, dialect="duckdb")
    with request_deadline.within(60):
        answer = asyncio.run(_driver().execute(statement))
    assert answer.rows == [(_ROWS,)]
