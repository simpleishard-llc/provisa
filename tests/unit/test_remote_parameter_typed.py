# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1f2e47-93c8-4d0a-a5e2-8c7f41d3b9e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote GraphQL table's parameter is offered with the type it is registered with (REQ-1986).

The default demo registers the shelter's ``employee`` table with the parameter ``_nf_id``, an
integer the remote's ``employee(id: Int!)`` requires. The column types of a remote GraphQL table
are synthesized from its registration, and the parameter's was left out, so its argument fell to
``String``: the schema took ``_id: "1"``, the remote refused the string for its ``Int!``, and the
read answered an untyped 500 (``RuntimeError: GQL remote fetch failed``). The argument is ``Int!``
as the registration says, so a string is refused by the schema before the source is called.
"""

# Requirements: REQ-1986, REQ-308

from __future__ import annotations

import pytest
from graphql import parse, validate

from provisa.compiler.introspect import introspect_tables
from provisa.compiler.schema_gen import SchemaInput, generate_schema

pytestmark = pytest.mark.unit

_EMPLOYEE = {
    "id": 1,
    "source_id": "graphql-demo",
    "domain_id": "shelter",
    "schema_name": "graphql_remote",
    "table_name": "employee",
    "columns": [
        {
            "column_name": "_nf_id",
            "data_type": "integer",
            "visible_to": [],
            "native_filter_type": "graphql_arg",
            "native_filter_required": True,
        },
        {"column_name": "id", "data_type": "integer", "visible_to": ["admin"]},
        {"column_name": "first_name", "data_type": "varchar", "visible_to": ["admin"]},
    ],
    "write_ops": [],
    "write_returns_rows": False,
    "write_refused_forms": [],
}


def _schema():
    sources = {"graphql-demo": {"id": "graphql-demo", "type": "graphql_remote"}}
    si = SchemaInput(
        tables=[_EMPLOYEE],
        relationships=[],
        column_types=introspect_tables(None, [_EMPLOYEE], sources),
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "shelter", "description": "Shelter"}],
        source_types={"graphql-demo": "graphql_remote"},
    )
    return generate_schema(si)


def test_a_remote_tables_integer_parameter_is_an_int_argument():
    schema = _schema()
    assert schema.query_type is not None
    args = schema.query_type.fields["employee"].args
    assert str(args["_id"].type) == "Int!"


def test_a_string_for_an_integer_parameter_is_refused_by_the_schema():
    schema = _schema()
    errors = validate(schema, parse('{ employee(_id: "1") { id firstName } }'))
    assert errors and "Int cannot represent" in errors[0].message
    assert validate(schema, parse("{ employee(_id: 1) { id firstName } }")) == []
