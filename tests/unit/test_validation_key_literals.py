# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0e7b92-3f4a-4d18-9b6e-a2d7c18f6035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement admitted by the kept validation outcome is one the rules admit (REQ-1877, REQ-603).

The outcome is kept by the statement's shape, its literals blanked. A literal a rule reads -- the
constant of a registered relationship, one in a computed relationship's expression -- decides the
outcome, so a statement with another one there is judged for itself."""

# Requirements: REQ-1877, REQ-603, REQ-039

from __future__ import annotations

import pytest

from provisa.compiler import sql_validator
from provisa.compiler.sql_gen import JoinMeta, TableMeta
from provisa.pgwire import _pipeline, governed_plan
from tests.unit.join_side_trees import side as join_side
from tests.unit.test_governed_sql_engine_internals import _state as gov_state

_COLUMNS = {
    "orders": ["id", "customer_code"],
    "customers": ["id", "code"],
    "regions": ["id", "name"],
}


def _meta(table_id: int, name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=name.capitalize(),
        source_id="pg",
        catalog_name="pg",
        schema_name="sales",
        table_name=name,
        domain_id="sales",
    )


@pytest.fixture
def state(monkeypatch):
    """orders, customers and regions, with two registered relationships: the first three letters
    of orders.customer_code = customers.code, and every customer -> the region whose id is 1."""
    import provisa.api.app as app_mod

    built = gov_state(["*"])
    metas = {name: _meta(i, name) for i, name in enumerate(_COLUMNS, start=1)}
    ctx = built.contexts["analyst"]
    ctx.tables = dict(metas)
    ctx.joins = {
        ("Orders", "customer"): JoinMeta(
            source_column="customer_code",
            target_column="code",
            source_column_type="varchar",
            target_column_type="varchar",
            target=metas["customers"],
            cardinality="many-to-one",
            source_expr=join_side('SUBSTRING({alias}."customer_code" FROM 1 FOR 3)'),
        ),
        ("Customers", "home"): JoinMeta(
            source_column="id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=metas["regions"],
            cardinality="many-to-one",
            source_constant=1,
        ),
    }
    built.tables = [
        {
            "id": meta.table_id,
            "source_id": "pg",
            "schema_name": "sales",
            "table_name": name,
            "domain_id": "sales",
            "columns": [
                {"column_name": c, "data_type": "varchar", "visible_to": ["analyst"]}
                for c in _COLUMNS[name]
            ],
        }
        for name, meta in metas.items()
    ]
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr(app_mod, "state", built, raising=False)
    return built


@pytest.fixture
def judged(monkeypatch) -> list[str]:
    """Each statement the rules judged, rather than one answered from a kept outcome."""
    seen: list[str] = []
    validate = sql_validator.validate_sql

    def _validate(tree, *args, **kwargs):
        seen.append(tree.sql(dialect="postgres"))
        return validate(tree, *args, **kwargs)

    monkeypatch.setattr(sql_validator, "validate_sql", _validate)
    return seen


async def _refused(sql: str) -> str | None:
    try:
        await _pipeline.govern_statement(sql, "analyst")
    except PermissionError as refused:
        return str(refused)
    return None


_CONSTANT = "SELECT c.id, r.name FROM sales.customers c, sales.regions r WHERE r.id = %s"
_COMPUTED = (
    "SELECT o.id FROM sales.orders o JOIN sales.customers c "
    "ON SUBSTRING(o.customer_code FROM 1 FOR %s) = c.code"
)


@pytest.mark.parametrize(
    ("statement", "registered", "other"),
    [
        pytest.param(_CONSTANT, "1", "2", id="constant-source"),
        pytest.param(_CONSTANT, "1", "'1'", id="constant-source-as-text"),
        pytest.param(_COMPUTED, "3", "2", id="computed-side"),
    ],
)
async def test_another_literal_is_refused_after_the_registered_one_is_admitted(
    state, statement, registered, other
):
    assert await _refused(statement % registered) is None
    said = await _refused(statement % other)
    assert said is not None and "V002" in said


async def test_a_literal_no_rule_reads_is_still_answered_by_the_kept_outcome(state, judged):
    for amount in (7, 8, 9):
        assert await _refused(f"SELECT o.id FROM sales.orders o WHERE o.id = {amount}") is None
    assert len(judged) == 1, judged


async def test_a_statement_written_as_a_views_body_is_judged_as_the_callers(state, judged):
    """The rules read a view's body as its administrator's: a predicate there may read a column
    the reader is not served. The same text from a caller is the caller's own."""
    (orders, *_rest) = state.tables
    orders["columns"].append({"column_name": "ssn", "data_type": "varchar", "visible_to": []})
    state.tables.append(
        {
            "id": 9,
            "source_id": "__derived__",
            "schema_name": "sales",
            "table_name": "known",
            "domain_id": "sales",
            "view_sql": "SELECT id FROM sales.orders WHERE ssn = 'x'",
            "columns": [{"column_name": "id", "data_type": "varchar", "visible_to": ["analyst"]}],
        }
    )
    state.contexts["analyst"].tables["known"] = _meta(9, "known")
    state.role_build_inputs = {"withdrawn_tables": []}
    state.view_sql_map = {"sales.known": "SELECT id FROM sales.orders WHERE ssn = 'x'"}

    assert await _refused("SELECT k.id FROM sales.known k") is None
    said = await _refused("SELECT k.id FROM (SELECT id FROM sales.orders WHERE ssn = 'guess') AS k")
    assert said is not None and "V003" in said
    # Stage 2 refuses a hidden column too: the caller's statement reached the rules themselves.
    assert len(judged) == 2, judged
