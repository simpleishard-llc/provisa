# Copyright (c) 2026 Kenneth Stott
# Canary: 4db8e324-6310-4994-a52a-dd4a2c8c39be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every federation engine reaches the derived source (REQ-1328, REQ-2251).

The derived source (``__derived__``) is typed ``derived`` since REQ-2251's amendment. Its relations
(views, entities, facts, metric views) are computed by the serving engine itself from the
relations their definitions read, so every engine reaches it. Before this, no engine had a
connector for ``derived``: a masked read of a derived table asked the engine's pushdown capability
for it (stage2.build_governance_context -> connector_pushdown -> connector_for) and was answered
400 ``engine 'duckdb' cannot reach source type 'derived'`` (the churn, churnprod, datavault and
insider demos).
"""

# Requirements: REQ-2251, REQ-1328, REQ-840, REQ-971

from __future__ import annotations

import pytest

from provisa.core.models import DERIVED_SOURCE_ID, Source
from provisa.core.source_type_descriptor import descriptor, types_with
from provisa.federation.engine import _ENGINE_BUILDERS, _RDB_KINDS, RDB_EXTRAS, FederationEngine
from provisa.federation.promote import MaskEval, plan_mask_evaluation
from provisa.federation.strategy import Strategy, federate

#: The DSN each engine kind built from ``$PROVISA_ENGINE_URL`` is given (its picker placeholder).
_DSNS = {key: dsn for key, _label, dsn in _RDB_KINDS} | {
    "sqlalchemy": "postgresql+psycopg2://user:pass@host:5432/db"
}

#: The engines a unit test builds as build_engine does: every key but those whose builder loads a
#: driver library or a pyproject extra (the Fabric/Synapse ODBC backend; RDB_EXTRAS), which the
#: per-engine-key parametrization below covers through the engine class every builder returns.
_BUILT = sorted(
    k for k in _ENGINE_BUILDERS if k not in RDB_EXTRAS and k not in {"fabric", "synapse"}
)


def _engine(key: str, monkeypatch) -> FederationEngine:
    """The engine as build_engine builds it: its builder, its reach completed."""
    if key in _DSNS:
        monkeypatch.setenv("PROVISA_ENGINE_URL", _DSNS[key])
    return _ENGINE_BUILDERS[key]().complete_reach()


def _derived() -> Source:
    return Source.settings_view(DERIVED_SOURCE_ID, "derived", {})


def test_the_derived_type_is_declared_computed_by_the_engine():
    assert descriptor("derived").computed_by_engine
    assert "derived" in types_with("computed_by_engine")


def _assert_reaches_derived(engine: FederationEngine) -> None:
    assert engine.reachable("derived")
    assert engine.connector_for("derived").source_type == "derived"
    # The engine computes the derived relation in its own SQL, so a mask on it is evaluated there,
    # in the projection.
    cap = engine.connector_pushdown(_derived())
    assert cap.predicate_pushdown and cap.join_pushdown and cap.aggregate_pushdown
    assert plan_mask_evaluation(cap).eval is MaskEval.SOURCE
    assert federate(_derived(), engine) is Strategy.VIRTUAL


@pytest.mark.parametrize("key", sorted(_ENGINE_BUILDERS))
def test_an_engine_with_no_connector_reaches_the_derived_source(key):
    """Every engine key, as the engine class its builder returns, with no connector at all: the
    reach of a type the engine computes is the descriptor's, never a connector's."""
    _assert_reaches_derived(FederationEngine(key, []))


@pytest.mark.parametrize("key", _BUILT)
def test_every_built_engine_reaches_the_derived_source(key, monkeypatch):
    _assert_reaches_derived(_engine(key, monkeypatch))


def test_a_masked_read_of_a_derived_table_governs_on_duckdb(monkeypatch):
    """The demo walks' failing stack: a masked column of a derived view, governed on DuckDB."""
    from provisa.compiler.rls import RLSContext
    from provisa.compiler.sql_gen import CompilationContext, TableMeta
    from provisa.compiler.stage2 import build_governance_context
    from tests.sql_text import apply_governance
    from provisa.security.masking import MaskingRule, MaskType

    role = {"id": "analyst", "domain_access": ["*"], "capabilities": ["query_development"]}
    tables = [
        {
            "id": 11,
            "source_id": DERIVED_SOURCE_ID,
            "domain_id": "churn",
            "schema_name": "views",
            "table_name": "features",
            "columns": [
                {"column_name": "email", "visible_to": ["analyst"], "data_type": "varchar"}
            ],
        }
    ]
    ctx = CompilationContext()
    ctx.tables = {
        "features": TableMeta(
            table_id=11,
            field_name="features",
            type_name="Features",
            source_id=DERIVED_SOURCE_ID,
            catalog_name="__derived__",
            schema_name="views",
            table_name="features",
            domain_id="churn",
        )
    }
    masks = {
        (11, "analyst"): {
            "email": (MaskingRule(mask_type=MaskType.constant, value="HIDDEN"), "varchar")
        }
    }
    gov = build_governance_context(
        "analyst",
        RLSContext.empty(),
        masks,
        ctx,
        tables,
        role,
        source_types={DERIVED_SOURCE_ID: "derived"},
        engine=_engine("duckdb", monkeypatch),
    )
    governed = apply_governance('SELECT "f"."email" FROM "views"."features" "f"', gov)
    assert "'HIDDEN'" in governed
