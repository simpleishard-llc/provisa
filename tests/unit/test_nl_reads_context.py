# Copyright (c) 2026 Kenneth Stott
# Canary: b7e2c415-0d9a-4f63-a1c8-64f0e92d7b3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2473: a question is read with the Context -- the ontology terms its words mean, with their
definitions and the tables and columns that carry them, the entity's golden record table and the
library passages the terms cite -- within the role's rights and the selected domains, and How this
was answered names the terms used.

Two domains over a real control plane: ``sales`` (accounts, orders and an adopted golden record
view) and ``hr`` (employees). Nothing is named "client" but the term.
"""

# Requirements: REQ-2473

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import insert, select, update

from provisa.agents.contract import API, SQL_CYPHER, QueryChoice
from provisa.api import search_commands
from provisa.api.mcp import tools
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.core.models import Column, Metric, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    entities,
    glossary_term_drafts,
    glossary_term_refs,
    glossary_term_scans,
    glossary_terms,
    registered_tables,
    sources,
)
from provisa.executor.result import QueryResult
from provisa.nl import context_terms, runner
from provisa.nl.context_terms import QuestionContext, read_context
from provisa.nl.job import InMemoryJobStore, NlJob, new_job_id
from provisa.nl.prompt import format_context
from provisa.nl.scope import label_map_within
from provisa.reference_library import library, retrieve, store
from provisa.transpiler.router import Route
from tests.helpers import stand_in_plan
from tests.role_state import RoleState
from tests.unit.library_sections_double import caller_library

pytestmark = pytest.mark.asyncio

QUESTION = "how many clients joined last month"
_SQL = "SELECT COUNT(accounts.id) AS n FROM sales.accounts LIMIT 100"

_COLUMNS = {
    "accounts": ["id", "joined_on", "secret_score"],
    "orders": ["id", "account_id", "ordered_on"],
    "golden_party": ["id", "full_name"],
    "employees": ["id", "salary"],
}
_DOMAIN = {"accounts": "sales", "orders": "sales", "golden_party": "sales", "employees": "hr"}
#: A column the analyst is not served.
_HIDDEN = ("accounts", "secret_score")

_WORDS = ("client", "purchaser", "staff", "deposit")


def _vector(text: str) -> list[float]:
    """An embedding by the words a text holds, with "buyers" meaning what "purchaser" does."""
    text = text.lower().replace("buyer", "purchaser")
    return [1.0 + 10.0 * len(re.findall(w, text)) for w in _WORDS]


async def _embed(texts: list[str]) -> list[list[float]]:
    return [_vector(t) for t in texts]


EMBEDDER = library.Embedder(model="words", embed=_embed)


@dataclass
class _Org:
    db: Any
    state: Any
    ctx: Any
    ids: dict[str, int]

    async def read(
        self, question: str = QUESTION, scope: frozenset[str] | None = None
    ) -> QuestionContext:
        labels = runner._build_cypher_label_map(self.ctx, "analyst", self.state)
        return await read_context(
            self.state,
            "analyst",
            question,
            scope,
            self.ctx,
            label_map_within(labels, scope),
            {"revenue"},
        )

    async def term(
        self,
        name: str,
        definition: str | None,
        *,
        approved: bool = True,
        table: str | None = None,
        column: str | None = None,
        domain: str = "sales",
        **flags: bool,
    ) -> int:
        """A term carried by ``table``, as its class or by its ``column``."""
        async with self.db.acquire() as conn:
            made = await conn.execute_core(
                insert(glossary_terms)
                .values(name=name, definition=definition, approved=approved, **flags)
                .returning(glossary_terms.c.id)
            )
            term_id = int(made.fetchone()[0])
            await glossary_repo.set_declared_domains(conn, term_id, {domain})
            if table is not None and column is None:
                await conn.execute_core(
                    update(registered_tables)
                    .where(registered_tables.c.id == self.ids[table])
                    .values(class_term_id=term_id)
                )
            elif table is not None:
                await conn.execute_core(
                    insert(glossary_term_refs).values(
                        term_id=term_id, table_id=self.ids[table], column_name=column
                    )
                )
        return term_id

    async def edge(self, a: int, b: int, rel_type: str) -> None:
        async with self.db.acquire() as conn:
            await glossary_repo.add_edge(conn, a, b, rel_type)


def _surface(ids: dict[str, int], role: dict) -> tuple[Any, Any]:
    tables = [
        {
            "id": ids[name],
            "source_id": "pg",
            "domain_id": _DOMAIN[name],
            "schema_name": "s",
            "table_name": name,
            "columns": [
                {"column_name": c, "visible_to": ["nobody" if (name, c) == _HIDDEN else "analyst"]}
                for c in columns
            ],
            "write_ops": [],
            "write_returns_rows": True,
            "write_refused_forms": [],
        }
        for name, columns in _COLUMNS.items()
    ]
    si = SchemaInput(
        tables=tables,
        relationships=[
            {
                "id": "ord-acc",
                "source_table_id": ids["orders"],
                "target_table_id": ids["accounts"],
                "source_column": "account_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ],
        column_types={
            ids[name]: [
                ColumnMetadata(column_name=c, data_type="integer", is_nullable=False)
                for c in columns
            ]
            for name, columns in _COLUMNS.items()
        },
        naming_rules=[],
        role=role,
        domains=[{"id": d, "description": ""} for d in ("sales", "hr")],
    )
    return generate_schema(si), build_context(si)


@pytest.fixture
async def org(control_plane, monkeypatch):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        for d in ("sales", "hr"):
            c.execute(insert(domains).values(id=d, description=""))
        c.execute(insert(sources).values(id="__derived__", type="derived"))
    db = control_plane.org()
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        for name, columns in _COLUMNS.items():
            ids[name] = await table_repo.upsert(
                conn,
                Table(
                    source_id="__derived__",
                    domain_id=_DOMAIN[name],
                    schema_name="s",
                    table_name=name,
                    columns=[Column(name=c, data_type="integer", visible_to=[]) for c in columns],
                    view_sql="SELECT 1",
                ),
            )
        # The terms table sync drafted are cleared: each test states its own ontology.
        await conn.execute_core(sa.delete(glossary_term_refs))
        await conn.execute_core(update(registered_tables).values(class_term_id=None))
        await conn.execute_core(sa.delete(glossary_terms))
    role = {
        "id": "analyst",
        "capabilities": ["query_development"],
        "domain_access": ["*", "meta", "ontology", "ops"],
        "relationship_guard": False,
    }
    schema, ctx = _surface(ids, role)
    state = RoleState(
        schemas={"analyst": schema},
        contexts={"analyst": ctx},
        roles={"analyst": role},
        tables=[],
        metrics={},
        model_db=db,
        config=SimpleNamespace(vector_models=[], nl=SimpleNamespace(rate_limit=None)),
        rate_limiter=None,
        security_high=False,
        engine_conn=None,
        schema_build_cache={},
    )
    monkeypatch.setattr(tools, "enabled_embedding_model", AsyncMock(return_value=None))
    yield _Org(db, state, ctx, ids)


@pytest.fixture
def embedded(monkeypatch):
    """The org has an embedding model."""
    monkeypatch.setattr(tools, "enabled_embedding_model", AsyncMock(return_value=object()))
    monkeypatch.setattr(retrieve, "org_embedder", AsyncMock(return_value=EMBEDDER))


async def _client_means_customer(org: _Org) -> tuple[int, int]:
    """``client`` is a synonym of ``customer``, whose table is ``accounts``."""
    customer = await org.term("customer", "A party with an account.", table="accounts")
    client = await org.term("client", "A party we serve.")
    await org.edge(client, customer, "SYNONYM_OF")
    return client, customer


# -- the terms a question is read with ------------------------------------------------------------


async def test_a_synonym_leads_to_the_table_named_otherwise(org):
    await _client_means_customer(org)
    (term,) = (await org.read()).terms
    assert (term.name, term.definition) == ("client", "A party we serve.")
    assert term.synonyms == (("customer", "A party with an account."),)
    assert [t.names["sql"] for t in term.tables] == ["sales.accounts"]


async def test_each_language_is_given_its_own_names(org):
    await org.term("signup day", "When a party joined.", table="accounts", column="joined_on")
    context = await org.read("clients by signup day")
    meta = next(m for m in org.ctx.tables.values() if m.table_id == org.ids["accounts"])
    assert "sales.accounts (joined_on)" in format_context(context, "sql")
    assert f"{meta.type_name} (joinedOn)" in format_context(context, "graphql")
    node = runner._build_cypher_label_map(org.ctx, "analyst", org.state).nodes[meta.type_name]
    assert f"data: {node.label} (" in format_context(context, "cypher")


async def test_an_abbreviation_and_a_plural_are_the_term(org):
    await org.term("company account", "A corporate account.", table="accounts")
    for question in ("list company acct", "list companies accounts"):
        assert [t.name for t in (await org.read(question)).terms] == ["company account"]


async def test_an_approved_term_is_before_a_proposed_one_which_is_marked(org):
    await org.term("last month", "The month before this one.", approved=True, table="orders")
    draft = await org.term("client", "A party.", approved=False)
    customer = await org.term("customer", "A party with an account.", table="accounts")
    await org.edge(draft, customer, "SYNONYM_OF")
    context = await org.read()
    # The question names client first; the approved term is still before it.
    assert [(t.name, t.status) for t in context.terms] == [
        ("last month", "approved"),
        ("client", "draft"),
    ]
    text = format_context(context, "sql")
    assert "- client [proposed, not yet approved]: A party." in text
    assert "- last month: The month" in text


@pytest.mark.parametrize(
    "flags",
    [
        {"retired": True},
        {"deprecated": True},
        {"deprecation_asserted": True},
        {"approved": False},  # nothing approved on its path: hidden from an agent
    ],
    ids=["retired", "deprecated", "deprecation_asserted", "hidden"],
)
async def test_a_term_withdrawn_or_hidden_is_not_used(org, flags):
    await org.term("client", "A party.", table="accounts", **flags)
    assert (await org.read()) == QuestionContext()


async def test_a_kind_of_term_brings_the_narrower_terms_under_it(org):
    client = await org.term("client", "A party we serve.", table="accounts")
    lapsed = await org.term("lapsed buyer", "No order in a year.", table="orders", column="id")
    broader = await org.term("party", "Anyone.", table="employees")
    await org.edge(lapsed, client, "KIND_OF")
    await org.edge(client, broader, "KIND_OF")
    (term,) = (await org.read()).terms
    assert [n.name for n in term.narrower] == ["lapsed buyer"]
    assert "lapsed buyer: No order in a year." in format_context(QuestionContext((term,)), "sql")


async def test_a_few_terms_are_given_not_all(org):
    held = [(t, c) for t in ("accounts", "orders", "golden_party") for c in _COLUMNS[t]]
    carrying = [h for h in held if h != _HIDDEN]
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf"]
    for word, (table, column) in zip(words, carrying, strict=True):
        await org.term(word, f"The {word}.", table=table, column=column)
    context = await org.read(" ".join(words))
    assert [t.name for t in context.terms] == words[: context_terms.MAX_TERMS]


async def test_a_term_near_in_meaning_is_found_after_the_ones_named(org, embedded):
    await org.term("purchaser", "Who buys.", table="orders")
    await org.term("client", "A party.", table="accounts")
    context = await org.read("clients who are buyers")
    assert [t.name for t in context.terms] == ["client", "purchaser"]
    assert not context.by_name_only


async def test_an_embedding_model_that_does_not_answer_is_said(org, embedded, monkeypatch):
    async def _down(_texts):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(
        retrieve, "org_embedder", AsyncMock(return_value=library.Embedder("words", _down))
    )
    await _client_means_customer(org)
    context = await org.read()
    assert [t.name for t in context.terms] == ["client"] and context.by_name_only


# -- within rights and domains --------------------------------------------------------------------


async def test_a_term_of_an_unselected_domain_is_neither_used_nor_named(org, embedded):
    await org.term("client", "Who staff serve.", table="employees", domain="hr")
    assert [t.name for t in (await org.read()).terms] == ["client"]
    assert (await org.read(scope=frozenset({"sales"}))).terms == ()


async def test_a_term_of_two_domains_names_only_the_selected_ones_tables(org):
    term = await org.term("client", "A party.", table="accounts", column="id")
    async with org.db.acquire() as conn:
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term, table_id=org.ids["employees"], column_name="salary"
            )
        )
    for target in ("sql", "graphql", "cypher"):
        text = format_context(await org.read(scope=frozenset({"sales"})), target)
        assert "client" in text and "mployees" not in text and "salary" not in text
        assert "mployees" in format_context(await org.read(), target)


async def test_a_selection_already_bound_is_not_widened(org):
    from provisa.security.selected_domains import within

    await org.term("client", "Who staff serve.", table="employees", domain="hr")
    with within(frozenset({"sales"})):
        assert (await org.read()).terms == ()


async def test_a_role_that_does_not_read_the_domain_is_given_nothing_of_it(org):
    await org.term("client", "Who staff serve.", table="employees", domain="hr")
    org.state.roles["analyst"]["domain_access"] = ["sales"]
    assert (await org.read()).terms == ()


async def test_a_column_the_role_is_not_served_is_not_named(org):
    await org.term("client", "A party.", table="accounts", column="secret_score")
    assert (await org.read()).terms == ()


# -- the entity and the library -------------------------------------------------------------------


async def test_an_entity_is_offered_its_golden_record_table_with_its_sources(org):
    client, _customer = await _client_means_customer(org)
    async with org.db.acquire() as conn:
        await conn.execute_core(insert(entities).values(name="party", term_id=client))
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == org.ids["golden_party"])
            .values(golden_record={"entity": "party", "made_by": "ann", "made_at": "2026-12-01"})
        )
    text = format_context(await org.read(), "sql")
    assert "golden record table, one row for each: sales.golden_party" in text
    assert "its sources: sales.accounts" in text


POLICY = b"""# Policy

