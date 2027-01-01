# Copyright (c) 2026 Kenneth Stott
# Canary: 3b0f5c7e-2a61-4d0e-9c4f-6e1d8a7b52c3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-532: Provisa's catalog and a code host's read one PostgreSQL catalog core.

The core imports only the standard library and sqlglot, so a built code-host image carries it; the
code host keeps no type table or relation shape of its own; and both hosts address a catalog
statement's relations by the core's one rule.
"""

# Requirements: REQ-532
from __future__ import annotations

import ast
import sys
from pathlib import Path

import duckdb
import pytest
import sqlglot.expressions as exp

from provisa.codehost import pgcatalog
from provisa.pgcatalog_core import statements
from provisa.pgcatalog_core.pg17 import RELATIONS, TYPES
from provisa.pgcatalog_core.types import (
    ARRAYS,
    IR_TYPES,
    ir_type_oid,
    pg_type_fields,
    pg_type_row,
)

pytestmark = pytest.mark.unit

_CORE = Path(statements.__file__).parent
_NAMES = {
    "orders": {
        "columns": [
            {"name": "id", "type": "bigint"},
            {"name": "tags", "type": "list"},
        ],
        "parameters": [{"name": "_nf_n", "type": "bigint"}],
        "relation": None,
    }
}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_the_core_imports_only_the_standard_library_sqlglot_and_itself():
    for path in sorted(_CORE.glob("*.py")):
        for module in _imports(path):
            top = module.split(".")[0]
            assert (
                top in sys.stdlib_module_names
                or top == "sqlglot"
                or module.startswith("provisa.pgcatalog_core")
            ), f"{path.name} imports {module}"


def test_the_code_host_keeps_no_type_table_of_its_own():
    held = {name for name in vars(pgcatalog) if name.isupper() or name.startswith("_")}
    assert not held & {"_BASE_TYPES", "_ARRAYS", "_FORMATTED", "_IR_TYPES", "_STANDARD_NAMES"}
    assert not held & {"_TABLES", "_STANDARD"}


@pytest.fixture
def catalog():
    db = duckdb.connect()
    oids = pgcatalog.build(db, _NAMES, ("public",))
    return db, oids


def _answer(db, sql: str) -> list[tuple]:
    return db.execute(
        pgcatalog.rewrite(statements.parse(sql), ("public",)).sql("duckdb")
    ).fetchall()


def test_the_code_hosts_types_are_the_cores(catalog):
    db, oids = catalog
    # Every type but a hosted table's own rowtype (typrelid that table) is the core's: the core's
    # PostgreSQL 17 types include its catalog relations' composite rowtypes (typtype 'c').
    hosted = [oid for placed in oids.values() for oid in placed]
    listed = db.execute(
        f"SELECT * FROM pgc.pg_type WHERE typrelid NOT IN ({', '.join(map(str, hosted))}) "
        "ORDER BY oid"
    ).fetchall()
    assert listed == sorted(
        pg_type_row(pg_type_fields(oid), array=ARRAYS.get(oid, 0)) for oid in TYPES
    )
    columns = _answer(
        db,
        "SELECT attname, atttypid FROM pg_attribute WHERE attrelid = "
        "(SELECT oid FROM pg_class WHERE relname = 'orders') ORDER BY attnum",
    )
    assert columns == [
        ("id", ir_type_oid("bigint")),
        ("tags", ir_type_oid("list")),
        ("_nf_n", ir_type_oid("bigint")),
    ]
    assert set(IR_TYPES.values()) <= {TYPES[oid][1] for oid in TYPES}


def test_the_code_host_serves_every_postgresql_17_relation_with_its_columns(catalog):
    db, _ = catalog
    for (schema, name), columns in RELATIONS.items():
        kept = "pgc" if schema == "pg_catalog" else "pgis"
        described = db.execute(f'DESCRIBE {kept}."{name}"').fetchall()
        assert [row[0] for row in described] == [c for c, _, _ in columns], (schema, name)


@pytest.mark.parametrize("sql", ["SELECT version()", "SELECT pg_catalog.version()"])
def test_version_is_the_code_hosts_not_duckdbs(catalog, sql):
    # REQ-2100: a client reads the server's version from version(); sqlglot parses it as
    # CurrentVersion, which DuckDB would answer with its own.
    db, _ = catalog
    assert _answer(db, sql) == [(pgcatalog.VERSION,)]


def test_provisas_listed_types_are_the_cores():
    from provisa.pgwire.catalog_data import _PG_TYPE_ROWS

    for row in _PG_TYPE_ROWS:
        if row[0] in TYPES:
            assert row == pg_type_fields(row[0])


def _place(relation: tuple[str, str], alias: exp.TableAlias) -> exp.Expr:
    kept = exp.table_("_".join(relation), db="kept")
    kept.set("alias", alias)
    return kept


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "SELECT pg_class.oid FROM pg_class",
            "SELECT pg_class.oid FROM kept.pg_catalog_pg_class AS pg_class",
        ),
        (
            "SELECT c.table_name FROM information_schema.columns c",
            "SELECT c.table_name FROM kept.information_schema_columns AS c",
        ),
        (
            "SELECT pg_catalog.pg_class.relname FROM pg_catalog.pg_class",
            "SELECT pg_class.relname FROM kept.pg_catalog_pg_class AS pg_class",
        ),
        # A statement's own common table expression hides a bare catalog name.
        (
            "WITH pg_class AS (SELECT 1 AS oid) SELECT oid FROM pg_class",
            "WITH pg_class AS (SELECT 1 AS oid) SELECT oid FROM pg_class",
        ),
        ("SELECT * FROM orders", "SELECT * FROM orders"),
    ],
)
def test_a_statements_catalog_relations_are_addressed_by_one_rule(sql, expected):
    assert statements.address(statements.parse(sql), _place).sql(dialect="postgres") == expected


def test_a_bare_name_is_pg_catalogs_first():
    assert statements.relation_of("", "pg_class") == ("pg_catalog", "pg_class")
    assert statements.relation_of("", "columns") == ("information_schema", "columns")
    assert statements.relation_of("information_schema", "pg_class") is None
    assert statements.reads_catalog(statements.parse("SELECT * FROM pg_type"))
    assert not statements.reads_catalog(statements.parse("SELECT * FROM orders"))
