# Copyright (c) 2026 Kenneth Stott
# Canary: 83ba76f1-13ce-420c-9403-2de4dbf63e52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: hops and walks over a model answer as Neo4j does, over HTTP and Bolt, for a role
that sees every row and for one that does not (REQ-345, REQ-348, REQ-603, REQ-2176).

Ann owns Rex and reports to Bo, who owns Mia; Cy owns Rex and reports to Ann. The restricted role
reads no row of Mia's.
"""

# Requirements: REQ-345, REQ-348, REQ-603, REQ-2176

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
_FULL, _RESTRICTED = "walk_reader", "walk_restricted"


def _table(name: str, *columns: tuple[str, str]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": c,
                "data_type": t,
                "visible_to": [_FULL, _RESTRICTED],
                "is_primary_key": c == "id",
            }
            for c, t in columns
        ],
    }


def _related(alias: str, column: str, target: str) -> dict:
    return {
        "id": f"people-{alias}",
        "source_table_id": "people",
        "source_column": column,
        "target_table_id": target,
        "target_column": "id",
        "cardinality": "many-to-one",
        "graphql_alias": alias,
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        per_worker_http=True,
        extra_config={
            "tables": [
                _table(
                    "people",
                    ("id", "integer"),
                    ("name", "varchar"),
                    ("pet_id", "integer"),
                    ("boss_id", "integer"),
                ),
                _table("pets", ("id", "integer"), ("name", "varchar")),
            ],
            "relationships": [
                _related("pet", "pet_id", "pets"),
                _related("boss", "boss_id", "people"),
            ],
            "roles": [
                {
                    "description": "Test role.",
                    "id": role,
                    "capabilities": capabilities,
                    "domain_access": ["sales"],
                }
                for role, capabilities in (
                    (_FULL, ["query_development", "full_results"]),
                    (_RESTRICTED, ["query_development"]),
                )
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "pets",
                    "role_id": _RESTRICTED,
                    "filter": "name <> 'Mia'",
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for statement in (
                "CREATE TABLE public.people "
                "(id integer PRIMARY KEY, name text, pet_id integer, boss_id integer)",
                "INSERT INTO public.people VALUES "
                "(1, 'Ann', 1, 2), (2, 'Bo', 2, NULL), (3, 'Cy', 1, 1)",
                "CREATE TABLE public.pets (id integer PRIMARY KEY, name text)",
                "INSERT INTO public.pets VALUES (1, 'Rex'), (2, 'Mia')",
            ):
                conn.execute(sa.text(statement))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _call(boot, method: str, path: str, role: str, body: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role, "Connection": "close"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _http(boot, role: str, statement: str) -> list[dict]:
    status, read = _call(boot, "POST", "/data/cypher", role, {"query": statement})
    return read["rows"] if status == 200 else [{"refused": read["detail"]}]


def _bolt(boot, role: str, statement: str) -> list[dict]:
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError

    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, "")) as driver:
        with driver.session() as session:
            try:
                return [dict(record) for record in session.run(statement)]
            except Neo4jError as refused:
                return [{"refused": str(refused)}]


_REX, _BOSS = [("Ann", "Rex"), ("Cy", "Rex"), ("Cy", "Rex")], [("Ann", "Bo"), ("Cy", "Ann")]
_MIA = [("Ann", "Mia"), ("Bo", "Mia")]
_WITH = "MATCH (z:People)-[:IS_BOSS]->(g) WITH g AS h"

#: Each read: its rows for a role that sees Mia, and for one that does not.
_READS: dict[str, tuple[list[tuple], list[tuple]]] = {
    # A walk over several relationship types, to a label or to an end no label names.
    "MATCH (z:People)-[*1..2]->(g:Pets) RETURN z.name AS z, g.name AS g": (_REX + _MIA, _REX),
    "MATCH (z:People)-[*1..2]->(g) RETURN z.name AS z, g.name AS g": (
        [*_REX, *_MIA, *_BOSS, ("Cy", "Bo")],
        [*_REX, *_BOSS, ("Cy", "Bo")],
    ),
    "MATCH (z:People) WITH z MATCH (z)-[*1..2]->(g) RETURN z.name AS z, g.name AS g": (
        [*_REX, *_MIA, *_BOSS, ("Cy", "Bo")],
        [*_REX, *_BOSS, ("Cy", "Bo")],
    ),
    "MATCH (z:People)-[*1..2]-(g:Pets) RETURN z.name AS z, g.name AS g": (
        [*_REX, *_MIA, ("Ann", "Rex"), ("Bo", "Rex")],
        [*_REX, ("Ann", "Rex"), ("Bo", "Rex")],
    ),
    "MATCH (z:People), (g:Pets) MATCH (z)-[*1..2]->(g) RETURN z.name AS z, g.name AS g": (
        _REX + _MIA,
        _REX,
    ),
    "MATCH (z:People) RETURN z.name AS z, size([(z)-[*1..2]->(g:Pets) | g.name]) AS n": (
        [("Ann", 2), ("Bo", 1), ("Cy", 2)],
        [("Ann", 1), ("Bo", 0), ("Cy", 2)],
    ),
    # With no greatest number of hops: Cy-Ann-Bo-Mia too.
    "MATCH (z:People)-[*]->(g:Pets) RETURN z.name AS z, g.name AS g": (
        [*_REX, *_MIA, ("Cy", "Mia")],
        _REX,
    ),
    # The relationships a walk took.
    "MATCH (z:People)-[r*1..2]->(g:Pets) RETURN z.name AS z, size(r) AS n": (
        [("Ann", 1), ("Ann", 2), ("Bo", 1), ("Cy", 1), ("Cy", 2)],
        [("Ann", 1), ("Cy", 1), ("Cy", 2)],
    ),
    "MATCH (z:People)-[r*2..2]-(g:Pets) RETURN z.name AS z, [x IN r | type(x)] AS t": (
        [(name, ["IS_BOSS", "IS_PET"]) for name in ("Ann", "Ann", "Bo", "Cy")],
        [(name, ["IS_BOSS", "IS_PET"]) for name in ("Ann", "Bo", "Cy")],
    ),
    # A type the label has none of.
    "MATCH (z:Pets)-[:IS_BOSS]->(g) RETURN z.name AS z, g.name AS g": ([], []),
    "MATCH (z:Pets)-[:IS_BOSS]->(g:People) RETURN z.name AS z, g.name AS g": ([], []),
    "MATCH (z:Pets) RETURN z.name AS z, [(z)-[:IS_BOSS]->(g) | g.name] AS g": (
        [("Mia", []), ("Rex", [])],
        [("Rex", [])],
    ),
    "MATCH (z:Pets) WHERE EXISTS { (z)-[:IS_BOSS]->() } RETURN z.name AS z": ([], []),
    # The id of a node wherever it is read.
    f"{_WITH} RETURN h._id AS i, h.name AS n": ([(1, "Ann"), (2, "Bo")], [(1, "Ann"), (2, "Bo")]),
    "MATCH (z:People {name: 'Cy'})-[x]->(g) RETURN z._id AS z, g._id AS g, g.name AS n": (
        [(3, 1, "Ann"), (3, 1, "Rex")],
        [(3, 1, "Ann"), (3, 1, "Rex")],
    ),
}
#: Beside a label the session gives Ann.
_LABELLED: dict[str, tuple[list[tuple], list[tuple]]] = {
    "MATCH (z:People:Star) RETURN z.name AS z": ([("Ann",)], [("Ann",)]),
    "MATCH (z:People) WHERE z:Star RETURN z.name AS z": ([("Ann",)], [("Ann",)]),
    "MATCH (z) WHERE z:Star RETURN z.name AS z": ([("Ann",)], [("Ann",)]),
    "MATCH (z:People:Star)-[x]->(g) RETURN z.name AS z, g.name AS g": (
        [("Ann", "Bo"), ("Ann", "Rex")],
        [("Ann", "Bo"), ("Ann", "Rex")],
    ),
    "MATCH (z:People) RETURN z.name AS z, 'Star' IN labels(z) AS s": (
        [("Ann", True), ("Bo", False), ("Cy", False)],
        [("Ann", True), ("Bo", False), ("Cy", False)],
    ),
    "MATCH (z:People)-[*1..2]->(g:Pets) RETURN z.name AS z, g.name AS g": (_REX + _MIA, _REX),
}


@pytest.mark.parametrize("role", [_FULL, _RESTRICTED])
@pytest.mark.parametrize("read", [_http, _bolt], ids=["http", "bolt"])
def test_hops_and_walks_answer_as_neo4j_does(server, read, role):
    # Every statement is read, so one answered wrong says nothing less of the others; a refusal is
    # the row it is told by.
    wrong = {}
    try:
        for reads, first in (
            (_READS, None),
            (_LABELLED, "MATCH (z:People {name: 'Ann'}) SET z:Star"),
        ):
            if first is not None:
                read(server, role, first)
            for statement, (whole, seen) in reads.items():
                rows = sorted(repr(tuple(r.values())) for r in read(server, role, statement))
                if rows != sorted(map(repr, whole if role == _FULL else seen)):
                    wrong[statement] = rows
    finally:
        assert _call(server, "DELETE", "/data/cypher/session", role)[0] == 200
    assert wrong == {}
