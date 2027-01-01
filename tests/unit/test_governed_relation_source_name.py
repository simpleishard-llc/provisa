# Copyright (c) 2026 Kenneth Stott
# Canary: d0362ce7-ae57-41a2-a095-5d95216915c9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governed relation reads its table's registered columns whatever the statement calls the table
(REQ-039): the table stands in the relation under governance's own name (``SOURCE_NAME``), never
under the statement's, so no engine takes the name for a column of the table. Each statement goes
through the pipeline's governance and lowering and is run on ClickHouse (chdb) and DuckDB; for an
engine not at hand the statement written for it is read back."""

# Requirements: REQ-039, REQ-040, REQ-1494, REQ-1620, REQ-1942

from __future__ import annotations

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp
from chdb.session import Session

import provisa.api.app as app_mod
from provisa.compiler.governed_relation import SOURCE_NAME, relations
from provisa.compiler.rls import MemberReads, RLSContext, as_rule
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.stage2 import GovernanceContext
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile
from tests.sql_text import apply_governance
from tests.unit.test_governed_sql_engine_internals import _state

# ``part`` (a struct) is registered by nobody; ``held`` (a struct) is registered for another role.
_REGISTERED = {
    "trips": [("id", "integer"), ("fare", "integer"), ("held", "json")],
    "zones": [("id", "integer"), ("name", "varchar")],
}


def _served(rule: str | None, mask: MaskingRule | None):
    state = _state(["*"])
    state.contexts["analyst"].tables = {
        name: TableMeta(
            table_id=i,
            field_name=name,
            type_name=name.title(),
            source_id="pg",
            catalog_name="pg",
            schema_name="s",
            table_name=name,
            domain_id="s",
        )
        for i, name in enumerate(_REGISTERED, 1)
    }
    state.contexts["analyst"].registered_columns = {
        ("s", name): frozenset(column for column, _ in columns)
        for name, columns in _REGISTERED.items()
    }
    state.tables = [
        {
            "id": i,
            "source_id": "pg",
            "schema_name": "s",
            "table_name": name,
            "domain_id": "s",
            "columns": [
                {
                    "column_name": column,
                    "data_type": data_type,
                    "embedding": False,
                    "native_type": None,
                    "visible_to": ["owner" if column == "held" else "analyst"],
                }
                for column, data_type in columns
            ],
        }
        for i, (name, columns) in enumerate(_REGISTERED.items(), 1)
    ]
    state.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
    if rule is not None:
        state.rls_contexts["analyst"] = RLSContext(rules={1: as_rule(rule)})
    if mask is not None:
        state.masking_rules = {(1, "analyst"): {"fare": (mask, "integer")}}
    return state


async def _physical(monkeypatch, sql: str, rule: str | None = None, mask=None) -> exp.Expr:
    monkeypatch.setattr(app_mod, "state", _served(rule, mask), raising=False)
    governed = await _pipeline.govern_statement(sql, "analyst")
    return lowered_to_physical(governed.tree.copy(), governed.ctx)


_CLICKHOUSE = [
    "CREATE DATABASE s ENGINE = Memory",
    "CREATE TABLE s.trips(id Int32, fare Int32, part Tuple(id Int32, fare Int32),"
    " held Tuple(id Int32, fare Int32), trips Tuple(id Int32, fare Int32)) ENGINE = Memory",
    "INSERT INTO s.trips VALUES (1, 10, (901, 911), (801, 811), (701, 711)),"
    " (2, 20, (902, 912), (802, 812), (702, 712))",
    "CREATE TABLE s.zones(id Int32, name String, part Tuple(id Int32)) ENGINE = Memory",
    "INSERT INTO s.zones VALUES (1, 'a', (601)), (2, 'b', (602))",
]
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare INT, part STRUCT(id INT, fare INT),
                     held STRUCT(id INT, fare INT), trips STRUCT(id INT, fare INT));
INSERT INTO s.trips VALUES (1, 10, {'id': 901, 'fare': 911}, {'id': 801, 'fare': 811}, {'id': 701, 'fare': 711}),
                           (2, 20, {'id': 902, 'fare': 912}, {'id': 802, 'fare': 812}, {'id': 702, 'fare': 712});
CREATE TABLE s.zones(id INT, name VARCHAR, part STRUCT(id INT));
INSERT INTO s.zones VALUES (1, 'a', {'id': 601}), (2, 'b', {'id': 602});
"""

