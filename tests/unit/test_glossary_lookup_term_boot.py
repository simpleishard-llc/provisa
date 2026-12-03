# Copyright (c) 2026 Kenneth Stott
# Canary: 7f3e2a91-5c4d-4b67-8e01-d9f42a7c6b38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (proxy-token shedding), REQ-2371 (lookup kind): registering a lookup table first,
then a referencing table whose code column derives the same term as the lookup table's Class,
must not raise TermIsClass at config seed.

Shape: `invoice_status` (lookup, keyed on `code`) derives Class term "invoice status";
`invoices.status_code` after proxy-token shedding ("code" shed) and table-context qualification
("invoices" → "invoice") also derives "invoice status" -- the same term. Boot must succeed;
`invoices.status_code` lands on the "invoice status" Class term (REQ-1387: code columns fold to
the Class they name).
"""

# Requirements: REQ-1387, REQ-2371

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select

from provisa.core.models import Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


def _col(name: str, data_type: str = "varchar", **kw) -> Column:
    return Column(name=name, data_type=data_type, visible_to=[], **kw)


def _invoice_status_table() -> Table:
    """Small lookup table: code column is the key (REQ-2371 lookup shape)."""
    return Table(
        source_id="__derived__",
        domain_id="d",
        schema_name="s",
        table_name="invoice_status",
        columns=[
            _col("code", is_primary_key=True),
            _col("label"),
        ],
        view_sql="SELECT 1",
    )


def _invoices_table() -> Table:
    """Main table with status_code FK-like column referencing invoice_status."""
    return Table(
        source_id="__derived__",
        domain_id="d",
        schema_name="s",
        table_name="invoices",
        columns=[
            _col("id", "integer", is_primary_key=True),
            _col("status_code"),
        ],
        view_sql="SELECT 1",
    )


async def _term_of(conn, table_id: int) -> dict[str, str]:
    rows = (
        await conn.execute_core(
            select(glossary_term_refs.c.column_name, glossary_terms.c.name)
            .join(glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id)
            .where(glossary_term_refs.c.table_id == table_id)
        )
    ).fetchall()
    return {r.column_name: r.name for r in rows}


@pytest.mark.asyncio
async def test_lookup_table_registered_before_referencing_table_does_not_raise(control_plane):
    """REQ-1387/REQ-2371: registering the lookup table first derives its Class term
    "invoice status"; registering invoices second must not raise TermIsClass when
    status_code also derives "invoice status" via proxy-token shedding and table context.
    status_code lands on the "invoice status" Class term (the same Class as the lookup)."""
    async with _conn(control_plane) as conn:
        # Step 1: register lookup table first -- derives Class term "invoice status"
        await table_repo.upsert(conn, _invoice_status_table())
        lookup_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(
                    registered_tables.c.table_name == "invoice_status"
                )
            )
        ).scalar_one()
        lookup_class = (
            await conn.execute_core(
                select(registered_tables.c.class_term_id).where(registered_tables.c.id == lookup_id)
            )
        ).scalar_one()
        assert lookup_class is not None, "invoice_status must derive a Class term"
        class_name = (
            await conn.execute_core(
                select(glossary_terms.c.name).where(glossary_terms.c.id == lookup_class)
            )
        ).scalar_one()
        assert class_name == "invoice status"

        # Step 2: register invoices table -- must NOT raise TermIsClass
        # (this is the boot failure: status_code → "invoice status" = an existing Class)
        await table_repo.upsert(conn, _invoices_table())

        invoices_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "invoices")
            )
        ).scalar_one()
        terms = await _term_of(conn, invoices_id)

    # status_code lands on the "invoice status" Class (REQ-1387: code columns fold to the
    # Class they name, the same way breed_code folds to "breed")
    assert terms["status_code"] == "invoice status", (
        f"status_code should land on the lookup Class 'invoice status', got {terms['status_code']!r}"
    )
