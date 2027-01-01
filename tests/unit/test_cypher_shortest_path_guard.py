# Copyright (c) 2026 Kenneth Stott
# Canary: b3532371-7471-4bf4-b783-6413837c6e22
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-603: every form shortestPath and allShortestPaths are written in passes the relationship
guard as it stands: the searches by length and the recursive walk, its choice for each pair of ends
and its refusal of a path back to where it started."""

# Requirements: REQ-603, REQ-348

import itertools
import sys

import pytest
import sqlglot

from provisa.compiler import join_guard
from provisa.compiler.sql_gen import CompilationContext, JoinMeta
from provisa.compiler.sql_validator import registered_joins, tables_outside_relationships
from provisa.compiler.stage2 import GovernanceContext, apply_governance
from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile
from tests.unit.test_join_guard import _meta

pytestmark = pytest.mark.unit

_COLUMNS = {1: ["id", "name", "boss_id", "dept_id"], 2: ["id", "name", "head_id"]}


def _model() -> tuple[CompilationContext, GovernanceContext, CypherLabelMap]:
    """Staff have a boss of their own table and a department, which one of them heads."""
    staff, depts = _meta(1, "staff"), _meta(2, "depts")

    def join(column: str, target) -> JoinMeta:
        return JoinMeta(
            source_column=column,
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=target,
            cardinality="many-to-one",
        )

    ctx = CompilationContext()
    ctx.tables = {"staff": staff, "depts": depts}
    ctx.joins = {
        ("Staff", "boss"): join("boss_id", staff),
        ("Staff", "dept"): join("dept_id", depts),
        ("Depts", "head"): join("head_id", staff),
    }
    gov = GovernanceContext()
    names = {"staff": 1, "depts": 2}
    gov.table_map = {
        f"{prefix}{name}": i
        for prefix in ("", "public.", "pg.public.")
        for name, i in names.items()
    }
    gov.all_columns = {t: [(c, "integer") for c in held] for t, held in _COLUMNS.items()}

    def node(label: str, table_id: int, table: str) -> NodeMapping:
        return NodeMapping(
            label=label,
            type_name=label,
            domain_label=None,
            table_label=label,
            table_id=table_id,
            source_id="pg",
            id_column="id",
            pk_columns=["id"],
            catalog_name="pg",
            schema_name="public",
            table_name=table,
            properties={c: c for c in _COLUMNS[table_id]},
        )

    rels = {
        kind: RelationshipMapping(
            rel_type=kind,
            source_label=source,
            target_label=target,
            join_source_column=column,
            join_target_column="id",
            field_name=kind.lower(),
        )
        for kind, source, target, column in (
            ("BOSS", "Staff", "Staff", "boss_id"),
            ("WORKS_IN", "Staff", "Depts", "dept_id"),
            ("HEADED_BY", "Depts", "Staff", "head_id"),
        )
    }
    nodes = {"Staff": node("Staff", 1, "staff"), "Depts": node("Depts", 2, "depts")}
    lm = CypherLabelMap(
        nodes=nodes, relationships=rels, aliases={kind: [rel] for kind, rel in rels.items()}
    )
    return ctx, gov, lm


def _guard(tree, ctx: CompilationContext, gov: GovernanceContext) -> list[str]:
    """What the guard refuses, each table's primary key told as the server tells it."""
    return [
        v.message
        for v in tables_outside_relationships(
            tree,
            gov,
            registered_joins(ctx),
            {m.table_id: m for m in ctx.tables.values()},
            primary_keys={t: frozenset({"id"}) for t in _COLUMNS},
        )
    ]


