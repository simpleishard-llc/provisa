# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2f8a61-93c4-4e7b-b1a0-6c8e4f2d9b37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The fixes for review 4 of the stored view's lineage (REQ-2131, REQ-2249), each beside the
probe it answers (tests/unit/test_view_masks_review4_probes.py): the definition's own ORDER BY,
a call of a function PostgreSQL does not have, a schema-qualified call named as a transform, a
function read as a relation, and the reader's column transforms read from the state."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot import exp

from tests.unit.test_view_masks_review3_probes import _EAST, _gov, _lineage, _read, _state

pytestmark = pytest.mark.unit

_TRANSFORMS = {"enrich": {"output_columns": [{"name": "score"}]}}


def _traced(definition: str, transforms: dict | None = None) -> dict:
    from provisa.mv.transform_view_rules import output_lineage

    return dict(output_lineage("fx.v", definition, _gov([]), {}, transforms or {}, {}))


# --- the definition's own ORDER BY ----------------------------------------------------------------


def test_the_definitions_own_order_by_chooses_every_outputs_rows():
    assert (1, "ssn") in _lineage("SELECT id FROM emp ORDER BY ssn")["id"]


def test_a_set_operations_own_order_by_chooses_every_outputs_rows():
    definition = "SELECT id, name FROM emp UNION ALL SELECT id, label FROM dept ORDER BY 2"
    lineage = _lineage(definition)
    assert {(1, "name"), (3, "label")} <= lineage["id"]


def _unordered(sql: str) -> str:
    from provisa.mv.refresh import _unordered

    return _unordered(sqlglot.parse_one(sql, read="postgres")).sql(dialect="postgres")


@pytest.mark.parametrize(
    "definition, built",
    [
        ("SELECT id FROM emp ORDER BY ssn", "SELECT id FROM emp"),
        (
            "SELECT id FROM emp UNION ALL SELECT id FROM dept ORDER BY 1",
            "SELECT id FROM emp UNION ALL SELECT id FROM dept",
        ),
    ],
)
def test_a_build_lands_no_order_that_chooses_no_rows(definition, built):
    assert _unordered(definition) == built


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT id FROM emp ORDER BY ssn LIMIT 3",
        "SELECT id FROM emp ORDER BY ssn OFFSET 3",
        "SELECT id FROM emp ORDER BY ssn FETCH FIRST 3 ROWS ONLY",
        "SELECT DISTINCT ON (region) id FROM emp ORDER BY region, ssn",
        "SELECT id FROM emp UNION ALL SELECT id FROM dept ORDER BY 1 LIMIT 3",
    ],
)
def test_a_build_keeps_the_order_that_chooses_its_rows(definition):
    assert "ORDER BY" in _unordered(definition)


def test_a_build_strips_the_order_from_a_copy_of_the_plans_tree():
    from provisa.mv.refresh import _unordered

    tree = sqlglot.parse_one("SELECT id FROM emp ORDER BY ssn", read="postgres")
    _unordered(tree)
    assert tree.args.get("order") is not None


def test_the_build_statement_lands_no_order_of_the_definitions(monkeypatch):
    from provisa.mv import governed_build, refresh

    async def built(mv, engine):
        return sqlglot.parse_one("SELECT id FROM emp ORDER BY ssn", read="postgres")

    monkeypatch.setattr(governed_build, "view_build_sql", built)
    mv = SimpleNamespace(id="v", sql="SELECT id FROM emp ORDER BY ssn", join_pattern=None)
    select = asyncio.run(refresh._build_refresh_sql(mv, None))
    assert select.args.get("order") is None


# --- a function PostgreSQL does not have ----------------------------------------------------------


@pytest.mark.parametrize(
    "call", ["ifnull(ssn, 'x')", "max_by(name, ssn)", "openjson(ssn)", "split_by_string(ssn, '-')"]
)
def test_a_call_of_a_function_postgresql_lacks_chooses_every_outputs_rows(call):
    """``ifnull`` is read as Coalesce, ``max_by`` as ArgMax (by a parser keeping no name
    written), ``openjson`` as OpenJSON: PostgreSQL has none of them, so each is a user's."""
    assert (1, "ssn") in _lineage(f"SELECT id, {call} AS p FROM emp")["id"]


