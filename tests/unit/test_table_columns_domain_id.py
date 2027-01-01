# Copyright (c) 2026 Kenneth Stott
# Canary: dcaabc41-56d9-403b-a44d-30b2454d9f01
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""table_columns.domain_id mirrors the owning table's registered_tables.domain_id.

The column is populated at the one write path that inserts table_columns rows
(``table_repo.upsert``, REQ-1387) so every column of a registered table carries its
domain without a separate lookup at read time.
"""

from typing import cast
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.sql.dml import Insert

from provisa.core.database import Connection
from provisa.core.models import Column, Table
from provisa.core.schema_org import registered_tables, table_columns


class _Row(SimpleNamespace):
    """A fetched row: attributes like a SQLAlchemy ``Row``, and its ``_mapping`` too
    (glossary.library_table reads the row as a mapping)."""

    @property
    def _mapping(self) -> dict:
        return vars(self)


class _FakeConn:
    """Enough of Connection for table_repo.upsert to run, capturing every table_columns insert."""

    def __init__(self):
        self.upsert = AsyncMock()
        self.upsert_returning = AsyncMock(side_effect=self._upsert_returning)
        self.saved_domain: str | None = None
        # REQ-1591: a term name is unique only within a domain, so the column's derived term is
        # inserted, not upserted on its name.
        self.insert_returning = AsyncMock(return_value=11)
        self.inserted_columns: list[dict] = []

    async def _upsert_returning(self, table, values, *_a, **_k):
        """Every row the save upserts gets id 7; the registered_tables row keeps its domain."""
        if table is registered_tables:
            self.saved_domain = values["domain_id"]
        return 7

    @asynccontextmanager
    async def transaction(self):
        """table_repo.upsert runs as one transaction (REQ-1914); the fake has nothing to commit."""
        yield

    async def execute_core(self, stmt, *_a, **_k):
        if isinstance(stmt, Insert) and stmt.table is table_columns:
            self.inserted_columns.append(dict(stmt.compile().params))
        result = MagicMock()
        result.fetchall.return_value = []
        result.fetchone.return_value = None
        result.first.return_value = None  # the table holds no Class term
        text = str(stmt)
        if text.startswith(
            (
                "SELECT registered_tables.id, registered_tables.unique_constraints",
                "SELECT registered_tables.id, registered_tables.view_sql, registered_tables.domain_id \nFROM",
            )
        ):
            # the saved table's identifiers (class_identifiers.table_identifiers_of): it declares
            # no unique constraint, and is no view, so it projects no key of another table
            result.fetchall.return_value = [
                SimpleNamespace(id=7, unique_constraints=[], view_sql=None, domain_id="sales")
            ]
        if text.startswith("SELECT sources.type"):
            # REQ-1375: the first registration asks its source's type for the tags it supplies; a
            # postgresql source supplies none.
            result.scalar_one.return_value = "postgresql"
        if text.startswith("SELECT") and "WHERE registered_tables.id = " in text:
            # the saved table's own row, as the save just wrote it: asked for its key, its
            # business name, whether the ontology leaves it out (glossary.excluded_from_ontology)
            # its lineage (column_lineage._definition) and its data-quality contract
            # (dq.regulation.uncite_removed). It is in the domain it was saved to, is defined by no
            # query and holds no contract.
            result.fetchone.return_value = _Row(
                domain_id=self.saved_domain,
                technical_removed=False,
                alias=None,
                class_name=None,
                table_name="orders",
                unique_constraints=[],
                view_sql=None,
                source_definition=None,
                source_id="s",
                dq_contract=None,
            )
        return result


@pytest.mark.asyncio
async def test_upsert_sets_table_columns_domain_id_from_the_table():
    from provisa.core.repositories import table as table_repo

    conn = _FakeConn()
    tbl = Table(
        source_id="s",
        domain_id="sales",
        schema_name="public",
        table_name="orders",
        columns=[
            Column(name="id", data_type="integer", visible_to=[]),
            Column(name="total", data_type="numeric", visible_to=[]),
        ],
    )

    await table_repo.upsert(cast(Connection, conn), tbl)

    assert len(conn.inserted_columns) == 2
    assert {c["domain_id"] for c in conn.inserted_columns} == {"sales"}


@pytest.mark.asyncio
async def test_upsert_re_registration_moves_columns_to_the_new_domain():
    """A table's domain reassignment (REQ-367/REQ-432) must carry through to its columns —
    otherwise a column stays stamped with its table's stale domain after a move."""
    from provisa.core.repositories import table as table_repo

    conn = _FakeConn()
    tbl = Table(
        source_id="s",
        domain_id="finance",
        schema_name="public",
        table_name="orders",
        columns=[Column(name="id", data_type="integer", visible_to=[])],
    )

    await table_repo.upsert(cast(Connection, conn), tbl)

    assert conn.inserted_columns[-1]["domain_id"] == "finance"
