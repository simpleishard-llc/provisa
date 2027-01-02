# Copyright (c) 2026 Kenneth Stott
# Canary: 5a1f7c2e-90d4-4b86-a3e7-2c6bd8154f09
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view read from its stored rows names each column of its inputs alike when it is built and when
it is read: the build, governed as the region's administrator, and the reader's rules on the view's
inputs find the one column. Built and read through the pipeline, on DuckDB and PostgreSQL."""

# Requirements: REQ-039, REQ-040, REQ-1163, REQ-2131

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import duckdb
import psycopg
import pytest
import sqlglot
from sqlglot import exp

import provisa.api.app as app_mod
from provisa.codesource.columns_fold import _INPUT
from provisa.compiler import sql_validator, stage2
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.schema_gen import SchemaInput
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.view_expand import parsed_view
from provisa.core import region_admin
from provisa.fakes import digest
from provisa.mv import governed_build, plain_form, transform_view_rules
from provisa.mv.bitemporal import BitemporalSpec
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.mv.transform_view_rules import UNPLACED, output_lineage, rows_chosen_by
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile as T
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_governed_sql_engine_internals import _state

pytestmark = pytest.mark.unit

_DEPT, _SAID, _OTHER, _INNER = 1, 2, 3, 4
_READER = "analyst"
_CLEAN = {
    "name": "clean",
    "domain_id": "d",
    "visible_to": [region_admin.ROLE],
    "arguments": [{"name": "x"}],
    "output_columns": [{"name": "a", "type": "text"}],
}
#: Each model: the two columns of ``dept`` beside ``id``, as stored, and the aliases they have.
_MODELS = {
    "as stored": (("photo_urls", "photoUrls"), {}),
    "one apart": (("photo_urls", "photoUrls"), {"photo_urls": "other"}),
    "turned": (("photo_urls", "photoUrls"), {"photo_urls": "photoUrls", "photoUrls": "photo_urls"}),
    "camel case with an alias": (("town", "photoUrls"), {"photoUrls": "pics"}),
    "moved": (("title", "region"), {"title": "region", "region": "label"}),
    "one moved": (("title", "region"), {"title": "region"}),
    "swapped": (("title", "region"), {"title": "region", "region": "title"}),
    "no alias": (("title", "region"), {}),
    "capital": (("title", "region"), {"title": "Title"}),
}


def _table(table_id, name, columns, hidden=(), aliases=None):
    return {
        "id": table_id,
        "source_id": "pg",
        "domain_id": "d",
        "schema_name": "s",
        "table_name": name,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        "enable_aggregates": True,
        "columns": [
            {
                "column_name": c,
                "visible_to": [region_admin.ROLE, *(() if c in hidden else (_READER,))],
                "is_primary_key": c == "id",
                **({"alias": aliases[c]} if aliases and c in aliases else {}),
            }
            for c in columns
        ],
    }


class _View:
    """``s.said``, a view over ``s.dept`` that applies a column transform or keeps its history."""

    def __init__(
        self,
        monkeypatch,
        model,
        definition,
        *,
        history=False,
        outputs=("id", "a"),
        inner=None,
        computed=None,
        inner_body=None,
    ):
        self.columns, aliases = _MODELS[model]
        self.definition, self.outputs, self.history = definition, outputs, history
        self.monkeypatch, self.aliases = monkeypatch, aliases
        self.ruled = _DEPT if inner is None else _INNER  # the table a row rule is on
        self.computed = computed  # a column of ``s.dept`` computed from its others
        self.inner = inner  # the aliases the columns of the plain view ``s.plain`` have
        self.inner_body = inner_body  # its definition, where not the columns of ``s.dept``

    def state(self, hidden=(), masked=(), rule=None, inner_hidden=(), inner_masked=()):
        tables = [
            _table(_DEPT, "dept", ("id", *self.columns), hidden, self.aliases),
            _table(_SAID, "said", self.outputs),
            _table(_OTHER, "other", ("key", "note")),
        ]
        if self.computed is not None:
            name, expression = self.computed
            tables[0]["computed_columns"] = [
                {
                    "name": name,
                    "expression": expression,
                    "data_type": "varchar",
                    "visible_to": [region_admin.ROLE, _READER],
                }
            ]
        if self.inner is not None:
            tables.append(_table(_INNER, "plain", ("id", "p", "q"), inner_hidden, self.inner))
        st = _state(["*"])
        st.tables = tables
        st.roles[_READER]["capabilities"] = ["full_results", "ignore_relationships"]
        st.roles[region_admin.ROLE] = {
            "id": region_admin.ROLE,
            "capabilities": ["full_results", "ignore_relationships", "command_execution"],
            "domain_access": ["*"],
        }
        for role in (_READER, region_admin.ROLE):
            st.contexts[role] = build_context(
                SchemaInput(
                    tables=tables,
                    relationships=[],
                    column_types={
                        t["id"]: [
                            ColumnMetadata(
                                column_name=c["column_name"],
                                data_type="integer"
                                if c["column_name"] in ("id", "key")
                                else "varchar",
                                is_nullable=True,
                            )
                            for c in t["columns"]
                        ]
                        for t in tables
                    },
                    naming_rules=[],
                    role=st.roles[role],
                    domains=[{"id": "d", "description": "D"}],
                )
            )
            st.rls_contexts[role] = RLSContext.empty()
        st.view_context = st.contexts[region_admin.ROLE]
        if rule is not None:
            st.rls_contexts[_READER] = RLSContext(rules={self.ruled: as_rule(rule)})
        rules = [] if rule is None else [(_READER, self.ruled, as_rule(rule))]
        st.role_build_inputs = {
            "withdrawn_tables": [],
            "rls_rules": [{"role_id": r, "table_id": t, "filter_expr": e} for r, t, e in rules],
            "tables": tables,
        }
        st.masking_rules = {
            (table_id, _READER): {
                c: (MaskingRule(mask_type=MaskType.constant, value="MASK"), "varchar")
                for c in columns
            }
            for table_id, columns in ((_DEPT, masked), (_INNER, inner_masked))
            if columns
        }
        st.mv_registry = MVRegistry()
        st.mv_registry.register(
            MVDefinition(
                id="view-s.said",
                source_tables=[],
                target_catalog="pg",
                target_schema="s",
                target_table="said",
                sql=self.definition,
                semantic_sql=self.definition,
                status=MVStatus.FRESH,
                view_schema="s",
                view_table="said",
            )
        )
        st.view_sql_map = {"s.said": 'SELECT * FROM "pg"."s"."said"'}
        if self.inner is not None:
            published = dict(st.view_context.physical_to_sql)
            p, q = (published[(_DEPT, c)] for c in self.columns)
            st.view_sql_map["s.plain"] = (
                self.inner_body or f'SELECT id, "{p}" AS p, "{q}" AS q FROM s.dept'
            )
        if self.history:
            st.bitemporal_view_reads = {"s.said": (None, BitemporalSpec(key=("id",)))}
        else:
            st.stored_view_reads = {"s.said"}
        st.column_transforms = {"clean": _CLEAN}
        st.tracked_functions, st.entity_held_inputs = {}, []
        st.entity_held_whole = frozenset()
        self.monkeypatch.setattr(app_mod, "state", st, raising=False)
        return st

    async def build(self, run, rule=None):
        """Store the view's rows as its build reads them; the stored table's columns."""
        st = self.state(rule=rule)
        got = []

        class _Routed(Exception):
            pass

        async def routing(tree, *_args, **_kwargs):
            got.append(tree.copy())
            raise _Routed

        with (
            patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=routing)),
            pytest.raises(_Routed),
        ):
            await governed_build._governed_plan(st, st.mv_registry.get("view-s.said"))
        (tree,) = got
        return run.store(tree)

    async def read(self, run, stored, said="SELECT v.a FROM s.said v", *, as_plain=True, **rights):
        self.state(**rights)

        async def kept(_mv, _state):
            return frozenset(
                c for c in stored if c.startswith(transform_view_rules.RULE_INPUT_PREFIX)
            )

        async def read():
            governed = await _pipeline.govern_statement(said, _READER)
            return run.rows(lowered_to_physical(governed.tree.copy(), governed.ctx))

        with patch.object(transform_view_rules, "stored_rule_inputs", new=kept):
            try:
                answered = await read()
            except plain_form.ViewNotPlain:
                if not as_plain:
                    raise
                answered = None
            # What each output of a definition is computed from is told whatever its form, for the
            # builds that ask it too (source_rules): a form a narrowed reader is refused
            # (REQ-2131, amended 2026-12-24; test_view_plain_form.py) is read here as if it were
            # plain, and a plain one is answered as it is told.
            with patch.object(plain_form, "require_plain", return_value=[]):
                told = await read()
        assert answered in (None, told)
        return told


def _ddl(columns):
    held = ", ".join(f'"{c}" VARCHAR' for c in columns)
    raw, more = (", ".join(f"'{w}-{c}'" for c in columns) for w in ("raw", "two"))
    return (
        f"CREATE SCHEMA s; CREATE TABLE s.dept(id INT, {held}); "
        f"INSERT INTO s.dept VALUES (1, {raw}), (2, {more}); "
        "CREATE TABLE s.other(key INT, note VARCHAR); INSERT INTO s.other VALUES (1, 'n'), (2, 'n')"
    )


def _on_its_source(tree):
    """The statement as the one database holding every table reads it, which names no catalog."""
    tree = tree.copy()
    for table in tree.find_all(exp.Table):
        table.set("catalog", None)
    return tree.sql(dialect="postgres")


class _Engine:
    def __init__(self, execute, written):
        self.execute, self.written = execute, written

    def rows(self, tree):
        return sorted(self.execute(self.written(tree)).fetchall(), key=repr)

    def store(self, tree):
        """The rows of a build, a call of ``clean`` standing as the input it is given."""
        for item in tree.expressions:
            if item.alias_or_name == _INPUT.format(call=0, input=0):
                item.set("alias", exp.to_identifier("a"))
        self.execute(f"CREATE TABLE s.said AS {self.written(tree)}")
        return [d[0] for d in self.execute("SELECT * FROM s.said").description]


@pytest.fixture(params=["duckdb", "postgres"])
def engine(request):
    """An engine holding ``s.dept`` of the columns given, where ``clean`` gives back its value."""
    opened = []

    def closed():
        while opened:
            con = opened.pop()
            if request.param == "postgres":
                con.rollback()  # nothing is kept
            con.close()

    def on(columns):
        closed()
        if request.param == "duckdb":
            con = duckdb.connect()
            con.execute("ATTACH ':memory:' AS pg; USE pg")
            con.execute(_ddl(columns))
            run = _Engine(
                con.execute, lambda t: T.written(T.duckdb_lowered(t, generated=False), "duckdb")
            )
        else:
            server = request.getfixturevalue("embedded_postgres")
            at = f"host=127.0.0.1 port={server.port} user={ROLE} password={PASSWORD}"
            con = psycopg.connect(f"{at} dbname=postgres")
            con.execute(_ddl(columns))  # pyright: ignore[reportArgumentType]
            run = _Engine(con.execute, _on_its_source)
        opened.append(con)
        return run

    yield on
    closed()


def _published(model):
    """Each column of ``dept`` but ``id``, by the name a role served all of them reads it by."""
    view = _View(pytest.MonkeyPatch(), model, "")
    view.monkeypatch.setattr = lambda *_a, **_k: None  # the state is read here, never installed
    names = view.state().view_context.physical_to_sql
    return {names[(_DEPT, c)]: c for c in view.columns}


def _names():
    """Each model with each name a definition may read one of its columns by."""
    for model, (columns, _aliases) in _MODELS.items():
        published = _published(model)
        for name in sorted({*columns, *published}):
            yield model, f'"{name}"'
        yield model, "REGION" if "region" in published else next(iter(published))


#: A definition over the name ``{n}``, and whether the view keeps its history.
_DEFINITIONS = {
    "transform": ("SELECT id, clean({n}) FROM s.dept", False),
    "transform, joined": (
        "SELECT id, clean({n}) FROM s.dept JOIN s.other o ON o.key = s.dept.id",
        False,
    ),
    "history": ("SELECT id, {n} AS a FROM s.dept", True),
    "history, joined": (
        "SELECT x.id, {n} AS a FROM s.dept x JOIN s.other o ON o.key = x.id",
        True,
    ),
    "history, folded": (
        "SELECT x.id, x.B AS A FROM (SELECT id, {n} AS b FROM s.dept) AS x",
        True,
    ),
    "history, of a named query": (
        'WITH q AS (SELECT id, {n} AS "B" FROM s.dept) SELECT q.id, q."B" AS a FROM q',
        True,
    ),
    "history, nested": (
        "SELECT q.id, q.b AS a FROM (SELECT id, {n} AS b FROM s.dept) q",
        True,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _DEFINITIONS)
@pytest.mark.parametrize("model, name", list(_names()))
async def test_a_mask_or_a_hidden_column_is_the_one_the_build_read(
    engine, monkeypatch, model, name, kind
):
    definition, history = _DEFINITIONS[kind]
    view = _View(monkeypatch, model, definition.format(n=name), history=history)
    run = engine(view.columns)
    stored = await view.build(run)
    held = sorted(run.execute("SELECT a FROM s.said").fetchall())
    (column,) = {value.split("-", 1)[1] for (value,) in held}
    (other,) = set(view.columns) - {column}
    assert await view.read(run, stored) == held
    assert await view.read(run, stored, masked=(column,)) == [("MASK",), ("MASK",)]
    assert await view.read(run, stored, masked=(other,)) == held
    with pytest.raises(PermissionError, match="V003"):
        await view.read(run, stored, hidden=(column,))


@pytest.mark.asyncio
@pytest.mark.parametrize("model", _MODELS)
async def test_each_output_of_a_star_is_masked_as_its_column(engine, monkeypatch, model):
    published = _published(model)
    view = _View(
        monkeypatch, model, "SELECT * FROM s.dept", history=True, outputs=("id", *published)
    )
    run = engine(view.columns)
    stored = await view.build(run)
    assert stored == ["id", *published]
    for name, column in published.items():
        for masked in view.columns:
            read = await view.read(run, stored, f'SELECT "{name}" FROM s.said', masked=(masked,))
            seen = "MASK" if masked == column else f"raw-{column}"
            assert read[0] == (seen,), (name, masked)


@pytest.mark.asyncio
@pytest.mark.parametrize("model", _MODELS)
async def test_a_row_rule_filters_by_its_own_column(engine, monkeypatch, model):
    """The build keeps the rule's column beside a transform's outputs; a history is filtered over
    its output holding it."""
    published = _published(model)
    kinds = [(f'SELECT id, clean("{n}") FROM s.dept', False, ("id", "a")) for n in published]
    kinds.append(("SELECT * FROM s.dept", True, ("id", *published)))
    listed = ", ".join(f'"{n}" AS o{i}' for i, n in enumerate(published))
    kinds.append((f"SELECT id, {listed} FROM s.dept", True, ("id", "o0", "o1")))
    for definition, history, outputs in kinds:
        for column in _MODELS[model][0]:
            view = _View(monkeypatch, model, definition, history=history, outputs=outputs)
            run = engine(view.columns)
            rule = f"\"{column}\" = 'raw-{column}'"
            stored = await view.build(run, rule)
            read = await view.read(run, stored, "SELECT v.id FROM s.said v", rule=rule)
            assert read == [(1,)], (definition, column)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "aliases, name",
    [
        ({}, "p"),
        ({}, "q"),
        ({"p": "r"}, "p"),
        ({"p": "r"}, "q"),
        ({"p": "q", "q": "p"}, "p"),
        ({"p": "q", "q": "s"}, "q"),
    ],
    ids=str,
)
@pytest.mark.parametrize(
    "definition, history",
    [
        ("SELECT id, clean({n}) FROM s.plain", False),
        ("SELECT id, {n} AS a FROM s.plain", True),
        ("SELECT i.id, i.{n} AS a FROM s.plain i JOIN s.other o ON o.key = i.id", True),
        ("SELECT x.id, x.{n} AS a FROM (SELECT * FROM s.plain) x", True),
    ],
)
async def test_a_column_of_a_view_it_reads_is_the_one_the_build_read(
    engine, monkeypatch, aliases, name, definition, history
):
    view = _View(monkeypatch, "moved", definition.format(n=name), history=history, inner=aliases)
    run = engine(view.columns)
    stored = await view.build(run)
    held = sorted(run.execute("SELECT a FROM s.said").fetchall())
    (column,) = {value.split("-", 1)[1] for (value,) in held}
    own = {"title": "p", "region": "q"}
    (other,) = set(own) - {column}
    masked = [("MASK",), ("MASK",)]
    if set(aliases.values()) & {"p", "q"}:
        other = None  # a name two columns have is masked as either
    assert await view.read(run, stored) == held
    assert await view.read(run, stored, masked=(column,)) == masked
    assert await view.read(run, stored, inner_masked=(own[column],)) == masked
    if other is not None:
        assert await view.read(run, stored, masked=(other,)) == held
        assert await view.read(run, stored, inner_masked=(own[other],)) == held
    for hidden in ({"hidden": (column,)}, {"inner_hidden": (own[column],)}):
        with pytest.raises(PermissionError, match="V003"):
            await view.read(run, stored, **hidden)


@pytest.mark.asyncio
@pytest.mark.parametrize("item", ["CAST(REGION AS VARCHAR)", "(Region)", "upper(region)"])
async def test_an_output_with_no_name_of_its_own_is_masked_as_its_column(engine, monkeypatch, item):
    definition = f"SELECT id, {item} FROM s.dept"
    view = _View(monkeypatch, "moved", definition, history=True)
    run = engine(view.columns)
    view.outputs = tuple(await view.build(run))
    (name,) = set(view.outputs) - {"id"}
    read = f'SELECT "{name}" FROM s.said'
    stored = list(view.outputs)
    assert "title" in str(await view.read(run, stored, read)).lower()
    assert await view.read(run, stored, read, masked=("title",)) == [("MASK",), ("MASK",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("aliases", [{}, {"p": "r"}, {"p": "q", "q": "s"}], ids=str)
@pytest.mark.parametrize(
    "definition, history, outputs",
    [
        ("SELECT id, clean(q) FROM s.plain", False, ("id", "a")),
        ("SELECT id, p AS a FROM s.plain", True, ("id", "a")),
        ("SELECT * FROM s.plain", True, ("id", "p", "q")),
    ],
)
async def test_a_row_rule_on_a_view_it_reads_filters_by_its_own_column(
    engine, monkeypatch, aliases, definition, history, outputs
):
    view = _View(monkeypatch, "moved", definition, history=history, outputs=outputs, inner=aliases)
    run = engine(view.columns)
    rule = "p = 'raw-title'"
    stored = await view.build(run, rule)
    read = await view.read(run, stored, "SELECT v.id FROM s.said v", rule=rule)
    assert read == [(1,)]


#: Functions that are none of PostgreSQL's own: a history whose definition calls one is refused to a
#: reader something narrows (REQ-2131, amended 2026-12-22), so what derives from what is read of a
#: view stored otherwise.
_NOT_POSTGRESQLS = ("struct_pack(", "list_aggregate(")


def _may_keep_history(definition):
    return not any(call in definition for call in ("clean(", *_NOT_POSTGRESQLS))


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "item", ["struct_pack(v := title)", "list_aggregate([title], 'string_agg', '')"]
)
async def test_a_history_that_calls_no_function_of_postgresqls_is_refused_a_masked_reader(
    engine, monkeypatch, item
):
    view = _View(monkeypatch, "no alias", f"SELECT id, {item} AS a FROM s.dept", history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    assert "raw-title" in str(await view.read(run, stored))
    with pytest.raises(PermissionError, match="V003.*said.*none of the functions listed"):
        await view.read(run, stored, masked=("title",), as_plain=False)


async def _derives_from_title(engine, monkeypatch, model, definition, **view_of):
    """Whether output ``a`` of the stored view is masked, and refused, as ``title`` is, while the
    view's ``id`` is as stored."""
    history = _may_keep_history(definition)
    view = _View(monkeypatch, model, definition, history=history, **view_of)
    run = engine(view.columns)
    stored = await view.build(run)
    held = run.execute("SELECT a FROM s.said").fetchall()
    assert "raw-title" in str(held).lower()
    assert sorted(await view.read(run, stored), key=repr) == sorted(held, key=repr)
    assert await view.read(run, stored, masked=("title",)) == [("MASK",), ("MASK",)]
    with pytest.raises(PermissionError, match="V003"):
        await view.read(run, stored, hidden=("title",))
    return await view.read(run, stored, "SELECT v.id FROM s.said v", masked=("title",))


