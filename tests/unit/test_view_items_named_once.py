# Copyright (c) 2026 Kenneth Stott
# Canary: 6e0d3b97-41c8-4f52-9a6d-b83f27c5e014
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The names a stored view's computed columns are given (REQ-2131) are found once, on its definition
as parsed: the build and the reader's rules take the one result, which is part of the definition's
version, gives way to a name the author gave, and changes no row a build stores."""

# Requirements: REQ-039, REQ-2131

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
import sqlglot
from chdb.session import Session
from sqlglot import exp

from provisa.compiler.sql_validator import READ
from provisa.federation.duckdb_pg_scalars import register
from provisa.mv import view_read
from provisa.mv.item_names import StoredNames, stored_names
from provisa.mv.models import MVDefinition
from provisa.mv.transform_view_rules import RULE_INPUT_PREFIX
from provisa.transpiler import transpile as T
from tests.unit.test_stored_view_names import _View, _ddl, _Engine, engine  # noqa: F401
from tests.unit.test_stored_view_reads_counted import _KEPT, _RULE, _history

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
_COLUMNS = ("title", "region")


def _on_duckdb():
    con = duckdb.connect()
    register(con)
    con.execute("ATTACH ':memory:' AS pg; USE pg")
    con.execute(_ddl(_COLUMNS))
    return _Engine(con.execute, lambda t: T.written(T.duckdb_lowered(t, generated=False), "duckdb"))


# --- one name for the build and the rules ---------------------------------------------------------

#: Items PostgreSQL's SQL writes otherwise than they were read, each over the masked column.
_WRITTEN_OTHERWISE = (
    "if(d.id < 9, d.title, 'n')",
    "decode(d.id, 1, d.title, 'n')",
    "nvl2(d.id, d.title, 'n')",
    "try(d.title)",
    "instr(d.title, 't', 2)",
    "strpos(d.title, 't', 2)",
    "position('t', d.title, 2)",
    "string(d.title)",
    "parse_json(concat('\"', d.title, '\"'))",
    "to_double(length(d.title))",
    "int64(length(d.title))",
    "safe_divide(length(d.title), 2)",
    "to_array(d.title)",
    "array_contains([d.title], 'raw-title')",
    "last_day(DATE '2020-01-01' + 40 * length(d.title)::int)",
    "date_from_unix_date(length(d.title)::int)",
)
#: What stands beside each: an item of any of the names the item may be taken for.
_BESIDE = ("d.id || 'x'", "string(d.region)", "CASE WHEN d.id = 1 THEN 'a' ELSE 'b' END")
_SHAPES = {
    "a history": ("SELECT d.id, {i}, {o} FROM s.dept d", True),
    "a history, in a CTE": (
        "WITH c AS (SELECT d.id, {i}, {o} FROM s.dept d) SELECT * FROM c",
        True,
    ),
    "a transform": ("SELECT d.id, clean(d.region), {i}, {o} FROM s.dept d", False),
}


@pytest.mark.parametrize("ruled", [False, True])
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("item", _WRITTEN_OTHERWISE)
async def test_an_item_postgresql_writes_otherwise_is_masked(monkeypatch, item, shape, ruled):
    """The item, the last but one of the columns, is the one masked, and it alone."""
    body, history = _SHAPES[shape]
    built = 0
    for other in _BESIDE:
        view = _View(monkeypatch, "no alias", body.format(i=item, o=other), history=history)
        run = _on_duckdb()
        stored = await view.build(run, _RULE if ruled else None)
        built += 1
        mine = [c for c in stored if not c.startswith(RULE_INPUT_PREFIX)]
        view.outputs = tuple(mine)
        for column in mine:
            said = f'SELECT CAST(v."{column}" AS text) FROM s.said v'
            if column == mine[-2]:
                read = await view.read(run, stored, said, masked=("title",))
                assert read == [("MASK",), ("MASK",)], (other, column)
                with pytest.raises(PermissionError, match="V003"):
                    await view.read(run, stored, said, hidden=("title",))
            else:
                read = await view.read(run, stored, said, masked=("title",))
                assert read == await view.read(run, stored, said), (other, column)
    assert built == len(_BESIDE)


# --- a name the author gave -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "items, stored",
    [
        ("d.id, upper(d.title), 'x' AS upper", ["id", "upper_1", "upper"]),
        ("d.id, 'x' AS upper, upper(d.title)", ["id", "upper", "upper_1"]),
        ("d.id, 'x' AS \"UPPER\", upper(d.title)", ["id", "UPPER", "upper_1"]),
        ("d.id, d.id::text", ["id", "id_1"]),
        ("d.id::text, d.id", ["id_1", "id"]),
        ("d.id, d.region, (d.region)", ["id", "region", "region_1"]),
        ("*, (d.region)", ["id", "title", "region", "region_1"]),
        ("(d.region), d.*", ["region_1", "id", "title", "region"]),
        (
            "d.id, length(d.title), length(d.region), 'x' AS length_1",
            ["id", "length", "length_2", "length_1"],
        ),
    ],
)
async def test_a_given_name_is_none_the_definition_gives(
    engine,  # noqa: F811
    monkeypatch,
    items,
    stored,
):
    view = _View(monkeypatch, "no alias", f"SELECT {items} FROM s.dept d", history=True)
    assert await view.build(engine(view.columns)) == stored


def _names(sql, transforms=None, columns_of=lambda _table: None) -> StoredNames | None:
    return stored_names(sqlglot.parse_one(sql, read=READ), transforms or {}, columns_of)


async def test_a_given_name_is_not_cut_short_into_another():
    """PostgreSQL keeps 63 bytes of a name."""
    long = "a" * 63
    named = _names(f"SELECT x.{long}, x.{long}::text FROM x")
    assert named is not None
    ((_, given),) = named.given.items()
    assert given.names == {1: "a" * 61 + "_1"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT x.a, upper(x.b) AS b FROM x",
        "SELECT x.a FROM x WHERE EXISTS (SELECT upper(x.b))",
        "SELECT x.a, (SELECT upper(x.b)) AS b FROM x",
        "WITH c(b) AS (SELECT upper(x.b) FROM x) SELECT c.b FROM c",
        "SELECT x.a FROM x UNION SELECT upper(y.a) FROM y",
    ],
)
async def test_an_item_whose_name_nothing_reads_is_given_none(sql):
    assert _names(sql) is None


async def test_each_branch_matched_by_name_is_named():
    named = _names("SELECT upper(x.a) FROM x UNION ALL BY NAME SELECT lower(x.a) FROM x")
    assert named is not None
    assert sorted(n for g in named.given.values() for n in g.names.values()) == ["lower", "upper"]


# --- histories that need no refusal ---------------------------------------------------------------


@pytest.mark.parametrize(
    "beside, a",
    [
        ("(d.region)", "d.title AS a"),
        ("CASE WHEN d.id = 9 THEN 'n' ELSE d.region END", "d.title AS a"),
        ("count(*) OVER (PARTITION BY d.id), 1 AS count", "d.title AS a"),
        ("d.region AS upper, upper(d.region)", "d.title AS a"),
        ("length(d.region), length(d.region), 3 AS length_1", "d.title AS a"),
        ("d.id::text", "d.title AS a"),
    ],
)
async def test_a_history_beside_an_item_of_an_output_s_name_is_served(
    engine,  # noqa: F811
    monkeypatch,
    beside,
    a,
):
    view, run, stored = await _history(
        engine, monkeypatch, f"SELECT d.id, d.region, {beside}, {a} FROM s.dept d"
    )
    masked = await view.read(run, stored, _KEPT, masked=("title",))
    assert masked == [(1, "raw-region", "MASK"), (2, "two-region", "MASK")]
    if "OVER" not in beside:  # a window's rows are not told apart by a rule
        assert await view.read(run, stored, _KEPT, rule=_RULE) == [(1, "raw-region", "raw-title")]


async def test_a_grouped_history_with_an_unnamed_total_is_filtered(engine, monkeypatch):  # noqa: F811
    view = _View(
        monkeypatch, "no alias", "SELECT d.id, d.region, count(*) FROM s.dept d GROUP BY d.id, d.region",
        history=True, outputs=("id", "region", "count"),
    )  # fmt: skip
    st_run = engine(view.columns)
    stored = await view.build(st_run)
    assert stored == ["id", "region", "count"]
    said = "SELECT v.id, v.count FROM s.said v"
    assert await view.read(st_run, stored, said, masked=("title",)) == [(1, 1), (2, 1)]


# --- the rows a build stores ----------------------------------------------------------------------

#: Definitions whose items take the name of a column they read elsewhere, with the names stored.
_READ_ELSEWHERE = {
    "SELECT id, CASE WHEN id = 1 THEN 'a' ELSE title END FROM s.dept WHERE title <> 'a'": "id title",
    "SELECT (id)::text, title FROM s.dept WHERE id > 1": "id title",
    "SELECT (id)::text, count(*) FROM s.dept GROUP BY id HAVING id > 1": "id count",
    "SELECT (big)::text FROM (SELECT id * 5 AS big FROM s.dept) x ORDER BY big LIMIT 1": "big",
    "SELECT (id)::text, id + 1 FROM s.dept": "id ?column?",
    "SELECT (d.id)::text, d.title FROM s.dept d WHERE d.id > 1": "id title",
    "SELECT (id)::text, title FROM s.dept ORDER BY id DESC LIMIT 1": "id title",
    "SELECT (title), title || 'k' FROM s.dept WHERE title > 'raw-title'": "title ?column?",
    "SELECT (id)::text, row_number() OVER (ORDER BY id DESC) FROM s.dept": "id row_number",
    "WITH c AS (SELECT (id)::text, title FROM s.dept WHERE id > 1) SELECT * FROM c": "id title",
    "SELECT * FROM (SELECT (id)::text, title FROM s.dept WHERE id > 1) x": "id title",
    "SELECT (id)::text, title FROM s.dept WHERE id > 1 UNION ALL SELECT 'u', note FROM s.other WHERE key = 1": "id title",
    "WITH c AS (SELECT id, title FROM s.dept) SELECT (id)::text, title FROM c WHERE id > 1": "id title",
    "SELECT DISTINCT (title)::text, id FROM s.dept WHERE title <> 'a'": "title id",
    "SELECT id, (SELECT (title)::text) FROM s.dept": "id title",
    "SELECT id, EXISTS(SELECT (title)::text FROM s.other o WHERE o.key = id) FROM s.dept": "id exists",
}  # fmt: skip


@pytest.fixture
def clickhouse():
    """What stores a build on ClickHouse: its columns, their types and its rows. chdb's engine is
    one per process, so what is made in it is dropped."""
    session = Session()
    for said in (
        "DROP DATABASE IF EXISTS s",
        "CREATE DATABASE s",
        "CREATE TABLE s.dept(id Int32, title Nullable(String), region Nullable(String)) "
        "ENGINE=Memory",
        "CREATE TABLE s.other(key Int32, note Nullable(String)) ENGINE=Memory",
        "INSERT INTO s.dept VALUES (1,'raw-title','raw-region'), (2,'two-title','two-region')",
        "INSERT INTO s.other VALUES (1, 'n'), (2, 'n')",
    ):
        session.query(said)

    def stored(tree):
        for table in tree.find_all(exp.Table):
            table.set("catalog", None)
        sql = T.written(T.lowered(tree, "clickhouse", generated=False), "clickhouse")
        names, types, *rows = (
            session.query(f"{sql} FORMAT TabSeparatedWithNamesAndTypes").data().splitlines()
        )
        return names.split("\t"), types.split("\t"), sorted(tuple(r.split("\t")) for r in rows)

    yield stored
    session.query("DROP DATABASE s")
    session.close()


class _Kept:
    """An engine that keeps a build's statement."""

    def store(self, tree):
        self.tree = tree
        return []


