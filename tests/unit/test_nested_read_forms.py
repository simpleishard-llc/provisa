# Copyright (c) 2026 Kenneth Stott
# Canary: 3d1f6a52-8c0b-4b7e-9a35-e2c47f9b61d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship's field is one JSON value of its root (REQ-2404). Its answers are the flat joined
rows', on PostgreSQL and on DuckDB; on PostgreSQL a row is written under its columns' own names
where PostgreSQL can carry them; and the engine's JSON reaches the answer as the engine wrote it,
never parsed."""

# Requirements: REQ-2404, REQ-2405, REQ-1867

import json
import random
import uuid
from types import SimpleNamespace

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_types import ColumnRef
from provisa.core.json_refusal import JsonValueRefused
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from tests import city_rows
from tests.nested_values import model, statement

# --- The answers of the two forms -------------------------------------------------------------


def _city() -> dict[str, list[tuple]]:
    """Forty zones, some of no trip, whose trips tie in fare, miss a fare or have no driver."""
    rng = random.Random(2404)
    trips = [
        (i, rng.randrange(1, 36), rng.choice([None, *range(6)]), rng.choice([None, 1, 2, 9]))
        for i in range(1, 601)
    ]
    return {
        "zones": [(i, i % 4, i % 3) for i in rng.sample(range(1, 41), 40)],
        "trips": rng.sample(trips, len(trips)),
        "signs": [(z, c) for z in range(1, 30) for c in range(z % 5)],
        "drivers": [(1, 9), (2, None), (3, 9)],
        "stops": [(t, p) for t in range(1, 601, 2) for p in range(t % 4)],
    }


@pytest.fixture(scope="module")
def duck():
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA city")
        for name, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in columns)})")
            con.executemany(
                f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in columns)})",
                _city()[name],
            )
        yield lambda tree, params: con.execute(city_rows.on_duckdb(tree), params).fetchall()


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    name = f"nested_forms_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            pgd._configure(con)  # its json as the text PostgreSQL wrote
            con.execute("CREATE SCHEMA city")
            for table, columns in city_rows.TABLES.items():
                held = ", ".join(f"{c} integer" for c in columns)
                con.execute(f"CREATE TABLE city.{table} ({held})")  # pyright: ignore[reportArgumentType]
                with con.cursor() as cur:
                    cur.executemany(
                        f"INSERT INTO city.{table} VALUES ({', '.join('%s' for _ in columns)})",  # pyright: ignore[reportArgumentType]
                        _city()[table],
                    )

            def read(tree, params):
                cur = psycopg.RawCursor(con)
                cur.execute(city_rows.on_postgres(tree), params)
                return cur.fetchall()

            yield read
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


def _compiled(query: str, *, flat: bool = False):
    schema, ctx = city_rows.schema_and_context()
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx, flat=flat)
    return root, make_semantic_sql(root.statement_tree.copy(), ctx)


def _regrouped(columns: list[ColumnRef], rows: list[tuple]) -> list[dict]:
    """The answer the flat rows spell, each level's rows told apart by their values, which no two
    rows of one parent here share."""

    def level(path: str, rows: list[tuple]) -> list[dict]:
        own = [i for i, c in enumerate(columns) if (c.nested_in or "") == path]
        prefix = f"{path}." if path else ""
        below = {
            c.nested_in: c.cardinality
            for c in columns
            if c.nested_in
            and c.nested_in.startswith(prefix)
            and "." not in c.nested_in[len(prefix) :]
        }
        groups: dict[tuple, list[tuple]] = {}
        for row in rows:
            groups.setdefault(tuple(row[i] for i in own), []).append(row)
        out = []
        for values, held in groups.items():
            if path and all(v is None for v in values):
                continue
            one = {columns[i].field_name: v for i, v in zip(own, values)}
            for field, cardinality in below.items():
                found = level(field, held)
                name = field[len(prefix) :]
                one[name] = found if cardinality == "one-to-many" else (found or [None])[0]
            out.append(one)
        return out

    return level("", rows)


def _answer(read, query: str, *, flat: bool) -> list[dict]:
    root, tree = _compiled(query, flat=flat)
    rows = read(tree, root.params)
    if flat:
        return _regrouped(root.columns, rows)
    batches = je._encoders().RowBatches([rows], None)
    body = je.graphql_field(batches, root.columns, root.result_limit, "postgres").body
    return json.loads(body)


_TRIPS = "id fare driver { id grade }"
#: A total order at every list, so the two forms' answers are one text of the same rows.
_QUERIES = {
    "every row": f"trips(order_by: [{{id: asc}}]) {{ {_TRIPS} }}",
    "nulls in their place": "trips(order_by: [{fare: desc_nulls_last}, {id: desc}]) { id fare }",
    "nulls first": "trips(order_by: [{fare: asc_nulls_first}, {id: asc}]) { id fare }",
    "a filter": f"trips(where: {{fare: {{gt: 2}}}}, order_by: [{{id: asc}}]) {{ {_TRIPS} }}",
    "a page": f"trips(order_by: [{{id: desc}}], limit: 4, offset: 2) {{ {_TRIPS} }}",
    "no row of a page": "trips(order_by: [{id: asc}], offset: 500) { id }",
    "a limit of none": "trips(order_by: [{id: asc}], limit: 0) { id }",
    "one of each fare": (
        "trips(distinct_on: [fare], order_by: [{fare: asc}, {id: desc}], limit: 5) { id fare }"
    ),
    "two lists": (
        f"trips(order_by: [{{id: asc}}]) {{ {_TRIPS} }} signs(order_by: [{{colour: desc}}])"
        " { colour }"
    ),
    "a list in a list": (
        "trips(order_by: [{id: asc}], limit: 5) { id stops(order_by: [{place: desc}], limit: 2)"
        " { place } zone { id signs(order_by: [{colour: asc}]) { colour } } }"
    ),
}


@pytest.mark.parametrize("roots", ["order_by: [{id: asc}]", "order_by: [{id: desc}], limit: 9"])
@pytest.mark.parametrize("case", list(_QUERIES))
@pytest.mark.parametrize("engine", ["postgres", "duck"])
def test_the_answer_is_the_flat_rows_answer(request, engine, case, roots):
    read = request.getfixturevalue(engine)
    query = f"{{ zones({roots}) {{ id kind {_QUERIES[case]} }} }}"
    nested = _answer(read, query, flat=False)
    assert nested == _answer(read, query, flat=True)
    assert len(nested) == (9 if "limit" in roots else 40)


@pytest.mark.parametrize("engine", ["postgres", "duck"])
def test_a_to_one_s_answer_is_the_flat_rows_answer(request, engine):
    read = request.getfixturevalue(engine)
    query = (
        "{ trips(order_by: [{id: asc}], limit: 200, offset: 10)"
        " { id zone { id kind } driver { id grade } } }"
    )
    assert _answer(read, query, flat=False) == _answer(read, query, flat=True)


# --- The statement PostgreSQL is sent ----------------------------------------------------------


def _sent(query: str) -> exp.Expr:
    return sqlglot.parse_one(city_rows.on_postgres(_compiled(query)[1]), read="postgres")


def _calls(tree: exp.Expr, name: str) -> list[exp.Expr]:
    return [
        call
        for call in tree.find_all(exp.Func)
        if name in (call.name.lower(), call.sql("postgres").split("(")[0].lower())
    ]


def test_a_row_is_written_under_its_columns_names():
    tree = _sent("{ zones { kind trips { price: fare driver { grade } } } }")
    assert [c.sql("postgres") for c in _calls(tree, "json_agg")] == ["JSON_AGG(_r)"]
    assert [c.sql("postgres").lower() for c in _calls(tree, "row_to_json")] == ["row_to_json(_r)"]
    assert not _calls(tree, "json_build_object")
    trips = next(
        s for s in tree.find_all(exp.Select) if {"price", "driver"} == set(s.named_selects)
    )
    assert trips.find(exp.Table).name == "trips"


@pytest.mark.parametrize("name", ["_r", "n" * 64])
def test_a_name_no_column_carries_is_an_object_s(postgres, name):
    """PostgreSQL would cut a name past 63 bytes short."""
    query = f"{{ zones(order_by: [{{id: asc}}]) {{ id trips(order_by: [{{id: asc}}]) {{ {name}: id }} }} }}"
    assert len(_calls(_sent(query), "json_build_object")) == 1
    got = _answer(postgres, query, flat=False)
    assert got == _answer(postgres, query, flat=True)
    assert any(z["trips"] for z in got)


def test_the_roots_are_chosen_before_a_read_runs_for_each():
    tree = _sent(
        "{ zones(where: {kind: {eq: 1}}, order_by: [{id: asc}], limit: 5) { id trips { id } } }"
    )
    roots = tree.args["from_"].this
    assert isinstance(roots, exp.Subquery)
    assert all(roots.this.args.get(part) for part in ("where", "order", "limit"))
    assert not tree.args.get("limit") and not tree.args.get("where") and tree.args["order"]


@pytest.mark.parametrize("engine", ["postgres", "duck"])
def test_a_name_selected_twice_is_one_member(request, engine):
    read = request.getfixturevalue(engine)
    root, tree = _compiled("{ zones { id trips { fare id fare } } }")
    texts = [t for row in read(tree, root.params) for t in row if isinstance(t, str)]
    objects = [
        o for t in texts for o in json.loads(t, object_pairs_hook=lambda p: [k for k, _ in p])
    ]
    assert objects and all(sorted(o) == ["fare", "id"] for o in objects)


# --- The engine's JSON in the answer -----------------------------------------------------------


def _column(built: str | None, **stated) -> ColumnRef:
    return ColumnRef(
        alias="t1",
        column="trips",
        field_name="trips",
        nested_in=None,
        json=True,
        built=built,  # pyright: ignore[reportArgumentType]
        **stated,
    )


def _written(text: str | None, built: str | None = "plain", by: str | None = "postgres") -> str:
    batches = je._encoders().RowBatches([[(text,)]], None)
    return je.graphql_field(batches, [_column(built)], None, by).body.decode()


#: JSON as engines space it, which a parse and a second write would not keep.
_SPACED = '[{"a" : 1.50, "b" : "x\\u00e9\\/"}, \n {"a" : 1E5, "b" : null, "a" : [ ]}]'


@pytest.mark.parametrize("built", ["plain", "checked"])
@pytest.mark.parametrize("by", ["postgres", "duckdb", "trino", "clickhouse"])
def test_the_engine_s_bytes_are_the_answer_s(built, by):
    assert _written(_SPACED, built, by) == '[{"trips":' + _SPACED + "}]"


def test_the_aggregate_and_rest_write_them_too():
    def batches():
        return je._encoders().RowBatches([[(_SPACED,)]], None)

    assert _SPACED.encode() in je.rest(batches(), [_column("plain")], None, "duckdb")[0]


@pytest.mark.parametrize("built, by", [(None, "postgres"), ("plain", None), ("plain", "snowflake")])
def test_a_value_no_kept_form_wrote_is_parsed(built, by):
    """A stored json column's, a cached result's and an engine's with no form of its own."""
    body = _written(_SPACED, built, by)
    assert "\n" not in body and json.loads(body) == [{"trips": json.loads(_SPACED)}]