#: Definitions only DuckDB builds, which matches a column's name in any letter case.
_ANY_CASE = [
    ("no alias", 'SELECT z.id, z.Title AS a FROM (SELECT id, title AS "Title" FROM s.dept) z'),
    ("no alias", 'WITH w AS (SELECT id, title AS "Title" FROM s.dept) SELECT w.id, w.Title AS a FROM w'),
    ("no alias", 'SELECT id, clean(Title) FROM (SELECT id, title AS "Title" FROM s.dept) z'),
    ("no alias", 'SELECT z.id, z."TITLE" AS a FROM (SELECT * FROM s.dept) z'),
    ("capital", "SELECT z.id, z.title AS a FROM (SELECT * FROM s.dept) z"),
    ("capital", "WITH w AS (SELECT * FROM s.dept) SELECT id, title AS a FROM w"),
    ("capital", "SELECT id, clean(title) FROM (SELECT * FROM s.dept) z"),
    # two columns of one name: DuckDB gives the later another
    ("no alias", 'SELECT z.id, z.TITLE AS a FROM (SELECT id, title AS "Title", region AS title FROM s.dept) z'),
    ("no alias", "SELECT z.id, z.title_1 AS a FROM (SELECT id, region AS title, title FROM s.dept) z"),
]  # fmt: skip


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("model, definition", _ANY_CASE)
async def test_a_name_in_another_letter_case_is_the_column_the_engine_read(
    engine, monkeypatch, model, definition
):
    ids = await _derives_from_title(engine, monkeypatch, model, definition)
    assert ids == [(1,), (2,)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "definition",
    [
        "SELECT x.id, (SELECT x.title) AS a FROM s.dept x",
        "SELECT x.id, (SELECT x.title || o.note FROM s.other o WHERE o.key = x.id) AS a FROM s.dept x",
        "SELECT x.id, q.v AS a FROM s.dept x, LATERAL (SELECT x.title AS v) q",
        "SELECT z.id, z.b AS a FROM (SELECT id, title FROM s.dept) z(id, b)",
        "SELECT x.k AS id, x.b AS a FROM s.dept x(k, b, c)",
        "WITH w(id, b) AS (SELECT id, title FROM s.dept) SELECT id, b AS a FROM w",
        "WITH W AS (SELECT * FROM s.dept) SELECT w.id, w.title AS a FROM w",
        "SELECT x.id, x::text AS a FROM s.dept x",
        "SELECT x.id, row_to_json(x)::text AS a FROM s.dept x",
        "SELECT id, (ARRAY(SELECT title FROM s.dept))::text AS a FROM s.dept",
        "SELECT id, u AS a FROM s.dept, unnest(ARRAY[title]) AS u",
        "SELECT d.id, d.title AS a FROM (s.dept d JOIN s.other o ON o.key = d.id)",
        "SELECT id, loud AS a FROM s.dept",
        "SELECT id, clean(loud) FROM s.dept",
        "SELECT id, max(title) OVER w AS a FROM s.dept WINDOW w AS (PARTITION BY id)",
        "WITH q AS (SELECT id, title FROM s.dept) SELECT id, title AS a FROM q WHERE id = 1 "
        "UNION ALL SELECT id, title FROM q WHERE id = 2",
        "WITH RECURSIVE w(id, b) AS (SELECT id, title FROM s.dept WHERE id = 1 "
        "UNION ALL SELECT id + 1, b FROM w WHERE id < 2) SELECT id, b AS a FROM w",
    ],
)
async def test_an_output_is_masked_as_what_it_is_computed_from(engine, monkeypatch, definition):
    ids = await _derives_from_title(
        engine, monkeypatch, "no alias", definition, computed=("loud", 'upper("title")')
    )
    assert ids == [(1,), (2,)]


