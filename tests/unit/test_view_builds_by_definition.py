# Copyright (c) 2026 Kenneth Stott
# Canary: 9b1edde9-b838-49e4-bee2-a45677274707
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view's build answers that view alone, and only as the view is defined now: through the real
model build, registry and refresh, over rows in DuckDB.

Two views of one name have a build and a stored table each. Rows built from a definition the view
no longer has -- its own, or that of a view it reads at any depth -- are stale, and stay so until a
refresh that started with the definition of now has built them again."""

# Requirements: REQ-135, REQ-881, REQ-1921, REQ-2131

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import duckdb
import pytest

from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.refresh import refresh_mv
from tests.helpers import build_through_a_stand_in_pipeline, hold_registered_tables
from tests.unit.test_bitemporal_refresh_e2e import DuckEngine
from tests.unit.test_withdrawn_view_build import model, rebuilt  # noqa: F401 -- fixtures

pytestmark = pytest.mark.unit

ALL = "SELECT id, region FROM base"
WEST = "SELECT id, region FROM base WHERE region = 'west'"
TRANSFORM = "SELECT id, clean_address(region) FROM base"
EVERY_ROW, WEST_ROW = [(1, "east"), (2, "west")], [(2, "west")]


class _Org:
    """An org's model, its views' builds and their stored rows."""

    def __init__(self, store: Any, state: Any, con: duckdb.DuckDBPyConnection) -> None:
        self.model, self.state, self.con, self.engine = store, state, con, DuckEngine(con)

    async def save(self, view: str, sql: str, **more: Any) -> None:
        from sqlalchemy import insert, update

        from provisa.core.schema_org import registered_tables as t

        schema, name = view.split(".")
        values = {"view_sql": sql, "withdrawn": False, "materialize": True, **more}
        async with self.model.acquire() as conn:
            held = await conn.execute_core(
                update(t)
                .where(t.c.schema_name == schema, t.c.table_name == name)
                .values(**values)
                .returning(t.c.id)
            )
            if not held.fetchall():
                await conn.execute_core(
                    insert(t).values(
                        source_id="__derived__",
                        domain_id="sales",
                        schema_name=schema,
                        table_name=name,
                        **values,
                    )
                )
                # What a view's inputs are resolved against: the model's tables, its views' among them.
                row = {"source_id": "__derived__", "schema_name": schema, "table_name": name}
                self.state.tables.append({"id": len(self.state.tables) + 1, **row, "view_sql": sql})

    async def delete(self, view: str) -> None:
        from sqlalchemy import delete

        from provisa.core.schema_org import registered_tables as t

        schema, name = view.split(".")
        async with self.model.acquire() as conn:
            await conn.execute_core(
                delete(t).where(t.c.schema_name == schema, t.c.table_name == name)
            )

    async def register(self) -> None:
        """The model build's first step: the views registered, the new model not yet in force."""
        from provisa.api import app_rebuild

        async with self.model.acquire() as conn:
            await app_rebuild._register_user_views_in_state(conn, None, [], [])

    async def build(self) -> None:
        """A model build: the views registered, then their SQL lowered."""
        from provisa.api import app_rebuild

        await self.register()
        app_rebuild.lower_view_sql(self.state)

    def mv(self, view: str) -> MVDefinition:
        (mv,) = [m for m in self.state.mv_registry.all() if m.view == view]
        return mv

    async def refresh(self, view: str) -> MVDefinition:
        mv = self.mv(view)
        await refresh_mv(self.engine, mv, self.state.mv_registry)
        assert mv.last_error is None
        return mv

    def rows(self, view: str) -> list[tuple]:
        """The rows stored for ``view``."""
        mv = self.mv(view)
        return self.con.execute(
            f'SELECT * FROM "store"."{mv.target_schema}"."{mv.target_table}" ORDER BY 1'
        ).fetchall()


async def _rules_copied(conn) -> set[int]:
    """The views judged by their own rules, where each was given its sources' as it was saved: a
    view here is saved with no columns, and ``base`` is no registered table (REQ-1922;
    test_view_rules_through_sql has the copying)."""
    from provisa.mv.source_rules import stored_rules

    return (await stored_rules(conn)).ruled_alone


