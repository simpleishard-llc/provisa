# Copyright (c) 2026 Kenneth Stott
# Canary: 8e47a1c5-0d3b-4f62-b7a9-26c1f05e93d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the lazily resolved fields of the admin's registered tables read beside their rows, read
once for every table of one listing (REQ-016). Read by each table for itself -- a source query, a
checkers query with every contract parsed again, the caller's scope, a scan of every compiled
table -- the Tables page's reload grew with the square of the model."""

# Requirements: REQ-016, REQ-1143, REQ-1163, REQ-1443, REQ-1634

from __future__ import annotations

from collections.abc import Callable
from functools import cached_property
from typing import TYPE_CHECKING, Any

from strawberry.dataloader import DataLoader

if TYPE_CHECKING:
    from provisa.api.admin.catalog_scope import CatalogScope


async def _source_rows(source_ids: list[str]) -> list[dict | None]:
    from provisa.api.admin._table_ops import _get_pool
    from provisa.core.repositories import source as source_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        found = await source_repo.get_many(conn, source_ids)
    return [found.get(source_id) for source_id in source_ids]


async def _checkers(datasets: list[str]) -> list[list[dict[str, Any]]]:
    from provisa.api.app import state
    from provisa.dq.related import checkers_by_dataset

    if state.model_db is None:
        raise RuntimeError("tenant database not connected")
    async with state.model_db.acquire() as conn:
        found = await checkers_by_dataset(conn, datasets)
    return [found[dataset] for dataset in datasets]


class TableReads:
    """The reads one listing's tables share, each made when a field first asks for it. A table
    built alone has its own."""

    def __init__(self) -> None:
        #: A source's row by its id, None when there is no such source.
        self.source_rows: DataLoader[str, dict | None] = DataLoader(_source_rows)
        #: The data-quality checkers scanning a dataset (REQ-1443).
        self.checkers: DataLoader[str, list[dict[str, Any]]] = DataLoader(_checkers)
        self._scope: CatalogScope | None = None

    def scope(self, info: Any) -> CatalogScope:
        """The scope of the caller the listing answers."""
        from provisa.api.admin.catalog_scope import catalog_scope

        if self._scope is None:
            self._scope = catalog_scope(info)
        return self._scope

    @cached_property
    def datasets(self) -> dict[int, str]:
        """Each table's data-quality contract dataset by its id, from its compiled TableMeta."""
        from provisa.api.app import state
        from provisa.dq.contract import meta_dataset

        # The model-wide context: every table, with no role's surface built to read it.
        ctx = state.view_context
        first: dict[int, Any] = {}
        for meta in ctx.tables.values() if ctx is not None else []:
            first.setdefault(meta.table_id, meta)
        return {table_id: meta_dataset(meta) for table_id, meta in first.items()}

    @cached_property
    def field_names(self) -> dict[tuple[str, str, str], str]:
        """Each table's root query field name by its (domain, schema, table)."""
        from provisa.api.admin._graphql_field_name import graphql_field_names

        return graphql_field_names()

    @cached_property
    def travel_kind(self) -> Callable[[dict], str | None]:
        """How a registered table row travels in time (REQ-1163)."""
        from provisa.api.app import state
        from provisa.mv.time_travel import kind_reader

        return kind_reader(state)
