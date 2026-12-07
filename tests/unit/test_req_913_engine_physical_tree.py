# Copyright (c) 2026 Kenneth Stott
# Canary: ff0e35e9-bd00-4ea6-ad4a-4a6a90972a2c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: ``EngineRuntime.engine_physical`` is handed the statement's tree and reads no text.
A caller that names registered tables builds its statement as a tree; the lowering, the catalog
fold (REQ-1730) and the one render run on that tree, so no SQLGlot parse happens inside it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot.parser
from sqlglot import exp

from provisa.federation.engine import build_engine
from provisa.federation.runtime import EngineRuntime


def _runtime(engine_name: str) -> EngineRuntime:
    state = SimpleNamespace(view_sql_map={}, replica_routes=None, schema_build_cache={"tables": []})
    return EngineRuntime(build_engine(engine_name), state)


def _count_read() -> exp.Expr:
    return exp.select(exp.Count(this=exp.Star())).from_(
        exp.table_("orders", db="public", catalog="src", quoted=True)
    )


def _no_parse(monkeypatch: pytest.MonkeyPatch, runtime: EngineRuntime) -> None:
    """Every SQLGlot parse raises from here on. The lowering's modules are imported first (one
    lowering of another tree), so their module-level templates are read before the patch."""
    runtime.engine_physical(_count_read())

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("engine_physical parsed SQL text (REQ-913)")

    monkeypatch.setattr(sqlglot.parser.Parser, "parse", refuse)


@pytest.mark.parametrize("engine_name", ["duckdb", "trino"])
def test_a_catalog_qualified_engine_lowers_the_tree_without_a_parse(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    read = _count_read()
    _no_parse(monkeypatch, runtime)
    lowered = runtime.render(runtime.engine_physical(read))
    assert '"src"."public"."orders"' in lowered
    assert "COUNT(*)" in lowered.upper()


def test_an_engine_with_no_catalog_folds_the_tree_without_a_parse(monkeypatch):
    runtime = _runtime("pg")
    read = _count_read()
    _no_parse(monkeypatch, runtime)
    lowered = runtime.render(runtime.engine_physical(read))
    assert '"src"."public"."orders"' not in lowered
    assert '"orders"' in lowered
