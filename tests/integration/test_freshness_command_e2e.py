# Copyright (c) 2026 Kenneth Stott
# Canary: 86eaa23d-23cd-4901-8359-42151565fb13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a registered command answers for a table's freshness (REQ-858, amended 2026-11-06).

Real PostgreSQL on both sides, as in test_probe_refreshes_copy_e2e, and the command is a function of
the source database, called through the governed path as its contract's role. It answers with the
version written for the table it is asked about: a new version rebuilds the copy, and a command that
fails rebuilds nothing, is shown on the table with its error, and refuses a read that waits on
freshness."""

# Requirements: REQ-858, REQ-860

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import httpx
import pytest
import yaml

from tests.integration.test_probe_refreshes_copy_e2e import (
    _ADMIN,
    _at_source,
    _config,
    _copy,
    _read,
    _record,
    _wait,
    source_pg,
    store_pg,
)

__all__ = ["source_pg", "store_pg"]

pytestmark = [pytest.mark.integration]

_READER = "freshness_reader"
_TTL_S = 2
#: The command's error as a client is told it: what the source's own routine wrote is withheld.
_FAILED = (
    "command 'orders_version' failed: a routine of the source refused the statement "
    "(SQLSTATE P0001)"
)
_SUBJECT = "shop_pg.public.orders"


def _commanded(pg, *, gated: bool) -> dict:
    config = _config(pg, "ttl_probe")
    config["roles"] = [
        {
            "id": _READER,
            "description": "Asks for versions",
            "capabilities": ["command_execution"],
            "domain_access": ["shop"],
        }
    ]
    config["sources"][0]["cache_ttl"] = _TTL_S
    [table] = config["tables"]
    table |= {
        "probe_type": "command",
        "freshness_command": "orders_version",
        "freshness_gate": gated,
        "replicate": 0,  # read from its copy always: its source could answer a read itself
    }
    del table["watermark_column"]
    config["functions"] = [
        {
            "name": "orders_version",
            "source_id": "shop_pg",
            "schema": "public",
            "function_name": "orders_version",
            "returns": "",
            "arguments": [{"name": "subject", "type": "text"}],
            "output_columns": [{"name": "version", "type": "text"}],
            "domain_id": "shop",
            "kind": "query",
            "visible_to": [_READER],
            "freshness_contract": {"min_interval": 1, "time_limit": 10, "role": _READER},
        }
    ]
    return config


@pytest.fixture
def serve(source_pg, store_pg):
    from tests.integration.isolated_server import IsolatedServer

    _at_source(
        source_pg,
        "CREATE TABLE versions (subject text PRIMARY KEY, version text NOT NULL)",
        f"INSERT INTO versions VALUES ('{_SUBJECT}', 'v1')",
        """CREATE FUNCTION orders_version(asked text) RETURNS TABLE (version text)
           LANGUAGE plpgsql STABLE AS $$
           BEGIN
             IF EXISTS (SELECT 1 FROM versions v WHERE v.version = 'broken') THEN
               RAISE EXCEPTION 'the version log is unreadable';
             END IF;
             RETURN QUERY SELECT v.version FROM versions v WHERE v.subject = asked;
           END $$""",
    )
    started = []
    with tempfile.TemporaryDirectory() as workdir:

        def start(*, gated: bool):
            path = Path(workdir) / "config.yaml"
            path.write_text(yaml.safe_dump(_commanded(source_pg, gated=gated)))
            url = store_pg.dsn().replace("postgresql://", "postgresql+psycopg://", 1)
            srv = IsolatedServer(
                "freshness_command",
                engine="sqlalchemy",
                config=str(path),
                control_plane="own",
                env={"PROVISA_MATERIALIZE_URL": url, "PROVISA_ENGINE_URL": url},
            )
            started.append(srv)
            srv.start()
            return srv

        try:
            yield start
        finally:
            for srv in started:
                srv.stop_process()


def _version(pg, version: str) -> None:
    _at_source(pg, f"UPDATE versions SET version = '{version}'")


def _unknown(srv) -> str | None:
    """Why the table's page says its freshness is unknown."""
    response = httpx.post(
        f"{srv.base_url}/admin/graphql",
        json={"query": "{ tables { tableName freshnessCommand freshnessUnknown } }"},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=60,
    )
    body = response.json()
    assert "errors" not in body, body
    [orders] = [t for t in body["data"]["tables"] if t["tableName"] == "orders"]
    assert orders["freshnessCommand"] == "orders_version"
    return orders["freshnessUnknown"]


_FIRST = {1: "open", 2: "open"}
_EDITED = {1: "open", 2: "shipped"}


def test_the_schedule_rebuilds_on_a_new_version_and_never_on_a_failure(serve, source_pg, store_pg):
    srv = serve(gated=False)
    _wait(lambda: _copy(store_pg, srv) == _FIRST, "the first copy was never built", srv)
    _wait(lambda: _record(srv)[1] is not None, "the command never verified the copy", srv)
    assert _unknown(srv) is None
    built = _record(srv)[0]

    _version(source_pg, "broken")
    _wait(lambda: _unknown(srv) is not None, "the failure was never shown", srv)
    assert _FAILED in str(_unknown(srv))
    _at_source(source_pg, "UPDATE orders SET status = 'shipped' WHERE id = 2")
    # Asked several times more, and read past its TTL: unknown is not stale, so nothing asks for a
    # build, and a table with no guarantee is answered from the copy it holds.
    for _ in range(4):
        time.sleep(_TTL_S)
        assert _read(srv) == _FIRST
    assert _unknown(srv) is not None
    assert _record(srv)[0] == built
    assert _copy(store_pg, srv) == _FIRST

    _version(source_pg, "v2")
    _wait(lambda: _copy(store_pg, srv) == _EDITED, "the new version rebuilt nothing", srv)
    _wait(lambda: _unknown(srv) is None, "the error stayed after an answer", srv)


def test_a_read_that_waits_on_freshness_is_refused_while_it_is_unknown(serve, source_pg, store_pg):
    srv = serve(gated=True)
    _wait(lambda: _copy(store_pg, srv) == _FIRST, "the first copy was never built", srv)
    assert _read(srv) == _FIRST
    _at_source(source_pg, "UPDATE orders SET status = 'shipped' WHERE id = 2")
    _version(source_pg, "broken")
    _wait(lambda: _unknown(srv) is not None, "the failure was never shown", srv)

    refused: list[dict] = []

    def _refused() -> bool:
        response = httpx.post(
            f"{srv.base_url}/data/sql",
            json={"sql": "SELECT id, status FROM orders ORDER BY id", "role": _ADMIN},
            timeout=120,
        )
        if response.status_code == 503:
            refused.append(response.json())
        return bool(refused)

    _wait(_refused, "a read of unknown freshness was answered", srv)
    assert "query.freshness_unknown" in str(refused[0])
    assert _FAILED in refused[0]["params"]["reason"]

    _version(source_pg, "v2")
    _wait(lambda: _unknown(srv) is None, "the command was not asked again", srv)
    _wait(lambda: _copy(store_pg, srv) == _EDITED, "the new version rebuilt nothing", srv)
    assert _read(srv) == _EDITED
