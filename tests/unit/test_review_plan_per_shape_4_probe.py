# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c9b52-7d1e-4a86-b2c4-91e5d0a7c3f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probe (review-plan-per-shape-4, REQ-1877): the engine selected as ``clickhouse`` (chDB)
with an engine URL naming a ClickHouse server runs that server (``ClickHouseBackend._new_runtime``
builds its runtime from the URL), yet ``statement_shape`` keys the product by the selection key
(``ClickHouseBackend.engine_kind``) and binds a date as on chDB. statement_shape's own comment
says a ClickHouse server compares a moment as its text alone. Expected red on
perf/plan-per-shape-dates at c480d782a9."""

# Requirements: REQ-1877

from __future__ import annotations

from provisa.compiler.result_shape import registered_type
from provisa.federation import clickhouse_runtime
from provisa.federation.engine import build_engine
from provisa.pgwire import statement_shape


class _Runtime:
    def __init__(self, engine):
        self.engine = engine
        self.name = engine.name


def test_a_clickhouse_server_selected_as_clickhouse_binds_no_date(monkeypatch):
    url = "clickhouse://default:x@127.0.0.1:1/default"
    monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    engine = build_engine("clickhouse")
    built: list[str] = []
    monkeypatch.setattr(
        clickhouse_runtime.ClickHouseFederationRuntime,
        "from_url",
        classmethod(lambda cls, given: built.append(given) or "server"),
    )
    assert engine.backend._new_runtime() == "server"  # the runtime is the server at the URL
    assert built == [url]
    operand = statement_shape._operand_of(
        registered_type("date", None), "clickhouse", _Runtime(engine)
    )
    assert operand is None, operand


# -- a table on a source of no known kind --------------------------------------------------------
#
# ``_platforms`` raises LookupError for it (REQ-1877, review 3's LOW 3). On the pgwire text path
# ``Registered.of`` runs inside ``ShapeRequest._lifts``, whose ``except Exception`` logs it as
# "statement kept per text" and plans the request on its text; on the tree path (SPARQL) it is
# raised. Expected red for ``_sql`` on perf/plan-per-shape-dates at c480d782a9.

import pytest  # noqa: E402

from tests.unit.test_governed_plan_stages import pipeline  # noqa: E402,F401
from tests.unit.test_statement_shape import _built, _columns, _sql  # noqa: E402


@pytest.mark.parametrize("ask", [_sql, _built])
async def test_a_table_of_an_untyped_source_is_named_on_every_path(pipeline, ask):  # noqa: F811
    p = pipeline
    _columns(p=p)
    p.state.tables.append({**p.state.tables[0], "id": 99, "source_id": "gone"})
    raised = []
    for value in (1, 2, 3):
        try:
            await ask(p, f"SELECT o.id FROM sales.orders AS o WHERE o.id = {value}")
        except LookupError as named:
            raised.append(str(named))
    assert raised and all("99 (source 'gone')" in r for r in raised), raised