@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize("returned", ["length(p) AS hops", "p"])
@pytest.mark.parametrize(
    ("pattern", "where"),
    [
        *itertools.product(
            [
                "(a:Staff)-[:BOSS*..3]->(b:Staff)",
                "(a:Staff)<-[:BOSS*..3]-(b:Staff)",
                "(a:Staff)-[:BOSS*..3]-(b:Staff)",
                "(a:Staff)-[:BOSS*]->(b:Staff)",
                "(a:Staff)-[:BOSS*0..3]->(b:Staff)",
                "(a:Staff)-[:BOSS*2..3]->(b:Staff)",
            ],
            ["", "WHERE a.id = 3", "WHERE b.id = 1", "WHERE a.id = 3 AND b.id = 1"],
        ),
        *itertools.product(
            ["(a:Staff)-[*..3]->(b:Staff)", "(a:Staff)-[*..3]->(b:Depts)"],
            ["WHERE a.id = 3", "WHERE b.id = 1", "WHERE a.id = 3 AND b.id = 1"],
        ),
        ("(:Staff)-[:BOSS*..3]->(b:Staff)", ""),
        ("(:Staff)-[:BOSS*..3]->(b:Staff)", "WHERE b.id = 1"),
        ("(:Staff)-[:BOSS*..3]->(:Staff)", ""),
    ],
)
def test_a_shortest_path_passes_the_relationship_guard(function, returned, pattern, where):
    ctx, gov, lm = _model()
    query = f"MATCH p = {function}({pattern}) {where} RETURN {returned}"
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert _guard(tree, ctx, gov) == [], tree.sql(dialect="postgres")


_BOSSES = "(a:Staff)-[:BOSS*..3]->(b:Staff)"


@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize("condition", ["length(p) >= 2", "length(p) = 1", "length(p) > 0"])
@pytest.mark.parametrize(
    "pattern",
    [
        _BOSSES,
        "(a:Staff {id: 3})-[:BOSS*..3]->(:Staff)",
        "(:Staff)-[:BOSS*..3]->(b:Staff {id: 1})",
        "(a:Staff {id: 3})-[:BOSS*]->(b:Staff {id: 1})",
    ],
)
def test_a_condition_on_a_paths_length_passes_the_relationship_guard(function, condition, pattern):
    """REQ-348: a path's length is the count its walk keeps, a number and no column of a table."""
    ctx, gov, lm = _model()
    query = f"MATCH p = {function}({pattern}) WHERE {condition} RETURN length(p) AS hops"
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert _guard(tree, ctx, gov) == [], tree.sql(dialect="postgres")


@pytest.mark.parametrize("path", [f"shortestPath({_BOSSES})", f"allShortestPaths({_BOSSES})"])
@pytest.mark.parametrize(
    "condition",
    [
        "a.dept_id = b.dept_id",
        "length(p) >= 1 AND a.dept_id = b.dept_id",
        "length(p) = 2 OR a.name = b.name",
        "a.dept_id + length(p) = b.dept_id",
    ],
)
def test_a_paths_length_lets_no_other_match_of_its_ends_through(path, condition):
    ctx, gov, lm = _model()
    query = f"MATCH p = {path} WHERE {condition} RETURN length(p) AS hops"
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert _guard(tree, ctx, gov) != [], tree.sql(dialect="postgres")


def test_a_paths_length_relates_no_other_table():
    ctx, gov, lm = _model()
    query = (
        f"MATCH p = shortestPath({_BOSSES}) WITH length(p) AS n, a "
        "MATCH (c:Depts) WHERE c.id = n RETURN c.name, a.name"
    )
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert _guard(tree, ctx, gov) != [], tree.sql(dialect="postgres")


def _traced(monkeypatch, query: str) -> int:
    """How many columns the guard traces to their tables for ``query``, which it accepts."""
    ctx, gov, lm = _model()
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert "RECURSIVE" not in tree.sql(dialect="postgres")
    traced = 0
    trace = join_guard._Resolver._resolve

    def counted(self, *args):
        nonlocal traced
        traced += 1
        return trace(self, *args)

    with monkeypatch.context() as patched:
        patched.setattr(join_guard._Resolver, "_resolve", counted)
        assert _guard(tree, ctx, gov) == []
    return traced


