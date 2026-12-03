# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2a37d5-91b6-4c0f-ae43-1d75c2b8f906
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every column the built-in meta and ops domains expose carries a description.

The seed writes NULL for a column with no curated text, and the REQ-609 ``stale_metadata`` report
then names it — which is how the deployment ended up reporting hundreds of gaps in Provisa's own
catalog that no data steward could close. This is what keeps that set empty: add a column to a
built-in view and the description must arrive with it.
"""

# Requirements: REQ-609, REQ-884, REQ-1386

from __future__ import annotations

import pytest

import sqlglot

from provisa.api._catalog_descriptions import COLUMN_DESCRIPTIONS, TABLE_DESCRIPTIONS
from provisa.api._meta_views import (
    _META_TABLE_VIEWS,
    _OPS_LOG_TABLE_ALIAS,
    _OPS_LOG_TABLE_VIEWS,
    _OPS_REPORT_VIEWS,
)
from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.api.app_loaders import _META_TABLE_ALIAS, _META_TABLES
from provisa.core.org_registry_view import VIEW_COLUMNS as ORG_REGISTRY_COLUMNS
from provisa.core.org_registry_view import VIEW_NAME as ORG_REGISTRY_VIEW
from provisa.observability.ops_schema import OPS_TABLES


def _view_columns(ddl: str) -> list[str]:
    """Output column names of a CREATE VIEW statement, in select order."""
    parsed = sqlglot.parse_one(ddl, read="postgres")
    select = parsed.expression
    while select.key == "union":
        select = select.this
    return [e.output_name for e in select.expressions]


def _exposed_columns() -> dict[str, list[str]]:
    """Registered table name -> the columns that table registration exposes."""
    from provisa.api.startup_seed import _OPS_VIEWS
    from provisa.core import schema_org

    exposed: dict[str, list[str]] = {}
    for tbl in _META_TABLES:
        ddl = _META_TABLE_VIEWS.get(tbl)
        if ddl is None:
            # No curated view: the physical table registers every column it has.
            exposed[tbl] = [c.name for c in getattr(schema_org, tbl).columns]
        else:
            exposed[tbl] = _view_columns(ddl)
    # REQ-2163: the ontology schema's definition views.
    for tbl, ddl in ONTOLOGY_TABLE_VIEWS.items():
        exposed[tbl] = _view_columns(ddl)
    for tbl, ddl in _OPS_LOG_TABLE_VIEWS.items():
        exposed[tbl] = _view_columns(ddl)
    for view_name, ddl in _OPS_REPORT_VIEWS.items():
        exposed[view_name] = _view_columns(ddl)
    for tbl, cols in OPS_TABLES.items():
        exposed[tbl] = [c for c, _t, _pk in cols]
    for view_name, cols, _ddl in _OPS_VIEWS:
        exposed[view_name] = [c for c, _t, _pk in cols]
    # REQ-1301: registered by seed_org_registry_view, not by the meta seed's table list.
    exposed[ORG_REGISTRY_VIEW] = list(ORG_REGISTRY_COLUMNS)
    return exposed


def test_every_built_in_table_has_a_description():
    missing = sorted(t for t in _exposed_columns() if t not in TABLE_DESCRIPTIONS)
    assert missing == []


def test_every_built_in_column_has_a_description():
    missing = sorted(
        f"{tbl}.{col}"
        for tbl, cols in _exposed_columns().items()
        for col in cols
        if not COLUMN_DESCRIPTIONS.get(tbl, {}).get(col)
    )
    assert missing == []


def test_no_description_is_written_for_a_column_that_is_not_exposed():
    """A stale entry is a description nothing displays — and a rename that silently lost its text."""
    exposed = _exposed_columns()
    stale = sorted(
        f"{tbl}.{col}"
        for tbl, cols in COLUMN_DESCRIPTIONS.items()
        for col in cols
        if col not in exposed.get(tbl, [])
    )
    assert stale == []


class TestTheSeedCarriesTheDescriptions:
    """Curating the text is only half of it — the seed has to write it onto the catalog row."""

    def _payloads(self, seeder, monkeypatch, **kw):
        import asyncio
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock, MagicMock

        from provisa.api import startup_seed

        @asynccontextmanager
        async def _transaction():
            yield

        @asynccontextmanager
        async def _advisory_lock(key):
            del key
            yield

        conn = AsyncMock()
        # A statement's result is a plain object: its rows are read at once (the suggested kind of a
        # seeded relationship reads the keys of its table), no awaitable.
        result = MagicMock()
        result.fetchall.return_value = []
        result.fetchone.return_value = None
        result.first.return_value = None
        conn.execute_core = AsyncMock(return_value=result)
        # Each view is created inside a transaction and the catalog client role inside an advisory
        # lock, both contexts on a real connection.
        conn.transaction = _transaction
        conn.advisory_lock = _advisory_lock
        # Reflect the columns the relation actually exposes: a view-backed registration (derived_tags)
        # has no surrogate id, so a fixed one-column stand-in would demand a description for a column
        # the seed never writes.
        exposed = _exposed_columns()
        # The seed reflects a table's curated view by the view's own name (<table>_meta,
        # <log>_ops), not by the table name it registers.
        for tbl, view_name in (*_META_TABLE_ALIAS.items(), *_OPS_LOG_TABLE_ALIAS.items()):
            exposed[view_name] = exposed[tbl]

        async def _reflect(name, schema=None):
            del schema
            return [
                {"column_name": c, "data_type": "text", "is_primary_key": c == "id"}
                for c in exposed.get(name, ["id"])
            ]

        async def _reflect_many(names, schema=None):
            return {name: await _reflect(name, schema) for name in names}

        conn.reflect_columns = AsyncMock(side_effect=_reflect)
        conn.reflect_columns_many = AsyncMock(side_effect=_reflect_many)
        seen: list = []

        async def _register(conn, source_id, schema_name, tables, *, prune_columns):
            seen.extend(tables)

        monkeypatch.setattr(startup_seed, "_register_seeded_tables", _register)
        asyncio.run(seeder(conn, **kw))
        return seen

    def test_every_seeded_table_and_column_row_carries_its_description(self, monkeypatch):
        from provisa.api.startup_seed import _seed_meta_domain, _seed_ops_domain, _seed_ops_pg

        for seeder, kw in (
            (_seed_meta_domain, {"org_id": "default"}),
            (_seed_ops_domain, {"org_id": "default"}),
            (_seed_ops_pg, {}),
        ):
            tables = self._payloads(seeder, monkeypatch, **kw)
            assert tables, seeder.__name__
            for table in tables:
                assert table.description, table.table_name
                for column in table.columns:
                    assert column.description, f"{table.table_name}.{column.name}"


@pytest.mark.asyncio
async def test_a_description_edited_in_the_ui_survives_the_next_seed(control_plane):
    """The seed re-runs on every start; a steward's edited text is kept, a blank one is filled."""
    from sqlalchemy import insert, select, update

    from provisa.api.startup_seed import _register_seeded_tables, _SeededColumn, _SeededTable
    from provisa.core.schema_org import registered_tables, sources, table_columns

    table = _SeededTable(
        domain_id="ops",
        table_name="t",
        description="seeded table",
        visible_to=("org_admin",),
        columns=(
            _SeededColumn("a", "text", True, "seeded a"),
            _SeededColumn("b", "text", False, "seeded b"),
        ),
    )
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="provisa-admin", type="postgresql"))
        await _register_seeded_tables(conn, "provisa-admin", "s", [table], prune_columns=True)
        await conn.execute_core(update(registered_tables).values(description="edited table"))
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.column_name == "a")
            .values(description="edited a")
        )
        await conn.execute_core(
            update(table_columns).where(table_columns.c.column_name == "b").values(description="")
        )
        await _register_seeded_tables(conn, "provisa-admin", "s", [table], prune_columns=True)
        described = (
            (await conn.execute_core(select(registered_tables.c.description))).scalars().all()
        )
        columns = dict(
            (
                await conn.execute_core(
                    select(table_columns.c.column_name, table_columns.c.description)
                )
            ).all()
        )
    assert described == ["edited table"]
    assert columns == {"a": "edited a", "b": "seeded b"}


def test_every_built_in_table_says_it_is_provisas_own_record():
    """A model took ops.query_audit_log (route, status_code, duration_ms) for the organisation's
    web log and answered "the most requested page is `engine`" (bake-off run 38630859730)."""
    from provisa.api._catalog_descriptions import COLUMN_DESCRIPTIONS, TABLE_DESCRIPTIONS

    assert all("Provisa's own" in text for text in TABLE_DESCRIPTIONS.values())
    assert "not the organisation's application traffic" in TABLE_DESCRIPTIONS["query_audit_log"]
    assert "not a web page path" in COLUMN_DESCRIPTIONS["query_audit_log"]["route"]
    assert (
        "not an application's HTTP status" in COLUMN_DESCRIPTIONS["query_audit_log"]["status_code"]
    )
