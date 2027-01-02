# Copyright (c) 2026 Kenneth Stott
# Canary: 0d5e8b17-6c42-4f9a-b3d8-71a2c90e4f65
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule is tested against the column it is written on, whatever else a view names like it: a
literal, a computed value, another column renamed, an item of a CTE. Each view is read as its
history, as its stored rows and by its definition, in SQL and in Cypher, on DuckDB and PostgreSQL,
over two databases that differ only in a row the rule hides: the reader is answered alike."""

# Requirements: REQ-039, REQ-1163, REQ-2131

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from provisa.api.rest import cypher_router
from provisa.api.role_surface import role_surface
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.params import entry_statement
from provisa.compiler.sql_rewrite import lowered_to_physical, make_semantic_sql
from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.mv import transform_view_rules
from provisa.mv.registry import MVRegistry
from provisa.mv.view_read import answered_views
from provisa.pgwire import _pipeline
from tests.unit import test_stored_view_names as names
from tests.unit.test_stored_view_names import _DEPT, _INNER, _READER, _SAID, _View, engine

__all__ = ["engine"]  # the fixture

pytestmark = pytest.mark.unit

_RULE = "\"region\" <> 'two-region'"
_COLUMNS = ("id", "title", "region")
#: What the item named ``region`` is, where it is not the column a rule on ``s.dept`` reads.
_ITEMS = {
    "literal": "'x' AS region",
    "literal the rule refuses": "'two-region' AS region",
    "computed": "CASE WHEN id = 2 THEN 'raw-region' ELSE region END AS region",
    "other column": "title AS region",
}
#: A definition over ``{of}`` whose item named ``region`` is ``{item}``.
_FORMS = {
    "select": "SELECT id, title, {item} FROM {of}",
    "cte": "WITH w AS (SELECT id, title, {item} FROM {of}) SELECT * FROM w",
    "over a cte": "WITH w AS (SELECT * FROM {of}) SELECT id, title, {item} FROM w",
}
_READ = {
    "sql": "SELECT v.id, v.{column} FROM s.said v",
    "cypher": "MATCH (n:{label}) RETURN n.id AS id, n.{column} AS value",
}

#: The items that are neither a column nor a call: a view holding one is not read from its stored
#: rows by a reader a rule narrows (REQ-2131, amended 2026-12-24).
_NOT_PLAIN = ("literal", "literal the rule refuses", "computed")
#: The kinds a reader a rule narrows is answered by the definition, computed for it.
_COMPUTED = ("materialized", "by definition")
kinds = pytest.mark.parametrize("kind", ["history", "stored", "materialized", "by definition"])
languages = pytest.mark.parametrize("language", list(_READ))
items = pytest.mark.parametrize("item", list(_ITEMS))


def _then_calls(definition):
    """``definition``, a CTE and the SELECT over it, with a transform's call in that SELECT."""
    ctes, select = definition.rsplit(") SELECT ", 1)
    return f"{ctes}) SELECT clean('k'), {select}"


class _Named(_View):
    """``s.said``, read as ``kind`` says, over ``s.dept`` or the view ``s.plain`` of ``body``."""

    def __init__(self, monkeypatch, definition, kind, *, body=None, ruled=_DEPT, columns=_COLUMNS):
        over = {} if body is None else {"inner": {}, "inner_body": body}
        made = names._table
        if body is not None:

            def table(table_id, name, held, *args, **more):
                return made(table_id, name, _COLUMNS if table_id == _INNER else held, *args, **more)

            monkeypatch.setattr(names, "_table", table)
        super().__init__(
            monkeypatch,
            "no alias",
            # A view that calls a transform is read from its stored rows alone.
            definition.replace("SELECT ", "SELECT clean('k'), ", 1)
            if kind == "stored" and not definition.startswith("WITH")
            else _then_calls(definition)
            if kind == "stored"
            else definition,
            outputs=(*columns, "a") if kind == "stored" else columns,
            history=kind == "history",
            **over,
        )
        self.kind, self.ruled = kind, ruled
        # Each database is read by a plan of its own.
        monkeypatch.setattr(CompiledQueryCache, "get", lambda _self, _key: None)

    def state(self, **rights):
        st = super().state(**rights)
        st.schema_build_cache = {"tables": st.tables}
        st.cypher_label_maps = {}
        for mv in st.mv_registry.all():
            mv.settled = mv.definition  # its rows are its own
        if self.kind in ("materialized", "by definition"):
            st.stored_view_reads = set()
            st.view_sql_map["s.said"] = self.definition
            if self.kind == "by definition":
                st.mv_registry = MVRegistry()
        return st

    async def answer(self, run, language, column="title", rule=_RULE):
        """(id, ``column``) of each row the reader is given, the view built as its kind is."""
        stored = [] if self.kind == "by definition" else await self.build(run, _RULE)
        if self.kind == "materialized":  # its stored rows are told from those computed
            run.execute("UPDATE s.said SET title = 'stored'")
        st = self.state(rule=rule)
        if language == "cypher":
            surface = role_surface(st, _READER)
            labels = cypher_router._build_label_map(surface.context, _READER, st)
            (node,) = [n for n in labels.nodes.values() if n.table_id == _SAID]
            parsed = parse_cypher(_READ["cypher"].format(label=node.label, column=column), labels)
            tree, _, graph_vars = cypher_to_sql(parsed, labels, {})
            semantic = make_semantic_sql(
                apply_graph_rewrites(tree, graph_vars, labels), surface.context
            )
        got = []

        class _Routed(Exception):
            pass

        async def routing(tree, *_args, **_kwargs):
            got.append(tree.copy())
            raise _Routed

        async def kept(_mv, _state):
            prefix = transform_view_rules.RULE_INPUT_PREFIX
            return frozenset(c for c in stored if c.startswith(prefix))

        with (
            patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=routing)),
            patch.object(transform_view_rules, "stored_rule_inputs", new=kept),
        ):
            try:
                if language == "sql":
                    await _pipeline._govern_and_route(_READ["sql"].format(column=column), _READER)
                else:
                    await _pipeline._govern_and_route_compiled(
                        entry_statement(semantic, []),
                        _READER,
                        cache_hint=NO_CACHE_HINT,
                        sdl_joins=False,
                    )
            except _Routed:
                pass
        (tree,) = got
        if self.kind == "materialized":  # answered once routed, from its stored rows or not
            tree = answered_views(tree, st.view_sql_map, st)
        return run.rows(lowered_to_physical(tree, st.contexts[_READER]))


