# Copyright (c) 2026 Kenneth Stott
# Canary: 6d1f0b52-93c4-4e7a-8a16-2f5be07c9d34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1660: each read of the GraphQL golden corpus that a SQLite file is asked for is answered by
the file as the engine answers it over the file. Each named demo's PostgreSQL databases are seeded
as its stack seeds them and copied into SQLite files, a file a source, whose columns SQLite declares
as DuckDB writes them."""

# Requirements: REQ-1660, REQ-2404

from __future__ import annotations

import asyncio
import collections
import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import duckdb
import sqlglot

from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.transpiler import sqlite_direct
from provisa.transpiler.bind_style import NAMED
from provisa.transpiler.transpile import lowered_statement, transpile_to_duckdb

_REPO = Path(__file__).resolve().parents[2]


def _golden() -> Any:
    spec = importlib.util.spec_from_file_location(
        "graphql_golden", _REPO / "scripts" / "graphql_golden.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["graphql_golden"] = module  # its dataclass reads its own module
    spec.loader.exec_module(module)
    return module


_DEMOS = _golden().answered_demos()


def _copied(dsn: str, file: Path, schemas: set[tuple[str, str]]) -> None:
    """The tables ``schemas`` names of the database at ``dsn``, copied into a SQLite file."""
    with duckdb.connect() as con:
        con.execute(f"ATTACH '{dsn}' AS p (TYPE POSTGRES, READ_ONLY)")
        con.execute(f"ATTACH '{file}' AS s (TYPE sqlite)")
        for schema, table in sorted(schemas):
            con.execute(f'CREATE TABLE s."{table}" AS SELECT * FROM p."{schema}"."{table}"')


def _declared(file: Path) -> sqlite_direct.Declared:
    driver = SQLAlchemyDriver("sqlite")

    async def read() -> sqlite_direct.Declared:
        await driver.connect("", 0, str(file), "", "")
        try:
            return await driver.fetch_declared()
        finally:
            await driver.close()

    return asyncio.run(read())


def _in_any_order(value: Any) -> Any:
    """A list a read states no order of is in none, on the file and on the engine."""
    if isinstance(value, dict):
        return {name: _in_any_order(held) for name, held in value.items()}
    if isinstance(value, list):
        return sorted((_in_any_order(held) for held in value), key=repr)
    return value


def _shown(rows: list[tuple]) -> Any:
    def cell(value: Any) -> Any:
        read = isinstance(value, str) and value[:1] in "[{"
        return json.loads(value) if read else value

    return _in_any_order([[cell(v) for v in row] for row in rows])


def test_each_golden_read_of_a_file_is_answered_as_the_engine_answers_it(
    embedded_postgres, tmp_path
):
    golden = _golden()
    kept: collections.Counter[str] = collections.Counter()
    files, wrong = 0, []
    for demo in _DEMOS:
        config = demo / "config.yaml"
        reads = [r for r in golden.corpus() if r.config == config]
        if not reads:
            continue
        created = golden.seed_demo(embedded_postgres, demo, f"sqd{os.getpid()}_{demo.name}")
        catalogs = {
            source.replace("-", "_"): created[db]
            for source, db in golden._pg_sources(config).items()
            if db in created
        }
        schema, ctx = golden.model(config)
        view_sql = golden._view_sql(config)
        statements = [
            (read.origin, stmt)
            for read in reads
            for stmt in golden.physical_statements(schema, ctx, read, view_sql, row_ids=False)
            if len(stmt["catalogs"]) == 1 and stmt["catalogs"][0] in catalogs
        ]
        for catalog in sorted({stmt["catalogs"][0] for _, stmt in statements}):
            of = [(o, s) for o, s in statements if s["catalogs"] == [catalog]]
            named = {
                (table.db, table.name)
                for _, stmt in of
                for table in sqlglot.parse_one(stmt["sql"], read="postgres").find_all(
                    sqlglot.exp.Table
                )
                if table.catalog
            }
            file = tmp_path / f"{demo.name}_{catalog}.sqlite"
            _copied(embedded_postgres.dsn(catalogs[catalog]), file, named)
            declared = _declared(file)
            with duckdb.connect() as engine, sqlite3.connect(file) as con:
                engine.execute(f"ATTACH '{file}' AS s (TYPE sqlite, READ_ONLY)")
                for origin, stmt in of:
                    tree = sqlglot.parse_one(stmt["sql"], read="postgres")
                    why = sqlite_direct.engine_keeps(tree, declared)
                    if why is not None:
                        kept[why] += 1
                        continue
                    files += 1
                    over = tree.copy()
                    for table in over.find_all(sqlglot.exp.Table):
                        if table.catalog:
                            table.set("catalog", None)
                            table.set("db", sqlglot.exp.to_identifier("s"))
                    engines = engine.execute(
                        transpile_to_duckdb(over.sql("postgres"), generated=True), stmt["params"]
                    ).fetchall()
                    sqlite_direct.mark_declared(tree, declared)
                    sent = lowered_statement(tree, "sqlite", generated=True)
                    rows = con.execute(*sent.bound(NAMED, stmt["params"]).args(NAMED)).fetchall()
                    if _shown(rows) != _shown(engines):
                        wrong.append(f"{origin}: {str(rows)[:300]} is not {str(engines)[:300]}")
    print(f"{files} answered by the file, {sum(kept.values())} the engine's:")
    for why, count in kept.most_common():
        print(f"  {count} for {why}")
    assert not wrong, "\n".join(wrong)
    assert files > 0
