# Copyright (c) 2026 Kenneth Stott
# Canary: 8c1f4e27-5b3a-4d60-9e82-1f7a0c5d3b94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source attached on DuckDB loads the extension of the connector that reaches it: the
source's own (its code host, a Postgres catalog), never one looked up by its type alone, which
for a type the engine reaches only through the code host (Trino, REQ-2486) is none."""

# Requirements: REQ-2486, REQ-2267

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.core.models import SourceType
from provisa.federation.duckdb_quoting import attach, attach_option
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.federation.engine import UnreachableSource
from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres

pytestmark = pytest.mark.unit


class _Engine:
    """The engine of a type it reaches only through the code host."""

    def __init__(self, reached: object) -> None:
        self.reached = reached

    def connector_for(self, source_type: str):
        raise UnreachableSource("duckdb", source_type)

    def connector_for_source(self, source):
        return self.reached


def test_a_trino_source_is_attached_through_its_code_hosts_extension():
    pg = start_local_postgres()
    runtime = DuckDBFederationRuntime()
    try:
        runtime._engine = _Engine(SimpleNamespace(extension="postgres"))
        source = SimpleNamespace(
            id="remote_trino", type=SourceType.trino, catalog="remote_trino", path=None
        )
        dsn = (
            f"host=127.0.0.1 port={pg.port} dbname={DATABASE} user={ROLE} "
            f"password={PASSWORD} sslmode=disable"
        )
        details = {
            "attach": attach(
                dsn,
                "_src_remote_trino",
                attach_option("TYPE", "postgres"),
                attach_option("READ_ONLY"),
            ),
            "raw_alias": "_src_remote_trino",
            "served_code": None,
        }
        alias = runtime._attach_raw(source, details)
        assert "postgres" in runtime._ext_loaded
        assert alias in runtime._raw_attached
    finally:
        runtime.close()
        pg.stop()
