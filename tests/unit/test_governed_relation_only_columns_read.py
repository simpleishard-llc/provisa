# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c9a71-2b4f-4d83-9c16-7a3f8e52d0b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governed relation is built from the columns its statement reads (REQ-2403).

The relation built whole and pruned at the end is the reference: a statement is refused either way
or neither, and reads the same computed columns. The text is not always the same. The closing prune
counts an unqualified name inside another relation's chain, so a relation built whole can keep a
column only such a chain names; one built from what its statement reads does not have it, and where
nothing else is read keeps its first column instead. The statements compared by text here are ones
where that does not arise."""

# Requirements: REQ-2403, REQ-039

from __future__ import annotations

import itertools

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import stage2
from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads, as_rule
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.view_expand import VIEW_MARK
from provisa.fakes import digest as digest_mod
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import router
from provisa.transpiler.computed_pushdown import computed_reads
from tests.sql_text import apply_governance
from tests.unit.test_governed_path_columns import _TID as _PATH_TID
from tests.unit.test_governed_path_columns import _gov as _path_gov
from tests.unit.test_governed_relation_source_name import _chain

_WIDE = 300


def _wide(width: int) -> GovernanceContext:
    """Table ``t`` of ``width`` columns, every one masked."""
    gov = GovernanceContext()
    gov.table_map = {"s.t": 1}
    gov.all_columns = {1: [(f"c{i}", "integer") for i in range(width)]}
    gov.masking_rules = {
        (1, f"c{i}"): (MaskingRule(mask_type=MaskType.constant, value=str(i)), "integer")
        for i in range(width)
    }
    return gov


def _masks_built(monkeypatch, sql: str, width: int) -> int:
    built = []
    real = stage2.mask_expression

    def counted(*args):
        built.append(args)
        return real(*args)

    with monkeypatch.context() as patch:
        patch.setattr(stage2, "mask_expression", counted)
        apply_governance(sql, _wide(width))
    return len(built)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c1, c2 FROM s.t",
        "SELECT a.c1 FROM s.t a WHERE a.c2 > 1",
        "SELECT a.c1, b.c2 FROM s.t a JOIN s.t b USING (c3)",
        "WITH x AS (SELECT c1 FROM s.t) SELECT * FROM x",
        "SELECT count(*) FROM s.t",
    ],
)
def test_the_columns_built_do_not_grow_with_the_table(monkeypatch, sql):
    built = _masks_built(monkeypatch, sql, _WIDE)
    assert built == _masks_built(monkeypatch, sql, 10)
    assert built <= 6


@pytest.mark.parametrize(
    "sql", ["SELECT * FROM s.t", "SELECT a.* FROM s.t a", "SELECT a FROM s.t a"]
)
def test_a_star_or_a_whole_row_builds_every_column(monkeypatch, sql):
    assert _masks_built(monkeypatch, sql, _WIDE) == _WIDE


def test_a_copy_of_a_governed_statement_copies_no_relations_columns():
    """Every stage after governance copies the statement; a relation knows its table's every column."""
    governed = stage2.governed_tree(
        sqlglot.parse_one("SELECT a.c1 FROM s.t a", read="postgres"), _wide(_WIDE)
    )

    def relations(tree) -> list:
        return [r for s in tree.find_all(exp.Subquery) if (r := stage2._relation(s)) is not None]

    (held,) = relations(governed)
    (copied,) = relations(governed.copy())
    assert copied is held


# -- the same statement as the relation built whole ---------------------------------------------------


