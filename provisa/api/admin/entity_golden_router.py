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
ADOPTING RELATES THE VIEW (amended 2026-12-25): the schema build its registration runs relates it,
both ways, to the entity's source tables and its hub (``served.golden_relationships``), and the
entity's page names each.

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
from sqlalchemy import and_, or_, select

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.capabilities import (
    allowed_domains_request,
    require_domain_request,
    require_right_in_domains_request,
    right_reach,
)
from provisa.api.engine_error_names import client_text
from provisa.api.errors import ApiError
from provisa.core.models import DERIVED_SOURCE_ID, GoldenRecord
from provisa.core.schema_org import domains, registered_tables
from provisa.entities import golden, groundings, store
from provisa.entities.model import ENTITIES_DOMAIN_ID, EntityRefused
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The rights either of which may adopt records as a view, asked for in the adopting domain:
#: create_view authors it, query_development alone requests it (REQ-1327, amended 2026-11-14).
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
    """The domains of ``known`` the caller may author or request a view in."""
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
    """The materialized views an entity's records were adopted as, and ``built``: whether it has
    records to adopt, as adopting asks it: the stored ones, which outlive a restart."""
    listed = await adopted(request, name)
    return {**listed, "built": await _records_stand(name)}


async def _request_domains(request: Request, name: str, adoptable: list[str]) -> list[str]:
    """Where the caller does not author views, or may not materialize entity ``name``'s records
    (REQ-2516)."""
    if not adoptable:
        return []
    from provisa.api.admin import materialize_right
    from provisa.api.admin.capabilities import right_domain_refusal
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        # The tables it reads are the entity's, whatever columns the records have.
        behind = await materialize_right.domains_behind(
            cast("Connection", conn), golden.record_sql(name, ())
        )
    return [
        d
        for d in adoptable
        if right_domain_refusal(identity, state, Capability.CREATE_VIEW.value, {d}) is not None
        or not materialize_right.holds(identity, state, {d} | behind)
    ]


async def adopted(request: Request, name: str) -> dict:
    """The materialized views made from entity ``name``: each with its domain, who made it, when
    and its refresh interval. One in a domain the caller cannot reach is counted, never named.
    ``domains``: those the caller may adopt them in; ``request_domains``: those of them where
    adopting becomes a request (REQ-2516)."""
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
        related = await _related(request, c, {r.id for r in shown})
        kept = {r.id: await _kept(request, c, r.id) for r in shown}
    adoptable = _adoptable(request, [r.id for r in known if r.id != ENTITIES_DOMAIN_ID])
    return {
        "views": [
            {
                "table_id": r.id,
                "domain_id": r.domain_id,
                "table_name": r.alias or r.table_name,
                "made_by": r.golden_record["made_by"],
                "made_at": r.golden_record["made_at"],
                "refresh_interval": r.mv_refresh_interval,
                "relationships": related[r.id],
                "kept": kept[r.id][0],
                "kept_hidden": kept[r.id][1],
            }
            for r in shown
        ],
        "hidden_count": len(made) - len(shown),
        "domains": adoptable,
        "request_domains": await _request_domains(request, name, adoptable),
    }


async def _kept(
    request: Request, conn: "Connection", table_id: int
) -> tuple[list[dict], int]:  # REQ-2152
    """REQ-2281: each column an adopted view keeps, empty, that its entity no longer has, with what
    uses it, by name; ``others`` counts the users the caller may not read. And how many it keeps
    that the caller is not served, which are counted, never named."""
    from provisa.api.admin.read_rights import readable_dependents, reader_for_request
    from provisa.entities.adopted import column_users, kept_columns

    reader = reader_for_request(request)
    columns = await kept_columns(conn, table_id)
    served = [c for c in columns if reader.column(table_id, c)]
    out = []
    for column in served:
        dependents, computed = await column_users(conn, table_id, column)
        used_by = [d.label for d in await readable_dependents(conn, reader, dependents)]
        used_by += [name for name in computed if reader.column(table_id, name)]
        others = len(dependents) + len(computed) - len(used_by)
        out.append({"column": column, "used_by": used_by, "others": others})
    return out, len(columns) - len(served)


