# Copyright (c) 2026 Kenneth Stott
# Canary: 0b1e6f0e-7a5b-4f2d-9d0e-5c1f4a7b92e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: what runs a kept statement is chosen once, for every front (``kept_reads.run_of``;
docs/arch/bolt-adapter-design.md, section 3). An engine or a source is one choice there, and a
front that writes rows has each one that gives rows."""

# Requirements: REQ-2404

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot

from provisa._encoders import bind, http_graphql, pgexec
from provisa.api import kept_reads
from provisa.executor.drivers.mysql_rust import MySQLRustDriver
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.transpiler.router import Route
from provisa.transpiler.transpile import Lowered

pytestmark = [pytest.mark.unit]

_API = Path(kept_reads.__file__).parent
_FRONTS = ("http_graphql", "http_sql", "http_cypher", "http_sparql", "http_rest", "http_documents")


def _direct(driver: Any, sql: str = "SELECT 1", values: tuple[object, ...] = ()) -> Any:
    handles = SimpleNamespace(get=lambda source_id: {"s": driver}[source_id])
    tree = sqlglot.parse_one(sql, read="sqlite")
    return SimpleNamespace(
        route=Route.DIRECT,
        source_id="s",
        handles=lambda state: handles,
        direct=Lowered(tree, "sqlite"),
        exec_params=list(values),
    )


def _engine(line: Any, lender: Any) -> Any:
    def lent_pool() -> Any:
        assert line is None, "an engine whose own driver runs its reads lends no connection"
        return SimpleNamespace(lender=lender)

    engine = SimpleNamespace(kept_line=lambda: line, lent_pool=lent_pool)
    return SimpleNamespace(federation_engine=engine)


@pytest.fixture
async def pets(tmp_path):
    path = tmp_path / "pets.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE pets (id INTEGER); INSERT INTO pets VALUES (1);")
    conn.close()
    driver = SQLAlchemyDriver("sqlite")
    await driver.connect("", 0, str(path), "", "")
    yield driver
    await driver.close()


def test_a_postgresql_source_and_engine_lend_the_adapter_a_connection():
    lender = pgexec.Lender(1, 1)
    source = _direct(SimpleNamespace(lender=lender))
    engine = SimpleNamespace(route=Route.ENGINE)
    for choose in (kept_reads.run_of, kept_reads.rows_run_of):
        assert isinstance(choose(source, None), http_graphql.Run)
        assert isinstance(choose(engine, _engine(None, lender)), http_graphql.Run)


def test_a_drivers_statement_and_an_engines_own_are_run_on_their_lines():
    driver, line = MySQLRustDriver(), SimpleNamespace(pool_name="engine")
    plan, engine = _direct(driver), SimpleNamespace(route=Route.ENGINE)
    assert kept_reads.run_of(plan, None) == kept_reads.OnLine(driver, "s")
    state = _engine(line, None)
    assert kept_reads.run_of(engine, state) == kept_reads.OnLine(line, "engine")
    # Their rows are Python's, which only the GraphQL front has written there.
    for of, held in ((plan, None), (engine, state)):
        with pytest.raises(kept_reads.Pythons, match="Python driver runs"):
            kept_reads.rows_run_of(of, held)


async def test_a_sqlite_file_gives_its_rows_when_the_adapters_sqlite_takes_the_statement(pets):
    plan = _direct(pets, "SELECT id FROM pets WHERE id = $1", (1,))
    run = kept_reads.run_of(plan, None)
    assert isinstance(run, http_graphql.Run)
    with pytest.raises(kept_reads.Pythons, match="no such function"):
        kept_reads.run_of(_direct(pets, "SELECT regexp('a', 'a')"), None)
    # The encoder has no SPARQL answer of a file's cells: said as the read is kept, not as served.
    template = bind.Template(plan.direct.numbered(1).compiled, [("constant", 1)])
    with pytest.raises(ValueError, match="libpq alone"):
        http_graphql.Field.of_sparql(
            template,
            run,
            "SELECT",
            "json",
            "urn:x:",
            ["id"],
            ["id"],
            [],
            cut_at=None,
            replicas=[],
            record=None,
        )


@pytest.mark.parametrize("front", _FRONTS)
def test_each_front_asks_the_one_choice(front):
    text = (_API / f"{front}.py").read_text()
    assert re.search(r"kept_reads\.(rows_)?run_of\(plan, state\)", text)
    for own in (".lender,", ".lender\n", "opened_file(", "Run.lent(", "Run.of_file("):
        assert own not in text, f"{front} chooses by itself: {own!r}"
