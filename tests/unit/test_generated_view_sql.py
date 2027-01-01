# Copyright (c) 2026 Kenneth Stott
# Canary: ead2506e-edb7-45e2-a44b-acbe1ff4febc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281, A GENERATED VIEW'S SQL IS NOT EDITED: a save that gives a view Provisa generates other
SQL is refused naming what generates it, whichever kind it is, and changes nothing. What is not its
SQL is saved as on any view, and a view of one's own takes any SQL."""

# Requirements: REQ-1318, REQ-2281

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.test_data_steward_domain_scope import _info, plane  # noqa: F401  (fixture)
from tests.unit.test_table_update_left_out import (  # noqa: F401  (fixtures)
    SPEC,
    SQL,
    _row,
    _save,
    _saved,
    _served,
    _store,
    editor,
)

OTHER = "SELECT id, email, amount FROM sales.invoices WHERE amount > 1"
GOLDEN = {
    "entity": "party",
    "made_by": "ana",
    "made_at": "2026-12-29T10:00:00+00:00",
    "columns": ["id", "email", "amount"],
}

GENERATED = [
    (
        {"golden_record": GOLDEN, "materialize": True, "cache_ttl": 300},
        "entity",
        {"entity": "party"},
    ),
    ({"generated_kind": "entity_hub"}, "entities", {}),
    ({"generated_kind": "entity_links"}, "entities", {}),
    ({"generated_kind": "library_documents"}, "library", {}),
    ({"view_metrics": SPEC}, "metrics", {}),
]


@pytest.fixture(autouse=True)
def _typed_views(monkeypatch):
    from provisa.api.admin import _table_ops, schema_common, schema_mutation, schema_mutation_ops

    async def _typed(_conn: Any, _sql: str, columns: list) -> tuple[list, None]:
        return columns, None

    monkeypatch.setattr(_table_ops, "_ensure_view_column_types", _typed)

    async def _unbuilt(*_a: Any, **_kw: Any) -> None:
        return None

    # The save is what is tested: there is no store here to build a materialized view into.
    monkeypatch.setattr(schema_mutation, "_sync_view_mv", _unbuilt)
    monkeypatch.setattr(schema_mutation_ops, "_sync_view_mv", _unbuilt)
    monkeypatch.setattr(schema_common, "activate_view_mv", _unbuilt)


@pytest.mark.parametrize("stored, kind, named", GENERATED)
async def test_other_sql_is_refused_naming_what_generates_the_view(editor, stored, kind, named):  # noqa: F811
    await _store(editor, {"view_sql": SQL, **stored})
    before = await _row(editor)
    answer = await _save(editor, viewSql=OTHER)
    assert (answer["success"], answer["code"]) == (False, f"schema.view_sql_from_{kind}")
    assert answer["params"] == {"view": "orders", **named}
    assert await _row(editor) == before


@pytest.mark.parametrize("stored, kind, named", GENERATED)
async def test_what_is_not_its_sql_is_saved(editor, stored, kind, named):  # noqa: F811
    await _store(editor, {"view_sql": SQL, **stored})
    # A form sends the SQL back as it read it.
    await _saved(editor, viewSql=SQL, description="edited")
    row = await _row(editor)
    assert (row["view_sql"], row["description"]) == (SQL, "edited")
    assert row["golden_record"] == stored.get("golden_record")


async def test_a_view_of_ones_own_takes_other_sql(editor):  # noqa: F811
    await _store(editor, {"view_sql": SQL})
    await _saved(editor, viewSql=OTHER)
    assert (await _row(editor))["view_sql"] == OTHER


async def test_metrics_are_no_way_round_it(editor):  # noqa: F811
    await _store(editor, {"view_sql": SQL, "generated_kind": "entity_hub"})
    answer = await _save(editor, viewMetrics=SPEC)
    assert (answer["success"], answer["code"]) == (False, "schema.view_sql_from_entities")


async def test_an_adopted_golden_record_stays_materialized(editor):  # noqa: F811
    await _store(editor, {"view_sql": SQL, "golden_record": GOLDEN, "materialize": True})
    answer = await _save(editor, materialize=False)
    assert (answer["success"], answer["code"]) == (False, "schema.golden_record_materialized")
    assert (await _row(editor))["golden_record"] == GOLDEN


@pytest.mark.parametrize("stored, kind, named", GENERATED)
async def test_a_generated_view_is_not_deployed_to_its_database(editor, stored, kind, named):  # noqa: F811
    from provisa.api.admin._generated_view import deploy_refusal

    await _store(editor, {"view_sql": SQL, **stored})
    refused = deploy_refusal(await _row(editor))
    assert refused is not None and refused.code == f"schema.view_sql_from_{kind}"


