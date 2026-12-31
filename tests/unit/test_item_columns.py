# Copyright (c) 2026 Kenneth Stott
# Canary: 3d462917-b626-42cc-80c6-3c3dbf47d12c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A select item is one column only where every part of it is known to give one value; DuckDB is
asked of every form and every function taken for one."""

# Requirements: REQ-039, REQ-2131

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
import yaml
from sqlglot import exp

import provisa.transpiler  # noqa: F401  (Provisa's dialects)
from provisa.compiler.view_expand import parsed_view
from provisa.mv.item_columns import ONE_VALUE_FUNCTIONS, gives_one_column

pytestmark = pytest.mark.unit

_ONE = [
    "s.id",
    "id",
    "1",
    "NULL",
    "true",
    "title AS t",
    "(title)",
    "s.note",
    "note.region",
    "s.note.region",
    "(note).region",
    "note['region']",
    "s",
    "count(*)",
    "count(*) FILTER (WHERE id > 1)",
    "count(DISTINCT id)",
    "sum(id) + 1",
    "string_agg(title, ',' ORDER BY id)",
    "max(title) OVER (PARTITION BY id ORDER BY id ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
    "row_number() OVER (ORDER BY id)",
    "lag(title) OVER (ORDER BY id)",
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY id)",
    "upper(title)",
    "main.upper(title)",
    "system.main.upper(title)",
    "coalesce(title, 'x')",
    "nullif(title, 'x')",
    "title::varchar",
    "CAST(id AS decimal(10, 2))",
    "try_cast(title AS int)",
    "CASE WHEN id = 1 THEN title ELSE 'x' END",
    "CASE id WHEN 1 THEN title END",
    "title LIKE 'x%'",
    "title NOT LIKE 'x%'",
    "id IN (1, 2)",
    "id BETWEEN 1 AND 2",
    "NOT (id = 1 AND title IS NULL)",
    "-id",
    "title || 'x'",
    "id % 2",
    "now()",
    "current_date",
    "current_timestamp",
    "DATE '2026-01-01' + INTERVAL '1 day'",
    "extract(year FROM DATE '2026-01-01')",
    "date_trunc('month', DATE '2026-01-01')",
    "strftime(DATE '2026-01-01', '%Y')",
    "substring(title FROM 1 FOR 2)",
    "position('x' IN title)",
    "trim(BOTH 'x' FROM title)",
    "regexp_replace(title, 'x', 'y')",
    "split_part(title, 'x', 1)",
    "round(id, 2)",
    "greatest(id, 2)",
    "md5(title)",
    "[id, 2]",
    "{'a': id}",
    "struct_pack(a := id)",
    "row(id, 2)",
    "to_json(s)",
    "E'x\\n'",
    "split_part(title, E'\\t', 1)",
    "$$x$$",
    "[1, 2, 3][1:2]",
    "DATE '2026-01-01' + INTERVAL '1' DAY",
    "id IS DISTINCT FROM 2",
    "id = ANY([1, 2])",
    "title COLLATE nocase",
    "json_object('a', id)",
    "json_extract_string(to_json(s), '$.id')",
    "to_json(s) ->> 'id'",
    "list(title)",
    "generate_series(1, 2)",
    "(SELECT max(id) FROM dept)",
    "(SELECT unnest([1]))",
    "EXISTS (SELECT * FROM dept)",
    "id IN (SELECT id FROM dept)",
]
#: Those DuckDB has none of: PostgreSQL's, and Provisa's own.
_ONE_ELSEWHERE = [
    "X'ff'",
    "B'1'",
    "N'x'",
    "ARRAY(SELECT id FROM dept)",
    "title IS JSON",
    "JSON_VALUE(note, '$.a')",
    "JSON_OBJECT('a': id)",
    "JSON_ARRAYAGG(id ORDER BY id)",
    "title ~* 'x'",
    "unaccent(title)",
    "st_x(note)",
    "make_interval(days => 1)",
    "pg_catalog.upper(title)",
    "to_char(id, '99')",
    "json_build_object('a', id)",
    "cosine_similarity(title, 'x')",
    "embed('model', title)",
]
_NOT_KNOWN = [
    "*",
    "s.*",
    "(s.*)",
    "note.*",
    "* EXCLUDE (id)",
    "* LIKE 'id'",
    "* NOT LIKE 'id'",
    "* ILIKE 'id'",
    "* GLOB 'id*'",
    "* SIMILAR TO 'id'",
    "s.* LIKE 'id'",
    "s.* NOT LIKE 'id'",
    "s.* GLOB 'id*'",
    "(s.* LIKE 'id')",
    "COLUMNS('id')",
    "COLUMNS(s.*)",
    "COLUMNS('id')::varchar",
    "upper(COLUMNS('title|region'))",
    "coalesce(*COLUMNS('id'))",
    "CASE WHEN true THEN COLUMNS('id') END",
    "unnest(s)",
    '"unnest"(s)',
    "unnest(s) AS id",
    "unnest([s], recursive := true)",
    "(unnest(s))",
    "unlist(s)",
    "UNLIST(s)",
    '"unlist"(s)',
    "unlist(s) AS id",
    "unlist([s], recursive := true)",
    "main.unnest(s)",
    "main.unlist(s)",
    "pg_catalog.unnest(s)",
    "system.main.unnest(s)",
    "not_known(id)",
    "upper(not_known(id))",
    "anywhere.upper(title)",
    "count(not_known(id))",
    "count(s.*)",
]


def _item(said: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    select = parsed_view(f"SELECT {said} FROM dept s")
    assert isinstance(select, exp.Select)
    [item] = select.expressions
    return item


@pytest.mark.parametrize("said", [*_ONE, *_ONE_ELSEWHERE])
def test_an_item_of_known_parts_is_one_column(said):
    assert gives_one_column(_item(said))


@pytest.mark.parametrize("said", _NOT_KNOWN)
def test_any_other_item_is_not_known_to_be_one(said):
    assert not gives_one_column(_item(said))


@pytest.fixture(scope="module")
def dept():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE dept(id INT, region VARCHAR, title VARCHAR, "
        "note STRUCT(id INT, region VARCHAR))"
    )
    yield con
    con.close()


@pytest.mark.parametrize("said", _ONE)
def test_duckdb_gives_one_column_for_each_item_taken_for_one(dept, said):
    assert len(dept.execute(f"SELECT {said} FROM dept s").description) == 1


def test_duckdb_gives_one_column_for_each_function_known(dept):
    """Whatever it is given: a row, two, a list of them or a text."""
    several, answered = [], 0
    for name in sorted(ONE_VALUE_FUNCTIONS):
        for given in ("s", "[s]", "s, s", "title"):
            try:
                found = dept.execute(f'DESCRIBE SELECT "{name}"({given}) FROM dept s').fetchall()
            except duckdb.Error:
                continue  # it has none of the name that takes those
            answered += 1
            if len(found) != 1:
                several.append(name)
    assert several == []
    assert answered > 300


def _functions_duckdb_reads_a_value_by() -> set[str]:
    with duckdb.connect() as con:  # a database of its own holds DuckDB's functions alone
        names = con.execute(
            "SELECT DISTINCT function_name FROM duckdb_functions() "
            "WHERE function_type IN ('scalar', 'aggregate', 'macro') "
            "AND regexp_matches(function_name, '^[a-z][a-z_0-9]*$') "
            "AND NOT starts_with(function_name, 'collate_')"
        ).fetchall()
    return {name for (name,) in names}


def test_every_function_duckdb_reads_a_value_by_is_known():
    names = _functions_duckdb_reads_a_value_by()
    assert names
    assert names - ONE_VALUE_FUNCTIONS == set()


def test_the_functions_read_are_duckdbs_own_whatever_the_shared_connection_holds():
    """Another test's cast to INET loads that extension, html_escape with it, on the connection
    every ``duckdb.sql`` of the process shares."""
    duckdb.sql("CREATE MACRO of_another_test(x) AS x")
    try:
        assert "of_another_test" not in _functions_duckdb_reads_a_value_by()
    finally:
        duckdb.sql("DROP MACRO of_another_test")


def test_no_function_the_parser_reads_as_a_table_is_known():
    tables = [
        kind
        for kind in vars(exp).values()
        if isinstance(kind, type) and issubclass(kind, exp.UDTF) and issubclass(kind, exp.Func)
    ]
    assert exp.Explode in tables and exp.Unnest in tables
    for kind in (*tables, exp.Columns, exp.JSONTable, exp.XMLTable):
        assert ONE_VALUE_FUNCTIONS.isdisjoint(n.lower() for n in kind.sql_names()), kind


def test_a_name_qualified_as_an_engine_s_own_parses_as_that_function():
    """The call is found inside its qualifier, not taken for a field of a value."""
    item = sqlglot.parse_one("SELECT main.unnest(s)", read="postgres").expressions[0]
    assert isinstance(item, exp.Dot)
    assert not gives_one_column(item)


_ROOT = Path(__file__).resolve().parents[2]


def _texts(held: Any) -> Iterator[str]:
    if isinstance(held, dict):
        held = list(held.values())
    if isinstance(held, list):
        for one in held:
            yield from _texts(one)
    elif isinstance(held, str):
        yield held


def _shipped() -> Iterator[tuple[str, str]]:
    """Each statement the configurations, the demos and the documentation hold, by its file."""
    for folder in ("config", "demo"):
        for path in sorted((_ROOT / folder).rglob("*.yaml")):
            for held in yaml.load_all(path.read_text(), Loader=yaml.CSafeLoader):
                yield from ((str(path.relative_to(_ROOT)), text) for text in _texts(held))
    for path in sorted((_ROOT / "docs").glob("*.md")):
        for block in re.findall(r"```\w*\n(.*?)```", path.read_text(), re.S):
            yield from ((str(path.relative_to(_ROOT)), text) for text in block.split(";"))


def _transforms() -> set[str]:
    """The column transforms the demos register, and the one the documentation shows."""
    found = {"clean_address"}
    for path in (_ROOT / "demo").rglob("config.yaml"):
        for command in (yaml.load(path.read_text(), Loader=yaml.CSafeLoader) or {}).get(
            "functions"
        ) or []:
            if command.get("impl_kind") == "code_columns":
                found.add(command["name"])
    return found


def test_every_item_of_a_shipped_statement_is_told():
    """No view a demo, a configuration or the documentation defines holds an item not known."""
    transforms, unknown, read = _transforms(), [], 0
    for where, text in _shipped():
        if not re.match(r"(\s|--[^\n]*\n)*(select|with)\b", text, re.I):
            continue
        try:
            tree = sqlglot.parse_one(text, read="postgres")
        except sqlglot.errors.SqlglotError:
            continue  # prose, another language, or a form with parts left out
        read += 1
        for select in tree.find_all(exp.Select):
            for item in select.expressions:
                transformed = isinstance(item, exp.Anonymous) and item.name.lower() in transforms
                if not (item.is_star or transformed or gives_one_column(item)):
                    unknown.append((where, item.sql()))
    assert unknown == []
    assert read > 200