_Q = "(SELECT key AS id, note FROM s.other) q"
_D = "s.dept d ON d.id = q.id"
#: Joins in parentheses: whatever stands first in them, each relation in them is read.
_IN_PARENTHESES = [
    f"SELECT q.id, p.t AS a FROM ({_Q} JOIN (SELECT id, title AS t FROM s.dept) p ON p.id = q.id)",
    f"SELECT q.id, t AS a FROM ({_Q} JOIN (SELECT id AS i, title AS t FROM s.dept) p ON p.i = q.id)",
    f"SELECT q.id, d.title AS a FROM ({_Q} JOIN {_D})",
    f"SELECT q.id, upper(d.title) || q.note AS a FROM ({_Q} LEFT JOIN {_D})",
    f"SELECT o.key AS id, d.title AS a FROM s.other o JOIN ({_Q} JOIN {_D}) ON o.key = q.id",
    f"SELECT o.key AS id, d.title AS a FROM s.other o LEFT JOIN ({_Q} JOIN {_D}) ON o.key = q.id",
    f"SELECT q.id, clean(d.title) FROM ({_Q} JOIN {_D})",
    f"SELECT z.id, z.title AS a FROM (SELECT q.id, d.title FROM ({_Q} JOIN {_D})) z",
    "SELECT j.i AS id, title AS a FROM ((SELECT key AS i FROM s.other) q "
    "JOIN s.dept d ON d.id = q.i) j",
    f"SELECT q.id, d.title AS a FROM (({_Q} JOIN {_D}))",
    f"SELECT q.id, d.title AS a FROM ((({_Q} JOIN {_D})))",
    f"SELECT q.id, d.title AS a FROM (({_Q} JOIN {_D}) JOIN s.other o ON o.key = q.id)",
    f"SELECT q.id, d.title AS a FROM ({_Q} CROSS JOIN LATERAL "
    "(SELECT x.title FROM s.dept x WHERE x.id = q.id) d)",
    f"SELECT o.key AS id, (SELECT d.title FROM ({_Q} JOIN {_D}) WHERE q.id = o.key) AS a "
    "FROM s.other o",
    f"SELECT q.id, z.title AS a FROM ({_Q} JOIN (SELECT * FROM s.dept) z ON z.id = q.id)",
    f"WITH w AS (SELECT * FROM s.dept) SELECT q.id, w.title AS a FROM ({_Q} JOIN w ON w.id = q.id)",
    "SELECT o.key AS id, d.title AS a FROM ((s.other o JOIN s.dept d ON d.id = o.key) "
    "JOIN s.other z ON z.key = o.key)",
    "SELECT z.k AS id, z.b AS a FROM ((SELECT id, title, region FROM s.dept)) z(k, b, c)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("definition", _IN_PARENTHESES)
async def test_a_join_in_parentheses_is_read_as_each_relation_in_it(
    engine, monkeypatch, definition
):
    ids = await _derives_from_title(engine, monkeypatch, "no alias", definition)
    assert ids == [(1,), (2,)]


_D_OF_O = "FROM s.dept d WHERE d.id = o.key"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "definition",
    [
        f"SELECT o.key AS id, q.k AS a FROM s.other o, LATERAL (SELECT d.title AS note, note AS k {_D_OF_O}) q",
        f"SELECT o.key AS id, q.k AS a FROM s.other o, LATERAL (SELECT d.title AS note, (SELECT note) AS k {_D_OF_O}) q",
        f"SELECT o.key AS id, (SELECT max(q.k) FROM (SELECT d.title AS note, upper(note) AS k {_D_OF_O}) q) AS a FROM s.other o",
        "SELECT o.key AS id, q.k AS a FROM s.other o, LATERAL (SELECT d.title AS note, note AS k "
        "FROM (SELECT * FROM s.dept) d WHERE d.id = o.key) q",
    ],
)  # fmt: skip
async def test_a_name_an_item_before_it_has_is_read_as_that_item_too(
    engine, monkeypatch, definition
):
    ids = await _derives_from_title(engine, monkeypatch, "no alias", definition)
    assert ids == [(1,), (2,)]