async def _related(request: Request, conn: "Connection", table_ids: set[int]) -> dict[int, list]:
    """REQ-2281 (amended 2026-12-25, ADOPTING RELATES THE VIEW): the relationships generated with
    each view of ``table_ids``, those the Relationships page lists the caller: it reads both ends
    and the link table."""
    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.generated_relationships import generated_relationships
    from provisa.api.admin.schema_query import _listed_relationships, _with_withdrawn

    out: dict[int, list] = {i: [] for i in table_ids}
    if not table_ids:
        return out
    info = cast("Any", types.SimpleNamespace(context={"request": request}))
    rows = await _with_withdrawn(conn, info, False, await generated_relationships(conn))
    for r in await _listed_relationships(conn, catalog_scope(info), rows):
        for view_id in {r.source_table_id, r.target_table_id} & table_ids:
            out[view_id].append(
                {
                    "id": r.id,
                    "name": r.cypher_type,
                    "source": r.source_table_name,
                    "target": r.target_table_name,
                }
            )
    return out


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
    """Refuse a name a table of the domain is stored or served under, or any view is stored under
    (views share one store schema): an adoption makes a view and never takes another's place. A
    view another domain serves under the name, as an entity's hub is, holds it there alone, where
    GraphQL names are prefixed with their domain. Where they are not, the two would be served in
    GraphQL under one name, which no build allows (REQ-194), so any domain's table holds it."""
    from provisa.api.app_schema_build import org_domain_prefix

    anywhere = (
        []
        if org_domain_prefix()
        else [registered_tables.c.table_name == name, registered_tables.c.alias == name]
    )
    held = (
        await conn.execute_core(
            select(registered_tables.c.id)
            .where(
                or_(
                    *anywhere,
                    and_(
                        registered_tables.c.domain_id == domain_id,
                        registered_tables.c.alias == name,
                    ),
                    and_(
                        registered_tables.c.table_name == name,
                        or_(
                            registered_tables.c.domain_id == domain_id,
                            registered_tables.c.source_id == DERIVED_SOURCE_ID,
                        ),
                    ),
                ),
            )
            .limit(1)
        )
    ).fetchone()
    if held is not None:
        raise ApiError(
            409, "entity.golden_name_taken", f"The name {name!r} is already taken", name=name
        )


async def _records_stand(name: str) -> bool:
    """Whether entity ``name`` has records to adopt: its hub and values views each registered
    (REQ-2281, amended 2026-12-01), each one's stored table standing, whichever process built it."""
    from provisa.api._entity_tables import entity_store
    from provisa.api.app import state
    from provisa.entities.served import HUB, VALUES, hub_table, served_ids, values_table

    registered = served_ids(state.tables)
    if (HUB, name) not in registered or (VALUES, name) not in registered:
        return False
    store = entity_store(state, f"records of {name}")
    return await store.exists(hub_table(name)) and await store.exists(values_table(name))


async def _require_built(entity: dict) -> None:
    """The record view reads the entity's hub and values table, which its first refresh builds:
    each a registered view (REQ-2281, amended 2026-12-01) whose stored table stands."""
    if not await _records_stand(entity["name"]):
        raise ApiError(
            409,
            "entity.not_built",
            f"Entity {entity['name']!r} has no records yet: refresh it first",
            entity=entity["name"],
        )


async def _requested(info: Any, view: Any, record: GoldenRecord) -> dict | None:  # REQ-2516
    """The request raised for ``view`` when the caller may not make it: they do not author views in
    its domain, or may not materialize one there and over what it reads. None when they may."""
    from provisa.api.admin import materialize_right
    from provisa.api.admin.capabilities import holds_right_in_domains
    from provisa.api.admin.schema_common import _queue_creation_request
    from provisa.api.admin.schema_mutation_ops import _materialize_refusal

    authors = holds_right_in_domains(info, Capability.CREATE_VIEW.value, {view.domain_id})
    if authors and await _materialize_refusal(info, view) is None:
        return None
    queued = await _queue_creation_request(
        info,
        materialize_right.REQUEST_TYPE,
        view,
        {materialize_right.UNAUTHORED: not authors, materialize_right.GOLDEN: record.model_dump()},
    )
    return {"code": queued.code, "message": client_text(queued.message), "params": queued.params}


async def _golden_columns(conn: "Connection", name: str) -> list["golden.RecordColumn"]:
    """The columns of entity ``name``'s records, or why it has none to adopt."""
    try:
        return golden.record_columns(name, await groundings.entity_sources(conn, name))
    except EntityRefused as exc:
        error = ApiError(409, exc.code, str(exc))
        error.params = dict(exc.params)
        raise error from exc


