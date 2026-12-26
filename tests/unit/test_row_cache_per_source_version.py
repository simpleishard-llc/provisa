# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6b1e4c-2d75-4a39-8e61-7c9a5b3d2e14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: the rows a table fetched by key keeps (its row cache, REQ-1865) are of one version of
its source's connection. The cache is named for that version, as the fill tables are: a row
fetched from where the source was never answers a model of where it is now, a row kept without
expiry included."""

# Requirements: REQ-1914, REQ-1865, REQ-2404

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot

from provisa.api import org_runtime
from provisa.api.errors import SourceBeingRebuilt
from provisa.federation import query_residency
from provisa.federation.query_residency import (
    _reads_row_level,
    row_cache_address,
    row_cache_version,
    row_cache_version_known,
)
from provisa.federation.replica_address import ReplicaAddress, row_cache_table_name
from provisa.federation.replica_routing import keyed_here

READ_AT = 5
REPLICA = "crm__public__orders"


class _State:
    """One org's runtime, its model read at ``READ_AT``."""

    federation_engine: Any

    def __init__(self, versions: dict[str, int]) -> None:
        self.runtime = org_runtime.OrgRuntime(org_id="default")
        self.runtime.sources_at = READ_AT
        self.runtime.source_versions_now = dict(versions)

    def _active_runtime(self) -> org_runtime.OrgRuntime:
        return self.runtime


class _Backend:
    def replica_address(self, state: Any, *, source_id: str, schema_name: str, table_name: str):
        return ReplicaAddress("org_replicas", f"{source_id}__{schema_name}__{table_name}")


def _address(state: _State, version: int) -> ReplicaAddress:
    return row_cache_address(
        state,
        _Backend(),
        source_id="crm",
        schema_name="public",
        table_name="orders",
        version=version,
    )


def test_a_source_that_never_moved_keeps_the_replicas_own_name() -> None:
    assert row_cache_table_name(REPLICA, 0) == REPLICA


def test_each_version_of_a_source_has_a_row_cache_of_its_own() -> None:
    names = {row_cache_table_name(REPLICA, v) for v in (0, 3, 4)}
    assert len(names) == 3


def test_a_model_lands_and_reads_the_rows_of_its_sources_version() -> None:
    state = _State({"crm": 3})
    assert _address(state, row_cache_version(state, "crm")).table == row_cache_table_name(
        REPLICA, 3
    )
    # The routes of the model read the cache its work lands in.
    assert row_cache_version_known(state, "crm") == row_cache_version(state, "crm")


def test_the_rows_of_a_moved_source_answer_no_model_of_where_it_is_now() -> None:
    """A move after the model was read refuses its work; the next model reads another table,
    whatever the rows kept in the first never expire."""
    state = _State({"crm": 3})
    before = _address(state, row_cache_version(state, "crm"))
    state.runtime.source_versions_now = {"crm": READ_AT + 1}
    with pytest.raises(SourceBeingRebuilt):
        row_cache_version(state, "crm")
    after = _address(state, row_cache_version_known(state, "crm"))
    assert after.table != before.table and after.schema == before.schema


@pytest.mark.parametrize(
    ("row_materialize", "attaches", "keyed"),
    [(True, False, True), (True, True, False), (False, False, False)],
)
def test_a_table_kept_by_key_is_the_one_routed_to_its_row_cache(
    monkeypatch: pytest.MonkeyPatch, row_materialize: bool, attaches: bool, keyed: bool
) -> None:
    monkeypatch.setattr(
        "provisa.federation.strategy.engine_attaches_source", lambda _e, _s: attaches
    )
    table = {"row_materialize": row_materialize}
    assert keyed_here(SimpleNamespace(id="crm"), table, object()) is keyed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("versions", "read", "row_level"),
    [
        ({}, row_cache_table_name(REPLICA, 0), True),
        ({"crm": 3}, row_cache_table_name(REPLICA, 3), True),
        ({"crm": 3}, "crm__public__customers", False),
        # Another table's source moved past this model: this read is not refused for it.
        ({"crm": READ_AT + 1}, "crm__public__customers", False),
    ],
)
async def test_a_read_of_a_row_cache_is_known_as_one_at_every_version_of_its_source(
    monkeypatch: pytest.MonkeyPatch, versions: dict[str, int], read: str, row_level: bool
) -> None:
    """REQ-2404: rows landed by key for each read are judged by no facts, so such a read must be
    recognized under the name its source's version gives the row cache."""

    async def tables(_state: Any) -> list[Any]:
        return [SimpleNamespace(source_id="crm", schema_name="public", table_name="orders")]

    monkeypatch.setattr(query_residency, "active_row_materialize_tables", tables)
    state = _State(versions)
    state.federation_engine = SimpleNamespace(engine=SimpleNamespace(backend=_Backend()))
    physical = sqlglot.parse_one(f'SELECT id FROM org_replicas."{read}"', read="postgres")
    assert await _reads_row_level(state, physical) is row_level