A client is a party we serve.

## Joining

A client joins on the day of the first deposit.

## Parking

Parking is behind the building.
"""


async def _cited(org: _Org, term_id: int, ordinals: list[int]) -> None:
    """The library keeps the policy, whose passages ``ordinals`` the term cites."""
    async with org.db.acquire() as conn:
        document = await library.add(
            conn,
            library.file_content("policy.md", POLICY),
            source_kind=store.FILE,
            domains=["*"],
            status=store.KEPT,
            added_by="alice",
            model_db=org.db,
        )
        texts = {p.ordinal: p.text for p in await store.passages(conn, document)}
        scan = await conn.execute_core(
            insert(glossary_term_scans)
            .values(
                document_id=document,
                document_title="scanned",
                document_source="scanned",
                domains="[]",
                status="done",
            )
            .returning(glossary_term_scans.c.id)
        )
        passages = [
            {"ordinal": o, "section": None, "page": None, "quote": texts[o]} for o in ordinals
        ]
        await conn.execute_core(
            insert(glossary_term_drafts).values(
                scan_id=int(scan.fetchone()[0]),
                ordinal=0,
                name="draft",
                category="concept",
                sense="",
                definition_kind="missing",
                proposal="merge",
                payload=json.dumps({"passages": passages}),
                status="merged",
                term_id=term_id,
                match_term_id=term_id,
            )
        )


async def test_only_a_passage_a_matched_term_cites_is_given(org, embedded, monkeypatch):
    client = await org.term("client", "A party.", table="accounts")
    other = await org.term("staff", "Who works here.", table="employees")
    await _cited(org, client, [1])

    async def _library(_state, _role, _model):
        async with org.db.acquire() as conn:
            return await caller_library(conn, None, EMBEDDER)

    monkeypatch.setattr(retrieve, "caller_library", _library)
    context = await org.read()
    (passage,) = context.passages
    assert passage.term == "client" and "first deposit" in passage.text
    text = format_context(context, "sql")
    assert "first deposit" in text and "Parking" not in text

    async with org.db.acquire() as conn:
        await conn.execute_core(update(glossary_term_drafts).values(term_id=other))
        await conn.execute_core(
            update(glossary_terms).where(glossary_terms.c.id == other).values(retired=True)
        )
    assert (await org.read()).passages == ()


# -- the generator, and How this was answered -----------------------------------------------------


class _Sent:
    """ProvisaLLMClient's stand-in: what each purpose was sent, and ``sql`` as every query."""

    sent: list[tuple[str, str]] = []

    def __init__(self, purpose: str = "", **_k: Any) -> None:
        self._purpose = purpose

    async def complete(self, prompt: str, system: str | None = None, max_tokens: int = 0) -> str:
        _Sent.sent.append((self._purpose, f"{system or ''}\n{prompt}"))
        return "accounts" if self._purpose == "table_selection" else _SQL


