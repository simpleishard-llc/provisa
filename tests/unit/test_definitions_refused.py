# Copyright (c) 2026 Kenneth Stott
# Canary: 7b4e2c90-5a18-4d36-8f72-1c9d0e6a3b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Nothing is defined through a query protocol.

A statement that creates, alters or drops a relation is refused with one message, decided in
one place — the semantic layer of the one pipeline, where a statement has been parsed and is
not yet governed or routed. Data writes are not definitions and pass. A surface that must tell
a text's language before it can parse it (Cypher, Flight) recognises a definition from its
opening words and raises the same refusal."""

from __future__ import annotations

import inspect

import pytest
import sqlglot

from provisa.compiler.definitions import (
    DefinitionNotAvailable,
    definition_kind,
    definition_refusal,
    refuse_definition,
    refuse_definition_text,
)

_SQL_DEFINITIONS = [
    ("CREATE TABLE t AS SELECT 1", "CREATE TABLE"),
    ("CREATE TABLE t (id INT)", "CREATE TABLE"),
    ("CREATE VIEW v AS SELECT 1", "CREATE VIEW"),
    ("CREATE OR REPLACE VIEW v AS SELECT 1", "CREATE VIEW"),
    ("CREATE MATERIALIZED VIEW m AS SELECT 1", "CREATE VIEW"),
    ("CREATE INDEX i ON t (a)", "CREATE INDEX"),
    ("CREATE UNIQUE INDEX i ON t (a)", "CREATE INDEX"),
    ("CREATE SCHEMA s", "CREATE SCHEMA"),
    ("CREATE SEQUENCE q", "CREATE SEQUENCE"),
    ("ALTER TABLE t ADD COLUMN a INT", "ALTER TABLE"),
    ("ALTER VIEW v RENAME TO w", "ALTER VIEW"),
    ("ALTER SEQUENCE q RESTART", "ALTER SEQUENCE"),  # kept by the parser as a raw command
    ("DROP TABLE t", "DROP TABLE"),
    ("DROP VIEW v", "DROP VIEW"),
    ("DROP INDEX i", "DROP INDEX"),
    ("DROP SCHEMA s", "DROP SCHEMA"),
]
_SQL_DATA = [
    "SELECT 1",
    "INSERT INTO t VALUES (1)",
    "UPDATE t SET a = 1",
    "DELETE FROM t",
    "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET a = 1",
]
_HOW = (
    "is not available here: create it in the model (admin pages, admin API or config), or "
    "create it in the data source and admit it into the model."
)


@pytest.mark.parametrize("sql,kind", _SQL_DEFINITIONS)
def test_a_parsed_definition_is_refused_with_the_one_message(sql, kind):
    tree = sqlglot.parse_one(sql, read="postgres")
    assert definition_kind(tree) == kind
    with pytest.raises(DefinitionNotAvailable) as raised:
        refuse_definition(tree)
    assert str(raised.value) == f"{kind} {_HOW}"
    assert raised.value.kind == kind


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TEMP TABLE t (id INT)",
        "CREATE TEMPORARY TABLE t (id INT)",
        "create temp table t as select 1",
    ],
)
def test_a_sessions_own_temporary_table_is_the_one_exception(sql):
    """REQ-615, REQ-1926: a session may create a temporary table of its own. Its text is left to
    the pipeline, which knows the session and reads what the statement does to the table; every
    other definition -- the same statement without TEMP among them -- stays refused."""
    from provisa.compiler import temp_tables
    from provisa.compiler.definitions import NotAvailableHere

    refuse_definition_text(f"-- scratch\n  {sql}")  # does not raise
    token = temp_tables.bind(temp_tables.TempSession())
    try:
        action = temp_tables.action_of(sql)
    finally:
        temp_tables.unbind(token)
    assert action is not None and (action.kind, action.name) == ("create", "t")
    # With no session to belong to it is refused, saying so.
    with pytest.raises(NotAvailableHere, match="needs a session"):
        temp_tables.action_of(sql)
    import re

    plain = re.sub(r"(?i)\s+temp(orary)?\b", "", sql, count=1)
    assert temp_tables.action_of(plain) is None
    with pytest.raises(DefinitionNotAvailable):
        refuse_definition(sqlglot.parse_one(plain, read="postgres"))
    with pytest.raises(DefinitionNotAvailable):
        refuse_definition_text(plain)


@pytest.mark.parametrize("sql", _SQL_DATA)
def test_a_read_or_a_data_write_is_not_a_definition(sql):
    tree = sqlglot.parse_one(sql, read="postgres")
    assert definition_kind(tree) is None
    refuse_definition(tree)  # does not raise
    refuse_definition_text(sql)  # nor from its text


@pytest.mark.parametrize("sql,kind", [d for d in _SQL_DEFINITIONS if d[1] != "ALTER SEQUENCE"])
def test_the_opening_words_of_a_sql_definition_say_the_same(sql, kind):
    """Flight tells a ticket's language from its text before anything parses it: a definition
    is refused there with the same kind the parsed tree gives."""
    with pytest.raises(DefinitionNotAvailable) as raised:
        refuse_definition_text(f"-- nightly\n  {sql}")
    assert raised.value.kind == kind


@pytest.mark.parametrize(
    "cypher,kind",
    [
        ("CREATE INDEX person_name FOR (n:Person) ON (n.name)", "CREATE INDEX"),
        ("CREATE RANGE INDEX i FOR (n:Person) ON (n.age)", "CREATE INDEX"),
        ("create constraint c for (n:Person) require n.id is unique", "CREATE CONSTRAINT"),
        ("DROP INDEX person_name", "DROP INDEX"),
        ("DROP CONSTRAINT c", "DROP CONSTRAINT"),
        ("// structure\nCREATE OR REPLACE DATABASE x", "CREATE DATABASE"),
    ],
)
def test_a_cypher_structure_statement_is_refused_before_it_is_lowered(cypher, kind):
    """An index or a constraint lowers to no SQL, so it never reaches the pipeline's guard: the
    Cypher front end raises the same refusal, on the read parser and on the write parser."""
    from provisa.cypher.parser import parse_cypher
    from provisa.cypher.write_translator import parse_cypher_write

    for parse in (parse_cypher, parse_cypher_write):
        with pytest.raises(DefinitionNotAvailable) as raised:
            parse(cypher)
        assert str(raised.value) == f"{kind} {_HOW}"


@pytest.mark.parametrize(
    "cypher",
    [
        "CREATE (n:Person {name: 'a'})",
        "CREATE(n:Person {name: 'a'})",
        "CREATE p = (a:Person)-[:KNOWS]->(b:Person)",  # a path variable, not an object kind
        "MATCH (n:Person) SET n.name = 'b'",
        "MATCH (n:Person) DELETE n",
        "MATCH (n:Index) RETURN n",
    ],
)
def test_a_cypher_data_write_is_not_taken_for_a_definition(cypher):
    """Told apart by what follows the verb: a data CREATE is followed by a pattern, ``(``, or by
    a path variable being assigned; a definition by a word naming what is defined."""
    refuse_definition_text(cypher)


def test_the_refusal_is_found_under_whatever_wrapped_it():
    try:
        try:
            raise DefinitionNotAvailable("DROP TABLE")
        except DefinitionNotAvailable as inner:
            raise RuntimeError(str(inner)) from inner
    except RuntimeError as wrapped:
        found = definition_refusal(wrapped)
    assert found is not None and found.kind == "DROP TABLE"
    assert definition_refusal(ValueError("SQL parse error")) is None
    assert definition_refusal(None) is None


def test_the_guard_sits_at_both_parse_points_of_the_one_pipeline_before_governance():
    """Raw SQL is parsed in ``prepare_front_end``; compiled statements (Flight, gRPC, Cypher,
    GraphQL, REST) arrive as their surface's tree and are taken in ``_govern_compiled`` (REQ-913).
    Each refuses right after its statement is read, before any governance or routing is built."""
    from provisa.compiler import prepared
    from provisa.pgwire import _pipeline

    front = inspect.getsource(prepared.prepare_front_end)
    # The one tree, parsed here or handed as ``parsed`` from where it arrived, meets the guard.
    assert front.index("_parse(raw_sql, parsed)") < front.index("refuse_definition(parsed_input)")
    assert front.index("refuse_definition(parsed_input)") < front.index("_shape_digest_from_tree")

    compiled = inspect.getsource(_pipeline._govern_compiled)
    assert compiled.index("_compiled_tree = statement.tree.copy()") < compiled.index(
        "refuse_definition(_compiled_tree)"
    )
    assert compiled.index("refuse_definition(_compiled_tree)") < compiled.index(
        "_reject_view_writes(_compiled_tree, state, gov_ctx)"
    )
    assert compiled.index("refuse_definition(_compiled_tree)") < compiled.index("gov_ctx = ")

    governed = inspect.getsource(_pipeline.govern_statement)
    assert "except DefinitionNotAvailable:" in governed  # not reported as a parse error


def test_a_tree_read_where_the_statement_arrived_meets_the_same_guard():
    """REQ-913: pgwire reads a statement once where it arrives (``ClientStatement``) and hands
    the pipeline that tree (``parsed=``) instead of a second parse. The handed tree is refused
    exactly as one parsed at the pipeline entry: no path past the parse skips the guard."""
    import asyncio

    from provisa.compiler.prepared import prepare_front_end
    from provisa.pgwire.client_statement import ClientStatement

    async def _never_localize(*_args):
        raise AssertionError("governance work ran before the definition guard")

    for sql, kind in _SQL_DEFINITIONS:
        statement = ClientStatement(sql)
        assert statement.as_written(sql) is not None
        arrived = statement.reading(sql)
        with pytest.raises(DefinitionNotAvailable) as raised:
            asyncio.run(
                prepare_front_end(sql, "analyst", object(), _never_localize, parsed=arrived)
            )
        assert raised.value.kind == kind


def test_the_refusal_takes_the_statement_not_the_role():
    from provisa.compiler import definitions

    source = inspect.getsource(definitions)
    assert "capabilit" not in source and "role_id" not in source


def test_airport_definition_actions_answer_the_same_refusal():
    from provisa.api.airport import server

    assert server._DEFINITION_ACTIONS["create_table"] == "CREATE TABLE"
    assert server._DEFINITION_ACTIONS["create_schema"] == "CREATE SCHEMA"
    assert server._DEFINITION_ACTIONS["drop_schema"] == "DROP SCHEMA"
    assert server._DEFINITION_ACTIONS["drop_table"] == "DROP TABLE"
    source = inspect.getsource(server)
    assert "DefinitionNotAvailable(definition)" in source
    assert "_do_create_table" not in source and "_do_create_schema" not in source


def test_the_client_ctas_module_is_gone():
    """``provisa.executor.ctas`` existed to run a client's ``CREATE TABLE … AS SELECT``. With the
    statement refused it had no caller, and it is removed rather than kept unreachable."""
    import importlib.util
    import pathlib

    import provisa

    assert importlib.util.find_spec("provisa.executor.ctas") is None
    root = pathlib.Path(provisa.__file__).parent
    assert not [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "run_ctas" in path.read_text(errors="replace")
    ]


@pytest.mark.parametrize(
    "sql", ["TRUNCATE TABLE t", "truncate sales.orders", "-- nightly\nTRUNCATE t"]
)
def test_truncate_is_a_mutation_not_a_definition(sql):
    """REQ-1942: TRUNCATE is a mutation, admitted like any (provisa.compiler.write_admission:
    the write right, no row filter on the table) -- not a definition refused here."""
    refuse_definition(sqlglot.parse_one(sql, read="postgres"))
    refuse_definition_text(sql)
