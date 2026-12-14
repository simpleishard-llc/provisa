# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1f8a3c-7e92-4b06-a4d1-c83b2e6f9a17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: pgwire's described types and catalog addressing read the client's statement on its one
tree. declared_casts, result_types and the catalog route's address are handed the statement, read
no text again, and leave the statement's shared tree as it was."""

# Requirements: REQ-913, REQ-2167, REQ-2190

from __future__ import annotations

import pytest
import sqlglot

from provisa.executor.result import QueryResult
from provisa.pgwire import catalog
from provisa.pgwire.cast_types import declared_casts, statement_casts
from provisa.pgwire.catalog_route import CatalogRequest, address
from provisa.pgwire.catalog_types import result_types
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler.metadata_facts import catalog_facts

_REQUEST = CatalogRequest(
    role_id="reader",
    database="sales_db",
    facts=catalog_facts("reader", {1: {"SELECT"}}),
    settings={"server_version": "17.0"},
    pid=4242,
)


def _read_once(sql: str, parsed: list[str]) -> ClientStatement:
    """``sql`` as a client statement whose one tree is already read; its own read is not one of
    the ``parsed`` texts a step under test parses."""
    statement = ClientStatement(sql)
    assert statement.tree() is not None
    parsed.clear()
    return statement


@pytest.fixture
def parsed(monkeypatch) -> list[str]:
    """Each text sqlglot parses from here on (a catalog form's template included): a step that
    reads the statement's tree parses none of the statement's text."""
    texts: list[str] = []
    for name in ("parse_one", "parse"):
        real = getattr(sqlglot, name)

        def spy(sql, *args, _real=real, **kwargs):
            texts.append(sql)
            return _real(sql, *args, **kwargs)

        monkeypatch.setattr(sqlglot, name, spy)
    return texts


def test_declared_casts_types_a_null_cast_column_from_the_tree(parsed):
    statement = _read_once("SELECT CAST(NULL AS date) AS d, 1 AS n /* declared_casts */", parsed)
    before = statement.tree().sql(dialect="postgres")
    declared = declared_casts(statement)
    assert declared is not None
    assert [None if c is None else c.oid for c in declared] == [1082, None]
    assert statement.tree().sql(dialect="postgres") == before
    assert statement.text not in parsed


def test_declared_casts_answers_none_for_a_statement_that_is_no_select(parsed):
    statement = _read_once("INSERT INTO t VALUES (1) /* declared_casts none */", parsed)
    assert declared_casts(statement) is None
    assert statement_casts(statement) is None
    assert statement.text not in parsed


def test_result_types_names_a_catalog_columns_type_on_a_copy_of_the_tree(parsed):
    statement = _read_once("SELECT relname, oid FROM pg_class /* result_types */", parsed)
    before = statement.tree().sql(dialect="postgres")
    assert result_types(statement) == (("relname", "name"), ("oid", "oid"))
    assert statement.tree().sql(dialect="postgres") == before
    assert statement.text not in parsed


def test_result_types_of_an_unreadable_statement_is_empty():
    assert result_types(ClientStatement("SELECT FROM WHERE (( /* result_types bad */")) == ()


def test_address_writes_the_meta_statement_from_the_tree(parsed):
    statement = _read_once("SELECT relname FROM pg_catalog.pg_class", parsed)
    before = statement.tree().sql(dialect="postgres")
    addressed, _asked = address(statement, _REQUEST)
    assert addressed.sql(dialect="postgres") == ADDRESSED_PG_CLASS
    assert statement.tree().sql(dialect="postgres") == before
    assert statement.text not in parsed


def test_address_raises_the_error_an_unreadable_statement_was_read_with():
    from sqlglot.errors import ParseError

    with pytest.raises(ParseError):
        address(ClientStatement("SELECT FROM WHERE (("), _REQUEST)


def test_as_declared_types_a_catalog_result_by_the_statement(parsed):
    statement = _read_once("SELECT relname FROM pg_class /* as_declared */", parsed)
    result = catalog._as_declared(
        statement, QueryResult(rows=[("t",)], column_names=["relname"], column_types=["VARCHAR"])
    )
    assert result.column_types == ["name"]
    assert statement.text not in parsed


ADDRESSED_PG_CLASS = "SELECT relname FROM meta.catalog_pg_class AS pg_class"