@pytest.fixture
def generated(org, monkeypatch):
    """The generator run with a stand-in model, its statements answered by a stand-in engine."""
    _Sent.sent = []

    async def _batch(sql, role, app_state, *, deliver, buffered, answered):
        plan = stand_in_plan(
            route=Route.DIRECT,
            ctx=org.ctx,
            audit=SimpleNamespace(enforced={"row_filters": {}}),
        )
        result = QueryResult(rows=[(3,)], column_names=["n"])
        answered(plan, result)
        return result

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _batch)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", lambda *_a: None)
    monkeypatch.setattr("provisa.core.org_secrets.read_org_api_keys", AsyncMock(return_value={}))
    monkeypatch.setattr("provisa.core.org_settings.resolve_org_config", AsyncMock(return_value={}))
    with patch("provisa.llm.client.ProvisaLLMClient", _Sent):
        yield


async def _ask(
    org: _Org, question: str = QUESTION, *, choice: QueryChoice = SQL_CYPHER, scope=None
) -> dict:
    job_store = InMemoryJobStore()
    job_id = new_job_id()
    await job_store.put(NlJob(job_id=job_id, nl_query=question, role="analyst"))
    await runner.run_nl_job(
        job_id,
        question,
        "analyst",
        org.state,
        job_store,
        _Sent("branch"),  # type: ignore[arg-type]
        choice,
        deliver=None,
        scope=scope,
    )
    job = await job_store.get(job_id)
    assert job is not None
    return job.branches


