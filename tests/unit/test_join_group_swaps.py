# Copyright (c) 2026 Kenneth Stott
# Canary: 0c0d8a57-6a1e-4f0b-9d35-6b7f3a5a1e42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A parenthesised join group keeps its joins where its first item is written another way: a catalog
table, a set-returning function, an operation function, a command's rows (REQ-039, REQ-532). The
parser hangs the group's joins on that item, and what is joined there is rewritten too."""

# Requirements: REQ-039, REQ-532, REQ-2167

from __future__ import annotations

import asyncio

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.join_groups import joins_kept
from provisa.executor.command_localize import localize_commands
from provisa.federation.duckdb_pg_functions import register
from provisa.pgcatalog_core import statements
from provisa.pgwire.catalog_rewrite import _rewrite_for_duckdb
from provisa.pgwire.catalog_route import CatalogRequest, address
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler.metadata_facts import catalog_facts
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit.test_operation_functions import _expanded

_ZONES = [
    "CREATE SCHEMA s",
    "CREATE TABLE s.zones(id INTEGER, name VARCHAR)",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b'), (4, 'd'), (5, 'b')",
]


def _duckdb(*said: str) -> list[tuple]:
    with duckdb.connect() as con:
        register(con)
        for statement in (*_ZONES, *said[:-1]):
            con.execute(statement)
        return sorted(con.execute(said[-1]).fetchall(), key=repr)


# --- functions ------------------------------------------------------------------------------- #

_CALLS = [
    """json_each('{"a": 1, "b": 2}') j""",
    "json_array_elements('[1, 2]') j",
    "json_object_keys('{\"a\": 1}') j",
    "jsonb_path_query('[1, 2]', '$[*]') j",
    "json_to_recordset('[{\"a\": 1}]') AS j(a int)",
    "XMLTABLE('/r' PASSING ('<r/>'::xml) COLUMNS v text) AS j",
    "pg_options_to_table('{a=1,b=2}'::text[]) j",
]


@pytest.mark.parametrize("call", _CALLS)
def test_a_functions_rows_keep_the_joins_of_the_group(call):
    for joined, rows in (("ON false", 0), ("ON y.id = 4", None)):
        alone = _duckdb(transpile_to_duckdb(f"SELECT count(*) FROM {call}", generated=False))
        for group in (
            f"({call} JOIN s.zones y {joined}) AS g",
            f"({call} JOIN s.zones y {joined})",
        ):
            written = transpile_to_duckdb(f"SELECT count(*) FROM {group}", generated=False)
            assert _duckdb(written) == ([(rows,)] if rows is not None else alone), written


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (  # the joined one is written another way too
            """SELECT count(*) FROM (json_each('{"a": 1}') j JOIN json_each('{"a": 2, "b": 3}') k
            ON k.key = j.key) AS g""",
            [(1,)],
        ),
        (  # with no parentheses: k is joined to j, and both to z
            """SELECT z.id FROM s.zones z JOIN json_each('{"a": 1}') j
            JOIN json_each('{"b": 3}') k ON k.key = j.key ON true""",
            [],
        ),
        (  # a call in the group's condition
            """SELECT count(*) FROM (json_array_elements_text('[1, 9]') j(v) JOIN s.zones y
            ON y.id = j.v::int AND jsonb_array_length('[1]'::jsonb) = 1) AS g""",
            [(1,)],
        ),
    ],
)
def test_what_a_function_is_joined_to_is_rewritten_too(sql, rows):
    written = transpile_to_duckdb(sql, generated=False)
    assert _duckdb(written) == rows, written


def test_a_lateral_call_on_trino_keeps_the_join_written_on_it():
    sql = """SELECT z.id FROM s.zones z JOIN json_each(z.name) j JOIN s.zones y
    ON y.name = j.key ON true"""
    written = transpile(sql, "trino", generated=False)
    tree = sqlglot.parse_one(written, read="trino")
    assert "y" in {t.alias for t in tree.find_all(exp.Table)}, written
    assert len(list(tree.find_all(exp.Lateral))) == 1, written


# --- the catalog ----------------------------------------------------------------------------- #

_CLASSES = "(1, 'orders', 10), (2, 'pg_class', 11)"
_NAMESPACES = "(10, 'app'), (11, 'pg_catalog')"
_GROUPS = {
    "SELECT count(*) FROM (pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON false) AS g": [
        (0,)
    ],
    "SELECT g.relname FROM (pg_catalog.pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " AND n.nspname = 'app') AS g": [("orders",)],
    "SELECT a.relname FROM pg_catalog.pg_class a JOIN pg_catalog.pg_class c JOIN"
    " pg_catalog.pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'app' ON c.oid = a.oid": [
        ("orders",)
    ],
}
_FUNCTIONS = {
    "SELECT count(*) FROM (pg_catalog.unnest(ARRAY[1, 2]) x JOIN pg_catalog.pg_class c ON false)"
    " AS g": [(0,)],
    "SELECT count(*) FROM (pg_catalog.unnest(ARRAY[1, 7]) x JOIN pg_catalog.pg_class c"
    " ON c.oid = x) AS g": [(1,)],
}


def _catalog(schema: str, prefix: str) -> list[str]:
    """The two catalog tables where a host keeps them."""
    return [
        *([f"CREATE SCHEMA {schema}"] if schema != "main" else []),
        f"CREATE TABLE {schema}.{prefix}pg_class(oid BIGINT, relname VARCHAR, relnamespace BIGINT)",
        f"INSERT INTO {schema}.{prefix}pg_class VALUES {_CLASSES}",
        f"CREATE TABLE {schema}.{prefix}pg_namespace(oid BIGINT, nspname VARCHAR)",
        f"INSERT INTO {schema}.{prefix}pg_namespace VALUES {_NAMESPACES}",
    ]


