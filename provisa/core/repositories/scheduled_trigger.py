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
    """Enable or disable a trigger. False when the org holds no such trigger. Enabling an agent
    trigger sets it acting for its person, the same act as saving it: only they do
    (:func:`refuse_acting_for_another`, REQ-2471). Disabling one acts for nobody."""
    held = await get(conn, trigger_id)
    if enabled and held is not None and not held["enabled"]:
        refuse_acting_for_another({**held, "enabled": True}, None)
    model_change.name(
        "enable" if enabled else "disable", model_change.uri(model_uri.trigger_uri, trigger_id)
    )
    result = await conn.execute_core(
        update(scheduled_triggers)
        .where(scheduled_triggers.c.id == trigger_id)
        .values(enabled=enabled, updated_at=func.now())
    )
    return bool(result.rowcount)


def saver() -> str | None:
    """Who is saving a trigger now: the person the request was made by (an unsecured deployment's
    one caller is ``anonymous``), None where nobody signed in is (a boot's seed, a demo's
    rebuild)."""
    from provisa.audit.context import current_audit_identity

    who = current_audit_identity()
    return None if who is None else who.user_id


def refuse_acting_for_another(values: dict[str, Any], stored: dict[str, Any] | None) -> None:
    """REQ-2471: an agent trigger acts for the person who saved it, whoever saves it and however.
    ValueError, naming the trigger and the person, when ``values`` (a trigger as it is written,
    :func:`_values`) adds or changes an agent trigger that acts for anyone but :func:`saver`. One
    written exactly as the org holds it (``stored``) changes nothing, and is not refused."""
    if values["kind"] != "agent":
        return
    if stored is not None and all(stored.get(k) == v for k, v in values.items()):
        return
    person, by = values["person"], saver()
    if person != by:
        raise ValueError(
            f"trigger {values['id']!r} acts for {person!r}, and only {person!r} saves a trigger "
            f"that acts for them; it is saved by "
            + ("nobody signed in" if by is None else repr(by))
        )


async def load_from_config(conn: "Connection", triggers: list[ScheduledTrigger]) -> None:
    """A config's triggers, as the org seeding from it declares them: each is added, or its
    definition replaced. A trigger the config does not declare is left as it is (REQ-1919). An
    agent trigger it adds or changes acts for the person saving it, or none is written
    (:func:`refuse_acting_for_another`)."""
    written = [_values(trigger) for trigger in triggers]
    for values in written:
        refuse_acting_for_another(values, await get(conn, values["id"]))
    for trigger, values in zip(triggers, written, strict=True):
        model_change.name("upsert", model_change.uri(model_uri.trigger_uri, trigger.id))  # REQ-1524
        await conn.upsert(
            scheduled_triggers,
            values,
            index_elements=["id"],
            update_columns=[k for k in values if k != "id"],
        )
