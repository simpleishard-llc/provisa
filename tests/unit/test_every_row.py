# Copyright (c) 2026 Kenneth Stott
# Canary: 261cf70d-51c7-40b4-8974-e910d9267dcd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read answers every row (REQ-2405): rows equal in every selected column stay as many rows,
whether a root's or a relationship's, and only ``distinct_on`` drops any. Each query is compiled,
run and written by the encoder, in both forms a result reaches it: DuckDB's rows as Arrow, and
PostgreSQL's as libpq holds them (REQ-2194), two rows to a batch, so a root and a list span
batches. No table here has a primary key."""

# Requirements: REQ-2405, REQ-2194

import csv
import json
import uuid

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.api.data.endpoint_helpers import _format_response
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_selection import ROW_ID, without_row_ids
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.executor.result import QueryResult
from tests import city_rows
from tests.unit.json_encoder.rows import serialize_rows


class _DuckDB:
    """The city on DuckDB: an answer is written from Arrow batches."""

    def __init__(self) -> None:
        self._con = duckdb.connect()
        self._con.execute("CREATE SCHEMA city")
        for name, cols in city_rows.TABLES.items():
            self._con.execute(
                f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in cols)})"
            )
            self._con.executemany(
                f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in cols)})",
                city_rows.ROWS[name],
            )

    def rows(self, tree: exp.Expr, params: list) -> list[tuple]:
        return self._con.execute(city_rows.on_duckdb(tree), params).fetchall()

    def answer(self, tree: exp.Expr, root) -> list[dict]:
        rows = self.rows(tree, root.params)
        return serialize_rows(rows, root.columns, root.root_field, root.result_limit)["data"][
            root.root_field
        ]

    def close(self) -> None:
        self._con.close()


class _LibpqResult:
    """The ResultStream surface ``result_batches`` reads: a direct PostgreSQL read's batches."""

    column_types = None

    def __init__(self, batches: list[pgd.PgRows]) -> None:
        self._batches = batches

    def batches(self):
        yield from self._batches


class _Libpq:
    """The city on PostgreSQL: an answer is written from libpq's buffers, no Python row made."""

    def __init__(self, dsn: str) -> None:
        self._con = psycopg.connect(dsn, autocommit=True)
        pgd._configure(self._con)
        self._database = f"every_row_{uuid.uuid4().hex[:8]}"
        self._con.execute(f"CREATE DATABASE {self._database}")  # pyright: ignore[reportArgumentType]
        self._city = psycopg.connect(dsn, dbname=self._database, autocommit=True)
        pgd._configure(self._city)
        self._city.execute("CREATE SCHEMA city")
        for name, cols in city_rows.TABLES.items():
            self._city.execute(
                f"CREATE TABLE city.{name} ({', '.join(f'{c} integer' for c in cols)})"  # pyright: ignore[reportArgumentType]
            )
            with self._city.cursor() as cur:
                cur.executemany(
                    f"INSERT INTO city.{name} VALUES ({', '.join('%s' for _ in cols)})",  # pyright: ignore[reportArgumentType]
                    city_rows.ROWS[name],
                )

    def _batches(self, tree: exp.Expr, params: list) -> list[pgd.PgRows]:
        """The read through a server-side cursor, as the driver streams one."""
        out = []
        with self._city.transaction():
            psycopg.RawCursor(self._city).execute(
                f"DECLARE c NO SCROLL CURSOR FOR {city_rows.on_postgres(tree)}",  # pyright: ignore[reportArgumentType]
                params,
            )
            while True:
                cur = self._city.execute("FETCH FORWARD 2 FROM c")
                raw = pgd._raw_rows(self._city, cur.pgresult)
                assert raw is not None, "every column is one the libpq reader reads"
                if not len(raw):
                    return out
                out.append(raw)

    def rows(self, tree: exp.Expr, params: list) -> list[tuple]:
        return [row for batch in self._batches(tree, params) for row in batch]

    def answer(self, tree: exp.Expr, root) -> list[dict]:
        held = self._batches(tree, root.params)
        batches = je.result_batches(_LibpqResult(held))
        assert type(batches).__name__ == "PgBatches"
        body = je.graphql_field(batches, root.columns, root.result_limit).body
        assert all(b._rows is None for b in held), "no Python row is made for the answer"
        # The same rows written as they come, a root open across pushes (REQ-2399).
        writer = je._encoders().graphql.open_field(je.plan_tuples(root.columns), root.result_limit)
        stepped = [writer.push(je.result_batches(_LibpqResult([b]))) for b in held]
        assert b"".join([*stepped, writer.finish()[0]]) == body
        return json.loads(body)

    def close(self) -> None:
        self._city.close()
        self._con.execute(f"DROP DATABASE {self._database}")  # pyright: ignore[reportArgumentType]
        self._con.close()


