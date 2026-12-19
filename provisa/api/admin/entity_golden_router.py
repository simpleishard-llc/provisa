# Copyright (c) 2026 Kenneth Stott
# Canary: 3962f0ca-fd2c-40a9-9fcb-166d8793b49a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, GOLDEN RECORDS ARE A CHOSEN MATERIALIZED VIEW): a domain adopts an
entity's records as golden records by materializing the entity's record view in that domain.

The materialized view is the evidence of the choice: the table carries which entity it was made
from, who made it and when (``registered_tables.golden_record``), beside its refresh interval. It
is registered as any materialized view is and belongs to the domain that adopts it. Adopting takes
reaching the Entities domain, whose hub it reads, and the right to author a view in the adopting
domain. Nothing is written back to the sources.
"""

# Requirements: REQ-2281

from __future__ import annotations

import re
import types
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request
from sqlalchemy import or_, select

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.capabilities import (
    allowed_domains_request,
    require_domain_request,
    require_right_in_domains_request,
    right_reach,
)
from provisa.api.errors import ApiError
from provisa.core.models import DERIVED_SOURCE_ID, GoldenRecord
from provisa.core.schema_org import domains, registered_tables
from provisa.entities import golden, groundings, store
from provisa.entities.model import ENTITIES_DOMAIN_ID, EntityRefused
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The rights either of which authors a view (REQ-1337), asked for in the adopting domain.
VIEW_RIGHTS = (Capability.CREATE_VIEW.value, Capability.QUERY_DEVELOPMENT.value)

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

router = APIRouter(prefix="/admin/entities", tags=["admin", "entities"])


async def _pool() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _require_reader(request: Request) -> None:
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)


def _adoptable(request: Request, known: list[str]) -> list[str]:
    """The domains of ``known`` the caller may author a view in."""
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)
    reaches = [right_reach(identity, state, right) for right in VIEW_RIGHTS]
    return [d for d in known if any(reach is None or d in reach for reach in reaches)]


async def _entity(conn: "Connection", name: str) -> dict:
    entity = await store.get_entity(conn, name)
    if entity is None:
        raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
    return entity


@router.get("/{name}/golden")
async def golden_records(request: Request, name: str) -> dict:
    """The materialized views made from entity ``name``: each with its domain, who made it, when
    and its refresh interval. One in a domain the caller cannot reach is counted, never named.
    ``domains``: those the caller may adopt them in."""
    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        await _entity(c, name)
        rows = (
            await c.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.domain_id,
                    registered_tables.c.table_name,
                    registered_tables.c.alias,
                    registered_tables.c.golden_record,
                    registered_tables.c.mv_refresh_interval,
                )
                .where(
                    registered_tables.c.golden_record.is_not(None),
                    registered_tables.c.retired.is_(False),
                )
                .order_by(registered_tables.c.domain_id, registered_tables.c.table_name)
            )
        ).fetchall()
        known = (
            await c.execute_core(
                select(domains.c.id).where(domains.c.retired.is_(False)).order_by(domains.c.id)
            )
        ).fetchall()
    made = [r for r in rows if r.golden_record["entity"] == name]
    shown = [r for r in made if allowed is None or r.domain_id in allowed]
    return {
        "views": [
            {
                "table_id": r.id,
                "domain_id": r.domain_id,
                "table_name": r.alias or r.table_name,
                "made_by": r.golden_record["made_by"],
                "made_at": r.golden_record["made_at"],
                "refresh_interval": r.mv_refresh_interval,
            }
            for r in shown
        ],
        "hidden_count": len(made) - len(shown),
        "domains": _adoptable(request, [r.id for r in known if r.id != ENTITIES_DOMAIN_ID]),
    }


def _view_name(value: Any) -> str:
    from provisa.compiler.naming import apply_sql_name

    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        raise ApiError(
            400,
            "entity.bad_golden_name",
            f"A golden record view's name is letters, digits and underscores, not {value!r}",
            name=str(value),
        )
    return apply_sql_name(value)


def _interval(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ApiError(
            400,
            "entity.bad_golden_refresh",
            f"A refresh interval is a whole number of seconds of at least 1, not {value!r}",
            interval=str(value),
        )
    return value


async def _require_free(conn: "Connection", name: str, domain_id: str) -> None:
    """Refuse a name a table of the domain, or any view (views share one store schema), holds: an
    adoption makes a view and never takes another's place."""
    held = (
        await conn.execute_core(
            select(registered_tables.c.id)
            .where(
                or_(
                    registered_tables.c.table_name == name,
                    registered_tables.c.alias == name,
                ),
                or_(
                    registered_tables.c.domain_id == domain_id,
                    registered_tables.c.source_id == DERIVED_SOURCE_ID,
                ),
            )
            .limit(1)
        )
    ).fetchone()
    if held is not None:
        raise ApiError(
            409, "entity.golden_name_taken", f"The name {name!r} is already taken", name=name
        )


