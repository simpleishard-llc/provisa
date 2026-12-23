# Copyright (c) 2026 Kenneth Stott
# Canary: 99c82ed7-6570-4ad5-95de-999d7648a92b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Statements an engine reads by how an expression is written: one repeated, grouped or ordered
by its position, its alias or its words, windowed, left without a name; and set operations, CTEs
and derived tables around them. Kept by its shape, each is answered as its own text is
(REQ-1877): on DuckDB in ``tests/unit/test_statement_shape.py``, on PostgreSQL in
``tests/integration/test_statement_shape_on_postgres.py``."""

# Requirements: REQ-1877

from __future__ import annotations

_HAS = "EXISTS (SELECT 1 FROM sales.orders AS p WHERE p.id = o.id AND p.region = '{0}')"
_MOST = "(SELECT max(p.id) FROM sales.orders AS p WHERE p.region = '{0}' AND p.kind = o.kind)"
_COUNT = "count(*) FILTER (WHERE o.region = '{0}')"
_SUM = "sum(o.kind) FILTER (WHERE o.id > {1})"
_FROM = " FROM sales.orders AS o"

_HAS_UNQUALIFIED = "EXISTS (SELECT 1 FROM sales.orders AS p WHERE p.id = o.id AND region = '{0}')"
_HAS_UPPER = "EXISTS (SELECT 1 FROM sales.orders AS p WHERE p.ID = o.id AND p.REGION = '{0}')"
_HAS_PARENTHESIZED = (
    "EXISTS (SELECT 1 FROM sales.orders AS p WHERE (p.id = o.id) AND (p.region = '{0}'))"
)
_HAS_OF_Q = _HAS.replace("o.id", "q.id")

#: A statement by what it is a form of; ``{0}`` is a region, ``{1}`` an id.
FORMS = {
    "ordinal_two_same": f"SELECT {_HAS} AS h, {_HAS} AS h2, count(*) AS n{_FROM} GROUP BY 1",
    "alias_two_same": f"SELECT {_HAS} AS h, {_HAS} AS h2, count(*) AS n{_FROM} GROUP BY h",
    "group_all_two_same": f"SELECT {_HAS} AS h, {_HAS} AS h2, count(*) AS n{_FROM} GROUP BY ALL",
    "ordinal_having": f"SELECT {_HAS} AS h, count(*) AS n{_FROM} GROUP BY 1 HAVING {_HAS}",
    "alias_having": f"SELECT {_HAS} AS h, count(*) AS n{_FROM} GROUP BY h HAVING {_HAS}",
    "ordinal_in_arith": f"SELECT {_MOST} AS m, {_MOST} + 1 AS m1, count(*) AS n{_FROM} GROUP BY 1",
    "ordinal_kind_M": f"SELECT o.kind, {_MOST} AS m, count(*) AS n{_FROM} GROUP BY o.kind",
    "having_count": f"SELECT o.kind, {_COUNT} AS n{_FROM} GROUP BY o.kind HAVING {_COUNT} > 0",
    "having_ids": f"SELECT o.kind, count(*) AS n{_FROM} WHERE o.id > {{1}} GROUP BY o.kind HAVING count(*) > 0",
    "having_where": f"SELECT o.region, count(*) AS n{_FROM} WHERE o.region = '{{0}}' GROUP BY o.region HAVING o.region = '{{0}}'",
    "window_partition": f"SELECT o.id, row_number() OVER (PARTITION BY {_HAS} ORDER BY o.id) AS r{_FROM}",
    "window_order": f"SELECT o.id, row_number() OVER (ORDER BY {_HAS}, o.id) AS r{_FROM}",
    "window_filter": f"SELECT o.id, count(*) FILTER (WHERE o.region = '{{0}}') OVER () AS r{_FROM}",
    "window_filter_named": f"SELECT o.id, {_COUNT} OVER w AS r{_FROM} WINDOW w AS (PARTITION BY o.kind)",
    "window_twice": f"SELECT o.id, {_COUNT} OVER () AS r, {_COUNT} OVER () AS r2{_FROM}",
    "window_group_ordinal": f"SELECT {_HAS} AS h, rank() OVER (ORDER BY {_HAS}) AS r, count(*) AS n{_FROM} GROUP BY 1",
    "window_partition_group_ordinal": f"SELECT {_HAS} AS h, rank() OVER (PARTITION BY {_HAS} ORDER BY count(*)) AS r{_FROM} GROUP BY 1",
    "qualify": f"SELECT o.id, {_COUNT} OVER () AS r{_FROM} QUALIFY row_number() OVER (ORDER BY o.id) = 1",
    "qualify_where": f"SELECT o.id{_FROM} WHERE o.id > {{1}} QUALIFY row_number() OVER (PARTITION BY o.region ORDER BY o.id) = 1",
    "qualify_exists": f"SELECT o.id, {_HAS} AS h{_FROM} QUALIFY count(*) OVER (PARTITION BY {_HAS}) > 0",
    "distinct_on": f"SELECT DISTINCT ON (o.kind) o.kind, o.id{_FROM} WHERE o.region <> '{{0}}' ORDER BY o.kind, o.id",
    "distinct_on_expr": f"SELECT DISTINCT ON ({_HAS}) {_HAS} AS h, o.id{_FROM} ORDER BY {_HAS}, o.id",
    "distinct_on_alias": f"SELECT DISTINCT ON (h) {_HAS} AS h, o.id{_FROM} ORDER BY h, o.id",
    "distinct_two": f"SELECT DISTINCT {_HAS} AS h, {_HAS} AS g{_FROM} ORDER BY h",
    "distinct_order_ordinal": f"SELECT DISTINCT {_COUNT} AS n, o.kind{_FROM} GROUP BY o.kind ORDER BY 1, 2",
    "order_by_expr": f"SELECT o.id{_FROM} ORDER BY {_HAS} DESC, o.id",
    "order_by_alias": f"SELECT o.id, {_HAS} AS h{_FROM} ORDER BY h DESC, o.id",
    "union": f"SELECT o.id{_FROM} WHERE o.region = '{{0}}' UNION SELECT o.kind{_FROM} WHERE o.id = {{1}}",
    "union_all_same": f"SELECT o.id{_FROM} WHERE o.region = '{{0}}' UNION ALL SELECT o.id{_FROM} WHERE o.region = '{{0}}'",
    "intersect": f"SELECT o.id{_FROM} WHERE o.region = '{{0}}' INTERSECT SELECT o.id{_FROM} WHERE o.id > {{1}}",
    "except_order": f"SELECT o.id{_FROM} EXCEPT SELECT o.id{_FROM} WHERE o.id = {{1}} ORDER BY 1 LIMIT 2",
    "union_names": f"SELECT {_COUNT}{_FROM} UNION ALL SELECT {_SUM}{_FROM}",
    "union_unnamed_second": f"SELECT {_COUNT} AS n{_FROM} UNION ALL SELECT {_COUNT}{_FROM}",
    "cte": f"WITH t AS (SELECT o.id, o.region{_FROM} WHERE o.region = '{{0}}') SELECT t.id FROM t WHERE t.id > {{1}}",
    "cte_two": f"WITH t AS (SELECT o.id{_FROM} WHERE o.region = '{{0}}'), u AS (SELECT o.id{_FROM} WHERE o.region = '{{0}}') SELECT count(*) AS n FROM t JOIN u ON t.id = u.id",
    "cte_unnamed": f"WITH t AS (SELECT {_COUNT}{_FROM}) SELECT * FROM t",
    "cte_named_cols": f"WITH t(n) AS (SELECT {_COUNT}{_FROM}) SELECT n FROM t",
    "cte_renames": f"WITH t AS (SELECT o.region AS id{_FROM}) SELECT t.id FROM t WHERE t.id = '{{0}}'",
    "cte_group": f"WITH t AS (SELECT {_HAS} AS h{_FROM}) SELECT h, count(*) AS n FROM t GROUP BY h",
    "cte_recursive": f"WITH RECURSIVE t AS (SELECT o.id{_FROM} WHERE o.id = {{1}} UNION ALL SELECT t.id + 1 FROM t WHERE t.id < 5) SELECT count(*) AS n FROM t",
    "derived_unnamed": f"SELECT * FROM (SELECT {_HAS}, o.id{_FROM}) AS t",
    "derived_named_outer_unnamed": f"SELECT (SELECT count(*) FROM sales.orders AS p WHERE p.region = '{{0}}'), o.id{_FROM}",
    "scalar_named": f"SELECT (SELECT count(*) FROM sales.orders AS p WHERE p.region = '{{0}}') AS c, o.id{_FROM}",
    "case_exists": f"SELECT CASE WHEN {_HAS} THEN 1 ELSE 0 END AS c, count(*) AS n{_FROM} GROUP BY 1",
    "case_exists_twice": f"SELECT CASE WHEN {_HAS} THEN 1 ELSE 0 END AS c, CASE WHEN {_HAS} THEN 1 ELSE 0 END + 1 AS d, count(*) AS n{_FROM} GROUP BY 1",
    "agg_of_exists": f"SELECT max(CASE WHEN {_HAS} THEN o.id END) AS m{_FROM}",
    "nested_in": f"SELECT o.id{_FROM} WHERE o.id IN (SELECT p.id FROM sales.orders AS p WHERE p.region = '{{0}}' GROUP BY p.id HAVING count(*) > 0)",
    "in_twice": f"SELECT o.id{_FROM} WHERE o.id IN ({{1}}, 1) OR o.kind IN ({{1}}, 1) ORDER BY o.id",
    "between": f"SELECT o.id{_FROM} WHERE o.id BETWEEN {{1}} AND 3 AND NOT o.region = '{{0}}'",
    "star_unnamed": f"SELECT *{_FROM} WHERE o.id = {{1}}",
    "rollup": f"SELECT {_HAS} AS h, count(*) AS n{_FROM} GROUP BY ROLLUP (1)",
    "grouping_sets": f"SELECT o.kind, {_COUNT} AS n{_FROM} GROUP BY GROUPING SETS ((o.kind), ())",
    "lateral": f"SELECT o.id, l.n{_FROM}, LATERAL (SELECT count(*) AS n FROM sales.orders AS p WHERE p.region = '{{0}}' AND p.id = o.id) AS l",
    "in_order_window_agg": f"SELECT sum({_COUNT}) OVER (ORDER BY o.kind) AS s{_FROM} GROUP BY o.kind",
    "values_cmp": f"SELECT o.id{_FROM} WHERE (o.id = {{1}}) = (o.region = '{{0}}')",
    "quoted": f'SELECT o."id"{_FROM} WHERE o."region" = \'{{0}}\'',
    "upper": "SELECT o.ID FROM sales.orders AS o WHERE o.REGION = '{0}'",
    # The second of two alike is written in other words the engine reads as the same.
    "ordinal_unqualified": f"SELECT {_HAS} AS h, {_HAS_UNQUALIFIED} AS h2, count(*) AS n{_FROM} GROUP BY 1",
    "ordinal_other_case": f"SELECT {_HAS} AS h, {_HAS_UPPER} AS h2, count(*) AS n{_FROM} GROUP BY 1",
    "ordinal_parenthesized": f"SELECT {_HAS} AS h, {_HAS_PARENTHESIZED} AS h2, count(*) AS n{_FROM} GROUP BY 1",
    "derived_ordinal_two_same": f"SELECT t.h2 FROM (SELECT {_HAS} AS h, {_HAS} AS h2, count(*) AS n{_FROM} GROUP BY 1) AS t",
    "cte_ordinal_having": f"WITH t AS (SELECT {_HAS} AS h, count(*) AS n{_FROM} GROUP BY 1 HAVING {_HAS}) SELECT t.n FROM t",
    "where_in_ordinal_two_same": f"SELECT o.id{_FROM} WHERE o.kind IN (SELECT max(q.kind) FROM sales.orders AS q GROUP BY {_HAS_OF_Q} HAVING {_HAS_OF_Q} OR count(*) > 0)",
    "ordinal_once": f"SELECT {_HAS} AS h, count(*) AS n{_FROM} GROUP BY 1",
    "alias_once_ordered": f"SELECT {_HAS} AS h, count(*) AS n{_FROM} GROUP BY h ORDER BY h",
}

#: The forms PostgreSQL refuses as they are written, each with what PostgreSQL 16 says of it: it has
#: no QUALIFY and, before 19, no GROUP BY ALL.
NOT_POSTGRES = {
    "group_all_two_same": "syntax error at end of input",
    "qualify": 'syntax error at or near "QUALIFY"',
    "qualify_where": 'syntax error at or near "QUALIFY"',
    "qualify_exists": 'syntax error at or near "QUALIFY"',
}
#: DuckDB takes a column with its table's name and one without for two.
NOT_DUCKDB = {"ordinal_unqualified"}

#: The values each form is asked with, in turn: the first on its own text, the second the proof.
ASKED = (("a", 1), ("b", 2), ("a", 1), ("c", 0), ("zz", 9), ("a", 2))


#: The columns of ``sales.orders`` after ``kind``: a timestamp, an instant and a uuid.
MOMENT_COLUMNS = "stamp timestamp, instant timestamptz, ref uuid"
_U1 = "550e8400-e29b-41d4-a716-446655440001"
_U2 = "550e8400-e29b-41d4-a716-446655440002"
_U3 = "550e8400-e29b-41d4-a716-446655440003"
#: The rows of ``sales.orders``, every column of it.
TABLE_ROWS = (
    f"(1, 'a', 'c', 1.5, '2024-01-01', 1, '2024-01-01 10:00:00', '2024-01-01 05:00:00+00', '{_U1}'),"
    f" (2, 'b', 'c', 2.5, '2024-01-02', 2, '2024-01-01 10:00:00.5', '2024-01-01 06:00:00+00', '{_U2}'),"
    f" (3, 'a', 'd', 9, '2024-01-03', 1, '2024-01-02 00:00:00', '2024-01-01 07:00:00+00', '{_U3}')"
)

_BY = "SELECT o.id FROM sales.orders AS o WHERE "
#: A statement comparing a date, a timestamp, an instant or a uuid: ``{0}`` is a date, ``{1}`` a
#: timestamp with no offset, ``{2}`` one with an offset, ``{3}`` a uuid (REQ-1877, amended
#: 2026-12-14). Some are bound as their column's type and some stay in the text; each is answered
#: as its text is.
MOMENT_FORMS = {
    "date": _BY + "o.placed = '{0}'",
    "date_typed": _BY + "o.placed >= DATE '{0}'",
    "date_between": _BY + "o.placed BETWEEN DATE '{0}' AND '2024-12-31'",
    "date_in": _BY + "o.placed IN ('{0}', DATE '2024-01-03')",
    "date_reversed": "SELECT o.id FROM sales.orders AS o WHERE '{0}' <= o.placed",
    "date_of_a_time": _BY + "o.placed <= '{1}'",
    "date_of_a_typed_time": _BY + "o.placed <= TIMESTAMP '{1}'",
    "stamp": _BY + "o.stamp > '{1}'",
    "stamp_typed": _BY + "o.stamp >= TIMESTAMP '{1}'",
    "stamp_of_a_date": _BY + "o.stamp >= '{0}'",
    "stamp_of_a_typed_date": _BY + "o.stamp < DATE '{0}'",
    "stamp_with_an_offset": _BY + "o.stamp < '{2}'",
    "stamp_typed_with_an_offset": _BY + "o.stamp < TIMESTAMP '{2}'",
    "instant": _BY + "o.instant >= '{2}'",
    "instant_in": _BY + "o.instant IN ('{2}', '2024-01-01 07:00:00+00')",
    "instant_of_no_zone": _BY + "o.instant >= '{1}'",
    "instant_of_a_date": _BY + "o.instant >= '{0}'",
    "instant_of_a_typed_date": _BY + "o.instant >= DATE '{0}'",
    "instant_typed": _BY + "o.instant >= TIMESTAMP '{2}'",
    "uuid": _BY + "o.ref = '{3}'",
    "uuid_in": _BY + "o.ref IN ('{3}', '00000000-0000-0000-0000-000000000000')",
    "region_typed": _BY + "o.region <> DATE '{0}'",
    "mixed": _BY
    + "o.placed > '{0}' AND o.stamp <= '{1}' AND o.instant <> '{2}' AND o.ref <> '{3}'",
}
#: The values each moment form is asked with, in turn: ISO forms in every spelling, and forms that
#: stay in the text (a moment's name, a partial form, DateStyle's, a day no calendar holds).
ASKED_MOMENTS = (
    ("2024-01-01", "2024-01-01 10:00:00", "2024-01-01 10:00:00+05", _U1),
    ("2024-01-02", "2024-01-01T10:00:00.5", "2024-01-01T01:00:00Z", _U2),
    ("2024-01-03", "2024-01-02", "2024-01-01 06:00:00-01:00", _U3.upper()),
    ("2024-01-01", "2024-01-01 10:00:00.250", "2024-01-01 12:30:00+05:30", _U1),
    ("infinity", "2024-01-01 10:00", "2024-01-01 10:00:00", "x"),
    ("2024-02-30", "2024-01-01 10:00:00.1234567", "2024-01-01 10:00:00+05", _U2.replace("-", "")),
    ("01/02/2024", "epoch", "2024-01-01 10:00:00+99", _U3),
    ("2024-01-02", "2024-01-01 10:00:00", "2024-01-01 07:00:00+00", _U3),
)


#: The days at, beside and beyond the edges of ClickHouse's ``Date`` (1970-01-01..2149-06-06) and
#: ``Date32`` and ``DateTime64`` (1900-01-01..2299-12-31), which saturate a value outside them
#: (REQ-1877, amended 2026-12-21).
EDGE_DAYS = (
    "0001-01-01",
    "1899-12-31",
    "1900-01-01",
    "1900-01-02",
    "1960-01-01",
    "1969-12-31",
    "1970-01-01",
    "2149-06-06",
    "2149-06-07",
    "2200-01-01",
    "2299-12-30",
    "2299-12-31",
    "2300-01-01",
    "9999-12-31",
)
#: A row of ``sales.orders`` on each edge day, ``placed`` that day, ``stamp`` its first and last
#: microsecond (ids from 10).
EDGE_ROWS = ", ".join(
    f"({10 + 2 * n}, 'e', 'e', 1, '{day}', 1, '{day} 00:00:00', '2024-01-01 05:00:00+00', '{_U1}'),"
    f" ({11 + 2 * n}, 'e', 'e', 1, '{day}', 1, '{day} 23:59:59.999999',"
    f" '2024-01-01 05:00:00+00', '{_U1}')"
    for n, day in enumerate(EDGE_DAYS)
)
#: The values of :data:`MOMENT_FORMS` asked on each edge, after :data:`ASKED_MOMENTS`: the day,
#: its first and last microsecond.
EDGE_MOMENTS = tuple(
    (day, stamp, "2024-01-01 10:00:00+05", _U1)
    for day in EDGE_DAYS
    for stamp in (f"{day} 00:00:00", f"{day} 23:59:59.999999")
)


async def on_its_own_text(p, ask, sql):
    """``sql`` governed as it is written, by a pipeline that keeps nothing of it by its shape."""
    from unittest.mock import patch

    from provisa.pgwire import statement_shape

    version = p.state.schema_version
    p.state.schema_version = version + 1000
    try:
        with (
            patch.object(statement_shape, "split", lambda *a: None),
            patch.object(statement_shape, "lifted_tree", lambda *a: None),
        ):
            plan = await ask(p, sql)
    finally:
        p.state.schema_version = version
    assert not plan.exec_params
    return plan
