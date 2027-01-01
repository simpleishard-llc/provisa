# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1f5a92-3e64-4d0b-9b57-2a8e6d41f3c0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A star over each join form an engine takes is the columns its reader is served (REQ-039): ``*``
stands for the side a SEMI or ANTI join keeps, ``x.*`` for ``x`` on either side of it, and so does a
name read there. Each view goes through the pipeline and runs on DuckDB, on DuckDB with its
ClickHouse tables read over HTTP, and on ClickHouse (chdb), over two databases that differ only in
what the reader is not served."""

# Requirements: REQ-039, REQ-603

from __future__ import annotations

import re
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp
from chdb.session import Session
from graphql import parse

import provisa.api.app as app_mod
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.stage2 import KEY_MARK, GovernanceContext
from provisa.cypher.parser import parse_cypher
from provisa.federation import clickhouse_outer_joins
from provisa.federation.clickhouse_http_scan import ClickHouseRelation
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile
from tests.governed_pg import governed_database
from tests.sql_text import apply_governance, clickhouse_rewrite, entry_statement
from tests.unit.test_cte_shadows_table import _col, _meta, _Routed, _routed, _table
from tests.unit.test_governed_sql_engine_internals import _state

_EV, _ZONES, _SAID, _HELD = 1, 2, 3, 4
_MASK = MaskingRule(mask_type=MaskType.constant, value="***")
#: What the reader is not served, in each of the two databases.
_HIDDEN = {"first": ("S1-one", "S2-one", "P-one"), "second": ("S1-two", "S2-two", "P-two")}

_TUPLE = "Tuple(id String, kind String)"
_DDL = {
    "ev": [("id", "INT", "Int32"), ("ssn", "VARCHAR", "String"), ("pay", "VARCHAR", "String")],
    "zones": [("id", "INT", "Int32"), ("kind", "VARCHAR", "String")],
    # The reader is served its ``id`` alone; a relation of a statement may go by any of the others.
    "held": [
        ("id", "INT", "Int32"),
        *((c, "STRUCT(id VARCHAR, kind VARCHAR)", _TUPLE) for c in ("sec", '"hidRaw"')),
        ("z", "VARCHAR", "String"),
    ],
}


def _filled(database: str, schema: str, of: int, engine: str) -> list[str]:
    one, two, pay = _HIDDEN[database]
    rows = {
        "ev": f"(1, '{one}', '{pay}'), (2, '{two}', '{pay}')",
        "zones": "(1, 'a'), (2, 'b'), (3, 'c')",
        "held": ", ".join(
            f"({n}, {held}, {held}, '{value}')"
            for n, value in ((1, one), (2, two))
            for held in [
                f"('{value}', '{value}')" if engine else f"{{'id': '{value}', 'kind': '{value}'}}"
            ]
        ),
    }
    return [f"CREATE {'DATABASE' if engine else 'SCHEMA'} {schema}{engine}"] + [
        statement
        for name, columns in _DDL.items()
        for statement in (
            f"CREATE TABLE {schema}.{name}({', '.join(f'{c[0]} {c[of]}' for c in columns)}){engine}",
            f"INSERT INTO {schema}.{name} VALUES {rows[name]}",
        )
    ]


_OVER_HTTP = {
    ("pg", "s", name): ClickHouseRelation(
        "http://ch.example:8123", "s", name, tuple((c[0].strip('"'), c[2]) for c in columns), ()
    )
    for name, columns in _DDL.items()
}


@pytest.fixture
def model(monkeypatch):
    """``ev``, its ``ssn`` (or ``name``) hidden and its ``pay`` masked; ``zones``; and ``said``, a
    view of the body a test gives it."""

    def served(body: str, rule: str | None = None, name: str = "ssn", kind: str = "varchar"):
        state = _state(["*"])
        state.contexts["analyst"].tables = {
            name: _meta(tid, name, name)
            for tid, name in ((_EV, "ev"), (_ZONES, "zones"), (_SAID, "said"), (_HELD, "held"))
        }
        state.tables = [
            _table(
                _EV,
                "ev",
                [_col("id"), _col(name, kind, "owner"), _col("pay", "varchar")],
            ),
            _table(_ZONES, "zones", [_col("id"), _col("kind", "varchar")]),
            _table(
                _SAID, "said", [_col("id")] + [_col(n, "varchar") for n in ("ssn", "pay", "kind")]
            ),
            _table(
                _HELD,
                "held",
                [
                    _col("id"),
                    _col("sec", "json", "owner"),
                    _col("hidRaw", "json", "owner"),
                    _col("z", "varchar", "owner"),
                ],
            ),
        ]
        state.contexts["analyst"].aggregate_columns = {
            table["id"]: [
                (c["column_name"], c["data_type"])
                for c in table["columns"]
                if c["visible_to"] == ["analyst"]
            ]
            for table in state.tables
        }
        state.view_sql_map = {"s.said": body}
        state.masking_rules = {(_EV, "analyst"): {"pay": (_MASK, "varchar")}}
        state.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
        state.role_build_inputs = {"withdrawn_tables": []}
        if rule is not None:
            state.rls_contexts = {"analyst": RLSContext(rules={_EV: as_rule(rule)})}
        monkeypatch.setattr(app_mod, "state", state, raising=False)
        return state

    return served


@pytest.fixture
def clickhouse():
    """chdb's engine is one per process: its database is dropped when the test ends."""
    with Session() as engine:
        engine.query(f"SET {clickhouse_outer_joins.SETTING} = {clickhouse_outer_joins.ON}")

        def answer(text: str, database: str) -> list[str]:
            engine.query("DROP DATABASE IF EXISTS s")
            for statement in _filled(database, "s", 2, " ENGINE = Memory"):
                engine.query(statement)
            return sorted(engine.query(text, "TabSeparated").bytes().decode().splitlines())

        try:
            yield answer
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


