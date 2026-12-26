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

One server serves three hundred tables. Its model is changed twenty times, and between the changes
it answers statements it has not seen before in SQL, GraphQL and Cypher. What it holds is first
read after one change and its statements: a model's first build leaves parts to be made when first
read, which every later model has, and counted from before them they read as growth."""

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
_REBUILDS = 20  # 30 took 848 s of the lane's 900 s bound
#: How long the model before may be held once the last change's build and its work are done.
_SETTLED_S = 60
#: How long those may take: two changes close together are two builds (15 s each) and the pass of
#: each, whose warm-up is held to a quarter of the loop, 27 and 39 s (run 51782068891).
_MADE_S = 180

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


def _counted(server) -> dict[str, int]:
    """How many objects of each type the process holds (leak_probe)."""
    answer = httpx.get(
        f"{server.base_url}/debug/leak-probe", params={"objects": "count"}, timeout=600
    )
    assert answer.status_code == 200, answer.text
    return answer.json()["types"]


def _settled(server) -> dict:
    """The process once the work after the last change is done with the model before it, and has
    made what the model in force is given after the answer (its role surfaces' warm-up). Never what
    it holds before that: one count taken before that work ended and one after it read the same
    model as 15% grown (runs 50058515914, 51782068891)."""
    made_by = time.monotonic() + _MADE_S
    settled_by = None
    while True:
        held = _probe(server)
        now = time.monotonic()
        if held["builds_due"] or held["after_answer_passes"]:
            assert now < made_by, (held["builds_due"], held["after_answer_passes"])
        elif not held["old_models"]:
            return held
        else:
            settled_by = settled_by or now + _SETTLED_S
            assert now < settled_by, held["oldest_model_held_by"]
        time.sleep(2)


def test_twenty_rebuilds_leave_no_old_model_and_no_growth(server, capsys):
    def say(*lines: str) -> None:
        with capsys.disabled():  # a passing run states its figures too
            print(*lines, sep="\n    ", flush=True)

    process = psutil.Process(server._proc.pid)
    for warm_up in (0, 1):
        _change(server, warm_up)
        _read(server, warm_up)
    first = _settled(server)
    say(f"before: {process.memory_info().rss // 2**20} MiB, {first['objects']} objects")
    counted = _counted(server)
    for change in range(2, _REBUILDS + 2):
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
    last = _settled(server)
    say(f"after: {process.memory_info().rss // 2**20} MiB, {last['objects']} objects")
    say("the oldest model is held by:", *last["oldest_model_held_by"])
    assert last["old_models"] == 0, last["oldest_model_held_by"]
    grew = {t: n - counted.get(t, 0) for t, n in _counted(server).items()}
    grown = sorted(((n, t) for t, n in grew.items() if n > 0), reverse=True)[:20]
    say("grew since before, by type:", *(f"{n} {t}" for n, t in grown))
    assert last["objects"] < first["objects"] * 1.10, (first["objects"], last["objects"], grown)
