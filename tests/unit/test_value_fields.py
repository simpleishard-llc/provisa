# Copyright (c) 2026 Kenneth Stott
# Canary: 839f0b26-59f0-48a4-82b9-fd0bde578a92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""A field is read of a value that has it; a name the value does not have is a function's, which
PostgreSQL would call with the value."""

# Requirements: REQ-870

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler import temp_tables
from provisa.compiler.relation_columns import Columns
from provisa.compiler.sql_validator import READ
from provisa.compiler.value_fields import NO_MODEL, Model, fields_not_had

_ORDERS = Columns(tuple(frozenset({c}) for c in ("id", "region", "meta")), True, frozenset({"ssn"}))
_MODEL = Model(
    lambda table: _ORDERS if table.name == "orders" else None, lambda table, name: name == "meta"
)


def _not_had(sql: str, model: Model = _MODEL) -> list[tuple[str, str]]:
    return fields_not_had(sqlglot.parse_one(sql, read=READ), lambda: model)


_NO_FIELD = [
    "SELECT q.h FROM (SELECT id FROM orders) q",
    "SELECT q.h FROM (SELECT * FROM orders) q",
    "SELECT q.h FROM (SELECT id FROM orders UNION ALL SELECT 1) q",
    "WITH q AS (SELECT id FROM orders) SELECT q.h FROM q",
    "WITH q(a) AS (SELECT id FROM orders) SELECT x.h FROM q AS x",
    "SELECT q.h FROM (VALUES (1)) q(a)",
    "SELECT g.h FROM generate_series(1, 2) g",
    "SELECT g.h FROM unnest(ARRAY[1]) g(n)",
    "SELECT w.h FROM lower('X') w",
    "SELECT k.h FROM pg_get_keywords() k",
    "SELECT 1 FROM (SELECT id FROM orders) q WHERE q.h = 1",
    "SELECT 1 FROM (SELECT id FROM orders) q ORDER BY q.h",
    "SELECT o.id FROM orders o, LATERAL (SELECT o.id AS a) q WHERE q.h = 1",
    "SELECT (SELECT q.x FROM (SELECT meta AS c FROM orders) z, (SELECT (c).h AS x) q) AS x FROM orders c",
    "INSERT INTO orders (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET region = (excluded).h",
    "SELECT (SELECT q.x FROM orders z, LATERAL (SELECT (z.id).h AS x) q) AS x",
    "SELECT (o).h FROM orders o",
    "SELECT ((o)).h FROM orders o",
    "SELECT (SELECT o).h FROM orders o",
    "SELECT (o.id).h, 1 AS h FROM orders o",
    "SELECT (o).h FROM orders o, (SELECT 1 AS h) z",
    "SELECT (q.v).h FROM (SELECT id AS v, 1 AS h FROM orders) q",
    "SELECT (q.r).id.h FROM (SELECT o AS r FROM orders o) q",
    "SELECT (o.id).region FROM orders o",
    "SELECT (abs(o.id)).region FROM orders o",
    "SELECT (g).h FROM generate_series(1,3) g",
    "WITH q(a) AS (SELECT id FROM orders) SELECT (x.b).h FROM q AS x(b)",
    "SELECT (length(meta::text)).h FROM orders",
    "SELECT (ARRAY[o])[1].h FROM orders o",
    "UPDATE orders AS t SET region = (t).h",
    "UPDATE orders SET region = (id).h",
    "SELECT (count(*)).h FROM orders",
    "SELECT (NULL).h",
]
_FIELD = [
    "SELECT q.id FROM (SELECT id FROM orders) q",
    "SELECT q.region FROM (SELECT * FROM orders) q",
    'SELECT q."Total" FROM (SELECT id AS "Total" FROM orders) q',
    "SELECT q.column1 FROM (VALUES (1)) q",
    "SELECT q.a, q.* FROM (VALUES (1)) q(a)",
    "SELECT g.g FROM generate_series(1, 2) g",
    "SELECT g.generate_series FROM generate_series(1, 2) g",
    "SELECT g.n, g.ordinality FROM unnest(ARRAY[1]) WITH ORDINALITY g(n)",
    "SELECT w.w FROM lower('X') w",
    "SELECT k.word FROM pg_get_keywords() k",
    "SELECT r.a FROM json_to_record('{}') AS r(a int)",
    "SELECT e.key FROM json_each('{}') e",
    "SELECT u.region FROM (SELECT ARRAY[o] AS l FROM orders o) q, unnest(q.l) u",
    "SELECT q.max FROM (SELECT max(id) FROM orders) q",
    "SELECT q.lower FROM (SELECT lower(region) FROM orders) q",
    "SELECT o.nosuch FROM orders o",
    "SELECT (SELECT q.x FROM (SELECT 'own' AS c) z, (SELECT (c).region AS x) q) AS x FROM orders c",
    "INSERT INTO orders (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET region = (excluded).region",
    "SELECT (SELECT q.x FROM (SELECT 'own' AS c) z, (SELECT ((c).meta).k AS x) q) AS x FROM orders c",
    "SELECT (q.c).region FROM orders o, LATERAL (SELECT o AS c) q",
    "INSERT INTO orders (id) SELECT (o).id FROM orders o RETURNING (orders).region",
    "SELECT (o).region FROM orders o",
    "SELECT (o).ssn FROM orders o",
    "SELECT (o.meta).k FROM orders o",
    "SELECT (meta).k.j FROM orders",
    "SELECT ((o).meta).k FROM orders o",
    "SELECT (q.v).k FROM (SELECT meta AS v FROM orders) q",
    "SELECT (q.r).id FROM (SELECT o AS r FROM orders o) q",
    "WITH q(a) AS (SELECT meta FROM orders) SELECT (x.b).k FROM q AS x(b)",
    "WITH q AS (SELECT * FROM orders) SELECT (q.meta).k FROM q",
    "SELECT (q).a FROM (SELECT 1 AS a) q",
    "SELECT (ROW(1,2)).f2",
    "SELECT ({'a':1}).a",
    "SELECT ({'a':{'b':1}}).a.b",
    "SELECT (struct_pack(k := 1)).k",
    "SELECT (coalesce(meta, meta)).k FROM orders",
    "SELECT (ARRAY[meta])[1].k FROM orders",
    "SELECT (SELECT o).region FROM orders o",
    "UPDATE orders AS t SET region = (t).region",
    "SELECT (max(meta)).k FROM orders",
    "DELETE FROM orders o WHERE (o).id = 1 RETURNING (o).region",
]
_OF_THE_CATALOG = [
    "SELECT (aclexplode(relacl)).grantee FROM pg_catalog.pg_class",
    "SELECT (information_schema._pg_expandarray(ARRAY[1])).n",
    "SELECT (r.keys).n FROM (SELECT information_schema._pg_expandarray(i.indkey) AS keys FROM pg_catalog.pg_index i) r",
    "SELECT (c).relname FROM pg_class c",
    "SELECT (pg_control_system()).system_identifier",
    "SELECT (pg_identify_object(1,1,0)).identity",
]


@pytest.mark.parametrize("sql", _NO_FIELD)
def test_a_name_the_value_has_not_is_no_field(sql):
    assert len(_not_had(sql)) == 1


@pytest.mark.parametrize("sql", _FIELD)
def test_a_field_is_read_of_what_has_it(sql):
    """A column not served (``ssn``) is one the relation has: its own rule refuses it."""
    assert _not_had(sql) == []


@pytest.mark.parametrize("sql", _OF_THE_CATALOG)
def test_a_system_relation_and_function_have_their_own_fields(sql):
    assert _not_had(sql, NO_MODEL) == []


@pytest.fixture
def _session():
    held = temp_tables.TempTable("zt", [("id", "integer"), ("Region", "text")])
    token = temp_tables.bind(temp_tables.TempSession(tables={"zt": held}))
    yield
    temp_tables.unbind(token)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT zt.h FROM zt",
        "SELECT (zt).h FROM zt",
        "SELECT z.h FROM zt z",
        "SELECT (z).h FROM zt z",
        "SELECT (z.id).h FROM zt z",
        "SELECT 1 FROM zt z WHERE z.h = 1",
        "SELECT z.id FROM zt AS z(n)",
        "SELECT z.h FROM orders o JOIN zt z ON z.id = o.id",
    ],
)
def test_a_temporary_tables_row_has_its_own_columns_alone(_session, sql):
    assert _not_had(sql), sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT zt.id FROM zt",
        "SELECT (zt).id FROM zt",
        'SELECT z."Region", z.region FROM zt z',
        "SELECT z.n, z.region FROM zt AS z(n)",
        "SELECT zt.* FROM zt",
        "WITH zt AS (SELECT 1 AS h) SELECT zt.h FROM zt",
        "SELECT o.h FROM orders o",
    ],
)
def test_a_temporary_tables_columns_are_read(_session, sql):
    assert _not_had(sql) == [], sql