def _on_duckdb(text: str, database: str) -> list[tuple] | None:
    """The rows of ``text``; None where DuckDB shows it no such relation or column."""
    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS pg")
        for schema in ("pg.s", "s"):
            for statement in _filled(database, schema, 1, ""):
                con.execute(statement)
        try:
            return sorted(con.execute(text).fetchall(), key=repr)
        except duckdb.BinderException:
            return None


def _over_http(text: str) -> str:
    """``text`` with each ClickHouse read answered by the query its URL carries."""
    rewritten = clickhouse_rewrite(text, None, _OVER_HTTP, deadline_s=None)
    assert rewritten is not None

    def read(url: re.Match[str]) -> str:
        query = parse_qs(urlparse(url[1]).query)["query"][0]
        return f"({query.removesuffix(' FORMAT Parquet')})"

    return re.sub(r"read_parquet\('([^']+)'\)", read, rewritten, flags=re.I)


async def _for_duckdb(sql: str = "SELECT * FROM s.said v") -> str:
    """``sql`` as DuckDB is sent it."""
    routed = await _routed(sql)
    return transpile.written(transpile.duckdb_lowered(routed, generated=False), "duckdb")


async def _texts(sql: str = "SELECT * FROM s.said v") -> tuple[str, str]:
    """``sql`` as DuckDB and as ClickHouse is sent it."""
    governed = await _pipeline.govern_statement(sql, "analyst")
    return (
        await _for_duckdb(sql),
        transpile.transpile(
            lowered_to_physical(governed.tree.copy(), governed.ctx), "clickhouse", generated=False
        ),
    )


async def _answers(clickhouse, sql: str = "SELECT * FROM s.said v") -> dict[str, list]:
    """What each engine answers for ``sql``, a read of the view: the same over both databases."""
    duck, click = await _texts(sql)
    answers = {
        database: {
            "duckdb": _on_duckdb(duck, database),
            "http": _on_duckdb(_over_http(duck), database),
            "clickhouse": clickhouse(click, database),
        }
        for database in _HIDDEN
    }
    said = repr(answers)
    assert not [value for values in _HIDDEN.values() for value in values if value in said]
    assert answers["first"] == answers["second"]
    assert answers["first"]["duckdb"] == answers["first"]["http"]
    return answers["first"]


_SEMI = "z.id = e.id"
_ANTI = "e.id = z.id + 1"
_EV_ROWS = {_SEMI: [(1, "***"), (2, "***")], _ANTI: [(1, "***")]}
_ZONES_ROWS = {_SEMI: [(1, "a"), (2, "b")], _ANTI: [(2, "b"), (3, "c")]}
#: Each join, its condition, and whether it keeps the rows of what it joins.
_JOINS = [
    (f"{side}{kind}", on, side == "RIGHT ")
    for kind, on in (("SEMI", _SEMI), ("ANTI", _ANTI))
    for side in ("", "LEFT ", "RIGHT ")
]


