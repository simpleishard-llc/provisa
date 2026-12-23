# Copyright (c) 2026 Kenneth Stott
# Canary: 47d0c1fe-6a35-4b8e-9d27-0e8b5f3c2a16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-2451): the statement log of a registered PostgreSQL source is held by that source.

Two PostgreSQL servers write their statement logs to files. One is registered with its log switched
on: the log is a table of that source, describing it, and no Logs source is made. It grows with the
files and is gone with its source. The other's files are read by a Logs source before its database
is registered; registered later, the log is offered to it, and accepting keeps the table, the rows
of a file that is gone since, and the read position. The Snowflake half of the requirement's
scenario is in tests/unit/test_logs_held.py and the live test_snowflake_query_log_e2e.py."""

# Requirements: REQ-2451

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import httpx
import psycopg
import pytest
import yaml

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

pytest.importorskip("duckdb")

_ADMIN = "org_admin"


@pytest.fixture(scope="module")
def logs():
    with tempfile.TemporaryDirectory() as root:
        yield Path(root).resolve()


def _logged(directory: Path):
    """A PostgreSQL that writes every statement to csv files in ``directory``."""
    directory.mkdir()
    return start_local_postgres(
        settings={
            "logging_collector": "on",
            "log_destination": "csvlog",
            "log_directory": str(directory),
            "log_filename": "pg-%H%M%S.log",
            "log_statement": "all",
        }
    )


@pytest.fixture(scope="module")
def orders(logs):
    pg = _logged(logs / "orders")
    yield pg
    pg.stop()


@pytest.fixture(scope="module")
def billing(logs):
    pg = _logged(logs / "billing")
    yield pg
    pg.stop()


@pytest.fixture(scope="module")
def server(logs):
    from tests.integration.isolated_server import IsolatedServer

    config = {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "Shop"}],
        "roles": [],
        "sources": [],
        "tables": [],
    }
    with tempfile.TemporaryDirectory() as workdir:
        path = Path(workdir) / "config.yaml"
        path.write_text(yaml.safe_dump(config))
        srv = IsolatedServer(
            "source_log",
            engine="duckdb",
            config=str(path),
            control_plane="own",
            materialize_store_url=f"duckdb:///{Path(workdir) / 'materialize.duckdb'}",
            env={"PROVISA_LOGS_ALLOWED_ROOTS": str(logs)},
        )
        try:
            srv.start()
            yield srv
        finally:
            srv.stop_process()


def _admin(srv, document: str, **variables) -> dict:
    response = httpx.post(
        f"{srv.base_url}/admin/graphql",
        json={"query": document, "variables": variables},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=120,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "errors" not in body, f"{body}\n{srv.dump_stderr_debug()[-6000:]}"
    return body["data"]


def _save(srv, kind: str, given: dict) -> dict:
    document = (
        f"mutation($input: SourceInput!) {{ {kind}(input: $input) {{ success message code }} }}"
    )
    return _admin(srv, document, input=given)[kind]


def _pg(source_id: str, pg, log: dict | None = None) -> dict:
    return {
        "id": source_id,
        "type": "postgresql",
        "host": "127.0.0.1",
        "port": pg.port,
        "database": DATABASE,
        "username": ROLE,
        "password": PASSWORD,
        "allowedDomains": ["shop"],
        "mappingJson": json.dumps({} if log is None else {"log": {"query": log}}),
    }


def _tables(srv) -> dict[str, dict]:
    found = _admin(srv, "{ tables { id sourceId domainId schemaName tableName cacheTtl } }")
    return {t["tableName"]: t for t in found["tables"]}


def _held(srv, source_id: str) -> dict:
    response = httpx.get(
        f"{srv.base_url}/admin/logs/held",
        params={"source": source_id},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=60,
    )
    assert response.status_code == 200, response.text
    return response.json()


#: What the server last answered a read, for a wait that ends without what it waits for.
_LAST: list[str] = []


def _marks(srv, table: str) -> list[str]:
    """The marked statements the table ``table`` has, each once for each row of it."""
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": f'SELECT message FROM "{table}"', "role": _ADMIN},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=120,
    )
    _LAST[:] = [response.text[-2500:]]
    if response.status_code != 200:
        return []  # not built yet; the wait says what the server said
    rows = response.json().get("data") or []
    if isinstance(rows, dict):
        rows = next(iter(rows.values()))
    said = [r["message"] or "" for r in rows]
    return sorted(m.split("mark:")[1].split("'")[0] for m in said if "mark:" in m)


def _run(pg, mark: str) -> None:
    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        conn.execute(f"SELECT 'mark:{mark}'")  # pyright: ignore[reportArgumentType]


def _diag(srv) -> str:
    out = [
        f"now {time.time()}",
        f"tables {[t for t in _tables(srv).values() if 'log' in t['tableName'] or 'files' in t['tableName']]}",
    ]
    with psycopg.connect(srv.plane.pg.dsn(srv.plane.name), autocommit=True) as conn:
        found = conn.execute(
            "select table_schema, table_name from information_schema.tables where table_name in "
            "('replica_state','node_state','event_queue','mail_sync_state') or table_name like '%node_state%'"
            " or table_name like '%work%' or table_name like '%event%'"
        ).fetchall()
        for schema, name in found:
            rows = conn.execute(
                f'select row_to_json(t)::text from "{schema}"."{name}" t where t::text like \'%billing%\''  # type: ignore
            ).fetchall()
            out += [f"{schema}.{name}: {len(rows)}"] + [r[0][:900] for r in rows[-6:]]
    return "\n".join(out)


def _wait(condition, what: str, srv) -> None:
    deadline = time.monotonic() + 90
    while not condition():
        assert time.monotonic() < deadline, (
            f"{what}: {_LAST}\nDIAG\n{_diag(srv)}\nEND\n{srv.dump_stderr_debug()[-8000:]}"
        )
        time.sleep(0.5)


def _refreshed_often(srv, table: str) -> None:
    """``table`` checks its log every second, not the minutes a log is given: its check keeps the
    interval it was started with, so the server is restarted."""
    document = (
        "mutation($id: Int!) { updateTableCache(tableId: $id, cacheTtl: 1) { success message } }"
    )
    done = _admin(srv, document, id=_tables(srv)[table]["id"])["updateTableCache"]
    assert done["success"], done
    srv.restart()


def test_a_registered_source_holds_its_own_log(server, orders, logs):
    _run(orders, "first")
    saved = _save(
        server,
        "createSource",
        _pg("orders-pg", orders, {"on": True, "glob": f"{logs}/orders/*.csv"}),
    )
    assert saved["success"], saved
    # Its log is a table of its own, of that source: nothing else was registered for it.
    table = _tables(server)["orders_pg_query_log"]
    assert (table["sourceId"], table["domainId"]) == ("orders-pg", "ops")
    kinds = {s["id"]: s["type"] for s in _admin(server, "{ sources { id type } }")["sources"]}
    assert "logs" not in kinds.values()

    name = table["tableName"]
    _wait(lambda: _marks(server, name) == ["first"], "the log was never read", server)
    _refreshed_often(server, name)
    _run(orders, "second")
    _wait(lambda: _marks(server, name) == ["first", "second"], "the log never grew", server)
    (status,) = _held(server, "orders-pg")["logs"]
    assert (status["kind"], status["table"], status["error"]) == ("query", name, None)
    assert status["read_at"] is not None and status["rows"]

    # The log is switched off where it is held, never deleted beside it.
    refused = _admin(
        server,
        "mutation($id: Int!) { deleteTable(id: $id) { success message code } }",
        id=table["id"],
    )["deleteTable"]
    assert not refused["success"] and refused["code"] == "schema.table_is_a_sources_log", refused

    # Switched off, its rows stay and nothing more is read; on again, it is read on.
    off = {"on": False, "glob": f"{logs}/orders/*.csv"}
    assert _save(server, "updateSource", _pg("orders-pg", orders, off))["success"]
    _run(orders, "third")
    time.sleep(5)
    assert _marks(server, name) == ["first", "second"]
    server.restart()  # its check now starts with the log switched off, and follows it on again
    assert _save(server, "updateSource", _pg("orders-pg", orders, {**off, "on": True}))["success"]
    _wait(
        lambda: _marks(server, name) == ["first", "second", "third"],
        "the log was not read on",
        server,
    )

    # Removed with its source.
    gone = _admin(server, 'mutation { deleteSource(id: "orders-pg") { success message } }')
    assert gone["deleteSource"]["success"], gone
    assert name not in _tables(server)


@pytest.mark.parametrize(
    ("given", "named"),
    [
        ({"logs": [{"name": "a", "glob": "/l", "format": "jsonl"}]}, "logs: "),
        ({"via": "warehouse", "preset": "snowflake", "describes": "warehouse"}, "via: "),
    ],
)
def test_a_logs_source_with_a_list_or_read_via_another_is_refused_by_name(server, given, named):
    refused = _save(
        server,
        "createSource",
        {"id": "many", "type": "logs", "mappingJson": json.dumps(given)},
    )
    assert not refused["success"] and refused["code"] == "schema.logs_invalid"
    assert named in refused["message"] and "switched on at that source" in refused["message"]


def test_a_log_read_before_its_database_was_registered_is_attached_to_it(server, billing, logs):
    _run(billing, "one")
    files = {
        "preset": "postgresql",
        "glob": f"{logs}/billing/*.csv",
        "describes": "billing",
    }
    given = {"id": "billing_files", "type": "logs", "mappingJson": json.dumps(files)}
    given |= {"cacheTtl": 1, "changeSignal": "ttl_probe"}
    assert (saved := _save(server, "createSource", given))["success"], saved
    columns = _admin(
        server,
        '{ availableColumnsMetadata(sourceId: "billing_files", schemaName: "default", '
        'tableName: "billing_files") { name dataType isPrimaryKey } }',
    )["availableColumnsMetadata"]
    registered = _admin(
        server,
        "mutation($input: TableInput!) { registerTable(input: $input) { success message } }",
        input={
            "sourceId": "billing_files",
            "domainId": "shop",
            "schemaName": "default",
            "tableName": "billing_files",
            "columns": [{**c, "visibleTo": [_ADMIN]} for c in columns],
        },
    )["registerTable"]
    assert registered["success"], registered
    before = _tables(server)["billing_files"]
    _wait(lambda: _marks(server, "billing_files") == ["one"], "the files were never read", server)
    # The server's log moves to a new file, and the one read is removed: its rows are kept.
    read = sorted((logs / "billing").glob("*.csv"))
    time.sleep(1.1)  # the next file is named for its second
    with psycopg.connect(billing.dsn(), autocommit=True) as conn:
        conn.execute("SELECT pg_rotate_logfile()")
    _wait(lambda: len(list((logs / "billing").glob("*.csv"))) > len(read), "no new file", server)
    _run(billing, "two")
    _wait(
        lambda: _marks(server, "billing_files") == ["one", "two"], "the second was not read", server
    )
    for path in read:
        path.unlink()

    assert _save(server, "createSource", _pg("billing", billing))["success"]
    assert _held(server, "billing") == {
        "logs": [],
        "offers": [{"logs_source": "billing_files", "kind": "query"}],
    }
    done = _admin(
        server,
        'mutation { attachLog(sourceId: "billing", logsSourceId: "billing_files") '
        "{ success message code } }",
    )["attachLog"]
    assert done["success"], f"{done}\n{server.dump_stderr_debug()[-6000:]}"

    after = _tables(server)["billing_files"]
    assert (after["id"], after["domainId"]) == (before["id"], "shop")
    assert after["sourceId"] == "billing"
    sources = {s["id"] for s in _admin(server, "{ sources { id } }")["sources"]}
    assert "billing" in sources and "billing_files" not in sources
    held = _held(server, "billing")
    assert [h["table"] for h in held["logs"]] == ["billing_files"] and held["offers"] == []
    # The rows of the file that is gone are there, and what is read next is only what is new.
    _wait(
        lambda: _marks(server, "billing_files") == ["one", "two"], "the rows were not kept", server
    )
    _run(billing, "three")
    _wait(
        lambda: _marks(server, "billing_files") == ["one", "three", "two"],
        "the attached log was not read on",
        server,
    )