async def test_the_question_reads_accounts_and_the_answer_names_the_term(org, generated):
    await _client_means_customer(org)
    await org.term("last month", "The month before this one.", table="orders")
    sql = (await _ask(org))["sql"]
    assert sql.error is None and '"sales"."accounts"' in sql.query
    selection = [p for purpose, p in _Sent.sent if purpose == "table_selection"]
    assert selection and all("data: sales.accounts" in p for p in selection)
    # last month was sent too, and its table was not read: it is not a term the answer used.
    assert sql.how["model_input"]["terms"] == 2
    assert sql.how["terms"] == [
        {
            "name": "client",
            "status": "approved",
            "definition": "A party we serve.",
            "same_as": ["customer"],
            "narrower": [],
            "tables": ["accounts"],
        }
    ]
    json.dumps(sql.how)


@pytest.mark.parametrize(
    ("reads", "used"),
    [
        ("accounts.joined_on", True),
        ("joined_on", True),
        ("*", True),
        ("COUNT(*)", False),
        ("accounts.id", False),
    ],
)
async def test_a_column_s_term_is_used_only_where_the_column_is_read(
    org, generated, monkeypatch, reads, used
):
    await org.term("signup day", "When a party joined.", table="accounts", column="joined_on")
    monkeypatch.setitem(globals(), "_SQL", f"SELECT {reads} FROM sales.accounts LIMIT 100")
    sql = (await _ask(org, "accounts by signup day"))["sql"]
    assert sql.error is None and sql.how["model_input"]["terms"] == 1
    assert [t["name"] for t in sql.how["terms"]] == (["signup day"] if used else [])