def _written(rows: list[tuple]) -> list[str]:
    return ["\t".join(map(str, row)) for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("ev_first", [True, False], ids=["ev-first", "ev-joined"])
@pytest.mark.parametrize(("join", "on", "keeps_joined"), _JOINS, ids=[j[0] for j in _JOINS])
@pytest.mark.parametrize(
    "wrapped", ["{}", "SELECT * FROM ({}) d", "WITH d AS ({}) SELECT * FROM d"]
)
async def test_a_star_is_the_side_the_join_keeps(
    model, clickhouse, join, on, keeps_joined, ev_first, wrapped
):
    left, right = ("s.ev e", "s.zones z") if ev_first else ("s.zones z", "s.ev e")
    model(wrapped.format(f"SELECT * FROM {left} {join} JOIN {right} ON {on}"))
    rows = (_ZONES_ROWS if keeps_joined is ev_first else _EV_ROWS)[on]
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("ev_first", [True, False], ids=["ev-first", "ev-joined"])
@pytest.mark.parametrize(("join", "on", "keeps_joined"), _JOINS, ids=[j[0] for j in _JOINS])
async def test_a_star_of_one_relation_is_its_served_columns_on_either_side(
    model, clickhouse, join, on, keeps_joined, ev_first
):
    left, right = ("s.ev e", "s.zones z") if ev_first else ("s.zones z", "s.ev e")
    model(f"SELECT e.* FROM {left} {join} JOIN {right} ON {on}")
    answers = await _answers(clickhouse)
    if keeps_joined is ev_first:  # DuckDB shows nothing of the side it does not keep
        assert answers["duckdb"] is None
        assert all(len(row.split("\t")) == 2 for row in answers["clickhouse"])
    else:
        assert answers["duckdb"] == _EV_ROWS[on]
        assert answers["clickhouse"] == _written(_EV_ROWS[on])


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["ssn", "upper(ssn)", "e.*, z.id", "z.id, e.*", "*, 1 AS c"])
@pytest.mark.parametrize("join", ["SEMI", "LEFT SEMI", "RIGHT SEMI"])
async def test_a_name_read_past_the_join_is_judged(model, clickhouse, join, read):
    model(f"SELECT {read} FROM s.zones z {join} JOIN s.ev e ON {_SEMI}")
    answers = await _answers(clickhouse)
    assert len(answers["clickhouse"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["e", "e AS w", "CAST(e AS varchar)", "to_json(e)", "hash(e)"])
async def test_a_whole_row_past_the_join_is_its_served_columns(model, read):
    model(f"SELECT {read} FROM s.zones z RIGHT SEMI JOIN s.ev e ON {_SEMI}")
    try:
        text = await _for_duckdb()
    except PermissionError as refused:
        assert "V003" in str(refused)
        return
    first, second = (_on_duckdb(text, database) for database in _HIDDEN)
    assert first == second and first is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("statement", ["SELECT * FROM s.said v", None], ids=["view", "own"])
@pytest.mark.parametrize("star", ["ev.ev.*", "EV.ev.*", "ev.ev.*, z.id", "ev.pay.*"])
@pytest.mark.parametrize("on", ["ON ev.id = z.id", "USING (id)"])
@pytest.mark.parametrize("join", ["SEMI", "LEFT SEMI", "RIGHT SEMI", "LEFT ANTI", "RIGHT ANTI"])
async def test_the_fields_of_a_column_past_the_join_are_refused(model, join, on, star, statement):
    """``ev`` is a hidden struct, and has its relation's name."""
    body = f"SELECT {star} FROM s.zones z {join} JOIN s.ev ev {on}"
    model(body, name="ev", kind="json")
    with pytest.raises(PermissionError, match="V003"):
        await _pipeline.govern_statement(statement or body, "analyst")


@pytest.mark.asyncio
async def test_a_name_both_sides_have_is_the_kept_sides(model, clickhouse):
    """``ssn`` is a served column of what the join drops and a hidden one of what it keeps."""
    model(
        f"SELECT ssn FROM (SELECT id, kind AS ssn FROM s.zones) z RIGHT SEMI JOIN s.ev e ON {_SEMI}"
    )
    assert await _answers(clickhouse) == {
        "duckdb": [(None,), (None,)],
        "http": [(None,), (None,)],
        "clickhouse": ["\\N", "\\N"],
    }


#: Every other join form, the relations of which a star covers alike: DuckDB's rows.
_KEEPING_BOTH = [
    "s.ev e JOIN s.zones z ON z.id = e.id",
    "s.ev e LEFT JOIN s.zones z ON z.id = e.id",
    "s.zones z RIGHT JOIN s.ev e ON z.id = e.id",
    "s.ev e FULL JOIN s.zones z ON z.id = e.id",
    "s.ev e CROSS JOIN s.zones z",
    "s.ev e, s.zones z",
    "s.ev e ASOF JOIN s.zones z ON e.id >= z.id",
    "(s.ev e JOIN s.zones z ON z.id = e.id)",
    "s.zones z CROSS JOIN LATERAL (SELECT * FROM s.ev l WHERE l.id = z.id) e",
    "s.zones z LEFT JOIN LATERAL (SELECT * FROM s.ev l WHERE l.id = z.id) e ON true",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("star", ["*", "e.*"])
@pytest.mark.parametrize("source", _KEEPING_BOTH)
async def test_a_star_over_every_other_join_is_the_served_columns(model, source, star):
    model(f"SELECT {star} FROM {source}")
    text = await _for_duckdb()
    first, second = (_on_duckdb(text, database) for database in _HIDDEN)
    assert first == second and first
    assert {len(row) for row in first} == {4 if star == "*" else 2}


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "star_joins")


def _stars_over_hidden(text: str, dialect: str) -> list[str]:
    """Each select list of ``text`` that has a star over a relation giving ``ssn``."""
    return [
        select.sql(dialect)
        for select in sqlglot.parse_one(text, read=dialect).find_all(exp.Select)
        if select.is_star
        for relation in select.find_all(exp.Subquery)
        if relation.find_ancestor(exp.Select) is select and "ssn" in relation.named_selects
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("star", ["*", "e.*"])
@pytest.mark.parametrize("source", [s for s in _KEEPING_BOTH if "ASOF" not in s])
async def test_a_star_over_a_join_on_postgresql_and_trino(model, pg, source, star):
    """PostgreSQL runs it; Trino's statement is read, not run."""
    model(f"SELECT {star} FROM {source}")
    governed = await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")
    physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
    answers = []
    for one, two, pay in _HIDDEN.values():
        tables = {
            "s.ev": [{"id": 1, "ssn": one, "pay": pay}, {"id": 2, "ssn": two, "pay": pay}],
            "s.zones": [{"id": 1, "kind": "a"}, {"id": 2, "kind": "b"}, {"id": 3, "kind": "c"}],
        }
        answers.append(sorted(pg.answer(physical.sql(dialect="postgres"), tables), key=repr))
    assert answers[0] == answers[1] and answers[0]
    assert "ssn" not in pg.names
    for dialect in ("postgres", "trino"):
        text = transpile.transpile(physical.copy(), dialect, generated=False)
        assert not _stars_over_hidden(text, dialect)


@pytest.mark.asyncio
async def test_a_star_over_a_merging_join_is_the_served_columns(model, clickhouse):
    model("SELECT * FROM s.ev e JOIN s.zones z USING (id)")
    rows = [(1, "***", "a"), (2, "***", "b")]
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("join", "code"),
    [
        ("NATURAL JOIN s.zones z", "V003"),
        ("JOIN (SELECT id, kind AS ssn FROM s.zones) z USING (ssn)", "V003"),
        # A clause names the hidden column, so the relation carries it and the star is written out.
        ("JOIN s.zones z USING (id) WHERE e.ssn LIKE 'S1%'", "V006"),
    ],
)
async def test_a_star_over_a_join_that_would_read_the_hidden_column_is_refused(model, join, code):
    model(f"SELECT * FROM s.ev e {join}")
    with pytest.raises(PermissionError, match=code):
        await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")


@pytest.mark.asyncio
async def test_a_semi_join_merges_no_column(model, clickhouse):
    model("SELECT * FROM s.zones z SEMI JOIN s.ev e USING (id)")
    rows = _ZONES_ROWS[_SEMI]
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }


