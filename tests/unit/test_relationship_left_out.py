# Copyright (c) 2026 Kenneth Stott
# Canary: e2a60f75-e1c0-466b-841e-cc343c844085
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2426 (amended 2026-12-20, EVERY RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE; THE ORDER, AND A
FAILURE NAMES ONLY WHAT THE QUERY WROTE): a relationship whose target the reader cannot read is
left out for that reader -- the statement runs over the rest -- and each omission is recorded on
the compiled root, server-side. A statement that cannot compile once it is left out is refused by
the names it wrote alone. Unapproved relationships are never in the model, so never followed."""

# Requirements: REQ-2426

from __future__ import annotations

import pytest

from provisa.compiler.parser import GraphQLValidationError, parse_query
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_types import LeftOut
from provisa.cypher.parser import parse_cypher
from provisa.gql.left_out import LeftOutNotAvailable, leave_out
from provisa.gql.mistakes import UnservedHopRefused
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.vocabulary import (
    Grounding,
    build_vocabulary,
    column_iri,
    column_types_of,
)
from tests.unit.test_far_end_served import (
    _PRODUCTS,
    _THROUGH_LINES,
    _TO_PRODUCT,
    _UNSERVED,
    _Surfaces,
    _surfaces,
)

#: Names of the hidden table a refusal must never carry (its domain, table and type).
_HIDDEN = ("catalog", "products", "Products", "Catalog")


def _compiled(surfaces: _Surfaces, statement: str):
    return compile_query(parse_query(surfaces.schema, statement, ctx=surfaces.ctx), surfaces.ctx)


def _refused(surfaces: _Surfaces, statement: str) -> str:
    with pytest.raises(GraphQLValidationError) as raised:
        parse_query(surfaces.schema, statement, ctx=surfaces.ctx)
    return "; ".join(e.message for e in raised.value.errors)


# --- GraphQL --------------------------------------------------------------------------------------


@_UNSERVED
def test_graphql_leaves_out_a_relationship_whose_target_the_reader_cannot_read(scope, granted):
    surfaces = _surfaces(scope, granted)
    (root,) = _compiled(surfaces, "{ orders { id product { name } } }")
    assert "products" not in root.sql.lower()
    assert [c.field_name for c in root.columns] == ["id"]
    assert root.left_out == (LeftOut("orders-to-products", "product", _PRODUCTS),)


def test_graphql_records_the_omission_under_the_name_the_statement_wrote():
    (root,) = _compiled(_surfaces(), "{ orders { id item: product { name } } }")
    assert root.left_out == (LeftOut("orders-to-products", "item", _PRODUCTS),)


def test_graphql_follows_the_relationship_for_a_reader_of_its_target():
    (root,) = _compiled(_surfaces("public", ("seller",)), "{ orders { id product { name } } }")
    assert "products" in root.sql.lower()
    assert root.left_out == ()


def test_graphql_leaves_out_a_junction_edge_through_an_unreadable_target():
    surfaces = _surfaces(relationships=(_THROUGH_LINES,))
    field = next(name for (_type, name) in surfaces.ctx.left_out_fields)
    (root,) = _compiled(surfaces, f"{{ orders {{ id {field} {{ name }} }} }}")
    assert root.left_out == (LeftOut("orders-to-products", field, _PRODUCTS),)


def test_graphql_leaves_out_inside_an_inline_fragment():
    (root,) = _compiled(_surfaces(), "{ orders { ... on Orders { id product { name } } } }")
    assert root.left_out == (LeftOut("orders-to-products", "product", _PRODUCTS),)


def test_graphql_a_selection_left_with_nothing_names_only_what_the_statement_wrote():
    said = _refused(_surfaces(), "{ orders { product { name } } }")
    assert said == "product is not available to you, so orders has nothing to select"
    assert not any(hidden in said for hidden in _HIDDEN), said


def test_graphql_a_condition_on_a_left_out_relationship_names_only_what_the_statement_wrote():
    said = _refused(_surfaces(), '{ orders(where: {product: {name: {_eq: "x"}}}) { id } }')
    assert said == "product is not available to you, so the condition on it cannot be computed"
    assert not any(hidden in said for hidden in _HIDDEN), said


def test_graphql_an_unapproved_relationship_is_never_followed_nor_left_out():
    """Only approved relationships are in the model: with none, the field is unknown as before."""
    surfaces = _surfaces(relationships=())
    assert surfaces.ctx.left_out_fields == {}
    assert _refused(surfaces, "{ orders { id product { name } } }").startswith(
        "Cannot query field 'product' on type 'Orders'."
    )


def test_graphql_a_relationship_hiding_its_target_is_left_out_too():
    """REQ-1132's opt-out hides the target's metadata; the reader still cannot read it."""
    surfaces = _surfaces(relationships=({**_TO_PRODUCT, "hide_target_meta": True},))
    (root,) = _compiled(surfaces, "{ orders { id product { name } } }")
    assert root.left_out == (LeftOut("orders-to-products", "product", _PRODUCTS),)


# --- Cypher ---------------------------------------------------------------------------------------


def _cypher_sql(surfaces: _Surfaces, statement: str) -> str:
    tree, _, _ = cypher_to_sql(parse_cypher(statement, surfaces.graph), surfaces.graph, {})
    violations = surfaces._violations(make_semantic_sql(tree, surfaces.ctx))
    assert violations == [], violations
    return tree.sql(dialect="postgres")


def _cypher_left_out(surfaces: _Surfaces, statement: str) -> tuple[LeftOut, ...]:
    return leave_out(parse_cypher(statement, surfaces.graph), surfaces.graph)[1]


@_UNSERVED
@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (o:Orders) OPTIONAL MATCH (o)-[:IS_PRODUCT]->(p:Products) RETURN o.id, p.name",
        "MATCH (o:Orders) OPTIONAL MATCH (o)-[]->(p:Catalog:Products) RETURN o.id, p",
        "MATCH (o:Orders) OPTIONAL MATCH (o)-[:IS_PRODUCT]->(p) RETURN o.id, collect(p.name)",
    ],
)
def test_cypher_an_optional_hop_left_out_returns_the_parent_rows(scope, granted, statement):
    surfaces = _surfaces(scope, granted)
    sql = _cypher_sql(surfaces, statement)
    assert "products" not in sql.lower()
    assert "false" not in sql.lower()
    assert _cypher_left_out(surfaces, statement) == (
        LeftOut("orders-to-products", _cypher_said(statement), _PRODUCTS),
    )


def _cypher_said(statement: str) -> str:
    return "IS_PRODUCT" if ":IS_PRODUCT" in statement else "Catalog:Products"


@_UNSERVED
@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (o:Orders)-[]->(p:Products) RETURN o.id",
        "MATCH (o:Orders)-[:IS_PRODUCT]->(p:Products) RETURN p.name",
        "MATCH (o:Orders)-[:IS_PRODUCT]->(p) RETURN o.id",
        "MATCH (p:Products)<-[]-(o:Orders) RETURN o.id",
        "MATCH (o:Orders)-[:IS_PRODUCT]->(p) RETURN count(o)",
    ],
)
def test_cypher_a_required_hop_left_out_matches_no_row(scope, granted, statement):
    """As if the relationship had no rows: a MATCH through it matches nothing."""
    sql = _cypher_sql(_surfaces(scope, granted), statement)
    assert "products" not in sql.lower()
    assert "false" in sql.lower()


@pytest.mark.parametrize(
    ("statement", "reads_as"),
    [
        ("MATCH (o:Orders) WHERE EXISTS { (o)-[]->(p:Products) } RETURN o.id", "false"),
        ("MATCH (o:Orders) RETURN [(o)-[:IS_PRODUCT]->(p:Products) | p.id] AS ids", "array[]"),
        ("MATCH (o:Orders) RETURN COUNT { (o)-[:IS_PRODUCT]->(p) } AS n", "0 as n"),
    ],
)
def test_cypher_a_pattern_expression_over_a_left_out_hop_matches_nothing(statement, reads_as):
    sql = _cypher_sql(_surfaces(), statement)
    assert "products" not in sql.lower()
    assert reads_as in sql.lower()


def test_cypher_follows_the_hop_for_a_reader_of_its_target():
    surfaces = _surfaces("public", ("seller",))
    statement = "MATCH (o:Orders) OPTIONAL MATCH (o)-[:IS_PRODUCT]->(p:Products) RETURN p.name"
    assert "products" in _cypher_sql(surfaces, statement).lower()
    assert _cypher_left_out(surfaces, statement) == ()


@pytest.mark.parametrize(
    ("statement", "said"),
    [
        (
            "MATCH (o:Orders) OPTIONAL MATCH (o)-[:IS_PRODUCT]->(p) RETURN sum(p.price) AS total",
            "p is not available to you, so sum(p.price) cannot be computed",
        ),
        (
            "MATCH (o:Orders)-[:IS_PRODUCT]->(p:Products) RETURN avg(p.price)",
            "p is not available to you, so avg(p.price) cannot be computed",
        ),
    ],
)
def test_cypher_a_value_over_a_left_out_hop_names_only_what_the_statement_wrote(statement, said):
    surfaces = _surfaces()
    with pytest.raises(LeftOutNotAvailable) as refused:
        cypher_to_sql(parse_cypher(statement, surfaces.graph), surfaces.graph, {})
    assert str(refused.value) == said
    assert not any(hidden in said for hidden in _HIDDEN), said


def test_cypher_a_node_alone_of_an_unreadable_table_is_still_refused():
    """No hop: naming the table itself, as a hand-written SQL read of it is, stays refused."""
    with pytest.raises(UnservedHopRefused):
        _surfaces().cypher("MATCH (p:Products) RETURN count(*)")


def test_cypher_an_unapproved_relationship_type_is_never_followed():
    surfaces = _surfaces(relationships=())
    with pytest.raises(CypherTranslateError):
        surfaces.cypher("MATCH (o:Orders)-[:IS_PRODUCT]->(p) RETURN o.id")


# --- SPARQL ---------------------------------------------------------------------------------------

_BASE = "https://data.example.com"


def _sparql(surfaces: _Surfaces, where: str):
    vocab = build_vocabulary(
        surfaces.graph, _BASE, column_types_of(surfaces.graph, surfaces.ctx), Grounding()
    )
    text = (
        f"PREFIX rel: <{_BASE}/vocab/rel/>\n"
        f"SELECT ?id ?p WHERE {{ ?o <{column_iri(_BASE, 'sales', 'orders', 'id')}> ?id . {where} }}"
    )
    return compile_sparql(text, vocab, surfaces.graph)


@pytest.fixture
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", _BASE)


_SPARQL_LEFT_OUT = (LeftOut("orders-to-products", "rel:IS_PRODUCT", _PRODUCTS),)


@pytest.mark.usefixtures("public_url")
def test_sparql_an_optional_edge_to_an_unreadable_table_is_left_out():
    """The OPTIONAL matches nothing: the subjects are answered, ?p unbound, nothing of the hidden
    table read."""
    compiled = _sparql(_surfaces(), "OPTIONAL { ?o rel:IS_PRODUCT ?p }")
    assert compiled.ast is not None and not compiled.empty
    tree, _, _ = cypher_to_sql(compiled.ast, _surfaces().graph, {})
    assert "products" not in tree.sql(dialect="postgres").lower()
    assert compiled.left_out == _SPARQL_LEFT_OUT


@pytest.mark.usefixtures("public_url")
def test_sparql_a_required_edge_to_an_unreadable_table_matches_no_solution():
    compiled = _sparql(_surfaces(), "?o rel:IS_PRODUCT ?p")
    assert compiled.empty
    assert compiled.left_out == _SPARQL_LEFT_OUT


@pytest.mark.usefixtures("public_url")
def test_sparql_follows_the_edge_for_a_reader_of_its_target():
    """A reader of products.name reads the edge: it is followed, not left out, and then refused
    as before for naming a subject whose key that reader cannot read."""
    with pytest.raises(CypherTranslateError, match="key is not readable"):
        _sparql(_surfaces("public", ("seller",)), "OPTIONAL { ?o rel:IS_PRODUCT ?p }")


# --- materialized views ---------------------------------------------------------------------------


def test_a_materialized_view_build_follows_every_relationship():
    """REQ-2426 (amended 2026-12-20, OPTIONAL MEANS NOTHING IN A MATERIALIZED VIEW): a view is
    lowered against the whole model (app_loaders.whole_model_context: a role of every domain that
    every column is granted to), so nothing is left out of its build; the stored view is governed
    as its own table when it is read."""
    from provisa.compiler.context import build_context
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_types import SchemaInput

    model = {"id": "__model__", "domain_access": ["*"], "capabilities": []}
    reader = _surfaces()
    tables = [
        {**t, "columns": [{**c, "visible_to": ["__model__"]} for c in t["columns"]]}
        for t in reader.tables
    ]
    ctx = build_context(
        SchemaInput(
            tables=tables,
            relationships=[_TO_PRODUCT],
            column_types={
                t["id"]: [ColumnMetadata(c["column_name"], "integer", True) for c in t["columns"]]
                for t in tables
            },
            naming_rules=[],
            role=model,
            domains=[{"id": "sales"}, {"id": "catalog"}],
        )
    )
    assert ctx.left_out_fields == {}
    assert any(j.target.table_id == _PRODUCTS for j in ctx.joins.values())
    # The same relationship is left out for the reader who cannot read products.
    assert set(reader.ctx.left_out_fields.values()) == {("orders-to-products", _PRODUCTS)}
