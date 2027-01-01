# Copyright (c) 2026 Kenneth Stott
# Canary: 64855d24-89e2-4e3a-82b1-3bc14f778faf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Validating a statement costs the same whatever the model's size (REQ-2403).

The validator looks the model up by indexes over every table and relationship. Built for each
statement they cost 47 to 80 ms at 3,000 tables, so they are kept on the role's context, which a
model change replaces: a rule is always judged against the current model. And a statement whose
identifiers PostgreSQL's folding leaves as they are is one reading, judged once (REQ-039).
"""

# Requirements: REQ-039, REQ-603, REQ-2403

from __future__ import annotations

import statistics
import time
from dataclasses import replace

import pytest

from provisa.compiler import sql_validator
from provisa.compiler.sql_types import CompilationContext, JoinMeta, TableMeta
from provisa.compiler.stage2 import GovernanceContext
from tests.sql_text import validate_sql

_ROLE = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
_BIG = 3000
# A statement on the large model may cost at most this many times one on the small. Indexes built
# for each statement take it past 20 times.
_RATIO_BUDGET = 2.0
_JOIN = "SELECT a.id FROM t2 a JOIN t1 b ON a.parent_id = b.id"
_OTHER_COLUMN = "SELECT a.id FROM t2 a JOIN t1 b ON a.other_id = b.id"
_SAME_ROW = "SELECT a.other_id, b.other_id FROM t2 a JOIN t2 b ON a.id = b.id"


class _CountedDict(dict):
    """A dict counting the times the whole of it is read."""

    reads = 0

    def _read(self, whole):
        self.reads += 1
        return whole

    def items(self):
        return self._read(super().items())

    def values(self):
        return self._read(super().values())

    def __iter__(self):
        return self._read(super().__iter__())


class _CountedList(list):
    reads = 0

    def __iter__(self):
        self.reads += 1
        return super().__iter__()


def _meta(i: int) -> TableMeta:
    return TableMeta(
        table_id=i,
        field_name=f"t{i}",
        type_name=f"T{i}",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name=f"t{i}",
        domain_id="sales",
        source_type="postgresql",
    )


def _child_of(parent: TableMeta, column: str = "parent_id") -> JoinMeta:
    return JoinMeta(
        source_column=column,
        target_column="id",
        source_column_type="integer",
        target_column_type="integer",
        target=parent,
        cardinality="many-to-one",
    )


def _model(n: int) -> tuple[CompilationContext, GovernanceContext, list[dict]]:
    """``n`` tables, each related to the one before it on parent_id = id; id is the key."""
    columns = ("id", "parent_id", "other_id")
    metas = [_meta(i) for i in range(1, n + 1)]
    ctx = CompilationContext()
    ctx.tables = _CountedDict({m.field_name: m for m in metas})
    ctx.joins = _CountedDict(
        {(m.type_name, "parent"): _child_of(metas[k]) for k, m in enumerate(metas[1:])}
    )
    gov = GovernanceContext()
    gov.table_map = {m.table_name: m.table_id for m in metas}
    gov.all_columns = {m.table_id: [(c, "integer") for c in columns] for m in metas}
    gov.visible_columns = {m.table_id: None for m in metas}
    raw = _CountedList(
        {
            "id": m.table_id,
            "columns": [{"column_name": c, "is_primary_key": c == "id"} for c in columns],
        }
        for m in metas
    )
    return ctx, gov, raw


def _codes(sql: str, model) -> list[str]:
    ctx, gov, raw = model
    return [v.code for v in validate_sql(sql, ctx, gov, _ROLE, raw)]


# -- the indexes are kept -------------------------------------------------------------------------


def test_only_the_first_statement_reads_the_whole_model():
    model = ctx, _gov, raw = _model(10)
    assert _codes(_JOIN, model) == []
    read = (ctx.tables.reads, ctx.joins.reads, raw.reads)
    assert all(read)
    assert _codes(_JOIN, model) == []
    assert _codes(_OTHER_COLUMN, model) == ["V002"]
    assert _codes(_SAME_ROW, model) == []
    assert (ctx.tables.reads, ctx.joins.reads, raw.reads) == read


def _seconds(model) -> float:
    """The CPU time this thread spends validating one statement: the work, which a process or
    thread running beside it does not add to as it adds to the wall clock."""
    start = time.thread_time()
    _codes(_JOIN, model)
    return time.thread_time() - start


def test_a_statement_s_validation_does_not_grow_with_the_model():
    small, big = _model(10), _model(_BIG)
    for model in (small, big):
        assert _codes(_JOIN, model) == []  # the first statement builds the indexes
    # Interleaved statement by statement, so a burst of load on the machine lands on both sides
    # alike. Blocks of 20 statements a side let one burst land on one side only: 2.5x in a full
    # unit run (52208227547) whose statements did the same work on both models.
    timed = [(_seconds(small), _seconds(big)) for _ in range(100)]
    small_t, big_t = (statistics.median(side) for side in zip(*timed, strict=True))
    assert big_t / small_t <= _RATIO_BUDGET, (
        f"validating on {_BIG} tables took {big_t / small_t:.1f}x the time on 10 "
        f"(budget {_RATIO_BUDGET}x): the model's indexes are being built per statement"
    )


# -- a rule is judged against the current model ---------------------------------------------------


def test_a_relationship_moved_to_another_column_is_judged_on_the_next_statement():
    model = ctx, _gov, _raw = _model(3)
    assert _codes(_JOIN, model) == []
    assert _codes(_OTHER_COLUMN, model) == ["V002"]
    ctx.joins = {**ctx.joins, ("T2", "parent"): _child_of(ctx.tables["t1"], "other_id")}
    assert _codes(_JOIN, model) == ["V002"]
    assert _codes(_OTHER_COLUMN, model) == []


def test_a_relationship_dropped_is_refused_on_the_next_statement():
    model = ctx, _gov, _raw = _model(3)
    assert _codes(_JOIN, model) == []
    ctx.joins = {k: j for k, j in ctx.joins.items() if k != ("T2", "parent")}
    assert _codes(_JOIN, model) == ["V002"]


def test_a_table_moved_out_of_the_role_s_domains_is_refused_on_the_next_statement():
    ctx, gov, raw = _model(3)
    role = {**_ROLE, "domain_access": ["sales"]}

    def codes() -> set[str]:
        return {v.code for v in validate_sql("SELECT id FROM t1", ctx, gov, role, raw)}

    assert codes() == set()
    ctx.tables = {**ctx.tables, "t1": replace(ctx.tables["t1"], domain_id="hr")}
    assert codes() == {"V001"}


def test_a_primary_key_dropped_is_judged_on_the_next_statement():
    ctx, gov, raw = _model(3)
    assert _codes(_SAME_ROW, (ctx, gov, raw)) == []
    keyless = [
        {**t, "columns": [{**c, "is_primary_key": False} for c in t["columns"]]} for t in raw
    ]
    assert _codes(_SAME_ROW, (ctx, gov, keyless)) == ["V002"]
    assert _codes(_SAME_ROW, (ctx, gov, raw)) == []


def test_another_role_s_context_is_judged_by_its_own_relationships():
    related, unrelated = _model(3), _model(3)
    unrelated[0].joins = {}
    assert _codes(_JOIN, related) == []
    assert _codes(_JOIN, unrelated) == ["V002"]
    assert _codes(_JOIN, related) == []


def test_no_statement_can_write_into_the_indexes_every_statement_shares():
    ctx, _gov, raw = _model(3)
    tables, joins = sql_validator.table_indexes(ctx), sql_validator.registered_joins(ctx)
    for shared in (
        tables.by_id,
        tables.id_by_field,
        joins.composite.whole,
        sql_validator.kept_primary_keys(ctx, raw),
    ):
        with pytest.raises(TypeError):
            shared[1] = None  # type: ignore[index]
    for held in (
        joins.keys,
        joins.pairs,
        joins.related,
        joins.composite.parts,
        joins.computed,
        joins.constants,
    ):
        assert isinstance(held, frozenset)


# -- one reading where folding changes nothing ----------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "readings"),
    [
        (_JOIN, 1),
        ('SELECT a.id AS "Id" FROM t2 a', 1),  # a quoted name is never folded
        ("SELECT a.id FROM t2 a WHERE a.id = 'ABC'", 1),  # nor is a value
        ("SELECT A.id FROM t2 a", 2),
        ("SELECT a.id FROM T2 a", 2),
        ("SELECT a.id AS Id FROM t2 a", 2),
        ("WITH W AS (SELECT id FROM t2) SELECT id FROM w", 2),
        ("SELECT a.id FROM t2 a WHERE EXISTS (SELECT 1 FROM t1 b WHERE b.id = a.Parent_id)", 2),
    ],
)
def test_a_statement_is_judged_twice_only_where_folding_changes_it(monkeypatch, sql, readings):
    judged = []
    real = sql_validator._violations

    def counting(tree, *args, **kwargs):
        judged.append(tree)
        return real(tree, *args, **kwargs)

    monkeypatch.setattr(sql_validator, "_violations", counting)
    _codes(sql, _model(3))
    assert len(judged) == readings
