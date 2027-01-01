# Copyright (c) 2026 Kenneth Stott
# Canary: 3803f61c-3aaa-40f0-8d28-60d45dcb4a20
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A json column over SPARQL is a literal of its text, and a money column of its number, whichever
engine reads the row and whether it is held hot (REQ-2135, REQ-2171, REQ-2320).

The engine puts a term in a JSON object. A json value there was handed over parsed, and answered as
Python's text of it (``{'a': 1.5}``); PostgreSQL wrote a money as ``$12.34``, no xsd:decimal."""

# Requirements: REQ-2135, REQ-2171, REQ-2320

from __future__ import annotations

import pytest

from provisa.compiler.introspect import ColumnMetadata
from provisa.sparql_query.results import rdf_term
from provisa.transpiler.transpile import transpile
from tests.sql_text import apply_governance, lower_to_catalog_physical
from tests.unit.test_sparql_masked_column import NAME, STARS, TIER, Masked
from tests.unit.test_sparql_open_pattern_rights import BASE, public_url  # noqa: F401

TEXT = '{"a": 1.50, "b": [1, null]}'
QUERIES = {
    "named": f"SELECT ?t WHERE {{ ?c {TIER} ?t }}",
    "optional": f"SELECT ?t WHERE {{ ?c {NAME} ?n OPTIONAL {{ ?c {TIER} ?t }} }}",
    "open": f"SELECT ?t WHERE {{ ?c ?p ?t FILTER(?p = {TIER}) }}",
}


class Typed(Masked):
    """The shop model with customers.tier registered ``data_type``, of ``subtype``."""

    def __init__(self, data_type: str, subtype: str | None = None) -> None:
        super().__init__(STARS, ColumnMetadata("tier", data_type, True, subtype=subtype))

    def written(self, query: str, dialect: str) -> str:
        tree, _ = self.sparql(query)
        lowered = lower_to_catalog_physical(apply_governance(tree.copy(), self.gov), self.ctx)
        return transpile(lowered, dialect, generated=False)


@pytest.mark.parametrize("query", QUERIES.values(), ids=QUERIES)
@pytest.mark.parametrize("data_type", ["json", "jsonb"])
def test_a_json_column_is_the_text_the_engine_holds(query, data_type):
    model = Typed(data_type)
    model.con.execute("DROP TABLE pg.public.customers")
    # As hot rows are held.
    model.con.execute("CREATE TABLE pg.public.customers (id INTEGER, name VARCHAR, tier JSON)")
    model.con.execute("INSERT INTO pg.public.customers VALUES (1, 'x', ?)", [TEXT])
    assert model.values(query) == [{"t": TEXT}]


@pytest.mark.parametrize("query", QUERIES.values(), ids=QUERIES)
def test_postgresql_writes_a_money_as_its_number_and_a_json_as_its_text(query):
    assert "AS DECIMAL)" in Typed("numeric(21,4)", "money").written(query, "postgres")
    assert "AS TEXT)" in Typed("jsonb").written(query, "postgres")


@pytest.mark.parametrize("query", QUERIES.values(), ids=QUERIES)
def test_an_unsized_numeric_that_is_no_money_keeps_its_digits(query):
    """Money is written to four decimals where its engine may hold it as text; no other decimal."""
    assert "DECIMAL(21, 4)" in Typed("numeric", "money").written(query, "duckdb")
    assert "DECIMAL" not in Typed("numeric").written(query, "duckdb")


def test_a_json_value_an_expression_makes_is_json_text():
    assert str(rdf_term({"literal": {"a": [1, None, "é"]}}, BASE)) == '{"a": [1, null, "é"]}'