async def _statement(monkeypatch, body, *, named=True, model="no alias"):
    with pytest.MonkeyPatch.context() as patched:
        if not named:
            patched.setattr(view_read, "names_stored", lambda *_a, **_k: None)
        kept = _Kept()
        await _View(monkeypatch, model, body, history=True).build(kept)
        return kept.tree


def _rows_on(run):
    """:func:`clickhouse` on the engine ``run``."""

    def stored(tree):
        cursor = run.execute(run.written(tree))
        about = [(d[0], str(d[1])) for d in cursor.description]
        return [n for n, _ in about], [t for _, t in about], sorted(cursor.fetchall(), key=repr)

    return stored


async def _changes_no_row(stored, monkeypatch, body):
    names, types, rows = stored(await _statement(monkeypatch, body))
    assert names == _READ_ELSEWHERE[body].split()
    _, plain_types, plain = stored(await _statement(monkeypatch, body, named=False))
    assert (types, rows) == (plain_types, plain)


@pytest.mark.parametrize("body", _READ_ELSEWHERE)
async def test_a_given_name_changes_no_row_postgresql_or_duckdb_stores(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    await _changes_no_row(_rows_on(engine(_COLUMNS)), monkeypatch, body)


@pytest.mark.parametrize("body", _READ_ELSEWHERE)
async def test_a_given_name_changes_no_row_clickhouse_stores(monkeypatch, clickhouse, body):
    await _changes_no_row(clickhouse, monkeypatch, body)


async def test_clickhouse_keeps_each_row_the_condition_does(monkeypatch, clickhouse):
    body, *_ = _READ_ELSEWHERE
    _, _, rows = clickhouse(await _statement(monkeypatch, body))
    assert rows == [("1", "a"), ("2", "two-title")]


async def test_a_window_s_choice_of_rows_reads_the_column(
    engine,  # noqa: F811
    monkeypatch,
    clickhouse,
):
    body = (
        "SELECT (big)::text, title FROM (SELECT CASE id WHEN 1 THEN 10 ELSE 9 END AS big, title "
        "FROM s.dept) x QUALIFY row_number() OVER (ORDER BY big) = 1"
    )
    for stored in (_rows_on(engine(_COLUMNS)), clickhouse):
        names, _, rows = stored(await _statement(monkeypatch, body))
        assert (names, rows) == (["big", "title"], [("9", "two-title")])


async def test_a_name_is_told_from_a_column_stored_under_it(monkeypatch, clickhouse):
    """``region`` is the published name of the stored ``title`` here, and ``title`` of
    ``region``: the condition's column is stored under the name the item is given."""
    body = "SELECT (title)::text FROM s.dept WHERE region = 'raw-title'"
    for stored in (_rows_on(_on_duckdb()), clickhouse):
        names, _, rows = stored(await _statement(monkeypatch, body, model="swapped"))
        assert (names, rows) == (["title"], [("raw-region",)])


@pytest.mark.parametrize("item", ["(id)::text", "id::text"])
async def test_a_query_reads_a_named_query_s_column_by_the_name_given(
    engine,  # noqa: F811
    monkeypatch,
    clickhouse,
    item,
):
    body = f"WITH c AS (SELECT {item}, title FROM s.dept WHERE id > 1) SELECT c.id, upper(c.title) FROM c"
    for stored in (_rows_on(engine(_COLUMNS)), clickhouse):
        names, _, rows = stored(await _statement(monkeypatch, body))
        assert (names, rows) == (["id", "upper"], [("2", "TWO-TITLE")])


async def test_a_transform_beside_a_name_given_outside_is_built_and_masked(
    engine,  # noqa: F811
    monkeypatch,
):
    view = _View(
        monkeypatch, "no alias",
        "WITH c AS (SELECT * FROM s.dept) "
        "SELECT id, clean(title), (region)::text FROM c WHERE region <> 'two-region'",
        outputs=("id", "a", "region"),
    )  # fmt: skip
    run = engine(view.columns)
    stored = await view.build(run)
    assert stored == ["id", "a", "region"]
    said = "SELECT v.id, v.a, v.region FROM s.said v"
    assert await view.read(run, stored, said) == [(1, "raw-title", "raw-region")]
    assert await view.read(run, stored, said, masked=("title",)) == [(1, "MASK", "raw-region")]


async def test_a_kept_input_stays_beside_a_name_given_outside(engine, monkeypatch):  # noqa: F811
    view = _View(
        monkeypatch, "no alias",
        "SELECT id, clean(title), (id)::text || '', (region)::text FROM s.dept WHERE id < 9",
        outputs=("id", "a", "?column?", "region"),
    )  # fmt: skip
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    assert stored[:4] == ["id", "a", "?column?", "region"]
    assert [c.startswith(RULE_INPUT_PREFIX) for c in stored[4:]] == [True]
    said = "SELECT v.id, v.a FROM s.said v"
    assert await view.read(run, stored, said, rule=_RULE) == [(1, "raw-title")]


# --- the definition's version ---------------------------------------------------------------------


def _version(monkeypatch, body, **how):
    st = _View(monkeypatch, "no alias", body, **{"history": True, **how}).state()
    st.runtime_sources = {"pg": {}}
    mv = st.mv_registry.get("view-s.said")
    through, sources = view_read.restated([mv], st)
    mv.read_sources = sources[mv.id]
    assert through == view_read.defined_through([mv], st)
    mv.through = through["s.said"]
    return mv.definition.version


@pytest.mark.parametrize("history", [True, False])
@pytest.mark.parametrize(
    "item",
    [
        "md5(d.region)::text, md5(d.title)",
        "initcap(d.region)::text, initcap(d.title)",
        "sha256(d.region::bytea), sha256(d.title::bytea)",
        "md5(d.region)::text, (SELECT md5(d.title))",
        "md5(d.region)::text, CASE WHEN d.id = 9 THEN 'x' ELSE md5(d.title) END",
    ],
)
async def test_rows_stored_before_the_names_were_given_are_of_another_definition(
    monkeypatch, item, history
):
    body = f"SELECT d.id, {item}{'' if history else ', clean(d.region)'} FROM s.dept d"
    now = _version(monkeypatch, body, history=history)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(view_read, "names_stored", lambda *_a, **_k: None)
        before = _version(monkeypatch, body, history=history)
    assert now != before
    st = _View(monkeypatch, "no alias", body, history=history).state()
    mv = st.mv_registry.get("view-s.said")
    mv.through = view_read.defined_through([mv], st)["s.said"]
    mv.recorded = before
    assert mv.built_for_another  # refused to a reader until it is built again (view_rebuild)


async def test_a_view_that_names_its_columns_keeps_its_version(monkeypatch):
    body = "SELECT d.id, md5(d.title) AS a FROM s.dept d"
    now = _version(monkeypatch, body)
    monkeypatch.setattr(view_read, "names_stored", lambda *_a, **_k: None)
    assert _version(monkeypatch, body) == now


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
async def test_a_version_is_the_same_at_each_build_of_one_model(monkeypatch, dialect):
    """The first model build knows no build's sources yet, and those say whether PostgreSQL alone
    names the columns."""
    body = "SELECT d.id, md5(d.region)::text, clean(d.title) FROM s.dept d"
    st = _View(monkeypatch, "no alias", body, history=True).state()
    st.runtime_sources, st.source_dialects = {"pg": {}}, {"pg": "postgres"}
    st.federation_engine = SimpleNamespace(dialect=dialect)
    inner = st.mv_registry.get("view-s.said")
    outer = MVDefinition(
        id="view-s.top", source_tables=[], target_catalog="store", target_schema="s",
        sql="SELECT id, clean FROM s.said", semantic_sql="SELECT id, clean FROM s.said",
        view_schema="s", view_table="top",
    )  # fmt: skip
    monkeypatch.setattr(inner, "read_sources", frozenset())
    first, sources = view_read.restated([inner, outer], st)
    assert sources[inner.id] == {"pg"}
    for mv in (inner, outer):
        mv.read_sources = sources[mv.id]
    assert view_read.restated([inner, outer], st) == (first, sources)
    assert view_read.defined_through([inner, outer], st) == first
    assert (view_read.names_stored(inner, st) is None) == (dialect == "postgres")
