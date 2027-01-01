# Copyright (c) 2026 Kenneth Stott
# Canary: 7a4f2d18-63ce-4f0b-9c27-51d8e0b3a9f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a hop that names no type, from a node the statement already holds, answers over
HTTP and Bolt what the hop answers where it names its type, for a role that reads the keys masked
as for one that reads them plain, and shows the first no key. Compared as the role reads them, keys
masked to one text pair every node with every other."""

# Requirements: REQ-039, REQ-263, REQ-345, REQ-603

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PLAIN = "plain_reader"
_MASKED = "masked_reader"
_ROLES = [_PLAIN, _MASKED]

# code, name, boss_code, den_code: every key begins with "key-", as no other value does.
_KEY = "key-"
_BEARS = [
    ("key-b1", "ann", None, "key-d1"),
    ("key-b2", "bo", "key-b1", "key-d1"),
    ("key-b3", "cy", "key-b2", "key-d2"),
]
_DENS = [("key-d1", "north"), ("key-d2", "south")]


def _column(name: str) -> dict:
    column: dict = {
        "name": name,
        "data_type": "varchar",
        "visible_to": _ROLES,
        "is_primary_key": name == "code",
    }
    if name != "name":
        column["masks"] = [
            {"to": [_PLAIN], "mask": None},
            {"mask": {"type": "constant", "value": "***"}},
        ]
    return column


def _table(name: str, columns: list[str]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [_column(c) for c in columns],
    }


def _relationship(name: str, column: str, target: str) -> dict:
    return {
        "id": f"bears-{name}",
        "source_table_id": "bears",
        "source_column": column,
        "target_table_id": target,
        "target_column": "code",
        "cardinality": "many-to-one",
        "graphql_alias": name,
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table("bears", ["code", "name", "boss_code", "den_code"]),
                _table("dens", ["code", "name"]),
            ],
            "relationships": [
                _relationship("boss", "boss_code", "bears"),
                _relationship("home", "den_code", "dens"),
            ],
            "roles": [
                {
                    "description": "Test role.",
                    "id": role,
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                }
                for role in _ROLES
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(
                sa.text(
                    "CREATE TABLE public.bears (code text PRIMARY KEY, name text, "
                    "boss_code text, den_code text)"
                )
            )
            conn.execute(sa.text("CREATE TABLE public.dens (code text PRIMARY KEY, name text)"))
            for bear in _BEARS:
                conn.execute(
                    sa.text("INSERT INTO public.bears VALUES (:a, :b, :c, :d)"),
                    dict(zip("abcd", bear)),
                )
            for den in _DENS:
                conn.execute(
                    sa.text("INSERT INTO public.dens VALUES (:a, :b)"), dict(zip("ab", den))
                )
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _http(boot, role: str, statement: str) -> list[dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/cypher",
        data=json.dumps({"query": statement}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode())["rows"]
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"{statement}: {exc.code} {exc.read().decode()}") from exc


def _bolt(boot, role: str, statement: str) -> list[dict]:
    from neo4j import GraphDatabase

    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, "")) as driver:
        with driver.session() as session:
            return [dict(record.items()) for record in session.run(statement)]


_CLIENTS = pytest.mark.parametrize("read", [_http, _bolt], ids=["http", "bolt"])
_NAMES = {name for _, name, *_ in [*_BEARS, *_DENS]}


def _pairs(rows: list[dict]) -> list[tuple]:
    """Each row's two names, of the nodes of the model alone: HTTP with no domain filter reaches
    the system domains' nodes too."""
    return sorted((r["a"], r["c"]) for r in rows if r["c"] in _NAMES)


_BOSSES = [("bo", "ann"), ("cy", "bo")]
_HOMES = [("ann", "north"), ("bo", "north"), ("cy", "south")]
_ASKED = "RETURN a.name AS a, c.name AS c"


@_CLIENTS
@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    "held",
    [
        "MATCH (a:Bears) MATCH (a)-[{}]->(c{})",
        "MATCH (a:Bears)-[:IS_HOME]->(h:Dens) MATCH (a)-[{}]->(c{})",
        "MATCH (a:Bears)-[:IS_HOME*1..2]->(h:Dens) MATCH (a)-[{}]->(c{})",
    ],
    ids=["a match", "a hop", "a walk"],
)
def test_the_untyped_hop_answers_what_the_typed_ones_do(server, held, role, read):
    bosses = _pairs(read(server, role, f"{held.format(':IS_BOSS', ':Bears')} {_ASKED}"))
    homes = _pairs(read(server, role, f"{held.format(':IS_HOME', ':Dens')} {_ASKED}"))
    assert (bosses, homes) == (_BOSSES, _HOMES)
    untyped = _pairs(read(server, role, f"{held.format('', '')} {_ASKED}"))
    assert untyped == sorted([*bosses, *homes])


@_CLIENTS
@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    "held", ["MATCH (a) MATCH (a)-[]->(c)", "MATCH (a) WITH a MATCH (a)-[]->(c)"]
)
def test_the_hop_from_a_node_of_no_label_answers_the_same(server, held, role, read):
    assert _pairs(read(server, role, f"{held} {_ASKED}")) == sorted([*_BOSSES, *_HOMES])


@_CLIENTS
@pytest.mark.parametrize("returned", ["a, r, c", "p", "a.code AS x, c.code AS y"])
def test_the_answer_shows_the_masked_key_alone(server, returned, read):
    statement = f"MATCH (a:Bears) MATCH p = (a)-[r]->(c) RETURN {returned}"

    def shown(role: str) -> str:
        rows = read(server, role, statement)
        assert len(rows) >= len([*_BOSSES, *_HOMES])
        if read is _http:
            return json.dumps(rows)
        from neo4j.graph import Path

        values = [value for row in rows for value in row.values()]
        parts = [
            part
            for value in values
            for part in (
                [*value.nodes, *value.relationships] if isinstance(value, Path) else [value]
            )
        ]
        # A node's repr holds its element id, labels and properties; a relationship's its ends'.
        return repr(parts)

    assert _KEY in shown(_PLAIN)
    assert _KEY not in shown(_MASKED)