@pytest.mark.parametrize("text", ["[]", "{}", "null", "[" * 2000 + "]" * 2000])
def test_empty_null_and_deep_values(text):
    assert _written(text) == f'[{{"trips":{text}}}]'
    assert _written(None) == '[{"trips":null}]'


@pytest.mark.parametrize(
    "text",
    [
        '[{"j":"\\ud800"}]',
        '[{"j":"\\udc00 x"}]',
        '[{"j":"\\ud800\\u0041"}]',
        '[{"f":NaN}]',
        '[{"f":-Infinity}]',
        "",
    ],
)
def test_what_json_cannot_carry_is_refused_by_name(text):
    with pytest.raises(JsonValueRefused, match="trips"):
        _written(text, "checked")


@pytest.mark.parametrize(
    "text",
    [
        '[{"j":"\\ud83d\\ude00"}]',
        '[{"j":"\\\\ud800"}]',
        '[{"NaN":"Infinity \\" NaN"}]',
        '[{"j":null,"k":true,"l":false}]',
    ],
)
def test_what_only_looks_so_is_written(text):
    assert _written(text, "checked") == f'[{{"trips":{text}}}]'


@pytest.mark.parametrize(
    "columns, built",
    [
        (["amount", "txt", "tz", "bin", "n", "iv"], "plain"),
        (["amount", "js"], "checked"),
        (["f"], "checked"),
    ],
)
@pytest.mark.parametrize(
    "query",
    [
        "{{ vals {{ children {{ {fields} }} }} }}",
        "{{ vals {{ parent {{ children {{ {fields} }} }} }} }}",
        "{{ valsAggregate {{ nodes {{ parent {{ {fields} }} }} }} }}",
    ],
)
def test_only_json_holding_a_stored_value_is_looked_through(query, columns, built):
    """Settled when the statement is compiled, by the types at every depth."""
    root, _ = statement(model(columns), query.format(fields=" ".join(columns)))
    assert {c.built for c in root.columns if c.json} == {built}


