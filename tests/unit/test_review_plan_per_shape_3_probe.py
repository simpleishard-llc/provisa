# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2a7c41-3b9d-4f6e-a1d5-6c0b9e7f2a18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probe (review-plan-per-shape-3, REQ-1877): a timestamptz column whose registered type is
PostgreSQL's format_type spelling with a precision, ``timestamp(3) with time zone``, as
``column_typing`` records it. ``_operand_of`` reads its type up to the first ``(`` and takes it for
a naive ``timestamp``, so a moment written against it is bound as a naive ``datetime``; an instant
stays in the text (statement_shape's docstring). Expected red on perf/plan-per-shape-dates at
3aad836e30."""

# Requirements: REQ-1877

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler.result_shape import registered_type
from provisa.core.ir_types import column_typing
from provisa.pgwire import statement_shape
from tests.unit.test_governed_plan_stages import pipeline  # noqa: F401
from tests.unit.test_statement_shape import ENGINE, _built, _columns, _Engine, _sql

_SPELLINGS = ["timestamp(3) with time zone", "timestamp(6) with time zone"]


@pytest.mark.parametrize("native", _SPELLINGS)
@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_an_instant_with_a_precision_is_not_a_naive_timestamp(native, dialect):
    typing = column_typing(native, "postgresql")
    registered = registered_type(typing.data_type, typing.native_type)
    assert statement_shape._operand_of(registered, "postgresql", _Engine(dialect)) is None


@pytest.mark.parametrize("ask", [_sql, _built])
async def test_a_moment_against_such_an_instant_stays_in_the_text(pipeline, ask):  # noqa: F811
    p = pipeline
    _columns(p=p)
    assert p.state.federation_engine is ENGINE
    held = p.state.schema_build_cache["column_types"][1]
    p.state.schema_build_cache["column_types"][1] = [
        SimpleNamespace(
            column_name=c.column_name,
            data_type="timestamp(3) with time zone" if c.column_name == "instant" else c.data_type,
            subtype=None,
            native_type=c.native_type,
        )
        for c in held
    ]
    for value in (1, 2, 3):
        plan = await ask(
            p, f"SELECT o.id FROM sales.orders AS o WHERE o.instant >= '2024-01-0{value} 10:00:00'"
        )
        assert not plan.exec_params, (plan.sql, plan.exec_params)
