# Copyright (c) 2026 Kenneth Stott
# Canary: 7a95d2c8-1e4f-4b63-a0d7-c86b3f2e9145
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL request does not rebuild what its role, model and glossary already determine (REQ-2403).

The vocabulary is built once per role, model version and glossary version, and a query compiled,
lowered, validated and rendered once per vocabulary. Counted, never timed. Each case runs on a
real control plane, so a change to the glossary is one the repository makes and the next request
finds; only the engine is stood in for."""

# Requirements: REQ-2403, REQ-2135

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.responses import Response

from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.compiler.params import EntryStatement
from provisa.compiler.sql_validator import ValidationViolation
from provisa.core.repositories import glossary as glossary_repo
from provisa.executor.result import QueryResult
from provisa.pgwire import governed_plan
from provisa.security.selected_domains import wildcards_within
from provisa.sparql_query.vocabulary import column_iri, table_class_iri, term_iri
from tests.role_state import RoleState
from tests.unit.graph_session_double import empty_graph_sessions
from tests.unit.role_removed import denials_when_removed_at, outcomes
from tests.unit.test_cypher_kept_plan import _ctx, _govern_for_real, _Pipeline
from tests.unit.test_cypher_kept_plan import _state as _cypher_state
from tests.unit.test_glossary_class_grounding import _surface

BASE = "https://data.example.com"
_CLASS = table_class_iri(BASE, "sales", "orders")
_AMOUNT = f"SELECT ?n WHERE {{ ?o <{column_iri(BASE, 'sales', 'orders', 'amount')}> ?n }}"
_OPEN = "SELECT ?p ?v WHERE { ?o ?p ?v }"


@pytest.fixture(autouse=True)
def _deployment(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    empty_graph_sessions(monkeypatch)


class _Served:
    """The SPARQL surface over one org's control plane, counting what each request works out."""

    def __init__(self, monkeypatch, db, ids) -> None:
        self.db, self.ids = db, ids
        self.state = self.org()
        self.pipe = _Pipeline(monkeypatch, self.state)
        self.pipe.terminal.return_value = QueryResult(rows=[], column_names=["n"])
        monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
        self.validate = self._counted(
            monkeypatch, "provisa.compiler.sql_validator", "validate_sql", MagicMock
        )
        self.validate.side_effect = None
        self.validate.return_value = []
        self.vocabulary = self._counted(
            monkeypatch, "provisa.sparql_query.vocabulary", "build_vocabulary", MagicMock
        )
        self.compile = self._counted(
            monkeypatch, "provisa.sparql_query.compiler", "compile_sparql", MagicMock
        )
        self.grounding = self._counted(
            monkeypatch, "provisa.core.repositories.glossary", "vocabulary_refs", AsyncMock
        )

    @staticmethod
    def _counted(monkeypatch, module: str, name: str, mock):
        import importlib

        counted = mock(side_effect=getattr(importlib.import_module(module), name))
        monkeypatch.setattr(f"{module}.{name}", counted)
        return counted

    def org(self) -> RoleState:
        state = _cypher_state()
        state.contexts = {r: _ctx(self.ids["customers"]) for r in ("analyst", "admin")}
        state.model_db = self.db
        return state

    def rebuild(self) -> None:
        """What a schema rebuild does: swap the governance objects, then bump the generation."""
        self.state.contexts = {r: _ctx(self.ids["customers"]) for r in ("analyst", "admin")}
        self.state.schema_build_cache = {"tables": [], "relationships": [], "column_types": {}}
        self.state.schema_version += 1

    async def ask(self, query: str = _AMOUNT, role: str = "analyst", state=None):
        from provisa.api.rest.sparql_router import select_table

        state = self.state if state is None else state
        return await select_table(query, {}, ("u-1", []), state.surfaces[role], role, state)

    async def vocab(self, role: str = "analyst"):
        from provisa.api.rest.sparql_router import _build_label_map, vocabulary_for

        ctx = self.state.contexts[role]
        return await vocabulary_for(self.state, role, ctx, _build_label_map(ctx, role, self.state))

    @property
    def counts(self) -> dict[str, int]:
        return {
            "vocabulary": self.vocabulary.call_count,
            "grounding": self.grounding.call_count,
            "compile": self.compile.call_count,
            "lower": self.pipe.translate.call_count,
            "validate": self.validate.call_count,
        }


