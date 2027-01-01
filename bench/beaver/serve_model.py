# Copyright (c) 2026 Kenneth Stott
# Canary: 0ee7c2fa-0c0c-4b6a-bb12-11d8cb209a2a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""Builds one arm's model of one database in an isolated Provisa, then runs a command beside it.

    python serve_model.py --dataset dw --arm derived --record build.json -- <command>

The command finds the MCP address in PROVISA_MCP_URL; the server stops when it ends. The build reads
the database alone (PROTOCOL.md). It prints and records counts only: the dataset is behind a
sign-in, so no name or value of it goes to a public log.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import pymysql
import yaml

sys.path.insert(0, str(Path(__file__).parents[2]))

ROLE = "org_admin"
HEADERS = {"X-Provisa-Role": ROLE}
ARMS = ("derived", "assisted")
INSTALL_CONFIG = Path(__file__).parents[2] / "config" / "provisa-install.yaml"


def accepted(proposal: dict[str, Any], threshold: float) -> bool:
    """Whether the build accepts a proposal: the discover dialog's own rule for one that starts
    selected, except that a join found by its values alone counts too. The dialog leaves those for
    a person to tick, and with no declared keys and no AI they are all there is."""
    return (
        proposal["acceptable"]
        and not proposal["needs_columns"]
        and proposal["reason"] in (None, "below_threshold")
        and proposal["check"] == "passed"
        and not proposal["likely_coincidence"]
        and proposal["score"] is not None
        and proposal["score"] >= threshold
    )


def tables_of(connect: dict[str, Any]) -> dict[str, list[str]]:
    """Each base table of the database with its columns in order."""
    found: dict[str, list[str]] = {}
    with pymysql.connect(**connect) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT c.table_name, c.column_name FROM information_schema.columns c "
            "JOIN information_schema.tables t USING (table_schema, table_name) "
            "WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE' "
            "ORDER BY c.table_name, c.ordinal_position",
            (connect["database"],),
        )
        for table, column in cur.fetchall():
            found.setdefault(table, []).append(column)
    return found


def declared_keys(connect: dict[str, Any]) -> dict[str, int]:
    with pymysql.connect(**connect) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT constraint_type, COUNT(*) FROM information_schema.table_constraints "
            "WHERE table_schema = %s GROUP BY constraint_type",
            (connect["database"],),
        )
        return {kind: int(n) for kind, n in cur.fetchall()}


class Api:
    def __init__(self, base_url: str) -> None:
        self._http = httpx.Client(base_url=base_url, headers=HEADERS, timeout=None)

    def call(self, method: str, path: str, body: dict | None = None) -> Any:
        resp = self._http.request(method, path, json=body)
        if resp.status_code != 200:
            raise RuntimeError(f"{method} {path.split('?')[0]}: HTTP {resp.status_code}")
        return resp.json()

    def mutate(self, field: str, input_type: str, value: dict) -> None:
        query = f"mutation($v: {input_type}!) {{ {field}(input: $v) {{ success message }} }}"
        body = self.call("POST", "/admin/graphql", {"query": query, "variables": {"v": value}})
        if "errors" in body or not body["data"][field]["success"]:
            # Its reason names tables, so it goes no further than the runner's own log (trial.sh).
            raise RuntimeError(f"{field} was refused: {json.dumps(body)[:2000]}")