_STATEMENTS = [
    ("SELECT part.id FROM s.trips part ORDER BY part.id", [(1,), (2,)]),
    ("SELECT held.id FROM s.trips held ORDER BY held.id", [(1,), (2,)]),
    ("SELECT trips.id FROM s.trips ORDER BY trips.id", [(1,), (2,)]),
    ("SELECT part.id, part.fare FROM s.trips AS part ORDER BY 1", [(1, 10), (2, 20)]),
    ("SELECT * FROM s.trips part ORDER BY 1", [(1, 10), (2, 20)]),
    ("SELECT id FROM s.trips part WHERE part.fare > 900", []),
    ("SELECT sum(part.fare) AS n FROM s.trips part", [(30,)]),
    (
        "SELECT part.id, z.name FROM s.zones z JOIN s.trips part ON part.id = z.id ORDER BY 1",
        [(1, "a"), (2, "b")],
    ),
    (
        "WITH w AS (SELECT part.id FROM s.trips part) SELECT w.id FROM w ORDER BY w.id",
        [(1,), (2,)],
    ),
    (
        "SELECT z.id FROM s.zones z WHERE z.id IN (SELECT part.id FROM s.trips part) ORDER BY z.id",
        [(1,), (2,)],
    ),
]

# On a column that is not text a constant mask reads as NULL (REQ-2131).
_MASK = MaskingRule(mask_type=MaskType.constant, value=0)


@pytest.fixture
def clickhouse():
    """chdb's engine is one per process: its database is dropped when the test ends."""
    with Session() as engine:
        for statement in _CLICKHOUSE:
            engine.query(statement)
        try:
            yield engine
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


def _on_clickhouse(engine: Session, physical: exp.Expr) -> list[str]:
    text = transpile.transpile(physical, "clickhouse", generated=False)
    return engine.query(text, "TabSeparated").bytes().decode().splitlines()


def _tabbed(rows: list[tuple]) -> list[str]:
    return ["\t".join(str(v) for v in row) for row in rows]


@pytest.mark.asyncio
async def test_clickhouse_reads_the_registered_columns(monkeypatch, clickhouse):
    read = {
        sql: _on_clickhouse(clickhouse, await _physical(monkeypatch, sql)) for sql, _ in _STATEMENTS
    }
    assert read == {sql: _tabbed(rows) for sql, rows in _STATEMENTS}


@pytest.mark.asyncio
async def test_clickhouse_applies_the_row_rule_and_the_mask_to_the_registered_columns(
    monkeypatch, clickhouse
):
    sql = "SELECT part.id, part.fare FROM s.trips part ORDER BY part.id"
    ruled = await _physical(monkeypatch, sql, rule="id = 2")
    assert _on_clickhouse(clickhouse, ruled) == ["2\t20"]
    masked = await _physical(monkeypatch, sql, mask=_MASK)
    assert _on_clickhouse(clickhouse, masked) == ["1\t\\N", "2\t\\N"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sql", "rows"), _STATEMENTS)
async def test_duckdb_reads_the_registered_columns(monkeypatch, sql, rows):
    physical = await _physical(monkeypatch, sql)
    text = transpile.written(transpile.duckdb_lowered(physical, generated=False), "duckdb")
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert con.execute(text).fetchall() == rows


@pytest.mark.parametrize(
    "rule",
    [
        "trips.fare > 10",
        "s.trips.fare > 10",
        "EXISTS (SELECT 1 FROM s.zones WHERE zones.id = trips.id AND zones.name = 'b')",
        "fare > (SELECT min(trips.fare) FROM s.trips)",
    ],
)
async def test_a_row_rule_that_names_its_table_is_read_over_the_row_whatever_the_alias(
    monkeypatch, rule
):
    """A rule may qualify a column by its table's name (REQ-1676); a subquery's own read of a
    relation by that name keeps it."""
    for sql in (
        "SELECT part.id FROM s.trips part",
        "SELECT held.id FROM s.trips held",
        "SELECT id FROM s.trips",
    ):
        physical = await _physical(monkeypatch, sql, rule)
        with duckdb.connect() as con:
            con.execute(_DUCKDB)
            assert con.execute(_written(physical, "duckdb")).fetchall() == [(2,)], sql


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ['"Part"', '"order"', "part"])
async def test_the_relations_alias_and_the_names_bound_to_it_are_written_alike(monkeypatch, alias):
    """Quoted, both: an engine folds an unquoted name its own way, and may reserve it."""
    physical = await _physical(monkeypatch, f"SELECT {alias}.id FROM s.trips {alias}")
    (relation,) = relations(physical)
    assert relation.relation.args["alias"].this.quoted
    assert all(c.args["table"].quoted for c in physical.find_all(exp.Column) if c.table)