@pytest.mark.asyncio
async def test_the_row_rule_holds_past_the_join(model, clickhouse):
    model("SELECT * FROM s.zones z LEFT SEMI JOIN s.ev e ON z.id = e.id", "ssn LIKE 'S1%'")
    assert (await _answers(clickhouse))["clickhouse"] == ["1\ta"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("star", "rows"),
    [
        ("* EXCLUDE (id)", [("a",), ("b",)]),
        ("* REPLACE (id + 10 AS id)", [(11, "a"), (12, "b")]),
        ("* RENAME (kind AS pay)", [(1, "a"), (2, "b")]),
    ],
)
async def test_a_star_keeps_what_it_says_of_its_columns(model, star, rows):
    model(f"SELECT {star} FROM s.zones z SEMI JOIN s.ev e ON {_SEMI}")
    text = await _for_duckdb()
    assert _on_duckdb(text, "first") == rows


@pytest.mark.asyncio
async def test_a_star_puts_no_hidden_column_in_anothers_place(model):
    model(f"SELECT * REPLACE (ssn AS pay) FROM s.zones z RIGHT SEMI JOIN s.ev e ON {_SEMI}")
    text = await _for_duckdb()
    assert _on_duckdb(text, "first") == [(1, None), (2, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["s.zones", "(SELECT id, kind FROM s.zones)"])
async def test_a_star_of_one_relation_puts_no_hidden_column_in_anothers_place(
    model, clickhouse, source
):
    model(f"SELECT z.* REPLACE (ssn AS id) FROM {source} z SEMI JOIN s.ev e ON {_SEMI}")
    assert (await _answers(clickhouse))["clickhouse"] == ["\\N\ta", "\\N\tb"]


#: ``zones`` as a derived table or a CTE of known columns, and what leads the statement with it.
_DERIVED = {
    "derived": ("", "(SELECT id, kind FROM s.zones) z"),
    "starred": ("", "(SELECT * FROM s.zones) z"),
    "listed": ("", "(SELECT id, upper(kind) FROM s.zones) z(id, kind)"),
    "cte": ("WITH c AS (SELECT id, kind FROM s.zones) ", "c z"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("lead, zones", _DERIVED.values(), ids=_DERIVED)
@pytest.mark.parametrize(
    ("star", "rows"),
    [
        ("* EXCLUDE (z.kind)", [(1, "***", 1), (2, "***", 2)]),
        ("* EXCLUDE (id)", [("***", "a"), ("***", "b")]),
        ("* EXCLUDE (z.id, pay)", [(1, "a"), (2, "b")]),
        ("* REPLACE ('q' AS kind)", [(1, "***", 1, "q"), (2, "***", 2, "q")]),
        ("* RENAME (z.kind AS sort)", [(1, "***", 1, "a"), (2, "***", 2, "b")]),
    ],
)
async def test_a_star_beside_a_derived_table_keeps_what_it_says(
    model, clickhouse, lead, zones, star, rows
):
    model(f"{lead}SELECT {star} FROM s.ev e JOIN {zones} ON z.id = e.id")
    answers = await _answers(clickhouse)
    assert [tuple(str(v).lower() for v in row) for row in answers["duckdb"]] == [
        tuple(map(str, row)) for row in rows
    ]
    assert [row.lower() for row in answers["clickhouse"]] == _written(rows)
    if "id" not in star:
        by_name = await _answers(clickhouse, "SELECT v.id FROM s.said v")
        assert by_name["duckdb"] == [(1,), (2,)]
        assert by_name["clickhouse"] == ["1", "2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zones", ["(SELECT id AS zid, kind FROM s.zones) z", "(SELECT id, kind FROM s.zones) z(zid)"]
)
@pytest.mark.parametrize(
    ("star", "rows"),
    [
        ("*", [(1, "***", 1, "a"), (2, "***", 2, "b")]),
        ("* EXCLUDE (z.kind)", [(1, "***", 1), (2, "***", 2)]),
        ("* REPLACE ('q' AS kind)", [(1, "***", 1, "q"), (2, "***", 2, "q")]),
    ],
)
async def test_a_star_beside_a_derived_table_on_postgresql(model, pg, star, rows, zones):
    model(f"SELECT {star} FROM s.ev e JOIN {zones} ON z.zid = e.id")
    for one, two, pay in _HIDDEN.values():
        tables = {
            "s.ev": [{"id": 1, "ssn": one, "pay": pay}, {"id": 2, "ssn": two, "pay": pay}],
            "s.zones": [{"id": 1, "kind": "a"}, {"id": 2, "kind": "b"}, {"id": 3, "kind": "c"}],
        }
        for read, answer in (("*", rows), ("v.zid", [(1,), (2,)])):
            governed = await _pipeline.govern_statement(f"SELECT {read} FROM s.said v", "analyst")
            physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
            assert sorted(pg.answer(physical.sql(dialect="postgres"), tables)) == answer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zones",
    [
        "(SELECT id, json_each(kind) FROM s.zones) z ON z.id = e.id",
        "(VALUES (1, 'a')) z ON true",
        "(SELECT * FROM generate_series(1, 2)) z ON true",
    ],
)
async def test_a_star_that_picks_columns_of_what_is_not_known_is_refused(model, zones):
    model(f"SELECT * EXCLUDE (id) FROM s.ev e JOIN {zones}")
    with pytest.raises(PermissionError, match="V006"):
        await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")


@pytest.mark.asyncio
@pytest.mark.parametrize("lead, zones", _DERIVED.values(), ids=_DERIVED)
@pytest.mark.parametrize(
    ("star", "source"),
    [
        ("*", "s.ev e RIGHT SEMI JOIN {} ON z.id = e.id"),
        ("*, 7 AS kind", "s.ev e RIGHT SEMI JOIN {} ON z.id = e.id"),
        ("*", "{} SEMI JOIN s.ev e ON z.id = e.id"),
        ("*, 7 AS kind", "{} SEMI JOIN s.ev e ON z.id = e.id"),
        ("* EXCLUDE (kind)", "{} SEMI JOIN s.ev e ON z.id = e.id"),
    ],
)
async def test_a_view_of_a_derived_table_past_the_join_is_read_by_name(
    model, clickhouse, source, star, lead, zones
):
    """ClickHouse names a column of ``z.*`` that both sides have ``z.id``."""
    model(f"{lead}SELECT {star} FROM {source.format(zones)}")
    answers = await _answers(clickhouse, "SELECT v.id FROM s.said v")
    assert answers == {"duckdb": [(1,), (2,)], "http": [(1,), (2,)], "clickhouse": ["1", "2"]}


@pytest.mark.asyncio
async def test_a_column_is_read_in_the_letter_case_its_relation_gives_it(model, clickhouse):
    model(
        'SELECT * FROM s.ev e RIGHT SEMI JOIN (SELECT id, kind AS "Kind" FROM s.zones) z '
        "ON z.id = e.id"
    )
    rows = _ZONES_ROWS[_SEMI]
    assert (await _answers(clickhouse))["clickhouse"] == _written(rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("star", ["* EXCLUDE (kind)", "* RENAME (kind AS k)"])
async def test_what_a_star_says_of_a_column_the_join_drops(model, clickhouse, star):
    source = "(SELECT id, kind FROM s.zones) z RIGHT SEMI JOIN s.ev e ON z.id = e.id"
    model(f"SELECT {star} FROM {source}")
    rows = _EV_ROWS[_SEMI]
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }


@pytest.mark.asyncio
async def test_a_star_ordered_by_all_past_the_join(model, clickhouse):
    """DuckDB reads the ``"ALL"`` it is sent as a column, with or without a join."""
    source = "(SELECT id, kind FROM s.zones) z RIGHT SEMI JOIN s.ev e ON z.id = e.id"
    model(f"SELECT * FROM {source} ORDER BY ALL")
    duck, click = await _texts()
    for database in _HIDDEN:
        assert _on_duckdb(_over_http(duck), database) == _EV_ROWS[_SEMI]
        assert clickhouse(click, database) == _written(_EV_ROWS[_SEMI])


@pytest.mark.asyncio
async def test_two_columns_of_one_name_past_the_join(model, clickhouse):
    """ClickHouse takes no alias twice."""
    model("SELECT * FROM s.zones z JOIN s.zones y ON y.id = z.id SEMI JOIN s.ev e ON e.id = z.id")
    rows = [(1, "a", 1, "a"), (2, "b", 2, "b")]
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }
    assert (await _answers(clickhouse, "SELECT v.kind FROM s.said v"))["clickhouse"] == ["a", "b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("join", ["JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN"])
async def test_a_star_over_a_merging_join_beside_a_semi_join(model, clickhouse, join):
    """What the merging join joins has no hidden column: the star is its columns, each once."""
    model(
        f"SELECT * FROM (SELECT id, 'q' AS q FROM s.zones WHERE id < 2) z {join} s.zones y USING (id) "
        "SEMI JOIN s.ev e ON e.id = y.id"
    )
    rows = [(1, "q", "a")]
    if join in ("RIGHT JOIN", "FULL JOIN"):
        rows.append((2, None, "b"))
    answers = await _answers(clickhouse)
    assert answers["duckdb"] == answers["http"] == rows
    assert answers["clickhouse"] == ["1\tq\ta", "2\t\\N\tb"][: len(rows)]
    by_name = await _answers(clickhouse, "SELECT v.id FROM s.said v")
    assert by_name["duckdb"] == [row[:1] for row in rows]
    assert by_name["clickhouse"] == ["1", "2"][: len(rows)]


@pytest.mark.asyncio
@pytest.mark.parametrize("join", ["JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN"])
async def test_a_natural_join_beside_a_hidden_column_is_refused(model, join):
    model(
        f"SELECT * FROM (SELECT id, 'q' AS q FROM s.zones) z NATURAL {join} s.zones y "
        "SEMI JOIN s.ev e ON e.id = y.id"
    )
    with pytest.raises(PermissionError, match="V003"):
        await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("star", "rows"),
    [
        ("* REPLACE (5 AS kind)", [(1, 5, 1), (2, 5, 2)]),
        ("* EXCLUDE (z.kind)", [(1, 1, "a"), (2, 2, "b")]),
        ("* EXCLUDE (kind)", [(1, 1), (2, 2)]),
        ("* RENAME (y.kind AS sort)", [(1, "a", 1, "a"), (2, "b", 2, "b")]),
    ],
)
async def test_a_star_that_says_something_of_two_columns_of_one_name(model, clickhouse, star, rows):
    """DuckDB puts the new value where the replaced name first stands, and leaves out the others."""
    model(
        f"SELECT {star} FROM (SELECT id, kind FROM s.zones) z JOIN s.zones y ON y.id = z.id "
        "SEMI JOIN s.ev e ON e.id = z.id"
    )
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }


