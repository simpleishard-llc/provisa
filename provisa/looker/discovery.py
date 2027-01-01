# Copyright (c) 2026 Kenneth Stott
# Canary: 8287fb2b-058c-49b0-b38d-f8fa4223211d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Looker source's LookML as the BI models discovery proposes from (REQ-2495,
provisa.discovery.bi_model): one model per LookML model, each view that names a database table a
table backed by it, each join that equates two columns a relationship, and each measure a measure,
its expression the SQL aggregate it computes over its view's table where LookML translates exactly.
"""

# Requirements: REQ-2495

from __future__ import annotations

from typing import Any

from provisa.discovery.bi_model import (
    Backing,
    BIColumn,
    BIMeasure,
    BIModel,
    BIRelationship,
    BITable,
)
from provisa.looker import metadata
from provisa.looker.api import LookerApi, auth_headers, client, stored


def _table(view: metadata.View) -> BITable:
    backing = None
    unresolved = view.unresolved
    if view.backing is not None:
        if view.backing.server is None or view.backing.database is None:
            unresolved = f"connection {view.connection} names no host and database"
        else:
            backing = Backing(
                kind=view.backing.kind,
                server=view.backing.server,
                database=view.backing.database,
                schema=view.backing.schema,
                table=view.backing.table,
            )
    return BITable(
        name=view.name,
        columns=tuple(
            BIColumn(
                name=c.field.rpartition(".")[2],
                data_type=c.data_type,
                description=c.description,
                source_column=c.name,
            )
            for c in view.columns
        ),
        backing=backing,
        unresolved=unresolved,
    )


def _relationship(join: metadata.Join) -> BIRelationship:
    if join.unresolved is not None:
        return BIRelationship(
            from_table="",
            from_column="",
            to_table=join.to_view,
            to_column="",
            cardinality=join.cardinality,
            name=f"{join.explore}: join {join.to_view}",
            unresolved=join.unresolved,
        )
    assert join.from_view is not None and join.from_field is not None
    assert join.to_field is not None and join.cardinality is not None
    return BIRelationship(
        from_table=join.from_view,
        from_column=join.from_field,
        to_table=join.to_view,
        to_column=join.to_field,
        cardinality=join.cardinality,
        name=f"{join.explore}: {join.from_view}.{join.from_field} -> "
        f"{join.to_view}.{join.to_field}",
    )


def _measure(m: metadata.Measure) -> BIMeasure:
    if m.expression is not None:
        return BIMeasure(
            name=m.name,
            table=m.view,
            expression=m.expression,
            language="sql",
            description=m.description,
        )
    return BIMeasure(
        name=m.name,
        table=m.view,
        expression=m.definition,
        language="lookml",
        description=m.description,
        unresolved=m.unresolved,
    )


def bi_models(meta: metadata.Metadata, source_id: str) -> tuple[BIModel, ...]:
    """The BI models of a Looker source's metadata, one per LookML model."""
    return tuple(
        BIModel(
            source_id=source_id,
            name=model,
            tables=tuple(_table(v) for v in meta.views.values() if v.model == model),
            relationships=tuple(
                _relationship(j) for j in meta.joins if j.explore.split(".", 1)[0] == model
            ),
            measures=tuple(
                _measure(m) for v in meta.views.values() if v.model == model for m in v.measures
            ),
        )
        for model in meta.models
    )


async def read(state: Any, source_id: str) -> tuple[BIModel, ...]:
    """The BI models of the registered Looker source ``source_id``, read now from its API. The
    control plane's connection is held only to read the source's address and key pair."""
    async with state.model_db.acquire() as conn:
        at = await stored(conn, source_id)
    async with client() as http:
        api = LookerApi(at.base_url, auth_headers(at.auth), http)
        return bi_models(await metadata.fetch(api), source_id)
