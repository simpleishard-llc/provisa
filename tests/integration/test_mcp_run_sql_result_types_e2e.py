# Copyright (c) 2026 Kenneth Stott
# Canary: b2a5e395-cc34-4ce7-b58b-4419a8c738e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MCP ``run_sql`` types its answer's columns with the org bound, on a real server over HTTP.

Every ``run_sql`` answer asks its statement's result shape, which reads the org's registered column
types. The shape is derived through the running loop's default executor, which does not carry the
org to a pool thread. On a server the call runs on a request thread, whose loop runs that work on
the thread itself, so the org is there (REQ-1882).

A decimal in the answer, alone or at any depth of an array, is a JSON number as shipped, and the
string of its exact digits with ``responses.exact_decimals`` on (REQ-2171, JSON FORM SETTINGS)."""

# Requirements: REQ-1882, REQ-2171

from __future__ import annotations

import asyncio
import json
import os
from decimal import Decimal

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_READERS = ["org_admin", "analyst"]


@pytest.fixture(scope="module", params=[False, True], ids=["numbers", "exact"])
def server(request):
    """The server, with exact decimals off as shipped (its setting unnamed), then on."""
    env = {"PROVISA_REDIRECT_ENABLED": "false"}
    if request.param:
        env["PROVISA_EXACT_DECIMALS"] = "true"
    orders = _config(_PG_HOST, _PG_PORT, "unused")["tables"][0]
    orders["columns"] += [
        {"name": "amount", "data_type": "numeric(12,2)", "visible_to": _READERS},
        {"name": "parts", "data_type": "numeric(6,2)[]", "visible_to": _READERS},
        # Two-dimensional values: PostgreSQL's array type names no number of dimensions.
        {"name": "grid", "data_type": "numeric(6,2)[]", "visible_to": _READERS},
    ]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={"tables": [orders]},
        env=env,
    )
    boot.create_database()
    try:
        own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with own.connect() as conn:
            conn.execute(
                sa.text(
                    "ALTER TABLE public.orders ADD COLUMN amount numeric(12,2), "
                    "ADD COLUMN parts numeric(6,2)[], ADD COLUMN grid numeric(6,2)[][]"
                )
            )
            conn.execute(sa.text("DELETE FROM public.orders"))
            conn.execute(
                sa.text(
                    "INSERT INTO public.orders "
                    "VALUES (1, 'east', 12.75, '{1.25,2.5}', '{{1.25,2.5},{3.75,4}}')"
                )
            )
        own.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot, request.param
    finally:
        boot.cleanup()


def _run_sql(boot, sql: str) -> list[dict]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call() -> tuple[bool, str]:
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("run_sql", {"sql": sql, "role": "org_admin"})
                return bool(result.isError), "".join(getattr(c, "text", "") for c in result.content)

    # Asserted out here: inside the client's task group a failure arrives wrapped in a group.
    is_error, text = asyncio.run(_call())
    assert not is_error, text
    # A JSON number is read as a Decimal, so it is never equal to the string of its digits.
    return json.loads(text, parse_float=Decimal)["rows"]


def test_run_sql_answers_a_read_with_no_decimal_column(server):
    boot, _exact = server
    rows = _run_sql(boot, "SELECT id, region FROM sales.orders")
    assert rows == [{"id": 1, "region": "east"}]


@pytest.mark.parametrize(
    ("column", "number", "digits"),
    [
        ("amount", Decimal("12.75"), "12.75"),
        ("parts", [Decimal("1.25"), Decimal("2.5")], ["1.25", "2.50"]),
        (
            "grid",
            [[Decimal("1.25"), Decimal("2.5")], [Decimal("3.75"), Decimal("4")]],
            [["1.25", "2.50"], ["3.75", "4.00"]],
        ),
    ],
    ids=["scalar", "array", "nested"],
)
def test_run_sql_writes_a_decimal_in_the_form_the_setting_gives(server, column, number, digits):
    boot, exact = server
    rows = _run_sql(boot, f"SELECT id, {column} FROM sales.orders")
    assert rows == [{"id": 1, column: digits if exact else number}]
