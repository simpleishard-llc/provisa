# Copyright (c) 2026 Kenneth Stott
# Canary: 3aa89f7b-98d5-48a2-a1b4-8d8f98683ba3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The in-process connector harness puts back the source state its app's boot changed, the
registered tables with the source types they are typed by: a later module's app must not boot on
tables whose sources it has no type for (``is_native_read`` reads
``source_types[table["source_id"]]`` for every table it holds)."""

from __future__ import annotations

from types import SimpleNamespace

from tests.integration.connector_source_harness import _put_back_source_state, _source_state


def _state(types: dict[str, str], tables: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(source_types=types, source_catalogs=dict(types), tables=tables)


def test_the_tables_are_put_back_with_the_source_types():
    prior_table = {"id": 1, "source_id": "sales-pg"}
    state = _state({"sales-pg": "postgresql"}, [prior_table])
    held = _source_state(state)
    # The harness's boot: its connector source and its tables.
    state.source_types["hive_pipeline"] = "hive"
    state.source_catalogs["hive_pipeline"] = "hive_pipeline"
    state.tables = [prior_table, {"id": 2, "source_id": "hive_pipeline"}]

    _put_back_source_state(state, held)

    assert state.source_types == {"sales-pg": "postgresql"}
    assert state.source_catalogs == {"sales-pg": "postgresql"}
    assert state.tables == [prior_table]
    assert {t["source_id"] for t in state.tables} <= set(state.source_types)
