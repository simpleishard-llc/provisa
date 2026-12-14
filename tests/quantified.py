# Copyright (c) 2026 Kenneth Stott
# Canary: 526a88b1-e17c-48e4-93e5-22b19d219fdf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The comparisons with ANY, SOME and ALL every engine is asked, beside a real PostgreSQL, the
suite's own, which says the expected answer of each (REQ-913, REQ-2236)."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest

#: The rows the quantified comparisons are asked of, in an engine and in PostgreSQL alike: ``t``
#: compared with lists and with the rows of ``p``, each holding nulls.
COMPARED = {
    "t": (
        [("id", "bigint"), ("region", "text"), ("n", "bigint"), ("placed", "date")],
        [
            (1, "west", 1, date(2026, 1, 1)),
            (2, None, None, None),
            (3, "east", 3, date(2026, 1, 3)),
            (4, "north", 5, date(2026, 1, 5)),
        ],
    ),
    "p": (
        [("k", "bigint"), ("n", "bigint"), ("region", "text")],
        [(1, 0, "west"), (1, 1, "a"), (2, 2, None), (3, None, "east"), (3, 3, "east"), (9, 5, "z")],
    ),
}
_EVERY_COMPARISON = [
    f"{{x}} {op} {quantifier}({{held}})"
    for quantifier in ("ANY", "ALL")
    for op in ("=", "<>", ">", ">=", "<", "<=")
]


def _over(held: str, x: str = "n") -> list[str]:
    """Every comparison of ``x`` with ANY and ALL of ``held``."""
    return [said.format(x=x, held=held) for said in _EVERY_COMPARISON]


#: What each is compared with, the predicates, and the values bound.
QUANTIFIED = [
    pytest.param(_over("SELECT n FROM {p}"), [], id="rows holding a null"),
    pytest.param(_over("SELECT n FROM {p} WHERE n IS NOT NULL"), [], id="rows"),
    pytest.param(_over("SELECT n FROM {p} WHERE n = 3 OR n = 3"), [], id="one row"),
    pytest.param(_over("SELECT n FROM {p} WHERE k = 77"), [], id="no rows"),
    pytest.param(_over("SELECT u.n FROM {p} AS u WHERE u.k = t.id"), [], id="rows of the row"),
    pytest.param(_over("SELECT region FROM {p}", "region"), [], id="rows of text"),
    pytest.param(_over("VALUES (1), (NULL), (3)"), [], id="values"),
    pytest.param(_over("ARRAY[1, 3]::bigint[]"), [], id="a written list"),
    pytest.param(_over("ARRAY[3, NULL]::bigint[]"), [], id="a written list holding a null"),
    pytest.param(_over("ARRAY[]::bigint[]"), [], id="a written empty list"),
    pytest.param(_over("NULL::bigint[]"), [], id="a written null list"),
    pytest.param(
        _over("CASE WHEN id = 1 THEN NULL ELSE ARRAY[3, 4]::bigint[] END"),
        [],
        id="a computed list null on one row",
    ),
    pytest.param(_over("$1"), [[1, 3]], id="a bound list"),
    pytest.param(_over("$1"), [[3, None]], id="a bound list holding a null"),
    pytest.param(_over("$1"), [[None, 3]], id="a bound list whose first is null"),
    pytest.param(_over("$1"), [[None]], id="a bound list of a null"),
    pytest.param(_over("$1"), [[]], id="a bound empty list"),
    pytest.param(_over("$1::bigint[]"), [[]], id="a bound empty list cast"),
    pytest.param(_over("$1"), [None], id="a bound null list"),
    pytest.param(_over("$1::text[]", "region"), [None], id="a bound null list cast"),
    pytest.param(
        ["$1::text[] IS NULL OR region > ANY($1::text[])"],
        [None],
        id="a null list asked after",
    ),
    pytest.param(
        ["n > ANY($1::bigint[]) AND region = $2", "n < ALL($1::bigint[]) OR region = $2"],
        [[1, 3], None],
        id="a bound list cast beside a null",
    ),
    pytest.param(_over("$1::text[]", "region"), [["west", "north"]], id="a bound list cast"),
    pytest.param(_over("'{west,north}'", "region"), [], id="text of a list"),
    pytest.param(_over("'{west,north}'::text[]", "region"), [], id="text of a list cast"),
    pytest.param(_over("'{west,NULL}'", "region"), [], id="text of a list holding a null"),
    pytest.param(_over("'{west,NULL}'::text[]", "region"), [], id="text of one with a null cast"),
    pytest.param(_over('\'{"a,b","NULL"}\'', "region"), [], id="text of a quoted list"),
    pytest.param(_over("'{}'", "region"), [], id="text of an empty list"),
    pytest.param(_over("'{}'::text[]", "region"), [], id="text of an empty list cast"),
    pytest.param(
        _over("$1", "(SELECT max(u.n) FROM {p} AS u WHERE u.k < 3)"),
        [[0, 1]],
        id="a query compared with a bound list",
    ),
    pytest.param(_over("'{1,3}'::bigint[]"), [], id="text of numbers cast"),
    pytest.param(_over("'{1,3}'", "n::bigint"), [], id="text of numbers beside a cast"),
    pytest.param(_over("'{2026-01-01,2026-01-03}'", "placed"), [], id="text of dates"),
    pytest.param(_over("'{2026-01-01,NULL}'::date[]", "placed"), [], id="text of dates cast"),
]


