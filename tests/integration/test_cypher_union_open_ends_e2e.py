# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8c0474-a50f-47e7-bca5-68875be26767
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2168: a column of a Cypher UNION that is a node in one branch and a relationship in another is
answered as both over HTTP and over Bolt, from one real server: the maintainer's statement, its
entity values in a source of their own (DuckDB joins the two), and over the pets' own PostgreSQL."""

# Requirements: REQ-2168, REQ-350

from __future__ import annotations

import os
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

from tests import source_login
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_cypher_union_open_ends import STATEMENT

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"
_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))

_SETUP = (
    "CREATE TABLE public.pets (id integer PRIMARY KEY, name text)",
    "CREATE TABLE public.vets (id integer PRIMARY KEY, name text)",
    "CREATE TABLE public.pet_visits "
    "(id integer PRIMARY KEY, pet_id integer, vet_id integer, reason text)",
    "INSERT INTO public.pets VALUES (1, 'Rex'), (2, 'Tom')",
    "INSERT INTO public.vets VALUES (1, 'Dr A'), (2, 'Dr B')",
    "INSERT INTO public.pet_visits VALUES (1, 1, 1, 'checkup'), (2, 2, 2, 'limp'), (3, 2, 1, NULL)",
)

#: Each statement, and the (label or type) of the value in its column n on each row.
STATEMENTS = {
    "two sources": (
        STATEMENT,
        ["PetValues", "TREATED_BY", "TREATED_BY"],
    ),
    "one source": (
        "MATCH (n:PetStore:Pets) RETURN n UNION ALL "
        "MATCH (:PetStore:Pets)-[n:TREATED_BY]->(:PetStore:Vets) RETURN n",
        ["Pets", "Pets", "TREATED_BY", "TREATED_BY", "TREATED_BY"],
    ),
    "one source, each once": (
        "MATCH (:PetStore:Pets)-[n:TREATED_BY]->(:PetStore:Vets) RETURN n UNION "
        "MATCH (:PetStore:Pets)-[n]->() RETURN n UNION MATCH (n:PetStore:Pets) RETURN n",
        ["Pets", "Pets", "TREATED_BY", "TREATED_BY", "TREATED_BY"],
    ),
}


def _table(source: str, domain: str, schema: str, table: str, /, **columns: str) -> dict:
    return {
        "source_id": source,
        "domain_id": domain,
        "schema": schema,
        "table": table,
        "columns": [
            {"name": c, "data_type": t, "visible_to": [_ROLE], "is_primary_key": c == "id"}
            for c, t in columns.items()
        ],
    }


def _config(database: str, values: Path) -> dict:
    return {
        "domains": [
            {"id": "pet-store", "description": "Pets"},
            {"id": "entities", "description": "Entities"},
        ],
        "sources": [
            {
                "id": "pets-pg",
                "type": "postgresql",
                "host": _PG_HOST,
                "port": _PG_PORT,
                "database": database,
                **source_login.credentials(),
            },
            {"id": "values-db", "type": "sqlite", "path": str(values)},
        ],
        "tables": [
            _table("pets-pg", "pet-store", "public", "pets", id="integer", name="varchar"),
            _table("pets-pg", "pet-store", "public", "vets", id="integer", name="varchar"),
            _table(
                *("pets-pg", "pet-store", "public", "pet_visits"),
                id="integer",
                pet_id="integer",
                vet_id="integer",
                reason="varchar",
            ),
            _table("values-db", "entities", "main", "pet_values", id="integer", reason="varchar"),
        ],
        "relationships": [
            {
                "id": "pets-treated-by-vets",
                "source_table_id": "pets",
                "target_table_id": "vets",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "one-to-many",
                "alias": "TREATED_BY",
                "via_table": "pet_visits",
                "via_source_column": "pet_id",
                "via_target_column": "vet_id",
                "via_label_source": "fixed",
            }
        ],
    }


@pytest.fixture(scope="module")
def server() -> Iterator[WorkerBoot]:
    with tempfile.TemporaryDirectory(prefix="provisa-union-") as folder:
        values = Path(folder) / "values.sqlite"
        with sqlite3.connect(values) as con:
            con.execute("CREATE TABLE pet_values (id INTEGER PRIMARY KEY, reason TEXT)")
            con.execute("INSERT INTO pet_values VALUES (1, 'checkup'), (2, NULL)")
        con.close()
        boot = WorkerBoot(
            1, pg_host=_PG_HOST, pg_port=_PG_PORT, env={"PROVISA_REDIRECT_ENABLED": "false"}
        )
        boot._extra_config = _config(boot.database, values)
        boot.create_database()
        try:
            engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
            with engine.connect() as conn:
                for statement in _SETUP:
                    conn.execute(sa.text(statement))
            engine.dispose()
            boot.start()
            boot.wait_all_ready(timeout=300)
            yield boot
        finally:
            boot.cleanup()


@pytest.mark.parametrize("name", STATEMENTS)
def test_http_answers_both(server, name):
    query, wanted = STATEMENTS[name]
    for _ in range(2):  # made, then as the server keeps it
        answer = httpx.post(
            f"http://127.0.0.1:{server.ports['http']}/data/cypher",
            json={"query": query},
            headers={"X-Provisa-Role": _ROLE},
            timeout=120,
        )
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert set(body["graph_columns"]) == {"n"}
        held = [row["n"] for row in body["rows"]]
        # A relationship is told by its type and its two ends, a node by its label (the explorer's
        # own reading of a value).
        got = [v["type"] if "startNode" in v else v["label"].split(":")[-1] for v in held]
        assert Counter(got) == Counter(wanted), body["rows"]


@pytest.mark.parametrize("name", STATEMENTS)
def test_bolt_answers_both(server, name):
    from neo4j import GraphDatabase
    from neo4j.graph import Node, Relationship

    query, wanted = STATEMENTS[name]
    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}", auth=(_ROLE, "")
    ) as driver:
        with driver.session() as session:
            held = [record["n"] for record in session.run(query)]
    assert all(isinstance(v, (Node, Relationship)) for v in held), held
    got = [
        v.type if isinstance(v, Relationship) else next(w for w in wanted if w in v.labels)
        for v in held
    ]
    assert Counter(got) == Counter(wanted), held
