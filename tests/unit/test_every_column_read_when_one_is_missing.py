# Copyright (c) 2026 Kenneth Stott
# Canary: 5b7c1e94-3f0a-4d62-9c8e-71a4d2f6b035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387: a read of every column of a table, one of them missing at its GraphQL or gRPC source,
is refused naming that column: a ``*``, a ``t.*``, a whole row, a view over the table however its
rows are kept, a GraphQL query of all its fields, a Cypher node, and a landed copy of the table,
whose rows hold null there. What does not read the column is answered."""

# Requirements: REQ-1387, REQ-2320

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.api import app_rebuild
from provisa.compiler.drifted_columns import drifted, refuse_drifted_reads
from provisa.core.json_refusal import JsonColumnDrift
from tests.unit.test_json_column_drift import _column, _table
from tests.unit.test_redefined_view_refused import _model_built, _store_alone
from tests.unit.test_stored_view_readers import model as readers  # noqa: F401 -- the fixture

pytestmark = pytest.mark.unit

CODE = "model.column_missing_at_source"
NULLS = [(7, None), (8, None)]
IDS = [(7,), (8,)]


@pytest.fixture
def landed(readers, monkeypatch):  # noqa: F811
    """``sales.people`` read from its landed copy, put in where the pipeline puts one in: after the
    statement is lowered. The copy's rows are of a source that no longer has ``name``: null. Each
    statement that got as far as being routed is in ``routed``."""
    from provisa.api_source.engine_cache import CacheLocation, rewrite_all_from_cache
    from provisa.pgwire import _pipeline

    readers.engine.con.execute(
        "CREATE TABLE pg.mv.people_landed AS SELECT id, NULL::VARCHAR AS name FROM pg.public.people"
    )
    route = _pipeline._optimize_and_route
    routed = []

    async def _from_the_copy(exec_tree, *args, **kwargs):
        routed.append(exec_tree.sql())
        copy = {"people": (CacheLocation("pg", "mv", "duckdb"), "people_landed")}
        return await route(rewrite_all_from_cache(exec_tree, copy), *args, **kwargs)

    monkeypatch.setattr(_pipeline, "_optimize_and_route", _from_the_copy)
    readers.routed = routed
    return readers


def _mark(model, monkeypatch) -> None:
    """The model built again with ``people.name`` found missing at its source."""
    state = model.state
    [people] = [t for t in state.tables if t["table_name"] == "people"]
    [name] = [c for c in people["columns"] if c["column_name"] == "name"]
    monkeypatch.setitem(name, "listed_type", "varchar")
    monkeypatch.setitem(name, "missing_at_source", True)
    columns = {("public", "people"): {"name": drifted("people", name)}}
    for ctx in (state.view_context, *state.contexts.values()):
        monkeypatch.setattr(ctx, "drifted_columns", columns)


@pytest.fixture
def gone(landed, monkeypatch):
    _mark(landed, monkeypatch)
    return landed


async def _refused(read) -> dict:
    with pytest.raises(JsonColumnDrift) as refused:
        await read
    assert refused.value.code == CODE
    assert (refused.value.params["table"], refused.value.params["column"]) == ("people", "name")
    return refused.value.params


async def test_unmarked_the_landed_copy_answers_nulls(landed) -> None:
    """What the refusal prevents, and that the reads below are of the landed copy."""
    assert await landed.sql("analyst", "SELECT * FROM sales.people") == NULLS
    assert "public" in landed.routed[0]


@pytest.mark.parametrize("role", ["analyst", "masked"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM sales.people",
        "SELECT people.* FROM sales.people",
        "SELECT p.* FROM sales.people AS p",
        "SELECT DISTINCT * FROM sales.people",
        "SELECT * FROM (SELECT * FROM sales.people) AS s",
        "WITH s AS (SELECT * FROM sales.people) SELECT * FROM s",
        "SELECT * FROM sales.people AS s(a, b)",
        "SELECT p FROM sales.people AS p",
        "SELECT to_jsonb(p) FROM sales.people AS p",
        "SELECT (p).* FROM sales.people AS p",
        "SELECT count(p.*) FROM sales.people AS p",
        "SELECT * FROM sales.customer",  # a view over the table
        "SELECT * FROM sales.top",  # a view over that view
        "SELECT * FROM ontology.customer",  # the Class the view is grounded in
    ],
)
async def test_a_read_of_every_column_is_refused(gone, role, sql) -> None:
    await _refused(gone.sql(role, sql))
    assert gone.routed == []  # before the landed copy is put in


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT id FROM sales.people", IDS),
        ("SELECT count(*) FROM sales.people", [(2,)]),
        ("SELECT s.* FROM (SELECT id FROM sales.people) AS s", IDS),
    ],
)
async def test_the_tables_other_columns_are_answered_from_the_copy(gone, sql, rows) -> None:
    assert await gone.sql("analyst", sql) == rows


@pytest.mark.parametrize("returned", ["n", "DISTINCT n", "properties(n) AS p", "collect(n) AS ns"])
@pytest.mark.parametrize("label", ["people", "customer"])
async def test_a_node_is_refused_over_cypher(gone, label, returned) -> None:
    await _refused(gone.cypher("analyst", label, returned))
    assert gone.routed == []


async def test_a_nodes_other_properties_are_answered_over_cypher(gone) -> None:
    assert await gone.cypher("analyst", "people", "n.id AS id") == IDS


# --- a view defined by a star ----------------------------------------------------------------------

#: Each reads every column of the table and names none of them.
BODIES = [
    "SELECT * FROM sales.people",
    "SELECT p.* FROM sales.people AS p",
    "SELECT s.id, s.customer_name FROM (SELECT * FROM sales.people) AS s(id, customer_name)",
    "SELECT id, CAST(to_jsonb(p) AS TEXT) AS customer_name FROM sales.people AS p",
]
kinds = pytest.mark.parametrize("kind", ["plain", "stored", "bitemporal", "materialized"])


def _define(model, monkeypatch, body: str, kind: str):
    """``sales.top`` defined as ``body``, its rows of ``kind``, and the model's views lowered. Its
    build, where it has one."""
    state = model.state
    mv = None
    if kind in ("stored", "bitemporal"):
        mv = _store_alone(model, monkeypatch, "sales.top", body, kind)
    else:
        state.view_sql_map = {**state.view_sql_map, "sales.top": body}
        if kind == "materialized":
            mv = model.store("sales.top", definition=body)
    app_rebuild.compile_registry_mvs_to_physical(state.mv_registry, state.view_context)
    _model_built(model)
    return mv


@kinds
@pytest.mark.parametrize("body", BODIES)
@pytest.mark.parametrize("language", ["sql", "cypher"])
async def test_a_view_defined_by_a_star_is_refused_by_name(
    gone, monkeypatch, body, kind, language
) -> None:
    _define(gone, monkeypatch, body, kind)
    if language == "sql":
        said = await _refused(gone.sql("analyst", "SELECT id FROM sales.top"))
    else:
        said = await _refused(gone.cypher("analyst", "top", "n.id AS id"))
    assert said["view"] == "top"


@kinds
async def test_a_view_that_does_not_read_it_is_answered(gone, monkeypatch, kind) -> None:
    body = "SELECT s.*, 'x' AS customer_name FROM (SELECT id FROM sales.people) AS s"
    _define(gone, monkeypatch, body, kind)
    assert await gone.sql("analyst", "SELECT id FROM sales.top") == IDS


@pytest.mark.parametrize("kind", ["stored", "bitemporal", "materialized"])
async def test_a_kept_view_ordered_by_an_output_of_the_tables_name_is_answered(
    gone, monkeypatch, kind
) -> None:
    body = (
        "SELECT id, 'x' AS customer_name, COUNT(*) AS people FROM sales.people"
        " GROUP BY id ORDER BY people DESC"
    )
    _define(gone, monkeypatch, body, kind)
    assert await gone.sql("analyst", "SELECT id FROM sales.top") == IDS


async def test_a_build_of_a_view_defined_by_a_star_is_refused(gone, monkeypatch) -> None:
    """Nulls are never stored: its SQL is not lowered, and the statement of its build is refused."""
    from provisa.mv.governed_build import view_build_sql

    mv = _define(gone, monkeypatch, BODIES[0], "materialized")
    assert mv.sql == BODIES[0]
    # This model's roles are its readers': the administrator a build is governed as is one of them.
    monkeypatch.setattr("provisa.core.region_admin.ROLE", "analyst")
    await _refused(view_build_sql(mv, gone.engine))


# --- one statement in physical names ---------------------------------------------------------------

_LABEL = ("tag", "label", "text", None)
_GONE = {("public", "tag"): {"label": _LABEL, "the_label": _LABEL}}
_HELD = {("public", "tag"): frozenset({"id", "label"})}


def _judge(sql: str, held=_HELD) -> None:
    refuse_drifted_reads(sqlglot.parse_one(sql, read="postgres"), _GONE, held)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM public.tag",
        "SELECT t.* FROM public.tag AS t",
        "SELECT o.id FROM public.other AS o JOIN public.tag AS t ON t.id = o.id WHERE EXISTS "
        "(SELECT 1 FROM public.other AS x WHERE to_jsonb(t) IS NULL)",
        "SELECT * FROM public.other AS o JOIN public.tag AS t ON t.id = o.id",
        "SELECT tag FROM public.tag",
        'SELECT to_jsonb("Tag") FROM public."Tag"',
        "SELECT id, COUNT(*) AS tag FROM public.tag GROUP BY id ORDER BY to_jsonb(tag)",
        "SELECT (t).* FROM public.tag AS t",
        "SELECT (t).label FROM public.tag AS t",
        "SELECT * EXCEPT (id) FROM public.tag",
    ],
)
def test_a_star_or_a_row_reads_the_missing_column(sql) -> None:
    with pytest.raises(JsonColumnDrift) as refused:
        _judge(sql)
    assert refused.value.code == CODE
    assert refused.value.params == {"table": "tag", "column": "label"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM public.tag",
        "SELECT o.* FROM public.other AS o JOIN public.tag AS t ON t.id = o.id",
        "SELECT * FROM (SELECT id FROM public.tag) AS s",
        "WITH tag AS (SELECT id FROM public.tag) SELECT * FROM tag",
        "SELECT (t).id FROM public.tag AS t",
        "SELECT id, COUNT(*) AS tag FROM public.tag GROUP BY id ORDER BY tag DESC",
        "SELECT id + 1 AS tag FROM public.tag GROUP BY tag",
        "SELECT DISTINCT ON (tag) id + 1 AS tag FROM public.tag",
        "SELECT * EXCEPT (label) FROM public.tag",
        "SELECT * EXCEPT (the_label) FROM public.tag",
        "SELECT * REPLACE ('x' AS label) FROM public.tag",
    ],
)
def test_a_star_or_a_row_that_does_not_is_answered(sql) -> None:
    _judge(sql)


def test_a_column_of_the_tables_own_name_is_that_column_and_not_its_row() -> None:
    _judge("SELECT tag FROM public.tag", {("public", "tag"): frozenset({"id", "tag", "label"})})


# --- GraphQL ---------------------------------------------------------------------------------------


@pytest.fixture(params=["graphql_remote", "grpc_remote"])
def graphql(request):
    """GraphQL over a build of ``contacts``, whose ``fax`` its remote source no longer has: a query
    to the physical SQL it is sent as."""
    from graphql import parse, validate

    from provisa.compiler.context import build_context
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput, generate_schema
    from provisa.compiler.sql_gen import compile_query
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from tests.sql_text import lower_to_catalog_physical

    table = _table(
        "contacts",
        _column("id", "integer", visible_to=["admin"]),
        _column("fax", "text", visible_to=["admin"], missing_at_source=True),
        id=1,
        domain_id="shop",
        write_ops=[],
        write_returns_rows=False,
        write_refused_forms=[],
    )
    built = SchemaInput(
        tables=[table],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=True),
                ColumnMetadata(column_name="fax", data_type="varchar", is_nullable=True),
            ]
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["admin"], "domain_access": ["*"]},
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"shop": request.param},
    )
    schema, ctx = generate_schema(built), build_context(built)
    [root] = [f for f in schema.query_type.fields if f.lower().endswith("contacts")]

    def sent(fields: str) -> list[str]:
        document = parse(f"{{ {root} {{ {fields} }} }}")
        assert not validate(schema, document)
        return [
            lower_to_catalog_physical(
                make_semantic_sql(one.statement_tree.copy(), ctx).sql(dialect="postgres"), ctx
            )
            for one in compile_query(document, ctx)
        ]

    row = schema.query_type.fields[root].type
    while hasattr(row, "of_type"):
        row = row.of_type
    return SimpleNamespace(sent=sent, fields=[n for n in row.fields if not n.startswith("_")])


def test_a_query_of_all_its_fields_is_refused_over_graphql(graphql) -> None:
    assert set(graphql.fields) == {"id", "fax"}
    with pytest.raises(JsonColumnDrift) as refused:
        graphql.sent(" ".join(graphql.fields))
    assert refused.value.code == CODE
    assert refused.value.params == {"table": "contacts", "column": "fax"}


def test_a_query_of_its_other_fields_is_answered_over_graphql(graphql) -> None:
    assert graphql.sent("id")
