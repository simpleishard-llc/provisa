# Copyright (c) 2026 Kenneth Stott
# Canary: 7d1c0b52-9a84-4e6f-8f3b-2c5a60e1d947
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A PostgreSQL source answers a nested list as the text of its rows, and the compiled encoder
writes its JSON (REQ-2404, amended 2026-12-14): the same bytes PostgreSQL's own JSON of it is.

Every read here is run in both forms by the source's own driver, and the cells are compared as
text: over every type, at every place a row nests, by an index and grouped, in two session zones,
under masks and row rules."""

# Requirements: REQ-2404, REQ-2171

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from dataclasses import replace
from typing import Any

import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.api.data.endpoint_helpers import _format_response
from provisa.executor import json_encoders as je
from provisa.executor.drivers.postgresql import PgRows, PostgreSQLDriver
from provisa.transpiler.native_json import strip_native_json
from provisa.transpiler.nested_reads import mark_indexes, mark_values, row_shapes
from provisa.transpiler.transpile import Lowered, lowered_statement
from tests import city_rows
from tests.embedded_pg import PASSWORD, ROLE
from tests.nested_forms import QUERIES, ROOTS, city
from tests.nested_values import ARRAYS, COLUMNS, PLACES, model, nested_values, statement
from tests.unit.test_nested_read_beside_aggregate import _governed
from tests.unit.test_nested_values_read_as_top_level import _PG_ROWS, _PG_TABLE

pytestmark = pytest.mark.unit

#: A text that the quoting of an array or of a row, or JSON's, changes.
_TEXTS = [
    "", " ", "NULL", "null", "{}", "()", "(1,2)", "{1,2}", ",", '"', '""', "\\", '\\"', "'",
    'a"b\\c', "a,b", " lead", "trail ", "a\nb", "a\r\n\tb", "\b\f\v\x01\x1f\x7f", "é", "日本語",
    "😀", " ", "</script>", '{"a": "b\\"c"}', "\\x00", "$1", "%s",
]  # fmt: skip
#: Types the model has no form of: PostgreSQL's JSON of each is its own.
_OTHERS = {
    "ints": "integer[]",
    "texts": "text[]",
    "deep": "text[][]",
    "bins": "bytea[]",
    "mood": "public.mood",
    "moods": "public.mood[]",
    "positive": "public.positive",
    "pair": "public.pair",
    "net": "inet",
    "mac": "macaddr",
    "bits": "bit varying",
    "span": "int4range",
    "at": "point",
    "word": "tsvector",
    "letter": '"char"',
    "padded": "char(5)",
    "named": "name",
    "short": "varchar(3)",
    "small": "smallint",
    "number": "oid",
    "stored": "json",
    "stored_b": "jsonb",
    "clocks": "timestamptz[]",
}
_OTHER_ROWS = [
    """'{1,NULL,3}', '{"a b",NULL,"NULL","","x\\"y\\\\z"}', '{{a,b},{c,"d,e"}}',
    ARRAY['\\x00ff'::bytea, NULL], 'so so', '{ok,"so so"}', 5, ROW(1, 'a "b" (c)'), '10.0.0.1/8',
    '08:00:2b:01:02:03', B'101', '[1,5)', '(1.5,2)', 'a fat cat', 'x', 'ab',
    'a name', 'abc', -7, 4294967295, '{"b" : 1.10,  "a":[1, 2], "a": "\\u00e9"}',
    '{"b" : 1.10,  "a":[1, 2]}', '{"2024-01-02 03:04:05+02",NULL}'""",
    """'{}', '{}', '{}', '{}', 'ok', '{}', 1, ROW(NULL, ''), '::1', '08:00:2b:01:02:04', B'',
    'empty', '(0,0)', '', '"', '', '', '', 0, 0, 'null', 'null', '{}'""",
    ", ".join(["NULL"] * len(_OTHERS)),
]
#: What the read of ``tolls`` reads: the table's column, marked as the array it is; the array a
#: governed relation projects; the JSON of it, its digits in quotes, which a replica holds.
_TOLLS = {
    "table": None,
    "governed relation": '"tolls"',
    "replica": 'to_jsonb(CAST("tolls" AS TEXT[]))',
}
_ZONES = ["UTC", "America/St_Johns"]


class _Source:
    """A database of this module's, and the driver that reads it as a source's does."""

    def __init__(self, loop, port: int, name: str) -> None:
        self._loop = loop
        self.driver = PostgreSQLDriver()
        self.run(self.driver.connect("127.0.0.1", port, name, ROLE, PASSWORD))
        self.indexes = self.run(self.driver.fetch_indexes())
        self.values = self.run(self.driver.fetch_values())

    def run(self, work) -> Any:
        return self._loop.run_until_complete(work)

    def stated(self, tree: exp.Expr | str, *, rows: bool, indexed: bool = True) -> Lowered:
        """The statement the source is sent, its lists answered as ``rows`` or as JSON."""
        held = tree if isinstance(tree, str) else tree.sql("postgres")
        told = sqlglot.parse_one(held, read="postgres")
        mark_indexes(told, self.indexes if indexed else {t: () for t in self.indexes})
        if rows:
            mark_values(told, self.values)
        return lowered_statement(told, "postgres", generated=True, json_build_object=True)

    def read(self, sent: Lowered, params=()) -> tuple[list[tuple], list[str]]:
        bound = sent.bound(PostgreSQLDriver.bind_style, list(params))
        result = self.run(self.driver.execute(bound))
        return result.rows, result.column_types

    def streamed(self, sent: Lowered, params=()) -> list[Any]:
        """The batches an encoder reads, libpq's own."""

        async def batches() -> list[Any]:
            opened = await self.driver.open_stream(
                sent.bound(PostgreSQLDriver.bind_style, list(params))
            )
            held = []
            try:
                while batch := await opened.fetch_raw(1000):
                    held.append(batch)
            finally:
                await opened.close()
            return held

        return self.run(batches())