@asynccontextmanager
async def _serving(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            for ddl in ONTOLOGY_TABLE_VIEWS.values():
                await conn.execute(ddl)
        yield _Served(monkeypatch, db, ids)


def _each(count: int) -> dict[str, int]:
    return dict.fromkeys(("vocabulary", "grounding", "compile", "lower", "validate"), count)


async def _approved(served: _Served, name: str, table: str = "customers") -> int:
    """``name``'s term, defined and approved, grounding ``table``: live on the surface."""
    async with served.db.acquire() as conn:
        await glossary_repo.ground_table(conn, served.ids[name], served.ids[table])
        await glossary_repo.set_definition(conn, served.ids[name], "Someone we deal with.")
        await glossary_repo.approve_term(conn, served.ids[name], by=None)
    return served.ids[name]


# -- one build for every repeat -------------------------------------------------------------------


async def test_a_repeated_query_is_worked_out_once(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        for _ in range(4):
            assert await served.ask() == (["n"], [])
        assert served.counts == _each(1)
        assert len(served.pipe.statements) == 4, "each request is governed and run on its own"


async def test_the_pipeline_is_handed_the_one_kept_tree_and_its_one_rendering(
    control_plane, monkeypatch
):
    async with _serving(control_plane, monkeypatch) as served:
        for _ in range(3):
            await served.ask()
        handed = served.pipe.statements
        assert all(isinstance(s, EntryStatement) for s in handed)
        assert all(s.by_shape for s in handed), "REQ-1877: governed by its shape"
        assert len({id(s.tree) for s in handed}) == 1, "the kept tree was copied"
        assert len({id(s.text) for s in handed}) == 1, "the kept tree was rendered again"
        assert handed[0].text == handed[0].tree.sql(dialect="postgres")


async def test_another_query_reads_the_kept_vocabulary(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        await served.ask()
        await served.ask(f"{_AMOUNT} LIMIT 3")
        assert served.counts == {**_each(2), "vocabulary": 1, "grounding": 1}
        assert served.pipe.governed[0] != served.pipe.governed[1]


async def test_an_explain_and_a_run_share_the_statement(control_plane, monkeypatch):
    from provisa.api.rest.sparql_router import compiled_query, semantic_statement

    async with _serving(control_plane, monkeypatch) as served:
        await served.ask()
        surface = served.state.surfaces["analyst"]
        compiled, read = await compiled_query(_AMOUNT, surface, "analyst", served.state)
        explained = await semantic_statement(
            _AMOUNT, compiled, read, surface, "analyst", served.state
        )
        assert explained[0] is served.pipe.statements[0]  # type: ignore[index]
        assert served.counts == _each(1)


# -- what it was built from changed ---------------------------------------------------------------


async def test_a_model_rebuild_works_it_out_once_again(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        await served.ask()
        served.rebuild()
        await served.ask()
        await served.ask()
        assert served.counts == _each(2)


async def test_an_approved_term_is_in_the_next_requests_vocabulary(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        assert term_iri(BASE, "party") not in (await served.vocab()).classes
        await _approved(served, "party")
        classes = (await served.vocab()).classes
        assert classes[term_iri(BASE, "party")] == classes[_CLASS]
        assert served.counts["vocabulary"] == 2


async def test_a_retired_term_is_gone_from_the_next_request(control_plane, monkeypatch):
    """The security property of the kept vocabulary: what the role may no longer see answers
    nothing, though the query naming it was answered, and kept, a moment before."""
    asked = f"SELECT ?n WHERE {{ ?o a <{term_iri(BASE, 'party')}> . {_AMOUNT.split('{', 1)[1]}"
    async with _serving(control_plane, monkeypatch) as served:
        party = await _approved(served, "party")
        await served.ask(asked)
        await served.ask(asked)
        assert len(served.pipe.statements) == 2
        async with served.db.acquire() as conn:
            client = await glossary_repo.create_abstract_term(conn, "client", domains={"sales"})
            await glossary_repo.retire_term(
                conn, party, reason="renamed", successor=client, by=None
            )
        await served.ask(asked)
        assert len(served.pipe.statements) == 2, "a retired term's class reached the pipeline"
        assert term_iri(BASE, "party") not in (await served.vocab()).classes


async def test_a_glossary_change_that_is_undone_is_no_earlier_version(control_plane, monkeypatch):
    from provisa.core.repositories.glossary_version import glossary_version

    async with _serving(control_plane, monkeypatch) as served:
        seen = set()
        async with served.db.acquire() as conn:
            for definition in ("one", "two", "one", "two"):
                await glossary_repo.set_definition(conn, served.ids["party"], definition)
                version = await glossary_version(conn)
                assert await glossary_version(conn) == version
                seen.add(version)
        assert len(seen) == 4


async def test_the_version_covers_every_table_the_groundings_are_read_from(
    control_plane, monkeypatch
):
    """Each base table the two glossary reads touch, through the ontology's views too, either
    advances the model stamp or is in the version. One added later to neither fails here."""
    from provisa.core.config_stamp import MODEL, TENANT_TABLES
    from provisa.core.repositories.glossary_version import GLOSSARY_TABLES

    read: set[str] = set()
    async with _serving(control_plane, monkeypatch) as served:
        async with served.db.acquire() as conn:
            run = conn.execute_core

            async def recorded(statement):
                read.update(re.findall(r"[a-z_]+", str(statement).lower()))
                return await run(statement)

            monkeypatch.setattr(conn, "execute_core", recorded, raising=False)
            await glossary_repo.vocabulary_refs(conn)
            await glossary_repo.object_key_targets(conn)
            relations = {
                r["name"]: r["kind"]
                for r in await conn.fetch(
                    "SELECT c.relname AS name, c.relkind::text AS kind FROM pg_class c "
                    "WHERE c.relnamespace = current_schema()::regnamespace"
                )
            }
            # A view's own reads, to the base tables under every view it names.
            uses: dict[str, set[str]] = {}
            for r in await conn.fetch(
                "SELECT DISTINCT v.relname AS view, t.relname AS used FROM pg_depend d "
                "JOIN pg_rewrite w ON w.oid = d.objid JOIN pg_class v ON v.oid = w.ev_class "
                "JOIN pg_class t ON t.oid = d.refobjid "
                "WHERE d.classid = 'pg_rewrite'::regclass AND d.refclassid = 'pg_class'::regclass "
                "AND v.relnamespace = current_schema()::regnamespace AND v.oid <> t.oid"
            ):
                uses.setdefault(r["view"], set()).add(r["used"])
    pending, tables = [n for n in read if n in relations], set()
    while pending:
        name = pending.pop()
        if relations[name] == "v":
            pending.extend(uses[name])
        elif name not in tables:
            tables.add(name)
    assert {"glossary_terms", "registered_tables", "glossary_term_edges"} <= tables
    stamped = {t for t, kind in TENANT_TABLES.items() if kind == MODEL}
    assert tables - stamped - set(GLOSSARY_TABLES) == set()


# -- what a request is kept under -----------------------------------------------------------------


async def test_roles_never_share_a_vocabulary_or_a_query(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        await served.ask(role="analyst")
        await served.ask(role="admin")
        assert served.counts == _each(2)
        assert await served.vocab("analyst") is not await served.vocab("admin")


async def test_orgs_never_share_a_vocabulary_or_a_query(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        await served.ask()
        await served.ask(state=served.org())
        assert served.counts == _each(2)


async def test_another_public_address_is_another_vocabulary(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        first = await served.vocab()
        monkeypatch.setenv("PROVISA_PUBLIC_URL", "https://other.example.com")
        assert (await served.vocab()).base == "https://other.example.com"
        assert first.base == BASE


async def test_the_domain_filters_selection_has_its_own_query(control_plane, monkeypatch):
    """REQ-2376: what a wildcard reaches is decided as the query is compiled."""
    async with _serving(control_plane, monkeypatch) as served:
        await served.ask(_OPEN)
        assert len(served.pipe.statements) == 1
        with wildcards_within(frozenset({"elsewhere"})):
            await served.ask(_OPEN)
        assert served.compile.call_count == 2
        assert len(served.pipe.statements) == 1, "a domain not selected was read"


@pytest.mark.parametrize("setting", ["graph.union_limit", "graph.depth_limit"])
async def test_a_changed_graph_limit_compiles_the_query_again(control_plane, monkeypatch, setting):
    from provisa.core import settings_registry

    real = settings_registry.value
    async with _serving(control_plane, monkeypatch) as served:
        await served.ask()
        monkeypatch.setattr(
            settings_registry, "value", lambda k, *a, **kw: 7 if k == setting else real(k, *a, **kw)
        )
        await served.ask()
        assert served.counts == {**_each(2), "vocabulary": 1, "grounding": 1}


async def test_nothing_is_kept_while_the_schema_is_rebuilding(control_plane, monkeypatch):
    async with _serving(control_plane, monkeypatch) as served:
        monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: True)
        await served.ask()
        await served.ask()
        assert served.counts == _each(2)


# -- what is never kept ---------------------------------------------------------------------------


async def test_a_refused_query_is_validated_on_every_request(control_plane, monkeypatch):
    from provisa.compiler.sql_validator import ValidationViolation

    async with _serving(control_plane, monkeypatch) as served:
        served.validate.return_value = [ValidationViolation("V003", "Column amount is not visible")]
        for _ in range(2):
            refused = await served.ask()
            assert isinstance(refused, Response) and refused.status_code == 403
        assert served.counts["validate"] == 2
        assert served.pipe.statements == []
        served.validate.return_value = []
        assert await served.ask() == (["n"], [])


async def test_a_query_calling_a_command_is_bound_on_every_request(control_plane, monkeypatch):
    """REQ-2402: each run admits the command for the caller and runs it."""
    from provisa.sparql_query.service import COMMAND_NAMESPACE, CommandCall

    async with _serving(control_plane, monkeypatch) as served:
        bound: list[str] = []

        def commands_of(_state, role_id):
            def call(name, _given):
                bound.append(role_id)
                return CommandCall(name, [], [("n", "http://www.w3.org/2001/XMLSchema#integer")])

            return call

        ran = AsyncMock(side_effect=lambda tree, _role, _state: tree)
        monkeypatch.setattr("provisa.api.data.sparql_commands.commands_of", commands_of)
        monkeypatch.setattr("provisa.api.data.cypher_commands.put_service_rows", ran)
        query = f"SELECT ?n WHERE {{ SERVICE <{COMMAND_NAMESPACE}sales.top> {{ }} }}"
        for _ in range(2):
            answered = await served.ask(query)
            assert not isinstance(answered, Response), bytes(answered.body)
        assert bound == ["analyst", "analyst"]
        assert ran.await_count == 2


async def test_a_query_over_a_sessions_own_objects_is_not_kept(control_plane, monkeypatch):
    """REQ-2176: what such a query is compiled over is the principal's, and changes as it writes."""
    from provisa.api.rest import sparql_router
    from provisa.sparql_query.session_graph import SessionRead

    async with _serving(control_plane, monkeypatch) as served:
        real = sparql_router.read_of

        async def overlaid(*given):
            read = await real(*given)
            return SessionRead(read.vocab, read.graph, object(), None)

        monkeypatch.setattr(sparql_router, "read_of", overlaid)
        surface = served.state.surfaces["analyst"]
        for _ in range(2):
            await sparql_router.compiled_query(_AMOUNT, surface, "analyst", served.state)
        assert served.counts["compile"] == 2


# -- the join of a relationship -------------------------------------------------------------------


def test_a_relationships_join_is_written_once(monkeypatch):
    """HAS_TABLE's source names every table: 144 to 160 writings of it a request, before."""
    import sqlglot
    import sqlglot.expressions as exp

    from provisa.gql.label_map import RelationshipMapping

    source = sqlglot.parse_one("CASE WHEN a = 1 THEN 'x' END", read="postgres")
    edge = RelationshipMapping(
        rel_type="HAS_TABLE",
        source_label="Orders",
        target_label="Tables",
        join_source_column="",
        join_target_column="id",
        field_name="table",
        source_expr=source,
    )
    written = MagicMock(side_effect=exp.Expression.__str__)
    monkeypatch.setattr(type(source), "__str__", lambda self: written(self))
    assert len({edge.join for _ in range(5)}) == 1
    assert written.call_count == 1


def test_a_changed_copy_of_a_relationship_has_its_own_join():
    import dataclasses

    from provisa.gql.label_map import RelationshipMapping

    edge = RelationshipMapping("KNOWS", "Person", "Person", "friend_id", "id", "friend")
    before = edge.join
    assert dataclasses.replace(edge, target_label="Company").join != before
    assert edge == dataclasses.replace(edge)


async def test_a_role_removed_while_its_query_is_compiled_is_refused(control_plane, monkeypatch):
    """The label map, the vocabulary and the query's plan each read the role after the surface's
    own check, and the check of its access reads it again."""
    async with _serving(control_plane, monkeypatch) as served:
        _govern_for_real(monkeypatch, served.state)
        came_to = await outcomes(monkeypatch, served.state, "analyst", served.ask, _AMOUNT)
    refused = came_to.count("refused")
    assert refused > 3 and came_to == [
        *["refused"] * refused,
        *["answered"] * (len(came_to) - refused),
    ]


@pytest.mark.parametrize(
    "at",
    [
        "provisa.api.rest.sparql_router._build_label_map",
        "provisa.api.rest.cypher_router.recorded_refusal",
        "provisa.compiler.sql_validator.validate_sql",
    ],
)
async def test_a_role_removed_between_two_readings_of_its_query_is_refused(
    control_plane, monkeypatch, at
):
    """Ahead of the label map, of the access check and of the record of what it refused."""
    async with _serving(control_plane, monkeypatch) as served:
        _govern_for_real(monkeypatch, served.state)
        served.validate.return_value = [ValidationViolation("V001", "no")]
        denied = await denials_when_removed_at(monkeypatch, served.state, "analyst", served.ask, at)
    assert denied == [("analyst", _AMOUNT)]