def _adoption(name: str, view: str, domain_id: str, columns: list["golden.RecordColumn"]) -> Any:
    """The materialized view that adopts entity ``name``'s records, as a registration takes it."""
    from provisa.api.admin.types import ColumnInput, TableInput

    return TableInput(
        source_id=DERIVED_SOURCE_ID,
        domain_id=domain_id,
        schema_name="views",
        table_name=view,
        description=f"Golden records of entity {name}: one row per resolved {name}",
        columns=[
            ColumnInput(name=n, visible_to=[], data_type="varchar", is_primary_key=n == "hub_key")
            for n in golden.column_names(columns)
        ],
        view_sql=golden.record_sql(name, columns),
        materialize=True,
    )


def _declined(value: Any) -> list:  # REQ-1375
    """The tags the adoption leaves off, each a column and a tag."""
    from provisa.api.admin.types import DeclinedTagInput

    given = [] if value is None else value
    if not isinstance(given, list) or not all(
        isinstance(d, dict) and set(d) == {"column", "tag_id"} for d in given
    ):
        raise ApiError(
            400,
            "entity.bad_golden_tags",
            "declined_tags is a list of the tags to leave off, each with its column and tag_id",
        )
    return [DeclinedTagInput(column=str(d["column"]), tag_id=str(d["tag_id"])) for d in given]


@router.get("/{name}/golden/tags")
async def golden_record_tags(request: Request, name: str, domain_id: str) -> dict:
    """REQ-1375 (amended 2026-12-30): the tags adopting entity ``name``'s records in ``domain_id``
    would put on their columns, for the form that shows them before it is saved."""
    from provisa.api.admin.schema_mutation_ops import copied_tags

    _require_reader(request)
    require_right_in_domains_request(request, VIEW_RIGHTS, {domain_id})
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        await _entity(c, name)
        columns = await _golden_columns(c, name)
    info = cast("Any", types.SimpleNamespace(context={"request": request}))
    # Named as no adoption is (_view_name): the records are not saved yet, whatever name they take.
    view = _adoption(name, f"records of {name}", domain_id, columns)
    tags = await copied_tags(info, view, golden_record=GoldenRecord(entity=name))
    return {
        "tags": [
            {"column": t.column, "tagId": t.tag_id, "sources": t.sources, "hidden": t.hidden}
            for t in tags
        ]
    }


@router.post("/{name}/golden")
async def adopt_golden_records(request: Request, name: str) -> dict:
    """Materialize entity ``name``'s record view as ``table_name`` in ``domain_id``, rebuilt every
    ``refresh_interval`` seconds. A caller who may not author the view, or may not materialize it
    (REQ-2516), is answered the ``request`` raised in its place, and nothing is made."""
    from provisa.api.admin.schema_mutation_ops import register_table

    _require_reader(request)
    body = await request.json()
    domain_id = str(body.get("domain_id") or "")
    view = _view_name(body.get("table_name"))
    interval = _interval(body.get("refresh_interval"))
    declined = _declined(body.get("declined_tags"))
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
        columns = await _golden_columns(c, name)
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    info = types.SimpleNamespace(context={"request": request})
    # The caller's rights were judged above against the domains the view really touches, so the
    # registration asks none again: it would look the hub's name up among the registered tables,
    # where a hub is not, and judge an unrelated table of that name.
    adopted_view = _adoption(name, view, domain_id, columns)
    adopted_view.mv_refresh_interval = interval
    adopted_view.declined_tags = declined
    record = GoldenRecord(
        entity=name,
        made_by=by,
        made_at=datetime.now(UTC).isoformat(timespec="seconds"),
        columns=golden.column_names(columns),
    )
    queued = await _requested(info, adopted_view, record)
    if queued is not None:
        return {
            "entity": name,
            "domain_id": domain_id,
            "table_name": view,
            "relationships": [],
            "request": queued,
        }
    result = await register_table(
        cast("Any", info), adopted_view, approved=True, golden_record=record
    )
    if not result.success:
        error = ApiError(409, result.code or "entity.golden_refused", result.message)
        error.params = dict(result.params or {})
        raise error
    # The registration's schema build has made them: they are named in its answer.
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        made = (
            await c.execute_core(
                select(registered_tables.c.id).where(
                    # Alone of its name: _require_free refused one any view held. Its schema is
                    # the store's, which the registration placed it in.
                    registered_tables.c.source_id == DERIVED_SOURCE_ID,
                    registered_tables.c.table_name == view,
                    registered_tables.c.retired.is_(False),
                )
            )
        ).scalar_one()
        related = await _related(request, c, {made})
    return {
        "entity": name,
        "domain_id": domain_id,
        "table_name": view,
        "relationships": related[made],
        "request": None,
    }
