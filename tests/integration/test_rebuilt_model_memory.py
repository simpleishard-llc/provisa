# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5d0f6a7e-3c0b-4b1f-9c55-8e8a1b0f7d26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A model rebuilt in place leaves nothing of the one it replaced in the process (REQ-2149).

A kept plan holds the surface it was made from, and with it that surface's whole model. An
ordinary server's model is rebuilt by every save of it, so a server whose callers send statements
it has not seen before kept the models of its last saves, each whole, until 4,096 newer plans had
pushed theirs out.

One server serves three hundred tables. Its model is changed thirty times, and between the changes
it answers statements it has not seen before in SQL, GraphQL and Cypher."""

# Requirements: REQ-2149, REQ-2404

from __future__ import annotations

import sqlite3
import string
import time

import httpx
import psutil
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_TABLES = 300
_REBUILDS = 30
#: How long the work a build leaves for after its answer may take to let go of the model before.
_SETTLED_S = 60

_LETTERS = string.ascii_lowercase
_COLUMNS = ["id", *(f"c{letter}" for letter in _LETTERS[:9])]


def _table(number: int) -> str:
    """A name every surface gives the table as it is, but for a Cypher label's capital."""
    number %= _TABLES
    return f"part{_LETTERS[number // 26]}{_LETTERS[number % 26]}"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("rebuilt_model_memory")
    path = work / "parts.sqlite"
    with sqlite3.connect(path) as db:
        for t in range(_TABLES):
            named = ", ".join(f"{c} INTEGER" for c in _COLUMNS)
            db.execute(f"CREATE TABLE {_table(t)} ({named})")
            db.execute(f"INSERT INTO {_table(t)} VALUES ({', '.join('1' for _ in _COLUMNS)})")
    db.close()
    config = work / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "federation_engine": "duckdb",
                "auth": {
                    "provider": "none",
                    "assignments_source": "provisa",
                    "default_assignments": [{"domain_id": "*", "role_id": "org_admin"}],
                },
                "naming": {"domain_prefix": False, "rules": []},
                "cache": {"enabled": False},
                "domains": [{"id": "lot", "description": "parts"}],
                "roles": [],
                "sources": [{"id": "parts", "type": "sqlite", "path": str(path)}],
                "tables": [
                    {
                        "source_id": "parts",
                        "table": _table(t),
                        "schema": "default",
                        "domain_id": "lot",
                        "columns": [
                            {
                                "name": c,
                                "data_type": "integer",
                                "is_primary_key": c == "id",
                                "visible_to": ["org_admin"],
                            }
                            for c in _COLUMNS
                        ],
                    }
                    for t in range(_TABLES)
                ],
            }
        )
    )
    srv = IsolatedServer(
        "rebuiltmemorye2e",
        engine="duckdb",
        config=str(config),
        control_plane="own",
        env={
            "PROVISA_DATA_DIR": str(work / "data"),
            "PROVISA_LEAK_PROBE": "1",
            # The tables declare no foreign key, and looking for one reads every table of the
            # source once for each of them (#428): 90,000 reads, which outlast the start's limit.
            "PROVISA_AUTO_TRACK_FK": "false",
        },
    )
    srv.start()
    try:
        yield srv
    finally:
        srv.stop_process()


def _post(server, path: str, body: dict) -> dict:
    answer = httpx.post(f"{server.base_url}{path}", json=body, timeout=180)
    assert answer.status_code == 200, (path, answer.text)
    said = answer.json()
    assert not (isinstance(said, dict) and said.get("errors")), (path, said)
    return said


def _read(server, change: int) -> list[float]:
    """Thirty statements the server has not seen, over ten tables; each one's seconds."""
    took = []
    for n in range(10):
        table, value = _table(change * 10 + n), change * 1000 + n
        for path, body in (
            (
                "/data/sql",
                {"sql": f"SELECT id, ca FROM lot.{table} WHERE cb <> {value}", "role": "org_admin"},
            ),
            (
                "/data/graphql",
                {"query": f"{{ {table}(where: {{cb: {{lt: {value + 2}}}}}) {{ id ca }} }}"},
            ),
            (
                "/data/cypher",
                {
                    "query": f"MATCH (p:{table.capitalize()}) WHERE p.cb <> {value} RETURN p.id AS id"
                },
            ),
        ):
            began = time.monotonic()
            _post(server, path, body)
            took.append(time.monotonic() - began)
    return took


