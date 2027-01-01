# Copyright (c) 2026 Kenneth Stott
# Canary: 53dd4b8c-7ddb-4661-99da-ebcd1234095a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-1999): MotherDuck as the engine's store. The DuckDB engine attaches a MotherDuck
database as ``mat_store`` on its own connection, lands a replica into it with the embedded store's
statements, and a statement reads it there in place.

Writes to the account: each run works in a scratch database of its own, dropped when it ends
(tests/integration/motherduck_account.py, scratch_database). Needs MOTHERDUCK_API_TOKEN
(tests/env_creds loads it locally; the warehouse lane's secret in CI)."""

# Requirements: REQ-1999

from __future__ import annotations

import duckdb
import pytest

from tests.bound_statements import duck
from tests.integration.motherduck_account import scratch_database, token

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]


def _account(md_token: str) -> duckdb.DuckDBPyConnection:
    """A connection signed in to the account with every database attached (``md:``)."""
    from provisa.federation.duckdb_extensions import load_extension

    con = duckdb.connect()
    load_extension(con, "motherduck")
    con.execute("SET GLOBAL motherduck_token = ?", [md_token])
    con.execute("ATTACH 'md:'")
    return con


@pytest.fixture
def scratch():
    with scratch_database(token(), []) as name:
        yield name, token()


def test_a_replica_lands_in_the_motherduck_store_and_is_read_there_in_place(scratch):
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    name, md_token = scratch
    runtime = DuckDBFederationRuntime(
        materialize_dsn=f"motherduck:///{name}?motherduck_token={md_token}"
    )
    try:
        assert runtime.ensure_materialize_attached() == "mat_store"
        broker = runtime._store_broker  # noqa: SLF001
        columns = [("id", "INTEGER"), ("region", "VARCHAR")]
        broker.reconcile("replicas", "orders", columns)
        broker.land(
            "replicas",
            "orders",
            columns,
            [{"id": 1, "region": "north"}, {"id": 2, "region": "south"}],
            "none",
            None,
        )
        read = duck('SELECT id, region FROM mat_store."replicas"."orders" ORDER BY id')
        rows = list(runtime.run_sync(read).rows)
        assert rows == [(1, "north"), (2, "south")]
        # In place: the statement names the store, no per-statement copy of it is made.
        text, _, _ = runtime._prepared(read, deadline_s=None)  # noqa: SLF001
        assert 'mat_store."replicas"."orders"' in text
    finally:
        runtime.close()
    # And it is MotherDuck's: another connection to the account reads what the engine landed.
    con = _account(md_token)
    try:
        assert con.execute(f'SELECT count(*) FROM "{name}"."replicas"."orders"').fetchone() == (2,)
    finally:
        con.close()