_FIELDS = "(SELECT key, struct_pack(v := note) AS note FROM s.other)"
_TITLE_FIELD = "struct_pack(v := d.title) AS note"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "definition",
    [
        "SELECT o.key AS id, q.k AS a FROM s.other o JOIN s.other alias ON alias.key = o.key, "
        f"LATERAL (SELECT d.title AS note, alias.note AS k {_D_OF_O}) q",
        f"SELECT o.key AS id, q.k AS a FROM {_FIELDS} alias JOIN s.other o ON o.key = alias.key, "
        f"LATERAL (SELECT {_TITLE_FIELD}, alias.note.v AS k {_D_OF_O}) q",
        f"SELECT o.key AS id, q.k AS a FROM {_FIELDS} alias JOIN s.other o ON o.key = alias.key, "
        f"LATERAL (SELECT {_TITLE_FIELD}, lower(alias.note.v) AS k {_D_OF_O}) q",
        f'SELECT o.key AS id, q.k AS a FROM {_FIELDS} "Alias" JOIN s.other o ON o.key = "Alias".key, '
        f'LATERAL (SELECT {_TITLE_FIELD}, "Alias".note.v AS k {_D_OF_O}) q',
        f"SELECT o.key AS id, (SELECT max(q.k) FROM (SELECT {_TITLE_FIELD}, alias.note.v AS k "
        f"{_D_OF_O}) q) AS a FROM {_FIELDS} alias JOIN s.other o ON o.key = alias.key",
        # no relation stands beside the items
        "SELECT alias.key AS id, q.k AS a FROM s.other alias JOIN s.dept d ON d.id = alias.key, "
        "LATERAL (SELECT d.title AS note, alias.note AS k) q",
    ],
)  # fmt: skip
async def test_a_relation_named_as_the_items_are_is_read_as_that_relation(
    engine, monkeypatch, definition
):
    """DuckDB reads ``alias.x`` as the select item ``x`` where the relation ``alias`` is of a
    statement around it."""
    view = _View(monkeypatch, "no alias", definition, history=_may_keep_history(definition))
    run = engine(view.columns)
    stored = await view.build(run)
    assert await view.read(run, stored) == [("n",), ("n",)]
    assert await view.read(run, stored, definition) == [(1, "n"), (2, "n")]
    assert "title" not in str(await view.read(run, stored, masked=("title",)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "definition",
    [
        "SELECT y.id, (SELECT title FROM s.dept w(t, r, l) WHERE t = y.id) AS a "
        "FROM (SELECT key AS id, note AS title FROM s.other) y",
        "SELECT y.id, q.k AS a FROM (SELECT key AS id, note AS title FROM s.other) y, "
        "LATERAL (SELECT title AS k FROM s.dept w(t, r, l) WHERE t = y.id) q",
        "SELECT q.id, q.k AS a FROM LATERAL (SELECT t AS id, t::text AS title, title AS k "
        "FROM s.dept w(t, region, l)) q",
    ],
)
async def test_a_column_named_anew_is_read_by_the_name_it_had(engine, monkeypatch, definition):
    ids = await _derives_from_title(engine, monkeypatch, "no alias", definition)
    assert ids == [(1,), (2,)]


#: Forms the lineage has no case for: a star that renames or leaves out, a table turned on its
#: side, a function and a reuse of an output's name known to one engine.
_NOT_KNOWN = [
    "SELECT id, a FROM (SELECT * RENAME (title AS a) FROM s.dept) z",
    "SELECT id, a FROM (SELECT * EXCLUDE (region) FROM s.dept) AS z(id, a)",
    "SELECT id, v AS a FROM s.dept UNPIVOT (v FOR k IN (title)) AS u",
    "SELECT id, list_aggregate([title], 'string_agg', '') AS a FROM s.dept",
    "SELECT id, title AS b, b || '' AS a FROM s.dept",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("definition", _NOT_KNOWN)
async def test_a_form_not_known_is_masked_as_all_it_may_hold(engine, monkeypatch, definition):
    outputs = ("id", "b", "a") if " AS b" in definition else ("id", "a")
    await _derives_from_title(engine, monkeypatch, "no alias", definition, outputs=outputs)


def _new_form(**args: exp.Expr) -> exp.Expression:
    """An expression no release of the parser gives: sqlglot's bare base class, which the parser
    never builds. Not a subclass of it here: sqlglot's compiled build refuses an interpreted
    subclass of a compiled class (REQ-2242)."""
    return exp.Expression(**args)


def _lineage(definition, views=None, of=output_lineage, **how):
    columns = {1: ("id", "title"), 2: ("key", "note")}
    return of(
        definition,
        {"s.dept": 1, "s.other": 2},
        lambda table_id: {c: c for c in columns[table_id]},
        lambda _table_id, column: column.name.lower(),
        views or {},
        {},
        {},
        **how,
    )


_ALL_OF_DEPT = {(1, "id"), (1, "title")}


@pytest.mark.parametrize(
    "said",
    ["nowhere", "x.nowhere", "y.id", "brand_new('title')", "COLUMNS('t.*')", "(SELECT nowhere)"],
)
def test_what_is_not_placed_derives_from_everything_in_sight(said):
    assert _lineage(f"SELECT id, {said} AS a FROM s.dept x").of("a") == _ALL_OF_DEPT


@pytest.mark.parametrize(
    "definition, derived",
    [
        ("SELECT (SELECT max(title) FROM s.dept) AS b, b AS a FROM s.other",
         {(1, "title"), (2, "key"), (2, "note")}),
        ("SELECT o.key, q.a FROM s.other o, LATERAL (SELECT (SELECT max(title) FROM s.dept) "
         "AS note, note AS a) q", {(1, "title"), (2, "note")}),
        ("SELECT upper(note) AS note, note AS a FROM s.other", {(2, "note")}),
        ("SELECT q.a FROM s.other alias, LATERAL (SELECT title AS note, alias.note AS a "
         "FROM s.dept) q", {(1, "title"), (2, "note")}),
        ("SELECT q.a FROM s.other alias, LATERAL (SELECT title AS note, alias.note.v AS a "
         "FROM s.dept) q", {(1, "title"), (2, "note")}),
        ("SELECT q.a FROM s.other alias, LATERAL (SELECT title AS note, alias.note.v.w AS a "
         "FROM s.dept) q", {(1, "title"), (2, "note")}),
        ("SELECT q.a FROM s.other o, LATERAL (SELECT note AS a, title AS note FROM s.dept) q",
         {(2, "note")}),
    ],
)  # fmt: skip
def test_the_name_of_an_item_derives_from_what_that_item_does(definition, derived):
    assert _lineage(definition).of("a") == derived


@pytest.mark.parametrize(
    "definition, derived",
    [
        # joined to a named group, it is read by its own name, not the one around the statement
        ("SELECT (SELECT d.title FROM ((s.other o JOIN s.other e ON true) j JOIN s.dept d ON true)) "
         "AS a FROM (SELECT note AS title FROM s.other) d", {(1, "title")}),
        ("SELECT z.b AS a FROM ((SELECT id, title FROM s.dept) q) z(k, b)", {(1, "title")}),
        ("SELECT z.c AS a FROM ((SELECT id, title FROM s.dept) q JOIN s.other o ON true) z(k, b, c)",
         {(2, "key")}),
        ("SELECT z.k AS a FROM ((SELECT * FROM s.dept) PIVOT (max(title) FOR id IN (1))) z(k)",
         {(1, "id"), (1, "title")}),
    ],
)  # fmt: skip
def test_a_group_in_parentheses_gives_the_columns_of_all_it_holds(definition, derived):
    assert _lineage(definition).of("a") == derived


@pytest.mark.parametrize(
    "relation",
    ["((s.dept d JOIN s.other o ON o.key = d.id))", "((SELECT 1 AS n) q JOIN s.dept d ON true)"],
)
def test_a_join_wherever_an_expression_holds_one_is_read_whole(monkeypatch, relation):
    group = parsed_view(f"SELECT * FROM {relation}").args["from_"].this
    for held in (group, group.this):
        tree = exp.select(exp.alias_(_new_form(this=held.copy()), "a")).from_("s.other")
        monkeypatch.setattr(transform_view_rules, "parsed_view", lambda _definition, t=tree: t)
        assert _lineage("").of("a") >= _ALL_OF_DEPT


def test_an_expression_of_a_new_class_derives_from_everything_in_sight(monkeypatch):
    tree = exp.select("id", exp.alias_(_new_form(), "a")).from_("s.dept")
    monkeypatch.setattr(transform_view_rules, "parsed_view", lambda _definition: tree)
    assert _lineage("").of("a") == _ALL_OF_DEPT


def _with_new_clause(definition, named, clause, views=None):
    """``definition`` and each of ``views`` as parsed, where each query that reads the table
    ``named`` has a ``clause`` no release of the parser gives."""
    given = {}
    for said in (definition, *(views or {}).values()):
        tree = given[said] = _parsed(said)
        for table in tree.find_all(exp.Table):
            if table.name == named:
                table.find_ancestor(exp.Select).set("brand_new", _parsed(f"SELECT {clause}"))
    return given


_parsed = transform_view_rules.parsed_view


@pytest.mark.parametrize(
    "definition, clause, derived",
    [
        ("SELECT (SELECT max(note) FROM s.other) AS a FROM s.dept", "title", {(1, "title")}),
        ("SELECT (SELECT max(note) FROM s.other) AS a FROM s.dept x", "x.title", {(1, "title")}),
        ("SELECT note AS a FROM s.other", "(SELECT title FROM s.dept)", {(1, "title")}),
        ("SELECT note AS a FROM s.other", "(SELECT count(*) FROM (SELECT title FROM s.dept) z)",
         _ALL_OF_DEPT),
        ("SELECT note AS a FROM s.other", "(SELECT z.* FROM s.dept z)", _ALL_OF_DEPT),
        ("SELECT note AS a FROM s.other", "(SELECT z.k FROM (SELECT title AS k FROM s.dept) z)",
         _ALL_OF_DEPT),
        ("SELECT note AS a FROM s.other", "(SELECT z.id FROM (SELECT title AS id FROM s.dept) z)",
         _ALL_OF_DEPT),
        ("SELECT note AS a FROM s.other", "(SELECT z.id FROM s.dept z(k, id))", _ALL_OF_DEPT),
        ("SELECT note AS a FROM s.other", "(SELECT dept FROM s.dept)", _ALL_OF_DEPT),
        ("SELECT note AS a FROM s.other", "(SELECT z.id FROM brand_new('s.dept') z)", {UNPLACED}),
        ("SELECT note AS a FROM s.other", "(SELECT max FROM (SELECT max(title) FROM s.dept) z)",
         _ALL_OF_DEPT),
        ("SELECT q.a FROM (SELECT note AS a FROM s.other) q", "(SELECT title FROM s.dept)",
         {(1, "title")}),
        ("WITH q AS (SELECT note FROM s.other) SELECT count(*) AS a FROM q",
         "(SELECT title FROM s.dept)", {(1, "title")}),
        ("SELECT count(*) AS a FROM s.held", "(SELECT title FROM s.dept)", {(1, "title")}),
    ],
)  # fmt: skip
def test_a_clause_not_known_gives_every_output_what_its_names_may_mean(
    monkeypatch, definition, clause, derived
):
    """Wherever a query has one, and whatever of that query is read."""
    views = {"s.held": "SELECT note FROM s.other"}
    trees = _with_new_clause(definition, "other", clause, views)
    monkeypatch.setattr(transform_view_rules, "parsed_view", lambda said: trees[said].copy())
    found = _lineage(definition, views)
    assert found.of("a") >= derived
    if derived != _ALL_OF_DEPT:
        assert (1, "id") not in found.of("a")


def test_what_a_qualify_tests_is_told_by_every_output():
    found = _lineage(
        "SELECT id, 'k' AS a FROM s.dept QUALIFY row_number() OVER (ORDER BY title) = 1"
    )
    assert {o.name: o.lineage for o in found.outputs} == {"id": _ALL_OF_DEPT, "a": {(1, "title")}}


def test_a_clause_not_known_after_parentheses_is_read_too(monkeypatch):
    tree = _parsed("SELECT note, ((SELECT 'k')) AS a FROM s.other")
    tree.selects[1].this.set("brand_new", _parsed("SELECT title FROM s.dept"))
    monkeypatch.setattr(transform_view_rules, "parsed_view", lambda _definition: tree)
    assert _lineage("").of("a") == {(1, "title")}


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT id AS a FROM s.dept ORDER BY title LIMIT 1",
        "SELECT min(id) AS a FROM s.dept GROUP BY title",
        "SELECT d.id AS a FROM s.dept d JOIN s.other o ON o.note = d.title",
        "SELECT a FROM (SELECT * EXCLUDE (title) RENAME (id AS a) FROM s.dept) z",
        "SELECT d.id AS a, count(*) AS n FROM s.dept d GROUP BY ALL",
        "SELECT z.a FROM (SELECT id AS a, sum(id) OVER w AS n FROM s.dept WINDOW w AS "
        "(ORDER BY title)) z",
    ],
)
def test_what_orders_folds_or_joins_the_rows_of_a_view_gives_its_outputs_nothing(definition):
    assert _lineage(definition).of("a") == {(1, "id")}


@pytest.mark.parametrize(
    "relation", ["s.unregistered", "brand_new('s.dept')", "s.other, brand_new('s.dept')"]
)
def test_rows_of_no_registered_table_are_told_apart(relation):
    assert UNPLACED in _lineage(f"SELECT z.a AS a FROM {relation} AS z(a)").of("a")


def test_a_constant_derives_from_nothing():
    found = _lineage("SELECT id, count(*) OVER () AS n, 'x' || 1 AS c, now() AS t FROM s.dept")
    assert {o.name: o.lineage for o in found.outputs} == {
        "id": {(1, "id")},
        "n": set(),
        "c": set(),
        "t": set(),
    }


