# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 321d62af-cc96-4624-ac82-784956c9c9b2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view whose SQL and mask change together is read by neither model's rules in between."""

from __future__ import annotations

import asyncio
import contextvars
import threading

from provisa.core import model_epochs
from provisa.core.request_context import set_current_org
from tests.unit.test_rebuild_overtaken import MASK, _ask, state  # noqa: F401

SQL = "SELECT id, ssn FROM sales.people"


def _config(changed: bool) -> dict:
    def col(name, dt, **more):
        return {"name": name, "data_type": dt, "visible_to": ["reader"], **more}

    return {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {"id": r, "description": "T.", "capabilities": ["usage"], "domain_access": ["sales"]}
            for r in ("reader", "steward")
        ],
        "tables": [
            {
                "source_id": "crm",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": ["steward", "reader"]},
                    {"name": "ssn", "data_type": "varchar", "visible_to": ["steward", "reader"]},
                ],
            },
            {
                "source_id": "__derived__",
                "domain_id": "sales",
                "schema": "sales",
                "table": "people",
                "view_sql": "SELECT o.id, o.ssn FROM sales.orders o"
                if changed
                else "SELECT o.id, 'none' AS ssn FROM sales.orders o",
                "columns": [
                    col("id", "integer"),
                    col("ssn", "varchar", masks=[{"mask": MASK}] if changed else []),
                ],
            },
        ],
    }


async def _build(state, changed: bool) -> None:  # noqa: F811
    from provisa.api.app import _rebuild_schemas
    from provisa.core.config_loader import apply_config, parse_config_dict

    config = parse_config_dict(_config(changed))
    state.config = config
    async with state.model_db.acquire() as conn:
        if not changed:
            from sqlalchemy import insert

            from provisa.core.schema_org import sources

            await conn.execute_core(insert(sources).values(id="__derived__", type="derived"))
        await apply_config(config, conn)
    await _rebuild_schemas(_config(changed), converge=False)


async def test_a_changed_view_is_read_under_its_own_masks_throughout(state) -> None:  # noqa: F811
    await _build(state, False)
    assert "MASKED" not in await _ask("reader", SQL)
    seen: set[str] = set()
    busy = threading.local()
    steps: list[int] = []

    def _request() -> None:
        set_current_org("default")
        # Each text its own, so no kept plan answers: a statement first asked during the rebuild.
        steps.append(1)
        seen.add(asyncio.run(_ask("reader", SQL + " " * len(steps))))

    def _step() -> None:
        if getattr(busy, "on", False) or threading.current_thread() is not owner:
            return
        busy.on = True
        try:
            t = threading.Thread(target=contextvars.Context().run, args=(_request,))
            t.start()
            t.join(60)
        finally:
            busy.on = False

    owner = threading.current_thread()
    model_epochs.watch(_step)
    try:
        await _build(state, True)
    finally:
        model_epochs.watch(None)
    after = await _ask("reader", SQL)
    assert "MASKED" in after
    assert not [s for s in seen if "ssn" in s and "MASKED" not in s and "none" not in s.lower()]
