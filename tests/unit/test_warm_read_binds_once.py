# Copyright (c) 2026 SimpleIsHard LLC
# Canary: fef70f1f-f37d-4e57-9535-c211712be838
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2396, REQ-1914: a read with a kept plan takes the model it is governed on once.

Governing a request on one model (``governed_model.governed_on``) cost every kept-plan read 15 to
25 us before the engine: the raw-SQL stage bound the model three times (taking its view, governing,
routing) and the compiled stage twice. A request now binds its model once and takes one view of
it; each later stage of the same request, on the same model, checks the role is still in force
without binding it again. A graph read takes two views more, ahead of the pipeline's: the one its
label map is read under and the one its kept translation is looked up under. Counted, not timed."""

# Requirements: REQ-2396, REQ-1914, REQ-1877

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from tests.unit.graph_session_double import empty_graph_sessions
from tests.unit.test_rebuild_overtaken import _build, state  # noqa: F401

SQL = "SELECT id, ssn FROM sales.orders"


class _Counted:
    """Each binding of a governed model, and each view of one, a request takes, and each statement
    it governs anew (none, for a read with a kept plan)."""

    def __init__(self, monkeypatch) -> None:
        from provisa.api.org_runtime import OrgRuntime
        from provisa.pgwire import _pipeline
        from provisa.pgwire.governed_plan import ModelView

        self.bindings = 0
        self.views = 0
        self.governed: list[str] = []
        reading, view_init = OrgRuntime.reading, ModelView.__init__
        for name in ("_govern_anew", "_govern_compiled"):
            monkeypatch.setattr(_pipeline, name, self._governing(name, getattr(_pipeline, name)))

        def _reading(runtime, model):  # type: ignore[no-untyped-def]
            self.bindings += 1
            return reading(runtime, model)

        def _view(view, *a, **k):  # type: ignore[no-untyped-def]
            self.views += 1
            view_init(view, *a, **k)

        monkeypatch.setattr(OrgRuntime, "reading", _reading)
        monkeypatch.setattr(ModelView, "__init__", _view)

    def _governing(self, name, real):  # type: ignore[no-untyped-def]
        async def governing(*a, **k):  # type: ignore[no-untyped-def]
            self.governed.append(name)
            return await real(*a, **k)

        return governing

    def reset(self) -> None:
        self.bindings = self.views = 0
        self.governed.clear()


@pytest.fixture
def counted(state, monkeypatch) -> Iterator[_Counted]:  # noqa: F811
    yield _Counted(monkeypatch)


async def _raw() -> object:
    from provisa.pgwire._pipeline import _govern_and_route

    return await _govern_and_route(SQL, "masked")


async def _compiled(state) -> object:  # noqa: F811
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire._pipeline import _govern_and_route_compiled
    from tests.sql_text import entry_statement

    return await _govern_and_route_compiled(
        entry_statement(SQL),
        "masked",
        state=state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )


async def test_a_kept_raw_read_binds_its_model_once(state, counted) -> None:  # noqa: F811
    await _build(state, changed=True)
    first = await _raw()
    counted.reset()
    again = await _raw()
    assert again.sql == first.sql
    assert (counted.bindings, counted.views, counted.governed) == (1, 1, [])


async def test_a_kept_compiled_read_binds_its_model_once(state, counted) -> None:  # noqa: F811
    await _build(state, changed=True)
    first = await _compiled(state)
    counted.reset()
    again = await _compiled(state)
    assert again.sql == first.sql
    assert (counted.bindings, counted.views, counted.governed) == (1, 1, [])


BASE = "https://data.example.com"


@pytest.fixture
async def graph(state, monkeypatch) -> None:  # noqa: F811
    """What a graph read needs beside the model: a graph session, the ontology's views, the
    response cache a read is looked up in, and an engine's answer."""
    from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
    from provisa.api.rest import cypher_router
    from provisa.cache.store import NoopCacheStore
    from provisa.executor.result import QueryResult

    async def _run(_plan, _state, *, sql_shown) -> QueryResult:
        return QueryResult(rows=[], column_names=["n"])

    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)
    empty_graph_sessions(monkeypatch)
    monkeypatch.setattr(cypher_router, "_run_plan", _run)
    state.response_cache_store = NoopCacheStore()
    async with state.model_db.acquire() as conn:
        for ddl in ONTOLOGY_TABLE_VIEWS.values():
            await conn.execute(ddl)
    await _build(state, changed=True)