@pytest.mark.asyncio
async def test_rows_not_told_whose_they_are_are_refused_a_reader_with_rules(engine, monkeypatch):
    view = _View(monkeypatch, "no alias", "SELECT id, title AS a FROM s.dept", history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    not_told = _lineage("SELECT z.a AS a FROM s.unregistered AS z(a)")
    monkeypatch.setattr(transform_view_rules, "output_lineage", lambda *_a, **_k: not_told)
    assert await view.read(run, stored) == [("raw-title",), ("two-title",)]
    with pytest.raises(PermissionError, match="V003"):
        await view.read(run, stored, masked=("region",))


@pytest.mark.parametrize(
    "joined, held",
    [
        ("s.other o ON true", "label"),
        ("s.other o ON true JOIN s.wider w ON true", None),
        ("s.other o JOIN s.wider w ON true ON true", None),
    ],
)
def test_a_star_beside_a_column_gives_the_columns_of_every_table_joined(monkeypatch, joined, held):
    """The output named as another column a star gives is not taken for the column it holds."""
    columns = {1: ("id", "title"), 2: ("key", "note"), 3: ("a", "label")}
    for name, does in {
        "stored_view_names": lambda _gov, table_id: {c: c for c in columns[table_id]},
        "stored_view_column": lambda _gov, _table_id, column: column.name,
        "rule_column": lambda _gov, _table_id, column: column,
        "view_table_ids": lambda _table_map, _views: {},
    }.items():
        monkeypatch.setattr(stage2, name, does)
    gov = SimpleNamespace(table_map={"s.dept": 1, "s.other": 2, "s.wider": 3})
    definition = f"SELECT *, d.title AS label FROM s.dept d JOIN {joined}"
    assert transform_view_rules.stored_beside(definition, 1, "title", gov, {}, {}, {}) == held


@pytest.mark.parametrize(
    "beside, held",
    [
        ("SELECT * FROM s.wider", "abc"),
        ("SELECT COLUMNS(*) FROM s.wider", "abc"),
        ("SELECT * EXCLUDE (c) FROM s.wider", "b"),
    ],
)
def test_a_view_read_by_a_recursive_query_keeps_what_its_body_reads(beside, held):
    """Its rows are first found while the query's own are not, and no less is kept of them."""
    columns = {1: ("id", "title"), 2: ("key", "note"), 3: ("a", "b", "c")}
    found = output_lineage(
        "WITH RECURSIVE w AS (SELECT id, a FROM s.narrow UNION ALL "
        "SELECT id + 1, a FROM w WHERE id < 2) SELECT id, a FROM w",
        {"s.dept": 1, "s.other": 2, "s.wider": 3},
        lambda table_id: {c: c for c in columns[table_id]},
        lambda _table_id, column: column.name.lower(),
        {"s.narrow": f"SELECT key AS id, note AS a FROM s.other UNION ALL {beside}"},
        {},
        {},
    )
    assert found.of("a") >= {(2, "note"), *((3, c) for c in held)}


# --- a name bound anew ----------------------------------------------------------------------------


def _open_writes() -> GovernanceContext:
    """Tables with a column ``town``, one named so and one ``alias``, served whole and written freely."""
    gov = GovernanceContext(role_id=_READER)
    gov.table_map = {"s.person": 1, "s.town": 2, "s.alias": 3}
    columns = [("id", "integer"), ("town", "varchar"), ("title", "varchar")]
    operations = ("update", "delete", "insert")
    gov.all_columns = {t: columns for t in (1, 2, 3)}
    gov.visible_columns = {t: None for t in (1, 2, 3)}
    gov.can_write = True
    gov.pk_columns = {t: ["id"] for t in (1, 2, 3)}
    gov.write_ops = {t: frozenset(operations) for t in (1, 2, 3)}
    gov.write_returns_rows = {t: True for t in (1, 2, 3)}
    gov.write_refused_forms = {t: frozenset() for t in (1, 2, 3)}
    grant = {"role": _READER, "columns": [c for c, _ in columns], "filter": None, "check": None}
    gov.write_grants = {
        t: {o: {"operation": o, "presets": {}, **grant} for o in operations} for t in (1, 2, 3)
    }
    return gov


_ONE = "EXISTS (SELECT 1 FROM {t} x WHERE x.id = {a}.id AND x.id = 1)"
_LARGEST = "(SELECT max(x.title || {a}.title) FROM {t} x WHERE x.id = {a}.id)"
#: A write that returns rows with a query in it, the rows it returns and those it leaves.
_RETURNING_WRITES = {
    "update, where": (
        f"UPDATE {{target}} SET title = 'set' WHERE {_ONE} RETURNING {{a}}.title",
        [("set",)],
        [(1, "set"), (2, "two")],
    ),
    "update, set": (
        "UPDATE {target} SET title = (SELECT {a}.town || x.title FROM {t} x WHERE x.id = {a}.id) "
        "WHERE {a}.id = 1 RETURNING {a}.title",
        [("Aone",)],
        [(1, "Aone"), (2, "two")],
    ),
    "update, returning": (
        "UPDATE {target} SET town = 'set' WHERE {a}.id = 1 RETURNING " + _LARGEST,
        [("oneone",)],
        [(1, "one"), (2, "two")],
    ),
    "delete, where": (
        f"DELETE FROM {{target}} WHERE {_ONE} RETURNING {{a}}.id",
        [(1,)],
        [(2, "two")],
    ),
    "delete, returning": (
        "DELETE FROM {target} WHERE {a}.id = 1 RETURNING "
        "(SELECT max(x.id) FROM {t} x WHERE x.id > {a}.id)",
        [(2,)],
        [(2, "two")],
    ),
    "insert, returning": (
        "INSERT INTO {target} (id, town, title) VALUES (9, 'C', 'new') RETURNING "
        "(SELECT max(x.id) FROM {t} x WHERE x.id < {a}.id)",
        [(2,)],
        [(1, "one"), (2, "two"), (9, "new")],
    ),
    "insert, conflict": (
        "INSERT INTO {target} (id, town, title) VALUES (1, 'C', 'new') ON CONFLICT (id) "
        "DO UPDATE SET title = EXCLUDED.title RETURNING (SELECT {a}.title)",
        [("new",)],
        [(1, "new"), (2, "two")],
    ),
}


#: What a write's target is and the alias it goes by.
_TARGETS = [("s.person", a) for a in ("alias", "town", "p")] + [("s.alias", ""), ("s.town", "")]


@pytest.mark.parametrize(
    "table, alias, does",
    [
        (table, alias, does)
        for table, alias in _TARGETS
        for does in _RETURNING_WRITES
        if not (alias and does.startswith("insert"))  # an INSERT names its target itself
    ],
)
@pytest.mark.parametrize("on", ["duckdb", "postgres"])
def test_a_write_that_returns_rows_runs_whatever_its_target_is_named(
    request, on, table, alias, does
):
    said, returned, left = _RETURNING_WRITES[does]
    write = said.format(
        t=table, a=alias or table.removeprefix("s."), target=f"{table} {alias}".strip()
    )
    governed = stage2.apply_governance(sqlglot.parse_one(write, read="postgres"), _open_writes())
    if on == "duckdb":
        con = duckdb.connect()
        governed = sqlglot.transpile(governed, read="postgres", write="duckdb")[0]
    else:
        server = request.getfixturevalue("embedded_postgres")
        at = f"host=127.0.0.1 port={server.port} user={ROLE} password={PASSWORD}"
        con = psycopg.connect(f"{at} dbname=postgres")
    try:
        con.execute("CREATE SCHEMA s")
        for name in ("s.person", "s.town", "s.alias"):
            con.execute(
                f"CREATE TABLE {name}(id INT PRIMARY KEY, town VARCHAR, title VARCHAR)"  # pyright: ignore[reportArgumentType]
            )
            con.execute(f"INSERT INTO {name} VALUES (1, 'A', 'one'), (2, 'B', 'two')")  # pyright: ignore[reportArgumentType]
        assert con.execute(governed).fetchall() == returned  # pyright: ignore[reportArgumentType]
        read = f"SELECT id, title FROM {table} ORDER BY id"
        assert con.execute(read).fetchall() == left  # pyright: ignore[reportArgumentType]
    finally:
        if on == "postgres":
            con.rollback()  # nothing is kept
        con.close()


def _answered_by_duckdb(governed):
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA s")
        for table in ("s.person", "s.town"):
            con.execute(f"CREATE TABLE {table}(id INT, town VARCHAR, title VARCHAR)")
            con.execute(f"INSERT INTO {table} VALUES (1, 'A', 'one'), (2, 'B', 'two')")
        written = sqlglot.transpile(governed, read="postgres", write="duckdb")[0]
        return set(con.execute(written).fetchall())


@pytest.mark.parametrize("name", ["p", "alias"])
@pytest.mark.parametrize(
    "beside, expected",
    [
        ("(VALUES (7))", 1),
        ("json_each('{\"k\": 5}')", 2),
        ("(SELECT unnest({'id': 2}, recursive := true))", 2),
        ("(SELECT COLUMNS('^id$') + 1 FROM s.town WHERE id = 1)", 2),
    ],
    ids=["without it", "a function", "a struct", "columns picked"],
)
def test_one_alias_twice_reads_the_nearest_item_that_holds_the_column(name, beside, expected):
    """DuckDB, which knows the columns of the star, reads the outer item where the nearer has none."""
    said = (
        f"SELECT q.a FROM s.person {name}, (SELECT {name}.id AS a FROM "
        f"(SELECT y.* FROM s.town x CROSS JOIN {beside} y) {name}, s.town e) q WHERE {name}.id = 1"
    )
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="duckdb"), _open_writes())
    assert _answered_by_duckdb(governed) == {(expected,)}


@pytest.mark.parametrize("name", ["p", "alias"])
def test_an_outer_item_read_by_several_queries_is_read_by_each(name):
    said = (
        f"SELECT (SELECT {name}.title FROM (VALUES (7)) {name}) AS b, q.a FROM s.person {name}, "
        f"(SELECT {name}.id AS a FROM (SELECT y.* FROM s.town x CROSS JOIN (VALUES (7)) y) {name}, "
        f"s.town e) q WHERE {name}.id = 1"
    )
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="duckdb"), _open_writes())
    assert _answered_by_duckdb(governed) == {("one", 1)}


def _answered(request, on, write):
    """What ``write`` returns, governed, on ``on``; nothing it does is kept."""
    governed = stage2.apply_governance(sqlglot.parse_one(write, read="postgres"), _open_writes())
    if on == "duckdb":
        return _answered_by_duckdb(governed)
    server = request.getfixturevalue("embedded_postgres")
    at = f"host=127.0.0.1 port={server.port} user={ROLE} password={PASSWORD}"
    con = psycopg.connect(f"{at} dbname=postgres")
    try:
        con.execute("CREATE SCHEMA s")
        for table in ("s.person", "s.town"):
            con.execute(
                f"CREATE TABLE {table}(id INT PRIMARY KEY, town VARCHAR, title VARCHAR)"  # pyright: ignore[reportArgumentType]
            )
            con.execute(f"INSERT INTO {table} VALUES (1, 'A', 'one'), (2, 'B', 'two')")  # pyright: ignore[reportArgumentType]
        return set(con.execute(governed).fetchall())  # pyright: ignore[reportArgumentType]
    finally:
        con.rollback()
        con.close()


_AFTER = "(SELECT count(*) FROM s.town w WHERE w.id > town.id)"


@pytest.mark.parametrize(
    "write",
    [
        f"UPDATE s.town SET title = 'set' WHERE id = 1 RETURNING town, {_AFTER}",
        f"DELETE FROM s.town WHERE id = 1 RETURNING town, {_AFTER}",
        f"INSERT INTO s.town (id, town) VALUES (0, 'A') RETURNING town, {_AFTER} - 1",
        f"UPDATE s.town SET title = 'set' WHERE id = 1 RETURNING town || '', {_AFTER}",
        f"WITH q AS (UPDATE s.town SET title = 'set' WHERE id = 1 RETURNING id, town) "
        f"SELECT town, {_AFTER} FROM q town",
        f"WITH q AS (DELETE FROM s.town WHERE id = 1 RETURNING *) SELECT town, {_AFTER} FROM q town",
    ],
)
@pytest.mark.parametrize("on", ["duckdb", "postgres"])
def test_a_column_named_as_what_a_write_returns_it_of_is_that_column(request, on, write):
    assert _answered(request, on, write) == {("A", 1)}


_LATER = "(SELECT count(*) FROM s.person w WHERE w.id > title.id)"


@pytest.mark.parametrize(
    "write",
    [
        "UPDATE s.person SET title = 'set' WHERE id = 1 RETURNING id, title",
        "UPDATE s.person SET town = 'set' WHERE title = 'one' RETURNING id, title",
        "DELETE FROM s.person WHERE title = 'one' RETURNING id, title",
        "DELETE FROM s.person WHERE id = 1 RETURNING id, title AS t",
    ],
)
@pytest.mark.parametrize("on", ["duckdb", "postgres"])
def test_a_write_reads_its_own_columns_whatever_reads_its_rows(request, on, write):
    said = f"WITH q AS ({write}) SELECT title.id, {_LATER} FROM q title"
    assert _answered(request, on, said) == {(1, 1)}


_ROWS = "(SELECT struct_pack(k := title) AS title FROM s.person)"


@pytest.mark.parametrize(
    "said, expected",
    [
        ("SELECT s0.* FROM (SELECT struct_pack(k := title) AS s0 FROM s.person) z", {("one",), ("two",)}),
        # beside an item around it of the column's name
        (f"SELECT e.k FROM s.town title, LATERAL (SELECT title.* FROM {_ROWS} z) e WHERE title.id = 1",
         {("one",), ("two",)}),
    ],
)  # fmt: skip
def test_a_star_over_a_column_gives_its_fields(said, expected):
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="duckdb"), _open_writes())
    assert _answered_by_duckdb(governed) == expected


@pytest.mark.parametrize("name", ["p", "alias"])
@pytest.mark.parametrize(
    "nearer",
    [
        "(SELECT x.* RENAME (town AS note) FROM s.town x)",
        "(SELECT * RENAME (town AS note) FROM s.town)",
        "(SELECT unnest(struct_pack(note := town)) FROM s.town)",
        "(SELECT id, town AS note FROM s.town)",
        "(SELECT id FROM s.town UNION ALL BY NAME SELECT town AS note FROM s.town)",
    ],
)
def test_a_name_its_nearer_relation_gives_is_read_of_that_relation(name, nearer):
    said = (
        f"SELECT {name}.id, (SELECT max({name}.note) FROM {nearer} {name}) AS a "
        f"FROM (SELECT id, title AS note FROM s.person) {name}"
    )
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="duckdb"), _open_writes())
    assert _answered_by_duckdb(governed) == {(1, "B"), (2, "B")}


@pytest.mark.parametrize(
    "said, expected",
    [
        ("SELECT y.title FROM s.person y(title)", {(1,), (2,)}),
        ("SELECT title FROM s.person y(n, title)", {("A",), ("B",)}),
    ],
)
def test_a_name_the_statement_gives_two_columns_is_the_first(said, expected):
    """As DuckDB reads it; PostgreSQL refuses it."""
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="duckdb"), _open_writes())
    assert _answered_by_duckdb(governed) == expected


#: Rows with one column, ``zq``: as the statement says, and as the engine alone knows.
_COLUMNS_KNOWN = (
    "(SELECT y.* EXCLUDE (w) FROM s.other x CROSS JOIN (SELECT 2 AS zq, 3 AS w) y WHERE x.key = 1)"
)
_COLUMNS_UNNESTED = (
    "(SELECT y.* FROM s.other x CROSS JOIN (SELECT unnest({'zq': 2}, recursive := true)) y "
    "WHERE x.key = 1)"
)
_COLUMNS_UNKNOWN = "(SELECT unnest(m, recursive := true) FROM (SELECT {'zq': 2} AS m) z)"