@pytest.mark.parametrize("choice", [SQL_CYPHER, API])
async def test_every_language_is_given_the_definition(org, generated, choice):
    definition = "A customer with an order in the last 90 days."
    await org.term("active customer", definition, table="accounts")
    await _ask(org, "active customers", choice=choice)
    prompts = [p for purpose, p in _Sent.sent if purpose != "table_selection"]
    assert prompts and all(definition in p for p in prompts)
    targets = (
        {"GraphQL query (read-only"} if choice == API else {"GraphQL query (read-only", "Cypher"}
    )
    assert all(any(t in p for p in prompts) for t in targets)


async def test_a_definition_is_not_read_as_the_question(org, generated):
    """The SQL loop asks for the aggregate the question's words imply; a definition's "total" and
    "average" imply none, so the first statement stands."""
    await org.term("client", "A party whose total and average sales we keep.", table="accounts")
    sql = (await _ask(org, "how many clients"))["sql"]
    assert sql.error is None and sql.how["model_input"]["attempts"] == 1


async def test_a_governed_metric_still_answers_first(org, generated):
    await org.term("revenue", "What orders bring in.", table="orders")
    org.state.metrics = {
        "revenue": Metric(name="revenue", expression="SUM(orders.id)", visible_to=["analyst"])
    }
    sql = (await _ask(org, "revenue"))["sql"]
    assert sql.error is None and "metrics.revenue" in sql.query.replace('"', "")
    assert not any("PostgreSQL" in p for purpose, p in _Sent.sent if purpose == "sql_generation")
    assert sql.how["model_input"]["attempts"] == 0


async def test_the_tool_and_the_page_share_the_generator(org, generated, monkeypatch):
    """``generate_explore_queries``, the tool Polly and every agent call, within its domains."""
    await _client_means_customer(org)
    monkeypatch.setattr("provisa.nl.job.make_job_store", InMemoryJobStore)
    found = await search_commands.generate_explore_queries(
        org.state, "analyst", QUESTION, ["sales"]
    )
    assert '"sales"."accounts"' in found["sql"]["query"]
    assert any("A party we serve." in p for _purpose, p in _Sent.sent)
    _Sent.sent = []
    await search_commands.generate_explore_queries(org.state, "analyst", QUESTION, ["hr"])
    assert _Sent.sent and not any("A party we serve." in p for _purpose, p in _Sent.sent)


async def test_with_no_term_the_prompts_are_as_they_were(org, generated):
    await _ask(org)
    assert _Sent.sent and not any("BUSINESS TERMS" in p for _purpose, p in _Sent.sent)
    async with org.db.acquire() as conn:
        assert (await conn.execute_core(select(glossary_terms.c.id))).fetchall() == []