async def _answers(engine, view, language, column="title"):
    """The reader's answer over each of two databases that differ only in the title of a row: its
    rows, or None where the read is refused."""
    answers = []
    for title in ("two-title", "another"):
        run = engine(view.columns)
        run.execute(f"UPDATE s.dept SET title = '{title}' WHERE id = 2")
        try:
            answers.append(await view.answer(run, language, column))
        except PermissionError as refused:
            assert "V003" in str(refused)
            answers.append(None)
    assert answers[0] == answers[1]
    return answers[0]


@pytest.mark.asyncio
@languages
@kinds
@items
@pytest.mark.parametrize("form", list(_FORMS))
async def test_a_rule_on_a_table_is_not_read_over_an_item_named_as_its_column(
    engine, monkeypatch, form, item, kind, language
):
    definition = _FORMS[form].format(item=_ITEMS[item], of="s.dept")
    answer = await _answers(engine, _Named(monkeypatch, definition, kind), language)
    # The stored rows beside which the build kept the column, and those computed for the reader,
    # are filtered by it; no other rows tell it.
    held = kind in _COMPUTED or (kind == "stored" and form == "select" and item not in _NOT_PLAIN)
    assert answer == ([(1, "raw-title")] if held else None)


@pytest.mark.asyncio
@languages
@kinds
@items
@pytest.mark.parametrize("form", list(_FORMS))
async def test_a_rule_on_a_table_is_not_read_over_an_item_of_a_view_between(
    engine, monkeypatch, form, item, kind, language
):
    body = _FORMS[form].format(item=_ITEMS[item], of="s.dept")
    view = _Named(monkeypatch, "SELECT * FROM s.plain c", kind, body=body)
    answer = await _answers(engine, view, language)
    assert answer == ([(1, "raw-title")] if kind in _COMPUTED else None)


_BOTH = [(1, "raw-title"), (2, "two-title")]


@pytest.mark.asyncio
@languages
@kinds
@pytest.mark.parametrize(
    "item, expected",
    [
        ("literal", _BOTH),
        ("literal the rule refuses", []),
        ("computed", _BOTH),
        ("other column", _BOTH),
    ],
)
async def test_a_rule_on_a_view_is_read_over_the_view_s_own_column(
    engine, monkeypatch, item, expected, kind, language
):
    """The rule is on ``s.plain``, so it is its ``region`` that is tested, which no column of
    ``s.dept`` of that name is."""
    body = _FORMS["select"].format(item=_ITEMS[item], of="s.dept")
    definition = "SELECT c.id, c.title, c.region FROM s.plain c"
    view = _Named(monkeypatch, definition, kind, body=body, ruled=_INNER)
    assert await view.answer(engine(view.columns), language) == expected


@pytest.mark.asyncio
@languages
@kinds
@items
async def test_a_rule_on_a_view_is_not_read_over_an_item_named_as_its_column(
    engine, monkeypatch, item, kind, language
):
    body = "SELECT id, title, region FROM s.dept"
    definition = _FORMS["select"].format(item=_ITEMS[item], of="s.plain")
    view = _Named(monkeypatch, definition, kind, body=body, ruled=_INNER)
    answer = await _answers(engine, view, language)
    held = kind in _COMPUTED or (kind == "stored" and item not in _NOT_PLAIN)
    assert answer == ([(1, "raw-title")] if held else None)


@pytest.mark.asyncio
@languages
async def test_a_reader_no_rule_narrows_reads_the_rows_of_a_materialized_view(
    engine, monkeypatch, language
):
    definition = _FORMS["select"].format(item=_ITEMS["literal"], of="s.dept")
    view = _Named(monkeypatch, definition, "materialized")
    answer = await view.answer(engine(view.columns), language, rule=None)
    assert answer == [(1, "stored"), (2, "stored")]


@pytest.mark.asyncio
@languages
@pytest.mark.parametrize("engine", ["postgres"], indirect=True)
@pytest.mark.parametrize("other", ["region", "'x' AS region"])
async def test_a_stored_column_is_not_read_as_one_of_its_name_in_other_letters(
    engine, monkeypatch, other, language
):
    """A store that tells letter case apart holds both columns; the first is published by the
    name the second is stored under. A reader a rule narrows is refused the two (REQ-2131)."""
    definition = f'SELECT id, title AS "Region", {other} FROM s.dept'
    columns = ("id", "Region", "region")
    view = _Named(monkeypatch, definition, "stored", columns=columns)
    published = view.state().contexts[_READER].physical_to_sql
    assert published[(_SAID, "Region")] == "region"
    beside = published[(_SAID, "region")]
    values = ["raw-region", "two-region"] if other == "region" else ["x", "x"]
    for column, held in ((beside, values), ("region", ["raw-title", "two-title"])):
        read = await view.answer(engine(view.columns), language, column, rule=None)
        assert read == [*enumerate(held, 1)]
        assert await _answers(engine, view, language, column) is None