def _gov() -> GovernanceContext:
    """``emp``: a published name, a mixed-case column, a mask, a hidden column, a hidden join key,
    a computed column and one computed from a hidden input, a parameter, a row rule. ``dept``: no
    rule at all."""
    gov = GovernanceContext()
    gov.table_map = {"s.emp": 1, "emp": 1, "s.dept": 2, "dept": 2}
    gov.all_columns = {
        1: [
            ("id", "integer"),
            ("full_name", "varchar"),
            ("HomeCity", "varchar"),
            ("salary", "numeric"),
            ("bonus", "numeric"),
            ("dept_id", "integer"),
            ("ssn", "varchar"),
            ("region", "varchar"),
        ],
        2: [("id", "integer"), ("title", "varchar"), ("budget", "numeric"), ("region", "varchar")],
    }
    gov.visible_columns = {
        1: frozenset(
            {"id", "full_name", "HomeCity", "salary", "bonus", "region", "pay", "tag", "_nf_q"}
        ),
        2: None,
    }
    gov.published = {1: {"displayname": "full_name"}}
    gov.published_name = {(1, "full_name"): "displayName"}
    gov.masking_rules = {
        (1, "salary"): (MaskingRule(mask_type=MaskType.constant, value="0"), "numeric")
    }
    gov.rls_rules = {1: "region = 'east'"}
    gov.join_keys = {(1, 2, "dept_id", "id"), (2, 1, "id", "dept_id")}
    gov.parameter_columns = {1: [("_nf_q", "varchar")]}
    gov.computed_columns = {
        1: [
            ("pay", sqlglot.parse_one("salary + bonus", read="postgres")),
            ("tag", sqlglot.parse_one("ssn || 'x'", read="postgres")),
        ]
    }
    return gov


#: ``<mark>`` stands for the view mark, which each process draws anew.
_STATEMENTS = [
    "SELECT id FROM s.emp",
    "SELECT id, salary FROM s.emp WHERE bonus > 3 ORDER BY region",
    "SELECT displayName FROM s.emp",
    'SELECT "displayName", full_name FROM s.emp e',
    "SELECT DISPLAYNAME, E.ID FROM s.emp E",
    'SELECT "HomeCity" FROM s.emp',
    "SELECT homecity, HomeCity FROM s.emp",
    'SELECT "ID" FROM s.emp',
    "SELECT * FROM s.emp",
    "SELECT e.* FROM s.emp e",
    "SELECT e FROM s.emp e",
    "SELECT row_to_json(e) FROM s.emp e",
    "SELECT to_jsonb(e.*) FROM s.emp e",
    "SELECT count(*) FROM s.emp",
    "SELECT 1 FROM s.dept",
    "SELECT a.x, a.y FROM s.dept AS a(x, y)",
    "SELECT a.budget FROM s.dept AS a(x, y)",
    "SELECT a.x FROM s.dept AS a(x, y, z, w, v)",
    "SELECT d.title FROM s.dept d JOIN s.emp e USING (region)",
    "SELECT d.title FROM s.dept d NATURAL JOIN s.emp e",
    "SELECT e.id, d.title FROM s.emp e JOIN s.dept d ON e.dept_id = d.id",
    "SELECT e.*, d.title FROM s.emp e JOIN s.dept d ON e.dept_id = d.id",
    "SELECT e, d.title FROM s.emp e JOIN s.dept d ON e.dept_id = d.id",
    "SELECT d.title, (SELECT max(salary) FROM s.emp WHERE region = d.region) FROM s.dept d",
    "SELECT title FROM s.dept d WHERE EXISTS (SELECT 1 FROM s.emp e WHERE e.id = budget)",
    "WITH x AS (SELECT id, salary FROM s.emp) SELECT * FROM x",
    "SELECT id FROM s.emp UNION ALL SELECT id FROM s.dept",
    "SELECT q.region FROM (SELECT * FROM s.emp) q",
    "SELECT title FROM s.dept, LATERAL (SELECT bonus FROM s.emp WHERE id = dept.id) l",
    "SELECT region, sum(salary) FROM s.emp GROUP BY region HAVING max(bonus) > 1",
    "SELECT pay FROM s.emp",
    "SELECT tag FROM s.emp",
    "SELECT id FROM s.emp WHERE _nf_q = 'a'",
    "SELECT ssn FROM s.emp",
    "SELECT id FROM s.emp WHERE ssn = '1'",
    "SELECT nothing FROM s.emp",
    "SELECT s.emp.id FROM s.emp",
    'SELECT * FROM (SELECT id, ssn FROM s.emp WHERE dept_id = 3) AS "<mark>v"',
    'SELECT * FROM (SELECT ssn FROM s.emp) AS "<mark>v"',
    'SELECT * FROM (SELECT tag, pay FROM s.emp) AS "<mark>v"',
    'SELECT * FROM (SELECT * FROM s.emp) AS "<mark>v"',
    "UPDATE s.emp SET bonus = 1 WHERE id = 1",
]