def _change(server, change: int) -> None:
    said = _post(
        server,
        "/admin/graphql",
        {
            "query": f'mutation {{ createDomain(input: {{id: "added{change}", '
            'description: "added"}) { success message } }'
        },
    )
    assert said["data"]["createDomain"]["success"], said


def _probe(server) -> dict:
    answer = httpx.get(
        f"{server.base_url}/debug/leak-probe", params={"runtimes": "true"}, timeout=600
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def _objects(server, step: str) -> dict:
    """``mark`` the objects there are now, or answer the ones ``grown`` since: by type, and what
    holds a sample of them (leak_probe._grown)."""
    answer = httpx.get(f"{server.base_url}/debug/leak-probe", params={"objects": step}, timeout=600)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _maps(server) -> dict:
    """Each process-wide and org-kept map's size (leak_probe, without ``runtimes``)."""
    answer = httpx.get(f"{server.base_url}/debug/leak-probe", timeout=600)
    assert answer.status_code == 200, answer.text
    said = answer.json()
    return {"org_maps": said["org_maps"], "maps": said["maps"]}


def _settled(server) -> dict:
    """The process once the work after the last change is done with the model before it, or what it
    still holds when that takes too long."""
    deadline = time.monotonic() + _SETTLED_S
    while True:
        held = _probe(server)
        if not held["old_models"] or time.monotonic() > deadline:
            return held
        time.sleep(2)


def test_thirty_rebuilds_leave_no_old_model_and_no_growth(server, capsys):
    def say(*lines: str) -> None:
        with capsys.disabled():  # a passing run states its figures too
            print(*lines, sep="\n    ", flush=True)

    process = psutil.Process(server._proc.pid)
    _change(server, 0)
    _read(server, 0)
    first = _settled(server)
    say(f"before: {process.memory_info().rss // 2**20} MiB, {first['objects']} objects")
    maps_before = _maps(server)
    _objects(server, "mark")
    for change in range(1, _REBUILDS + 1):
        began = time.monotonic()
        _change(server, change)
        rebuilt = time.monotonic() - began
        took = sorted(_read(server, change))
        held = _probe(server)
        say(
            f"rebuild {change}: {process.memory_info().rss // 2**20} MiB, "
            f"{held['objects']} objects, {held['old_models']} old models, "
            f"a collection {held['collection_s']:.2f}s, the save {rebuilt:.2f}s, "
            f"a new statement {took[len(took) // 2]:.3f}s, the slowest {took[-1]:.3f}s"
        )
        if change == 5:  # DIAGNOSTIC (rebuild-growth-found): growth from rebuild 5 to 10
            maps_before = _maps(server)
            _objects(server, "mark")
        if change == 10:
            grown = _objects(server, "grown")
            say("new 5..10, by type:", *(f"{n} {t}" for t, n in grown["types"].items()))
            say("new 5..10, held by:", *(f"{n} {h}" for h, n in grown["held_by"].items()))
            maps_after = _maps(server)
            say(
                "maps that grew 5..10:",
                *(
                    f"{group}.{name}: {maps_before[group].get(name)} -> {size}"
                    for group in ("org_maps", "maps")
                    for name, size in maps_after[group].items()
                    if size != maps_before[group].get(name)
                ),
            )
            _objects(server, "mark")
    last = _settled(server)
    say(f"after: {process.memory_info().rss // 2**20} MiB, {last['objects']} objects")
    say("the oldest model is held by:", *last["oldest_model_held_by"])
    grown = _objects(server, "grown")
    say("new since before, by type:", *(f"{n} {t}" for t, n in grown["types"].items()))
    say("new since before, held by:", *(f"{n} {h}" for h, n in grown["held_by"].items()))
    maps_after = _maps(server)
    say(
        "maps that grew:",
        *(
            f"{group}.{name}: {maps_before[group].get(name)} -> {size}"
            for group in ("org_maps", "maps")
            for name, size in maps_after[group].items()
            if size != maps_before[group].get(name)
        ),
    )
    assert last["old_models"] == 0, last["oldest_model_held_by"]
    assert last["objects"] < first["objects"] * 1.10, (first["objects"], last["objects"])
