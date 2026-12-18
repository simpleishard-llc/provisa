# Copyright (c) 2026 Kenneth Stott
# Canary: c35a7b86-72e1-48c7-948c-d2d59755cbeb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2149: what is worked out from a model's table list or command map is held by that object's
identity, and goes with the runtime: each closed demo sandbox left its model's lists behind in
every one of these caches."""

# Requirements: REQ-2149

from __future__ import annotations

from types import SimpleNamespace

from provisa.api.data import materialization
from provisa.api.org_runtime import OrgRegistry, OrgRuntime
from provisa.audit import query_log
from provisa.compiler import operation_function, sql_expression_expand
from provisa.mv import load_window


def test_a_runtime_served_no_more_leaves_nothing_of_its_lists_in_any_cache():
    tables = [
        {
            "id": 7,
            "source_id": "s",
            "schema_name": "p",
            "table_name": "orders",
            "domain_id": "sales",
            "columns": [],
        }
    ]
    commands = {"total": {"name": "total", "impl_kind": "sql"}}
    runtime = OrgRuntime(org_id="sbxlists")
    # Put in force as a build puts them: a list sitting where one forgotten before did is kept.
    with runtime.building():
        runtime.tables = tables
        runtime.tracked_functions = commands
        runtime.publish_model()
    registry = OrgRegistry()
    registry.set("sbxlists", runtime)

    state = SimpleNamespace(tables=tables, tracked_functions=commands)
    query_log.qualified_table_names([7], tables)
    load_window.has_windowed_views(state)
    materialization._table_index(state)
    sql_expression_expand._functions(state)
    operation_function._functions(state)

    caches = {
        id(tables): (query_log._named, load_window._WINDOWED, materialization._TABLE_INDEXES),
        id(commands): (sql_expression_expand._BY_REGISTRY, operation_function._BY_REGISTRY),
    }
    assert all(key in cache for key, held in caches.items() for cache in held)
    registry.invalidate("sbxlists")
    assert not [cache for key, held in caches.items() for cache in held if key in cache]