@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize("returned", ["length(p)", "p"])
@pytest.mark.parametrize("ends", ["a.id = 3", "b.id = 1", "a.id = 3 AND b.id = 1"])
def test_a_longer_search_is_checked_in_proportion_to_its_steps(
    monkeypatch, function, returned, ends
):
    """Each step reads every one before it: tracing a column back by each way through them took
    twice as long for each hop, 17 seconds at 12. A search's reads grow by the square of its hops,
    so twice the hops is four times the columns, and never the ways through them."""
    query = (
        f"MATCH p = {function}((a:Staff)-[:BOSS*..{{}}]-(b:Staff)) WHERE {ends} RETURN {returned}"
    )
    six, twelve = (_traced(monkeypatch, query.format(hops)) for hops in (6, 12))
    assert twelve <= 5 * six


@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
def test_the_ways_a_search_may_branch_are_not_told_apart(monkeypatch, function):
    """Each step of a search written either way is a union of two, and the check that its tables
    are connected told the two apart by the instance each holds: 2 ** steps of them from one end,
    694 combinations at 8 hops and 8598 at 16. Alike from beyond, they are one: twice the hops is
    at most four times the combinations, as the reads are."""

    def combined(hops: int) -> int:
        ctx, gov, lm = _model()
        query = (
            f"MATCH p = {function}((a:Staff)-[:BOSS*..{hops}]-(b:Staff)) "
            "WHERE a.id = 3 AND b.id = 1 RETURN length(p)"
        )
        tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
        count = 0
        join = join_guard._Pieces._join

        def counted(self, *args):
            nonlocal count
            count += 1
            return join(self, *args)

        with monkeypatch.context() as patched:
            patched.setattr(join_guard._Pieces, "_join", counted)
            assert _guard(tree, ctx, gov) == []
        return count

    eight, sixteen = combined(8), combined(16)
    assert sixteen <= 4 * eight


def test_two_pieces_alike_from_beyond_are_not_taken_for_one():
    """REQ-603: two tables each related to a third alone are connected only where it is read. In
    the branch without it they are a product, which a check that took the one for the other, as
    both are related to the same table beyond, would let through."""
    first, second, third = 1, 2, 3
    resolver = join_guard._Resolver(sqlglot.exp.select("1"), lambda _t: None, lambda _i: set())
    both = resolver.all_of([resolver.one(frozenset({i})) for i in (first, second)])
    read, absent = resolver.one(frozenset({third})), resolver.one(frozenset())

    def connected(*branches) -> bool:
        pieces = join_guard._Pieces(
            {first, second, third},
            {frozenset({first, third}), frozenset({second, third})},
            set(),
            resolver.shared,
            views=frozenset({first, second}),
        )
        return pieces.connected(resolver.all_of([both, resolver.any_of(list(branches))]))

    assert connected(read)
    assert not connected(read, absent)


def _compile_calls(query: str) -> int:
    """How many Python functions run to compile ``query``: written as SQL, held to the
    relationships, governed, and written for its engine."""
    ctx, gov, lm = _model()
    calls = 0

    def counted(_frame, event, _arg):
        nonlocal calls
        calls += event == "call"

    held = sys.getprofile()
    sys.setprofile(counted)
    try:
        tree, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
        refused = _guard(tree, ctx, gov)
        written = apply_graph_rewrites(tree, graph_vars, lm).sql(dialect="postgres")
        governed = apply_governance(sqlglot.parse_one(written, read="postgres"), gov)
        transpile(governed, "postgres", generated=True)
    finally:
        sys.setprofile(held)
    assert refused == []
    return calls


@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize(("ends", "hops"), [("a.id = 3", 5), ("a.id = 3 AND b.id = 1", 8)])
def test_the_whole_compile_of_a_longer_search_follows_its_steps(function, ends, hops):
    """Every stage, in calls and not seconds: twice the hops is no more than the reads grow by,
    near the longest search by length, and a limit past it is the recursive walk's, whatever it is."""
    query = (
        f"MATCH p = {function}((a:Staff)-[:BOSS*..{{}}]-(b:Staff)) WHERE {ends} RETURN length(p)"
    )
    _compile_calls(query.format(2))  # what the process keeps from its first compile
    once, twice, walk = (_compile_calls(query.format(n)) for n in (hops, 2 * hops, 5000))
    assert twice <= 5 * once
    assert walk <= twice