@pytest.mark.asyncio
async def test_a_star_beside_a_group_led_by_a_derived_table_keeps_what_it_says(model):
    model(f"SELECT * EXCLUDE (kind) FROM s.zones y JOIN {_LED.format('SEMI')} ON y.id = z.id")
    text = await _for_duckdb()
    assert _on_duckdb(text, "first") == _on_duckdb(text, "second") == [(1, 1), (2, 2)]


# -- a relation that goes by the name of a hidden column -------------------------------------------


async def _trino(sql: str = "SELECT * FROM s.said v") -> str:
    """``sql`` as Trino is sent it."""
    governed = await _pipeline.govern_statement(sql, "analyst")
    return transpile.transpile(
        lowered_to_physical(governed.tree.copy(), governed.ctx), "trino", generated=False
    )


def _trino_text_run(text: str, database: str) -> list[tuple] | None:
    """What Trino's ``text`` names, as DuckDB finds it; None where a name in it is no column."""
    return _on_duckdb(sqlglot.transpile(text, read="trino", write="duckdb")[0], database)


@pytest.mark.asyncio
@pytest.mark.parametrize("on", ["USING (id)", "ON true", "ON e.id < 3"])
@pytest.mark.parametrize("zones", ["(SELECT id, kind FROM s.zones)", "s.zones"])
@pytest.mark.parametrize("alias", ["sec", "hid_raw", "SEC"])
async def test_the_kept_side_goes_by_a_hidden_columns_name(model, clickhouse, alias, zones, on):
    model(f"SELECT * FROM s.held e RIGHT SEMI JOIN {zones} {alias} {on}")
    rows = _ABC[:2] if on == "USING (id)" else _ABC
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }
    text = await _trino()
    answers = [_trino_text_run(text, database) for database in _HIDDEN]
    assert answers[0] == answers[1]
    assert not [value for values in _HIDDEN.values() for value in values if value in repr(answers)]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["{}.*", "{}.id", "{}.kind", "{}"])
