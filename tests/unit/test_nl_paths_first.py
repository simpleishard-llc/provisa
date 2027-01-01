# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 607ed467-c6ff-4af4-9073-35ce99cd4aff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""NL paths first (REQ-603, amended 2026-12-15): before the first generation, the shortest
registered path connecting every table the question names is found, and the first prompt gives it
-- GraphQL the root that reaches every table and the dotted path to each, Cypher the pattern, SQL
the JOINs. A question whose tables no registered path connects is Not available, naming them, with
no generation.

The model is the pet-store demo's: pets -> animal_breeds (and back), assignments -> animal_breeds
and employees. "Pets with the employees responsible for them" names pets and employees; only
assignments reaches both through relationship fields.
"""

# Requirements: REQ-603

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from provisa.agents.contract import API, SQL_CYPHER, QueryChoice
from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.gql.label_map import CypherLabelMap
from provisa.nl.loop import (
    LLMClient,
    generation_loop,
    make_cypher_compiler,
    make_graphql_compiler,
    make_sql_compiler,
)
from provisa.nl.paths import ConnectingPath, Unconnected, paths_first, root_list_types

_QUESTION = "show me a list of pets with the employees that are responsible for them"

_TABLES = {
    1: ("pet-store", "pets", ["id", "name", "species", "breed_name"]),
    2: ("shelter", "animal_breeds", ["name", "size"]),
    3: ("shelter", "assignments", ["id", "employee_id", "breed_name", "role"]),
    4: ("shelter", "employees", ["id", "name", "department"]),
    # No registered relationship reaches it.
    5: ("pet-store", "suppliers", ["id", "name"]),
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

_GRAPHQL = (
    "query PetsWithResponsibleEmployees {\n"
    "  assignments {\n"
    "    employee { name }\n"
    "    breed { pets { name } }\n"
    "  }\n"
    "}"
)
_TWO_ROOTS = "query Q { pets { name } employees { name } }"


def _sql_domain(domain_id: str | None) -> str:
    return _naming.domain_to_sql_name(domain_id) if domain_id else "default"


def _col(name: str) -> ColumnMetadata:
    data_type = "integer" if name == "id" or name.endswith("_id") else "varchar(100)"
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=True)


def _schema_input() -> SchemaInput:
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
    return SchemaInput(
        tables=tables,
        relationships=_RELATIONSHIPS,
        column_types={
            table_id: [_col(c) for c in columns] for table_id, (_, _, columns) in _TABLES.items()
        },
        naming_rules=[],
        role={"id": "org_admin", "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": "pet-store"}, {"id": "shelter"}],
    )


@pytest.fixture()
def model() -> tuple[Any, CypherLabelMap]:
    si = _schema_input()
    return generate_schema(si), CypherLabelMap.from_schema(build_context(si), domain_access=["*"])


def _connecting(model: tuple[Any, CypherLabelMap]) -> ConnectingPath:
    schema, label_map = model
    found = paths_first(label_map, schema, ["Pets", "Employees"], _sql_domain)
    assert isinstance(found, ConnectingPath), found
    return found


def _cypher_from(paths: str) -> str:
    """The query a model writes from the pattern the prompt gives it."""
    pattern = paths.split(": ", 1)[1]
    return f"{pattern} RETURN pets.name, employees.name"


def _sql_from(paths: str) -> str:
    joins = paths.split(": ", 1)[1]
    return f"SELECT pets.name, employees.name {joins}"


class _Model(LLMClient):
    """Answers with ``right`` when the prompt carries ``needs``, else with ``wrong``."""

    def __init__(self, needs: list[str], right: str, wrong: str) -> None:
        self.needs, self.right, self.wrong = needs, right, wrong
        self.prompts: list[str] = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.right if all(n in prompt for n in self.needs) else self.wrong


def test_graphql_names_the_root_that_reaches_every_named_table(model):
    graphql = _connecting(model).graphql
    assert graphql.startswith("Root the query at assignments:")
    assert "assignments.breed.pets reaches pets" in graphql
    assert "assignments.employee reaches employees" in graphql


def test_cypher_gets_the_path_as_a_pattern_that_parses(model):
    _, label_map = model
    cypher = _connecting(model).cypher
    assert "(pets:PetStore:Pets)" in cypher
    assert "(employees:Shelter:Employees)" in cypher
    assert "(assignments:Shelter:Assignments)" in cypher
    assert "-[:ASSIGNMENT_EMPLOYEE]-" in cypher
    result = make_cypher_compiler(label_map)(_cypher_from(cypher))
    assert result.valid, result.error


def test_sql_gets_the_joins_that_walk_the_path(model):
    sql = _connecting(model).sql
    # The walk starts at the first named table by name and joins each next table once.
    assert "FROM shelter.employees JOIN shelter.assignments ON " in sql
    assert "employees.id = assignments.employee_id" in sql
    assert "JOIN shelter.animal_breeds ON assignments.breed_name = animal_breeds.name" in sql
    assert "JOIN pet_store.pets ON animal_breeds.name = pets.breed_name" in sql


def test_unconnected_tables_are_named(model):
    schema, label_map = model
    found = paths_first(label_map, schema, ["Pets", "Employees", "Suppliers"], _sql_domain)
    assert isinstance(found, Unconnected)
    assert found.tables == ("pet_store.suppliers",)
    assert "pet_store.suppliers" in found.reason


def test_no_two_tables_connected_names_every_table(model):
    schema, label_map = model
    found = paths_first(label_map, schema, ["Pets", "Suppliers"], _sql_domain)
    assert isinstance(found, Unconnected)
    assert found.tables == ("pet_store.pets", "pet_store.suppliers")


def test_one_named_table_needs_no_path(model):
    schema, label_map = model
    assert paths_first(label_map, schema, ["Pets"], _sql_domain) is None


@pytest.mark.asyncio
async def test_graphql_is_valid_on_the_first_try(model):
    schema, _ = model
    paths = _connecting(model).for_target("graphql")
    llm = _Model(["Root the query at assignments", "assignments.breed.pets"], _GRAPHQL, _TWO_ROOTS)
    query, error = await generation_loop(
        _QUESTION, "graphql", "", make_graphql_compiler(schema), llm, paths=paths
    )
    assert error is None
    assert query == _GRAPHQL
    assert len(llm.prompts) == 1


@pytest.mark.asyncio
async def test_cypher_is_valid_on_the_first_try(model):
    _, label_map = model
    paths = _connecting(model).for_target("cypher")
    right = _cypher_from(paths)
    llm = _Model([right.split(" RETURN")[0]], right, "MATCH (p:Pets), (e:Employees) RETURN p, e")
    query, error = await generation_loop(
        _QUESTION, "cypher", "", make_cypher_compiler(label_map), llm, paths=paths
    )
    assert error is None
    assert query == right
    assert len(llm.prompts) == 1


@pytest.mark.asyncio
async def test_sql_is_valid_on_the_first_try(model):
    paths = _connecting(model).for_target("sql")
    right = _sql_from(paths)
    llm = _Model([right.split("name ", 2)[2]], right, "SELECT FROM WHERE")
    query, error = await generation_loop(
        _QUESTION, "sql", "", make_sql_compiler(), llm, paths=paths
    )
    assert error is None
    assert query == right
    assert len(llm.prompts) == 1


def test_the_retry_hint_still_names_the_root_a_two_root_query_needs(model):
    """Retry hints remain for what the first prompt did not foresee: the one implementation."""
    schema, _ = model
    result = make_graphql_compiler(schema)(_TWO_ROOTS)
    assert not result.valid
    assert "Root the query at assignments: every table the query lists" in result.error
    assert "assignments.breed.pets" in result.error


def _job_state(selected: set[str]) -> Any:
    """run_nl_job's app state serving the demo model to role ``default``; the table selection
    answers ``selected`` (type names)."""
    from tests.unit.test_nl_runner import _make_app_state

    _naming.configure(gql="apollo_graphql", sql="snake")
    si = _schema_input()
    state = _make_app_state()
    state.contexts = {"default": build_context(si)}
    state.schemas = {"default": generate_schema(si)}
    state.schema_build_cache = {}
    state.tables = []
    state.model_db = None
    return state


async def _run(selected: set[str], llm: LLMClient, choice: QueryChoice = SQL_CYPHER) -> Any:
    from provisa.nl.job import InMemoryJobStore, NlJob, new_job_id
    from provisa.nl.runner import run_nl_job

    store = InMemoryJobStore()
    job_id = new_job_id()
    await store.put(NlJob(job_id=job_id, nl_query=_QUESTION, role="default"))

    async def _select(*_a: Any, **_k: Any) -> set[str]:
        return selected

    async def _execute(q, target, role, app_state, *, deliver):
        return {"columns": [], "rows": []}

    with (
        patch("provisa.api.data.endpoint_dev._run_table_selection", _select),
        patch("provisa.nl.executor.execute", side_effect=_execute),
    ):
        await run_nl_job(
            job_id, _QUESTION, "default", _job_state(selected), store, llm, choice, deliver=None
        )
    return await store.get(job_id)


@pytest.mark.asyncio
async def test_an_unconnected_question_is_not_available_with_no_generation():
    """run_nl_job: when the tables the question names are unconnected, every generated panel is
    Not available naming them, and the model is never asked."""
    asked: list[str] = []

    class _Never(LLMClient):
        async def complete(self, prompt: str) -> str:
            asked.append(prompt)
            return _GRAPHQL

    job = await _run({"Pets", "Employees", "Suppliers"}, _Never(), API)
    assert asked == []
    for target in ("graphql", "sql", "cypher"):
        branch = job.branches[target]
        assert branch.query is None
        assert branch.error.startswith("Not available"), (target, branch.error)
        assert "pet_store.suppliers" in branch.error, (target, branch.error)


@pytest.mark.asyncio
async def test_the_job_gives_the_graphql_root_in_the_first_prompt():
    """run_nl_job, SQL / Cypher: the GraphQL branch's first prompt names the root and the paths, and
    its first query is the panel's."""
    graphql_prompts: list[str] = []

    class _Model(LLMClient):
        async def complete(self, prompt: str) -> str:
            if "Generate a GraphQL query" not in prompt:
                return "NOT_APPLICABLE"
            graphql_prompts.append(prompt)
            return _GRAPHQL if "Root the query at assignments" in prompt else _TWO_ROOTS

    job = await _run({"Pets", "Employees"}, _Model())
    assert job.branches["graphql"].query == _GRAPHQL, job.branches["graphql"].error
    assert len(graphql_prompts) == 1
    assert "assignments.breed.pets reaches pets" in graphql_prompts[0]
    assert "assignments.employee reaches employees" in graphql_prompts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selected", "sent"),
    [
        ({"Suppliers"}, {"Suppliers"}),
        # The question names two; the path connecting them goes through the other two, one of them
        # the root the prompt gives.
        ({"Pets", "Employees"}, {"Pets", "Employees", "Assignments", "AnimalBreeds"}),
        # A selection naming no table leaves every one to be read.
        (set(), {"Pets", "Employees", "Assignments", "AnimalBreeds", "Suppliers"}),
    ],
    ids=["one", "connected", "none"],
)
async def test_the_api_choice_sends_the_schema_of_the_questions_tables_only(selected, sent):
    """run_nl_job, API: the schema in the prompt holds the tables the question names and those
    on the path connecting them, and no other table's types; the account says how many."""
    from graphql import build_schema

    seen: dict[str, Any] = {}

    async def _loop(
        nl_query, target, schema_sdl, compiler, llm, relevant_entities="", paths="", **_k
    ):
        seen.update(sdl=schema_sdl, paths=paths, target=target)
        return None, "stopped"

    described: list[int] = []

    class _Never(LLMClient):
        async def complete(self, prompt: str) -> str:
            raise AssertionError("the API chain has its own model client")

    with (
        patch("provisa.nl.runner.generation_loop", _loop),
        patch("provisa.nl.runner.note_described", described.append),
        patch("provisa.nl.runner._resolve_llm_org_ctx", AsyncMock(return_value=(None, {}))),
    ):
        await _run(selected, _Never(), API)

    assert seen["target"] == "graphql"
    schema = build_schema(seen["sdl"])
    held = {
        t
        for t in ("Pets", "Employees", "Assignments", "AnimalBreeds", "Suppliers")
        if schema.get_type(t) is not None
    }
    assert held == sent
    assert set(root_list_types(schema).values()) == sent
    assert described == [len(sent)]
    if len(selected) == 2:
        assert "Root the query at assignments" in seen["paths"]
        # The query the prompt leads to is one the sent schema accepts.
        assert make_graphql_compiler(schema)(_GRAPHQL).valid


