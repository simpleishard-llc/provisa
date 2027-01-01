# Copyright (c) 2026 Kenneth Stott
# Canary: c6b5b348-191e-4198-8850-e5950fdfed0d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An error a form raises by a cast is told in its words only where it is a refusal by name. Any
other can quote its argument, and an argument that is a constant can be a row rule's, a session
value's or a view body's: it is told by its condition (REQ-2087, REQ-2167, amended 2026-12-26)."""

# Requirements: REQ-2087, REQ-2167

from __future__ import annotations

import duckdb
import psycopg
import pytest
import sqlglot

from provisa.compiler.rls import read_rule
from provisa.compiler.stage2 import GovernanceContext, governed_tree
from provisa.core.pg_error import END, MARK
from provisa.executor.errors import FederationError
from provisa.federation.duckdb_pg_functions import register
from provisa.pgwire._pipeline import resolve_settings
from provisa.security.source_errors import told
from provisa.transpiler.bind_style import BoundStatement
from tests.unit.pgwire.refused_by_name_calls import statement

_SESSION = {"k": "sess-secret", "mask": "77"}
_K = "current_setting('provisa.k')::cstring"
_MASK = "current_setting('provisa.mask')::int"
_INVALID_TEXT = ("invalid text representation (SQLSTATE 22P02)", "22P02")
_INVALID_VALUE = ("invalid parameter value (SQLSTATE 22023)", "22023")


def _governed(rule: str, dialect: str) -> BoundStatement:
    """A role's read of ``orders`` under the row rule ``rule``, its session values resolved as the
    pipeline resolves them."""
    context = GovernanceContext()
    context.role_id = "reader"
    context.table_map = {"public.orders": 1, "orders": 1}
    context.full_names = {1: ("public", "orders")}
    context.all_columns = {1: [("id", "integer"), ("ip", "text")]}
    context.pk_columns = {1: ["id"]}
    context.visible_columns = {1: frozenset({"id", "ip"})}
    context.rls_rules = {1: read_rule(rule)}
    read = sqlglot.parse_one("SELECT id FROM public.orders", read="postgres")
    tree = resolve_settings(governed_tree(read, context, _SESSION, None), _SESSION)
    return statement(tree.sql(dialect="postgres"), dialect)


def _told_on_duckdb(written: BoundStatement) -> tuple[str, str | None]:
    with duckdb.connect() as connection:
        register(connection)
        connection.execute("CREATE SCHEMA IF NOT EXISTS public")
        connection.execute("CREATE TABLE public.orders AS SELECT 1 AS id, '10.0.0.1' AS ip")
        with pytest.raises(duckdb.Error) as raised:
            connection.execute(written.text).fetchall()
    said = told(raised.value, written)
    return str(said), getattr(said, "sqlstate")


@pytest.mark.parametrize(
    ("rule", "told_as"),
    [
        ("id = int4in('rule-secret'::cstring)", _INVALID_TEXT),
        (f"id = int4in({_K})", _INVALID_TEXT),
        (f"boolin({_K})", _INVALID_TEXT),
        ("set_masklen(ip::inet, 77) IS NOT NULL", _INVALID_VALUE),
        (f"set_masklen(ip::inet, {_MASK}) IS NOT NULL", _INVALID_VALUE),
    ],
)
def test_a_cast_error_quoting_a_rules_constant_is_told_by_its_condition(rule, told_as):
    assert _told_on_duckdb(_governed(rule, "duckdb")) == told_as


@pytest.mark.parametrize(
    ("body", "told_as"),
    [
        ("SELECT id, int4in('view-secret'::cstring) AS n FROM public.orders", _INVALID_TEXT),
        ("SELECT id, set_masklen(ip::inet, 77) AS n FROM public.orders", _INVALID_VALUE),
    ],
)
def test_a_cast_error_quoting_a_view_bodys_constant_is_told_by_its_condition(body, told_as):
    written = statement(f"SELECT id FROM ({body}) AS v WHERE n IS NOT NULL", "duckdb")
    assert _told_on_duckdb(written) == told_as


def _of_a_cast(dialect: str, sqlstate: str, message: str) -> Exception:
    """The engine's own error of the cast of a marked text to an integer, as its driver words it."""
    text = f"{MARK} {sqlstate}: {message}{END}"
    if dialect == "trino":
        said = f"Cannot cast '{text}' to INT"
        return FederationError("USER_ERROR", "INVALID_CAST_ARGUMENT", said, "q1")
    said = f'invalid input syntax for type integer: "{text}"'
    info = {ord(b"C"): b"22P02", ord(b"M"): said.encode()}
    return psycopg.errors.lookup("22P02")(said, info=info, encoding="utf-8")


@pytest.mark.parametrize("dialect", ["trino", "redshift"])
@pytest.mark.parametrize("length", ["77", _MASK])
def test_a_mask_length_of_a_rule_is_kept_unsaid_on_engines_that_raise_by_a_cast(dialect, length):
    written = _governed(f"set_masklen(ip::inet, {length}) IS NOT NULL", dialect)
    said = told(_of_a_cast(dialect, "22023", "invalid mask length: 77"), written)
    assert (str(said), getattr(said, "sqlstate")) == _INVALID_VALUE


def test_a_refusal_by_name_a_rule_meets_is_told_in_its_words():
    written = _governed(f"uuid_in({_K}) IS NOT NULL", "duckdb")
    assert _told_on_duckdb(written) == ("uuid_in does not read this value", "0A000")


def test_an_unsupported_feature_error_that_is_no_refusal_by_name_is_told_by_its_condition():
    text = f"{MARK} 0A000: no form for rule-secret{END}"
    sql = f"SELECT CAST('{text}' AS INT) AS v FROM orders"
    tree = sqlglot.parse_one(sql, read="trino")
    written = BoundStatement(sql, (), None, lowered=tree, of_a_role=True)
    said = told(_of_a_cast("trino", "0A000", "no form for rule-secret"), written)
    assert (str(said), getattr(said, "sqlstate")) == (
        "feature not supported (SQLSTATE 0A000)",
        "0A000",
    )