@pytest.fixture
async def org(model, rebuilt, monkeypatch):  # noqa: F811 -- the fixtures imported above
    from sqlalchemy import insert

    from provisa.api import app_rebuild
    from provisa.api.app import state
    from provisa.compiler.sql_types import CompilationContext
    from provisa.core.schema_org import tracked_functions
    from tests.sql_text import expand_view_refs

    def physical(mv: MVDefinition) -> str:
        """What the engine runs for a build: each view it reads put in, the transform called."""
        sql = expand_view_refs(mv.sql, {**state.view_sql_map, mv.view: mv.sql})
        return sql.replace("clean_address(region)", "upper(region) AS street").replace(
            "CLEAN_ADDRESS(region)", "upper(region) AS street"
        )

    build_through_a_stand_in_pipeline(monkeypatch, physical)
    hold_registered_tables(monkeypatch, "base")
    context = CompilationContext()
    monkeypatch.setattr(state, "view_context", context)
    monkeypatch.setattr(app_rebuild, "judged_by_their_own", _rules_copied)
    monkeypatch.setattr(state, "contexts", {"analyst": context})
    async with model.acquire() as conn:
        await conn.execute_core(
            insert(tracked_functions).values(
                name="clean_address",
                source_id="addresses",
                function_name="clean_address",
                kind="query",
                impl_kind="code_columns",
                arguments=[{"name": "raw_address", "type": "text"}],
                output_columns=[{"name": "street", "type": "text"}],
            )
        )
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS store")
    con.execute(
        "CREATE TABLE base AS SELECT * FROM (VALUES (1, 'east'), (2, 'west')) t(id, region)"
    )
    yield _Org(model, state, con)
    con.close()


# --- two views of one name ------------------------------------------------------------------------


@pytest.mark.parametrize("other", [WEST, f"{TRANSFORM} WHERE id = 2"], ids=["plain", "transform"])
async def test_two_views_of_one_name_have_a_build_and_rows_each(org, other) -> None:
    await org.save("sales.customer", TRANSFORM)
    await org.save("hr.customer", other)
    await org.build()
    for view in ("sales.customer", "hr.customer"):
        assert (await org.refresh(view)).status == MVStatus.FRESH
    assert org.rows("sales.customer") == [(1, "EAST"), (2, "WEST")]
    assert org.rows("hr.customer") == ([(2, "west")] if other == WEST else [(2, "WEST")])
    # The same model built again: neither takes the other's build.
    await org.build()
    for view in ("sales.customer", "hr.customer"):
        assert org.mv(view).status == MVStatus.FRESH


async def test_each_of_two_views_of_one_name_keeps_its_own_definition(org) -> None:
    from provisa.mv.view_read import _definitions

    await org.save("sales.customer", TRANSFORM)
    await org.save("hr.customer", f"{TRANSFORM} WHERE id = 2")
    await org.build()
    definitions = _definitions(org.state.view_sql_map, org.state)
    assert definitions["sales.customer"] == TRANSFORM
    assert definitions["hr.customer"] == f"{TRANSFORM} WHERE id = 2"


# --- the definition, down through every nested view -----------------------------------------------


async def test_a_view_below_redefined_makes_every_build_above_it_stale(org) -> None:
    await org.save("views.low", ALL)
    await org.save("views.mid", "SELECT id, region FROM views.low", materialize=False)
    await org.save("views.top", "SELECT id, region FROM views.mid")
    await org.save("views.apart", ALL)
    await org.build()
    for view in ("views.low", "views.top", "views.apart"):
        await org.refresh(view)
    assert org.rows("views.top") == EVERY_ROW

    await org.save("views.low", WEST)
    await org.build()

    assert org.mv("views.low").status == MVStatus.STALE
    assert org.mv("views.top").status == MVStatus.STALE
    assert org.mv("views.apart").status == MVStatus.FRESH  # reads no view redefined
    # REQ-1922: a materialized view is read from its stored rows alone, by a build too.
    assert (await org.refresh("views.top")).status == MVStatus.STALE
    assert (await org.refresh("views.low")).status == MVStatus.FRESH
    assert (await org.refresh("views.top")).status == MVStatus.FRESH
    assert org.rows("views.top") == WEST_ROW


async def test_a_model_built_again_as_it_was_leaves_its_builds_fresh(org) -> None:
    await org.save("views.low", ALL)
    await org.save("views.top", "SELECT id, region FROM views.low")
    await org.build()
    for view in ("views.low", "views.top"):
        await org.refresh(view)
    await org.build()
    assert {m.status for m in org.state.mv_registry.all()} == {MVStatus.FRESH}


async def test_a_view_built_over_stored_rows_of_an_old_definition_is_stale(org) -> None:
    """A view applying a transform is read from its stored rows alone, so a view over it built
    before those are built again holds rows of the definition it had."""
    await org.save("views.low", TRANSFORM)
    await org.save("views.top", "SELECT id, street FROM views.low")
    await org.build()
    for view in ("views.low", "views.top"):
        assert (await org.refresh(view)).status == MVStatus.FRESH
    await org.save("views.low", f"{TRANSFORM} WHERE id = 2")
    await org.build()

    assert (await org.refresh("views.top")).status == MVStatus.STALE
    assert (await org.refresh("views.low")).status == MVStatus.FRESH
    assert (await org.refresh("views.top")).status == MVStatus.FRESH
    assert org.rows("views.top") == [(2, "WEST")]


