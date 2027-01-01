# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 954d480d-3277-4e92-9a40-3a6606fefd31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The default demo answers "What is the adoption rate for each breed linked to inquiries?" in
the pet-store and shelter domains along animal_breeds -> pets -> inquiries (REQ-603, paths first).

The demo registers two breed tables from the GraphQL demo: animal_breeds, the catalogue, related
to pets (PETS_OF_BREED, BREED_INFO) and assignments; and animal_breed, one breed fetched by its
required ``name`` argument, related to nothing. A table selection naming animal_breed beside the
tables a path connects made the question Not available, "no registered relationship connects
shelter.animal_breed to the other tables the question names". A table read only by its argument
is left out of the path's tables when the others connect, and the selector is told which tables
need an argument. A table no path connects that needs no argument is still Not available.

The model is config/provisa-install.yaml as the default demo loads it, every table of the two
domains with its columns, arguments and relationships.
"""

# Requirements: REQ-355, REQ-603, REQ-1986, REQ-2427

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from provisa.agents.contract import API, SQL_CYPHER
from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.core.config_loader import read_config_with_includes
from provisa.core.models import config_table_name
from provisa.gql.label_map import CypherLabelMap
from provisa.nl.paths import ConnectingPath, Unconnected, joinable_selection, paths_first

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_DEMO = _REPO / "config" / "provisa-install.yaml"
_SCOPE = frozenset({"pet-store", "shelter"})
_QUESTION = "What is the adoption rate for each breed linked to inquiries?"
_ROLE = "default"
_COLUMN_KEYS = ("native_filter_type", "native_filter_required", "is_primary_key")


def _schema_input() -> SchemaInput:
    """The demo's tables of the two domains, each named as it is served (its alias, else its
    table), with its columns and arguments, and the relationships between two of them."""
    _naming.configure(gql="apollo_graphql", sql="snake")
    config = json.loads(json.dumps(read_config_with_includes(_DEMO), default=str))
    tables = [t for t in config["tables"] if t["domain_id"] in _SCOPE]
    ids: dict[str, int] = {}
    rows, column_types = [], {}
    for i, t in enumerate(tables, start=1):
        ids[config_table_name(t)] = i
        if t.get("alias"):
            ids[t["alias"]] = i
        rows.append(
            {
                "id": i,
                "source_id": t["source_id"],
                "domain_id": t["domain_id"],
                "schema_name": t.get("schema", "default"),
                "table_name": t.get("alias") or config_table_name(t),
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [
                    {
                        "column_name": c["name"],
                        "visible_to": [_ROLE],
                        **{k: c[k] for k in _COLUMN_KEYS if k in c},
                    }
                    for c in t["columns"]
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        )
        column_types[i] = [
            ColumnMetadata(column_name=c["name"], data_type=c["data_type"], is_nullable=True)
            for c in t["columns"]
        ]
    relationships = []
    for r in config["relationships"]:
        ends = (r["source_table_id"], r["target_table_id"], r.get("via_table"))
        if any(e is not None and e not in ids for e in ends):
            continue
        rel = {k: v for k, v in r.items() if k != "via_table"}
        rel["source_table_id"], rel["target_table_id"] = ids[ends[0]], ids[ends[1]]
        if ends[2] is not None:
            rel["via_table_id"] = ids[ends[2]]
        relationships.append(rel)
    return SchemaInput(
        tables=rows,
        relationships=relationships,
        column_types=column_types,
        naming_rules=config.get("naming", {}).get("rules", []),
        role={"id": _ROLE, "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": d} for d in sorted(_SCOPE)],
        domain_prefix=config.get("naming", {}).get("domain_prefix", False),
    )


@pytest.fixture(scope="module")
def demo() -> SimpleNamespace:
    si = _schema_input()
    ctx = build_context(si)
    label_map = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    types = {node.table_name: tn for tn, node in label_map.nodes.items()}
    return SimpleNamespace(si=si, ctx=ctx, label_map=label_map, types=types)


def _sql_domain(domain_id: str | None) -> str:
    return _naming.domain_to_sql_name(domain_id) if domain_id else "default"


def _types(demo: SimpleNamespace, *tables: str) -> list[str]:
    return [demo.types[t] for t in tables]


#: The tables a selection named for the question: both breed tables, pets and inquiries.
_SELECTED = ("animal_breed", "animal_breeds", "pets", "inquiries")
#: The walk starts at the first of them by name, inquiries.
_FROM_INQUIRIES = "FROM pet_store.inquiries"
_INQUIRIES_TO_PETS = "JOIN pet_store.pets ON inquiries.pet_id = pets.id"
_PETS_TO_BREEDS = "JOIN shelter.animal_breeds ON pets.breed_name = animal_breeds.name"


def test_the_breed_lookup_needs_its_argument_and_no_relationship_reaches_it(demo):
    lookup = demo.types["animal_breed"]
    assert [p.name for p in demo.label_map.nodes[lookup].parameters if p.required]
    assert not [
        rm
        for rm in demo.label_map.relationships.values()
        if lookup in (rm.source_label, rm.target_label)
    ]


def test_the_lookup_named_beside_connected_tables_is_left_out(demo):
    kept = joinable_selection(demo.label_map, _types(demo, *_SELECTED))
    assert kept == set(_types(demo, "animal_breeds", "pets", "inquiries"))


def test_the_question_is_answered_along_breeds_pets_and_inquiries(demo):
    selected = joinable_selection(demo.label_map, _types(demo, *_SELECTED))
    found = paths_first(demo.label_map, None, selected, _sql_domain)
    assert isinstance(found, ConnectingPath), found
    assert _FROM_INQUIRIES in found.sql
    assert _INQUIRIES_TO_PETS in found.sql
    assert _PETS_TO_BREEDS in found.sql
    assert "animal_breed " not in found.sql


def test_paths_first_alone_still_names_the_lookup_it_cannot_join(demo):
    """The rule stays: a table no path connects makes paths_first Not available."""
    found = paths_first(demo.label_map, None, _types(demo, *_SELECTED), _sql_domain)
    assert isinstance(found, Unconnected)
    assert found.tables == ("shelter.animal_breed",)


def test_a_lookup_with_one_other_table_is_kept(demo):
    """Left out only when at least two other tables connect; otherwise the selection stands."""
    selected = set(_types(demo, "animal_breed", "inquiries"))
    assert joinable_selection(demo.label_map, selected) == selected


def test_an_unconnected_table_that_needs_no_argument_is_still_not_available(demo):
    unrelated = next(
        tn
        for tn, node in demo.label_map.nodes.items()
        if not any(p.required for p in node.parameters)
        and not any(
            tn in (rm.source_label, rm.target_label) for rm in demo.label_map.relationships.values()
        )
    )
    selected = {unrelated, *_types(demo, "animal_breeds", "pets", "inquiries")}
    assert joinable_selection(demo.label_map, selected) == selected
    found = paths_first(demo.label_map, None, selected, _sql_domain)
    assert isinstance(found, Unconnected)


def test_the_selector_is_told_which_tables_need_an_argument(demo):
    import asyncio

    from provisa.api.data.endpoint_dev import _run_table_selection

    asked: list[tuple[str, str]] = []

    class _Selector:
        def __init__(self, operation: str, **_kw: Any) -> None:
            assert operation == "table_selection"

        async def complete(self, prompt: str, system: str = "", max_tokens: int = 1024) -> str:
            asked.append((prompt, system))
            return "animal_breeds, pets, inquiries"

    nodes = {tn: demo.label_map.nodes[tn] for tn in _types(demo, *_SELECTED)}
    with patch("provisa.llm.client.ProvisaLLMClient", _Selector):
        selected = asyncio.run(
            _run_table_selection(
                nodes, _QUESTION, _sql_domain, {n.table_name: tn for tn, n in nodes.items()}
            )
        )
    assert selected == set(_types(demo, "animal_breeds", "pets", "inquiries"))
    ((prompt, system),) = asked
    assert "shelter.animal_breed (requires name)" in prompt
    assert "shelter.animal_breeds," in prompt
    assert "pet_store.pets," in prompt
    assert "choose it only when the question states that value" in system


def _described(demo: SimpleNamespace, table: str) -> tuple[list[str], set[str]]:
    """What the SQL writer is told of ``table``, and the names a statement may use of it."""
    from provisa.api.data.endpoint_dev import _build_schema_block, _collect_nl_user_tables

    every, _, _, _ = _collect_nl_user_tables(demo.ctx, ["*"], None)
    block, names = _build_schema_block(every, {demo.types[table]}, demo.ctx, _sql_domain, [], None)
    return block.splitlines(), names[table]


def test_the_sql_writer_sees_what_a_table_needs_apart_from_its_columns(demo):
    lines, names = _described(demo, "assignments_by_breed")
    assert lines == [
        "Table shelter.assignments_by_breed",
        "  Columns: breed_name, employee_id, end_date, id, role, start_date",
        "  Needs a value: _nf_breed_name (varchar)",
    ]
    assert {"breed_name", "_nf_breed_name"} <= names


def test_a_value_is_named_plainly_where_sql_binds_the_plain_name(demo):
    lines, names = _described(demo, "pet_by_id")
    assert "  Needs a value: petId (integer)" in lines
    assert "petid" in names
    assert not any("_nf_" in line for line in lines)


def test_a_value_a_table_can_do_without_is_said_to_be_optional(demo):
    from dataclasses import replace

    table_id = demo.label_map.nodes[demo.types["pet_by_id"]].table_id
    (fact,) = demo.ctx.parameters[table_id]
    optional = replace(fact, required_by_source=False, required_by_steward=False)
    with patch.dict(demo.ctx.parameters, {table_id: (optional,)}):
        lines, _ = _described(demo, "pet_by_id")
    assert "  Takes a value: petId (integer)" in lines
    assert not any("Needs a value" in line for line in lines)


def test_a_table_that_needs_nothing_says_nothing_of_it(demo):
    lines, _ = _described(demo, "assignments")
    assert not any("a value:" in line for line in lines)


def test_a_relationship_that_supplies_a_value_is_no_reason_to_leave_its_table_out(demo):
    """petById joins each pet of a status to the table that needs its id."""
    from provisa.nl.prompt import NEEDS_A_VALUE

    joined = demo.ctx.joins[(demo.types["pet_by_status"], "petById")]
    (fact,) = demo.ctx.parameters[joined.target.table_id]
    assert fact.required and joined.target_column == fact.column
    assert "a registered relationship to the table supplies it" in NEEDS_A_VALUE


@pytest.mark.parametrize("target", ["graphql", "cypher"])
def test_each_writer_is_told_when_to_read_a_table_that_needs_a_value(target):
    from provisa.nl.prompt import NEEDS_A_VALUE, build_prompt

    assert NEEDS_A_VALUE in build_prompt(_QUESTION, target, "type Query { a: Int }")


def test_the_sql_writer_is_told_when_to_read_a_table_that_needs_a_value(demo):
    import asyncio

    from provisa.api.data.endpoint_dev import _run_sql_generation_loop
    from provisa.nl.prompt import NEEDS_A_VALUE

    told: list[str] = []

    class _Writer:
        def __init__(self, *_a: Any, **_k: Any) -> None: ...

        async def complete(self, prompt: str, system: str = "", max_tokens: int = 1024) -> str:
            told.append(system)
            return "SELECT assignments_by_breed.role FROM shelter.assignments_by_breed"

    async def _runs(_sql: str) -> str | None:
        return None

    lines, names = _described(demo, "assignments_by_breed")
    with (
        patch("provisa.llm.client.ProvisaLLMClient", _Writer),
        patch("provisa.compiler.pivot.served_columns", return_value={}),
    ):
        asyncio.run(
            _run_sql_generation_loop(
                "Who looks after the Siamese?",
                "\n".join(lines),
                demo.ctx,
                None,
                {},
                [],
                {"assignments_by_breed": names},
                check=_runs,
                any_join=False,
                scoped=False,
            )
        )
    assert NEEDS_A_VALUE in told[0]


#: The GraphQL root that reaches the three tables, and a query rooted there that walks the path.
_ROOT = "Root the query at ps__pets"
_BREED_GRAPHQL = (
    "query AdoptionByBreed {\n"
    "  ps__pets {\n"
    "    available\n"
    "    animalBreed { name }\n"
    "    inquiries { id status }\n"
    "  }\n"
    "}"
)
_TWO_ROOTS = "query Q { ps__pets { name } ps__inquiries { id } }"


def _app_state(demo: SimpleNamespace) -> Any:
    from tests.unit.test_nl_runner import _make_app_state

    state = _make_app_state()
    state.contexts = {_ROLE: demo.ctx}
    state.schemas = {_ROLE: generate_schema(demo.si)}
    state.schema_build_cache = {}
    state.tables = []
    state.model_db = None
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [API, SQL_CYPHER])
async def test_the_job_answers_the_question_along_the_breed_path(demo, choice):
    """run_nl_job, as the reported request asked it (two domains), by the API languages and by SQL / Cypher: the
    selection names both breed tables, pets and inquiries; the GraphQL generation is given the root
    that reaches all three and its query is the panel's, and the SQL is either compiled from it
    (API) or generated with the path inquiries -> pets -> animal_breeds."""
    from provisa.nl.job import InMemoryJobStore, NlJob, new_job_id
    from provisa.nl.loop import LLMClient
    from provisa.nl.runner import run_nl_job

    selected = set(_types(demo, *_SELECTED))

    async def _select(*_a: Any, **_k: Any) -> set[str]:
        return selected

    async def _execute(q, target, role, app_state, *, deliver):
        return {"columns": [], "rows": []}

    async def _own(tree, role, app_state, *, shown, deliver):
        return {"columns": [], "rows": []}

    sql_schemas: list[str] = []

    async def _sql_loop(question, schema_block, *_a: Any, **_k: Any):
        sql_schemas.append(schema_block)
        return "SELECT name FROM pet_store.pets", 1, None

    graphql_prompts: list[str] = []

    class _Model(LLMClient):
        """Writes the GraphQL that walks the path only when the prompt names its root."""

        async def complete(self, prompt: str) -> str:
            if "Generate a GraphQL query" not in prompt:
                return "NOT_APPLICABLE"
            graphql_prompts.append(prompt)
            return _BREED_GRAPHQL if _ROOT in prompt else _TWO_ROOTS

    class _Provisa(_Model):
        """The API choice's GraphQL is written by the org's model client: the same stand-in."""

        def __init__(self, operation: str, **_kw: Any) -> None:
            self.operation = operation

        async def complete(self, prompt: str, system: str = "", **_kw: Any) -> str:  # type: ignore[override]
            return await super().complete(prompt)

    async def _compiled(role: str, query: str, variables: dict) -> list[dict]:
        """The API choice's GraphQL compiled to its semantic SQL against the demo's own model."""
        import sqlglot

        from provisa.compiler.parser import parse_query
        from provisa.compiler.sql_gen import compile_query

        compiled = compile_query(parse_query(state.schemas[_ROLE], query, ctx=demo.ctx), demo.ctx)
        return [
            {
                "semantic_sql": c.sql,
                "semantic_tree": sqlglot.parse_one(c.sql, read="postgres"),
                "compiled_cypher": None,
            }
            for c in compiled
        ]

    state = _app_state(demo)
    store = InMemoryJobStore()
    job_id = new_job_id()
    await store.put(NlJob(job_id=job_id, nl_query=_QUESTION, role=_ROLE))
    with (
        patch("provisa.api.admin.dev_queries.compile_query", _compiled),
        patch("provisa.api.data.endpoint_dev._run_table_selection", _select),
        patch("provisa.pgwire.governed_plan.role_governance", return_value=None),
        patch("provisa.nl.executor.execute", side_effect=_execute),
        patch("provisa.nl.executor.execute_own_sql", side_effect=_own),
        patch("provisa.api.data.endpoint_dev._run_sql_generation_loop", _sql_loop),
        patch("provisa.llm.client.ProvisaLLMClient", _Provisa),
    ):
        await run_nl_job(
            job_id,
            _QUESTION,
            _ROLE,
            state,
            store,
            _Model(),
            choice,
            deliver=None,
            scope=_SCOPE,
        )
    job = await store.get(job_id)
    assert job is not None
    for target in ("graphql", "sql", "cypher"):
        error = job.branches[target].error or ""
        assert "no registered relationship connects" not in error, (target, error)
    assert job.branches["graphql"].query == _BREED_GRAPHQL, job.branches["graphql"].error
    assert len(graphql_prompts) == 1
    assert "ps__pets.inquiries reaches ps__inquiries" in graphql_prompts[0]
    assert "ps__pets.animalBreed reaches s__animalBreeds" in graphql_prompts[0]
    assert job.branches["sql"].query is not None, job.branches["sql"].error
    if choice == API:
        # Its SQL is compiled from the one GraphQL query: it joins the three tables.
        assert sql_schemas == []
        assert "inquiries" in job.branches["sql"].query
        assert "animal_breeds" in job.branches["sql"].query
        return
    (schema_block,) = sql_schemas
    path = schema_block.split("CONNECTING PATH (registered relationships):\n", 1)[1]
    assert _FROM_INQUIRIES in path
    assert _INQUIRIES_TO_PETS in path
    assert _PETS_TO_BREEDS in path
    # The lookup is not among the tables the generation's schema describes.
    assert "shelter.animal_breed " not in schema_block
    assert "shelter.animal_breed(" not in schema_block


def test_an_example_naming_the_lookup_beside_the_breed_path_is_offered(demo):
    """/query/nl/examples holds each example to the path its tables need, by the rule the job
    reads them with: the lookup beside connected tables is offered; a table no path connects is
    not."""
    from provisa.nl.examples import _Reach, _unusable

    state = _app_state(demo)
    tables = {
        f"{_sql_domain(n.domain_id)}.{n.table_name}": tn for tn, n in demo.label_map.nodes.items()
    }
    fields = {
        name: frozenset(demo.label_map.nodes[tn].properties.values()) for name, tn in tables.items()
    }
    surface = SimpleNamespace(context=demo.ctx)
    reach = _Reach("", fields, tables, frozenset(), surface, None)
    lookup_too = {
        "question": _QUESTION,
        "tables": [
            "shelter.animal_breed",
            "shelter.animal_breeds",
            "pet_store.pets",
            "pet_store.inquiries",
        ],
        "fields": [],
        "metrics": [],
    }
    assert _unusable(lookup_too, reach, _ROLE, state, _SCOPE) is None
    unrelated = next(
        name
        for name, tn in tables.items()
        if not any(p.required for p in demo.label_map.nodes[tn].parameters)
        and not any(
            tn in (rm.source_label, rm.target_label) for rm in demo.label_map.relationships.values()
        )
    )
    apart = {**lookup_too, "tables": [unrelated, "pet_store.pets", "pet_store.inquiries"]}
    assert "no registered relationship connects" in (
        _unusable(apart, reach, _ROLE, state, _SCOPE) or ""
    )