async def _require_built(entity: dict) -> None:
    """The record view reads the entity's hub and values table, which its first refresh builds:
    each a registered view (REQ-2281, amended 2026-12-01) whose stored table stands."""
    from provisa.api._entity_tables import entity_store
    from provisa.api.app import state
    from provisa.entities.served import HUB, VALUES, hub_table, served_ids, values_table

    name = entity["name"]
    registered = served_ids(state.tables)
    store = entity_store(state, f"records of {name}")
    built = (HUB, name) in registered and (VALUES, name) in registered
    for view in (hub_table(name), values_table(name)) if built else ():
        built = built and await store.exists(view)
    if not built:
        raise ApiError(
            409,
            "entity.not_built",
            f"Entity {entity['name']!r} has no records yet: refresh it first",
            entity=entity["name"],
        )


@router.post("/{name}/golden")
async def adopt_golden_records(request: Request, name: str) -> dict:
    """Materialize entity ``name``'s record view as ``table_name`` in ``domain_id``, rebuilt every
    ``refresh_interval`` seconds."""
    from provisa.api.admin.schema_mutation_ops import register_table
    from provisa.api.admin.types import ColumnInput, TableInput

    _require_reader(request)
    body = await request.json()
    domain_id = str(body.get("domain_id") or "")
    view = _view_name(body.get("table_name"))
    interval = _interval(body.get("refresh_interval"))
    require_right_in_domains_request(request, VIEW_RIGHTS, {domain_id})
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        entity = await _entity(c, name)
        found = await c.execute_core(
            select(domains.c.id).where(domains.c.id == domain_id, domains.c.retired.is_(False))
        )
        if found.fetchone() is None:
            raise ApiError(
                404, "entity.golden_domain_not_found", f"No domain {domain_id!r}", domain=domain_id
            )
        await _require_built(entity)
        await _require_free(c, view, domain_id)
        try:
            columns = golden.record_columns(name, await groundings.entity_sources(c, name))
        except EntityRefused as exc:
            error = ApiError(409, exc.code, str(exc))
            error.params = dict(exc.params)
            raise error from exc
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    info = types.SimpleNamespace(context={"request": request})
    # The caller's rights were judged above against the domains the view really touches, so the
    # registration asks none again: it would look the hub's name up among the registered tables,
    # where a hub is not, and judge an unrelated table of that name.
    result = await register_table(
        cast("Any", info),
        TableInput(
            source_id=DERIVED_SOURCE_ID,
            domain_id=domain_id,
            schema_name="views",
            table_name=view,
            description=f"Golden records of entity {name}: one row per resolved {name}",
            columns=[
                ColumnInput(
                    name=n, visible_to=[], data_type="varchar", is_primary_key=n == "hub_key"
                )
                for n in golden.column_names(columns)
            ],
            view_sql=golden.record_sql(name, columns),
            materialize=True,
            mv_refresh_interval=interval,
        ),
        approved=True,
        golden_record=GoldenRecord(
            entity=name, made_by=by, made_at=datetime.now(UTC).isoformat(timespec="seconds")
        ),
    )
    if not result.success:
        error = ApiError(409, result.code or "entity.golden_refused", result.message)
        error.params = dict(result.params or {})
        raise error
    return {"entity": name, "domain_id": domain_id, "table_name": view}