@pytest.mark.parametrize(
    "call",
    [
        "btrim(ssn)",
        "to_jsonb(ssn)",
        "md5(ssn)",
        "nullif(ssn, 'x')",
        "greatest(name, ssn)",
        "substring(ssn from 1 for 3)",
        "position('-' in ssn)",
        "trim(both from ssn)",
        "cast(ssn AS text)",
        "extract(year from now())",
    ],
)
def test_a_postgresql_scalar_built_in_chooses_no_rows(call):
    assert _lineage(f"SELECT id, {call} AS p FROM emp")["id"] == {(1, "id")}


def test_an_aggregate_or_window_built_in_chooses_no_rows():
    lineage = _lineage(
        "SELECT region, count(ssn) AS n, string_agg(ssn, ',') AS s FROM emp GROUP BY region"
    )
    assert lineage["region"] == {(1, "region")}
    assert _lineage("SELECT id, rank() OVER (ORDER BY id) AS r FROM emp")["id"] == {(1, "id")}


# --- a schema-qualified call named as a transform -------------------------------------------------


def test_a_qualified_call_named_as_a_transform_is_no_transform():
    traced = _traced("SELECT id, other.enrich(ssn) AS s FROM emp", _TRANSFORMS)
    assert (1, "ssn") in traced["id"]
    assert set(traced) == {"id", "s"}


def test_the_transform_called_by_its_name_alone_stays_one_result_per_row():
    traced = _traced("SELECT id, enrich(ssn) FROM emp", _TRANSFORMS)
    assert traced == {"id": {(1, "id")}, "score": {(1, "ssn")}}


# --- a function read as a relation ----------------------------------------------------------------

_READ_EMP = "SELECT r.id, r.ssn FROM {} AS r(id int, ssn text)"
_COLUMNS = [("id", "integer"), ("ssn", "varchar")]


@pytest.mark.parametrize("function", ["read_emp()", "fx.read_emp()", "explode(array[1])"])
def test_a_function_not_postgresqls_is_an_unknown_relation(function):
    from provisa.mv.transform_view_rules import table_reads

    unknown: list[str] = []
    table_reads(_READ_EMP.format(function), _gov([]).table_map, {}, {}, unknown=unknown)
    assert unknown


@pytest.mark.parametrize(
    "function", ["generate_series(1, 3)", "pg_catalog.generate_series(1, 3)", "json_each('{}')"]
)
def test_a_postgresql_function_is_no_unknown_relation(function):
    from provisa.mv.transform_view_rules import table_reads

    unknown: list[str] = []
    table_reads(f"SELECT 1 FROM {function} AS g", _gov([]).table_map, {}, {}, unknown=unknown)
    assert unknown == []


@pytest.mark.parametrize("masked, rule", [(("ssn",), None), ((), _EAST)])
def test_a_function_not_postgresqls_is_refused_for_a_narrowed_reader(masked, rule):
    with pytest.raises(PermissionError, match="read_emp"):
        _read(_READ_EMP.format("read_emp()"), _COLUMNS, masked, rule)


def test_a_function_not_postgresqls_is_read_as_stored_by_a_reader_with_no_rules():
    items = _read(_READ_EMP.format("read_emp()"), _COLUMNS)
    assert items == {"id": '"v"."id"', "ssn": '"v"."ssn"'}


# --- the reader's column transforms ---------------------------------------------------------------


def test_the_readers_column_transforms_are_the_states_own():
    """The application state always holds its column transforms (AppState.column_transforms):
    a state without them is no state a read is given, and is not read as having none."""
    from provisa.mv.transform_view_rules import reader_rows

    state = _state()
    del state.column_transforms
    gov = _gov([("id", "integer")], ("ssn",))
    with pytest.raises(AttributeError, match="column_transforms"):
        reader_rows(
            "fx.v", 2, exp.to_table("fx.v"), "SELECT id FROM emp", gov, state, {}, {}, frozenset()
        )