@pytest.mark.parametrize("zones", ["(SELECT id, kind FROM s.zones)", "s.zones"])
@pytest.mark.parametrize("alias", ["sec", "hid_raw", "SEC"])
async def test_a_read_by_a_hidden_columns_name_past_the_join_is_refused(model, alias, zones, read):
    model(f"SELECT {read.format(alias)} FROM s.held e RIGHT SEMI JOIN {zones} {alias} ON true")
    with pytest.raises(PermissionError, match="V003"):
        await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zones", ["{} JOIN s.ev e ON e.id = {}.id", "s.ev e JOIN {} ON e.id = {}.id"]
)
@pytest.mark.parametrize("alias", ["Zed", '"Zed"', "zed"])
async def test_a_star_reads_a_table_by_its_alias_in_its_letter_case(
    model, clickhouse, alias, zones
):
    model(f"SELECT * EXCLUDE (pay) FROM {zones.format('s.zones ' + alias, alias)}")
    kinds = ["a", "b"]
    first = [(n, kind, n) for n, kind in enumerate(kinds, 1)]
    rows = first if zones.startswith("{}") else [(n, n, kind) for n, kind, _ in first]
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }


def _reads_held(relation: exp.Subquery) -> bool:
    """Whether ``relation`` reads the table ``held`` itself."""
    source = relation.this.args.get("from_")
    return source is not None and getattr(source.this, "name", "") == "held"


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["z", "CAST(z AS varchar)", "upper(z)", "z, z.id", "z.kind"])
@pytest.mark.parametrize("join", ["SEMI", "LEFT SEMI"])
@pytest.mark.parametrize("zones", ["(SELECT id, kind FROM s.zones)", "s.zones"])
async def test_the_kept_side_goes_by_a_hidden_columns_name_of_the_dropped(
    model, clickhouse, zones, join, read
):
    model(f"SELECT {read} FROM {zones} z {join} JOIN s.held e ON z.id = e.id")
    duck, click = await _texts()
    for text in (duck, click, await _trino()):
        held = [r for r in sqlglot.parse_one(text).find_all(exp.Subquery) if _reads_held(r)]
        assert held
        assert not [n for r in held for n in r.named_selects if n in ("sec", "hid_raw", "z")]
    answers = []
    for database in _HIDDEN:
        try:
            answers.append(clickhouse(click, database))
        except RuntimeError as unread:  # no column ``z``, and ClickHouse reads no row by that name
            answers.append(["Unknown" in str(unread)])
    assert answers[0] == answers[1]
    assert not [value for values in _HIDDEN.values() for value in values if value in repr(answers)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "rows"),
    [
        ("SELECT e.id FROM s.held e WHERE (e.sec).id LIKE 'S1%'", [(1,)]),
        ("SELECT id FROM s.held WHERE z LIKE 'S2%'", [(2,)]),
        ("SELECT * FROM s.held WHERE z LIKE 'S2%'", [(2,)]),
        ("SELECT e.* FROM s.held e WHERE sec.id LIKE 'S1%' AND z LIKE 'S1%'", [(1,)]),
        ("SELECT y.kind FROM s.zones y JOIN s.held e ON e.id = y.id AND e.z LIKE 'S1%'", [("a",)]),
        (
            "SELECT y.* FROM s.zones y SEMI JOIN s.held e ON e.id = y.id AND e.z LIKE 'S1%'",
            [(1, "a")],
        ),
        (
            "SELECT y.id FROM s.zones y WHERE EXISTS "
            "(SELECT 1 FROM s.held e WHERE e.id = y.id AND z LIKE 'S2%')",
            [(2,)],
        ),
        ("SELECT a.id FROM s.held a JOIN s.held b ON a.z = b.z WHERE b.z LIKE 'S1%'", [(1,)]),
        ("SELECT max(id) AS id FROM s.held GROUP BY z HAVING min(z) LIKE 'S1%'", [(1,)]),
        ("SELECT id FROM s.held ORDER BY substr(z, 1, 2) DESC LIMIT 1", [(2,)]),
        (
            "SELECT z.kind FROM s.zones z JOIN s.held e ON e.id = z.id WHERE e.z LIKE 'S1%'",
            [("a",)],
        ),
        ("SELECT count(*) AS id FROM s.held", [(2,)]),
        ("SELECT * FROM s.held e JOIN s.zones y USING (id)", [(1, "a"), (2, "b")]),
    ],
)
async def test_a_clause_of_the_view_still_reads_its_hidden_column(model, clickhouse, body, rows):
    model(body)
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": ["\t".join("\\N" if v is None else str(v) for v in row) for row in rows],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "rows"),
    [
        # ``ssn`` of the one table and ``sec`` of the other stand in the same place of each.
        (
            "SELECT e.id FROM s.ev e JOIN s.held h ON h.id = e.id "
            "WHERE ssn LIKE 'S1%' AND (h.sec).id LIKE 'S1%'",
            [(1,)],
        ),
        (
            "SELECT e.id FROM s.ev e WHERE EXISTS (SELECT 1 FROM s.held h "
            "WHERE (h.sec).id LIKE 'S1%' AND ssn LIKE 'S2%')",
            [(2,)],
        ),
        (
            "SELECT h.id FROM s.held h(id, a, b, ssn2) WHERE EXISTS (SELECT 1 FROM s.held k "
            "WHERE k.z LIKE 'S1%' AND ssn2 LIKE 'S2%')",
            [(2,)],
        ),
        (
            "SELECT y.id FROM s.zones y WHERE EXISTS (SELECT 1 FROM s.ev e WHERE e.id = y.id "
            "AND ssn LIKE 'S1%' AND EXISTS (SELECT 1 FROM s.held h WHERE (h.sec).id LIKE 'S2%' "
            "AND ssn LIKE 'S1%'))",
            [(1,)],
        ),
    ],
)
async def test_two_relations_hidden_columns_are_told_apart(model, clickhouse, body, rows):
    model(body)
    assert await _answers(clickhouse) == {
        "duckdb": rows,
        "http": rows,
        "clickhouse": _written(rows),
    }


