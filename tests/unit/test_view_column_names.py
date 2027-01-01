# Copyright (c) 2026 Kenneth Stott
# Canary: 7d1e5b30-46fa-4c1b-9a57-2f8c0e6b2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GRAPH_TABLE and an ontology Class read a view by the columns the model registers, whatever rules
a role has on it and whether its SQL or its stored rows answer it. Every other statement reads it by
the names its SQL, or the rules on it, give. Read here over a view two of whose registered names are
the stored names of other columns of it."""

# Requirements: REQ-040, REQ-135, REQ-2163, REQ-2515

from __future__ import annotations

import duckdb
import pytest

import provisa.api.app as app_mod
from provisa.gql import pgq
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.mv.models import MVDefinition, MVStatus
from provisa.security.masking import MaskingRule, MaskType
from tests.sql_text import lower_to_catalog_physical
from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import CUSTOMERS, ORDERS, PARTY, PEOPLE, ROLE
from provisa.transpiler.graph_table import GraphTableRefused
from tests.unit.test_graph_table_rows import _answer, _graph

LEGACY, ABOVE = 8, 9
_SQL = "SELECT id AS key, id * 1 AS cno, id + 1 AS id, name, region FROM {customers}"
#: The same columns, by a star that gives a reader those of the table it is served.
_STAR = "SELECT *, id AS key, id * 1 AS cno FROM {customers}"
#: Stored name, type, alias: ``id`` and ``key``, and ``name`` and ``region``, are crossed.
_COLUMNS = [
    ("key", "integer", "id"),
    ("cno", "integer", None),
    ("id", "integer", "seq_no"),
    ("name", "varchar", "region"),
    ("region", "varchar", "name"),
]
_ABOVE_COLUMNS = [("number", "integer", None), ("called", "integer", None)]
_TABLES = dict(model.TABLES)
_RELATIONSHIPS = [
    *model.RELATIONSHIPS,
    model._relationship("legacy_of", ORDERS, "cust_no", LEGACY, "key"),
    model._relationship("cno_of", ORDERS, "cust_no", LEGACY, "cno", graphql_alias="by_cno"),
]
_PLACED = {"called": [(LEGACY, "name")], "place": [(LEGACY, "region")]}
_STORED = pytest.mark.parametrize("stored", [None, MVStatus.FRESH], ids=["its SQL", "stored rows"])


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    model.load(con, lambda source: con.execute(f"ATTACH ':memory:' AS {source}"))
    con.execute("ATTACH ':memory:' AS __derived__")
    con.execute("CREATE SCHEMA __derived__.sales")
    con.execute(
        "CREATE TABLE __derived__.sales.legacy AS " + _SQL.format(customers="pg.sales.customers")
    )
    # Where its build keeps them, for a statement that is routed.
    con.execute("CREATE SCHEMA pg.mv")
    con.execute("CREATE TABLE pg.mv.mv_legacy AS SELECT * FROM __derived__.sales.legacy")
    yield con
    con.close()


@pytest.fixture
def serve(monkeypatch):
    def served(
        *,
        stored: MVStatus | None = None,
        above: str = "SELECT 1",
        body: str = _SQL,
        properties: dict | None = None,
        **rights,
    ):
        views = {
            LEGACY: ("__derived__", "sales", "legacy", _COLUMNS, []),
            ABOVE: ("__derived__", "sales", "above", _ABOVE_COLUMNS, []),
        }
        monkeypatch.setattr(model, "TABLES", {**_TABLES, **views})
        st = model.state(
            relationships=_RELATIONSHIPS,
            grounded=(LEGACY, PEOPLE),
            properties=properties or {"number": [(LEGACY, "key")], "called": [(LEGACY, "name")]},
            **rights,
        )
        for view, sql in {
            "legacy": body.format(customers="sales.customers"),
            "above": above,
        }.items():
            st.view_sql_map[f"sales.{view}"] = lower_to_catalog_physical(sql, st.contexts[ROLE])
        if stored is not None:
            build = MVDefinition(
                id="view-sales.legacy",
                source_tables=[],
                target_catalog="pg",
                target_schema="mv",
                target_table="mv_legacy",
                sql="SELECT 1",
                semantic_sql="SELECT 1",
                view_schema="sales",
                view_table="legacy",
            )
            st.mv_registry.register(build)
            build.status = stored
            build.settled = build.definition
        monkeypatch.setattr(app_mod, "state", st)
        return st

    return served


def _mask(column: str) -> dict:
    rule = MaskingRule(mask_type=MaskType.constant, value="***")
    return {(LEGACY, ROLE): {column: (rule, "varchar")}}


_WHOLE = [(1, 1, 2, "Ada", "EU"), (2, 2, 3, "Bo", "US"), (3, 3, 4, "Cy", "EU")]
_CLASS_RULE = {PARTY: "number <> 2"}
#: What the role has: its rights; the view's rows; and the Class's, as (number, called).
_RIGHTS = {
    "nothing": ({}, _WHOLE, {(1, "Ada"), (2, "Bo"), (3, "Cy")}),
    "a rule on the Class": ({"rules": _CLASS_RULE}, _WHOLE, {(1, "Ada"), (3, "Cy")}),
    "a rule on the view": ({"rules": {LEGACY: "cno < 3"}}, _WHOLE[:2], {(1, "Ada"), (2, "Bo")}),
    # A row rule reads a stored name before a registered one, on a view as on a table.
    "a rule on both names": (
        {"rules": {LEGACY: "seq_no < 4 AND id > 2"}},
        _WHOLE[1:2],
        {(2, "Bo")},
    ),
    "a rule on each": (
        {"rules": {**_CLASS_RULE, LEGACY: "cno < 3"}},
        _WHOLE[:2],
        {(1, "Ada")},
    ),
    "a mask on the view": (
        {"rules": _CLASS_RULE, "masks": _mask("name")},
        [(*row[:3], "***", row[4]) for row in _WHOLE],
        {(1, "***"), (3, "***")},
    ),
    "a rule under the view": (
        {"rules": {**_CLASS_RULE, CUSTOMERS: "id < 3"}},
        _WHOLE[:2],
        {(1, "Ada")},
    ),
}
_RIGHTS_CASES = pytest.mark.parametrize(
    ("rights", "rows", "members"), _RIGHTS.values(), ids=_RIGHTS
)


@pytest.mark.asyncio
@_STORED
@_RIGHTS_CASES
async def test_a_graph_reads_the_view_by_its_registered_names(
    engine, serve, stored, rights, rows, members
):
    serve(stored=stored, **rights)
    pattern = "(l IS legacy) COLUMNS (l.id, l.cno, l.seq_no, l.region, l.name)"
    names = ["id", "cno", "seq_no", "region", "name"]
    assert await _answer(engine, _graph(pattern)) == (names, rows)
    pattern = "(l IS legacy WHERE l.seq_no > 2) COLUMNS (l.name)"
    assert set((await _answer(engine, _graph(pattern)))[1]) == {(r[4],) for r in rows if r[2] > 2}


@pytest.mark.asyncio
@_STORED
@_RIGHTS_CASES
async def test_a_stored_name_no_column_is_registered_by_is_no_property(
    engine, serve, stored, rights, rows, members
):
    serve(stored=stored, **rights)
    with pytest.raises(GraphTableRefused, match="l has no property key"):
        await _answer(engine, _graph("(l IS legacy) COLUMNS (l.key)"))


@pytest.mark.asyncio
@_STORED
@_RIGHTS_CASES
async def test_a_class_of_the_view_holds_the_same_rows_read_alone_and_at_an_edge(
    engine, serve, stored, rights, rows, members
):
    serve(stored=stored, **rights)
    _names, alone = await _answer(engine, "SELECT number, called FROM ontology.party")
    assert {row for row in alone if row != (None, None)} == members
    for edge in ("legacy_of", "cno_of"):
        pattern = f"(n IS party)<-[IS {edge}]-(o IS orders) COLUMNS (n.number, n.called)"
        _names, met = await _answer(engine, _graph(pattern))
        assert set(met) == {row for row in members if row[0] < 3}  # 3 placed no order


@pytest.mark.asyncio
@_STORED
@_RIGHTS_CASES
async def test_a_class_read_by_no_edge_gives_the_same_rows_in_a_pattern(
    engine, serve, stored, rights, rows, members
):
    serve(stored=stored, **rights)
    alone = await _answer(engine, "SELECT number, called FROM ontology.party")
    met = await _answer(engine, _graph("(n IS party) COLUMNS (n.number, n.called)"))
    assert met == alone
    assert {row for row in met[1] if row != (None, None)} == members


@pytest.mark.asyncio
async def test_a_class_rule_compares_a_masked_column_with_another(engine, serve):
    serve(rules={PARTY: "called = place"}, masks=_mask("name"), properties=_PLACED)
    assert (await _answer(engine, "SELECT called, place FROM ontology.party"))[1] == []


@pytest.mark.asyncio
@_STORED
@_RIGHTS_CASES
async def test_an_edge_joins_the_view_by_either_key(engine, serve, stored, rights, rows, members):
    serve(stored=stored, **rights)
    placed = [(100, 1), (101, 1), (102, 2)]
    kept = [pair for pair in placed if pair[1] in {row[0] for row in rows}]
    for edge in ("legacy_of", "cno_of"):
        pattern = f"(o IS orders)-[IS {edge}]->(l IS legacy) COLUMNS (o.id, l.id AS of)"
        assert (await _answer(engine, _graph(pattern)))[1] == kept


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [None, "called <> 3"])
async def test_a_view_of_the_view_reads_the_column_it_was_lowered_to(engine, serve, rule):
    """Its names are resolved once, when the model is built: ``seq_no`` to the stored ``id``."""
    serve(
        above="SELECT cno AS number, seq_no AS called FROM sales.legacy",
        rules={ABOVE: rule} if rule else None,
    )
    expected = [(1, 2), (2, 3), (3, 4)]
    _names, rows = await _answer(engine, "SELECT number, called FROM sales.above")
    assert rows == [row for row in expected if rule is None or row[1] != 3]


@pytest.mark.asyncio
async def test_a_rule_on_a_class_reads_the_column_its_property_is_bound_to(engine, serve):
    serve(properties={"seq": [(LEGACY, "id")]}, rules={PARTY: "seq <> 3"})
    _names, rows = await _answer(engine, "SELECT seq FROM ontology.party")
    assert {row for row in rows if row != (None,)} == {(2,), (4,)}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "names", "rows"),
    [
        ("SELECT key, cno, name FROM sales.legacy", ["key", "cno", "name"], None),
        (
            "SELECT c.name FROM sales.customers c WHERE c.id IN (SELECT id FROM sales.legacy)",
            ["name"],
            [("Bo",), ("Cy",)],
        ),
        (
            "SELECT key, total FROM sales.legacy, sales.orders WHERE cno = customer_id",
            ["key", "total"],
            "joined",
        ),
        ("SELECT CNO, NAME FROM sales.legacy", ["cno", "name"], None),
    ],
    ids=["its columns", "in a condition", "beside another table", "unquoted capitals"],
)
async def test_a_statement_reads_the_view_by_the_names_its_sql_gives(
    engine, serve, sql, names, rows
):
    serve(capabilities=("full_results", "ignore_relationships"))
    answered = await _answer(engine, sql)
    assert answered[0] == names
    if rows == "joined":
        assert [row[0] for row in answered[1]] == [1, 1, 2]
    elif rows is None:
        assert [row[-1] for row in answered[1]] == ["Ada", "Bo", "Cy"]
    else:
        assert answered[1] == rows


@pytest.mark.asyncio
async def test_an_expression_its_sql_does_not_name_is_no_matter_to_a_read_of_another(engine, serve):
    serve(above="SELECT id AS number, upper(name) FROM sales.customers")
    assert (await _answer(engine, "SELECT number FROM sales.above"))[1] == [(1,), (2,), (3,)]
    assert len((await _answer(engine, "SELECT * FROM sales.above"))[1]) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("own_rule", [False, True], ids=["read whole", "a rule on it"])
async def test_a_base_column_not_served_leaves_the_rest_of_the_view(engine, serve, own_rule):
    rules = {LEGACY: "cno < 3"} if own_rule else None
    serve(
        rules=rules,
        hidden={CUSTOMERS: {"region"}},
        body=_STAR,
    )
    expected = [(1,), (2,)] if own_rule else [(1,), (2,), (3,)]
    if not own_rule:
        assert (await _answer(engine, "SELECT cno FROM sales.legacy"))[1] == expected
    pattern = "(l IS legacy) COLUMNS (l.id)"
    assert (await _answer(engine, _graph(pattern)))[1] == expected


@pytest.mark.asyncio
@_STORED
async def test_a_column_not_served_is_in_no_read_of_the_view(engine, serve, stored):
    serve(stored=stored, rules={PARTY: "called <> 'Bo'"}, hidden={LEGACY: {"region"}})
    pattern = "(l IS legacy) COLUMNS (l.id, l.cno, l.seq_no, l.region)"
    assert (await _answer(engine, _graph(pattern)))[1] == [row[:4] for row in _WHOLE]
    with pytest.raises(GraphTableRefused, match="l has no property name"):
        await _answer(engine, _graph("(l IS legacy) COLUMNS (l.name)"))
    _names, alone = await _answer(engine, "SELECT number, called FROM ontology.party")
    assert set(alone) == {(1, "Ada"), (3, "Cy")}
    pattern = "(n IS party)<-[IS legacy_of]-(o IS orders) COLUMNS (n.called)"
    assert set((await _answer(engine, _graph(pattern)))[1]) == {("Ada",)}


@pytest.mark.asyncio
@_STORED
async def test_a_rule_on_a_property_not_served_keeps_no_row(engine, serve, stored):
    serve(stored=stored, rules={PARTY: "called <> 'Bo'"}, hidden={LEGACY: {"name"}})
    _names, alone = await _answer(engine, "SELECT number FROM ontology.party")
    assert alone == []
    pattern = "(n IS party)<-[IS legacy_of]-(o IS orders) COLUMNS (n.number)"
    assert (await _answer(engine, _graph(pattern)))[1] == []


@pytest.mark.asyncio
@_STORED
async def test_a_rule_naming_no_column_of_the_class_is_refused_in_words(serve, stored, engine):
    serve(stored=stored, rules={PARTY: "nope <> 2"})
    pattern = "(n IS party)<-[IS legacy_of]-(o IS orders) COLUMNS (n.number)"
    with pytest.raises(PermissionError, match="'ontology.party' cannot be read: its row rule"):
        await _answer(engine, _graph(pattern))


@pytest.mark.asyncio
@_STORED
async def test_the_view_is_still_joined_by_a_relationship_alone(engine, serve, stored):
    serve(stored=stored)
    sql = "SELECT o.id FROM sales.orders o JOIN sales.legacy l ON o.customer_id = l.id"
    with pytest.raises(GovernanceRefused, match="V002"):
        await _answer(engine, sql)


@pytest.mark.asyncio
async def test_a_class_reads_a_table_by_its_registered_names(engine, monkeypatch):
    crossed = [
        ("id", "integer", None),
        ("name", "varchar", "region"),
        ("region", "varchar", "name"),
    ]
    source, domain, name, _columns, rows = _TABLES[CUSTOMERS]
    tables = {**_TABLES, CUSTOMERS: (source, domain, name, crossed, rows)}
    monkeypatch.setattr(model, "TABLES", tables)
    monkeypatch.setattr(app_mod, "state", model.state(rules={PARTY: "name <> 'Bo'"}))
    _names, alone = await _answer(engine, "SELECT name FROM ontology.party")
    assert {row[0] for row in alone} == {"Ada", "Cy", "Di", "Ed", "Fay"}


@pytest.mark.asyncio
async def test_a_registered_column_its_sql_does_not_give_fails_only_a_read_of_it(engine, serve):
    serve(above="SELECT cno AS number FROM sales.legacy")
    assert await _answer(engine, "SELECT number FROM sales.above") == (
        ["number"],
        [(1,), (2,), (3,)],
    )
    with pytest.raises(duckdb.BinderException, match="called"):
        await _answer(engine, "SELECT called FROM sales.above")


@pytest.mark.asyncio
@pytest.mark.parametrize("own_rule", [None, "cno < 3"])
async def test_a_pattern_that_reads_no_column_of_the_view_finds_its_rows(engine, serve, own_rule):
    serve(
        rules={LEGACY: own_rule} if own_rule else None, hidden={CUSTOMERS: {"region"}}, body=_STAR
    )
    rows = (await _answer(engine, _graph("(l IS legacy) COLUMNS (1 AS one)")))[1]
    assert rows == [(1,)] * (2 if own_rule else 3)


@pytest.mark.parametrize("column", ["id", "seq_no", "region", "cno"])
def test_a_definition_keeps_no_name_two_columns_have(serve, column):
    """Kept as text, ``id`` would be read as the column stored under it, which is another."""
    from provisa.api.rest.cypher_exec import _build_label_map

    st = serve()
    ctx = st.contexts[ROLE]
    said = _graph(f"(l IS legacy) COLUMNS (l.{column} AS x)")
    model = (_build_label_map(ctx, ROLE, st), ctx, st.class_tables.values())
    declared = pgq.for_author(st, ["*"], ctx)
    if column == "cno":
        assert "GRAPH_TABLE" not in pgq.plain_definition(said, *model, declared)
    else:
        with pytest.raises(GraphTableRefused, match=f"the column {column} of legacy"):
            pgq.plain_definition(said, *model, declared)