def _names_inside(tree: exp.Expr) -> set[str]:
    """Every name a relation is read by inside ``tree``, and every qualifier of a column."""
    return {a.this.name for a in tree.find_all(exp.TableAlias)} | {
        c.table for c in tree.find_all(exp.Column) if c.table
    }


def _written(physical: exp.Expr, dialect: str) -> str:
    if dialect == "trino":
        return transpile.written(transpile.trino_lowered(physical, generated=False), "trino")
    if dialect == "duckdb":
        return transpile.written(transpile.duckdb_lowered(physical, generated=False), "duckdb")
    return transpile.transpile(physical, dialect, generated=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dialect",
    ["bigquery", "trino", "duckdb", "spark", "databricks", "clickhouse", "snowflake", "postgres"],
)
async def test_the_statement_written_for_an_engine_names_the_table_by_governances_name(
    monkeypatch, dialect
):
    physical = await _physical(
        monkeypatch,
        "SELECT part.id, part.fare FROM s.trips part WHERE part.id = 1",
        rule="fare > 5",
    )
    tree = sqlglot.parse_one(_written(physical, dialect), read=dialect)
    tables = [t for t in tree.find_all(exp.Table) if t.name == "trips"]
    assert tables
    for table in tables:
        assert table.alias == SOURCE_NAME
        assert _names_inside(table.find_ancestor(exp.Select)) == {SOURCE_NAME}


def _chain(*levels: str) -> GovernanceContext:
    """Table ``trips`` read through each of ``levels``: a change log, members reading ``fare``
    differently."""
    gov = GovernanceContext()
    gov.table_map = {"s.trips": 1}
    gov.all_columns = {1: [("id", "integer"), ("fare", "integer"), ("b", "json"), ("l", "json")]}
    gov.visible_columns = {1: frozenset({"id", "fare"})}
    gov.rls_rules = {1: "id < 9"}
    if "kept" in levels:
        gov.kept = {1: (("s", "trips_log"), ["id"])}
    if "members" in levels:
        gov.member_reads = {
            1: MemberReads(
                flags=("id = 1", "id < 9"),  # pyright: ignore[reportArgumentType]
                columns={
                    "id": ((0, None, "integer"),) * 2,
                    "fare": ((0, None, "integer"), (1, _MASK, "integer")),
                    "b": ((0, None, "json"),) * 2,
                    "l": ((0, None, "json"),) * 2,
                },
            )
        }
    return gov


@pytest.mark.parametrize("levels", [(), ("kept",), ("members",), ("kept", "members")])
def test_no_level_under_a_governed_relation_reads_by_a_column_or_the_statements_name(levels):
    """``b`` and ``l`` are columns of the table as well."""
    tree = sqlglot.parse_one(
        apply_governance("SELECT part.id, part.fare FROM s.trips part", _chain(*levels)),
        read="postgres",
    )
    relation = tree.args["from_"].this
    assert relation.alias == "part"
    assert not _names_inside(relation.this) & {"part", "id", "fare", "b", "l"}


def test_a_chain_reads_the_registered_columns_on_duckdb():
    text = apply_governance(
        "SELECT part.id, part.fare FROM s.trips part ORDER BY part.id", _chain("kept", "members")
    )
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA s")
        con.execute(
            "CREATE TABLE s.trips AS SELECT i AS id, i * 10 AS fare, {'id': 900 + i} AS b, "
            "{'id': 800 + i, 'fare': 1} AS l, {'id': 700 + i} AS part FROM range(1, 5) r(i)"
        )
        con.execute(
            "CREATE TABLE s.trips_log AS SELECT 1::BIGINT AS __seq, 'upsert' AS __op, 2 AS id, "
            "99 AS fare, {'id': 902} AS b, {'id': 802, 'fare': 1} AS l"
        )
        con.execute("INSERT INTO s.trips_log VALUES (2, 'delete', 3, NULL, NULL, NULL)")
        rows = con.execute(sqlglot.transpile(text, read="postgres", write="duckdb")[0]).fetchall()
    assert rows == [(1, 10), (2, None), (4, None)]


def test_a_relation_is_read_through_under_the_statements_name():
    """The passes after governance read it as its table under the name the statement reads it by."""
    tree = sqlglot.parse_one(
        apply_governance("SELECT part.id FROM s.trips part", _chain("members")), read="postgres"
    )
    (relation,) = relations(tree)
    assert relation.alias == "part" and relation.table.alias == SOURCE_NAME
    assert [p.sql(dialect="postgres") for p in relation.predicates] == [f'"{SOURCE_NAME}"."id" < 9']
    assert relation.column("id") == "id" and relation.column("fare") is None
