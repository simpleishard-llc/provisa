# Copyright (c) 2026 Kenneth Stott
# Canary: 3d588ce8-b753-4dbc-8987-91929061380f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The org's scheduled triggers, in its model store (REQ-1003, REQ-1004, REQ-1919).

The connection is the org's model connection, so every read and write here is the org's own: a
trigger is never seen, replaced or removed through another org's connection.
"""

# Requirements: REQ-1003, REQ-1004, REQ-1919

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update

from provisa.core import model_change, model_uri
from provisa.core.models import ScheduledTrigger
from provisa.core.schema_org import scheduled_triggers

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _values(trigger: ScheduledTrigger, *, webhook_name: str | None = None) -> dict[str, Any]:
    if trigger.sql is not None:
        kind = "sql"
    elif trigger.command is not None:
        kind = "command"  # REQ-2054
    elif trigger.agent is not None:
        kind = "agent"  # REQ-2471
    elif trigger.url is not None or (webhook_name or trigger.webhook_name) is not None:
        kind = "webhook"
    else:
        raise ValueError(
            f"trigger {trigger.id!r} names nothing to run: a trigger runs a SQL statement, a "
            "command, a webhook or an agent"
        )
    return {
        "id": trigger.id,
        "name": trigger.name or trigger.id,
        "cron": trigger.cron,
        "on_table": trigger.on_table,  # REQ-2054
        "on_event": trigger.on_event,
        "command": trigger.command,
        "agent": trigger.agent,  # REQ-2471
        "person": trigger.person,
        "kind": kind,
        "url": trigger.url,
        "webhook_name": webhook_name or trigger.webhook_name,
        "args": dict(trigger.args),
        "sql": trigger.sql,
        "role": trigger.role,
        "enabled": trigger.enabled,
    }


async def list_all(conn: "Connection") -> list[dict[str, Any]]:
    """Every trigger the org's model holds, by id."""
    result = await conn.execute_core(select(scheduled_triggers).order_by(scheduled_triggers.c.id))
    return [dict(r._mapping) for r in result.fetchall()]


async def on_table(conn: "Connection", table: str, event: str) -> list[dict[str, Any]]:
    """The enabled triggers that fire on ``event`` for ``table`` ("source_id.schema.table"),
    by id (REQ-2054)."""
    t = scheduled_triggers.c
    result = await conn.execute_core(
        select(scheduled_triggers)
        .where(t.on_table == table, t.on_event == event, t.enabled.is_(True))
        .order_by(t.id)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def get(conn: "Connection", trigger_id: str) -> dict[str, Any] | None:
    result = await conn.execute_core(
        select(scheduled_triggers).where(scheduled_triggers.c.id == trigger_id)
    )
    row = result.fetchone()
    return dict(row._mapping) if row is not None else None


async def create(
    conn: "Connection",
    trigger: ScheduledTrigger,
    *,
    webhook_name: str | None = None,
) -> None:
    """Add a trigger to the org's model. The caller has checked the id is free."""
    model_change.name("create", model_change.uri(model_uri.trigger_uri, trigger.id))  # REQ-1524
    await conn.execute_core(
        scheduled_triggers.insert().values(**_values(trigger, webhook_name=webhook_name))
    )


async def replace(
    conn: "Connection",
    trigger: ScheduledTrigger,
    *,
    webhook_name: str | None = None,
) -> bool:
    """Replace a trigger's definition in the org's model -- when it fires, what it runs and as
    which role -- keeping whether it is enabled. False when the org holds no such trigger."""
    model_change.name("update", model_change.uri(model_uri.trigger_uri, trigger.id))  # REQ-1524
    values = {
        k: v
        for k, v in _values(trigger, webhook_name=webhook_name).items()
        if k not in ("id", "enabled")
    }
    result = await conn.execute_core(
        update(scheduled_triggers)
        .where(scheduled_triggers.c.id == trigger.id)
        .values(**values, updated_at=func.now())
    )
    return bool(result.rowcount)


async def delete_one(conn: "Connection", trigger_id: str) -> bool:
    """Remove a trigger from the org's model. False when the org holds no such trigger."""
    model_change.name("delete", model_change.uri(model_uri.trigger_uri, trigger_id))  # REQ-1524
    result = await conn.execute_core(
        delete(scheduled_triggers).where(scheduled_triggers.c.id == trigger_id)
    )
    return bool(result.rowcount)


async def set_enabled(conn: "Connection", trigger_id: str, enabled: bool) -> bool:
    """Enable or disable a trigger. False when the org holds no such trigger."""
    model_change.name(
        "enable" if enabled else "disable", model_change.uri(model_uri.trigger_uri, trigger_id)
    )
    result = await conn.execute_core(
        update(scheduled_triggers)
        .where(scheduled_triggers.c.id == trigger_id)
        .values(enabled=enabled, updated_at=func.now())
    )
    return bool(result.rowcount)


async def load_from_config(conn: "Connection", triggers: list[ScheduledTrigger]) -> None:
    """A config's triggers, as the org seeding from it declares them: each is added, or its
    definition replaced. A trigger the config does not declare is left as it is (REQ-1919)."""
    for trigger in triggers:
        model_change.name("upsert", model_change.uri(model_uri.trigger_uri, trigger.id))  # REQ-1524
        values = _values(trigger)
        await conn.upsert(
            scheduled_triggers,
            values,
            index_elements=["id"],
            update_columns=[k for k in values if k != "id"],
        )
