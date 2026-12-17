# Copyright (c) 2026 Kenneth Stott
# Canary: 1a6c9e38-7f52-4b0d-a3e9-4d8b2f7c6e51
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two roles in one shared channel, on a real server (REQ-2411).

Finance holds a role that reads ``sales.orders``; Sales holds one that does not. Finance creates
#q4-review over MCP and invites Sales, whose every MCP result then carries the invitation; Sales is
a member only after accepting through the admin API, which no MCP tool reaches. Finance posts a
question and its query; Sales's agent sees the post, runs the query under Sales's own role and is
refused the orders rows Finance reads. The post holds no rows, and the join and the post are in
the org's administrative trail."""

# Requirements: REQ-2411

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from typing import Any

import bcrypt
import httpx
import psycopg
import pytest

from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PASSWORD = "channels-two-roles-password"
_HASH = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
_FIN, _SALES = "itest_finance", "itest_sales"
_SQL = "SELECT id, region FROM sales.orders ORDER BY id"
_AUTH = {
    "provider": "basic",
    "jwt_secret": "channels-two-roles-signing-key-not-a-secret",
    "assignments_source": "provisa",
    "default_role": "analyst",
    "superuser": {"username": "operator", "password": "channels-two-roles-operator"},
}


def _role(role_id: str) -> dict[str, Any]:
    return {
        "id": role_id,
        "parents": ["developer", "data_writer"],
        "description": "Test role.",
        "capabilities": [
            "catalog_read",
            "data_product_read",
            "glossary_read",
            "query_development",
            "usage",
            "full_results",
        ],
        "domain_access": ["*"],
    }


@dataclass
class Person:
    boot: WorkerBoot
    name: str
    role: str
    bearer: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.bearer}", "X-Provisa-Role": self.role}


def _dsn(database: str) -> str:
    return psycopg.conninfo.make_conninfo(
        host=_PG_HOST,
        port=_PG_PORT,
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
        dbname=database,
    )


def _org_rows(boot: WorkerBoot, statement: str) -> list[tuple]:
    with psycopg.connect(_dsn(boot.database)) as conn:
        conn.execute(b"SET search_path TO org_default, public")
        return conn.execute(statement.encode()).fetchall()


def _person(boot: WorkerBoot, name: str, role: str) -> Person:
    with psycopg.connect(_dsn(boot.database)) as conn:
        conn.execute(b"SET search_path TO org_default, public")
        for statement in (
            "INSERT INTO public.local_users (id, username, password_hash, email, roles, "
            f"attributes) VALUES ('{name}', '{name}', '{_HASH}', '{name}@channels.test', "
            "'[]', '{}')",
            f"INSERT INTO public.user_org_memberships (user_id, org_id) VALUES ('{name}', 'default')",
            "INSERT INTO user_role_assignments (user_id, role_id, domain_id) "
            f"VALUES ('{name}', '{role}', '*')",
        ):
            conn.execute(statement.encode())
    signed_in = httpx.post(
        f"http://127.0.0.1:{boot.ports['http']}/auth/login",
        json={"username": name, "password": _PASSWORD},
        timeout=60,
    )
    assert signed_in.status_code == 200, signed_in.text
    return Person(boot, name, role, signed_in.json()["access_token"])


def _mcp(who: Person, tool: str, args: dict[str, Any]) -> list[str]:
    """The text blocks of ``who``'s call of ``tool``: the answer, then any channel notice."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call() -> tuple[bool, list[str]]:
        url = f"http://127.0.0.1:{who.boot.ports['mcp']}/mcp"
        bearer = {"Authorization": f"Bearer {who.bearer}"}
        async with streamablehttp_client(url, headers=bearer) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool, args)
                return bool(result.isError), [getattr(c, "text", "") for c in result.content]

    # Asserted out here: inside the client's task group a failure arrives wrapped in a group.
    is_error, texts = asyncio.run(_call())
    assert not is_error, texts
    return texts


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    for column in orders["columns"]:
        column["visible_to"] = ["org_admin", _FIN]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={"tables": [orders], "auth": _AUTH, "roles": [_role(_FIN), _role(_SALES)]},
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()


def test_two_roles_share_a_channel_and_each_reads_under_their_own(server):
    finance = _person(server, "finance", _FIN)
    sales = _person(server, "sales", _SALES)

    (made,) = _mcp(finance, "create_channel", {"name": "q4-review"})
    assert json.loads(made)["owner"] == "finance"
    (invited,) = _mcp(finance, "invite_to_channel", {"channel": "q4-review", "people": ["sales"]})
    (invitation,) = json.loads(invited)["invited"]

    # Not a member yet: every result of Sales's carries the invitation.
    answer, notice = _mcp(sales, "list_channels", {})
    assert json.loads(answer)["channels"] == []
    assert "finance invited you to #q4-review" in notice

    # The person's own accept, through the admin API.
    accepted = httpx.post(
        f"http://127.0.0.1:{server.ports['http']}/admin/channels/invitations/"
        f"{invitation['id']}/accept",
        headers=sales.headers,
        timeout=60,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json() == {"channel": "q4-review", "joined": True}

    (posted,) = _mcp(
        finance,
        "post_to_channel",
        {"channel": "q4-review", "question": "Which orders are open?", "sql": _SQL},
    )
    post_id = json.loads(posted)["id"]

    # Sales is told of the post, with no content, and reads it under Sales's own role: refused.
    answer, notice = _mcp(sales, "list_channels", {})
    assert "1 new post in #q4-review" in notice and "open" not in notice
    (read,) = _mcp(sales, "read_channel", {})
    (seen,) = json.loads(read)["posts"]
    assert seen["id"] == post_id and seen["poster"] == "finance"
    assert seen["member_text"] == {"question": "Which orders are open?"}
    assert seen["label"].startswith("live")
    assert "result" not in seen and seen["refused"]

    # Finance reads the same post under Finance's role and gets the rows.
    (history,) = _mcp(finance, "read_channel", {"channel": "q4-review", "after": 0})
    (own,) = json.loads(history)["posts"]
    assert [r["id"] for r in own["result"]["rows"]] == [1, 2]

    # The post holds the request, never rows.
    ((statement, parameters, poster),) = _org_rows(
        server, "SELECT statement, parameters, poster_id FROM channel_posts"
    )
    assert (statement, parameters, poster) == (_SQL, [], "finance")
    trail = _org_rows(
        server,
        "SELECT action, actor_id FROM admin_audit_log WHERE action LIKE 'channel.%' ORDER BY id",
    )
    assert ("channel.joined", "sales") in trail and ("channel.posted", "finance") in trail