async def test_a_view_of_ones_own_may_be_deployed(editor):  # noqa: F811
    from provisa.api.admin._generated_view import deploy_refusal

    await _store(editor, {"view_sql": SQL})
    assert deploy_refusal(await _row(editor)) is None


@pytest.mark.parametrize("stored, kind, named", GENERATED)
async def test_the_update_view_command_is_refused_alike(editor, monkeypatch, stored, kind, named):  # noqa: F811
    from provisa.api import view_commands
    from provisa.api.errors import ApiError
    from provisa.api.mcp.table_edit import editor_input, read_table

    await _store(editor, {"view_sql": SQL, **stored})
    before = await _row(editor)
    info = _info("table_editor")
    request = info.context["request"]

    async def _caller(_state: Any, _role: str) -> Any:
        return request, info

    async def _stored_view(_request: Any, _name: str) -> Any:
        table_id = editor.ids["orders"]
        return table_id, editor_input(request, await read_table(table_id))

    monkeypatch.setattr(view_commands, "_caller", _caller)
    monkeypatch.setattr(view_commands, "_stored_view", _stored_view)
    given = {"name": "orders", "domain": None, "sql": OTHER, "description": None, "columns": None}
    with pytest.raises(ApiError) as refused:
        await view_commands.update_view(given, None, "table_editor")
    assert refused.value.params["reason_code"] == f"schema.view_sql_from_{kind}"
    assert refused.value.params["reason"] == {"view": "orders", **named}
    assert await _row(editor) == before


@pytest.fixture
def store(editor, monkeypatch):  # noqa: F811
    """The engine's store, whose schema a materialized view is registered in: the views' own; and
    the editor holding the right to materialize one (REQ-2516) in the domains these read."""
    from provisa.api import app as appmod

    held = appmod.state.roles["table_editor"]
    materializer = {
        "capabilities": [*held["capabilities"], "materialize_view"],
        "domain_access": ["sales", "finance"],
    }
    monkeypatch.setitem(appmod.state.roles, "table_editor", materializer)
    monkeypatch.setattr(
        appmod.state.federation_engine,
        "materialize_store_target",
        lambda _org: ("mat_store", "public"),
    )


async def _registered_where_removed(editor, stored: dict[str, Any], **given: Any) -> Any:  # noqa: F811
    """The view held as ``stored`` is removed, and a materialized view registered at its name, as
    an approved request for one is (REQ-1327)."""
    from provisa.api.admin import schema_mutation_ops
    from provisa.api.mcp.table_edit import editor_input, read_table
    from provisa.core.repositories import table as table_repo

    table_id = editor.ids["orders"]
    await _store(editor, {"view_sql": SQL, **stored})
    info = _info("table_editor")
    form = editor_input(info.context["request"], await read_table(table_id))
    form.view_metrics = None
    form.materialize = True
    form.cache_ttl = 300
    for name, value in given.items():
        setattr(form, name, value)
    async with editor.db.acquire() as conn:
        assert await table_repo.delete(conn, table_id)
    return await schema_mutation_ops.register_table(info, form, approved=True)


GONE = [
    ({"view_metrics": SPEC}, {"view_metrics": SPEC}),
    ({"golden_record": GOLDEN, "materialize": True, "cache_ttl": 300}, {"golden_record": GOLDEN}),
]


@pytest.mark.parametrize("sql", [OTHER, SQL])
@pytest.mark.parametrize("stored, marked", GONE)
async def test_a_removed_views_name_is_free(editor, store, stored, marked, sql):  # noqa: F811
    """Removed, a view composed of metrics and an adopted golden record are generated no more, so
    what is registered at the name is its registrant's own, whatever its SQL, and is edited."""
    answer = await _registered_where_removed(editor, stored, view_sql=sql)
    assert answer.success is True, answer.message
    row = await _row(editor)
    assert (row["retired"], row["view_sql"]) == (False, sql)
    assert {name: row[name] for name in marked} == dict.fromkeys(marked)
    edited = "SELECT id, email, amount FROM sales.invoices WHERE amount > 2"
    await _saved(editor, viewSql=edited)
    assert (await _row(editor))["view_sql"] == edited


@pytest.mark.parametrize(
    "stored, kind",
    [
        ({"generated_kind": "entity_hub"}, "entities"),
        ({"generated_kind": "library_documents"}, "library"),
    ],
)
async def test_a_generators_own_name_is_not_taken_by_a_removal(editor, store, stored, kind):  # noqa: F811
    """The entities and the library name their views themselves and write them at those names
    again, over whatever is there, so a view of one's own is refused one, removed or not."""
    answer = await _registered_where_removed(editor, stored, view_sql=OTHER)
    assert (answer.success, answer.code) == (False, f"schema.view_sql_from_{kind}")
    row = await _row(editor)
    assert (row["retired"], row["view_sql"]) == (True, SQL)
    assert row["generated_kind"] == stored["generated_kind"]
