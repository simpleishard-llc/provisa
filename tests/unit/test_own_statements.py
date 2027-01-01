# Copyright (c) 2026 Kenneth Stott
# Canary: ac498a70-66e3-444c-b119-8d68a8188527
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement Provisa writes from one it has judged is not refused for Provisa's own names in it
(REQ-266): the read of a parameter's values and of a kept mutation over a view with rules of its
own, a code table's key read. The parameter's values are read as a step of the governed statement,
the others governed as the role -- their rows here, on DuckDB and ClickHouse -- and a client's
statement of the same words is refused still."""

# Requirements: REQ-266, REQ-913, REQ-1986, REQ-1942

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.api.data import materialization
from provisa.compiler.governed_relation import SOURCE_NAME, relations
from provisa.compiler.nf_extractor import bind_parameters
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.pgwire import _pipeline
from provisa.pgwire.governed_plan import ModelView
from provisa.pgwire.kept_mutations import _reads
from provisa.pgwire.own_statement import govern_own_statement, own_tree
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile
from tests.unit import test_governed_relation_source_name as source
from tests.unit.test_governed_relation_source_name import _on_clickhouse, clickhouse  # noqa: F401
from tests.unit.test_parameter_binding import _PET, _TYPES
from tests.unit.test_reserved_names import _with_view

_VIEW = "SELECT id, fare FROM pg.s.trips"
_THROUGH_THE_VIEW = "SELECT c.id, c.fare FROM s.cheap c"


def _duckdb_rows(physical) -> list[tuple]:
    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS pg")
        con.execute("USE pg")
        con.execute(source._DUCKDB)
        return con.execute(transpile.transpile(physical, "duckdb", generated=False)).fetchall()


@pytest.fixture
def routed(monkeypatch):
    """The pipeline's entry, governing for real; its terminal runs the statement on DuckDB, and
    keeps it."""
    ran = []

    async def _govern(sql, role_id, **given):
        given.pop("params", None)
        given.pop("approved", None)
        return await _pipeline.govern_statement(sql, role_id, **given)

    async def _execute(governed, *_state):
        physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
        ran.append(physical)
        return SimpleNamespace(rows=_duckdb_rows(physical.copy()), column_names=["key"])

    async def _uncapped(plan, _state):
        # The step here is the governed statement itself, not a routed plan: no org's caps are
        # bound to it (the key read's caps: test_row_rules_read_now).
        return plan

    monkeypatch.setattr(_pipeline, "_govern_and_route", _govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", _execute)
    monkeypatch.setattr(_pipeline, "_capped", _uncapped)
    return ran


async def _governed_step(governed):
    """``governed`` as it is, and the key read's step as the ``routed`` terminal takes it: the
    governed statement's, of the tables the read is of, not routed (``routed`` binds no caps and
    lowers it itself)."""

    async def step(key, table_ids):
        return _pipeline._step(governed, key, parsed=key.copy(), memo={}, table_ids=table_ids)

    return governed, step


async def _keys(column: str, stepped) -> list:
    """What ``IN (SELECT <column> FROM s.cheap)`` gives an operation's parameter. ``stepped``
    gives the governed statement as it is routed, and the key read's step of it
    (``_pipeline._key_reader``'s ``route``)."""
    governed = await _pipeline.govern_statement(f"SELECT c.{column} FROM s.cheap c", "analyst")
    assert SOURCE_NAME in governed.tree.sql(dialect="postgres")
    governed, step = await stepped(governed)
    # The governed statement's own tree, with what governance marked on it, as the binder reads it.
    values = governed.tree.copy()
    values.set("limit", None)
    read = sqlglot.parse_one(f'SELECT p.id FROM {_PET} WHERE p."_nf_petId" IN (SELECT 1)')
    read.find(sqlglot.exp.In).set("query", sqlglot.exp.Subquery(this=values))
    bound = bind_parameters(read, [], _TYPES)
    (join,) = bound.joins

    read = _pipeline._key_reader(governed.table_ids, governed.gov_ctx, app_mod.state, step)
    return await materialization._join_keys(join, governed.ctx, read)


@pytest.mark.asyncio
async def test_a_parameter_is_given_the_rows_a_views_own_rule_leaves(
    monkeypatch,
    routed,
    clickhouse,  # noqa: F811
):
    _with_view(monkeypatch, _VIEW, "fare < 15")
    assert await _keys("id", _governed_step) == [1]
    (physical,) = routed
    assert _on_clickhouse(clickhouse, _without_catalog(physical)) == ["1"]


@pytest.mark.asyncio
async def test_a_parameter_is_given_a_views_own_masked_values(monkeypatch, routed):
    _with_view(monkeypatch, _VIEW, None)
    mask = MaskingRule(mask_type=MaskType.constant, value=0)
    app_mod.state.masking_rules = {(3, "analyst"): {"fare": (mask, "integer")}}
    assert await _keys("fare", _governed_step) == [None]


def _without_catalog(physical):
    """``physical`` with the view body's tables named by their schema, as chdb holds them."""
    for table in physical.find_all(sqlglot.exp.Table):
        table.set("catalog", None)
    return physical


@pytest.mark.asyncio
async def test_a_base_tables_row_rule_holds_on_what_is_read_again(monkeypatch, routed):
    """The marks governance left on the tree do not pass its tables over: the rule is put again."""
    _with_view(monkeypatch, _VIEW, "fare < 99")
    app_mod.state.rls_contexts["analyst"].rules[1] = source.as_rule("id = 2")
    assert await _keys("id", _governed_step) == [2]
    governed = await _pipeline.govern_statement("SELECT id FROM s.trips", "analyst")
    bare = governed.tree.copy()
    for relation in relations(bare):
        relation.relation.replace(sqlglot.exp.table_("trips", db="s"))
    plan = await govern_own_statement(bare, "analyst")
    assert _duckdb_rows(lowered_to_physical(plan.tree.copy(), plan.ctx)) == [(2,)]


def _grant_delete(state) -> None:
    state.roles["analyst"]["capabilities"].append("write")
    trips = next(t for t in state.tables if t["table_name"] == "trips")
    trips |= {"write_ops": ["delete"], "write_returns_rows": False, "write_refused_forms": []}
    trips["columns"][0]["is_primary_key"] = True
    state.contexts["analyst"].pk_columns = {1: ["id"]}
    trips["write_grants"] = [
        {"role": "analyst", "operation": "delete", "columns": [], "presets": []}
    ]


_DELETE = "DELETE FROM s.trips WHERE id IN (SELECT c.id FROM s.cheap c)"


@pytest.mark.asyncio
async def test_a_kept_mutation_reads_through_a_views_own_rule(monkeypatch, routed):
    _with_view(monkeypatch, _VIEW, "fare < 15")
    _grant_delete(app_mod.state)
    governed = await _pipeline.govern_statement(_DELETE, "analyst")
    read, op, given = _reads(_pipeline._kept_write(governed), ["id", "fare"], ["id"])
    assert (op, given) == ("delete", ["id"])
    assert read is not None and SOURCE_NAME in read.sql(dialect="postgres")
    plan = await govern_own_statement(read, "analyst")
    assert _duckdb_rows(lowered_to_physical(plan.tree.copy(), plan.ctx)) == [(1,)]


@pytest.mark.asyncio
async def test_a_code_tables_key_read_passes_through_a_views_own_rule(monkeypatch):
    """A compiled write's key read is cut from its tree, whose marks it keeps."""
    from provisa.codesource.mutations import key_select
    from provisa.compiler.params import entry_statement

    _with_view(monkeypatch, _VIEW, "fare < 15")
    state = app_mod.state
    _grant_delete(state)

    async def governed(tree):
        return await _pipeline._govern_compiled(
            entry_statement(tree, []), ModelView(state, "analyst"), {}, sdl_joins=True
        )

    write = await governed(sqlglot.parse_one(_DELETE, read="postgres"))
    read, _columns = key_select(write.parsed, ["id"])
    assert SOURCE_NAME in read.sql(dialect="postgres")
    plan = await governed(read)
    physical = lowered_to_physical(plan.governed_tree.copy(), state.contexts["analyst"])
    assert _duckdb_rows(physical) == [(1,)]


@pytest.mark.asyncio
async def test_a_clients_statement_of_the_same_words_is_refused(monkeypatch, routed):
    """Whatever is kept of Provisa's own: its plan, its validation, its first stage."""
    _with_view(monkeypatch, _VIEW, "fare < 15")
    words = "SELECT _provisa_source.id FROM s.trips _provisa_source"
    await govern_own_statement(sqlglot.parse_one(words, read="postgres"), "analyst")
    with pytest.raises(GovernanceRefused) as refused:
        await _pipeline.govern_statement(words, "analyst")
    assert [v.code for v in refused.value.violations] == ["V008"]
    # and the refusal is not kept for Provisa's
    await govern_own_statement(sqlglot.parse_one(words, read="postgres"), "analyst")


def test_an_own_statement_is_a_copy_with_only_its_reserved_names_marked():
    from provisa.compiler.governed_relation import OWN_IDENTIFIER, reserved_names_written

    tree = sqlglot.parse_one("SELECT _provisa_v.a AS b FROM t _provisa_v", read="postgres")
    tree.find(sqlglot.exp.Table).meta["left"] = True
    own = own_tree(tree)
    assert reserved_names_written(tree) == ["_provisa_v"] and not reserved_names_written(own)
    marked = {n.name for n in own.walk() if n.meta}
    assert marked == {"_provisa_v"}
    assert all(set(n.meta) == {OWN_IDENTIFIER} for n in own.walk() if n.meta)