async def _cypher(number: int) -> None:
    from provisa.api.rest.cypher_router import CypherRequest, PlannedRead, planned_read

    asked = SimpleNamespace(state=SimpleNamespace(role="masked"), headers={})
    text = f"MATCH (o:Orders) WHERE o.id = {number} RETURN o.id AS id"
    planned = await planned_read(CypherRequest(query=text, variables={}), asked)  # type: ignore[arg-type]
    assert isinstance(planned, PlannedRead), planned.body


async def _sparql(state, number: int) -> None:  # noqa: F811
    from provisa.api.rest.sparql_router import select_table
    from provisa.api.role_surface import role_surface
    from provisa.sparql_query.vocabulary import column_iri

    text = f"SELECT ?n WHERE {{ ?o <{column_iri(BASE, 'sales', 'orders', 'id')}> ?n "
    text += f"FILTER(?n = {number}) }}"
    surface = role_surface(state, "masked")
    answer = await select_table(text, {}, ("u", []), surface, "masked", state)
    assert answer == (["n"], [])


async def test_a_kept_cypher_read_binds_its_model_once(graph, counted) -> None:
    await _cypher(1)
    counted.reset()
    await _cypher(1)
    assert (counted.bindings, counted.views, counted.governed) == (1, 3, [])


async def test_a_kept_cypher_read_of_another_value_takes_no_view_more(graph, counted) -> None:
    """Its translation is looked up by its own text, then by its shape (REQ-1877), under the one
    view the request took for its translation."""
    for number in (1, 2):
        await _cypher(number)
    counted.reset()
    await _cypher(3)
    assert (counted.bindings, counted.views, counted.governed) == (1, 3, [])


async def test_a_kept_sparql_read_binds_its_model_once(graph, state, counted) -> None:  # noqa: F811
    for _ in range(2):
        await _sparql(state, 1)
    counted.reset()
    await _sparql(state, 1)
    assert (counted.bindings, counted.views, counted.governed) == (1, 3, [])


async def test_a_role_removed_between_stages_is_still_refused(state, monkeypatch) -> None:  # noqa: F811
    """Routing a request bound once still refuses a role the model in force has removed since the
    request was governed (REQ-1386)."""
    from provisa.pgwire import _pipeline

    await _build(state, changed=False)
    await _raw_as("gone")
    real = _pipeline._route_bounded

    async def _after_removal(*a, **k):  # type: ignore[no-untyped-def]
        await _build(state, changed=True)  # deletes the role "gone"
        return await real(*a, **k)

    monkeypatch.setattr(_pipeline, "_route_bounded", _after_removal)
    with pytest.raises(PermissionError, match="No schema for role 'gone'"):
        await _raw_as("gone")


async def _raw_as(role: str) -> object:
    from provisa.pgwire._pipeline import _govern_and_route

    return await _govern_and_route(SQL, role)


async def test_a_view_names_its_model_as_work_bound_to_it_does(state) -> None:  # noqa: F811
    """A view reads its model's parts by reference, unbound: what it is kept under is what work
    bound to that model names it by (``AppState.schema_boot_id``), after a rebuild too."""
    from provisa.pgwire.governed_plan import ModelView

    await _build(state, changed=False)
    before = ModelView(state, "masked", SQL)
    await _build(state, changed=True)
    after = ModelView(state, "masked", SQL)
    assert before.surface.model is not after.surface.model
    for view in (before, after):
        assert view.role is view.surface.model.roles["masked"]
        assert view.anchors[3:5] == (view.surface.model.masking_rules, view.surface.model.tables)
        with view.reading():
            assert view.generation[0] == state.schema_boot_id
            assert view.in_force() is (view is after)
    assert before.generation[0] != after.generation[0]