def test_the_schema_of_a_questions_tables_has_the_query_root_alone():
    """A question is answered by a query, so what writes or subscribes is not sent."""
    from graphql import build_schema, print_schema

    from provisa.nl.scope import schema_of_tables

    si = _schema_input()
    whole = build_schema(
        print_schema(generate_schema(si))
        + "\ntype Mutation { renamePet(name: String): Pets }"
        + "\ntype Subscription { petsChanged: Pets }"
    )
    assert whole.mutation_type is not None and whole.subscription_type is not None

    sent = schema_of_tables(whole, build_context(si), {"Pets"})

    assert sent.mutation_type is None and sent.subscription_type is None
    assert set(root_list_types(sent).values()) == {"Pets"}


class _SelectorModel:
    """ProvisaLLMClient stand-in: the table selector replies ``selection``; the SQL generator
    answers a statement over pets; ``operations`` records every model role asked."""

    operations: list[str] = []
    selection = ""

    def __init__(self, operation: str, **_kw: Any) -> None:
        self.operation = operation
        _SelectorModel.operations.append(operation)

    async def complete(self, prompt: str, system: str = "", max_tokens: int = 1024) -> str:
        if self.operation == "table_selection":
            return _SelectorModel.selection
        return "SELECT name FROM pet_store.pets"


