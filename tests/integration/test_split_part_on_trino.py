# Copyright (c) 2026 Kenneth Stott
# Canary: 7b84b73c-a2ef-4d04-982b-353aae3962ff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""split_part on Trino answers as PostgreSQL's (REQ-2171): each statement run on PostgreSQL as it
is and on Trino as Provisa writes it, the same value or the same SQLSTATE from both."""

# Requirements: REQ-2171, REQ-2236

from __future__ import annotations

import os
from typing import Any

import psycopg2
import pytest

from provisa.core.pg_error import from_engine
from provisa.transpiler.transpile import transpile

pytestmark = [pytest.mark.integration, pytest.mark.requires_trino]

_FIELDS = ("1", "2", "3", "4", "2147483647", "-1", "-2", "-3", "-4", "-2147483647", "0")
#: Each text and delimiter, read at each of _FIELDS.
_TEXTS = (
    ("'a,b,c'", "','"),
    ("'a<->b<->c'", "'<->'"),
    ("'aaaa'", "'aa'"),
    ("'aaa'", "'aa'"),
    ("',a,'", "','"),
    ("'naïve→日本→x'", "'→'"),
    ("'abc'", "','"),
    ("'abc'", "'abc'"),
    ("''", "','"),
    ("'a,b'", "''"),
    ("''", "''"),
    ("NULL::text", "','"),
    ("'a,b'", "NULL::text"),
    ("NULL::text", "''"),
)

#: The texts as rows, which names their text, delimiter and field as columns.
_ROWS = ", ".join(
    f"({i}, {text}::text, {delimiter}::text, ({field})::integer)"
    for i, (text, delimiter, field) in enumerate(
        (text, delimiter, field) for text, delimiter in _TEXTS for field in (*_FIELDS[:-1], "NULL")
    )
)
_TABLE = f"(VALUES {_ROWS}) AS t(i, s, d, n)"

STATEMENTS = (
    *(f"SELECT split_part({s}, {d}, {n}) AS v" for s, d in _TEXTS for n in (*_FIELDS, "NULL")),
    *(
        f"SELECT pg_catalog.\"split_part\"('a,b,c'::text, ','::text, {n}::integer) AS v"
        for n in ("2", "4", "(-1)", "0", "NULL")
    ),
    f"SELECT split_part(s, d, n) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part(s, ',', 2) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part(s, ',', -1) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part(s, ',', n) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part(s, d, 1) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part(s, '', n) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part('a,b,c', d, n) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part(s, ',', 0) AS v FROM {_TABLE} WHERE s IS NULL",
    f"SELECT split_part(lower(s), lower(d), n + 1 - 1) AS v FROM {_TABLE} "
    "WHERE n BETWEEN -9 AND 9 ORDER BY i",
    f"SELECT split_part(split_part(lower(s), ',', -1), d, 1) AS v FROM {_TABLE} ORDER BY i",
    f"SELECT split_part(min(i)::text || ',' || min(n)::text, ',', 2) AS v FROM {_TABLE} GROUP BY n ORDER BY n",
    f"SELECT count(*) AS v FROM {_TABLE} WHERE split_part(s, ',', 9) = ''",
    # A field 0 in one row of a column is that statement's error; beside a NULL it is none.
    "SELECT split_part(s, ',', n) AS v FROM (VALUES ('a,b', 1), ('a,b', 0)) AS t(s, n)",
    "SELECT split_part(s, ',', n) AS v FROM (VALUES (NULL::text, 0), ('a,b', 2)) AS t(s, n) "
    "ORDER BY n",
    "SELECT split_part(s, ',', n) AS v FROM (VALUES ('', 0)) AS t(s, n)",
)

#: A call as the key of a group, a DISTINCT and an ORDER BY, its text a column or a call.
KEYED = tuple(
    sql.format(call=call, table=_TABLE)
    for call in (
        "split_part(s, ',', 2)",
        "split_part(lower(s), ',', 2)",
        "split_part(lower(s), ',', -2)",
        "split_part(lower(s), ',', 99)",
        "split_part(s, d, n)",
        "split_part(lower(s), d, n)",
    )
    for sql in (
        "SELECT {call} AS v, count(*) FROM {table} GROUP BY {call} ORDER BY 1",
        "SELECT {call} AS v, count(*) FROM {table} GROUP BY 1 ORDER BY 1",
        "SELECT DISTINCT {call} AS v FROM {table} ORDER BY {call}",
    )
)


@pytest.fixture(scope="module")
def postgres(docker_postgres):
    connection = psycopg2.connect(
        host=docker_postgres["host"],
        port=docker_postgres["port"],
        dbname=os.environ.get("PG_DATABASE", "provisa"),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
    )
    connection.autocommit = True
    yield connection
    connection.close()


def _postgresqls(connection: Any, sql: str) -> tuple[str, Any]:
    cursor = connection.cursor()
    try:
        cursor.execute(sql)
        return "rows", [list(row) for row in cursor.fetchall()]
    except psycopg2.Error as error:
        return "error", (error.pgcode, error.diag.message_primary)


def _trinos(connection: Any, sql: str) -> tuple[str, Any]:
    cursor = connection.cursor()
    try:
        cursor.execute(transpile(sql, "trino", generated=False))
        return "rows", [list(row) for row in cursor.fetchall()]
    except Exception as error:  # noqa: BLE001 -- the engine's error, read as PostgreSQL's
        raised = from_engine(error)
        if raised is None:
            return "error", str(error)[:300]
        return "error", (raised.sqlstate, str(raised))


def _in_any_order(answer: tuple[str, Any]) -> tuple[str, Any]:
    """The answer's rows sorted here: PostgreSQL orders texts by its collation, Trino by bytes."""
    kind, rows = answer
    return (kind, sorted(rows, key=repr)) if kind == "rows" else answer


@pytest.mark.parametrize("statements", [STATEMENTS, KEYED], ids=["values", "keys"])
def test_split_part_answers_as_postgresqls(postgres, trino_conn, statements):
    differs = []
    for sql in statements:
        want, got = _postgresqls(postgres, sql), _trinos(trino_conn, sql)
        if statements is KEYED:
            want, got = _in_any_order(want), _in_any_order(got)
        if got != want:
            differs.append(f"{sql[:110]}\n    PostgreSQL {want}\n    Trino      {got}"[:900])
    assert not differs, f"{len(differs)} of {len(statements)}:\n" + "\n".join(differs)


def test_postgresql_refuses_field_0_and_answers_past_the_end_empty(postgres):
    """What the comparison above holds Trino to."""
    zero = ("error", ("22023", "field position must not be zero"))
    assert _postgresqls(postgres, "SELECT split_part('a,b', ',', 0)") == zero
    assert _postgresqls(postgres, "SELECT split_part('a,b', ',', 3)") == ("rows", [[""]])
    assert _postgresqls(postgres, "SELECT split_part('a,b', ',', -1)") == ("rows", [["b"]])