class _Result:
    column_types = None

    def __init__(self, batches: list[Any]) -> None:
        self._batches = batches

    def batches(self):
        return iter(self._batches)


def _made(embedded_postgres, setup, zone: str = "UTC"):
    """A source over a new database ``setup`` fills, whose sessions are in ``zone``."""
    name = f"as_rows_{uuid.uuid4().hex[:8]}"
    loop = asyncio.new_event_loop()
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        admin.execute(f"ALTER DATABASE {name} SET TimeZone = '{zone}'")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(name), autocommit=True) as con:
            setup(con)
        source = _Source(loop, embedded_postgres.port, name)
        yield source
        source.run(source.driver.close())
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")  # pyright: ignore[reportArgumentType]
    loop.close()


def _fill_types(con) -> None:
    tolls = "tolls numeric(10,2)[]"
    con.execute(f"CREATE TABLE public.vals ({_PG_TABLE}, {tolls}, PRIMARY KEY (id))")
    con.execute("CREATE INDEX ON public.vals (parent_id)")
    for i, row in enumerate(_PG_ROWS, 1):
        arrays = "'{1.10,NULL,-2.00}'" if i % 2 else "NULL"
        con.execute(f"INSERT INTO public.vals VALUES ({i}, {i}, {row}, {arrays})")
    with con.cursor() as cur:
        cur.executemany(
            "INSERT INTO public.vals (id, parent_id, txt) VALUES (%s, %s, %s)",
            [(100 + i, 100 + i // 3, text) for i, text in enumerate(_TEXTS)],
        )
    con.execute("CREATE TYPE public.mood AS ENUM ('ok', 'so so')")
    con.execute("CREATE DOMAIN public.positive AS numeric CHECK (VALUE > 0)")
    con.execute("CREATE TYPE public.pair AS (n int, t text)")
    others = ", ".join(f"{name} {typed}" for name, typed in _OTHERS.items())
    con.execute(f"CREATE TABLE public.others (id int PRIMARY KEY, parent_id int, {others})")
    con.execute("CREATE INDEX ON public.others (parent_id)")
    for i, row in enumerate(_OTHER_ROWS, 1):
        con.execute(f"INSERT INTO public.others VALUES ({i}, 1, {row})")


@pytest.fixture(scope="module", params=_ZONES)
def types(request, embedded_postgres):
    yield from _made(embedded_postgres, _fill_types, request.param)


@pytest.fixture(scope="module")
def zones(embedded_postgres):
    def fill(con) -> None:
        con.execute("CREATE SCHEMA city")
        for table, rows in city().items():
            columns = city_rows.TABLES[table]
            key = ", PRIMARY KEY (id)" if "id" in columns else ""
            con.execute(
                f"CREATE TABLE city.{table} ({', '.join(f'{c} integer' for c in columns)}{key})"
            )
            with con.cursor() as cur:
                cur.executemany(
                    f"INSERT INTO city.{table} VALUES ({', '.join('%s' for _ in columns)})", rows
                )
        con.execute("CREATE INDEX ON city.trips (zone_id)")
        con.execute("CREATE INDEX ON city.signs (zone_id)")
        con.execute("CREATE INDEX ON city.stops (trip_id)")

    yield from _made(embedded_postgres, fill)


_EITHER = pytest.mark.parametrize("indexed", [True, False], ids=["by an index", "grouped"])


def _same(source: _Source, tree, params=(), *, indexed: bool, columns=None) -> list[tuple]:
    """The rows of ``tree``, alike in both forms: as a consumer of rows is given them, and, with
    the model's ``columns``, in the body written from libpq's buffer."""
    as_rows = source.stated(tree, rows=True, indexed=indexed)
    as_json = source.stated(tree, rows=False, indexed=indexed)
    assert row_shapes(as_rows.tree), as_rows.text()
    assert not row_shapes(as_json.tree)
    read, said = source.read(as_rows, params), source.read(as_json, params)
    assert read == said
    if columns is not None:
        written = []
        for sent in (as_rows, as_json):
            held = source.streamed(sent, params)
            assert all(isinstance(batch, PgRows) for batch in held)
            written.append(
                bytes(
                    je.graphql_field(
                        je.result_batches(_Result(held)), columns, None, "postgres"
                    ).body
                )
                if held
                else b""
            )
        assert written[0] == written[1]
    return read[0]


@_EITHER
@pytest.mark.parametrize("exact", [False, True], ids=["numbers", "exact decimals"])
@pytest.mark.parametrize("place", [p for p in PLACES if "node" not in p])
def test_every_type_at_every_place(types, place, exact, indexed):
    columns = [*COLUMNS, *ARRAYS]
    query, _ = PLACES[place]
    root, sql = statement(model(columns, exact), query.format(fields=f"id {' '.join(columns)}"))
    rows = _same(types, sql, indexed=indexed, columns=root.columns)
    assert len(rows) == len(_PG_ROWS) + len(_TEXTS)


@pytest.mark.parametrize("rows", [True, False], ids=["rows", "json"])
@pytest.mark.parametrize("held", _TOLLS)
@pytest.mark.parametrize("place", PLACES)
def test_an_array_of_exact_decimals_is_its_digits_wherever_it_is_read(types, place, held, rows):
    def run(_root, sql: str):
        if _TOLLS[held] is not None:
            tree = sqlglot.parse_one(sql, read="postgres")
            strip_native_json(tree, lambda _column: True)
            sql = tree.sql("postgres")
            assert '"public"."vals" AS' in sql
            columns = ", ".join(f'"{c}"' for c in ("id", "parent_id"))
            sql = sql.replace(
                '"public"."vals" AS',
                f'(SELECT {columns}, {_TOLLS[held]} AS "tolls" FROM "public"."vals") AS',
            )
        batches = types.streamed(types.stated(sql, rows=rows))
        cells = [
            b.pg_result.get_value(r, c) or b""
            for b in batches
            for r in range(b.pg_result.ntuples)
            for c in range(b.pg_result.nfields)
        ]
        # Spaced as at the top level; a row doubles the quotes of its values.
        assert any(b'["1.10",null,"-2.00"]' in c.replace(b'""', b'"') for c in cells), cells
        return je.result_batches(_Result(batches))

    read = nested_values("tolls", run, place, exact_decimals=True)
    assert read[1] == ["1.10", None, "-2.00"] and read[2] is None


@pytest.fixture(scope="module")
def grids(embedded_postgres):
    """A table whose array of decimals holds one of two dimensions."""

    def fill(con) -> None:
        con.execute(
            "CREATE TABLE public.vals (id int PRIMARY KEY, parent_id int, tolls numeric(10,2)[])"
        )
        con.execute("CREATE INDEX ON public.vals (parent_id)")
        con.execute(
            "INSERT INTO public.vals VALUES (1, 1, '{{1.10,NULL},{-2.00,3}}'), (2, 2, NULL)"
        )

    yield from _made(embedded_postgres, fill)


@_EITHER
@pytest.mark.parametrize("rows", [True, False], ids=["rows", "json"])
@pytest.mark.parametrize("exact", [True, False], ids=["exact decimals", "numbers"])
@pytest.mark.parametrize("place", PLACES)
def test_an_array_of_decimals_keeps_its_dimensions(grids, place, exact, rows, indexed):
    """Its type records no dimensions; the array read from its table keeps the two it has."""

    def run(_root, sql: str):
        return je.result_batches(
            _Result(grids.streamed(grids.stated(sql, rows=rows, indexed=indexed)))
        )

    read = nested_values("tolls", run, place, exact_decimals=exact)
    assert read[2] is None
    texts = [[None if v is None else str(v) for v in inner] for inner in read[1]]
    assert texts == [["1.10", None], ["-2.00", "3.00"]], read[1]
    assert all(isinstance(v, str) is exact for inner in read[1] for v in inner if v is not None)


def _others(names: dict[str, str]) -> str:
    members = ", ".join(f'\'{said}\': "t1"."{c}"' for said, c in names.items())
    return f"""
      SELECT "t0"."id", COALESCE("t1_read"."_value", CAST('[]' AS JSON)) AS "below"
      FROM "public"."others" AS "t0" LEFT JOIN (
        SELECT "_key0", JSON_AGG("_rows"."_value" ORDER BY "_rows"."_row" ASC) AS "_value" FROM (
          SELECT "t1"."parent_id" AS "_key0", JSON_OBJECT({members}) AS "_value",
            ROW_NUMBER() OVER (PARTITION BY "t1"."parent_id" ORDER BY "t1"."id" ASC) AS "_row"
          FROM "public"."others" AS "t1") AS "_rows" WHERE "_row" <= 5 GROUP BY "_key0"
      ) AS "t1_read" ON "t1_read"."_key0" = "t0"."id" ORDER BY "t0"."id" ASC"""


@_EITHER
def test_a_type_the_encoder_does_not_read_is_the_json_postgresql_writes(types, indexed):
    rows = _same(types, _others({c: c for c in _OTHERS}), indexed=indexed)
    below = json.loads(rows[0][1])
    assert [b["padded"] for b in below] == ["ab   ", "     ", None]
    assert json.loads(rows[1][1]) == []


@_EITHER
def test_names_no_column_can_carry(types, indexed):
    long = "n" * 70
    names = {'a"b\\c': "small", long: "named", "_r": "padded", "é": "short", "": "net"}
    rows = _same(types, _others(names), indexed=indexed)
    assert list(json.loads(rows[0][1])[0]) == list(names)


@_EITHER
@pytest.mark.parametrize(
    "masked",
    [
        'CASE WHEN "v"."id" > 102 THEN "v"."txt" END',
        "CAST('***' AS TEXT)",
        "'a \"b\"'",
        "NULL",
        'SUBSTRING("v"."txt" FROM 1 FOR 1)',
        'CAST("v"."amount" AS TEXT)',
        'ROUND("v"."amount")',
        'DATE_TRUNC(\'month\', "v"."ts")',
    ],
)
def test_a_masked_column_under_a_row_rule(types, masked, indexed):
    sql = f"""
      SELECT "t0"."id", "t1_read"."_value" AS "below" FROM "public"."vals" AS "t0" LEFT JOIN (
        SELECT "t1"."parent_id" AS "_key0", JSON_AGG(JSON_OBJECT('id': "t1"."id",
          'txt': "t1"."txt", 'digits': CAST("t1"."amount" AS TEXT))) AS "_value"
        FROM (SELECT "v"."id" AS "id", "v"."parent_id" AS "parent_id", "v"."amount" AS "amount",
          {masked} AS "txt" FROM "public"."vals" AS "v" WHERE "v"."id" <> 101) AS "t1"
        GROUP BY "t1"."parent_id") AS "t1_read" ON "t1_read"."_key0" = "t0"."id"
      ORDER BY "t0"."id" ASC"""
    rows = _same(types, sql, indexed=indexed)
    below = {b["id"] for _, held in rows if held is not None for b in json.loads(held)}
    assert below and 101 not in below


# --- A compiled model's lists --------------------------------------------------------------------


@_EITHER
@pytest.mark.parametrize("role", ["open", "narrowed"])
@pytest.mark.parametrize("root", ROOTS)
@pytest.mark.parametrize("query", [q for q in QUERIES if q != "nulls first"])
def test_a_list_however_it_is_chosen(zones, query, root, role, indexed):
    field, tree = _governed(f"{{ zones({root}) {{ id {QUERIES[query]} }} }}", role)
    assert _same(zones, tree, field.params, indexed=indexed, columns=field.columns)


_DEEP = (
    "{ zones(order_by: [{id: asc}]) { __typename id trips(order_by: [{id: asc}]) { __typename n: id"
    " driver { __typename grade } zone { id signs(order_by: [{colour: asc}]) { colour } }"
    " stops(order_by: [{place: asc}]) { place trip: __typename } } } }"
)


@_EITHER
def test_lists_and_objects_in_lists_with_aliases_and_type_names(zones, indexed):
    field, tree = _governed(_DEEP, "open")
    rows = _same(zones, tree, field.params, indexed=indexed, columns=field.columns)
    trips = [
        t for row in rows for cell in row if str(cell).startswith("[{") for t in json.loads(cell)
    ]
    assert any(t["driver"] is None for t in trips) and any(t["stops"] for t in trips)
    assert {t["__typename"] for t in trips} == {"Trips"}


@_EITHER
def test_a_read_nested_in_many_is_no_longer_than_its_json(zones, indexed):
    """A row held in another has its quotes doubled, so one seven deep would be 128 times over."""
    query = "driver { grade } zone { id }"
    for _ in range(3):
        query = f"zone {{ id trips(order_by: [{{id: asc}}], limit: 2) {{ id {query} }} }}"
    field, tree = _governed(f"{{ trips(order_by: [{{id: asc}}]) {{ id {query} }} }}", "open")
    _same(zones, tree, field.params, indexed=indexed, columns=field.columns)
    sizes = []
    for rows in (True, False):
        (held,) = zones.streamed(zones.stated(tree, rows=rows, indexed=indexed), field.params)
        result = held.pg_result
        cells = [
            result.get_value(r, c) for r in range(result.ntuples) for c in range(result.nfields)
        ]
        sizes.append(sum(len(cell or b"") for cell in cells))
    assert sizes[0] < sizes[1]


def test_the_rows_are_chosen_before_a_value_is_made(zones):
    """Grouped, the numbered rows hold columns alone; by an index, the sort and the limit are of
    the table's rows."""
    _, tree = _governed(
        "{ zones { id trips(order_by: [{fare: desc}], limit: 3) { id fare } } }", "open"
    )
    for rows in (True, False):
        stated = zones.stated(tree, rows=rows).tree
        (bounded,) = [
            s for s in stated.find_all(exp.Select) if s.args.get("order") and s.args.get("limit")
        ]
        assert bounded.is_star
    numbered = next(
        s
        for s in zones.stated(tree, rows=True, indexed=False).tree.find_all(exp.Select)
        if any(isinstance(p.unalias(), exp.Window) for p in s.expressions)
    )
    assert all(isinstance(p.unalias(), (exp.Column, exp.Window)) for p in numbered.expressions)


def test_a_to_one_whose_key_is_unique_is_joined_as_it_is(zones):
    _, tree = _governed("{ trips { id driver { grade } } }", "open")
    assert "LATERAL" not in zones.stated(tree, rows=True).text()
    table = ("city", "drivers")
    held = zones.values
    try:
        # The same index, not known to name one row: the first of those it finds.
        zones.values = {**held, table: replace(held[table], unique=())}
        sent = zones.stated(tree, rows=True)
        assert "LATERAL" in sent.text() and row_shapes(sent.tree)
    finally:
        zones.values = held


#: A key and the column of its parent that names it, each of a type, with two keys that a parent's
#: value equals where it does not compare exactly; and the form a to-one of it is read in by its
#: index: joined as it is (where it compares exactly), per row, or grouped by the parents' values.
_KEYS = {
    "bigint by double": ("bigint", "float8", ("9007199254740992", "9007199254740993"), "once"),
    "numeric by double": ("numeric", "float8", ("0.1", "0.10000000000000001"), "once"),
    "timestamp by timestamptz": (
        "timestamp",
        "timestamptz",
        ("2024-03-10 03:30:00", "2024-03-10 02:30:00"),
        "per row",
    ),
    "varchar by char": ("varchar", "char(3)", ("a", "a  "), "once"),
    "double by double": ("float8", "float8", ("9007199254740992", "1"), "plain"),
    "bigint by integer": ("bigint", "integer", ("1", "2"), "plain"),
    "integer by numeric": ("integer", "numeric", ("1", "2"), "plain"),
    "numeric by bigint": ("numeric", "bigint", ("9007199254740992", "9007199254740993"), "plain"),
    "text by varchar": ("text", "varchar(3)", ("a", "a  "), "plain"),
    "uuid by uuid": ("uuid", "uuid", (str(uuid.UUID(int=1)), str(uuid.UUID(int=2))), "plain"),
}
_TO_ONE = """
  SELECT "t0"."id", "t1_read"."_value" AS "one" FROM "{s}"."parents" AS "t0" LEFT JOIN (
    SELECT "_key0", "_value" FROM (
      SELECT "t1"."id" AS "_key0", JSON_OBJECT('note': "t1"."note") AS "_value",
        ROW_NUMBER() OVER (PARTITION BY "t1"."id") AS "_row" FROM "{s}"."ones" AS "t1"
    ) AS "_rows" WHERE "_row" = 1) AS "t1_read" ON "t1_read"."_key0" = "t0"."one_id"
"""


@pytest.fixture(scope="module")
def keyed(embedded_postgres):
    def fill(con) -> None:
        for i, (key, names, (first, second), _) in enumerate(_KEYS.values()):
            con.execute(f"CREATE SCHEMA k{i}")
            con.execute(f"CREATE TABLE k{i}.ones (id {key} PRIMARY KEY, note text)")
            con.execute(f"INSERT INTO k{i}.ones VALUES ('{first}', 'n'), ('{second}', 'n')")
            con.execute(f"CREATE TABLE k{i}.parents (id int PRIMARY KEY, one_id {names})")
            con.execute(f"INSERT INTO k{i}.parents VALUES (1, '{first}'), (2, NULL)")
            con.execute(f"CREATE TABLE k{i}.many (k {key}, note text)")
            con.execute(f"CREATE INDEX ON k{i}.many (k)")
            con.execute(f"INSERT INTO k{i}.many VALUES ('{first}', 'a'), ('{second}', 'b')")

    # A zone whose clocks go forward at 02:00 that day.
    yield from _made(embedded_postgres, fill, "America/St_Johns")


_LISTS = {
    "a list": """
      SELECT "t0"."id", COALESCE("t1_read"."_value", CAST('[]' AS JSON)) AS "many"
      FROM "{s}"."parents" AS "t0" LEFT JOIN (
        SELECT "t1"."k" AS "_key0", JSON_AGG(JSON_OBJECT('note': "t1"."note")) AS "_value"
        FROM "{s}"."many" AS "t1" GROUP BY "t1"."k"
      ) AS "t1_read" ON "t1_read"."_key0" = "t0"."one_id"
""",
    "an ordered list": """
      SELECT "t0"."id", COALESCE("t1_read"."_value", CAST('[]' AS JSON)) AS "many"
      FROM "{s}"."parents" AS "t0" LEFT JOIN (
        SELECT "_key0", JSON_AGG("_rows"."_value" ORDER BY "_rows"."_row" ASC) AS "_value" FROM (
          SELECT "t1"."k" AS "_key0", JSON_OBJECT('note': "t1"."note") AS "_value",
            ROW_NUMBER() OVER (PARTITION BY "t1"."k" ORDER BY "t1"."note" ASC) AS "_row"
          FROM "{s}"."many" AS "t1") AS "_rows" WHERE "_row" <= 5 GROUP BY "_key0"
      ) AS "t1_read" ON "t1_read"."_key0" = "t0"."one_id"
""",
}


@contextlib.contextmanager
def _told_of_no_index(source: _Source):
    """``source``'s tables, their columns' types told, with no index."""
    held = source.indexes
    source.indexes = {table: replace(told, indexes=()) for table, told in held.items()}
    try:
        yield
    finally:
        source.indexes = held


def _form(sent: str) -> str:
    if "_provisa_parent_keys" in sent:
        return "once"
    return "per row" if "LATERAL" in sent else "plain"


@pytest.mark.parametrize("pair", _KEYS)
def test_a_to_one_never_answers_its_parent_twice(keyed, pair):
    """Two keys that differ equal one value of another type, compared as that type."""
    sql = _TO_ONE.format(s=f"k{[*_KEYS].index(pair)}")
    # Parsed: PostgreSQL spaces the object of a grouped read, as one is whose index finds no such key.
    read = sorted(_same(keyed, sql, indexed=True))
    assert [(i, one and json.loads(one)) for i, one in read] == [(1, {"note": "n"}), (2, None)]
    assert _form(keyed.stated(sql, rows=True).text()) == _KEYS[pair][-1]
    with _told_of_no_index(keyed):
        read = sorted(_same(keyed, sql, indexed=True))
        assert [(i, one and json.loads(one)) for i, one in read] == [(1, {"note": "n"}), (2, None)]
        exact = _KEYS[pair][-1] == "plain"
        assert ("_provisa_parent_keys" in keyed.stated(sql, rows=True).text()) is not exact


@pytest.mark.parametrize("told", [True, False], ids=["by its index", "told of no index"])
@pytest.mark.parametrize("listed", _LISTS)
@pytest.mark.parametrize("pair", _KEYS)
def test_a_list_holds_every_row_its_parent_equals_once(keyed, pair, listed, told):
    """A parent's list holds both keys it equals, as it would read per row, and is answered once."""
    sql = _LISTS[listed].format(s=f"k{[*_KEYS].index(pair)}")
    with contextlib.nullcontext() if told else _told_of_no_index(keyed):
        read = sorted(_same(keyed, sql, indexed=True))
        sent = keyed.stated(sql, rows=True).text()
    both = _KEYS[pair][-1] != "plain"
    assert [(i, sorted(m["note"] for m in json.loads(many))) for i, many in read] == [
        (1, ["a", "b"] if both else ["a"]),
        (2, []),
    ]
    if not told:
        assert ("_provisa_parent_keys" in sent) is both


def test_a_list_is_gathered_as_text_and_never_as_an_array(zones):
    """Of 100,000 rows PostgreSQL holds 182 MB as an array, and 45 MB as their text."""
    _, tree = _governed("{ zones { id trips { id stops { place } } signs { colour } } }", "open")
    for indexed in (True, False):
        sent = zones.stated(tree, rows=True, indexed=indexed).text()
        assert sent.count("STRING_AGG") == 3 and "ARRAY_AGG" not in sent and "JSON" not in sent


def test_a_table_nothing_is_told_of_keeps_the_json_and_so_does_an_engine(zones):
    _, tree = _governed("{ zones { id trips { id } } }", "open")
    assert "JSON_AGG" in zones.stated(tree, rows=False).text()
    told = sqlglot.parse_one(tree.sql("postgres"), read="postgres")
    mark_values(mark_indexes(told, zones.indexes), zones.values)
    for product in ("pg", "yugabytedb"):
        sent = lowered_statement(
            told.copy(), "postgres", generated=True, json_build_object=True, engine_kind=product
        )
        assert "JSON_AGG" in sent.text() and not row_shapes(sent.tree)


@pytest.mark.parametrize("output", ["json", "ndjson", "tabular", "csv", "parquet", "arrow"])
def test_a_file_s_cell_is_the_same(zones, output):
    field, tree = _governed(_DEEP, "open")
    bodies = []
    for rows in (True, False):
        result = zones.run(
            zones.driver.execute(
                zones.stated(tree, rows=rows).bound(PostgreSQLDriver.bind_style, field.params)
            )
        )
        said = _format_response(result, field.columns, field.root_field, output)
        bodies.append(bytes(said.body) if hasattr(said, "body") else said)
    assert bodies[0] == bodies[1] and bodies[0]


def test_a_column_changed_at_the_source_is_refused_and_never_written_as_json(types):
    """Between a type's change there and the next read of its catalog, the statement's own words
    for the column do not fit it: the read fails, it does not answer what is no JSON."""
    held = types.values
    table = ("public", "vals")
    sql = statement(model(["txt"]), "{ vals { children { txt } } }")[1]
    try:
        types.values = {
            **held,
            table: replace(held[table], kinds={**held[table].kinds, "txt": "number"}),
        }
        with pytest.raises(ValueError, match="no number"):
            types.read(types.stated(sql, rows=True))
    finally:
        types.values = held
