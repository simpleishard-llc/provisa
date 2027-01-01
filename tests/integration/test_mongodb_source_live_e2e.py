# Copyright (c) 2026 Kenneth Stott
# Canary: 2b6e9f14-7a3c-4d85-b0e2-91c5d8a46f37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a MongoDB source read live through its built-in Rust code source on the
DuckDB engine, whose DuckDB has no build of the mongo extension, and on the PostgreSQL engine:
neither has a native in-place MongoDB connector (REQ-2489).

The ``test`` instance: an isolated server on each engine, beside a PostgreSQL source of its own
holding orders, and a MongoDB this module starts on a leased port and removes, holding the
regions orders are placed in (a region's label at a path in its document). A role joins the
regions with the orders, filtering on a region's label:

- the join is answered, the regions read live: a region added to MongoDB afterwards is in the
  very next answer, with no copy refreshed in between;
- MongoDB is sent only the documents the filter keeps: the find the server ran for the read (its
  profiler's record) names the filter, projects only the fields the read asks for, and returns
  only the documents kept -- of a label, and of an ObjectId read as its hex."""

# Requirements: REQ-2489

from __future__ import annotations

import os
import subprocess
import time

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"
_DB = "geo"


class _Mongo:
    """A MongoDB on a leased loopback port, profiling every operation on the module's database."""

    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        (self.port,) = lease_ports(1)
        self._name = f"provisa-itest-mongo-live-{os.getpid()}"

    @property
    def uri(self) -> str:
        return f"mongodb://127.0.0.1:{self.port}/?directConnection=true"

    def client(self):
        import pymongo

        return pymongo.MongoClient(self.uri, serverSelectionTimeoutMS=120_000)

    def start(self) -> None:
        from pymongo.errors import PyMongoError

        subprocess.run(
            ["docker", "run", "-d", "--rm", "--memory", "512m", "--name", self._name]
            + ["-p", f"127.0.0.1:{self.port}:27017", "mongo:7"],
            check=True,
            capture_output=True,
        )
        deadline = time.monotonic() + 120
        with self.client() as client:
            while True:
                try:
                    client.admin.command("ping")
                    break
                except PyMongoError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(1)
            client[_DB].command("profile", 2)

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", self._name], capture_output=True)


def _regions(mongo: _Mongo, *rows: tuple[str, str]) -> list:
    """The regions collection made afresh holding ``rows`` (region, label) and a region with no
    label, each keyed by its ObjectId; the ObjectIds of ``rows``. ``note`` is a field no read
    here asks for."""
    with mongo.client() as client:
        regions = client[_DB]["regions"]
        regions.delete_many({})
        regions.insert_one({"region": "south", "note": "unread"})
        added = regions.insert_many(
            [{"region": r, "naming": {"label": label}, "note": "unread"} for r, label in rows]
        )
        return list(added.inserted_ids)


@pytest.fixture(scope="module")
def mongo():
    m = _Mongo()
    try:
        m.start()
        _regions(m, ("east", "East"), ("west", "West"))
        yield m
    finally:
        m.stop()


@pytest.fixture
def east_and_west(mongo) -> list:
    """Each test starts from the regions east and west (their ObjectIds), and south with no
    label, whatever a test before it added."""
    return _regions(mongo, ("east", "East"), ("west", "West"))


def _config(engine: str, mongo: _Mongo, source) -> dict:
    from tests.embedded_pg import DATABASE, PASSWORD, ROLE

    def col(name: str, data_type: str, **extra) -> dict:
        return {"name": name, "data_type": data_type, "visible_to": [_ROLE], **extra}

    return {
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "Shop"}],
        "roles": [],
        "sources": [
            {
                "id": "shop_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": source.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
            },
            {
                "id": "geo_mongo",
                "type": "mongodb",
                "host": "127.0.0.1",
                "port": mongo.port,
            },
        ],
        "tables": [
            {
                "source_id": "shop_pg",
                "domain_id": "shop",
                "schema": "public",
                "table": "orders",
                "columns": [col("id", "integer"), col("region", "varchar")],
            },
            {
                "source_id": "geo_mongo",
                "domain_id": "shop",
                "schema": _DB,
                "table": "regions",
                "columns": [
                    col("doc_key", "varchar", path="_id"),
                    col("region", "varchar"),
                    col("label", "varchar", path="naming.label"),
                    col("note", "varchar"),
                ],
            },
        ],
        "relationships": [
            {
                "id": "orders-regions",
                "source_table_id": "orders",
                "target_table_id": "regions",
                "source_column": "region",
                "target_column": "region",
                "cardinality": "many-to-one",
                "graphql_alias": "placed_in",
            }
        ],
    }


