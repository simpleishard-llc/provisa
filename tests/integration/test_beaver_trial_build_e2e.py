# Copyright (c) 2026 Kenneth Stott
# Canary: 24b0e342-96c9-4516-8f08-e72392af70a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Integration: the BEAVER trial's model is built from a made-up MySQL database, as beaver-trial.yml
builds it from the gated one. bench/beaver/serve_model.py runs with nothing but the connection
settings that workflow sets, finds the join the values show where no key is declared, and serves the
model over MCP to the command it is given, whose five lookup tools are the trial's."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pymysql
import pytest
import yaml

# requires_vector: the catalog search ranks with a local embedding model, in that lane.
pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_mysql,
    pytest.mark.requires_vector,
]

REPO = Path(__file__).resolve().parents[2]
DATABASE = "beaver_made_up"
#: No key is declared between these: ``site`` holds the codes ``place`` lists, and nothing in either
#: name says so. ``order`` is a reserved word, ``nothing_yet`` is empty, and ``odd`` has no key at all.
_LAYOUT = [
    "CREATE TABLE place (code VARCHAR(36) PRIMARY KEY, title VARCHAR(80), opened DATETIME)",
    "CREATE TABLE visit (id INT PRIMARY KEY, site VARCHAR(36), `order` INT, deleted TINYINT(1))",
    "CREATE TABLE nothing_yet (id INT PRIMARY KEY, note MEDIUMTEXT)",
    "CREATE TABLE odd (body LONGTEXT, extra JSON, kind ENUM('a', 'b'), raw_bytes BLOB)",
]
#: The lookup tools bench/beaver/claudecode-provisa.patch lets an agent call, called as it would.
_ASK = """
import asyncio, json, os
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main():
    async with streamablehttp_client(os.environ["PROVISA_MCP_URL"]) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            offered = {t.name for t in (await session.list_tools()).tools}
            said = {"offered": sorted(offered)}
            for name, args in json.loads(os.environ["ASKED"]):
                answer = await session.call_tool(name, args)
                assert not answer.isError, (name, answer.content)
                said[name] = " ".join(c.text for c in answer.content)
            print("SAID " + json.dumps(said))

asyncio.run(main())
"""


@pytest.fixture
def made_up() -> Iterator[dict[str, str]]:
    held = {
        "MYSQL_HOST": "127.0.0.1",
        "MYSQL_PORT": os.environ["MYSQL_PORT"],
        "MYSQL_USER": "root",
        "MYSQL_PASSWORD": "provisa",
    }
    with (
        pymysql.connect(
            host=held["MYSQL_HOST"],
            port=int(held["MYSQL_PORT"]),
            user=held["MYSQL_USER"],
            password=held["MYSQL_PASSWORD"],
            autocommit=True,
        ) as conn,
        conn.cursor() as cur,
    ):
        cur.execute(f"DROP DATABASE IF EXISTS {DATABASE}")
        cur.execute(f"CREATE DATABASE {DATABASE}")
        try:
            cur.execute(f"USE {DATABASE}")
            for statement in _LAYOUT:
                cur.execute(statement)
            codes = [f"7f3a{n:04d}-made-up" for n in range(120)]
            cur.executemany(
                "INSERT INTO place VALUES (%s, %s, '2026-01-02 03:04:05')",
                [(code, f"Place {n}") for n, code in enumerate(codes)],
            )
            cur.executemany(
                "INSERT INTO visit VALUES (%s, %s, %s, 0)",
                [(n, codes[n * 7 % 120], n % 3) for n in range(600)],
            )
            cur.execute("INSERT INTO odd VALUES ('text', '{\"a\": 1}', 'a', x'00ff')")
            yield held
        finally:
            cur.execute(f"DROP DATABASE IF EXISTS {DATABASE}")


def test_the_derived_model_is_built_and_served(made_up: dict[str, str], tmp_path: Path) -> None:
    record = tmp_path / "derived.json"
    asked = [
        ["list_schemas", {}],
        ["search_catalog", {"query": "visit"}],
        ["describe_table", {"schema": DATABASE, "table": "visit"}],
    ]
    # The runner's environment, not this session's: only what beaver-trial.yml sets.
    env = {name: os.environ[name] for name in ("PATH", "HOME")}
    env |= {name: os.environ[name] for name in ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD")}
    env |= made_up | {"ASKED": json.dumps(asked)}
    ran = subprocess.run(
        [sys.executable, "bench/beaver/serve_model.py", "--dataset", DATABASE, "--arm", "derived"]
        + ["--record", str(record), "--", sys.executable, "-c", _ASK],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    )
    assert ran.returncode == 0, ran.stdout[-2000:] + ran.stderr[-6000:]

    built = json.loads(record.read_text())
    assert (built["tables"], built["columns"]) == (4, 13)
    assert "FOREIGN KEY" not in built["declared_keys"]
    assert built["joins"]["accepted"] >= 1, built
    assert built["joins"]["refused"] == 0, built

    said = json.loads(ran.stdout.split("SAID ", 1)[1].splitlines()[0])
    assert {
        "list_schemas",
        "list_tables",
        "describe_table",
        "search_catalog",
        "search_terms",
    } <= set(said["offered"])
    assert DATABASE in said["list_schemas"]
    assert "visit" in said["search_catalog"]
    # The join only the values show, as an agent is told it.
    assert "place" in said["describe_table"], said["describe_table"]


def test_the_trial_starts_the_postgresql_the_product_ships() -> None:
    shipped = yaml.safe_load((REPO / "docker-compose.core.yml").read_text())
    image = shipped["services"]["postgres"]["image"]
    assert f'-p "$PG_PORT:5432" {image}\n' in (REPO / "bench/beaver/trial.sh").read_text()
