# Copyright (c) 2026 Kenneth Stott
# Canary: 2f9a6c13-7b40-4d8e-a5f1-c83e0b6d9a27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: on PostgreSQL and on Trino, a command's many rows, bound to a statement as one
value, answer what they do written in it as literals: governed for each role, and composed in a
larger statement (REQ-1679, REQ-2448). DuckDB's are tests/unit/test_command_rows_given_as_one_value."""

# Requirements: REQ-1679, REQ-2448

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from provisa.api.data.action_governance import govern_action_rows
from provisa.compiler import given_rows
from provisa.compiler.rls import RLSContext
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.transpiler.transpile import Lowered, lowered, trino_lowered
from tests.unit.test_command_rows_given_as_one_value import _FN, _put, _row, _state

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_trino,
    pytest.mark.asyncio(loop_scope="session"),
]

# JSON has one form of a number on each engine; Trino's sorts an object's keys.
_ROWS = [_row(i) for i in range(60)]


class _Engine:
    """An engine of ``dialect``, its statements lowered as its backend lowers them."""

    def __init__(self, dialect: str, driver) -> None:
        self.dialect = dialect
        self._driver = driver
        self.values: list[tuple] = []

    def physical_tree(self, pg, *, generated: bool):
        if self.dialect == "trino":
            return trino_lowered(pg, generated=generated)
        return lowered(pg, self.dialect, generated=generated, engine_kind="postgres")

    def bound(self, physical, values, *, wrap=None):
        return Lowered(physical, self.dialect).bound(self._driver.bind_style, values, wrap=wrap)

    async def execute_engine(self, statement, **_):
        self.values.append(statement.values)
        return await self._driver.execute(statement)


@pytest.fixture(params=["postgres", "trino"])
async def engine(request):
    if request.param == "trino":
        driver = SQLAlchemyDriver("trino")
        at = (os.environ.get("TRINO_HOST", "localhost"), int(os.environ["TRINO_PORT"]))
        await driver.connect(*at, "system", "itest", "")
    else:
        driver = PostgreSQLDriver()
        await driver.connect(
            os.environ.get("PG_HOST", "localhost"),
            int(os.environ.get("PG_PORT", "5432")),
            os.environ.get("PG_DATABASE", "provisa"),
            os.environ.get("PG_USER", "provisa"),
            os.environ.get("PG_PASSWORD", "provisa"),
        )
    yield _Engine(request.param, driver)
    await driver.close()


@pytest.mark.parametrize("role", ["reader", "masked", "filtered", "capped"])
async def test_governed_rows_answer_as_written(engine, role, monkeypatch):
    answers = []
    for limit in (1000, 0):
        monkeypatch.setattr(given_rows, "LITERAL_ROWS", limit)
        state = _state()
        state.federation_engine = engine
        rows, _ = await govern_action_rows(_ROWS, _FN, role, state)
        answers.append(rows)
    assert [len(v) for v in engine.values] == [0, 1]
    assert repr(answers[1]) == repr(answers[0])
    assert answers[0]


async def test_composed_rows_answer_as_written(engine, monkeypatch):
    answers = []
    for limit in (1000, 0):
        tree, bound = await _put(_ROWS, limit, monkeypatch, dialect=engine.dialect)
        assert len(bound.rows) == (1 if limit == 0 else 0)
        physical = engine.physical_tree(tree.sql(dialect="postgres"), generated=True)
        result = await engine.execute_engine(engine.bound(physical, bound.values()))
        rows = result.materialize().rows if hasattr(result, "materialize") else result.rows
        answers.append([_decoded(r) for r in rows])
    assert len(answers[0]) == 57
    assert repr(answers[1]) == repr(answers[0])


async def test_ten_thousand_rows_are_answered(engine):
    """Trino refuses a statement of more than 1,000,000 characters, its bound values among them."""
    fn = {
        "name": "ranked",
        "domain_id": "sales",
        "visible_to": ["filtered"],
        "output_columns": [
            {"name": "id", "type": "bigint"},
            {"name": "name", "type": "varchar"},
            {"name": "score", "type": "double"},
            {"name": "held", "type": "json"},
            {"name": "nothing", "type": "bigint", "visible_to": ["reader"]},
        ],
    }
    rows = [
        {
            "id": i,
            "name": f"customer number {i:04d}",
            "score": i / 7,
            "held": {"at": i, "in": "Oslo"},
            "nothing": None,
        }
        for i in range(10_000)
    ]
    state = _state()
    state.federation_engine = engine
    rule = "id >= 10 AND nothing IS NULL"
    state.rls_contexts = {
        "filtered": RLSContext(rules={}, domain_rules={}, action_rules={"ranked": rule})
    }
    answered, _ = await govern_action_rows(rows, fn, "filtered", state)
    assert [len(v) for v in engine.values] == [1]
    served = [{k: v for k, v in row.items() if k != "nothing"} for row in rows[10:]]
    for row in answered:  # as text from Trino, written or bound
        row["held"] = _document(row["held"])
    assert sorted(answered, key=lambda row: row["id"]) == served


def _document(held):
    return json.loads(held) if isinstance(held, str) else held


def _decoded(row) -> SimpleNamespace:
    *plain, held = row
    return SimpleNamespace(plain=plain, held=_document(held))
