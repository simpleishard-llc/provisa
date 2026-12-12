# Copyright (c) 2026 Kenneth Stott
# Canary: b8f3d2c6-1e70-4a95-b64c-7d09a5e2f183
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The embedding of each ``natural_language`` column as an administrator sees and runs it
(REQ-2282): the Scheduled Tasks page's list and the line on a table's page."""

# Requirements: REQ-2282

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from provisa.api.admin.types import MutationResult, TextEmbeddingType
from provisa.api.engine_error_names import client_value

if TYPE_CHECKING:
    from provisa.api.admin.schema_common import StrawberryInfo
    from provisa.entities.text.scope import ScanTarget
    from provisa.vector.text_runs import ColumnStatus

#: The right that runs, pauses and resumes a column's embedding: the one that tags the column.
MANAGE_RIGHT = "table_registration"


def view(status: "ColumnStatus", services: dict[str, dict], *, now: datetime, manages: bool) -> Any:
    """``status`` as the admin query returns it. ``services`` are the org's ``vector_models`` by
    model id: the address of a service is told to a caller who manages the column."""
    target, run, progress = status.target, status.run, status.progress
    left = status.seconds_left(now)
    # A model taken off the org's list since: its id is still the one that made the vectors.
    model = None if progress is None else services.get(progress.model)
    address = None if model is None or not manages else model["base_url"]
    return TextEmbeddingType(
        table_id=target.table_id,
        domain_id=target.domain_id,
        table_name=target.table_name,
        column_name=target.column_name,
        state=status.state,
        texts=None if progress is None else progress.texts,
        embedded=None if progress is None else progress.embedded,
        refused=None if progress is None else progress.refused,
        per_second=status.rate(now),
        seconds_left=None if left is None else round(left),
        finished_at=None if run.finished_at is None else run.finished_at.isoformat(),
        added=run.added,
        changed=run.changed,
        removed=run.removed,
        model=None if progress is None else progress.model,
        service=None if model is None else model["provider"],
        service_host=None if address is None else urlsplit(address).hostname,
        error=client_value(run.error),
        can_manage=manages,
    )


async def _services(state: Any) -> dict[str, dict]:
    from provisa.api.mcp.tools import effective_config
    from provisa.vector.registry import VectorModel

    models = [
        VectorModel.from_entry(m if isinstance(m, dict) else vars(m))
        for m in (await effective_config(state)).get("vector_models") or []
    ]
    return {m.id: {"provider": m.provider, "base_url": m.base_url} for m in models}


async def listed(info: "StrawberryInfo", table_id: int | None) -> list[Any]:
    """The embedded columns the caller is served, by table and column name."""
    from provisa.api.admin.capabilities import holds_right_in_domains
    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.app import state
    from provisa.vector import text_runs

    scope = catalog_scope(info)
    found = [
        s
        for s in await text_runs.status(state, table_id=table_id)
        if scope.lists_column(s.target.table_id, s.target.column_name)
    ]
    if not found:
        return []
    services, now = await _services(state), datetime.now(UTC).replace(tzinfo=None)
    return [
        view(
            s,
            services,
            now=now,
            manages=holds_right_in_domains(info, MANAGE_RIGHT, [s.target.domain_id]),
        )
        for s in sorted(found, key=lambda s: (s.target.table_name, s.target.column_name))
    ]


async def _managed(
    info: "StrawberryInfo", table_id: int, column_name: str
) -> "ScanTarget | MutationResult":
    """The embedded column named, which the caller manages; its refusal where there is none."""
    from provisa.api.admin.capabilities import require_capability, require_right_in_domains
    from provisa.api.app import state
    from provisa.entities.text.scope import load_targets

    require_capability(info, MANAGE_RIGHT)
    assert state.model_db is not None  # the org's model is open while it is served
    async with state.model_db.acquire() as conn:
        targets = await load_targets(conn)
    for target in targets:
        if (target.table_id, target.column_name) == (table_id, column_name):
            require_right_in_domains(info, MANAGE_RIGHT, [target.domain_id])
            return target
    return MutationResult(
        success=False,
        message=f"Column {column_name!r} of table {table_id} is not tagged natural_language",
        code="text_embedding.not_found",
        params={"column": column_name},
    )


async def run(info: "StrawberryInfo", table_id: int, column_name: str) -> MutationResult:
    """Start the column's embedding now and answer at once; a paused one is refused."""
    from provisa.api.app import state
    from provisa.vector import text_runs

    target = await _managed(info, table_id, column_name)
    if isinstance(target, MutationResult):
        return target
    column = text_runs.column_of(target)
    params = {"column": target.source_ref}
    if await text_runs.is_paused(state, column):
        return MutationResult(
            success=False,
            message=f"The embedding of {target.source_ref} is paused: resume it to run it",
            code="text_embedding.paused",
            params=params,
        )
    await text_runs.run_now(state, column)
    return MutationResult(
        success=True,
        message=f"The embedding of {target.source_ref} was started",
        code="text_embedding.run_started",
        params=params,
    )


async def set_paused(
    info: "StrawberryInfo", table_id: int, column_name: str, paused: bool
) -> MutationResult:
    """Pause the column's embedding, the refresh under way with it, or resume it, which runs it."""
    from provisa.api.app import state
    from provisa.vector import text_runs

    target = await _managed(info, table_id, column_name)
    if isinstance(target, MutationResult):
        return target
    column = text_runs.column_of(target)
    await text_runs.set_paused(state, column, paused)
    if not paused:
        await text_runs.run_now(state, column)
    return MutationResult(
        success=True,
        message=f"The embedding of {target.source_ref} was {'paused' if paused else 'resumed'}",
        code="text_embedding.was_paused" if paused else "text_embedding.was_resumed",
        params={"column": target.source_ref},
    )
