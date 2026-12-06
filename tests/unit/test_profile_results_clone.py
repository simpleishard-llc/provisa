# Copyright (c) 2026 Kenneth Stott
# Canary: 9d4ffacd-fc52-4235-9dff-5f15fb301a1e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2052: a demo sandbox carries its template's profile runs.

The runs are relations of the template org's schema of their own, not model tables, so the model
copy (clone_model) does not move them: they are copied beside it, each under its own name."""

# Requirements: REQ-2006, REQ-2052

from __future__ import annotations

from sqlalchemy import insert, select, text
from sqlalchemy.schema import CreateTable

from provisa.core.database import Database
from provisa.core.env_copy import base_table_names, copy_profile_results
from provisa.profiler.schema import result_sa_table


async def test_a_profile_run_is_carried_whole_and_nothing_else_is(control_plane):
    engine = control_plane.engine()
    db = Database(engine, "model", search_path="tmpl_src", holds="model")
    columns = result_sa_table("customers", 1, "columns")
    columns.schema = "tmpl_src"
    async with db.acquire() as conn, conn.transaction():
        for schema in ("tmpl_src", "sbx_dst"):
            await conn.execute_core(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await conn.execute_core(text(f'CREATE SCHEMA "{schema}"'))
        # The source's model: a relation is carried while a table it registers names it.
        await conn.execute_core(
            text('CREATE TABLE "tmpl_src"."registered_tables" (id int, table_name text)')
        )
        await conn.execute_core(
            text('INSERT INTO "tmpl_src"."registered_tables" VALUES (1, \'customers\')')
        )
        await conn.execute_core(CreateTable(columns))
        await conn.execute_core(
            insert(columns).values(run_id="r1", column_name="email", null_count=227)
        )
        await conn.execute_core(text('CREATE TABLE "tmpl_src"."unrelated" (id int)'))

        copied = await copy_profile_results(conn, "tmpl_src", "sbx_dst")

        assert copied == ["customers_1_profile_columns"]
        columns.schema = "sbx_dst"
        rows = (await conn.execute_core(select(columns.c.run_id, columns.c.null_count))).all()
        assert [tuple(r) for r in rows] == [("r1", 227)]
        held = (
            await conn.execute_core(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'sbx_dst'"
                )
            )
        ).fetchall()
        assert [r[0] for r in held] == ["customers_1_profile_columns"]
        await conn.execute_core(text('DROP SCHEMA "tmpl_src" CASCADE'))
        await conn.execute_core(text('DROP SCHEMA "sbx_dst" CASCADE'))


async def test_base_table_names_are_information_schemas_base_tables(control_plane):
    """REQ-2006: the schema's relations are read from pg_class, not information_schema.tables (a
    view over every schema of the catalog), and they are the same set: ordinary and partitioned
    tables, never a view, materialized view, sequence, index, composite type or another
    schema's table."""
    engine = control_plane.engine()
    db = Database(engine, "model", search_path="rel_src", holds="model")
    async with db.acquire() as conn, conn.transaction():
        for schema in ("rel_src", "rel_other"):
            await conn.execute_core(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await conn.execute_core(text(f'CREATE SCHEMA "{schema}"'))
        for ddl in (
            'CREATE TABLE "rel_src"."b_plain" (id int PRIMARY KEY)',
            'CREATE TABLE "rel_src"."a_parted" (id int) PARTITION BY RANGE (id)',
            'CREATE TABLE "rel_src"."a_parted_1" PARTITION OF "rel_src"."a_parted" '
            "FOR VALUES FROM (0) TO (10)",
            'CREATE UNLOGGED TABLE "rel_src"."c_unlogged" (id int)',
            'CREATE VIEW "rel_src"."d_view" AS SELECT 1 AS x',
            'CREATE MATERIALIZED VIEW "rel_src"."e_matview" AS SELECT 1 AS x',
            'CREATE SEQUENCE "rel_src"."f_seq"',
            'CREATE INDEX "g_index" ON "rel_src"."b_plain" (id)',
            'CREATE TYPE "rel_src"."h_type" AS (x int)',
            'CREATE TABLE "rel_other"."b_plain" (id int)',
        ):
            await conn.execute_core(text(ddl))

        names = await base_table_names(conn, "rel_src")

        expected = [
            r[0]
            for r in (
                await conn.execute_core(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'rel_src' AND table_type = 'BASE TABLE' "
                        "ORDER BY table_name"
                    )
                )
            ).fetchall()
        ]
        assert names == expected
        assert names == ["a_parted", "a_parted_1", "b_plain", "c_unlogged"]
        await conn.execute_core(text('DROP SCHEMA "rel_src" CASCADE'))
        await conn.execute_core(text('DROP SCHEMA "rel_other" CASCADE'))
