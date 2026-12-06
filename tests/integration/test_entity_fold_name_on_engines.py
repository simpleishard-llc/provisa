# Copyright (c) 2026 Kenneth Stott
# Canary: 2a249d57-51e9-4262-b242-8c2d7bfb3eac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An entity name's fold (REQ-2281, amended 2026-12-01) on Trino, ClickHouse and PostgreSQL: the
tree normalize_expr builds for ("trim", "fold_name") (REQ-913), as Provisa hands it to the engine,
run there over the names tests/unit/test_entities_normalize.py folds on DuckDB. PostgreSQL is the
control plane's engine too: provisa/entities/store.py folds an alias with the same tree, written
with ``.sql(dialect="postgres")``.

A name in another script keeps its letters, so two names that differ only before a shared Latin
suffix stay different; an accented Latin name compares equal to its plain spelling."""

# Requirements: REQ-2281

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from sqlglot import exp

from provisa.entities.normalize import NAME_RULES, normalize_expr
from provisa.transpiler.transpile import transpile

pytestmark = [pytest.mark.integration]

#: Each raw name and its fold: the cases of
#: tests/unit/test_entities_normalize.py::test_fold_name_keeps_every_scripts_letters.
_FOLDS: list[tuple[str, str | None]] = [
    ("Alphabet Inc.", "alphabet"),
    ("AT&T Inc.", "att"),
    # A name in another script keeps its letters: it is a name, never NULL.
    ("トヨタ自動車株式会社", "トヨタ自動車株式会社"),
    ("Газпром PJSC", "газпром pjsc"),
    # Its Latin legal suffix drops as an ASCII name's does, and nothing else of it does.
    ("トヨタ Inc", "トヨタ"),
    # Accented Latin letters fold to their plain letter, composed or decomposed.
    ("Société Générale SA", "societe generale"),
    ("Socie\u0301te\u0301 Ge\u0301ne\u0301rale", "societe generale"),
    ("ÖBB AG", "obb"),
    ("Ørsted A/S", "orsted as"),
    ("Straße GmbH", "strasse"),
    # CJK and fullwidth punctuation drops as ASCII punctuation does.
    ("「株式会社」トヨタ！", "株式会社トヨタ"),
    ("---", None),
]

#: Names that differ only before a shared suffix, which must fold to different names.
_DISTINCT: list[tuple[str, str]] = [
    ("トヨタ Inc", "中国银行 Inc"),
    ("Газпром PJSC", "Лукойл PJSC"),
]

#: Names that differ only in their accents, which must fold to the same name.
_SAME: list[tuple[str, str]] = [
    ("Société Générale SA", "Societe Generale SA"),
    ("ÖBB AG", "OBB AG"),
]


def _literal(value: str) -> exp.Expr:
    return exp.Cast(this=exp.Literal.string(value), to=exp.DataType.build("TEXT"))


def _fold_sql(value: str, dialect: str) -> str:
    """The statement folding ``value`` as a name, written for ``dialect``: the PostgreSQL tree as
    the control plane writes it (``.sql(dialect="postgres")``), and for another engine through
    Provisa's transpiler, as the engine seam lowers every tree (PostgreSQL's regexp_replace flag
    is no other engine's, so SQLGlot's own writer alone does not run there)."""
    tree = exp.select(normalize_expr(_literal(value), NAME_RULES))
    if dialect == "postgres":
        return tree.sql(dialect="postgres")
    return transpile(tree, dialect, generated=False)


def _check(run: Callable[[str], Any], dialect: str, raw: str, expected: str | None) -> None:
    sql = _fold_sql(raw, dialect)
    assert run(sql) == expected, sql


def _check_distinct(run: Callable[[str], Any], dialect: str) -> None:
    for a, b in _DISTINCT:
        folded_a, folded_b = run(_fold_sql(a, dialect)), run(_fold_sql(b, dialect))
        assert folded_a is not None and folded_b is not None, (a, folded_a, b, folded_b)
        assert folded_a != folded_b, (a, b, folded_a)
    for a, b in _SAME:
        assert run(_fold_sql(a, dialect)) == run(_fold_sql(b, dialect)), (a, b)


# -- Trino --------------------------------------------------------------------------------------


def _trino(trino_conn) -> Callable[[str], Any]:
    def run(sql: str) -> Any:
        cursor = trino_conn.cursor()
        cursor.execute(sql)
        return cursor.fetchall()[0][0]

    return run


@pytest.mark.requires_trino
@pytest.mark.parametrize(("raw", "expected"), _FOLDS)
def test_fold_name_on_trino(trino_conn, raw, expected):
    _check(_trino(trino_conn), "trino", raw, expected)


@pytest.mark.requires_trino
def test_fold_name_distinguishes_and_equates_on_trino(trino_conn):
    _check_distinct(_trino(trino_conn), "trino")


# -- ClickHouse ---------------------------------------------------------------------------------


def _clickhouse() -> Callable[[str], Any]:
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    return lambda sql: client.query(sql).result_rows[0][0]


@pytest.mark.requires_clickhouse
def test_fold_name_on_clickhouse():
    """One test over every name: requires_clickhouse boots the engine for each test, so every
    name's fold is reported together rather than the first wrong one."""
    run = _clickhouse()
    wrong = {}
    for raw, expected in _FOLDS:
        sql = _fold_sql(raw, "clickhouse")
        got = run(sql)
        if got != expected:
            wrong[raw] = (got, expected, sql)
    assert not wrong, {raw: got_want[:2] for raw, got_want in wrong.items()}


@pytest.mark.requires_clickhouse
def test_fold_name_distinguishes_and_equates_on_clickhouse():
    _check_distinct(_clickhouse(), "clickhouse")


# -- PostgreSQL ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def _postgres(docker_postgres, pg_dsn) -> Iterator[Callable[[str], Any]]:
    import psycopg2

    con = psycopg2.connect(pg_dsn)
    con.autocommit = True

    def run(sql: str) -> Any:
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()[0][0]

    yield run
    con.close()


@pytest.mark.parametrize(("raw", "expected"), _FOLDS)
def test_fold_name_on_postgresql(_postgres, raw, expected):
    _check(_postgres, "postgres", raw, expected)


def test_fold_name_distinguishes_and_equates_on_postgresql(_postgres):
    _check_distinct(_postgres, "postgres")
