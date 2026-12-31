# Copyright (c) 2026 Kenneth Stott
# Canary: 4d2b8f63-1a9e-4c57-b0d4-7e3a91c6f582
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Redis source read live through its built-in Rust code source (REQ-2489).

The ``test`` instance: an isolated server on the DuckDB engine, and one on the PostgreSQL engine,
each beside a PostgreSQL source of its own holding orders. The Redis source is the stack's Redis,
holding a hash for each region orders are placed in, under a key prefix of this module's own. A
role joins the regions with the orders:

- the join is answered, the regions read live: a region added to Redis afterwards is in the very
  next answer, with no copy refreshed in between;
- Redis is sent the read in its own query form: an equality on the key reads that key alone (no
  SCAN), and only the hash fields the read asks for (HMGET), as Redis's MONITOR shows."""

# Requirements: REQ-2489

from __future__ import annotations

import os
import threading
import uuid

import httpx
import pytest
import redis
import yaml

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"
#: The key prefix, and so the table, of this module's own.
_TABLE = f"itest_regions_{uuid.uuid4().hex[:8]}"


def _redis() -> redis.Redis:
    """The stack's Redis, which requires its password (docker-compose.core.yml)."""
    return redis.Redis(
        host="localhost",
        port=int(os.environ["REDIS_PORT"]),
        password=os.environ["PROVISA_REDIS_PASSWORD"],
        decode_responses=True,
    )


def _regions(*rows: tuple[str, str]) -> None:
    """The regions made afresh holding ``rows`` (region, label); ``note`` is a field no read here
    asks for."""
    client = _redis()
    try:
        for stale in client.scan_iter(match=f"{_TABLE}:*"):
            client.delete(stale)
        for region, label in rows:
            client.hset(
                f"{_TABLE}:{region}", mapping={"region": region, "label": label, "note": "unread"}
            )
    finally:
        client.close()


@pytest.fixture
def east_and_west():
    """Each test starts from the regions east and west, whatever a test before it added."""
    _regions(("east", "East"), ("west", "West"))
    yield
    _regions()


