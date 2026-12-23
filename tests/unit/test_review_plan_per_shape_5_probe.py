# Copyright (c) 2026 Kenneth Stott
# Canary: 5b2e7c1a-9d84-4f3e-a6b0-2c7e1d9f4a85
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probe (review-plan-per-shape-5, REQ-1877): the engine selected as ``duckdb`` whose
materialization store is a MotherDuck database (``pin_materialize_store``, an org's own store,
or ``materialize_store_url``) reads every replica and view in MotherDuck, attached and read in
place (``DuckDBFederationRuntime._store_is_file``: "A MotherDuck store is attached here and read
in place"). REQ-1877 (amended 2026-12-22) names MotherDuck among the products whose moments stay
in the text, yet ``statement_shape._product`` keys the engine by (runtime name, backend
engine_kind) = (duckdb, duckdb) and binds a date on it. Expected red on
perf/plan-per-shape-dates at 720670c037."""

# Requirements: REQ-1877

from __future__ import annotations

from provisa.compiler.result_shape import registered_type
from provisa.federation.engine import build_engine
from provisa.federation.runtime import EngineRuntime
from provisa.pgwire import statement_shape

_STORE = "motherduck:///analytics?motherduck_token=x"


def test_a_duckdb_engine_on_a_motherduck_store_binds_no_date():
    engine = build_engine("duckdb")
    engine.pin_materialize_store(_STORE)
    assert engine.materialize_store().startswith("motherduck:")  # accepted, not refused
    runtime = EngineRuntime(engine, None)
    for platform in ("postgresql", "duckdb"):
        operand = statement_shape._operand_of(registered_type("date", None), platform, runtime)
        assert operand is None, (platform, operand)