def _reads_an_item(item, read, nearer, clause="WHERE {} LIKE '%title%'"):
    return (
        f"SELECT alias.key AS id, q.k AS a FROM s.other alias, LATERAL (SELECT {item}, 'x' AS k "
        f"FROM {nearer} alias, s.dept d {clause.format(read)}) q"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "item", ["d.title AS note", "d.* RENAME (title AS note)", "(SELECT d.title) AS note"]
)
async def test_an_item_does_not_choose_the_rows_of_a_stored_view(engine, monkeypatch, item):
    view = _View(
        monkeypatch, "no alias", _reads_an_item(item, "alias.note", _COLUMNS_KNOWN), history=True
    )
    run = engine(view.columns)
    stored = await view.build(run)
    assert await view.read(run, stored) == []
    with pytest.raises(PermissionError, match="V005"):
        await view.read(run, stored, masked=("title",))


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "item, read, nearer",
    [
        ("d.title AS note", "alias.note", _COLUMNS_UNKNOWN),
        ("d.title AS note", "alias.note", _COLUMNS_UNNESTED),
        ("d.* RENAME (title AS note)", "alias.note", _COLUMNS_UNNESTED),
        ("(SELECT d.title) AS note", "alias.note", _COLUMNS_UNNESTED),
        ("d.* RENAME (title AS note)", "alias.note", _COLUMNS_UNKNOWN),
        ("* RENAME (title AS note)", "alias.note", _COLUMNS_UNKNOWN),
        ("d.* REPLACE (d.title AS note)", "alias.note", _COLUMNS_UNKNOWN),
        ("(SELECT d.title) AS note", "alias.note", _COLUMNS_UNKNOWN),
        ("struct_pack(v := d.title) AS note", "alias.note.v", _COLUMNS_KNOWN),
        ("struct_pack(v := d.title) AS note", "alias.note.v", _COLUMNS_UNKNOWN),
        ("struct_pack(v := d.title) AS note", "(alias.note).v", _COLUMNS_UNKNOWN),
    ],
)
@pytest.mark.parametrize("clause", ["WHERE {} LIKE '%title%'", "ORDER BY {} DESC LIMIT 1"])
async def test_a_stored_view_an_item_would_choose_the_rows_of_is_not_built(
    engine, monkeypatch, item, read, nearer, clause
):
    definition = _reads_an_item(item, read, nearer, clause)
    view = _View(monkeypatch, "no alias", definition, history=True)
    with pytest.raises((duckdb.BinderException, sql_validator.GovernanceRefused)) as refused:
        await view.build(engine(view.columns))
    assert isinstance(refused.value, duckdb.BinderException) or "V003" in str(refused.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("nearer", ["", f"{_COLUMNS_UNKNOWN} alias, "])
@pytest.mark.parametrize(
    "clause", ["WHERE {} = 'n'", "JOIN s.other w ON {} = 'n'", "ORDER BY {} = 'n' DESC LIMIT 2"]
)
async def test_a_field_of_an_item_around_it_is_read_beside_an_item_of_its_name(
    engine, monkeypatch, nearer, clause
):
    definition = (
        f"SELECT alias.key AS id, q.k AS a FROM {_FIELDS} alias, LATERAL (SELECT {_TITLE_FIELD}, "
        f"'x' AS k FROM {nearer}s.dept d {clause.format('alias.note.v')}) q WHERE alias.key = 1"
    )
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    assert set(await view.read(run, stored)) == {("x",)}


class _Expanded(_View):
    """``s.plain``, a view read by its definition."""

    def state(self, *args, **kwargs):
        st = super().state(*args, **kwargs)
        st.view_sql_map["s.plain"] = self.definition
        return st


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("name", ["d", "alias"])
@pytest.mark.parametrize("nearer", [_COLUMNS_KNOWN, _COLUMNS_UNNESTED])
async def test_a_view_gives_no_column_its_reader_is_not_served(engine, monkeypatch, name, nearer):
    definition = (
        f"SELECT {name}.id, (SELECT {name}.title FROM {nearer} {name}) AS p, 'x' AS q "
        f"FROM s.dept {name}"
    )
    view = _Expanded(monkeypatch, "no alias", definition, inner={})
    run = engine(view.columns)
    said = "SELECT v.p FROM s.plain v"
    assert await view.read(run, (), said) == [("raw-title",), ("two-title",)]
    try:
        rows = await view.read(run, (), said, hidden=("title",))
    except duckdb.BinderException:
        return
    except sql_validator.GovernanceRefused as refused:
        assert "V003" in str(refused)
        return
    assert "title" not in str(rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("read", ["title.*", "title.k AS k, title.id AS id"])
async def test_a_column_named_as_an_item_around_it_is_not_that_items_row(engine, monkeypatch, read):
    definition = (
        f"SELECT title.id, p.k AS p, 'x' AS q FROM s.dept title LEFT JOIN (SELECT {read} FROM "
        "(SELECT struct_pack(k := note, id := key) AS title FROM s.other) z) p ON p.id = title.id"
    )
    view = _Expanded(monkeypatch, "no alias", definition, inner={})
    run = engine(view.columns)
    for hidden in ((), ("title",)):
        assert await view.read(run, (), "SELECT v.p FROM s.plain v", hidden=hidden) == [("n",)] * 2


@pytest.mark.parametrize(
    "having",
    [
        "max(alias.title) = 'one'",
        "count(*) FILTER (WHERE alias.title = 'one') > 0",
        "product(length(alias.title)) > 0",
    ],
)
def test_an_aggregate_a_having_tests_reads_the_item_around_it(having):
    said = (
        "SELECT q.k FROM s.person alias, LATERAL (SELECT d.town AS title, d.town AS k "
        f"FROM s.town d GROUP BY d.town HAVING {having}) q WHERE alias.id = 1"
    )
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="duckdb"), _open_writes())
    assert _answered_by_duckdb(governed) == {("A",), ("B",)}


@pytest.mark.parametrize("clause", ["", " WHERE alias.v = 'A'", " WHERE alias.id = 1"])
def test_a_name_the_item_around_it_does_not_have_is_the_select_items(clause):
    said = (
        "SELECT q.k FROM s.person alias, LATERAL (SELECT d.town AS v, alias.v AS k "
        f"FROM s.town d{clause}) q WHERE alias.id = 1"
    )
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="duckdb"), _open_writes())
    assert _answered_by_duckdb(governed) == ({("A",)} if "v" in clause else {("A",), ("B",)})


#: What a query over ``s.known``, ``x``, may select, on both engines; then on each alone.
_SELECTED = (
    "x.note", "(x.note)", "((x.note))", "x.note AS n", "(x.note)::text", 'x.note COLLATE "C"',
    "upper(x.note)", "x.note || ''", "max(x.note)", "max(x.note) OVER ()", "trim(x.note)",
    "max(x.note) FILTER (WHERE true)", "row_number() OVER ()", "lpad(x.note, 2)", "random()",
    "(SELECT title FROM s.beside)", "(SELECT max(title) AS note FROM s.beside)", "x.l[1]",
    "EXISTS (SELECT 1 FROM s.beside)", "ARRAY[x.note]", "bool_or(true)", "current_date",
    "CASE WHEN true THEN 'a' ELSE x.note END", "x.id + 1", "1", "'note'", "NULL", "count(*)",
    "unnest(x.l)", "unnest(x.l) AS n", "x.*", "*", "*, 1 AS q", "x.*, x.*", "x.note AS n, *",
)  # fmt: skip
_SELECTED_ON = {
    "duckdb": (
        "x.* LIKE 'no%'", "x.* NOT LIKE 'zz%'", "* ILIKE 'NO%'", "x.* GLOB 'n*'",
        "* EXCLUDE (note)", "x.* EXCLUDE (x.note)", "* RENAME (note AS n)",
        "* RENAME (x.note AS n)", "* REPLACE (upper(note) AS note)", "x.st.note", "(x.st).note",
        "* EXCLUDE (town) RENAME (note AS n)", "COLUMNS('note')", "COLUMNS('note') AS c",
        "COLUMNS('(n)ote') AS \"\\1x\"", "upper(COLUMNS('note'))", "unnest(x.st)",
        "unnest(x.st) AS q", "(unnest(x.st))", "(unnest(x.st)) AS q", "x.st['note']",
        "unnest(struct_pack(note := town))", "(unnest(struct_pack(note := town)))",
        "unnest([struct_pack(note := town)], recursive := true)", "list(x.note)",
        "struct_extract(x.st, 'note')", "struct_pack(note := town)", "x.note.upper()",
    ),
    "postgres": (
        "x.st ->> 'note'", "(jsonb_each(x.st)).*", "(jsonb_each(x.st)).key", "jsonb_each(x.st)",
        "json_agg(x.note)", "(x).note", "(x).*", "x", "x::text",
        "interval '1' day", "date '2020-01-01'", "session_user", "extract(year from now())",
        "percentile_cont(0.5) WITHIN GROUP (ORDER BY x.id)", "position('a' in x.note)",
    ),
}  # fmt: skip
#: Queries whose columns are of more than one select item, or of a FROM item of its own kind.
_GIVEN = (
    "SELECT * FROM s.known x JOIN s.beside y USING (id)",
    "SELECT * FROM s.known x NATURAL JOIN s.beside y",
    "SELECT y.* FROM s.known x JOIN s.beside y USING (id)",
    "SELECT * FROM (SELECT * FROM s.known) x(a)",
    "SELECT * FROM (SELECT (x.note)::text, id FROM s.known x) z(a)",
    "WITH w(k) AS (SELECT note, id FROM s.known) SELECT * FROM w z(q)",
    "SELECT * FROM unnest(ARRAY[1, 2]) u(v)",
    "SELECT * FROM unnest(ARRAY[1, 2]) WITH ORDINALITY u(v)",
    "SELECT * FROM unnest(ARRAY[1, 2]) WITH ORDINALITY u(v, o)",
    "SELECT * FROM generate_series(1, 2) g",
    "SELECT * FROM generate_series(1, 2) WITH ORDINALITY g(v)",
    "SELECT * FROM s.known x, unnest(x.l) WITH ORDINALITY u(v, o)",
    "SELECT * FROM (VALUES (1, 2)) v(a)",
    "SELECT note FROM s.known UNION ALL SELECT title FROM s.beside",
)
_GIVEN_ON = {
    "duckdb": (
        "SELECT * EXCLUDE (x.note) FROM s.known x JOIN s.known y ON true",
        "SELECT * RENAME (x.note AS n) FROM s.known x JOIN s.known y ON true",
        "SELECT * EXCLUDE (id) FROM s.known x JOIN s.beside y USING (id)",
        'SELECT * FROM (SELECT note AS "Note", town AS note FROM s.known) z',
        "SELECT note FROM s.known UNION ALL BY NAME SELECT title FROM s.beside",
    ),
    "postgres": (
        "SELECT * FROM jsonb_each('{\"a\": 1}') j(k)",
        "SELECT * FROM ROWS FROM (generate_series(1, 2), generate_series(1, 2)) r(a)",
    ),
}
_KNOWN_ROWS = (
    "CREATE SCHEMA s; CREATE TABLE s.known(id INT, note VARCHAR, town VARCHAR, st {st}, "
    "l VARCHAR[]); INSERT INTO s.known VALUES (1, 'n', 't', {value}, ARRAY['a']); "
    "CREATE TABLE s.beside(id INT, title VARCHAR); INSERT INTO s.beside VALUES (1, 'a')"
)


