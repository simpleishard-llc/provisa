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

from unittest.mock import AsyncMock, patch

import duckdb
import psycopg
import pytest
from sqlglot import exp

import provisa.api.app as app_mod
from provisa.codesource.columns_fold import _INPUT
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.schema_gen import SchemaInput
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.core import region_admin
from provisa.mv import governed_build, transform_view_rules
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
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
    ):
        self.columns, aliases = _MODELS[model]
        self.definition, self.outputs, self.history = definition, outputs, history
        self.monkeypatch, self.aliases = monkeypatch, aliases
        self.ruled = _DEPT if inner is None else _INNER  # the table a row rule is on
        self.inner = inner  # the aliases the columns of the plain view ``s.plain`` have

    def state(self, hidden=(), masked=(), rule=None, inner_hidden=(), inner_masked=()):
        tables = [
            _table(_DEPT, "dept", ("id", *self.columns), hidden, self.aliases),
            _table(_SAID, "said", self.outputs),
            _table(_OTHER, "other", ("key", "note")),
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
            st.view_sql_map["s.plain"] = f'SELECT id, "{p}" AS p, "{q}" AS q FROM s.dept'
        if self.history:
            st.bitemporal_view_reads = {"s.said": (None, None)}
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

    async def read(self, run, stored, said="SELECT v.a FROM s.said v", **rights):
        self.state(**rights)

        async def kept(_mv, _state):
            return frozenset(
                c for c in stored if c.startswith(transform_view_rules.RULE_INPUT_PREFIX)
            )

        with patch.object(transform_view_rules, "stored_rule_inputs", new=kept):
            governed = await _pipeline.govern_statement(said, _READER)
        return run.rows(lowered_to_physical(governed.tree.copy(), governed.ctx))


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