def _outcome(sql: str, gov: GovernanceContext) -> tuple[str, str]:
    try:
        return "governed", apply_governance(sql.replace("<mark>", VIEW_MARK), gov)
    except (PermissionError, ValueError) as refused:
        return type(refused).__name__, str(refused)


def _built_whole(monkeypatch, sql: str, gov: GovernanceContext) -> tuple[str, str]:
    with monkeypatch.context() as patch:
        patch.setattr(stage2, "_columns_read", lambda *_args: None)
        return _outcome(sql, gov)


@pytest.mark.parametrize("sql", _STATEMENTS)
def test_the_governed_statement_is_the_one_built_whole(monkeypatch, sql):
    assert _outcome(sql, _gov()) == _built_whole(monkeypatch, sql, _gov())


def test_the_statements_are_governed_and_refused_as_meant():
    refused = {s for s in _STATEMENTS if _outcome(s, _gov())[0] != "governed"}
    assert {"SELECT ssn FROM s.emp", "SELECT a.x FROM s.dept AS a(x, y, z, w, v)"} <= refused
    assert len(refused) < len(_STATEMENTS) / 3
    pay = apply_governance("SELECT pay FROM s.emp", _gov())
    assert '"_provisa_source"."bonus"' in pay and '"salary"' not in pay


@pytest.mark.parametrize("levels", [("kept",), ("members",), ("kept", "members")])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT fare FROM s.trips",
        "SELECT id FROM s.trips t WHERE t.fare > 1",
        "SELECT * FROM s.trips",
        "SELECT count(*) FROM s.trips",
    ],
)
def test_a_relation_read_through_a_chain_is_the_one_built_whole(monkeypatch, levels, sql):
    assert _outcome(sql, _chain(*levels)) == _built_whole(monkeypatch, sql, _chain(*levels))


@pytest.mark.parametrize("sql", ["SELECT city FROM db.order_docs", "SELECT * FROM db.order_docs"])
@pytest.mark.parametrize("path", [False, True])
@pytest.mark.parametrize("fakes", [None, {"city": "city()"}])
def test_faked_and_stored_path_columns_are_as_built_whole(monkeypatch, sql, path, fakes):
    monkeypatch.setattr(digest_mod, "_key", b"k" * 32)

    def gov() -> GovernanceContext:
        held = _path_gov(fakes=fakes)
        if path:
            held.stored_paths = {_PATH_TID: {"city": ("status", ["address", "city"])}}
        return held

    kind, text = _outcome(sql, gov())
    assert kind == "governed", text
    assert (kind, text) == _built_whole(monkeypatch, sql, gov())


# -- an alias that is also a column's name -------------------------------------------------------------


def _member_gov(*, kept: bool = False) -> GovernanceContext:
    """``emp`` and ``dept`` of :func:`_gov`, both read under member rules, whose chains name
    ``region`` unqualified. ``part`` is a computed column SQL Server cannot write."""
    gov = _gov()
    gov.visible_columns = {1: None, 2: None}
    gov.masking_rules = {}
    gov.join_keys = set()
    gov.rls_rules = {tid: as_rule("region = 'east' OR region = 'west'") for tid in (1, 2)}
    flags = (as_rule("region = 'east'"), as_rule("region = 'west'"))
    gov.member_reads = {}
    for tid, second in ((1, "ssn"), (2, "title")):
        columns = {name: ((PLAIN, None, dtype),) * 2 for name, dtype in gov.all_columns[tid]}
        columns[second] = ((PLAIN, None, "varchar"), (HIDDEN, None, "varchar"))
        gov.member_reads[tid] = MemberReads(flags=flags, columns=columns)
    gov.computed_columns = {
        1: [("part", sqlglot.parse_one("split_part(full_name, 'a', 1)", read="postgres"))]
    }
    if kept:
        gov.kept = {1: (("s", "emp_log"), ["id"])}
    return gov


def _computed(text: str) -> list[str]:
    tree = sqlglot.parse_one(text, read="postgres")
    return sorted(read.name for read in computed_reads(text, tree))


