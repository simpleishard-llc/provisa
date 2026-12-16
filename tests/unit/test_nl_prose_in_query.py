# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 81c1d44f-8cf5-46c6-b214-8478c34cca25
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""NL GraphQL generation on the pet-store demo: "show me a list of pets with the employees,
including their names, that are responsible for them" (REQ-355, REQ-356).

Reported failure (strict NL, every panel): the model returned a query followed by its reasoning
("Wait, I cannot use two root fields. ...") and every iteration failed with a bare
"Syntax Error: Unexpected Name 'Wait'". Two causes are covered here:

1. Prose before or after the query is named in the correction the model is given back, with the
   query part's own error, never extracted and accepted.
2. The model rooted the query at pets, which reaches no employee: the demo's relationships run
   pets -> animal_breeds and assignments -> animal_breeds / employees, so only assignments reaches
   every table the question needs. A two-root query's correction names the root field that reaches
   every table it listed, and the path to each.
"""

# Requirements: REQ-355, REQ-356

from __future__ import annotations

import pytest

from provisa.compiler import naming as _naming
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.nl.loop import LLMClient, generation_loop, make_graphql_compiler
from provisa.nl.prompt import build_prompt

_QUESTION = (
    "show me a list of pets with the employees, including their names, that are responsible "
    "for them"
)

# The tables and relationships of config/provisa-install.yaml that the question touches.
_TABLES = {
    1: ("pet-store", "pets", ["id", "name", "species", "breed_name"]),
    2: ("shelter", "animal_breeds", ["name", "size"]),
    3: ("shelter", "assignments", ["id", "employee_id", "breed_name", "role"]),
    4: ("shelter", "employees", ["id", "name", "department"]),
}
_RELATIONSHIPS = [
    {
        "id": "pets-to-shelter-breed",
        "alias": "BREED_INFO",
        "cardinality": "many-to-one",
        "source_table_id": 1,
        "source_column": "breed_name",
        "target_table_id": 2,
        "target_column": "name",
    },
    {
        "id": "shelter-assignments-to-breeds",
        "alias": "ASSIGNMENT_BREED",
        "graphql_alias": "breed",
        "cardinality": "many-to-one",
        "source_table_id": 3,
        "source_column": "breed_name",
        "target_table_id": 2,
        "target_column": "name",
    },
    {
        "id": "shelter-assignments-to-employees",
        "alias": "ASSIGNMENT_EMPLOYEE",
        "cardinality": "many-to-one",
        "source_table_id": 3,
        "source_column": "employee_id",
        "target_table_id": 4,
        "target_column": "id",
    },
    {
        "id": "shelter-breed-to-pets",
        "alias": "PETS_OF_BREED",
        "cardinality": "one-to-many",
        "source_table_id": 2,
        "source_column": "name",
        "target_table_id": 1,
        "target_column": "breed_name",
    },
]

# What the model returned, as the screenshot's error quotes it: two root fields, then its reasoning.
_TWO_ROOTS_THEN_PROSE = (
    "query PetsWithResponsibleEmployees {\n"
    "  pets {\n"
    "    name\n"
    "    breedName\n"
    "  }\n"
    "  employees {\n"
    "    name\n"
    "  }\n"
    "}\n"
    "\n"
    "Wait, I cannot use two root fields. Let me reconsider. The link between pets and employees "
    "goes through breed -> assignments. I should start from one root and traverse relationships."
)

# The one-root query the schema allows: assignments reaches both the pets and the employee.
_ONE_ROOT = (
    "query PetsWithResponsibleEmployees {\n"
    "  assignments {\n"
    "    role\n"
    "    employee { name }\n"
    "    breed { name pets { name species } }\n"
    "  }\n"
    "}"
)


def _col(name: str) -> ColumnMetadata:
    data_type = "integer" if name == "id" or name.endswith("_id") else "varchar(100)"
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=True)


@pytest.fixture()
def schema():
    _naming.configure(gql="apollo_graphql", sql="snake")
    tables = [
        {
            "id": table_id,
            "source_id": "demo",
            "domain_id": domain,
            "schema_name": "main",
            "table_name": table,
            "enable_aggregates": True,
            "enable_group_by": True,
            "columns": [{"column_name": c, "visible_to": ["org_admin"]} for c in columns],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
        for table_id, (domain, table, columns) in _TABLES.items()
    ]
    return generate_schema(
        SchemaInput(
            tables=tables,
            relationships=_RELATIONSHIPS,
            column_types={
                table_id: [_col(c) for c in columns]
                for table_id, (_, _, columns) in _TABLES.items()
            },
            naming_rules=[],
            role={"id": "org_admin", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "pet-store"}, {"id": "shelter"}],
        )
    )


def test_trailing_prose_is_named_in_the_correction(schema):
    result = make_graphql_compiler(schema)(_TWO_ROOTS_THEN_PROSE)
    assert not result.valid
    assert "text after the query" in result.error
    assert "Wait, I cannot use two root fields" in result.error
    assert "Return only the GraphQL query" in result.error
    # The query part's own error is given with it, so the next attempt fixes both at once.
    assert "2 root fields (pets, employees)" in result.error


def test_leading_prose_is_named_in_the_correction(schema):
    result = make_graphql_compiler(schema)(
        "Here is the query you asked for:\nquery Pets { pets { name } }"
    )
    assert not result.valid
    assert "text before the query" in result.error
    assert "Here is the query you asked for:" in result.error


def test_markdown_fences_are_named_as_text_around_the_query(schema):
    result = make_graphql_compiler(schema)("```graphql\nquery Pets { pets { name } }\n```")
    assert not result.valid
    assert "text before the query" in result.error
    assert "text after the query" in result.error


def test_prose_around_a_valid_query_is_still_refused(schema):
    """Naming the prose never turns into extracting the query: the response is what is judged."""
    result = make_graphql_compiler(schema)(
        "query Pets { pets { name } }\n\nThis lists every pet by name."
    )
    assert not result.valid
    assert "text after the query" in result.error


def test_a_syntax_error_with_no_query_inside_is_reported_as_it_is(schema):
    result = make_graphql_compiler(schema)("query Pets { pets { name }")
    assert not result.valid
    assert result.error.startswith("Parse error:")
    assert "text after the query" not in result.error


def test_two_roots_name_the_root_that_reaches_both(schema):
    result = make_graphql_compiler(schema)("query Q { pets { name } employees { name } }")
    assert not result.valid
    assert "assignments" in result.error
    assert "assignments.breed.pets" in result.error
    assert "assignments.employee" in result.error


def test_the_one_root_query_is_valid(schema):
    result = make_graphql_compiler(schema)(_ONE_ROOT)
    assert result.valid, result.error


def test_graphql_prompt_says_relationships_are_followed_as_declared():
    prompt = build_prompt(_QUESTION, "graphql", "type Query { a: Int }")
    assert "followed only through the relationship fields listed on its type" in prompt
    assert "not the first table the question names" in prompt
    assert "no reasoning before or after it" in prompt


@pytest.mark.asyncio
async def test_the_reported_question_converges_on_the_demo_model(schema):
    """The loop, with a model that answers as the reported one did until it is told which root
    reaches every table, ends in a valid query instead of five identical parse errors."""
    prompts: list[str] = []

    class _RecordedLLM(LLMClient):
        async def complete(self, prompt: str) -> str:
            prompts.append(prompt)
            if "assignments.employee" in prompt and "text after the query" in prompt:
                return _ONE_ROOT
            return _TWO_ROOTS_THEN_PROSE

    query, error = await generation_loop(
        _QUESTION, "graphql", "", make_graphql_compiler(schema), _RecordedLLM()
    )
    assert error is None
    assert query == _ONE_ROOT
    assert len(prompts) == 2
