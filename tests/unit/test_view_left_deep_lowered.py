# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7d4e19-6a2c-4f85-b3e1-9c5d28a7f604
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view's or materialized view's SQL is lowered as governance reads a client's (REQ-039): a
left-deep group, ``(a JOIN b ON ..) LEFT JOIN c ON ..``, is a JOIN after a JOIN, its JOINs kept,
and the schema build lowers it without stopping. A form no lowering writes out as it reads -- a
group on the right of a join or under an alias, a JOIN written on a joined item, a PIVOT -- is
refused by name when the view is saved, and nothing of the save is stored."""

# Requirements: REQ-039

from __future__ import annotations

import logging
from types import SimpleNamespace

import duckdb
import pytest
from sqlalchemy import select

from provisa.api.admin import schema_mutation
from provisa.compiler.sql_gen import CompilationContext
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import registered_tables
from provisa.api.admin.types import ColumnInput
from tests.unit.table_version import as_read
from tests.unit.test_table_save_atomic import (  # noqa: F401  (the fixtures)
    EVERYTHING,
    _info,
    _input,
    _register,
    _served,
    _stored,
    plane,
)

#: The review's view: zones joined to x, then trips. Main lowered it without ``JOIN s.x``.
_LEFT_DEEP = (
    "SELECT z.id FROM (s.zones z JOIN s.x x ON x.id = z.id) LEFT JOIN s.trips t ON t.id = z.id"
)


def _ids(physical: str) -> list[int]:
    """The ids the lowered view ``physical`` reads on DuckDB over zones 1-3, x 1-2, trips 1."""
    db = duckdb.connect()
    db.execute(
        "CREATE SCHEMA s;"
        "CREATE TABLE s.zones (id INTEGER);"
        "CREATE TABLE s.x (id INTEGER);"
        "CREATE TABLE s.trips (id INTEGER);"
        "INSERT INTO s.zones VALUES (1), (2), (3);"
        "INSERT INTO s.x VALUES (1), (2);"
        "INSERT INTO s.trips VALUES (1);"
    )
    return sorted(row[0] for row in db.execute(physical).fetchall())


def test_a_left_deep_view_lowers_with_its_join_kept():
    """Zone 3 is in no x: the view reads zones 1 and 2. With ``JOIN s.x`` dropped (main) it
    read 1, 2 and 3."""
    from provisa.api.app_rebuild import compile_view_sql_to_physical

    assert _ids(compile_view_sql_to_physical(_LEFT_DEEP, CompilationContext())) == [1, 2]


def test_a_left_deep_materialized_view_lowers_with_its_join_kept():
    from provisa.api.app_rebuild import compile_registry_mvs_to_physical
    from provisa.mv.models import MVDefinition
    from provisa.mv.registry import MVRegistry

    registry = MVRegistry()
    registry.register(
        MVDefinition(
            id="v",
            source_tables=[],
            target_catalog="mat_store",
            target_schema="views",
            sql=_LEFT_DEEP,
        )
    )
    compile_registry_mvs_to_physical(registry, CompilationContext(), ())
    mv = registry.get("v")
    assert mv is not None and mv.sql is not None
    assert _ids(mv.sql) == [1, 2]


def test_the_schema_build_lowers_a_saved_left_deep_view(monkeypatch):
    from provisa.api import app_rebuild

    monkeypatch.setattr(app_rebuild, "_restate_definitions", lambda _state: None)
    state = SimpleNamespace(
        contexts={"r": CompilationContext()},
        view_context=CompilationContext(),
        view_sql_map={"s.v": _LEFT_DEEP},
        bitemporal_view_reads={},
        stored_view_reads=set(),
        refused_views={},
    )
    app_rebuild.lower_view_sql(state)
    assert _ids(state.view_sql_map["s.v"]) == [1, 2]


#: Each form no lowering writes out as it reads, and the words its refusal names it by.
_REFUSED = {
    "a group on the right of a join": (
        "SELECT a.id FROM s.zones a JOIN (s.x b JOIN s.trips c ON b.id = c.id) ON a.id = b.id",
        "is a parenthesised FROM item",
    ),
    "a group under an alias": (
        "SELECT g.id FROM (s.zones a JOIN s.x b ON a.id = b.id) g",
        "is a parenthesised FROM item",
    ),
    "a join on a joined item": (
        "SELECT a.id FROM s.zones a JOIN s.x b JOIN s.trips c ON b.id = c.id ON a.id = b.id",
        "holds the join 'JOIN s.trips AS c ON b.id = c.id' written on it",
    ),
    "a join on a joined LATERAL": (
        "SELECT a.id FROM s.zones a JOIN LATERAL (SELECT 1 AS k) l"
        " JOIN s.trips c ON c.id = l.k ON TRUE",
        "holds the join 'JOIN s.trips AS c ON c.id = l.k' written on it",
    ),
    "a PIVOT": (
        "SELECT * FROM s.zones PIVOT (SUM(id) FOR name IN ('a', 'b'))",
        "carries a PIVOT or UNPIVOT",
    ),
    "one relation in parentheses under an alias": (
        "SELECT a.id FROM s.zones a JOIN (s.x) b ON b.id = a.id",
        "is a parenthesised FROM item",
    ),
}

#: One relation in parentheses on the right of a join, and the same view written without them.
_ONE_IN_PARENTHESES = {
    "(s.x)": (
        "SELECT a.id FROM s.zones a JOIN (s.x) ON x.id = a.id",
        "SELECT a.id FROM s.zones a JOIN s.x ON x.id = a.id",
    ),
    "((s.x))": (
        "SELECT a.id FROM s.zones a JOIN ((s.x)) ON x.id = a.id",
        "SELECT a.id FROM s.zones a JOIN s.x ON x.id = a.id",
    ),
    "(s.x AS b)": (
        "SELECT a.id FROM s.zones a JOIN (s.x AS b) ON b.id = a.id",
        "SELECT a.id FROM s.zones a JOIN s.x AS b ON b.id = a.id",
    ),
}


@pytest.mark.parametrize("form", list(_ONE_IN_PARENTHESES))
def test_one_relation_in_parentheses_lowers_as_written_without_them(form):
    """The parentheses round one relation and say nothing: the view is lowered as the same view
    written without them, and reads what it says."""
    from provisa.api.app_rebuild import compile_view_sql_to_physical
    from provisa.compiler.sql_rewrite import view_form_problem

    sql, without = _ONE_IN_PARENTHESES[form]
    assert view_form_problem(sql) is None
    lowered = compile_view_sql_to_physical(sql, CompilationContext())
    assert lowered == compile_view_sql_to_physical(without, CompilationContext())
    assert _ids(lowered) == [1, 2]


@pytest.mark.parametrize("form", list(_ONE_IN_PARENTHESES))
async def test_a_view_of_one_relation_in_parentheses_is_registered(plane, form):  # noqa: F811
    result = await _register(**_view(_ONE_IN_PARENTHESES[form][0]))
    assert result.success, result.message
    assert len(await _view_rows(plane)) == 1


def _view(sql: str) -> dict:
    return {
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": "views",
        "view_sql": sql,
        "columns": [ColumnInput(name="id", data_type="integer", visible_to=["support"])],
    }


async def _view_rows(db) -> list:
    async with db.acquire() as conn:
        return (await conn.execute_core(select(registered_tables.c.id))).fetchall()


@pytest.mark.parametrize("form", list(_REFUSED))
async def test_a_view_of_the_form_is_refused_at_its_registration_and_not_stored(plane, form):  # noqa: F811
    sql, said = _REFUSED[form]
    result = await _register(**_view(sql))
    assert result.success is False
    assert result.message.startswith("[V006] view 'orders': ") and said in result.message, (
        result.message
    )
    assert await _view_rows(plane) == []


@pytest.mark.parametrize("form", list(_REFUSED))
async def test_a_view_of_the_form_is_refused_at_its_update_and_not_stored(plane, form):  # noqa: F811
    assert (await _register(**EVERYTHING)).success
    before = await _stored(plane)
    sql, said = _REFUSED[form]
    changed = _input(**{**EVERYTHING, "view_sql": sql})
    result = await schema_mutation.Mutation().update_table(_info(), await as_read(plane, changed))
    assert result.success is False
    assert result.message.startswith("[V006] view 'orders': ") and said in result.message, (
        result.message
    )
    assert await _stored(plane) == before


async def test_a_left_deep_view_is_registered(plane):  # noqa: F811
    result = await _register(**_view(_LEFT_DEEP))
    assert result.success, result.message
    assert len(await _view_rows(plane)) == 1


# --- a view saved before its form was refused: the build goes on, its readers are refused -------


#: A column transform a view may apply (REQ-2131): such a view is read from its stored table.
_TRANSFORM = "redact_t"


@pytest.fixture
def rebuild(control_plane, monkeypatch):
    """The real registration step and lowering of a rebuild, over the real registry and the model
    store, for views saved as given: each by its name, its SQL and its saved settings. ``whole``:
    each build's definition is read through as well (``_restate_definitions``) and the build's
    last step is run (``_finalize_rebuild_state``), as at boot."""
    from sqlalchemy import insert

    import provisa.api.app as appmod
    from provisa.api import app_rebuild
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.core.schema_org import domains, sources, table_columns, tracked_functions
    from provisa.mv.registry import MVRegistry

    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="sales", description=""))
        c.execute(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        c.execute(insert(tracked_functions).values(name=_TRANSFORM, impl_kind=COLUMN_TRANSFORM))
    model = control_plane.org()
    state = appmod.state
    engine = SimpleNamespace(
        materialize_store_target=lambda org: ("store", "views"),
        engine=SimpleNamespace(catalog_qualified=True),
    )
    monkeypatch.setattr(state, "mv_registry", MVRegistry(), raising=False)
    monkeypatch.setattr(state, "view_sql_map", {}, raising=False)
    monkeypatch.setattr(state, "bitemporal_view_reads", {}, raising=False)
    monkeypatch.setattr(state, "stored_view_reads", set(), raising=False)
    monkeypatch.setattr(state, "refused_views", {}, raising=False)
    monkeypatch.setattr(state, "federation_engine", engine, raising=False)
    monkeypatch.setattr(state, "view_context", CompilationContext(), raising=False)
    monkeypatch.setattr(state, "contexts", {"r": CompilationContext()}, raising=False)
    monkeypatch.setattr(state, "runtime_sources", {}, raising=False)
    monkeypatch.setattr(state, "tracked_functions", {}, raising=False)
    monkeypatch.setattr(state, "config", None, raising=False)
    monkeypatch.setattr(state, "live_engine", None, raising=False)

    async def _rebuild(views: dict[str, dict], *, whole: bool = False):
        if not whole:
            # What each build's definition is read through is the views' own tests'.
            monkeypatch.setattr(app_rebuild, "_restate_definitions", lambda _state: None)
        async with model.acquire() as conn:
            for name, saved in views.items():
                columns = saved.pop("columns", ())
                table_id = (
                    await conn.execute_core(
                        insert(registered_tables)
                        .values(
                            source_id=DERIVED_SOURCE_ID,
                            domain_id="sales",
                            schema_name="views",
                            table_name=name,
                            **saved,
                        )
                        .returning(registered_tables.c.id)
                    )
                ).scalar_one()
                for column in columns:
                    await conn.execute_core(
                        insert(table_columns).values(
                            table_id=table_id, domain_id="sales", column_name=column
                        )
                    )
            await app_rebuild._register_user_views_in_state(conn, None, [], [])
        app_rebuild.lower_view_sql(state)
        if whole:
            await app_rebuild._finalize_rebuild_state(logging.getLogger(__name__))
        else:
            app_rebuild.compile_registry_mvs_to_physical(
                state.mv_registry, state.view_context, state.refused_views
            )
        return state

    return _rebuild


@pytest.fixture
def rebuilt(rebuild):
    async def _rebuilt(views: dict[str, tuple[str, bool]]):
        return await rebuild(
            {name: {"view_sql": sql, "materialize": built} for name, (sql, built) in views.items()}
        )

    return _rebuilt


_NESTED = _REFUSED["a join on a joined item"][0]


async def test_a_rebuild_with_a_saved_view_of_the_form_goes_on_and_refuses_its_readers(rebuilt):
    state = await rebuilt(
        {
            "nested": (_NESTED, False),
            "nested_built": (_NESTED, True),
            "left_deep": (_LEFT_DEEP, True),
        }
    )
    from provisa.compiler.definitions import ViewNotLowered
    from provisa.mv.view_read import require_view_lowered

    said = "holds the join 'JOIN s.trips AS c ON b.id = c.id' written on it"
    for view in ("views.nested", "views.nested_built"):
        assert view in state.view_sql_map  # still a view, by its name
        assert state.refused_views[view].startswith(f"[V006] view {view!r}: ")
        assert said in state.refused_views[view]
        with pytest.raises(ViewNotLowered, match=said):
            require_view_lowered(view, state)
    # Its build is never run, and says why.
    built = state.mv_registry.get("view-views.nested_built")
    assert built is not None and built.enabled is False
    assert built.last_error == state.refused_views["views.nested_built"]
    # The left-deep view is lowered, its JOINs kept, and served.
    require_view_lowered("views.left_deep", state)
    assert _ids(state.view_sql_map["views.left_deep"]) == [1, 2]
    left_deep = state.mv_registry.get("view-views.left_deep")
    assert left_deep is not None and left_deep.sql is not None and _ids(left_deep.sql) == [1, 2]


def test_a_read_through_a_refused_view_is_refused_naming_it(monkeypatch):
    """The stage every statement bound for the engine passes its views through refuses it."""
    import sqlglot

    from provisa.compiler.definitions import ViewNotLowered
    from provisa.core.models import DERIVED_SOURCE_ID as derived
    from provisa.mv.view_read import unnarrowed_view_bodies

    refusal = "[V006] view 'views.nested': the form"
    state = SimpleNamespace(
        source_catalogs={derived: derived},
        refused_views={"views.nested": refusal},
        bitemporal_view_reads={},
        stored_view_reads=set(),
    )
    tree = sqlglot.parse_one(f'SELECT * FROM "{derived}"."views"."nested"', read="postgres")
    with pytest.raises(ViewNotLowered, match="the form"):
        unnarrowed_view_bodies(tree, {"views.nested": _NESTED}, state)


# --- a whole rebuild with such a view: each read of a view's build passes it by -------------------

#: The nested form, applying a column transform: read from its stored table (REQ-2131).
_NESTED_TRANSFORMED = _NESTED.replace("SELECT a.id", f"SELECT {_TRANSFORM}(a.id) AS id")

_SAVED_AS = {
    "read from its stored table": {"view_sql": _NESTED_TRANSFORMED, "materialize": True},
    "bitemporal": {
        "view_sql": _NESTED,
        "materialize": True,
        "business_key": ["id"],
        "valid_time": "id",
        "recorded_time": "id",
        "columns": ["id"],
    },
    "withdrawn and built": {"view_sql": _NESTED, "materialize": True, "withdrawn": True},
    "withdrawn": {"view_sql": _NESTED, "materialize": False, "withdrawn": True},
    "plain": {"view_sql": _NESTED, "materialize": False},
    "plain and built": {"view_sql": _NESTED, "materialize": True},
}

#: Where each kind is read from: its stored table, its log, or neither.
_READ_FROM = {
    "read from its stored table": "stored_view_reads",
    "bitemporal": "bitemporal_view_reads",
}


@pytest.mark.parametrize("saved_as", list(_SAVED_AS))
async def test_a_whole_rebuild_with_a_saved_view_of_the_form_goes_on(rebuild, saved_as):
    """Its build and its read are never lowered, the boot's rebuild and every later one included:
    the rebuild completes, the view's build is disabled with its refusal, and a reader of it is
    refused naming the form."""
    from provisa.compiler.definitions import ViewNotLowered
    from provisa.mv.view_read import require_view_lowered

    state = await rebuild(
        {
            "nested": dict(_SAVED_AS[saved_as]),
            "left_deep": {"view_sql": _LEFT_DEEP},
            # A view read from its stored table: the sources of every view are read.
            "transformed": {
                "view_sql": f"SELECT {_TRANSFORM}(id) AS id FROM s.zones",
                "materialize": True,
            },
        },
        whole=True,
    )
    assert "views.transformed" in state.stored_view_reads
    if saved_as in _READ_FROM:
        assert "views.nested" in getattr(state, _READ_FROM[saved_as])
    said = "holds the join 'JOIN s.trips AS c ON b.id = c.id' written on it"
    refusal = state.refused_views["views.nested"]
    assert refusal.startswith("[V006] view 'views.nested': ") and said in refusal
    with pytest.raises(ViewNotLowered, match=said):
        require_view_lowered("views.nested", state)
    built = state.mv_registry.get("view-views.nested")
    if _SAVED_AS[saved_as]["materialize"]:
        assert built is not None and built.enabled is False
        assert built.last_error == refusal
    else:
        assert built is None
    # The rest of the model is lowered and served.
    require_view_lowered("views.left_deep", state)
    assert _ids(state.view_sql_map["views.left_deep"]) == [1, 2]
