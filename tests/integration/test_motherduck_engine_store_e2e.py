# Copyright (c) 2026 Kenneth Stott
# Canary: 53dd4b8c-7ddb-4661-99da-ebcd1234095a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-1999): MotherDuck as the engine's store, on the DuckDB this install pins.

MotherDuck's extension refuses the pinned DuckDB by its own version check (2.0.0: "Your DuckDB
version (v2.0.0) is not supported by MotherDuck. Please upgrade your DuckDB to v2.0.1.";
REQ-1999, Amended 2026-11-06, UNAVAILABLE ON DUCKDB 2.0), so the MotherDuck engine kind is refused
by name when it is selected, never at a first query, and nothing is attached or written to the
account. The guard (tests/integration/motherduck_account.py) fails once the pinned DuckDB is one
MotherDuck loads on; the store assertions then come back (a replica landed into a scratch
database of the run's own, read there in place, dropped when the run ends:
``git show 1d77538936:tests/integration/test_motherduck_engine_store_e2e.py``).

Signs in to no account and creates nothing in one. Needs the staged motherduck extension (the
warehouse lane stages it)."""

# Requirements: REQ-1999

from __future__ import annotations

import duckdb
import pytest

from tests.integration.motherduck_account import pinned_duckdb_refusal

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]


def test_motherduck_s_extension_refuses_the_pinned_duckdb_by_its_own_version_check():
    from provisa.core.engine_memory import ExtensionNotStaged
    from provisa.federation.duckdb_extensions import load_extension

    pinned_duckdb_refusal()
    con = duckdb.connect()
    try:
        with pytest.raises(ExtensionNotStaged) as refused:
            load_extension(con, "motherduck")
    finally:
        con.close()
    said = str(refused.value)
    assert f"Your DuckDB version (v{duckdb.__version__}) is not supported by MotherDuck" in said


def test_the_motherduck_engine_kind_is_refused_by_name_on_the_pinned_duckdb():
    from provisa.core.engine_kinds import unavailable_engine_kind
    from provisa.federation.engine import build_engine

    limit = pinned_duckdb_refusal()
    assert (
        unavailable_engine_kind("motherduck") == f"The MotherDuck engine is not available: {limit}"
    )
    with pytest.raises(ValueError, match=r"^The MotherDuck engine is not available: ") as refused:
        build_engine("motherduck")
    assert duckdb.__version__ in str(refused.value)
