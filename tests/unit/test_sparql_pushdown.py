# Copyright (c) 2026 Kenneth Stott
# Canary: b5060298-acd7-4fa0-bc9d-c03a307b88c9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement's conditions, ORDER BY and LIMIT on a SPARQL table are pushed into the table's
SELECT (REQ-2138, REQ-2490): only what narrows the rows the statement can read, never what would
drop one."""

# Requirements: REQ-2138, REQ-2490

from __future__ import annotations

import pytest

from provisa.api_source.models import ApiColumn, ApiColumnType, ApiEndpoint
from provisa.sparql.pushdown import QUERY_ARG
from tests.sql_text import narrowed_query, sparql_pushed_arguments as pushed_arguments

T = ApiColumnType
TEMPLATE = (
    "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
    "SELECT ?name ?employees ?listed ?founded WHERE { ?c wdt:P1 ?name }"
)
COLUMNS = {
    "name": ("name", T.string),
    "employees": ("employees", T.integer),
    "listed": ("listed", T.boolean),
    "founded": ("founded", T.date),
    "listed_at": ("listedAt", T.timestamp),
}
INNER = "{ SELECT ?name ?employees ?listed ?founded WHERE { ?c wdt:P1 ?name } }"


def _narrowed(sql: str) -> str | None:
    return narrowed_query(TEMPLATE, sql, "co", COLUMNS)


def test_conditions_and_limit_become_filters_and_a_limit_after_the_prefixes():
    sql = "SELECT name FROM s.co WHERE name = 'Acme \"x\"' AND employees >= 10 LIMIT 5"
    assert _narrowed(sql) == (
        "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
        f"SELECT * WHERE {{\n  {INNER}\n"
        '  FILTER(STR(?name) = "Acme \\"x\\"")\n'
        "  FILTER(?employees >= 10)\n"
        "}\nLIMIT 5"
    )


def test_in_lists_and_booleans_are_pushed_with_an_alias():
    sql = "SELECT c.name FROM s.co AS c WHERE c.name IN ('a', 'b') AND c.listed = TRUE"
    narrowed = _narrowed(sql)
    assert narrowed is not None
    assert 'FILTER(STR(?name) IN ("a", "b"))' in narrowed
    assert "FILTER(?listed = true)" in narrowed
    assert "LIMIT" not in narrowed


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name FROM s.co WHERE name > 'm'",  # text order is the engine's collation
        "SELECT name FROM s.co WHERE founded = DATE '2020-01-01'",  # dates not pushed
        "SELECT name FROM s.co WHERE upper(name) = 'A'",
        "SELECT name FROM s.co WHERE name = $1",
        "SELECT a.name FROM s.co a JOIN s.x b ON a.name = b.n WHERE a.name = 'z' LIMIT 1",
        "SELECT name FROM s.co UNION ALL SELECT name FROM s.co WHERE name = 'z'",
    ],
)
def test_nothing_is_pushed_that_is_not_safely_the_endpoints_to_answer(sql):
    assert _narrowed(sql) is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM s.co LIMIT 1",
        "SELECT name FROM s.co ORDER BY name LIMIT 3",
        "SELECT DISTINCT name FROM s.co LIMIT 3",
        "SELECT name FROM s.co LIMIT 3 OFFSET 2",
        "SELECT name, employees FROM s.co GROUP BY name, employees LIMIT 3",
    ],
)
def test_a_limit_is_pushed_only_when_the_first_rows_are_the_answer(sql):
    assert _narrowed(sql) is None


def test_a_limit_is_kept_back_when_a_condition_is_not_pushed():
    narrowed = _narrowed("SELECT name FROM s.co WHERE name = 'a' AND upper(name) = 'A' LIMIT 3")
    assert narrowed is not None
    assert 'FILTER(STR(?name) = "a")' in narrowed and "LIMIT" not in narrowed


def test_a_bare_limit_is_pushed():
    assert _narrowed("SELECT name FROM s.co LIMIT 3") == (
        "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
        f"SELECT * WHERE {{\n  {INNER}\n}}\nLIMIT 3"
    )


def _endpoint(normalizer: str | None) -> ApiEndpoint:
    return ApiEndpoint(
        source_id="wd",
        path="/sparql",
        method="POST",
        table_name="co",
        columns=[ApiColumn(name="legalName", type=T.string)],
        body_encoding="form",
        query_template="SELECT ?legalName WHERE { ?c <urn:n> ?legalName }",
        response_normalizer=normalizer,
    )


def test_the_argument_reads_columns_by_their_sql_names():
    args = pushed_arguments(
        _endpoint("sparql_bindings"), "SELECT legal_name FROM co WHERE legal_name = 'A'", "co"
    )
    assert 'FILTER(STR(?legalName) = "A")' in args[QUERY_ARG]


def test_only_a_sparql_table_is_narrowed():
    assert pushed_arguments(_endpoint(None), "SELECT legal_name FROM co LIMIT 1", "co") == {}
    assert pushed_arguments(_endpoint("sparql_bindings"), "SELECT legal_name FROM co", "co") == {}


# --- a governed read: the table stands in its governed relation (REQ-039) ---

_RELATION = (
    '(SELECT "c"."name" AS "name", \'***\' AS "employees", "c"."listed" AS "listed", '
    '"c"."founded" AS "founded" FROM "s"."co" AS "c" WHERE "c"."listed" = TRUE) AS "c"'
)


def test_a_governed_read_pushes_the_row_rule_the_statements_conditions_and_its_limit():
    narrowed = _narrowed(f"SELECT c.name FROM {_RELATION} WHERE c.name = 'Acme' LIMIT 5")
    assert narrowed == (
        "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
        f"SELECT * WHERE {{\n  {INNER}\n"
        "  FILTER(?listed = true)\n"
        '  FILTER(STR(?name) = "Acme")\n'
        "}\nLIMIT 5"
    )


def test_a_governed_condition_on_a_masked_column_is_not_pushed_nor_the_limit():
    narrowed = _narrowed(f"SELECT c.name FROM {_RELATION} WHERE c.employees >= 10 LIMIT 5")
    assert narrowed == (
        "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
        f"SELECT * WHERE {{\n  {INNER}\n"
        "  FILTER(?listed = true)\n"
        "}"
    )


# --- ORDER BY, and the LIMIT with it (REQ-2490) ---

_HEAD = "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"


def test_a_sorted_top_n_is_answered_by_the_endpoint():
    # The engine's DESC puts nulls first (PostgreSQL's order); SPARQL puts an unbound value
    # last, so the place of nulls is a key of its own, stated before the column's.
    assert _narrowed("SELECT * FROM s.co ORDER BY employees DESC LIMIT 10") == (
        f"{_HEAD}SELECT * WHERE {{\n  {INNER}\n}}\n"
        "ORDER BY DESC(!BOUND(?employees)) DESC(?employees)\n"
        "LIMIT 10"
    )


def test_an_ascending_key_puts_nulls_last_unless_told_otherwise():
    narrowed = _narrowed("SELECT name FROM s.co ORDER BY employees, listed NULLS FIRST LIMIT 4")
    assert narrowed is not None
    assert narrowed.endswith(
        "ORDER BY ASC(!BOUND(?employees)) ASC(?employees) DESC(!BOUND(?listed)) ASC(?listed)\n"
        "LIMIT 4"
    )
    narrowed = _narrowed("SELECT name FROM s.co ORDER BY employees DESC NULLS LAST LIMIT 4")
    assert narrowed is not None
    assert "ORDER BY ASC(!BOUND(?employees)) DESC(?employees)\nLIMIT 4" in narrowed


def test_a_date_is_ordered_by_its_iso_text():
    narrowed = _narrowed("SELECT name FROM s.co ORDER BY founded DESC LIMIT 3")
    assert narrowed is not None
    assert "ORDER BY DESC(!BOUND(?founded)) DESC(STR(?founded))\nLIMIT 3" in narrowed


def test_an_offset_is_fetched_as_part_of_the_limit_never_skipped_twice():
    # The statement skips its OFFSET itself from the rows fetched, so the endpoint sends the
    # first OFFSET + LIMIT rows and skips none.
    narrowed = _narrowed("SELECT name FROM s.co ORDER BY employees LIMIT 3 OFFSET 2")
    assert narrowed is not None
    assert narrowed.endswith("ORDER BY ASC(!BOUND(?employees)) ASC(?employees)\nLIMIT 5")
    assert "OFFSET" not in narrowed


def test_an_offset_not_given_as_a_number_keeps_the_limit_back():
    narrowed = _narrowed("SELECT name FROM s.co ORDER BY employees LIMIT 3 OFFSET $1")
    assert narrowed is not None
    assert narrowed.endswith("}\nORDER BY ASC(!BOUND(?employees)) ASC(?employees)")


def test_conditions_order_and_limit_go_together():
    narrowed = _narrowed(
        "SELECT name FROM s.co WHERE listed = TRUE ORDER BY employees DESC LIMIT 2"
    )
    assert narrowed == (
        f"{_HEAD}SELECT * WHERE {{\n  {INNER}\n"
        "  FILTER(?listed = true)\n"
        "}\n"
        "ORDER BY DESC(!BOUND(?employees)) DESC(?employees)\n"
        "LIMIT 2"
    )


def test_a_sort_with_no_limit_is_pushed_alone():
    narrowed = _narrowed("SELECT name FROM s.co ORDER BY employees DESC")
    assert narrowed is not None
    assert narrowed.endswith("}\nORDER BY DESC(!BOUND(?employees)) DESC(?employees)")


def test_a_sort_is_pushed_but_not_the_limit_when_a_condition_is_not():
    narrowed = _narrowed("SELECT name FROM s.co WHERE upper(name) = 'A' ORDER BY employees LIMIT 3")
    assert narrowed is not None
    assert narrowed.endswith("}\nORDER BY ASC(!BOUND(?employees)) ASC(?employees)")


def test_an_output_name_and_an_ordinal_name_the_column_they_stand_for():
    for sql in (
        "SELECT employees AS staff FROM s.co ORDER BY staff DESC LIMIT 2",
        "SELECT name, employees FROM s.co ORDER BY 2 DESC LIMIT 2",
    ):
        narrowed = _narrowed(sql)
        assert narrowed is not None, sql
        assert narrowed.endswith("ORDER BY DESC(!BOUND(?employees)) DESC(?employees)\nLIMIT 2"), sql


@pytest.mark.parametrize(
    "sql",
    [
        # text order is the engine's collation, not the endpoint's
        "SELECT name FROM s.co ORDER BY employees, name LIMIT 3",
        # a timestamp with and without a zone the endpoint cannot order, the engine can
        "SELECT name FROM s.co ORDER BY listed_at LIMIT 3",
        "SELECT name FROM s.co ORDER BY employees + 1 LIMIT 3",
        'SELECT name FROM s.co ORDER BY name COLLATE "C" LIMIT 3',
        # an output name is the output it names before any column of the table
        "SELECT name AS employees FROM s.co ORDER BY employees LIMIT 3",
        "SELECT name, employees FROM s.co ORDER BY 1 LIMIT 3",
        "SELECT name AS Employees FROM s.co ORDER BY employees LIMIT 3",
        # the ordinal counts the columns a star stands for
        "SELECT *, listed FROM s.co ORDER BY 2 LIMIT 3",
        "SELECT DISTINCT employees FROM s.co ORDER BY employees LIMIT 3",
        "SELECT employees, count(*) FROM s.co GROUP BY employees ORDER BY employees LIMIT 3",
    ],
)
def test_a_sort_the_endpoint_would_order_differently_is_not_pushed_nor_the_limit(sql):
    narrowed = _narrowed(sql)
    assert narrowed is None or ("ORDER BY" not in narrowed and "LIMIT" not in narrowed), narrowed


@pytest.mark.parametrize("order", ["c.employees DESC", "employees DESC", "2 DESC"])
def test_a_sort_on_a_masked_column_is_not_pushed_nor_the_limit(order):
    narrowed = _narrowed(f"SELECT c.name, c.employees FROM {_RELATION} ORDER BY {order} LIMIT 5")
    assert narrowed == (
        "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
        f"SELECT * WHERE {{\n  {INNER}\n"
        "  FILTER(?listed = true)\n"
        "}"
    )


def test_a_governed_read_pushes_its_sort_and_limit():
    narrowed = _narrowed(f"SELECT c.name FROM {_RELATION} ORDER BY c.listed DESC LIMIT 5")
    assert narrowed is not None
    assert narrowed.endswith(
        "  FILTER(?listed = true)\n}\nORDER BY DESC(!BOUND(?listed)) DESC(?listed)\nLIMIT 5"
    )
