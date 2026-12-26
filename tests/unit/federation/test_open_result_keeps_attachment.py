# Copyright (c) 2026 Kenneth Stott
# Canary: ce311b27-8831-4a2b-a5e8-eef7bc6a1fa5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A result open while its source is released or attached again reads to its end (REQ-1914,
REQ-2267).

DuckDB's sqlite scan looks its database up by name when the scan starts, and a scan of a UNION ALL's
second branch, or of a subquery, starts after the result is open (with one thread). A release that
detached the database at once left such a scan with no database of the name ("Attached SQLite
database not found"), and an attach again under the same name gave it another database of the name
("already used by a different database in this transaction"). Each attachment has its own alias,
and one released is detached when the last result open at its release ends.
"""

# Requirements: REQ-1914, REQ-2267
from __future__ import annotations

import threading
from typing import Any

import duckdb
import pytest

from provisa.codehost.duckdb_sql import engine_error
from tests.bound_statements import duck
from tests.unit.federation import test_attach_replaced_between_statements as replaced

pytestmark = pytest.mark.unit

# The fixtures of the attach-replacement tests: a runtime, and the two tables of a SQLite source.
runtime = replaced.runtime
shop = replaced.shop
_attach = replaced._attach

READS = {
    "union": (
        'SELECT x FROM "shop"."main"."a" UNION ALL SELECT x FROM "shop"."main"."b"',
        sorted(list(range(100)) * 2),
    ),
    "subquery": (
        'SELECT x FROM "shop"."main"."a" WHERE x < (SELECT max(x) FROM "shop"."main"."b")',
        list(range(99)),
    ),
}


def _databases(runtime) -> set[str]:
    cur = runtime._con.cursor()
    try:
        return {
            row[0] for row in cur.execute("SELECT database_name FROM duckdb_databases()").fetchall()
        }
    finally:
        cur.close()


def _drain(runtime, how: str, sql: str) -> list[int]:
    if how == "run_sync":
        return sorted(row[0] for row in runtime.run_sync(duck(sql)).rows)
    return sorted(
        r["x"] for batch in runtime.run_arrow_stream(duck(sql))[1] for r in batch.to_pylist()
    )


@pytest.mark.parametrize("attached_again", [True, False], ids=["attached-again", "released"])
@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", ["run_sync", "run_arrow_stream"])
def test_an_open_result_reads_to_its_end_while_its_source_is_replaced(
    how, read, attached_again, runtime, shop, monkeypatch
):
    runtime._con.cursor().execute("SET GLOBAL threads=1")  # the later scans start after opening
    _attach(runtime, shop)
    before = _databases(runtime)
    opened = runtime._open_stream

    def _replace() -> None:
        runtime.release_source("shop", "shop")
        if attached_again:
            _attach(runtime, shop)

    def _opened_then_replaced(*args: Any) -> Any:
        stream = opened(*args)
        replacer = threading.Thread(target=_replace)
        replacer.start()
        replacer.join(30)
        assert not replacer.is_alive()  # a release never waits for an open result
        return stream

    monkeypatch.setattr(runtime, "_open_stream", _opened_then_replaced)
    sql, rows = READS[read]
    assert _drain(runtime, how, sql) == rows
    monkeypatch.undo()
    # The attachment the result read is let go with it; the one made since is the source's now.
    after = _databases(runtime)
    if attached_again:
        assert len(after) == len(before)
        assert _drain(runtime, how, sql) == rows
    else:
        assert after == before - {"shop", "_src_shop"}


def test_a_release_with_no_result_open_detaches_at_once(runtime, shop):
    _attach(runtime, shop)
    runtime.release_source("shop", "shop")
    assert "_src_shop" not in _databases(runtime)
    _attach(runtime, shop)
    assert "_src_shop" in _databases(runtime)  # the alias is free again


def test_a_transaction_context_error_met_in_a_later_batch_is_a_transaction_exception():
    message = (
        'TransactionContext Error: Database name "_src_shop" was already used by a different '
        "database in this transaction"
    )
    raised = engine_error(OSError(message))
    assert isinstance(raised, duckdb.TransactionException)
    assert str(raised) == message