@pytest.mark.asyncio
async def test_a_hidden_column_no_clause_names_is_not_read(model):
    model("SELECT e.*, y.kind FROM s.held e JOIN s.zones y ON e.id = y.id")
    for text in await _texts():
        assert not re.search(r"sec|hidRaw|_provisa_hidden", text)


# -- a join in parentheses --------------------------------------------------------------------------

_LED = "((SELECT id, kind FROM s.zones) z {} JOIN s.ev e ON z.id = e.id)"


_NAMED = [
    f"{_LED.format('')} AS g",
    f"{_LED.format('SEMI')} AS g",
    f"({_LED.format('')}) AS g",
    f"({_LED.format('')} JOIN s.zones y ON y.id = z.id) AS g",
    f"s.zones y JOIN {_LED.format('')} AS g ON true",
    f"s.zones y SEMI JOIN {_LED.format('')} AS g ON true",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["g.ssn", "ssn", "g.SSN", "g.*, ssn", "g.id, g.ssn AS s"])
@pytest.mark.parametrize("source", _NAMED)
async def test_a_hidden_column_read_of_a_named_group_is_refused(model, source, read):
    model(f"SELECT {read} FROM {source}")
    with pytest.raises(PermissionError, match="V00[36]"):
        await _pipeline.govern_statement("SELECT * FROM s.said v", "analyst")


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["*", "g.*", "g", "to_json(g)", "* EXCLUDE (kind)"])
@pytest.mark.parametrize("source", _NAMED)
async def test_a_named_group_gives_no_hidden_column(model, source, read):
    model(f"SELECT {read} FROM {source}")
    try:
        text = await _for_duckdb()
    except PermissionError as refused:
        assert "V00" in str(refused)
        return
    assert "ssn" not in text
    first, second = (_on_duckdb(text, database) for database in _HIDDEN)
    assert first == second


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["*", "g.*"])
async def test_a_named_group_that_holds_no_hidden_column_is_read(model, read):
    source = "((SELECT id, kind FROM s.zones) z JOIN s.zones y ON z.id = y.id) AS g"
    model(f"SELECT {read} FROM {source}")
    assert _on_duckdb(await _for_duckdb(), "first") == [(i, k, i, k) for i, k in _ABC]
    # The reader's own statement, and a view's, read no hidden column of any relation.
    own = await _for_duckdb(f"SELECT * FROM {_LED.format('')} AS g")
    assert _on_duckdb(own, "first") == [(1, "a", 1, "***"), (2, "b", 2, "***")]
    model(f"SELECT * FROM {_LED.format('')} AS g")
    assert _on_duckdb(await _for_duckdb(), "first") == [(1, "a", 1, "***"), (2, "b", 2, "***")]