@pytest.fixture(
    scope="module",
    params=[
        pytest.param("duckdb", id="duckdb"),
        pytest.param("pg", id="pg"),
    ],
)
def server(request, mongo, tmp_path_factory):
    import psycopg

    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    source = start_local_postgres()
    owned = [source]
    with psycopg.connect(source.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE orders (id integer PRIMARY KEY, region text)")
        conn.execute("INSERT INTO orders VALUES (1, 'east'), (2, 'west'), (3, 'north')")
    path = tmp_path_factory.mktemp(f"mongodb_source_live_{engine}") / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, mongo, source)))
    env: dict[str, str] = {}
    if engine == "pg":
        store = start_local_postgres(fdws=True)
        owned.append(store)
        # The engine runs on the store, beside the source and the sidecar on this host.
        env = {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
    srv = IsolatedServer(
        f"mongodb_source_live_{engine}",
        engine=engine,
        config=str(path),
        control_plane="own",
        env=env,
    )
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()
        for pg in owned:
            pg.stop()


def _sql(srv, sql: str) -> list[dict]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


_JOIN = (
    "SELECT o.id, r.label FROM orders o JOIN regions r ON o.region = r.region "
    "WHERE r.label = '{label}' ORDER BY o.id"
)


def _profiled(mongo: _Mongo) -> int:
    """How many operations the profiler has recorded on the module's database so far."""
    with mongo.client() as client:
        return client[_DB]["system.profile"].count_documents({})


def _finds_on_regions(mongo: _Mongo, before: int) -> list[dict]:
    """The finds the server ran on the regions collection after the profiler's first ``before``
    records (:func:`_profiled`): each its command and the documents it returned (its profiler
    record's ``nreturned``)."""
    with mongo.client() as client:
        profiled = client[_DB]["system.profile"].find({}).sort("$natural", 1).skip(before)
        return [
            {**p["command"], "nreturned": p["nreturned"]}
            for p in profiled
            if p["ns"] == f"{_DB}.regions" and p["op"] == "query"
        ]


def test_mongodb_is_sent_only_the_documents_the_filter_keeps(server, mongo, east_and_west):
    before = _profiled(mongo)
    assert _sql(server, _JOIN.format(label="East")) == [{"id": 1, "label": "East"}]
    finds = _finds_on_regions(mongo, before)
    assert finds, "the read reached MongoDB"
    filters = [str(f.get("filter")) for f in finds]
    # The filter, sent to MongoDB at the label's document path.
    assert any("'naming.label': {'$in': ['East']}" in f for f in filters), filters
    # Only the fields the read asks for are projected: never the note.
    assert all("note" not in (f.get("projection") or {}) for f in finds), finds
    assert all(f.get("projection") for f in finds), finds
    # Of the three regions, MongoDB returned only east's: neither west nor south (no label).
    assert [f["nreturned"] for f in finds] == [1], finds


def test_mongodb_is_sent_only_the_document_of_an_object_id(server, mongo, east_and_west):
    east = str(east_and_west[0])
    before = _profiled(mongo)
    rows = _sql(server, f"SELECT region FROM regions WHERE doc_key = '{east}'")
    assert rows == [{"region": "east"}]
    finds = _finds_on_regions(mongo, before)
    assert [f["nreturned"] for f in finds] == [1], finds


def test_mongodb_rows_are_read_live_with_no_copy(server, mongo, east_and_west):
    assert _sql(server, _JOIN.format(label="North")) == []
    with mongo.client() as client:
        client[_DB]["regions"].insert_one(
            {"region": "north", "naming": {"label": "North"}, "note": "unread"}
        )
    # The very next read answers the document added in MongoDB: nothing was copied in between.
    assert _sql(server, _JOIN.format(label="North")) == [{"id": 3, "label": "North"}]
