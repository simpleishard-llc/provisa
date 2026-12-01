# Copyright (c) 2026 Kenneth Stott
# Canary: d1d53006-b7fe-494b-97d1-2c1cdc5040b0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 DECLARATION, on the tag surface: an ``entity:<name>`` tag on a column.

The tag is refused by name on a column that is not a varchar. Applying it is the right to create
relationships in the column's own domain; a caller without it raises an ordinary request
(``entity_tag``) instead, decided by those who hold that right, whose approval applies the tag
(and with it the generated relationship). Taking the tag off is the same right.
"""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from typing import TYPE_CHECKING, Any

from provisa.api.admin.capabilities import holds_right_in_domains
from provisa.api.admin.types import MutationResult
from provisa.entities.declare import DECLARE_RIGHT, REQUEST_TYPE, is_entity_tag, refuse_non_varchar
from provisa.entities.model import EntityRefused

if TYPE_CHECKING:
    from strawberry.types.info import Info as StrawberryInfo

    from provisa.core.database import Connection

log = logging.getLogger(__name__)


#: The ordinary right to tag a column (``schema_mutation._require_tag_assignment_right``): who holds
#: it in the column's domain without :data:`DECLARE_RIGHT` raises a request for the entity tag.
TAG_RIGHT = "table_registration"


def governs(model: Any) -> bool:
    """Whether this gate, not the ordinary tag right, decides assignment ``model``."""
    return model.object_type == "column" and is_entity_tag(model.tag_id)


async def _column_domain(conn: "Connection", model: Any) -> str:
    from provisa.api.admin.domain_guard import table_domain

    assert model.table_id is not None  # _assignment_target_problem: a column names its table
    return await table_domain(conn, model.table_id)


async def assign_gate(
    info: "StrawberryInfo", conn: "Connection", model: Any, input: Any
) -> MutationResult | None:
    """None when the caller may put the entity tag ``model`` names on its column now; else the
    answer: the refusal of a non-varchar column, or the request raised for the column's stewards."""
    from provisa.api.admin.schema_common import _queue_creation_request

    try:
        await refuse_non_varchar(conn, model.tag_id, model.table_id, model.column_name)
    except EntityRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    domain = await _column_domain(conn, model)
    if holds_right_in_domains(info, DECLARE_RIGHT, {domain}):
        return None
    # REQ-2281 (amended 2026-11-30): a request is raised only by someone who holds the ordinary
    # tag right on the column; with neither right there is nothing to ask the stewards for.
    if not holds_right_in_domains(info, TAG_RIGHT, {domain}):
        return MutationResult(
            success=False,
            message=(
                f"Tagging a column {model.tag_id!r} needs {DECLARE_RIGHT!r} in domain "
                f"{domain!r}, or {TAG_RIGHT!r} there to ask its stewards"
            ),
            code="entity.tag_request_needs_tag_right",
            params={"domain": domain, "tag": model.tag_id},
        )
    return await _queue_creation_request(info, REQUEST_TYPE, input)


async def require_unassign(info: "StrawberryInfo", conn: "Connection", model: Any) -> None:
    """Taking an entity tag off retires its relationship: the same right as applying it."""
    from provisa.api.admin.capabilities import require_right_in_domains

    require_right_in_domains(info, DECLARE_RIGHT, {await _column_domain(conn, model)})


async def carry_out_request(info: "StrawberryInfo", payload: dict) -> MutationResult:
    """Apply the entity tag an approved ``entity_tag`` request asks for. The decider holds the
    right in the column's domain, or the tag is not applied."""
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.api.admin.types import TagAssignmentInput

    input = TagAssignmentInput(**payload)
    if not is_entity_tag(input.tag_id) or input.object_type != "column":
        return MutationResult(
            success=False,
            message="An entity_tag request carries an entity tag on a column",
            code="entity.bad_request_payload",
            params={"tag": input.tag_id},
        )
    from provisa.api.admin.schema_mutation import _get_pool

    pool = await _get_pool()
    async with pool.acquire() as conn:
        from provisa.api.admin.domain_guard import table_domain

        assert input.table_id is not None
        domain = await table_domain(conn, input.table_id)
    if not holds_right_in_domains(info, DECLARE_RIGHT, {domain}):
        return MutationResult(
            success=False,
            message=f"Applying an entity tag needs {DECLARE_RIGHT!r} in domain {domain!r}",
            code="auth.domain_denied",
            params={"domain": domain, "right": DECLARE_RIGHT},
        )
    # The decider holds the right, so the mutation applies the tag rather than raising a request.
    return await Mutation().assign_tag(info, input)  # pyright: ignore[reportCallIssue]


#: The entity refreshes tag changes started that have not finished. Each runs on a background
#: worker (``connection_loop.spawn_background``), never as a task of the request's own loop, which
#: is cancelled when the request ends.
_REFRESHES: set["concurrent.futures.Future[None]"] = set()


def running_refreshes() -> list["asyncio.Future[None]"]:
    """The entity refreshes tag changes started that have not finished, awaitable here."""
    return [asyncio.wrap_future(f) for f in list(_REFRESHES)]


async def _refresh(name: str) -> None:
    from provisa.api import _entity_tables

    try:
        await _entity_tables.refresh_entities({name})
    except Exception:
        # The mutation has its answer; the refresh's failure is the entity's scan status
        # (runner.refresh_plan records it), shown on the Entities page, and logged here.
        log.exception("entity %r: refresh after a tag change failed", name)


async def after_change(model: Any) -> bool:
    """After an entity tag was put on a column or taken off: the schema is rebuilt at once, so the
    generated relationship is served or retired, and the entity is refreshed in the background, so
    its links follow the tag. False, doing nothing, for any other tag."""
    if not governs(model):
        return False
    from provisa.api.admin import schema_helpers
    from provisa.core.connection_loop import spawn_background

    await schema_helpers._rebuild_schemas()
    name = model.tag_id.split(":", 1)[1]
    future = spawn_background(_refresh(name), name=f"entities:tag-change:{name}")
    _REFRESHES.add(future)
    future.add_done_callback(_REFRESHES.discard)
    return True