def _config(engine: str, source) -> dict:
    from tests.embedded_pg import DATABASE, PASSWORD, ROLE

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
                "id": "ops_redis",
                "type": "redis",
                "host": "127.0.0.1",
                "port": int(os.environ["REDIS_PORT"]),
                "password": "${env:PROVISA_REDIS_PASSWORD}",
                # Read on every query: no landing TTL (REQ-2267's attach rule).
                "cache_ttl": 0,
            },
        ],
        "tables": [
            {
                "source_id": "shop_pg",
                "domain_id": "shop",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": [_ROLE]},
                    {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
            {
                "source_id": "ops_redis",
                "domain_id": "shop",
                "schema": "default",
                "table": _TABLE,
                "columns": [
                    {"name": "key", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "label", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "note", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
        ],
        "relationships": [
            {
                "id": "orders-regions",
                "source_table_id": "orders",
                "target_table_id": _TABLE,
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
def server(request, tmp_path_factory):
    import psycopg

    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    source = start_local_postgres()
    owned = [source]
    with psycopg.connect(source.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE orders (id integer PRIMARY KEY, region text)")
        conn.execute("INSERT INTO orders VALUES (1, 'east'), (2, 'west'), (3, 'north')")
    path = tmp_path_factory.mktemp(f"redis_source_live_{engine}") / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, source)))
    env: dict[str, str] = {}
    if engine == "pg":
        store = start_local_postgres(fdws=True)
        owned.append(store)
        # The engine runs on the store, beside the source and the sidecar on this host.
        env = {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
    _regions(("east", "East"), ("west", "West"))  # the source's keys, as its first build reads
    srv = IsolatedServer(
        f"redis_source_live_{engine}",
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


def _join(region: str) -> str:
    return (
        f"SELECT o.id, r.label FROM orders o JOIN {_TABLE} r ON o.region = r.region "
        f"WHERE r.key = '{_TABLE}:{region}' ORDER BY o.id"
    )


class _Monitor:
    """The commands Redis runs on this module's keys while it watches (MONITOR).

    The watch reads with no timeout: redis-py drops its connection on a read timeout
    (Connection.read_response), after which MONITOR shows nothing more, so a pause of a second
    before the read reaches Redis would lose every command. The watch ends when it sees the stop
    marker, which leaving the block sends once the read has answered."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self._marker = f"monitor_stop_{uuid.uuid4().hex[:8]}"
        self._stopped = False
        # No read timeout (redis-py 8 reads with 5 s by default).
        self._client = redis.Redis(
            host="localhost",
            port=int(os.environ["REDIS_PORT"]),
            password=os.environ["PROVISA_REDIS_PASSWORD"],
            decode_responses=True,
            socket_timeout=None,
        )
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def _watch(self) -> None:
        with self._client.monitor() as watched:
            self._ready.set()
            while True:
                command = watched.next_command()["command"]
                if self._marker in command:
                    self._stopped = True
                    return
                if _TABLE in command:
                    self.commands.append(command)

    def __enter__(self) -> _Monitor:
        self._thread.start()
        assert self._ready.wait(10), "MONITOR started"
        return self

    def __exit__(self, *_exc) -> None:
        stopper = _redis()
        try:
            stopper.echo(self._marker)
        finally:
            stopper.close()
        self._thread.join(10)
        self._client.close()
        assert self._stopped, "MONITOR watched until the stop marker"


def test_redis_is_sent_the_read_in_its_own_query_form(server, east_and_west):
    with _Monitor() as monitor:
        assert _sql(server, _join("east")) == [{"id": 1, "label": "East"}]
    sent = monitor.commands
    assert sent, "the read reached Redis"
    assert not any(c.startswith("SCAN") for c in sent), sent  # the key named, read alone
    reads = [c for c in sent if c.startswith("HMGET")]
    assert reads and all(f"{_TABLE}:east" in c for c in reads), sent
    assert not any("note" in c for c in reads), sent  # only the fields the read asks for


def test_redis_rows_are_read_live_with_no_copy(server, east_and_west):
    assert _sql(server, _join("north")) == []
    client = _redis()
    try:
        client.hset(
            f"{_TABLE}:north", mapping={"region": "north", "label": "North", "note": "unread"}
        )
    finally:
        client.close()
    # The very next read answers the key added in Redis: nothing was copied in between.
    assert _sql(server, _join("north")) == [{"id": 3, "label": "North"}]


#: A Redis source made through the admin API on the running server, with a landing clock as a
#: source saved before REQ-2489 has, and the key prefix it registers a table from.
_SAVED = f"saved_redis_{uuid.uuid4().hex[:6]}"
_SHIFTS = f"itest_shifts_{uuid.uuid4().hex[:8]}"


def _admin(srv, query: str, field: str) -> dict:
    response = httpx.post(
        f"{srv.base_url}/admin/graphql",
        json={"query": query},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "errors" not in body, response.text
    assert body["data"][field]["success"], response.text
    return body["data"][field]


@pytest.fixture
def shifts():
    client = _redis()
    try:
        client.hset(f"{_SHIFTS}:1", mapping={"agent": "ann", "hours": "8"})
        client.hset(f"{_SHIFTS}:2", mapping={"agent": "bo", "hours": "6"})
        yield
        client.delete(f"{_SHIFTS}:1", f"{_SHIFTS}:2")
    finally:
        client.close()


def test_a_source_saved_and_a_table_registered_are_read_at_once(server, shifts):
    """Save a Redis source, register a table from its key prefix, rebuild: the first read
    answers, the table's code written with its registration and no rebuild left to wait for."""
    _admin(
        server,
        f"""mutation {{ createSource(input: {{
            id: "{_SAVED}", type: "redis", host: "127.0.0.1", port: {os.environ["REDIS_PORT"]},
            password: "${{env:PROVISA_REDIS_PASSWORD}}", cacheTtl: 60
        }}) {{ success message }} }}""",
        "createSource",
    )
    columns = ", ".join(
        f'{{ name: "{name}", dataType: "{data_type}", visibleTo: ["{_ROLE}"] }}'
        for name, data_type in (("key", "varchar"), ("agent", "varchar"), ("hours", "integer"))
    )
    _admin(
        server,
        f"""mutation {{ registerTable(input: {{
            sourceId: "{_SAVED}", domainId: "shop", schemaName: "default",
            tableName: "{_SHIFTS}", alias: "{_SHIFTS}", columns: [{columns}]
        }}) {{ success message }} }}""",
        "registerTable",
    )
    _admin(server, "mutation { rebuildSchemas { success message } }", "rebuildSchemas")
    # Asked once: a 503 here is the model refused for a source written after it was read.
    assert _sql(server, f"SELECT agent FROM {_SHIFTS} WHERE hours > 7") == [{"agent": "ann"}]