def build(api: Api, dataset: str, arm: str, connect: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    tables = tables_of(connect)
    record: dict[str, Any] = {
        "dataset": dataset,
        "arm": arm,
        "tables": len(tables),
        "columns": sum(map(len, tables.values())),
        "declared_keys": declared_keys(connect),
    }
    api.mutate("createDomain", "DomainInput", {"id": dataset, "description": ""})
    api.mutate(
        "createSource",
        "SourceInput",
        {
            "id": dataset,
            "type": "mysql",
            "host": connect["host"],
            "port": connect["port"],
            "database": connect["database"],
            "username": connect["user"],
            "password": connect["password"],
            # DuckDB does not read MySQL in place, so its tables are served from copies, and a copy
            # is registered only with a refresh time. The data never changes: a day outlasts a run.
            "cacheTtl": 86400,
        },
    )
    for table, columns in tables.items():
        api.mutate(
            "registerTable",
            "TableInput",
            {
                "sourceId": dataset,
                "domainId": dataset,
                "schemaName": connect["database"],
                "tableName": table,
                "columns": [{"name": c, "visibleTo": [ROLE]} for c in columns],
            },
        )
    record["registered_s"] = round(time.monotonic() - started)

    settings = api.call("GET", "/admin/discover/settings")["defaults"]
    values = settings["key_values"]
    scope = {
        "kinds": ["foreign_keys", "key_names", "key_values"]
        + (["semantics"] if arm == "assisted" else []),
        "source_domains": [dataset],
        "threshold": settings["threshold"],
        "samples_per_column": settings["samples_per_column"],
        "measure_cutoff": values["cutoff"],
        "sample_size": values["sample_size"],
        "contained_at": values["contained_at"],
        "shared_ceiling": values["shared_ceiling"],
    }
    run = api.call("POST", "/admin/discover/runs", scope)["run"]
    while run["status"] == "running":
        time.sleep(5)
        run = api.call("GET", f"/admin/discover/runs/{run['id']}")["run"]
    if run["status"] != "done":
        raise RuntimeError(f"discovery ended {run['status']}")
    proposals = api.call("GET", f"/admin/discover/runs/{run['id']}/proposals")["proposals"]
    chosen = [{"id": p["id"]} for p in proposals if accepted(p, settings["threshold"])]
    results = (
        api.call("POST", f"/admin/discover/runs/{run['id']}/apply", {"accept": chosen})["results"]
        if chosen
        else []
    )
    record["joins"] = {
        "proposed": len(proposals),
        "likely_coincidence": sum(p["likely_coincidence"] for p in proposals),
        "accepted": sum(r["ok"] for r in results),
        "refused": sum(not r["ok"] for r in results),
    }
    record["joined_s"] = round(time.monotonic() - started)

    if arm == "assisted":
        record["definitions"] = api.call("POST", "/admin/glossary/definitions/generate")[
            "generated"
        ]
        # Approving a term can ground others, which may then be approved: until none is left.
        record["approved"] = 0
        while ready := api.call("GET", "/admin/glossary/approvable"):
            ids = [t["term_id"] for t in ready]
            api.call("POST", "/admin/glossary/approve", {"term_ids": ids})
            record["approved"] += len(ids)
    record["built_s"] = round(time.monotonic() - started)
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, help="the MySQL database BEAVER reads for it")
    parser.add_argument("--arm", choices=ARMS, required=True)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command to run beside the server is needed after --")

    home = tempfile.mkdtemp(prefix="beaver-trial-")
    # Set before Provisa is imported, for this process, which lays out the control plane, and the
    # server it starts. The keyring is the test suite's: a CI runner has none. A home of its own, or
    # a run on a person's machine would use their ~/.provisa.
    os.environ["PYTHON_KEYRING_BACKEND"] = "tests._memory_keyring.MemoryKeyring"
    os.environ["PROVISA_DATA_DIR"] = os.environ["PROVISA_HOME"] = home

    from tests.integration.isolated_server import IsolatedServer, free_port

    connect = {
        "host": os.environ["MYSQL_HOST"],
        "port": int(os.environ["MYSQL_PORT"]),
        "user": os.environ["MYSQL_USER"],
        "password": os.environ["MYSQL_PASSWORD"],
        "database": args.dataset,
    }
    mcp_port = free_port()
    config = Path(home) / "config.yaml"
    empty = {"naming": {"domain_prefix": False, "rules": []}, "domains": [], "roles": []}
    empty |= {"sources": [], "tables": [], "relationships": []}
    # The agent's search_catalog needs an embedding model: the one every install registers, which
    # runs on this machine with no key. It ranks what a search finds and builds nothing.
    shipped = yaml.safe_load(INSTALL_CONFIG.read_text())
    empty["vector_models"] = shipped["vector_models"]
    config.write_text(yaml.safe_dump({"auth": {"provider": "none"}, **empty}))
    server = IsolatedServer(
        f"beaver_{args.dataset}_{args.arm}",
        engine="duckdb",
        config=str(config),
        control_plane="own",
        # The derived model is built with no AI: its server is given no key to call one with.
        # MCP answers on this machine alone, where a caller needs no token.
        env={"PROVISA_MCP_PORT": str(mcp_port), "PROVISA_MCP_HOST": "127.0.0.1"}
        | ({"ANTHROPIC_API_KEY": "", "OPENROUTER_API_KEY": ""} if args.arm == "derived" else {}),
    )
    server.start()
    try:
        record = build(Api(server.base_url), args.dataset, args.arm, connect)
        args.record.write_text(json.dumps(record, indent=2))
        print(json.dumps(record))
        url = f"http://127.0.0.1:{mcp_port}/mcp"
        return subprocess.run(command, env={**os.environ, "PROVISA_MCP_URL": url}).returncode
    finally:
        server.stop_process()
        shutil.rmtree(home)


if __name__ == "__main__":
    sys.exit(main())