@pytest.mark.parametrize(("sql", "rows"), [*_GROUPS.items(), *_FUNCTIONS.items()])
def test_a_catalog_table_written_for_duckdb_keeps_the_joins_of_the_group(sql, rows):
    written = _rewrite_for_duckdb(sql, "reader", "sales_db")
    assert "pg_catalog.pg_" not in written, written
    assert _duckdb(*_catalog("main", "_"), written) == rows, written


@pytest.mark.parametrize(
    "call",
    [
        "information_schema._pg_expandarray(ARRAY[1, 2]) x",
        "pg_catalog.pg_available_extension_versions() x",
        "pg_catalog.getpgusername() x",
    ],
)
def test_a_catalog_function_written_for_duckdb_keeps_the_joins_of_the_group(call):
    sql = f"SELECT count(*) FROM ({call} JOIN pg_catalog.pg_class c ON false) AS g"
    written = _rewrite_for_duckdb(sql, "reader", "sales_db")
    extensions = "CREATE TABLE _pg_extension(extname VARCHAR, extversion VARCHAR)"
    filled = "INSERT INTO _pg_extension VALUES ('plpgsql', '1.0')"
    assert _duckdb(*_catalog("main", "_"), extensions, filled, written) == [(0,)], written


_REQUEST = CatalogRequest(
    role_id="reader",
    database="sales_db",
    facts=catalog_facts("reader", {1: {"SELECT"}}),
    settings={"server_version": "17.0"},
)


def _addressed(sql: str) -> str:
    return address(ClientStatement(sql), _REQUEST)[0].sql(dialect="duckdb")


@pytest.mark.parametrize(("sql", "rows"), [*_GROUPS.items(), *_FUNCTIONS.items()])
def test_a_catalog_table_read_of_the_meta_domain_keeps_the_joins_of_the_group(sql, rows):
    written = _addressed(sql)
    assert _duckdb(*_catalog("meta", "catalog_"), written) == rows, written


@pytest.mark.parametrize(
    "call",
    ["pg_catalog.pg_get_keywords() x", "pg_catalog.string_to_array('a,b', ',') x"],
)
def test_a_catalog_functions_form_keeps_the_joins_of_the_group(call):
    sql = f"SELECT count(*) FROM ({call} JOIN pg_catalog.pg_class c ON false) AS g"
    written = _addressed(sql)
    assert _duckdb(*_catalog("meta", "catalog_"), written) == [(0,)], written


@pytest.mark.parametrize(("sql", "rows"), _GROUPS.items())
def test_a_catalog_table_a_code_host_keeps_keeps_the_joins_of_the_group(sql, rows):
    def place(relation: tuple[str, str], alias: exp.TableAlias) -> exp.Expr:
        kept = exp.table_(relation[1], db="pgc")
        kept.set("alias", alias)
        return kept

    written = statements.address(statements.parse(sql), place).sql(dialect="duckdb")
    assert _duckdb(*_catalog("pgc", ""), written) == rows, written


# --- operation functions and commands -------------------------------------------------------- #


def test_an_operation_function_of_a_column_keeps_the_joins_of_the_group():
    pets = [
        "CREATE SCHEMA pets",
        'CREATE TABLE pets.pet_by_id(id INTEGER, "_nf_petId" INTEGER, "_nf_lang" VARCHAR)',
        "INSERT INTO pets.pet_by_id VALUES (1, 1, NULL), (2, 2, NULL), (5, 5, NULL)",
    ]
    sql = """SELECT z.id FROM s.zones z JOIN get_pet(z.id) g JOIN s.zones y
    ON y.id = g.id AND y.name = 'b' ON true"""
    written = sqlglot.transpile(_expanded(sql), read="postgres", write="duckdb")[0]
    assert _duckdb(*pets, written) == [(2,), (5,)], written


@pytest.mark.parametrize("returned", [[{"id": 2}, {"id": 4}], []])
@pytest.mark.parametrize(
    ("sql", "names"),
    [
        ("SELECT g.name FROM (enrich('x') e JOIN s.zones y ON y.id = e.id) AS g", ["b", "d"]),
        (
            "SELECT z.name FROM s.zones z JOIN enrich('x') e JOIN s.zones y"
            " ON y.id = e.id AND y.name = 'd' ON z.id = e.id",
            ["d"],
        ),
    ],
)
def test_a_commands_rows_keep_the_joins_of_the_group(sql, names, returned):
    async def run(name, args):
        return returned

    command = {"name": "enrich", "output_columns": [{"name": "id", "type": "integer"}]}
    tree = sqlglot.parse_one(sql, read="postgres")
    assert asyncio.run(localize_commands(tree, {"enrich": command}, run))
    written = tree.sql(dialect="duckdb")
    assert _duckdb(written) == ([(n,) for n in names] if returned else []), written


# --- the helper ------------------------------------------------------------------------------ #


def test_a_table_a_step_leaves_keeps_its_joins_rewritten_once():
    seen: list[str] = []

    def step(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Table):
            seen.append(node.name)
            if node.name == "b":
                return exp.to_table("d")
        return node

    tree = sqlglot.parse_one("SELECT 1 FROM (a JOIN b JOIN c ON true ON true)", read="postgres")
    written = tree.transform(joins_kept(step)).sql(dialect="postgres")
    assert written == "SELECT 1 FROM (a JOIN d JOIN c ON TRUE ON TRUE)"
    assert seen == ["a", "b", "c"]
