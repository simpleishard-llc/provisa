# Copyright (c) 2026 Kenneth Stott
# Canary: 75fe6085-daff-483f-aba8-44599c750677
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: Cypher returns nodes and relationships of PostgreSQL ``money`` columns (REQ-778).

Everything here is the ``test`` instance: a PostgreSQL this module starts on a leased port and
removes, and an isolated DuckDB server. PostgreSQL holds one database per currency, each with its
own ``lc_monetary``, so each writes its money, in the JSON of a node it builds, in that currency's
format. A node (a party's ``credit``) and a relationship (a purchase's ``paid``) are asked for over
Cypher on HTTP and over the Neo4j Query API, and each is answered with PostgreSQL's own text."""

# Requirements: REQ-778, REQ-2171

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator

import httpx
import psycopg
import pytest
import yaml

from tests import source_login
from tests.integration.isolated_server import IsolatedServer

pytestmark = [pytest.mark.integration]

pytest.importorskip("duckdb")

_ROLE = "org_admin"
_IMAGE = "pgvector/pgvector:pg16"
#: Each database's lc_monetary, and a sign its text of an amount holds.
_CURRENCIES = {
    "us": ("en_US.UTF-8", "$"),
    "de": ("de_DE.UTF-8", "€"),
    "gb": ("en_GB.UTF-8", "£"),
    "jp": ("ja_JP.UTF-8", "1,23"),
}
_AMOUNTS = {1: "1234.50", 2: "-1234.50"}


class _Postgres:
    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        (self.port,) = lease_ports(1)
        self._name = f"provisa-itest-money-{os.getpid()}"

    def connect(self, database: str) -> psycopg.Connection:
        return psycopg.connect(
            f"postgresql://provisa:provisa@127.0.0.1:{self.port}/{database}",
            connect_timeout=2,
            autocommit=True,
        )

    def _docker(self, *args: str) -> None:
        done = subprocess.run(["docker", *args], capture_output=True, text=True)
        assert done.returncode == 0, f"docker {args[0]}: {done.stderr}"

    def start(self) -> None:
        self._docker(
            *("run", "-d", "--rm", "--name", self._name),
            *("-e", "POSTGRES_USER=provisa", "-e", "POSTGRES_PASSWORD=provisa"),
            *("-p", f"127.0.0.1:{self.port}:5432", _IMAGE),
        )
        # The image restarts the server once after initdb: ready means it answers repeatedly.
        deadline, answered = time.monotonic() + 120, 0
        while answered < 3:
            try:
                self.connect("provisa").close()
                answered += 1
            except psycopg.OperationalError:
                answered = 0
                if time.monotonic() > deadline:
                    raise
            time.sleep(1)
        # The image has en_US alone; a locale of its own directory is found without a restart.
        for locale, _sign in _CURRENCIES.values():
            language = locale.split(".")[0]
            self._docker(
                *("exec", "-u", "root", self._name, "localedef", "--no-archive"),
                *("-i", language, "-f", "UTF-8", locale),
            )
        with self.connect("provisa") as conn:
            for statement in source_login.create_statements("provisa", "public"):
                conn.execute(statement)
            for name, (locale, _sign) in _CURRENCIES.items():
                conn.execute(f"CREATE DATABASE shop_{name}")
                conn.execute(f"ALTER DATABASE shop_{name} SET lc_monetary = '{locale}'")
        for name in _CURRENCIES:
            self._fill(name)

    def _fill(self, name: str) -> None:
        with self.connect(f"shop_{name}") as conn:
            for statement in source_login.database_statements(f"shop_{name}", "public"):
                conn.execute(statement)
            conn.execute(f"CREATE TABLE parties_{name} (id INT PRIMARY KEY, credit MONEY)")
            conn.execute(f"CREATE TABLE goods_{name} (id INT PRIMARY KEY)")
            conn.execute(
                f"CREATE TABLE purchases_{name} "
                "(id INT PRIMARY KEY, party_id INT, good_id INT, paid MONEY)"
            )
            for ident, amount in _AMOUNTS.items():
                conn.execute(
                    f"INSERT INTO parties_{name} VALUES (%s, %s::numeric::money)", (ident, amount)
                )
                conn.execute(f"INSERT INTO goods_{name} VALUES (%s)", (ident,))
                conn.execute(
                    f"INSERT INTO purchases_{name} VALUES (%s, %s, %s, %s::numeric::money)",
                    (ident, ident, ident, amount),
                )

    def texts(self, name: str) -> dict[int, str]:
        """Each party's credit as this database writes it."""
        with self.connect(f"shop_{name}") as conn:
            return dict(conn.execute(f"SELECT id, credit::text FROM parties_{name}").fetchall())

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", self._name], capture_output=True)


