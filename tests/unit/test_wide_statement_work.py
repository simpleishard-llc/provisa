# Copyright (c) 2026 Kenneth Stott
# Canary: 3d7c1f52-9a68-4e0b-b2c4-6f81d5a7e930
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The work of governing a wide statement grows as the statement does (REQ-1882, REQ-1877).

Counted, never timed: a statement of many UNION arms, or of many joins, is read a number of times
that does not grow with its width."""

# Requirements: REQ-1882, REQ-1877, REQ-603

from __future__ import annotations

import threading

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import cte_utils, sql_validator, stage2, walk_checks
from provisa.compiler.governed_relation import StatementReads
from provisa.compiler.prepared import _structure, shape_text
from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import ROLE


def _union(arms: int) -> str:
    return " UNION ALL ".join(
        f"SELECT c.id, c.name FROM sales.customers c WHERE c.id = {i:04d}" for i in range(arms)
    )


def _read(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def test_a_statement_s_shape_is_as_long_as_the_statement():
    """Eight times the arms, each nested in the next, is written in eight times the text."""
    small, large = (len(shape_text(_read(_union(arms)))) for arms in (16, 128))
    assert large <= 9 * small, (small, large)


@pytest.mark.parametrize(
    "one, other",
    [
        ("SELECT a FROM t", 'SELECT "a" FROM t'),
        ("SELECT 'a, b'", "SELECT 'a', 'b'"),
        ("SELECT 1", "SELECT '1'"),
        ("SELECT 'a  b'", "SELECT 'a b'"),
        ("SELECT 'a\n b'", "SELECT 'a\nb'"),
        ("SELECT a FROM t UNION SELECT a FROM u", "SELECT a FROM t UNION ALL SELECT a FROM u"),
        ("SELECT a FROM t ORDER BY a NULLS FIRST", "SELECT a FROM t ORDER BY a NULLS LAST"),
        ("SELECT (a + b) + c", "SELECT a + (b + c)"),
        ("SELECT a /* x */ FROM t", "SELECT a FROM t"),
        ("SELECT CAST(a AS INT)", "SELECT CAST(a AS TEXT)"),
    ],
)
def test_two_trees_are_never_written_alike(one, other):
    assert _structure(_read(one)) != _structure(_read(other))
    assert _structure(_read(one)) == _structure(_read(one))


def test_a_node_s_type_is_part_of_its_structure():
    plain, typed = _read("SELECT a FROM t"), _read("SELECT a FROM t")
    typed.find(exp.Column).type = exp.DataType.build("int")
    assert _structure(plain) != _structure(typed)


def _counted(monkeypatch, module, name: str) -> list[int]:
    """How often ``module.name`` is called from here on."""
    calls = [0]
    original = getattr(module, name)

    def counting(*args, **kwargs):
        calls[0] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, counting)
    return calls


def _calls(calls: list[int], run) -> int:
    before = calls[0]
    run()
    return calls[0] - before


def test_a_column_s_relations_are_looked_for_in_its_own_arm(monkeypatch):
    """Four times the arms looks in about four times the scopes: not, for each column, in every
    set operation its arm is nested in (sixteen times)."""
    calls = _counted(monkeypatch, cte_utils, "_in_scope")
    small, large = (
        _calls(calls, lambda arms=arms: StatementReads(_read(_union(arms)))) for arms in (16, 64)
    )
    assert large <= 5 * small, (small, large)


def test_a_column_in_an_arm_has_its_scopes_and_those_around_the_set_operation():
    tree = _read(
        "SELECT o.id FROM sales.orders o WHERE EXISTS ("
        "SELECT 1 FROM sales.a WHERE a.id = o.id UNION ALL SELECT 1 FROM sales.b WHERE b.id = o.id "
        "UNION ALL (SELECT 1 FROM sales.c WHERE c.id = o.id))"
    )
    for name in ("a", "b", "c"):
        column = next(c for c in tree.find_all(exp.Column) if c.table == name)
        around = [cte_utils.relation_name(r) for r in cte_utils.relations_around(column)]
        assert around == [name, "o"]
        assert [[i.alias_or_name for i in s.seen] for s in stage2._scopes(column)] == [
            [name],
            ["o"],
        ]


def _chain(joins: int) -> str:
    return "SELECT p0.id FROM hr.people p0 " + " ".join(
        f"JOIN hr.people p{i + 1} ON p{i}.manager_id = p{i + 1}.id" for i in range(joins)
    )


@pytest.fixture
def governance(monkeypatch):
    import provisa.api.app as app_mod
    from provisa.compiler.stage2 import build_governance_context

    state = model.state()
    monkeypatch.setattr(app_mod, "state", state)
    ctx = state.contexts[ROLE]
    return ctx, build_governance_context(
        ROLE, state.rls_contexts[ROLE], state.masking_rules, ctx, state.tables, state.roles[ROLE]
    )


def test_a_select_s_tables_are_not_read_for_each_of_its_columns(monkeypatch, governance):
    """A SELECT of many joins: its FROM is walked once for the pass, and for no column the role is
    served as it is."""
    _ctx, gov = governance
    calls = _counted(monkeypatch, stage2, "_get_tables_from_select")
    assert _calls(calls, lambda: stage2._approved_keys(_read(_chain(40)), gov)) == 1
    asked = _counted(monkeypatch, sql_validator, "approved_join_key")
    tree = _read(_chain(40))
    assert sql_validator._check_column_visibility(tree, gov) == []
    assert sql_validator._check_masked_in_predicate(tree, gov) == []
    assert asked[0] == 0


def test_a_condition_is_written_out_once_for_the_relationship_guard(monkeypatch, governance):
    ctx, gov = governance
    state = model.state()
    calls = _counted(monkeypatch, walk_checks, "compiled")
    found = sql_validator.validate_sql(_read(_chain(10)), ctx, gov, state.roles[ROLE], state.tables)
    assert [v.message for v in found] == []
    assert calls[0] == 10


def test_a_pattern_s_statement_is_not_copied_for_each_of_its_conditions(monkeypatch):
    """A MATCH of n hops holds a condition for every two of them; its statement is copied for each
    join at most."""
    from sqlglot.expressions import core

    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    state = model.state()
    graph = _build_label_map(state.contexts[ROLE], ROLE, state)
    copied = [0]
    original = core.Expression.__deepcopy__

    def counting(self, memo):
        copied[0] += isinstance(self, exp.Select) and len(self.args.get("joins") or []) > 1
        return original(self, memo)

    monkeypatch.setattr(core.Expression, "__deepcopy__", counting)

    def translated(hops: int) -> int:
        text = "MATCH (p0:People)" + "".join(
            f"-[:REPORTS_TO]->(p{i + 1}:People)" for i in range(hops)
        )
        return _calls(
            copied,
            lambda: cypher_to_sql(parse_cypher(f"{text} RETURN p0.id AS a", graph), graph, {}),
        )

    assert [translated(hops) <= hops for hops in (5, 15)] == [True, True]


@pytest.mark.parametrize("compiled", [False, True])
@pytest.mark.asyncio
async def test_a_statement_s_rules_are_checked_off_the_loop(monkeypatch, compiled):
    """REQ-1882: a wide statement's check takes seconds, and its loop serves other callers."""
    import provisa.api.app as app_mod
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.params import entry_statement
    from provisa.pgwire import _pipeline

    class Governed(Exception):
        """Governance ended; routing is not this test's."""

    async def routing(*_args, **_kwargs):
        raise Governed

    monkeypatch.setattr(app_mod, "state", model.state())
    monkeypatch.setattr(_pipeline, "_optimize_and_route", routing)
    threads: list[int] = []
    original = sql_validator.validate_sql

    def noting(*args, **kwargs):
        threads.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(sql_validator, "validate_sql", noting)
    text = "SELECT c.name FROM sales.customers c"
    with pytest.raises(Governed):
        if compiled:
            statement = entry_statement(_read(text), [], cypher=True)
            await _pipeline._govern_and_route_compiled(
                statement, ROLE, cache_hint=NO_CACHE_HINT, sdl_joins=False
            )
        else:
            await _pipeline._govern_and_route(text, ROLE)
    assert threads and threading.get_ident() not in threads
