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
import uuid
from types import SimpleNamespace

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.sql_types import ColumnRef
from provisa.core.json_refusal import JsonValueRefused
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.transpiler.transpile import transpile
from tests import city_rows
from tests.nested_forms import QUERIES, ROOTS, answer, city, compiled
from tests.nested_values import model, statement
from tests.helpers import stand_in_plan

# --- The answers of the two forms -------------------------------------------------------------

CITY = city()


@pytest.fixture(scope="module")
def duck():
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA city")
        for name, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in columns)})")
            con.executemany(
                f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in columns)})",
                CITY[name],
            )
        yield lambda tree, params: con.execute(city_rows.on_duckdb(tree), params).fetchall()


@pytest.fixture(scope="module")
def postgres(_city_on_postgres):
    """PostgreSQL whose keys are indexed: each read is stated per row of its parent."""
    return _city_on_postgres(city_rows.on_postgres)


@pytest.fixture(scope="module")
def unindexed(_city_on_postgres):
    """PostgreSQL with no index: each read is grouped."""
    return _city_on_postgres(city_rows.unindexed)


@pytest.fixture(scope="module")
def _city_on_postgres(embedded_postgres):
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
                        CITY[table],
                    )

            def read_by(written):
                def read(tree, params):
                    cur = psycopg.RawCursor(con)
                    cur.execute(written(tree), params)
                    return cur.fetchall()

                return read

            yield read_by
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("roots", ROOTS)
@pytest.mark.parametrize("case", list(QUERIES))
@pytest.mark.parametrize("engine", ["postgres", "unindexed", "duck"])
def test_the_answer_is_the_flat_rowsanswer(request, engine, case, roots):
    read = request.getfixturevalue(engine)
    query = f"{{ zones({roots}) {{ id kind {QUERIES[case]} }} }}"
    nested = answer(read, query, flat=False)
    assert nested == answer(read, query, flat=True)
    assert len(nested) == (9 if "limit" in roots else 40)


@pytest.mark.parametrize("engine", ["postgres", "unindexed", "duck"])
def test_a_to_one_s_answer_is_the_flat_rowsanswer(request, engine):
    read = request.getfixturevalue(engine)
    query = (
        "{ trips(order_by: [{id: asc}], limit: 200, offset: 10)"
        " { id zone { id kind } driver { id grade } } }"
    )
    assert answer(read, query, flat=False) == answer(read, query, flat=True)


# --- The statement PostgreSQL is sent ----------------------------------------------------------


def _sent(query: str) -> exp.Expr:
    return sqlglot.parse_one(city_rows.on_postgres(compiled(query)[1]), read="postgres")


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
    got = answer(postgres, query, flat=False)
    assert got == answer(postgres, query, flat=True)
    assert any(z["trips"] for z in got)


def test_another_product_reads_its_target_once():
    """CockroachDB, Greenplum and the engine keep the compiler's grouped read of a plain list."""
    tree = compiled("{ zones { kind trips { fare } } }")[1].sql("postgres")
    sent = transpile(
        tree, "postgres", generated=True, json_build_object=True, engine_kind="greenplum"
    )
    read = sqlglot.parse_one(sent, read="postgres")
    assert not list(read.find_all(exp.Lateral)) and list(read.find_all(exp.Group))


def test_the_roots_are_chosen_before_a_read_runs_for_each():
    tree = _sent(
        "{ zones(where: {kind: {eq: 1}}, order_by: [{id: asc}], limit: 5, offset: 2)"
        " { id trips { id } } }"
    )
    roots = tree.args["from_"].this
    assert isinstance(roots, exp.Subquery)
    assert all(roots.this.args.get(part) for part in ("where", "order", "limit", "offset"))
    assert not tree.args.get("offset") and not tree.args.get("where") and tree.args["order"]
    # The answer's most rows are still said at the statement's end, where the driver and the HTTP
    # adapter read them (row_bound): unsaid, the adapter keeps no such read.
    assert tree.args["limit"] == roots.this.args["limit"]
    assert tree.sql("postgres").endswith(f" {tree.args['limit'].sql('postgres').strip()}")


@pytest.mark.parametrize("engine", ["postgres", "unindexed", "duck"])
def test_a_name_selected_twice_is_one_member(request, engine):
    read = request.getfixturevalue(engine)
    root, tree = compiled("{ zones { id trips { fare id fare } } }")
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


def _decimals(text: str, by: str, exact: bool) -> list[dict]:
    """``text``, a list whose ``a`` is a decimal, as the answer of either setting holds it."""
    paths = frozenset() if exact else frozenset({"a"})
    column = _column("plain", json_decimals=paths, exact_decimals=exact)
    batches = je._encoders().RowBatches([[(text,)]], None)
    body = je.graphql_field(batches, [column], None, by).body
    return json.loads(body, parse_float=lambda digits: ("number", digits))[0]["trips"]


@pytest.mark.parametrize("by", ["duckdb", "trino", "clickhouse", "cockroachdb"])
def test_digits_an_engine_hands_over_as_a_string_are_the_number_the_setting_asks_for(by):
    """REQ-2171: exact decimals off, such an engine's JSON is not yet the answer's."""
    text = '[{"a":"1.50"},{"a":null}]'
    assert _decimals(text, by, exact=False) == [{"a": ("number", "1.50")}, {"a": None}]
    assert _decimals(text, by, exact=True) == [{"a": "1.50"}, {"a": None}]


def test_postgresql_s_own_number_is_written_as_its_bytes():
    column = _column("plain", json_decimals=frozenset({"a"}), exact_decimals=False)
    batches = je._encoders().RowBatches([[(_SPACED,)]], None)
    body = je.graphql_field(batches, [column], None, "postgres").body.decode()
    assert body == '[{"trips":' + _SPACED + "}]"


@pytest.mark.parametrize(
    "product, by",
    [
        ("cockroachdb", "cockroachdb"),
        ("yugabytedb", "postgres"),
        ("greenplum", "postgres"),
        (None, "postgres"),
    ],
)
def test_a_product_with_json_forms_of_its_own_is_the_writer(product, by):
    """CockroachDB hands a decimal's digits over as a string, which PostgreSQL's dialect alone does
    not say (REQ-2404, REQ-2171)."""
    plan = stand_in_plan(dialect="postgres", product=product)
    assert je.written_by(plan) == by


@pytest.mark.parametrize("exact, built", [(False, None), (True, "checked")])
def test_json_holding_an_array_of_decimals_is_parsed_where_they_are_numbers(exact, built):
    """REQ-2171: an array read as its JSON form holds its decimals as strings on every engine."""
    root, _ = statement(model(["tolls"], exact), "{ vals { children { tolls } } }")
    (column,) = [c for c in root.columns if c.json]
    assert column.built == built
    assert column.json_decimals == (frozenset() if exact else {"tolls"})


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


@pytest.mark.parametrize("engine", ["postgres", "unindexed", "duck"])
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
    said = json.loads(je.graphql_field(batches, root.columns, None, "postgres").body)
    (children,) = [v["children"] for v in said if v["children"]]
    assert [c["txt"] for c in children] == _HOSTILE


def test_a_cached_result_s_writer_is_not_the_plan_s_to_say():
    plan = stand_in_plan(dialect="duckdb")
    fresh, kept = SimpleNamespace(cache_entry=None), SimpleNamespace(cache_entry=object())
    assert je.written_by(plan) == je.written_by(plan, fresh) == "duckdb"
    assert je.written_by(plan, kept) is None
    assert je.written_by(stand_in_plan(dialect="duckdb", cache_hit=([], None))) is None