_ABC = [(1, "a"), (2, "b"), (3, "c")]


@pytest.mark.asyncio
@pytest.mark.parametrize("star", ["*", "y.*"])
@pytest.mark.parametrize("group", ["", "SEMI", "LEFT SEMI"])
@pytest.mark.parametrize("join", ["SEMI", "LEFT SEMI", "ANTI", "LEFT ANTI"])
async def test_a_group_on_the_side_the_join_drops(model, join, group, star):
    model(f"SELECT {star} FROM s.zones y {join} JOIN {_LED.format(group)} ON y.id = z.id")
    rows = _ABC[:2] if "SEMI" in join else _ABC[2:]
    for read, answer in (("*", rows), ("v.id", [row[:1] for row in rows])):
        text = await _for_duckdb(f"SELECT {read} FROM s.said v")
        assert _on_duckdb(text, "first") == _on_duckdb(text, "second") == answer


@pytest.mark.asyncio
async def test_a_group_whose_hidden_column_is_past_its_own_join(model):
    model(f"SELECT * FROM s.zones y JOIN {_LED.format('SEMI')} ON y.id = z.id")
    text = await _for_duckdb()
    assert _on_duckdb(text, "first") == [(1, "a", 1, "a"), (2, "b", 2, "b")]


# -- the key of a relationship the role is not served ------------------------------------------------


@pytest.mark.parametrize("star", ["*", "e.*", "z.*"])
@pytest.mark.parametrize("join", ["SEMI", "LEFT SEMI", "RIGHT SEMI", "ANTI", "RIGHT ANTI"])
def test_a_star_past_the_join_carries_no_key(join, star):
    served = GovernanceContext()
    served.table_map = {"s.ev": _EV, "s.zones": _ZONES}
    served.all_columns = {
        _EV: [("id", "integer"), ("ssn", "varchar")],
        _ZONES: [("id", "integer"), ("kind", "varchar")],
    }
    served.visible_columns = {_EV: frozenset({"id"}), _ZONES: frozenset({"id"})}
    served.join_keys = {(_EV, _ZONES, "ssn", "kind"), (_ZONES, _EV, "kind", "ssn")}
    governed = apply_governance(
        f"SELECT {star} FROM s.ev e {join} JOIN s.zones z ON e.ssn = z.kind", served
    )
    assert KEY_MARK in governed
    tree = sqlglot.parse_one(governed, read="postgres")
    assert isinstance(tree, exp.Select)
    assert [e.alias_or_name for e in tree.expressions] == ["id"]


# -- each protocol reads the view ------------------------------------------------------------------


async def _compiled(statement, *, sdl_joins: bool) -> str:
    """``statement``, as a compiled surface hands it to the pipeline, as DuckDB is sent it."""
    got: list[exp.Expr] = []

    async def routing(tree, *_args, **_kwargs):
        got.append(tree.copy())
        raise _Routed

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=routing)):
        with pytest.raises(_Routed):
            await _pipeline._govern_and_route_compiled(
                statement, "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=sdl_joins
            )
    return transpile.written(transpile.duckdb_lowered(got[0], generated=False), "duckdb")


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["sql", "graphql", "cypher"])
async def test_each_protocol_reads_the_served_columns_of_the_view(model, protocol):
    """HTTP and pgwire hand the pipeline SQL; GraphQL and Cypher what they compile to."""
    state = model(f"SELECT e.*, ssn AS kind FROM s.zones z RIGHT SEMI JOIN s.ev e ON {_SEMI}")
    ctx = state.contexts["analyst"]
    if protocol == "sql":
        text = await _for_duckdb("SELECT v.id, v.pay, v.kind FROM s.said v")
    elif protocol == "graphql":
        (compiled,) = compile_query(parse("{ said { id pay kind } }"), ctx)
        text = await _compiled(compiled.pipeline_statement(), sdl_joins=True)
    else:
        labels = CypherLabelMap.from_schema(ctx, ["*"], all_tables=state.tables)
        sql, _, _ = cypher_to_sql(
            parse_cypher("MATCH (v:Said) RETURN v.id AS id, v.pay AS pay, v.kind AS kind"),
            labels,
            {},
        )
        text = await _compiled(entry_statement(sql.sql(dialect="postgres")), sdl_joins=False)
    for database in _HIDDEN:
        assert _on_duckdb(text, database) == [(1, "***", None), (2, "***", None)]
