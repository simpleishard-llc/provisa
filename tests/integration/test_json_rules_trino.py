# Copyright (c) 2026 Kenneth Stott
# Canary: 8e59cf3d-01c1-4901-ab78-76e39b462f2c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2320 on a real Trino: each statement of tests/unit/test_json_rules.py's rows that Trino has
a form of selects the rows PostgreSQL and DuckDB select, by the one rule table; a JSON value is
cast into the native type."""

# Requirements: REQ-2320

from __future__ import annotations

import pytest
import sqlglot

from provisa.transpiler.native_json import NestedColumn
from provisa.transpiler.transpile import transpile_to_trino
from tests.sql_text import mark_native_nested_reads

pytestmark = [pytest.mark.integration]

_NESTED = {
    ("rules", "o"): {
        "tags": NestedColumn("array(varchar)", 1, "text", "trino"),
        "nums": NestedColumn("array(integer)", 1, "integer", "trino"),
        "ship_to": NestedColumn("row(city varchar, zip varchar)", 0, None, "trino"),
    }
}
_ROWS = """(
    SELECT 1 AS id, CAST(ARRAY['a','b'] AS ARRAY(VARCHAR)) AS tags, ARRAY[1,2] AS nums,
      CAST(ROW('x','1') AS ROW(city VARCHAR, zip VARCHAR)) AS ship_to,
      JSON '{"a":"x","n":1.5,"l":[1,2,3],"z":null}' AS doc
    UNION ALL SELECT 2, ARRAY['a'], ARRAY[5], CAST(ROW('y','2') AS ROW(city VARCHAR, zip VARCHAR)),
      JSON '{"a":"y","n":7,"o":{"k":1}}'
    UNION ALL SELECT 3, ARRAY['b',NULL], ARRAY[3,NULL],
      CAST(ROW('x','1') AS ROW(city VARCHAR, zip VARCHAR)), JSON '{"a":{"b":1},"l":[2]}'
    UNION ALL SELECT 4, CAST(ARRAY[] AS ARRAY(VARCHAR)), CAST(ARRAY[] AS ARRAY(INTEGER)), NULL,
      JSON '{}'
    UNION ALL SELECT 5, NULL, NULL, NULL, NULL
)"""

_WHERE = [
    ("o.tags = ARRAY['a','b']", [1]),
    ("o.tags <> ARRAY['a','b']", [2, 3, 4]),
    ("o.tags = '{a,b}'", [1]),
    ('o.tags = \'["a", "b"]\'::jsonb', [1]),
    ("o.tags @> ARRAY['a']", [1, 2]),
    ("o.tags <@ ARRAY['a']", [2, 4]),
    ("o.tags && ARRAY['a','z']", [1, 2]),
    ("o.tags @> '[\"a\"]'::jsonb", [1, 2]),
    ("'a' = ANY(o.tags)", [1, 2]),
    ("3 > ANY(o.nums)", [1]),
    ("3 > ALL(o.nums)", [1, 4]),
    ("o.tags[1] = 'a'", [1, 2]),
    ("o.tags[0] IS NULL", [1, 2, 3, 4, 5]),
    ("o.nums[9] IS NULL", [1, 2, 3, 4, 5]),
    ("cardinality(o.tags) = 2", [1, 3]),
    ("o.tags || ARRAY['b'] = ARRAY['a','b']", [2]),
    ("JSON_VALUE(o.nums, '$[0]') > 2", [2, 3]),
    ("JSON_EXISTS(o.tags, '$[*] ? (@ == $v)' PASSING 'a' AS v)", [1, 2]),
    ('o.ship_to = \'{"city": "x", "zip": "1"}\'', [1, 3]),
    ("o.doc ->> 'a' = 'x'", [1]),
    ("JSON_VALUE(o.doc, '$.a') = 'x'", [1]),
    ("JSON_VALUE(o.doc, '$.a') IS NULL", [3, 4, 5]),
    ("JSON_VALUE(o.doc, '$.n' RETURNING numeric(5,2)) = 1.5", [1]),
    ("JSON_VALUE(o.doc, '$.n' RETURNING int) = 7", [2]),
    ("JSON_VALUE(o.doc, '$.n' RETURNING int) IS NULL", [1, 3, 4, 5]),
    ("JSON_VALUE(o.doc, '$.q' DEFAULT 'none' ON EMPTY) = 'none'", [1, 2, 3, 4]),
    ("JSON_VALUE(o.doc, '$.a' DEFAULT 'bad' ON ERROR) = 'bad'", [3]),
    ("JSON_VALUE(o.doc, '$.l[*]') IS NULL", [1, 2, 4, 5]),
    ("JSON_QUERY(o.doc, '$.o') ->> 'k' = '1'", [2]),
    ("JSON_QUERY(o.doc, '$.l[*]' WITH WRAPPER) IS NOT NULL", [1, 3]),
    ("JSON_EXISTS(o.doc, '$.l[*] ? (@ == $v)' PASSING 2 AS v)", [1, 3]),
    ("NOT JSON_EXISTS(o.doc, '$.l')", [2, 4]),
    ("JSON_EXISTS(o.doc, 'strict $.l')", [1, 3]),
]


@pytest.mark.parametrize(("where", "ids"), _WHERE)
def test_trino_selects_the_rows_the_other_engines_select(trino_conn, where, ids):
    said = mark_native_nested_reads(
        f'SELECT "o"."id" FROM "rules"."o" AS "o" WHERE {where} ORDER BY "o"."id"', _NESTED
    )
    physical = transpile_to_trino(said, generated=False)
    # The table's spelling on Trino, from a statement with no JSON function: sqlglot's Trino parser
    # does not read PASSING, which Trino does.
    bare = transpile_to_trino('SELECT "o"."id" FROM "rules"."o" AS "o"', generated=False)
    table = sqlglot.parse_one(bare, dialect="trino").find(sqlglot.exp.Table)
    assert table is not None
    table.set("alias", None)
    cur = trino_conn.cursor()
    assert table.sql("trino") in physical
    cur.execute(physical.replace(table.sql("trino"), _ROWS))
    assert [row[0] for row in cur.fetchall()] == ids, physical