@pytest.fixture(scope="module")
def postgres() -> Iterator[_Postgres]:
    db = _Postgres()
    try:
        db.start()
        yield db
    finally:
        db.stop()


def _tables(name: str) -> list[dict]:
    columns = {
        f"parties_{name}": {"id": "integer", "credit": "money"},
        f"goods_{name}": {"id": "integer"},
        f"purchases_{name}": {
            "id": "integer",
            "party_id": "integer",
            "good_id": "integer",
            "paid": "money",
        },
    }
    return [
        {
            "source_id": f"pg-{name}",
            "domain_id": "shop",
            "schema": "public",
            "table": table,
            "columns": [
                {"name": c, "data_type": kind, "visible_to": [_ROLE], "is_primary_key": c == "id"}
                for c, kind in held.items()
            ],
        }
        for table, held in columns.items()
    ]


def _config(port: int) -> dict:
    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "money e2e"}],
        "roles": [],
        "sources": [
            {
                "id": f"pg-{name}",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": port,
                "database": f"shop_{name}",
                **source_login.credentials(),
            }
            for name in _CURRENCIES
        ],
        "tables": [table for name in _CURRENCIES for table in _tables(name)],
        "relationships": [
            {
                "id": f"bought-{name}",
                "source_table_id": f"parties_{name}",
                "target_table_id": f"goods_{name}",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "many-to-many",
                "alias": f"BOUGHT_{name.upper()}",
                "via_table": f"purchases_{name}",
                "via_source_column": "party_id",
                "via_target_column": "good_id",
                "via_label_source": "fixed",
            }
            for name in _CURRENCIES
        ],
    }


@pytest.fixture(scope="module")
def server(postgres, tmp_path_factory) -> Iterator[IsolatedServer]:
    work = tmp_path_factory.mktemp("cypher_money_node")
    path = work / "config.yaml"
    path.write_text(yaml.safe_dump(_config(postgres.port)))
    srv = IsolatedServer(
        "cypher_money_node",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _over_cypher(server: IsolatedServer, query: str) -> list[dict]:
    """The one column ``x`` of each row of ``query`` over Cypher on HTTP."""
    answer = _post(server, "/data/cypher", {"query": query})
    return [row["x"] for row in answer["rows"]]


def _over_neo4j(server: IsolatedServer, query: str) -> list[dict]:
    """The same over the Neo4j Query API."""
    answer = _post(server, "/db/neo4j/query/v2", {"statement": query})
    return [value for (value,) in answer["data"]["values"]]


def _post(server: IsolatedServer, path: str, body: dict) -> dict:
    response = httpx.post(
        f"{server.base_url}{path}",
        json=body,
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 30,
    )
    assert response.status_code == 200, response.text
    return response.json()


_SURFACES = {"cypher": _over_cypher, "neo4j": _over_neo4j}


@pytest.mark.parametrize("name", list(_CURRENCIES))
def test_each_database_writes_money_in_its_own_format(postgres, name):
    """What the tests below stand on: the formats differ, and none is a number's text."""
    text = postgres.texts(name)[1]
    assert _CURRENCIES[name][1] in text
    with pytest.raises(ValueError, match="could not convert"):
        float(text)


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("name", list(_CURRENCIES))
def test_a_node_with_a_money_column_is_answered(server, postgres, name, surface):
    nodes = _SURFACES[surface](server, f"MATCH (p:Parties{name.capitalize()}) RETURN p AS x")
    held = {n["properties"]["id"]: n["properties"]["credit"] for n in nodes}
    assert held == postgres.texts(name)


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("name", list(_CURRENCIES))
def test_a_relationship_with_a_money_column_is_answered(server, postgres, name, surface):
    of = name.capitalize()
    edges = _SURFACES[surface](
        server,
        f"MATCH (p:Parties{of})-[r:BOUGHT_{name.upper()}]->(g:Goods{of}) RETURN r AS x",
    )
    paid = {e["properties"]["id"]: e["properties"]["paid"] for e in edges}
    assert paid == postgres.texts(name)