_HOSTILE = [
    'a"b',
    "back\\slash",
    "\\ud800",
    "\\u0000",
    "\x01\x1f\x7f\t\r\n",
    "  ",
    "\U0001f600 é",
    "</script>",
    "NaN",
    "null",
    '[{"id":1}]',
    "'; DROP TABLE x; --",
    "",
]


@pytest.mark.parametrize("engine", ["postgres", "duck"])
def test_hostile_strings_are_read_back_as_they_are(engine, embedded_postgres):
    root, sql = statement(model(["txt"]), "{ vals { children(order_by: [{id: asc}]) { id txt } } }")
    tree = sqlglot.parse_one(sql, read="postgres")
    rows = [(i, 1, text) for i, text in enumerate(_HOSTILE, 1)]
    created = "CREATE TEMP TABLE vals (id integer, parent_id integer, txt text)"
    if engine == "duck":
        with duckdb.connect() as con:
            con.execute(created)
            con.executemany("INSERT INTO vals VALUES (?, ?, ?)", rows)
            read = con.execute(
                city_rows.on_duckdb(tree).replace('"public".', ""), root.params
            ).fetchall()
    else:
        with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as con:
            pgd._configure(con)
            con.execute(created)
            with con.cursor() as cur:
                cur.executemany("INSERT INTO vals VALUES (%s, %s, %s)", rows)
            read = (
                psycopg.RawCursor(con)
                .execute(city_rows.on_postgres(tree).replace('"public".', ""), root.params)  # pyright: ignore[reportArgumentType]
                .fetchall()
            )
    batches = je._encoders().RowBatches([read], None)
    answer = json.loads(je.graphql_field(batches, root.columns, None, "postgres").body)
    (children,) = [v["children"] for v in answer if v["children"]]
    assert [c["txt"] for c in children] == _HOSTILE


def test_a_cached_result_s_writer_is_not_the_plan_s_to_say():
    plan = SimpleNamespace(dialect="duckdb", cache_hit=None)
    fresh, kept = SimpleNamespace(cache_entry=None), SimpleNamespace(cache_entry=object())
    assert je.written_by(plan) == je.written_by(plan, fresh) == "duckdb"
    assert je.written_by(plan, kept) is None
    assert je.written_by(SimpleNamespace(dialect="duckdb", cache_hit=([], None))) is None