#: More lists and queries than BigQuery's project is asked.
MORE = [
    pytest.param(["n = SOME($1)", "n > SOME($1)", "NOT n = SOME($1)"], [[1, 3]], id="some"),
    pytest.param(["n <> SOME(SELECT n FROM {p})"], [], id="some of a query"),
    pytest.param(
        _over("$1::text[]", "region"),
        [["west", None, 'it\'s, \\ a \t\n "list"]']],
        id="a bound list of text to escape",
    ),
    pytest.param(_over("ARRAY(SELECT n FROM {p})"), [], id="an array of rows"),
    pytest.param(_over("ARRAY(SELECT n FROM {p} WHERE k = 77)"), [], id="an array of no rows"),
    pytest.param(_over("'{1,3,NULL}'"), [], id="text of numbers"),
    pytest.param(_over("ARRAY[id, n]"), [], id="a written list of columns"),
    pytest.param(_over("ARRAY[-1, 3]"), [], id="a written list of a negative number"),
    pytest.param(
        _over("string_to_array('west,' || id::text, ',')", "region"), [], id="a computed list"
    ),
    pytest.param(
        ["'west' = ANY(string_to_array('west,' || id::text, ','))", "'x' <> ALL(ARRAY['y'])"],
        [],
        id="a literal compared with a list",
    ),
    pytest.param(
        _over("SELECT n FROM {p} WHERE k = 1 UNION ALL SELECT k FROM {p}"), [], id="rows of a union"
    ),
    pytest.param(
        _over("SELECT n FROM {p} WHERE n IS NOT NULL ORDER BY n LIMIT 2"), [], id="the first rows"
    ),
    pytest.param(
        ["n = ANY($1) AND region = ANY($2)", "n = ANY($1) OR region <> ALL($2)"],
        [[1, 3, None], ["west", None]],
        id="two bound lists holding nulls",
    ),
    pytest.param(
        ["(n = ANY($1)) IS NULL", "(n > ALL($1)) IS NOT NULL", "NOT (n = ANY($1) AND id < 9)"],
        [[1, None]],
        id="a comparison asked whether it is null",
    ),
    pytest.param(
        _over("$1::numeric[]", "n::numeric"),
        [[Decimal("2.5"), Decimal("3"), None, Decimal("0.125")]],
        id="bound decimals of two scales",
    ),
    pytest.param(_over("$1", "placed"), [[date(2026, 1, 1), date(2026, 1, 4)]], id="bound dates"),
]


def clickhouse_ddl(prefix: str = "quantified_") -> list[str]:
    """The statements that make ``COMPARED``'s tables on ClickHouse."""
    kinds = {"bigint": "Nullable(Int64)", "text": "Nullable(String)", "date": "Nullable(Date32)"}
    statements = []
    for table, (columns, rows) in COMPARED.items():
        said = ", ".join(f"{name} {kinds[kind]}" for name, kind in columns)
        statements.append(
            f"CREATE TABLE {prefix}{table} ({said}) ENGINE = MergeTree ORDER BY tuple()"
        )
        held = ", ".join(
            "("
            + ", ".join(
                "NULL" if v is None else repr(str(v) if isinstance(v, date) else v) for v in row
            )
            + ")"
            for row in rows
        )
        statements.append(f"INSERT INTO {prefix}{table} VALUES {held}")
    return statements


def named(statement: str, named: str = "quantified_{}") -> str:
    """``statement`` with each table of ``COMPARED`` under its name in the database asked."""
    for table in COMPARED:
        statement = statement.replace(f"{{{table}}}", named.format(table))
    return statement


async def in_postgresql(statements: list[str], values: list) -> list[list[tuple]]:
    """What a real PostgreSQL, the suite's own, answers each statement over ``COMPARED``."""
    import asyncpg

    conn = await asyncpg.connect(
        host=os.environ["PG_HOST"],
        port=int(os.environ["PG_PORT"]),
        database=os.environ["PG_DATABASE"],
        user=os.environ["PG_USER"],
        password=os.environ["PG_PASSWORD"],
    )
    try:
        for table, (columns, rows) in COMPARED.items():
            # The engines order text by its bytes.
            said = ", ".join(
                f'{name} {kind} COLLATE "C"' if kind == "text" else f"{name} {kind}"
                for name, kind in columns
            )
            await conn.execute(f"CREATE TEMP TABLE quantified_{table} ({said})")
            await conn.copy_records_to_table(f"quantified_{table}", records=rows)
        return [[tuple(row) for row in await conn.fetch(named(s), *values)] for s in statements]
    finally:
        await conn.close()


def asked_of(predicates: list[str]) -> list[str]:
    """``predicates`` over ``COMPARED``'s rows: all of them as columns first, then each as a filter
    and as its negation."""
    said = ", ".join(f"{p} AS a{i}" for i, p in enumerate(predicates))
    statements = [f"SELECT id, {said} FROM {{t}} AS t ORDER BY id"]
    for predicate in predicates:
        statements.append(f"SELECT id FROM {{t}} AS t WHERE {predicate} ORDER BY id")
        statements.append(f"SELECT id FROM {{t}} AS t WHERE NOT ({predicate}) ORDER BY id")
    return statements


def wrong_answers(statements: list[str], expected: list, answered: list) -> str:
    """Each statement the engine ``answered`` otherwise than PostgreSQL, with both answers."""
    return "\n".join(
        f"{said}\n  PostgreSQL: {told}\n  the engine: {got}"
        for said, told, got in zip(statements, expected, answered, strict=True)
        if told != got
    )


def each_asked() -> list[tuple[list[str], list]]:
    """Every case's statements with its bound values, for a server asked them all in one test."""
    cases = [case.values for case in (*QUANTIFIED, *MORE)]
    return [(asked_of(predicates), values) for predicates, values in cases]