@pytest.fixture(params=["arrow", "libpq"])
def city(request):
    schema, ctx = city_rows.schema_and_context()
    if request.param == "arrow":
        source = _DuckDB()
    else:
        source = _Libpq(request.getfixturevalue("embedded_postgres").dsn())
    yield schema, ctx, source
    source.close()


def _compiled(city, query: str, *, landed: bool = False, **compiled):
    schema, ctx, _ = city
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx, **compiled)
    tree = make_semantic_sql(root.statement_tree.copy(), ctx)
    if landed:
        tree = without_row_ids(tree)
    return root, sqlglot.parse_one(tree.sql(dialect="postgres"), read="postgres")


def _read(city, query: str, **compiled):
    root, tree = _compiled(city, query, **compiled)
    return root, city[2].rows(tree, root.params)


def _answer(city, query: str) -> list[dict]:
    root, tree = _compiled(city, query)
    return city[2].answer(tree, root)


def _values(objects, *names):
    return sorted((tuple(o[n] for n in names) for o in objects), key=repr)


def test_equal_rows_are_every_row(city):
    got = _answer(city, "{ zones { kind area } }")
    assert _values(got, "kind", "area") == [(132, 82), (132, 82), (5, 6)]


def test_two_parents_of_equal_values_stay_two(city):
    """The shape of the reported read: a relationship in an order, under a limit."""
    got = _answer(
        city, "{ zones(order_by: [{id: asc}]) { kind area trips(order_by: [{id: asc}]) { id } } }"
    )
    assert got == [
        {"kind": 132, "area": 82, "trips": [{"id": 10}, {"id": 11}, {"id": 12}]},
        {"kind": 132, "area": 82, "trips": [{"id": 13}]},
        {"kind": 5, "area": 6, "trips": []},
    ]


@pytest.mark.parametrize(
    "args", ["", "(order_by: [{id: asc}])", "(order_by: [{id: asc}], limit: 9)"]
)
def test_two_children_of_equal_values_stay_two(city, args):
    """Zone 1's third trip is null in every selected column and is still its trip."""
    got = _answer(city, f"{{ zones(order_by: [{{id: asc}}]) {{ id trips{args} {{ fare }} }} }}")
    assert [(z["id"], _values(z["trips"], "fare")) for z in got] == [
        (1, [(7,), (7,), (None,)]),
        (2, [(7,)]),
        (3, []),
    ]


def test_relationships_side_by_side_do_not_repeat_each_other(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}]) { fare }"
        " signs(order_by: [{colour: asc}]) { colour } } }",
    )
    assert [(_values(z["trips"], "fare"), _values(z["signs"], "colour")) for z in got] == [
        ([(7,), (7,), (None,)], [(4,), (4,)]),
        ([(7,)], [(4,)]),
        ([], []),
    ]


def test_a_relationship_below_a_relationship_keeps_every_row_of_both(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}]) { fare"
        " stops(order_by: [{place: asc}]) { place } } } }",
    )
    assert [[(t["fare"], len(t["stops"])) for t in z["trips"]] for z in got] == [
        [(7, 2), (7, 1), (None, 0)],
        [(7, 0)],
        [],
    ]


