# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e7d14-92c6-4a3f-8f1b-c47d60a9e283
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governed relation keeps each column its statement reads (REQ-039): one read by a field of it
(``meta.k``, ``e.meta.k``, ``meta.*``) or by ``COLUMNS(..)`` as much as one read by its name, and no
other. Each whole statement goes through the pipeline for a role that is not served ``ssn``, and is
run on DuckDB, on DuckDB with its ClickHouse tables read over HTTP, and on ClickHouse (chdb)."""

# Requirements: REQ-039, REQ-899

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp
from chdb.session import Session

import provisa.api.app as app_mod
from provisa.compiler.governed_relation import (
    StatementReads,
    names_read_of,
    read_outputs,
    relations,
)
from provisa.compiler.rls import MemberReads, RLSContext, as_rule
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.stage2 import GovernanceContext
from provisa.federation.clickhouse_http_scan import ClickHouseRelation
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile
from tests.sql_text import apply_governance, clickhouse_rewrite
from tests.unit.test_cte_shadows_table import _col, _meta, _routed, _table
from tests.unit.test_governed_sql_engine_internals import _state

_EV, _ZONES, _SAID = 1, 2, 3
_MASK = MaskingRule(mask_type=MaskType.constant, value="***")
_VIEW = "SELECT q.k AS a FROM (SELECT meta.* FROM s.ev) q"


def _served(rule: str | None, meta_for: str = "analyst"):
    """``ev`` with ``ssn`` hidden and ``meta`` a struct of ``k`` and ``n``; ``zones``; and ``said``,
    a view that reads the fields of ``meta``."""
    state = _state(["*"])
    state.contexts["analyst"].tables = {
        name: _meta(tid, name, name)
        for tid, name in ((_EV, "ev"), (_ZONES, "zones"), (_SAID, "said"))
    }
    state.tables = [
        _table(
            _EV,
            "ev",
            [
                _col("id"),
                _col("note", "varchar"),
                # As a composite is registered (ir_types.composite_typing): JSON has no fields.
                _col("meta", "json", meta_for)
                | {"native_type": "ev_meta", "native_platform": "postgresql"},
                _col("ssn", "varchar", "owner"),
            ],
        ),
        _table(_ZONES, "zones", [_col("id"), _col("kind", "varchar")]),
        _table(_SAID, "said", [_col("a", "varchar")]),
    ]
    state.view_sql_map = {"s.said": _VIEW}
    state.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
    state.role_build_inputs = {"withdrawn_tables": []}
    if rule is not None:
        state.rls_contexts = {"analyst": RLSContext(rules={_EV: as_rule(rule)})}
    return state


def _tables(con: duckdb.DuckDBPyConnection, schema: str) -> None:
    con.execute(f"CREATE SCHEMA {schema}")
    con.execute(
        f"CREATE TABLE {schema}.ev(id INT, note VARCHAR, meta STRUCT(k VARCHAR, n INT), ssn VARCHAR)"
    )
    con.execute(
        f"INSERT INTO {schema}.ev VALUES (1, 'x', {{'k': 'a', 'n': 7}}, 'S1'), "
        "(2, 'y', {'k': 'b', 'n': 8}, 'S2')"
    )
    con.execute(f"CREATE TABLE {schema}.zones(id INT, kind VARCHAR)")
    con.execute(f"INSERT INTO {schema}.zones VALUES (1, 'a'), (2, 'b')")


_CLICKHOUSE = [
    "CREATE DATABASE s ENGINE = Memory",
    "CREATE TABLE s.ev(id Int32, note String, meta Tuple(k String, n Int32), ssn String)"
    " ENGINE = Memory",
    "INSERT INTO s.ev VALUES (1, 'x', ('a', 7), 'S1'), (2, 'y', ('b', 8), 'S2')",
    "CREATE TABLE s.zones(id Int32, kind String) ENGINE = Memory",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b')",
]
_OVER_HTTP = {
    ("pg", "s", name): ClickHouseRelation("http://ch.example:8123", "s", name, columns, ())
    for name, columns in {
        "ev": (
            ("id", "Int32"),
            ("note", "String"),
            ("meta", "Tuple(k String, n Int32)"),
            ("ssn", "String"),
        ),
        "zones": (("id", "Int32"), ("kind", "String")),
    }.items()
}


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


async def _for_duckdb(sql: str) -> str:
    routed = await _routed(sql)
    return transpile.written(transpile.duckdb_lowered(routed, generated=False), "duckdb")


def _on_duckdb(text: str) -> list[tuple]:
    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS pg")
        _tables(con, "pg.s")
        _tables(con, "s")
        return sorted(con.execute(text).fetchall())


def _over_http(text: str) -> str:
    """``text`` with each ClickHouse read answered by the query its URL carries."""
    rewritten = clickhouse_rewrite(text, None, _OVER_HTTP, deadline_s=None)
    assert rewritten is not None

    def read(url: re.Match[str]) -> str:
        query = parse_qs(urlparse(url[1]).query)["query"][0]
        return f"({query.removesuffix(' FORMAT Parquet')})"

    return re.sub(r"read_parquet\('([^']+)'\)", read, rewritten, flags=re.I)


#: ClickHouse names the columns of ``meta.*`` its own way, so a query around one cannot name them
#: there as PostgreSQL does: these are run on DuckDB alone.
_NAMED_AROUND = [
    ("SELECT q.k FROM (SELECT meta.* FROM s.ev) q", [("a",), ("b",)]),
    ("WITH q AS (SELECT meta.* FROM s.ev e) SELECT q.n FROM q", [(7,), (8,)]),
    ("SELECT v.a FROM s.said v", [("a",), ("b",)]),
]
_STATEMENTS = [
    ("SELECT meta.* FROM s.ev e", [("a", 7), ("b", 8)]),
    ("SELECT meta.*, e.id FROM s.ev e JOIN s.zones z ON z.id = e.id", [("a", 7, 1), ("b", 8, 2)]),
    ("SELECT e.meta.k FROM s.ev e", [("a",), ("b",)]),
    ("SELECT meta.k FROM s.ev e", [("a",), ("b",)]),
    ("SELECT e.id FROM s.ev e WHERE e.meta.k = 'b'", [(2,)]),
    ("SELECT z.id FROM s.zones z JOIN s.ev e ON e.meta.k = z.kind", [(1,), (2,)]),
    (
        "SELECT z.id FROM s.zones z WHERE EXISTS "
        "(SELECT 1 FROM s.ev e WHERE e.meta.k = z.kind AND meta.n = 8)",
        [(2,)],
    ),
    ("SELECT * FROM s.zones", [(1, "a"), (2, "b")]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sql", "rows"), _STATEMENTS + _NAMED_AROUND)
async def test_duckdb_answers_a_field_of_a_column(monkeypatch, sql, rows):
    monkeypatch.setattr(app_mod, "state", _served(None), raising=False)
    text = await _for_duckdb(sql)
    assert _on_duckdb(text) == rows
    assert _on_duckdb(_over_http(text)) == rows


@pytest.mark.asyncio
async def test_clickhouse_answers_a_field_of_a_column(monkeypatch, clickhouse):
    monkeypatch.setattr(app_mod, "state", _served(None), raising=False)
    answered = {}
    for sql, _ in _STATEMENTS:
        governed = await _pipeline.govern_statement(sql, "analyst")
        text = transpile.transpile(
            lowered_to_physical(governed.tree.copy(), governed.ctx), "clickhouse", generated=False
        )
        answer = clickhouse.query(text, "TabSeparated").bytes().decode()
        answered[sql] = sorted(answer.splitlines())
    assert answered == {
        sql: ["\t".join(map(str, row)) for row in rows] for sql, rows in _STATEMENTS
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", ["ssn = 'S1'", "(meta).k = 'a'"])
async def test_a_row_rule_still_picks_the_rows(monkeypatch, rule):
    monkeypatch.setattr(app_mod, "state", _served(rule), raising=False)
    text = await _for_duckdb("SELECT meta.* FROM s.ev e")
    assert _on_duckdb(text) == [("a", 7)]
    assert _on_duckdb(_over_http(text)) == [("a", 7)]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["meta.*", "meta.k", "e.meta.k", "(e.meta).k"])
async def test_the_fields_of_a_hidden_column_are_refused(monkeypatch, read):
    monkeypatch.setattr(app_mod, "state", _served(None, meta_for="owner"), raising=False)
    with pytest.raises(PermissionError, match="V003"):
        await _pipeline.govern_statement(f"SELECT {read} FROM s.ev e", "analyst")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        "SELECT e.meta.k AS a FROM s.ev e",
        "SELECT q.k AS a FROM (SELECT meta.* FROM s.ev) q",
        "SELECT q.k AS a FROM (SELECT e.meta.* FROM s.ev e) q",
        "WITH q AS (SELECT meta.* FROM s.ev) SELECT q.k AS a FROM q",
        "SELECT q.n::varchar AS a FROM (SELECT id, meta.* FROM s.ev) q",
    ],
)
async def test_a_view_of_a_field_of_a_column_its_reader_is_not_served_is_refused(monkeypatch, body):
    state = _served(None, meta_for="owner")
    state.view_sql_map = {"s.said": body}
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    with pytest.raises(PermissionError, match="V003"):
        await _pipeline.govern_statement("SELECT v.a FROM s.said v", "analyst")


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["meta.*", "meta.k", "e.meta.k"])
async def test_the_fields_of_a_masked_column_are_read_from_its_mask(monkeypatch, read):
    state = _served(None)
    masked = MaskingRule(mask_type=MaskType.constant, value=None)
    state.masking_rules = {(_EV, "analyst"): {"meta": (masked, "json")}}
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    governed = await _pipeline.govern_statement(f"SELECT {read} FROM s.ev e", "analyst")
    (relation,) = relations(governed.tree)
    assert list(relation.columns) == ["meta"]
    assert relation.columns["meta"].find(exp.Column) is None


# -- an alias that is a struct column's name ----------------------------------------------------------

#: Struct columns of ``ev`` with a field ``id``, as the tables have a column ``id``.
_STRUCTS = ("meta", "sec", "e", "z")
_FIELDS_OF = {"meta": 70, "sec": 1110, "e": 80, "z": 90}


def _named_alike(served: set[str], view: str | None, rule: str | None):
    state = _served(rule)
    state.tables[0] = _table(
        _EV,
        "ev",
        [
            _col("id"),
            _col("note", "varchar"),
            *(_col(c, "json", "analyst" if c in served else "owner") for c in _STRUCTS),
        ],
    )
    state.tables[2] = _table(_SAID, "said", [_col("id"), _col("kind", "varchar")])
    state.view_sql_map = {} if view is None else {"s.said": view}
    return state


@pytest.fixture
def structs_with_an_id():
    kinds = ", ".join(f"{c} Tuple(k String, id Int32)" for c in _STRUCTS)
    rows = ", ".join(
        f"({i}, 'x{i}', " + ", ".join(f"('{c}{i}', {_FIELDS_OF[c] + i})" for c in _STRUCTS) + ")"
        for i in (1, 2, 3)
    )
    with Session() as engine:
        for statement in (
            "CREATE DATABASE s ENGINE = Memory",
            f"CREATE TABLE s.ev(id Int32, note String, {kinds}) ENGINE = Memory",
            f"INSERT INTO s.ev VALUES {rows}",
            "CREATE TABLE s.zones(id Int32, kind String) ENGINE = Memory",
            "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b'), (3, 'c')",
        ):
            engine.query(statement)
        try:
            yield engine
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


_EVERY_ID = ["1", "2", "3"]
_NOT_SERVED: set[str] = set()
_ZONES_ROWS = ["1\ta", "2\tb", "3\tc"]
_SEMI = "SELECT {1}.* FROM s.ev e {0} JOIN s.zones {1} ON {1}.id = e.id"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "served", "view", "rule", "rows"),
    [
        (
            "SELECT * FROM s.said v",
            _NOT_SERVED,
            "SELECT sec.* FROM s.zones sec JOIN s.ev e ON e.id = sec.id",
            None,
            ["1\ta", "2\tb", "3\tc"],
        ),
        (
            "SELECT * FROM s.said v",
            _NOT_SERVED,
            "SELECT sec.id FROM s.ev e JOIN s.zones sec USING (id)",
            None,
            _EVERY_ID,
        ),
        ("SELECT v.id FROM s.said v", _NOT_SERVED, "SELECT e.id FROM s.ev e", None, _EVERY_ID),
        ("SELECT max(meta.id) FROM s.ev meta", {"meta"}, None, "note = 'x1'", ["1"]),
        ("SELECT e.id FROM s.ev e WHERE e.id < 3", {"e"}, None, None, ["1", "2"]),
        (
            "SELECT z.id FROM s.zones z JOIN s.ev e ON z.id = e.id",
            {"e", "z"},
            None,
            None,
            _EVERY_ID,
        ),
        # A field of that name read in another statement keeps it for no relation of this one.
        (
            "SELECT 'm', meta.id FROM s.ev meta UNION ALL SELECT meta.* FROM s.ev e",
            {"meta"},
            None,
            None,
            ["m\t1", "m\t2", "m\t3", "meta1\t71", "meta2\t72", "meta3\t73"],
        ),
        # The star of a relation a SEMI or ANTI join joins, beside a column of that name.
        (_SEMI.format("LEFT SEMI", "z"), {"z"}, None, None, _ZONES_ROWS),
        (_SEMI.format("LEFT SEMI", "meta"), {"meta"}, None, None, _ZONES_ROWS),
        (_SEMI.format("LEFT ANTI", "meta"), {"meta"}, None, None, []),
        ("SELECT * FROM s.said v", {"z"}, _SEMI.format("LEFT SEMI", "z"), None, _ZONES_ROWS),
        (
            "SELECT * FROM s.said v",
            {"meta"},
            _SEMI.format("LEFT SEMI", "meta"),
            None,
            _ZONES_ROWS,
        ),
        ("SELECT * FROM s.said v", {"meta"}, _SEMI.format("LEFT ANTI", "meta"), None, []),
    ],
)
async def test_clickhouse_reads_the_relation_an_alias_names(
    monkeypatch, structs_with_an_id, sql, served, view, rule, rows
):
    monkeypatch.setattr(app_mod, "state", _named_alike(served, view, rule), raising=False)
    governed = await _pipeline.govern_statement(sql, "analyst")
    text = transpile.transpile(
        lowered_to_physical(governed.tree.copy(), governed.ctx), "clickhouse", generated=False
    )
    answer = structs_with_an_id.query(text, "TabSeparated").bytes().decode()
    assert sorted(answer.splitlines()) == rows


#: ``s`` before ``e.*`` is the schema of ``e``'s table, though a relation goes by the name too.
_SCHEMA_NAMED = "SELECT s.e.* FROM s.ev e JOIN s.zones s ON s.id = e.id"


def _schema_named(rule: str | None = None):
    state = _served(rule)
    state.view_sql_map = {"s.said": _SCHEMA_NAMED}
    state.tables[2] = _table(
        _SAID, "said", [_col("id"), _col("note", "varchar"), _col("meta", "json")]
    )
    return state


@pytest.mark.asyncio
async def test_duckdb_answers_the_star_of_a_relation_named_with_its_schema(monkeypatch):
    monkeypatch.setattr(app_mod, "state", _schema_named(), raising=False)
    text = await _for_duckdb("SELECT * FROM s.said v")
    rows = [(1, "x", {"k": "a", "n": 7}), (2, "y", {"k": "b", "n": 8})]
    assert _on_duckdb(text) == rows
    assert _on_duckdb(_over_http(text)) == rows


@pytest.mark.asyncio
async def test_postgres_answers_the_star_of_a_relation_named_with_its_schema(monkeypatch):
    monkeypatch.setattr(app_mod, "state", _schema_named(), raising=False)
    governed = await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")
    text = transpile.transpile(
        lowered_to_physical(governed.tree.copy(), governed.ctx), "postgres", generated=False
    )
    (relation,) = (r for r in relations(sqlglot.parse_one(text, read="postgres")) if r.alias == "e")
    assert list(relation.columns) == ["id", "note", "meta"]


@pytest.mark.asyncio
async def test_clickhouse_answers_the_star_of_a_relation_named_with_its_schema(
    monkeypatch, clickhouse
):
    monkeypatch.setattr(app_mod, "state", _schema_named(), raising=False)
    governed = await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")
    text = transpile.transpile(
        lowered_to_physical(governed.tree.copy(), governed.ctx), "clickhouse", generated=False
    )
    answer = clickhouse.query(text, "TabSeparated").bytes().decode()
    assert sorted(answer.splitlines()) == ["1\tx\t('a',7)", "2\ty\t('b',8)"]


@pytest.mark.asyncio
@pytest.mark.parametrize("in_a_view", [False, True])
async def test_clickhouse_answers_the_star_of_a_relation_joined_by_semi(
    monkeypatch, clickhouse, in_a_view
):
    """Beside no column of its name."""
    sql, state = _SEMI.format("LEFT SEMI", "z"), _served(None)
    if in_a_view:
        state.view_sql_map = {"s.said": sql}
        state.tables[2] = _table(_SAID, "said", [_col("id"), _col("kind", "varchar")])
        sql = "SELECT * FROM s.said v"
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    governed = await _pipeline.govern_statement(sql, "analyst")
    text = transpile.transpile(
        lowered_to_physical(governed.tree.copy(), governed.ctx), "clickhouse", generated=False
    )
    answer = clickhouse.query(text, "TabSeparated").bytes().decode()
    assert sorted(answer.splitlines()) == ["1\ta", "2\tb"]


_REL = "(SELECT e.id AS id, e.e AS e, e.meta AS meta FROM s.ev AS e)"


@pytest.mark.parametrize(
    ("sql", "outputs"),
    [
        (f"SELECT e.id FROM {_REL} AS e", {"id"}),
        (f"SELECT E.id FROM {_REL} AS e", {"id"}),
        (f"SELECT e.e.k FROM {_REL} AS e", {"e"}),
        (f"SELECT s.e.id FROM {_REL} AS e", {"id"}),
        (f"SELECT meta.id FROM {_REL} AS e JOIN zones AS meta ON meta.id = e.id", {"id"}),
        (f"SELECT meta.* FROM {_REL} AS e JOIN zones AS meta ON meta.id = e.id", {"id"}),
        (f"SELECT e.meta.k FROM {_REL} AS e JOIN zones AS meta ON true", {"meta"}),
        # Where the column stands, no relation goes by the name.
        (
            f"SELECT e.id FROM {_REL} AS e JOIN zones AS z ON meta.k = 'a' JOIN b AS meta ON true",
            {"id", "meta"},
        ),
        (f"SELECT meta.k FROM (SELECT meta.k FROM {_REL} AS e) AS q, zones AS meta", {"meta"}),
        (
            f"SELECT meta.x FROM zones AS meta JOIN (SELECT meta.* FROM {_REL} AS e) AS q ON true",
            {"meta"},
        ),
        # A statement around it, or an item before a LATERAL one, does.
        (f"SELECT 1 FROM zones AS meta WHERE EXISTS (SELECT meta.x FROM {_REL} AS e)", set()),
        (f"SELECT 1 FROM zones AS meta, LATERAL (SELECT meta.x FROM {_REL} AS e) AS q", set()),
        (f"SELECT q.x FROM {_REL} AS e, LATERAL (SELECT meta.k AS x) AS q", {"meta"}),
        (f"SELECT q.id FROM {_REL} AS e, (SELECT e.* FROM b) AS q", None),
        # Another statement's field is no read of this one's relation.
        (f"SELECT e.id FROM {_REL} AS e UNION ALL SELECT meta.k FROM b", {"id"}),
        (f"SELECT e.id FROM {_REL} AS e UNION ALL SELECT e.* FROM b", {"id"}),
        (f"SELECT b.e.*, e.id FROM {_REL} AS e JOIN b ON true", {"id"}),
        (f"WITH q AS (SELECT meta.k FROM b) SELECT e.id FROM {_REL} AS e", {"id"}),
        # A relation a SEMI join joins goes by its name before a star, where the star stands in
        # the statement it is joined in, and in no other.
        (f"SELECT meta.* FROM {_REL} AS e SEMI JOIN zones AS meta ON meta.id = e.id", {"id"}),
        (f"SELECT e.* FROM zones AS z SEMI JOIN {_REL} AS e ON z.id = e.id", None),
        (
            f"SELECT 1 FROM b SEMI JOIN zones AS meta ON true, (SELECT meta.* FROM {_REL} AS e) q",
            {"meta"},
        ),
        (
            f"WITH q AS (SELECT meta.* FROM {_REL} AS e) "
            "SELECT 1 FROM q SEMI JOIN zones AS meta ON true",
            {"meta"},
        ),
        (f"SELECT meta.k.* FROM {_REL} AS e SEMI JOIN zones AS k ON true", {"meta"}),
        (f"SELECT meta.k FROM ({_REL} AS e JOIN zones AS z ON true) AS g", {"meta"}),
    ],
)
def test_the_scope_settles_what_a_name_before_a_columns_last_part_is(sql, outputs):
    tree = sqlglot.parse_one(sql, read="duckdb")
    (relation,) = (r for r in relations(tree) if r.alias == "e")
    assert read_outputs(tree, relation) == outputs


# -- the outputs kept --------------------------------------------------------------------------------


def _gov(**kwargs) -> GovernanceContext:
    gov = GovernanceContext(**kwargs)
    gov.table_map = {"s.ev": _EV, "s.zones": _ZONES}
    gov.all_columns = {
        _EV: [("id", "integer"), ("note", "varchar"), ("meta", "json"), ("ssn", "varchar")],
        _ZONES: [("id", "integer"), ("kind", "varchar")],
    }
    gov.visible_columns = {_EV: frozenset({"id", "note", "meta"}), _ZONES: None}
    return gov


def _kept(sql: str, alias: str = "e", gov: GovernanceContext | None = None) -> list[str]:
    tree = sqlglot.parse_one(apply_governance(sql, gov or _gov()), read="postgres")
    (relation,) = (r for r in relations(tree) if r.alias == alias)
    return list(relation.columns)


#: Every form of COLUMNS. A client's statement that holds one is refused before it is governed
#: (``column_forms``), so these are governed here without that check.
_EVERY_COLUMN = [
    "COLUMNS(*)",
    "COLUMNS('n')",
    "COLUMNS(e.*)",
    "COLUMNS(* EXCLUDE (id))",
    "COLUMNS(['note'])",
    "COLUMNS(c -> c = 'note')",
    "e.COLUMNS('n')",
    "max(COLUMNS(*))",
    "coalesce(*COLUMNS(['note']))",
    "count(COLUMNS(e.*))",
]


@pytest.mark.parametrize("item", _EVERY_COLUMN)
def test_columns_reads_every_served_column(item):
    assert _kept(f"SELECT {item} FROM s.ev e") == ["id", "note", "meta"]


def test_columns_answers_the_served_columns_and_no_other():
    text = apply_governance("SELECT COLUMNS(*) FROM s.ev e", _gov())
    rows = _on_duckdb(sqlglot.transpile(text, read="postgres", write="duckdb")[0])
    assert [row[:2] for row in rows] == [(1, "x"), (2, "y")]
    assert [row[2:] for row in rows] == [({"k": "a", "n": 7},), ({"k": "b", "n": 8},)]


@pytest.mark.parametrize(
    ("sql", "kept"),
    [
        ("SELECT e.id FROM s.ev e", ["id"]),
        ("SELECT id FROM s.ev e WHERE e.note = 'x'", ["id", "note"]),
        ("SELECT count(*) FROM s.ev e", ["id"]),
        ("SELECT e.id FROM s.ev e JOIN s.zones z ON z.id = e.id", ["id"]),
        ("SELECT e.meta.k FROM s.ev e", ["meta"]),
        ("SELECT meta.* FROM s.ev e", ["meta"]),
        ("SELECT e.id FROM s.ev e, columns('x') AS f", ["id"]),
    ],
)
def test_a_column_the_statement_does_not_read_is_not_kept(sql, kept):
    assert _kept(sql) == kept


@pytest.mark.parametrize(
    ("read", "outputs"),
    [
        ("meta.k", {"meta"}),
        ("e.meta.k", {"meta"}),
        ("E.META.k", {"meta"}),
        ("s.e.meta.k", {"meta"}),
        ("e.meta.k.deeper.still", {"meta"}),
        ("meta.*", {"meta"}),
        ("e.meta.*", {"meta"}),
        ("z.meta.k", set()),
        ("e.id", {"id"}),
        ("e.*", None),
        ("COLUMNS(*)", None),
        ("COLUMNS(z.*)", set()),
        ("e", None),
    ],
)
def test_the_outputs_a_statement_reads(read, outputs):
    """As its text is read again after governance, where a field stands as it was written."""
    tree = sqlglot.parse_one(
        f"SELECT {read} FROM (SELECT e.id AS id, e.note AS note, e.meta AS meta FROM s.ev AS e) AS e",
        read="duckdb",
    )
    (relation,) = relations(tree)
    assert read_outputs(tree, relation) == outputs


def test_a_field_is_read_before_the_relation_takes_its_tables_place():
    tree = sqlglot.parse_one("SELECT e.meta.k, COUNT(*) FROM s.ev AS e", read="postgres")
    table = tree.find(exp.Table)
    assert table is not None
    named = names_read_of(table, "e", ["id", "meta"], StatementReads(tree))
    assert named is not None and "meta" in named and "id" not in named


@pytest.mark.parametrize(
    ("sql", "every"),
    [
        ("SELECT s.e.* FROM s.ev AS e JOIN s.zones AS s ON true", True),
        ("SELECT S.E.* FROM s.ev AS e JOIN s.zones AS s ON true", True),
        ("SELECT e.* FROM s.zones AS z SEMI JOIN s.ev AS e ON true", True),
        ("SELECT meta.e.* FROM s.ev AS e", True),
        ("SELECT meta.* FROM s.ev AS e SEMI JOIN s.zones AS meta ON true", False),
    ],
)
def test_the_star_of_a_table_is_read_before_its_relation_takes_its_place(sql, every):
    tree = sqlglot.parse_one(sql, read="postgres" if "SEMI" not in sql else "duckdb")
    table = next(t for t in tree.find_all(exp.Table) if t.name == "ev")
    named = names_read_of(table, "e", ["id", "meta"], StatementReads(tree))
    assert named is None if every else named == set()


def test_a_level_below_keeps_the_column_a_rule_reads_a_field_of():
    gov = _gov()
    gov.kept = {_EV: (("s", "ev_log"), ["id"])}
    gov.rls_rules = {_EV: "(meta).k = 'a' OR id < 0"}
    gov.member_reads = {
        _EV: MemberReads(
            flags=("(meta).k = 'a'", "id < 0"),  # pyright: ignore[reportArgumentType]
            columns={
                **{name: ((0, None, kind),) * 2 for name, kind in gov.all_columns[_EV]},
                "note": ((0, None, "varchar"), (1, _MASK, "varchar")),
            },
        )
    }
    text = apply_governance("SELECT e.id, e.note FROM s.ev e", gov)
    with duckdb.connect() as con:
        _tables(con, "s")
        con.execute(
            "CREATE TABLE s.ev_log AS SELECT 1::BIGINT AS __seq, 'upsert' AS __op, * "
            "FROM s.ev WHERE id = 2"
        )
        rows = con.execute(sqlglot.transpile(text, read="postgres", write="duckdb")[0]).fetchall()
    assert rows == [(1, "x")]