def _selector(reply: str):
    _SelectorModel.operations = []
    _SelectorModel.selection = reply
    return patch("provisa.llm.client.ProvisaLLMClient", _SelectorModel)


@pytest.mark.parametrize("reply", ["", "None of these tables answer it.", "unknown_table"])
def test_a_selection_naming_no_table_says_so_and_never_substitutes_every_table(reply):
    """REQ-603 (amended 2026-12-15): when the shared selection's reply names no table, the
    selection says so explicitly; it never stands for every table."""
    import asyncio

    from provisa.api.data.endpoint_dev import _run_table_selection

    nodes = {
        "Pets": type("N", (), {"domain_id": "pet-store", "table_name": "pets", "parameters": ()})(),
        "Suppliers": type(
            "N", (), {"domain_id": "pet-store", "table_name": "suppliers", "parameters": ()}
        )(),
    }
    with _selector(reply):
        selected = asyncio.run(
            _run_table_selection(
                nodes,
                _QUESTION,
                lambda d: d or "default",
                {"pets": "Pets", "suppliers": "Suppliers"},
            )
        )
    assert selected == set()
    assert _SelectorModel.operations == ["table_selection"]


@pytest.mark.asyncio
async def test_a_selection_naming_no_table_gives_no_path_hint_and_a_normal_generation():
    """run_nl_job: a table selection whose reply parses to no table gives no path hint, and each
    language is generated as usual -- never Not available for the tables no path connects."""
    from provisa.nl.job import InMemoryJobStore, NlJob, new_job_id
    from provisa.nl.runner import run_nl_job

    graphql_prompts: list[str] = []

    class _Model(LLMClient):
        async def complete(self, prompt: str) -> str:
            if "Generate a GraphQL query" not in prompt:
                return "NOT_APPLICABLE"
            graphql_prompts.append(prompt)
            return _GRAPHQL

    async def _execute(q, target, role, app_state, *, deliver):
        return {"columns": [], "rows": []}

    sql_schemas: list[str] = []

    async def _sql_loop(question, schema_block, *_a: Any, **_k: Any):
        sql_schemas.append(schema_block)
        return "SELECT name FROM pet_store.pets", 1, None

    store = InMemoryJobStore()
    job_id = new_job_id()
    await store.put(NlJob(job_id=job_id, nl_query=_QUESTION, role="default"))
    with (
        _selector("None of these tables answer it."),
        patch("provisa.nl.executor.execute", side_effect=_execute),
        # The SQL generator's own loop is covered elsewhere; here it records the schema it reads.
        patch("provisa.pgwire.governed_plan.role_governance", return_value=None),
        patch("provisa.api.data.endpoint_dev._run_sql_generation_loop", _sql_loop),
    ):
        await run_nl_job(
            job_id, _QUESTION, "default", _job_state(set()), store, _Model(), False, deliver=None
        )
    job = await store.get(job_id)

    assert _SelectorModel.operations.count("table_selection") == 1
    for target in ("graphql", "sql", "cypher"):
        error = job.branches[target].error or ""
        assert "no registered relationship connects" not in error, (target, error)
    assert job.branches["graphql"].query == _GRAPHQL, job.branches["graphql"].error
    assert len(graphql_prompts) == 1
    assert "Root the query at" not in graphql_prompts[0]
    assert "reaches pets" not in graphql_prompts[0]
    assert job.branches["sql"].query is not None, job.branches["sql"].error
    # The SQL generation still reads a schema -- every table the role may query -- with no path.
    assert len(sql_schemas) == 1
    assert "pet_store.pets" in sql_schemas[0]
    assert "pet_store.suppliers" in sql_schemas[0]
    assert "Multi-hop" not in sql_schemas[0]
    assert "CONNECTING PATH" not in sql_schemas[0]
