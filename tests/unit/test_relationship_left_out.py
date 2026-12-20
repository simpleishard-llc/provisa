# Copyright (c) 2026 Kenneth Stott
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
from provisa.compiler.sql_types import LeftOut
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