def _columns_given(on, request, said):
    """The names ``on`` gives the columns of the statement ``said``, as it is written for it."""
    tree = sqlglot.parse_one(said, read=on)
    if on == "duckdb":
        with duckdb.connect() as con:
            con.execute(_KNOWN_ROWS.format(st="STRUCT(note VARCHAR)", value="{'note': 'x'}"))
            text = T.written(T.duckdb_lowered(tree, generated=True), "duckdb")
            return [d[0].lower() for d in con.execute(text).description or ()]
    server = request.getfixturevalue("embedded_postgres")
    at = f"host=127.0.0.1 port={server.port} user={ROLE} password={PASSWORD} dbname=postgres"
    with psycopg.connect(at) as con:
        con.execute(_KNOWN_ROWS.format(st="JSONB", value="'{}'"))  # pyright: ignore[reportArgumentType]
        given = con.execute(tree.sql("postgres")).description or ()  # pyright: ignore[reportArgumentType]
        con.rollback()
    return [d.name.lower() for d in given]


@pytest.mark.parametrize(
    "on, said",
    [
        (on, said)
        for on in ("duckdb", "postgres")
        for said in (
            *(f"SELECT {item} FROM s.known x" for item in (*_SELECTED, *_SELECTED_ON[on])),
            *_GIVEN,
            *_GIVEN_ON[on],
        )
    ],
)
def test_the_columns_a_query_is_known_to_give_are_those_the_engine_gives(request, on, said):
    held = {"known": {"id", "note", "town", "st", "l"}, "beside": {"id", "title"}}
    known = stage2._query_columns(sqlglot.parse_one(said, read=on), lambda t: held.get(t.name))
    given = _columns_given(on, request, said)
    assert [n for n in given if known.has_name(n) is False] == []
    assert [names for names in known.named if not names & set(given)] == []


# --- a star that gives fewer columns, or others ---------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.parametrize("option", ["EXCLUDE ({1})", "RENAME ({1} AS k)", "REPLACE ('x' AS {1})"])
@pytest.mark.parametrize("of", ["*", "z.*"])
async def test_a_star_with_an_option_is_masked_column_by_column(
    engine, monkeypatch, model, option, of
):
    first, second = (f'"{name}"' for name in _published(model))
    star = f"{of} {option.format(first, second)}"
    kept = option.startswith("REPLACE")
    outputs = ("id", first.strip('"'), *((second.strip('"'),) if kept else ()))
    outputs += ("k",) if option.startswith("RENAME") else ()
    definition = f"SELECT {star} FROM s.dept z"
    view = _View(monkeypatch, model, definition, history=True, outputs=outputs)
    run = engine(view.columns)
    stored = await view.build(run)
    whole = await view.read(run, stored, "SELECT v.* FROM s.said v")
    column = {out: c for out, c in zip((first, second), view.columns)}
    for masked, others in ((column[first], ()), (column[second], ("k",))):
        read = await view.read(run, stored, "SELECT v.* FROM s.said v", masked=(masked,))
        hit = {first.strip('"')} if masked == column[first] else set(others) & set(outputs)
        for was, now in zip(whole, read):
            assert now == tuple("MASK" if o in hit else w for o, w in zip(outputs, was))


@pytest.mark.parametrize(
    "star, derived",
    [
        ("* EXCLUDE (x.title)", {"id": {(1, "id"), (2, "id")}, "title": {(2, "title")}}),
        ("x.* EXCLUDE (id)", {"title": {(1, "title")}}),
        ("* EXCLUDE (id) REPLACE (upper(x.title) AS title)", {"title": {(1, "title")}}),
        ("x.* RENAME (title AS k)", {"id": {(1, "id")}, "k": {(1, "title")}}),
        ("* RENAME (y.title AS k)", {"title": {(1, "title")}, "k": {(2, "title")}}),
    ],
)
def test_an_option_of_a_star_is_of_the_relation_it_names(star, derived):
    found = output_lineage(
        f"SELECT {star} FROM s.one x JOIN s.two y ON true",
        {"s.one": 1, "s.two": 2},
        lambda _table_id: {"id": "id", "title": "title"},
        lambda _table_id, column: column.name.lower(),
        {},
        {},
        {},
    )
    assert {name: found.of(name) for name in derived} == derived


# --- a stored view whose rows a masked column chooses -----------------------------------------------

_BY_TITLE = {
    "both": [
        "SELECT p.id, 'x' AS a FROM (SELECT id, title AS t FROM s.dept) p WHERE p.t LIKE 'raw%'",
        "WITH w AS (SELECT id, title AS t FROM s.dept) SELECT id, 'x' AS a FROM w WHERE t = 'raw'",
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE EXISTS "
        "(SELECT 1 FROM (SELECT x.title COLLATE \"C\" FROM s.dept x) p WHERE p.title LIKE '%title%')",
        "SELECT p.id, 'x' AS a FROM (SELECT id, title AS title FROM s.dept) p WHERE EXISTS "
        "(SELECT 1 FROM (SELECT ((x.title)) FROM s.dept x) p WHERE p.title LIKE '%title%')",
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE o.note IN "
        "(SELECT p.t FROM (SELECT title AS t FROM s.dept) p)",
        "SELECT p.id, count(*) AS a FROM (SELECT id, title AS t FROM s.dept) p "
        "GROUP BY p.id HAVING max(p.t) LIKE 'raw%'",
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE EXISTS "
        "(SELECT d.title FROM s.dept d INTERSECT SELECT 'raw-title')",
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE EXISTS "
        "((SELECT DISTINCT d.title FROM s.dept d) EXCEPT SELECT 'raw-title')",
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE EXISTS "
        "(SELECT DISTINCT d.title FROM s.dept d OFFSET 1)",
    ],
    "duckdb": [
        "SELECT d.title AS note, d.id, 'x' AS a FROM s.dept d WHERE note LIKE '%title%'",
    ],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "engine, definition",
    [
        (on, definition)
        for on in ("duckdb", "postgres")
        for definition in (*_BY_TITLE["both"], *_BY_TITLE.get(on, ()))
    ],
    indirect=["engine"],
)
async def test_a_view_whose_rows_a_masked_column_chooses_is_refused(
    engine, monkeypatch, definition
):
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    await view.read(run, stored)
    await view.read(run, stored, masked=("region",))
    with pytest.raises(PermissionError, match="V005"):
        await view.read(run, stored, masked=("title",))


@pytest.mark.asyncio
async def test_a_view_whose_rows_an_item_named_as_a_masked_column_chooses_is_served(
    engine, monkeypatch
):
    """The inner ``p`` has the column: its item is stored under the name (REQ-2131), so no engine
    reads the masked one of the outer ``p`` for it."""
    definition = (
        "SELECT p.id, q.k AS a FROM (SELECT id, title AS row_number FROM s.dept) p, LATERAL "
        "(SELECT 'x' AS k FROM (SELECT row_number() OVER () FROM s.other x) p "
        "WHERE p.row_number::text = '1') q"
    )
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    assert await view.read(run, stored) == [("x",), ("x",)]
    assert await view.read(run, stored, masked=("title",)) == [("x",), ("x",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
async def test_a_view_that_picks_columns_by_a_pattern_is_refused_masked_or_not(engine, monkeypatch):
    definition = (
        "SELECT alias.id, q.k AS a FROM (SELECT key AS id, note AS x_title FROM s.other) alias, "
        "LATERAL (SELECT COLUMNS(d.*) AS 'x_\\0', 'x' AS k "
        f"FROM {_COLUMNS_UNNESTED} alias, (SELECT title FROM s.dept) d "
        "WHERE alias.x_title LIKE 'raw%') q"
    )
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    named = r"^\[V006\] COLUMNS\(\.\.\) is not PostgreSQL"
    with pytest.raises(PermissionError, match=named):
        await view.build(run)
    for masked in ((), ("region",), ("title",)):
        with pytest.raises(PermissionError, match=named):
            await view.read(run, ["id", "a"], masked=masked)


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT ((VALUES (1), (2)) LIMIT 1 OFFSET {}) AS a FROM s.other",
        "SELECT (SELECT x.region FROM s.dept x ORDER BY x.id LIMIT 1 OFFSET {}) AS a FROM s.other",
        "SELECT (SELECT count(*) FROM s.other e JOIN s.other f ON f.key <= {}) AS a FROM s.other",
        "SELECT note AS a FROM s.other LIMIT {}",
        "SELECT o.note AS a FROM s.other o JOIN s.other f ON f.key <= {}",
    ],
)
def test_a_condition_in_a_clause_is_one_the_rows_are_chosen_by(definition):
    counted = "(SELECT count(*) FROM s.dept d WHERE d.title = 'raw-title')"
    found = _lineage(definition.format(counted), of=rows_chosen_by, joined_by=lambda _column: False)
    assert found == {(1, "title")}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "definition",
    [
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE EXISTS "
        "(SELECT d.title FROM s.dept d WHERE d.id = o.key)",
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE EXISTS "
        "(SELECT * FROM (SELECT id, title AS t FROM s.dept) d WHERE d.id = o.key)",
        "SELECT p.id, 'x' AS a FROM (SELECT id, title AS t FROM s.dept) p WHERE random() >= 0",
        "SELECT p.id, count(p.t) AS a FROM (SELECT id, title AS t FROM s.dept) p "
        "GROUP BY p.id HAVING count(*) > 0",
        "SELECT p.id, 'x' AS a FROM (SELECT id, title AS t FROM s.dept) p WHERE p.id < 9",
        "SELECT p.id, 'x' AS a FROM (SELECT d.id, (SELECT z.id FROM (SELECT id, title FROM s.dept) "
        "z WHERE z.id = d.id) AS n FROM s.dept d) p WHERE p.n < 9",
    ],
)
async def test_a_view_whose_rows_no_masked_column_chooses_is_read(engine, monkeypatch, definition):
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    assert len(await view.read(run, stored, masked=("title",))) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "tested", ["max(alias.note) = 'n'", "count(*) FILTER (WHERE alias.note = 'n') > 0"]
)
async def test_an_aggregate_of_a_having_tests_the_relation_it_names(engine, monkeypatch, tested):
    definition = (
        "SELECT alias.key AS id, q.k AS a FROM s.other alias, LATERAL (SELECT d.title AS note, "
        f"'x' AS k FROM s.dept d GROUP BY d.title HAVING {tested} AND alias.key = 1) q"
    )
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    whole = await view.read(run, stored)
    assert whole and await view.read(run, stored, masked=("title",)) == whole


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("read", ["alias.note", "(SELECT alias.note)"])
async def test_the_engine_reads_a_name_the_item_is_not_known_to_have(engine, monkeypatch, read):
    definition = (
        f"SELECT alias.key AS id, q.k AS a FROM s.other alias, LATERAL (SELECT d.title AS note, "
        f"{read} AS k FROM {_COLUMNS_UNNESTED} alias, s.dept d WHERE d.id = 1) q"
    )
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    assert set(await view.read(run, stored)) == {("raw-title",)}
    assert set(await view.read(run, stored, masked=("title",))) == {("MASK",)}


