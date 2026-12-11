# Copyright (c) 2026 Kenneth Stott
# Canary: c6a552bb-0ef1-417f-b90d-45718adc7968
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered column of any PostgreSQL type is read as that type (REQ-2396 bench finding).

A type SQLGlot does not know (an enum, domain, composite or range the source defines, arrays of
them, and built-ins such as tsvector or pg_lsn) is a user-defined type by its name, never a crash;
a spelling SQLGlot reads only the start of (bit varying(3), oid[], interval(3)) is never cast to
that start.
"""

# Requirements: REQ-2163

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.compiler.ontology_classes import class_tables, reader_body, whole_body
from provisa.compiler.rls import cast_session_terms
from provisa.core.pg_data_type import pg_data_type
from provisa.fakes.read_sql import _cast

#: Types SQLGlot does not know, each cast to as spelled: user-defined (enum, domain, composite,
#: range, multirange, qualified, quoted, arrays of them) and built-in.
_BY_NAME = [
    "bench_mood",
    "bench_mood[]",
    "bench_mood[][]",
    "_bench_mood",
    "public.bench_mood",
    "public.bench_mood[]",
    '"Mood"',
    "bench_dom",
    "bench_dom[]",
    "bench_point_composite",
    "bench_point_composite[]",
    "bench_range",
    "bench_range[]",
    "bench_multirange",
    "tsvector",
    "tsvector[]",
    "tsquery",
    "pg_lsn",
    "pg_lsn[]",
    "txid_snapshot",
    "pg_snapshot",
    "int2vector",
    "int2vector[]",
    "oidvector",
    "cidr",
    "macaddr",
    "macaddr8",
    "line",
    "lseg",
    "box",
    "path",
    "polygon",
    "circle",
    "jsonpath",
    "varbit",
    "varbit(3)",
    "xid8",
    "citext",
    '"char"',
    # SQLGlot reads only the start of these, as another type.
    "bit varying",
    "bit varying(3)",
    "bit varying(3)[]",
    "oid[]",
    "regclass[]",
    "interval(3)",
    "interval second(3)",
    "interval day to second(3)",
]


@pytest.mark.parametrize("spelled", _BY_NAME)
def test_a_type_sqlglot_does_not_read_exactly_is_cast_to_as_spelled(spelled: str) -> None:
    built = pg_data_type(spelled)
    assert built.this == exp.DataType.Type.USERDEFINED
    assert exp.cast(exp.null(), built).sql(dialect="postgres") == f"CAST(NULL AS {spelled})"


@pytest.mark.parametrize(
    "spelled, written",
    [
        ("integer", "INT"),
        ("decimal(10,2)", "DECIMAL(10, 2)"),
        ("character varying(10)", "VARCHAR(10)"),
        ("timestamp(3) with time zone", "TIMESTAMPTZ(3)"),
        ("bit(4)", "BIT(4)"),
        ("int4range", "INT4RANGE"),
        ("int4multirange", "INT4MULTIRANGE"),
        ("int4range[]", "INT4RANGE[]"),
        ("integer[][]", "INT[][]"),
        ("money", "MONEY"),
        ("interval year to month", "INTERVAL YEAR TO MONTH"),
        ("array(varchar)", "VARCHAR[]"),
    ],
)
def test_a_type_sqlglot_reads_exactly_is_its_own_node(spelled: str, written: str) -> None:
    built = pg_data_type(spelled)
    assert built.this != exp.DataType.Type.USERDEFINED
    assert built.sql(dialect="postgres") == written


# --- the Class view: the bench's failing boot (register_class_tables -> _read) -------------------

_MOOD, _NOTE = 10, 11


def _class_of(data_type: str) -> dict:
    tables = [
        {
            "id": 1,
            "source_id": "pg",
            "domain_id": "bench",
            "schema_name": "public",
            "table_name": "moods",
            "columns": [{"column_name": "mood", "data_type": data_type, "visible_to": ["r"]}],
        },
        {
            "id": 2,
            "source_id": "pg",
            "domain_id": "bench",
            "schema_name": "public",
            "table_name": "others",
            "columns": [
                {"column_name": "mood", "data_type": data_type, "visible_to": ["r"]},
                {"column_name": "mood2", "data_type": data_type, "visible_to": ["r"]},
            ],
        },
    ]
    terms = {_MOOD: "mood thing", _NOTE: "mood"}
    refs = [(_NOTE, 1, "mood"), (_NOTE, 2, "mood"), (_NOTE, 2, "mood2")]
    rows, refused = class_tables(tables, {1: _MOOD, 2: _MOOD}, terms, refs)
    assert refused == {}
    return rows[0]


@pytest.mark.parametrize(
    "data_type", ["bench_mood", "bench_mood[]", "tsvector", "pg_lsn", "int2vector", "oidvector"]
)
def test_a_class_view_reads_a_column_of_a_type_sqlglot_does_not_know(data_type: str) -> None:
    body = whole_body(_class_of(data_type))
    # One table binds the Property once, the other twice: a list of the type, never another type.
    assert 'ARRAY["mood"] AS "mood"' in body
    assert 'ARRAY["mood", "mood2"] AS "mood"' in body
    served_none_of_one = reader_body(_class_of(data_type), {1: frozenset(), 2: None}.get)
    assert "FROM bench.others" in served_none_of_one


def test_a_class_view_reads_null_as_a_list_of_the_user_defined_type() -> None:
    body = reader_body(_class_of("bench_mood"), {1: frozenset({"mood"}), 2: frozenset()}.get)
    assert body == (
        'SELECT \'bench.moods\' AS "_source_table", ARRAY["mood"] AS "mood" FROM bench.moods'
    )
    nothing_bound = reader_body(_class_of("bench_mood"), {1: frozenset(), 2: frozenset({"id"})}.get)
    assert 'CAST(NULL AS bench_mood[]) AS "mood"' in nothing_bound


# --- the other places a registered type name is read ---------------------------------------------


@pytest.mark.parametrize("spelled", ["bench_mood", "tsvector", "pg_lsn", "bit varying(3)"])
def test_a_fake_value_is_cast_to_the_column_type_as_spelled(spelled: str) -> None:
    assert _cast(exp.Literal.string("x"), spelled).sql(dialect="postgres") == (
        f"CAST('x' AS {spelled})"
    )


@pytest.mark.parametrize("spelled", ["bench_mood", "tsvector", "int2vector", "oid[]"])
def test_a_session_variable_compared_with_a_column_is_cast_to_its_type(spelled: str) -> None:
    pred = exp.condition("mood = current_setting('provisa.mood')", dialect="postgres")
    cast_session_terms(pred, {"mood": spelled})
    assert pred.sql(dialect="postgres") == (
        f"mood = CAST(CURRENT_SETTING('provisa.mood') AS {spelled})"
    )
