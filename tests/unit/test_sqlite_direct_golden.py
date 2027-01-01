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
as DuckDB writes them; a demo's own SQLite files are read as they are."""

# Requirements: REQ-1660, REQ-2404

from __future__ import annotations

import asyncio
import collections
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import sqlglot
import yaml
from graphql import parse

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


def _said(tree: sqlglot.exp.Expr, rows: list[tuple], unordered: Any) -> tuple[list, list]:
    """The rows as objects in one order, their lists in the order the read asks for; and, in the
    order they came, what the read orders them by (rows alike in it are in no order)."""
    golden = sys.modules["graphql_golden"]
    outputs = tree.selects
    order = tree.args.get("order")
    by = [
        n
        for key in (order.expressions if order else ())
        for n, output in enumerate(outputs)
        if key.this in (output, output.unalias()) or key.this.name == output.alias
    ]

    def cell(value: Any) -> Any:
        return json.loads(value) if isinstance(value, str) and value[:1] in "[{" else value

    names = [output.alias_or_name or f"output {n}" for n, output in enumerate(outputs)]
    said = [
        golden._in_read_order({c: cell(v) for c, v in zip(names, row, strict=True)}, unordered)
        for row in rows
    ]
    return sorted(said, key=golden._canonical), [[row[n] for n in by] for row in rows]


def _databases(golden: Any, pg: Any, config: Path) -> dict[str, Callable[[Path, set], None]]:
    """How each catalog of ``config`` is put into a SQLite file: a SQLite source's own file as it
    is, a seeded PostgreSQL database's tables copied."""
    made: dict[str, Callable[[Path, set], None]] = {}
    sources = yaml.safe_load(config.read_text()).get("sources", [])
    for source in sources:
        if source["type"] == "sqlite":
            own = _REPO / "demo" / "files" / Path(source["path"]).name
            made[source["id"].replace("-", "_")] = lambda file, _named, own=own: shutil.copy(
                own, file
            )
    if config.parent in _DEMOS:
        created = golden.seed_demo(pg, config.parent, f"sqd{os.getpid()}_{config.parent.name}")
        for source_id, db in golden._pg_sources(config).items():
            if db in created:
                dsn = pg.dsn(created[db])
                made[source_id.replace("-", "_")] = lambda file, named, dsn=dsn: _copied(
                    dsn, file, named
                )
    return made


def test_each_golden_read_of_a_file_is_answered_as_the_engine_answers_it(
    embedded_postgres, tmp_path
):
    golden = _golden()
    kept: collections.Counter[str] = collections.Counter()
    by_file: collections.Counter[str] = collections.Counter()
    wrong = []
    corpus = golden.corpus()
    for config in sorted({r.config for r in corpus}):
        made = _databases(golden, embedded_postgres, config)
        if not made:
            continue
        schema, ctx = golden.model(config)
        view_sql = golden._view_sql(config)
        statements: dict[str, list[tuple[Any, dict]]] = {}
        for read in [r for r in corpus if r.config == config]:
            for stmt in golden.physical_statements(schema, ctx, read, view_sql, row_ids=False):
                if len(stmt["catalogs"]) == 1 and stmt["catalogs"][0] in made:
                    statements.setdefault(stmt["catalogs"][0], []).append((read, stmt))
        for catalog, of in sorted(statements.items()):
            trees = [sqlglot.parse_one(stmt["sql"], read="postgres") for _, stmt in of]
            named = {
                (table.db, table.name)
                for tree in trees
                for table in tree.find_all(sqlglot.exp.Table)
                if table.catalog
            }
            file = tmp_path / f"{config.parent.name}_{catalog}.sqlite"
            made[catalog](file, named)
            declared = _declared(file)
            with duckdb.connect() as engine, sqlite3.connect(file) as con:
                engine.execute(f"ATTACH '{file}' AS s (TYPE sqlite, READ_ONLY)")
                for (read, stmt), tree in zip(of, trees, strict=True):
                    why = sqlite_direct.engine_keeps(tree, declared)
                    if why is not None:
                        kept[why] += 1
                        continue
                    by_file[f"{config.parent.name}: {catalog}"] += 1
                    over = tree.copy()
                    for table in over.find_all(sqlglot.exp.Table):
                        if table.catalog:
                            table.set("catalog", None)
                            table.set("db", sqlglot.exp.to_identifier("s"))
                    unordered = golden._unordered_levels(parse(read.text), stmt["root_field"])
                    asked = engine.execute(
                        transpile_to_duckdb(over.sql("postgres"), generated=True), stmt["params"]
                    )
                    engines = _said(over, asked.fetchall(), unordered)
                    sqlite_direct.mark_declared(tree, declared)
                    sent = lowered_statement(tree, "sqlite", generated=True)
                    cur = con.execute(*sent.bound(NAMED, stmt["params"]).args(NAMED))
                    files = _said(over, cur.fetchall(), unordered)
                    if files != engines:
                        wrong.append(f"{read.origin}: {files!s:.300} is not {engines!s:.300}")
    print(f"{by_file.total()} answered by the file, {kept.total()} the engine's:")
    for said in (by_file, kept):
        for why, count in said.most_common():
            print(f"  {count} {why}")
    assert not wrong, "\n".join(wrong)
    assert by_file