@pytest.mark.asyncio
async def test_the_rows_of_a_stored_view_are_chosen_by_no_fake(engine, monkeypatch):
    """A condition of a statement reads the fake; the rows of a stored view were chosen by the
    column itself."""
    monkeypatch.setattr(digest, "platform_key", lambda: b"k" * 32)
    rule = MaskingRule(mask_type=MaskType.fake, fake="name()")
    view = _View(monkeypatch, "no alias", _BY_TITLE["both"][0], history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    kept = view.state

    def state(**rights):
        st = kept(**rights)
        st.masking_rules = {(_DEPT, _READER): {"title": (rule, "varchar")}}
        return st

    view.state = state
    with pytest.raises(PermissionError, match="V005"):
        await view.read(run, stored)


@pytest.mark.asyncio
@pytest.mark.parametrize("more, refused", [("", False), (" AND d.title LIKE 'n%'", True)])
async def test_the_key_of_a_relationship_relates_the_rows_of_a_stored_view(
    engine, monkeypatch, more, refused
):
    definition = (
        "SELECT o.key AS id, 'x' AS a FROM s.other o WHERE EXISTS "
        f"(SELECT 1 FROM s.dept d WHERE d.title = o.note{more})"
    )
    keys = {(_DEPT, _OTHER, "title", "note"), (_OTHER, _DEPT, "note", "title")}
    view = _View(monkeypatch, "no alias", definition, history=True)
    run = engine(view.columns)
    stored = await view.build(run)
    with pytest.raises(PermissionError, match="V005"):  # no relationship is registered
        await view.read(run, stored, masked=("title",))
    monkeypatch.setattr(sql_validator, "approved_joins", lambda _ctx: set(keys))
    if refused:
        with pytest.raises(PermissionError, match="V005"):
            await view.read(run, stored, masked=("title",))
    else:
        assert await view.read(run, stored, masked=("title",)) == []


# --- a stored view read under other values of its input ---------------------------------------------

#: What ``title`` of the two rows of ``s.dept`` holds.
_TITLES = [("raw-title", "two-title"), ("same", "same"), ("two-title", "raw-title")]
_TITLES_OF = "(SELECT DISTINCT d.title FROM s.dept d) z"
_GUESSED = (
    "(SELECT count(*) FROM (SELECT d.title FROM s.dept d WHERE d.id = 1 INTERSECT "
    "SELECT 'raw-title') z)"
)
_STRUCT = "SELECT struct_pack(region := title) AS p FROM s.dept ORDER BY id LIMIT 1"
_OVER_TITLES = {
    "both": [
        f"SELECT o.key AS id, (SELECT count(*) FROM {_TITLES_OF}) AS a FROM s.other o",
        "SELECT o.key AS id, (SELECT count(*) FROM (SELECT d.title FROM s.dept d INTERSECT "
        "SELECT 'raw-title') z) AS a FROM s.other o",
        "SELECT o.key AS id, (SELECT z.region FROM (SELECT d.region, d.title FROM s.dept d) z "
        "ORDER BY z.title, z.region LIMIT 1) AS a FROM s.other o",
        "SELECT o.key AS id, (SELECT x.region FROM s.dept x ORDER BY "
        "(SELECT d.title FROM s.dept d WHERE d.id = x.id), x.id LIMIT 1) AS a FROM s.other o",
        "SELECT o.key AS id, (SELECT count(*) FROM s.other y JOIN s.dept x ON x.id = y.key AND "
        f"1 = (SELECT count(*) FROM {_TITLES_OF})) AS a FROM s.other o",
        "SELECT o.key AS id, (SELECT count(*) FROM (SELECT min(y.note) FROM s.other y GROUP BY "
        "(SELECT d.title FROM s.dept d WHERE d.id = y.key)) z) AS a FROM s.other o",
        "SELECT o.key AS id, (SELECT count(*) FROM s.other y WHERE "
        f"1 = (SELECT count(*) FROM {_TITLES_OF})) AS a FROM s.other o",
        "SELECT o.key AS id, EXISTS (SELECT 1 FROM (SELECT d.title FROM s.dept d WHERE d.id = 1 "
        "INTERSECT SELECT 'raw-title') z) AS a FROM s.other o",
        "SELECT o.key AS id, (SELECT count(*) FROM (SELECT y.k FROM (SELECT DISTINCT d.title, "
        "1 AS k FROM s.dept d) y) z) AS a FROM s.other o",
        f"SELECT o.key AS id, (WITH w AS (SELECT 1 AS k FROM {_TITLES_OF}) SELECT count(*) FROM w)"
        " AS a FROM s.other o",
        f"SELECT o.key AS id, clean((SELECT count(*)::text FROM {_TITLES_OF})) FROM s.other o",
        *(
            f"SELECT o.key AS id, (SELECT count(*) FROM {rows}) AS a FROM s.other o"
            for rows in (
                f"((SELECT x.id FROM s.dept x) LIMIT (SELECT count(*) FROM {_TITLES_OF})) y",
                f"((SELECT x.id FROM s.dept x) OFFSET (SELECT count(*) FROM {_TITLES_OF}) - 1) y",
                "((SELECT x.id FROM s.dept x) LIMIT (SELECT count(*) FROM (SELECT d.title FROM "
                "s.dept d WHERE d.id = 1 INTERSECT SELECT 'raw-title') z)) y",
                "((SELECT x.id FROM s.dept x) y JOIN s.other f ON "
                f"f.key <= (SELECT count(*) FROM {_TITLES_OF}))",
            )
        ),
        "SELECT o.key AS id, (SELECT count(*) FROM ((SELECT x.id FROM s.dept x) y JOIN s.dept f ON "
        "(SELECT f.title) = 'raw-title')) AS a FROM s.other o",
        "SELECT o.key AS id, ((SELECT region FROM s.dept) ORDER BY (SELECT title || w.note FROM "
        "s.other w WHERE w.key = 1), region LIMIT 1) AS a FROM s.other o",
        *(
            f"SELECT o.key AS id, {value} AS a FROM s.other o"
            for value in (
                f"((VALUES ('yes'), ('no')) LIMIT 1 OFFSET {_GUESSED})",
                f"(o.key IN ((VALUES (1), (2), (3)) LIMIT {_GUESSED}))",
                "(SELECT x.region FROM s.dept x ORDER BY x.title, x.region LIMIT 1)",
                "(SELECT count(*) FROM s.other y JOIN s.dept x ON x.title = 'raw-title')",
                "(SELECT count(*) FROM (SELECT min(x.id) FROM s.dept x GROUP BY x.title) z)",
                "(SELECT count(*) FROM s.other y JOIN s.other f ON EXISTS "
                "(SELECT d.title FROM s.dept d WHERE d.id = 1 INTERSECT SELECT 'raw-title'))",
                "(SELECT count(*) FROM s.dept x JOIN (SELECT 'raw-title' AS title) z USING (title))",
            )
        ),
    ],
    "postgres": [
        "SELECT o.key AS id, (SELECT count(*) FROM ((SELECT x.id FROM s.dept x UNION ALL "
        f"SELECT x.id FROM s.dept x) LIMIT (SELECT count(*) FROM {_TITLES_OF})) y) AS a "
        "FROM s.other o",
        *(
            f"SELECT o.key AS id, (SELECT count(*) FROM (SELECT x.id FROM s.dept x {rows}) y) AS a"
            " FROM s.other o"
            for rows in (
                f"UNION ALL SELECT x.id FROM s.dept x LIMIT (SELECT count(*) FROM {_TITLES_OF})",
                f"UNION ALL SELECT x.id FROM s.dept x OFFSET (SELECT count(*) FROM {_TITLES_OF})",
                f"INTERSECT SELECT x.id FROM s.dept x LIMIT (SELECT count(*) FROM {_TITLES_OF})",
                "EXCEPT SELECT 9 OFFSET (SELECT count(*) FROM (SELECT d.title FROM s.dept d "
                "WHERE d.id = 1 INTERSECT SELECT 'raw-title') z)",
            )
        ),
        "SELECT o.key AS id, (WITH w AS (SELECT x.id FROM s.dept x UNION ALL SELECT 9 LIMIT "
        f"(SELECT count(*) FROM {_TITLES_OF})) SELECT count(*) FROM w) AS a FROM s.other o",
        "SELECT o.key AS id, array_length(ARRAY(SELECT x.id FROM s.dept x UNION ALL SELECT 9 "
        f"LIMIT (SELECT count(*) FROM {_TITLES_OF})), 1) AS a FROM s.other o",
    ],
    "duckdb": [
        *(
            f"WITH w AS (SELECT DISTINCT d.title FROM s.dept d) SELECT o.key AS id, ({rows} "
            f"{cut} (SELECT count(*) - 1 FROM (SELECT title FROM w) z)) AS a FROM s.other o"
            for rows in (
                "WITH j AS (SELECT 1) (WITH w AS (SELECT 1 AS title) SELECT 'k')",
                "WITH j AS (SELECT 1) ((WITH w AS (SELECT 1 AS title) SELECT 'k'))",
            )
            for cut in ("LIMIT", "OFFSET")
        ),
        "SELECT o.key AS id, (((VALUES ('yes'), ('no')) LIMIT 1 OFFSET "
        f"{_GUESSED}) LIMIT 1) AS a FROM s.other o",
        "SELECT y.key AS id, y.note AS a FROM (SELECT o.* REPLACE "
        f"((SELECT count(*)::text FROM {_TITLES_OF}) AS note) FROM s.other o) y",
        *(
            definition.format(p)
            for p in ("s.other p", "s.dept p")
            for definition in (
                "SELECT 1 AS id, (SELECT x.region FROM (SELECT p.* FROM "
                f"({_STRUCT}) y) x) AS a FROM {{}}",
                "SELECT 1 AS id, q.a FROM {}, LATERAL (SELECT x.region AS a FROM "
                f"(SELECT p.* FROM ({_STRUCT}) y) x) q",
                f"WITH y AS ({_STRUCT}) SELECT 1 AS id, (SELECT x.region FROM "
                "(SELECT p.* FROM y) x) AS a FROM {}",
            )
        ),
    ],
}


async def _reads_alike(engine, view):
    """That the whole of ``view`` follows ``title`` and a read it is masked for does not, and that
    one it is hidden from is refused."""
    whole, masked = [], []
    for first, second in _TITLES:
        run = engine(view.columns)
        run.execute(f"UPDATE s.dept SET title = CASE id WHEN 1 THEN '{first}' ELSE '{second}' END")
        stored = await view.build(run)
        whole.append(await view.read(run, stored))
        masked.append(await view.read(run, stored, masked=("title",)))
        with pytest.raises(PermissionError, match="V003"):
            await view.read(run, stored, hidden=("title",))
    assert whole[0] and any(rows != whole[0] for rows in whole)
    assert masked == [[("MASK",)] * len(whole[0])] * len(_TITLES)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "engine, definition",
    [
        (on, definition)
        for on in ("duckdb", "postgres")
        for definition in (*_OVER_TITLES["both"], *_OVER_TITLES.get(on, ()))
    ],
    indirect=["engine"],
)
async def test_a_stored_view_reads_alike_whatever_a_masked_column_holds(
    engine, monkeypatch, definition
):
    """The whole of the view follows ``title``; the read of a reader it is masked for does not, and
    one it is hidden from is refused it."""
    view = _View(monkeypatch, "no alias", definition, history=_may_keep_history(definition))
    await _reads_alike(engine, view)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["postgres"], indirect=True)
@pytest.mark.parametrize(
    "given, value",
    [("s.dept p", "x.title"), ("(SELECT id, title AS region FROM s.dept) p", "x.region")],
)
async def test_a_star_of_a_name_two_queries_hold_is_of_the_one_further_out_too(
    engine, monkeypatch, given, value
):
    """PostgreSQL reads ``p.*`` past the ``p`` beside the query, which it does not show it."""
    body = (
        f"SELECT 1 AS id, (SELECT max({value}) FROM s.other p, "
        f"(SELECT p.* FROM (SELECT 1 AS p) z) x) AS p, 'k' AS q FROM {given}"
    )
    definition = "SELECT v.id, v.p AS a FROM s.plain v"
    view = _View(monkeypatch, "no alias", definition, history=True, inner={}, inner_body=body)
    await _reads_alike(engine, view)