# --- the inputs' version, kept for one definition alone -------------------------------------------


@pytest.mark.parametrize("signal", ["ttl", "probe", "ttl_probe"])
@pytest.mark.parametrize("how", ["redefined", "another schema's", "redefined below"])
async def test_unchanged_inputs_keep_no_rows_of_another_definition(
    org, monkeypatch, signal, how
) -> None:
    from provisa.lineage import InputVersion

    async def unchanged(_engine, tables):
        return [InputVersion("5", "watermark") for _ in tables]

    monkeypatch.setattr("provisa.mv.input_signals.gather_input_signals", unchanged)
    view = "views.t"
    await org.save("views.low", ALL, materialize=False)
    sql = "SELECT id, region FROM views.low" if how == "redefined below" else ALL
    await org.save(view, sql, change_signal=signal)
    await org.build()
    assert (await org.refresh(view)).status == MVStatus.FRESH
    if how == "redefined":
        await org.save(view, WEST)
    elif how == "redefined below":
        await org.save("views.low", WEST, materialize=False)
    else:
        await org.delete(view)
        view = "hr.t"
        await org.save(view, WEST, change_signal=signal)
    await org.build()
    assert org.mv(view).status == MVStatus.STALE
    assert (await org.refresh(view)).status == MVStatus.FRESH
    assert org.rows(view) == WEST_ROW


async def test_unchanged_inputs_of_an_unchanged_definition_are_not_built_again(
    org, monkeypatch
) -> None:
    from provisa.lineage import InputVersion

    async def unchanged(_engine, tables):
        return [InputVersion("5", "watermark") for _ in tables]

    monkeypatch.setattr("provisa.mv.input_signals.gather_input_signals", unchanged)
    await org.save("views.t", ALL, change_signal="probe")
    await org.build()
    await org.refresh("views.t")
    org.con.execute("DELETE FROM base")  # the version says otherwise: nothing is read again
    assert (await org.refresh("views.t")).status == MVStatus.FRESH
    assert org.rows("views.t") == EVERY_ROW


# --- redefined while it is refreshed --------------------------------------------------------------


@pytest.mark.parametrize("below", [False, True], ids=["itself", "a view below"])
async def test_a_refresh_marks_its_rows_fresh_only_for_the_definition_it_started_with(
    org, monkeypatch, below
) -> None:
    import provisa.mv.refresh as refresh

    await org.save("views.low", ALL, materialize=False)
    await org.save("views.t", "SELECT id, region FROM views.low" if below else ALL)
    await org.build()
    real = refresh._build_refresh_sql

    async def redefined_meanwhile(mv, *args, **kwargs):
        select = await real(mv, *args, **kwargs)
        if below:
            await org.save("views.low", WEST, materialize=False)
        else:
            await org.save("views.t", WEST)
        await org.build()
        return select

    monkeypatch.setattr(refresh, "_build_refresh_sql", redefined_meanwhile)
    mv = await org.refresh("views.t")
    assert org.rows("views.t") == EVERY_ROW  # what it started with
    assert mv.status == MVStatus.STALE and mv.last_input_token is None

    monkeypatch.setattr(refresh, "_build_refresh_sql", real)
    assert (await org.refresh("views.t")).status == MVStatus.FRESH
    assert org.rows("views.t") == WEST_ROW


async def test_a_redefined_view_is_stale_from_its_registration(org) -> None:
    """Before the model build that redefines it is in force: its build is the one the model in
    force reads, and its rows are no longer the registered definition's."""
    await org.save("views.t", ALL)
    await org.build()
    mv = await org.refresh("views.t")
    mv.last_input_token = "5"
    await org.save("views.t", WEST)
    await org.register()
    assert mv is org.mv("views.t")
    assert mv.status == MVStatus.STALE and mv.last_input_token is None


async def test_rows_carried_in_are_of_the_definition_the_first_model_gives(org) -> None:
    """REQ-2006: a sandbox's build carried with its rows is fresh, until its view is redefined."""
    await org.save("views.low", ALL, materialize=False)
    await org.save("views.t", "SELECT id, region FROM views.low")
    org.state.mv_registry.carry(
        [{"mv_id": "view-views.t", "row_count": 2, "built_at": datetime.now(UTC)}]
    )
    await org.build()
    assert org.mv("views.t").status == MVStatus.FRESH
    await org.build()
    assert org.mv("views.t").status == MVStatus.FRESH
    await org.save("views.low", WEST, materialize=False)
    await org.build()
    assert org.mv("views.t").status == MVStatus.STALE