def test_an_unread_computed_column_does_not_move_a_read_off_its_source():
    """``region`` is the alias and a column of ``emp`` the statement does not read, so the
    relation does not project it; the ``region`` in ``dept``'s member rules reads no whole row."""
    text = apply_governance(
        "SELECT region.id, x.* FROM s.emp region JOIN s.dept x ON x.id = region.dept_id",
        _member_gov(),
    )
    assert _computed(text) == []
    decision = router.decide_route(
        {"s1"},
        {"s1": "sqlserver"},
        {"s1": "tsql"},
        statement=text,
        tree=sqlglot.parse_one(text, read="postgres"),
        operator_floor={},
    )
    assert decision.route is router.Route.DIRECT, decision.reason


#: The first relation's alias: a plain one, then names of its own columns, registered, published
#: under another name, and computed.
_ALIASES = ("a", "region", "salary", "displayName", "part")
_OTHERS = ("s.dept x", "s.emp x", "(SELECT * FROM s.dept) x", "(SELECT id, region FROM s.emp) x")
_SELECTS = (
    "{a}.id",
    "{a}.id, x.*",
    "{a}.*",
    "{a}",
    "{a}.part",
    "part, x.id",
    "x.region",
    "count(*)",
)
_WHERES = ("", " WHERE {a}.salary > 1")


def _generated() -> list[str]:
    return [
        f"SELECT {select} FROM s.emp {{a}} JOIN {other} ON x.id = {{a}}.dept_id{where}".format(a=a)
        for a, other, select, where in itertools.product(_ALIASES, _OTHERS, _SELECTS, _WHERES)
    ]


@pytest.mark.parametrize("kept", [False, True])
def test_the_computed_columns_read_are_those_of_the_relation_built_whole(monkeypatch, kept):
    gov = _member_gov(kept=kept)
    differing = []
    seen = set()
    for sql in _generated():
        kind, text = _outcome(sql, gov)
        whole_kind, whole_text = _built_whole(monkeypatch, sql, gov)
        if kind != "governed" or whole_kind != "governed":
            assert (kind, text) == (whole_kind, whole_text), sql
            continue
        read, whole = _computed(text), _computed(whole_text)
        seen.add(tuple(whole))
        if read != whole:
            differing.append((sql, read, whole))
    assert not differing, (len(differing), differing[:3])
    assert {(), ("part",)} <= seen


# -- a list beside other aggregates ---------------------------------------------------------------------


def test_a_capped_list_beside_an_aggregate_over_a_join_answers_the_same(monkeypatch):
    """The cap carries each joined relation's columns into the source it numbers: those built.
    A number masked by a constant reads as NULL (REQ-2131)."""
    sql = (
        "SELECT d.title, count(*), max(budget), array_agg(e.salary), array_agg(e.bonus)"
        " FROM s.dept d JOIN s.emp e ON e.region = d.region GROUP BY d.title ORDER BY 1"
    )

    def governed(outcome) -> str:
        gov = _gov()
        gov.limit_ceiling = 2
        kind, text = outcome(sql, gov)
        assert kind == "governed", text
        return text

    con = duckdb.connect()
    con.execute("CREATE SCHEMA s")
    con.execute(
        'CREATE TABLE s.emp (id INT, full_name VARCHAR, "HomeCity" VARCHAR, salary DOUBLE,'
        " bonus DOUBLE, dept_id INT, ssn VARCHAR, region VARCHAR)"
    )
    con.execute("CREATE TABLE s.dept (id INT, title VARCHAR, budget DOUBLE, region VARCHAR)")
    con.execute(
        "INSERT INTO s.emp SELECT i, 'n', 'c', 900 + i, 5, 1, 'secret', 'east' FROM range(4) r(i)"
    )
    con.execute("INSERT INTO s.dept VALUES (1, 'ops', 10, 'east'), (2, 'hr', 20, 'west')")

    def rows(text: str) -> list[tuple]:
        return con.execute(sqlglot.transpile(text, read="postgres", write="duckdb")[0]).fetchall()

    read = governed(_outcome)
    whole = governed(lambda s, g: _built_whole(monkeypatch, s, g))
    assert rows(read) == rows(whole) == [("ops", 4, 10.0, [None, None], [5.0, 5.0])]
    assert '"displayName"' in whole and '"displayName"' not in read