def test_a_relationship_is_a_list_where_no_column_of_it_is_selected(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}]) { trips(order_by: [{id: asc}]) {"
        " stops(order_by: [{place: asc}]) { place } } } }",
    )
    assert [[len(t["stops"]) for t in z["trips"]] for z in got] == [[2, 1, 0], [0], []]


def test_a_to_one_beside_a_list_keeps_equal_roots(city):
    got = _answer(
        city,
        "{ trips(order_by: [{id: asc}]) { fare driver { grade } stops(order_by: [{place: asc}])"
        " { place } } }",
    )
    assert [(t["fare"], t["driver"], len(t["stops"])) for t in got] == [
        (7, {"grade": 9}, 2),
        (7, {"grade": 9}, 1),
        (None, None, 0),
        (7, {"grade": 9}, 0),
    ]


def test_a_limit_counts_the_rows_answered(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}], limit: 2) { kind trips(order_by: [{id: asc}], limit: 2)"
        " { fare } } }",
    )
    assert got == [
        {"kind": 132, "trips": [{"fare": 7}, {"fare": 7}]},
        {"kind": 132, "trips": [{"fare": 7}]},
    ]


def test_distinct_on_is_distinct(city):
    got = _answer(city, "{ zones(distinct_on: [kind]) { kind area } }")
    assert _values(got, "kind", "area") == [(132, 82), (5, 6)]


def test_distinct_on_keeps_each_chosen_row_s_relationship_whole(city):
    got = _answer(
        city,
        "{ zones(distinct_on: [kind], order_by: [{kind: asc}, {id: asc}]) { kind"
        " trips(order_by: [{id: asc}]) { fare } } }",
    )
    assert got == [
        {"kind": 5, "trips": []},
        {"kind": 132, "trips": [{"fare": 7}, {"fare": 7}, {"fare": None}]},
    ]


def test_distinct_on_a_relationship_is_distinct(city):
    got = _answer(
        city, "{ zones(order_by: [{id: asc}]) { id trips(distinct_on: [fare]) { fare } } }"
    )
    assert [_values(z["trips"], "fare") for z in got] == [[(7,), (None,)], [(7,)], []]


_LISTS = "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}]) { fare } } }"


def _csv(root, rows) -> str:
    result = QueryResult(rows=rows, column_names=[c.field_name for c in root.columns])
    return bytes(_format_response(result, root.columns, root.root_field, "csv").body).decode()


def test_a_list_is_one_value_of_its_row_in_a_file(city):
    """REQ-2404: a list is read as one value of its root, ordered or not, so a file holds a row per
    root. A client that asks for the rows themselves has them flat."""
    root, rows = _read(city, _LISTS)
    assert ROW_ID not in root.sql
    assert [c.row_id for c in root.columns] == [None, None]
    held = [
        (int(r["kind"]), json.loads(r["trips"]))
        for r in csv.DictReader(_csv(root, rows).split("\r\n"))
    ]
    assert held == [
        (132, [{"fare": 7}, {"fare": 7}, {"fare": None}]),
        (132, [{"fare": 7}]),
        (5, []),
    ]
    plain, plain_rows = _read(city, _LISTS, flat=True)
    assert [c.row_id for c in plain.columns] == [None, None]
    assert plain_rows == [(132, 7), (132, 7), (132, None), (132, 7), (5, None)]


_JOINED = "{ trips(order_by: [{id: asc}]) { fare driver { grade } } }"


def test_no_row_identity_reaches_an_answer_of_rows(city):
    """A to-one replicated row by row is joined to its roots, which carry their numbers (REQ-1915).
    A file holds the statement's rows, so it holds no row identity; a client that asks for the
    rows themselves gets a statement that carries none."""
    _, ctx, _ = city
    ctx.row_level_tables = frozenset({list(city_rows.TABLES).index("drivers") + 1})
    root, rows = _read(city, _JOINED)
    assert [c.row_id for c in root.columns] == [None, None, "number"]
    assert _csv(root, rows).split() == ["fare,driver.grade", "7,9", "7,9", ",", "7,9"]
    plain, plain_rows = _read(city, _JOINED, row_ids=False)
    assert ROW_ID not in plain.sql
    assert [c.row_id for c in plain.columns] == [None, None]
    _, landed = _read(city, _JOINED, landed=True)
    assert sorted(landed, key=repr) == sorted(plain_rows, key=repr)
    assert sorted(landed, key=repr) == sorted((r[:2] for r in rows), key=repr)
