# Copyright (c) 2026 Kenneth Stott
# Canary: 5a0d3c8e-71f4-4b29-9e65-c2b84f1760da
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a write carried out in two steps keeps the values its caller bound (REQ-039, REQ-1366,
REQ-2001).

A real server (DuckDB engine, its own control plane) over two PostgreSQL sources. A write to one
that reads the other is split: the other's rows (or the target's keys) are read first, and the
second step binds them. It keeps the statement's own terms, so it binds the caller's ``$n`` too:
each must still be the value the caller sent over pgwire, never a key or a row that was read."""

# Requirements: REQ-039, REQ-1366, REQ-2001

from __future__ import annotations

import psycopg
import pytest
import yaml

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres
from tests.helpers import config_write_grants

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ADMIN = "org_admin"
_CLERK = "clerk"  # its row rule on er.bridge reads the other source
_ROLES = [_ADMIN, _CLERK]
_SEED = [(1, "one"), (2, "two"), (3, "three"), (9, "nine")]


def _source(name: str, port: int) -> dict:
    return {
        "id": name,
        "type": "postgresql",
        "host": "127.0.0.1",
        "port": port,
        "database": DATABASE,
        "username": ROLE,
        "password": PASSWORD,
    }


def _table(source: str, name: str) -> dict:
    return {
        "source_id": source,
        "domain_id": "er",
        "schema": "er",
        "table": name,
        "columns": [
            {"name": "id", "data_type": "bigint", "visible_to": _ROLES, "is_primary_key": True},
            {"name": "org", "data_type": "text", "visible_to": _ROLES},
        ],
        "write_grants": config_write_grants(_ROLES, ["id", "org"]),
    }


@pytest.fixture(scope="module")
def source_pg():
    pg = start_local_postgres()
    try:
        with psycopg.connect(pg.dsn(), autocommit=True) as conn:
            conn.execute("CREATE SCHEMA IF NOT EXISTS er")
            for name in ("bridge", "staged"):
                conn.execute(f"DROP TABLE IF EXISTS er.{name}")
                conn.execute(f"CREATE TABLE er.{name} (id bigint PRIMARY KEY, org text)")
            conn.execute("INSERT INTO er.staged VALUES (1, 's1'), (2, 's2'), (3, 's3'), (9, 's9')")
        yield pg
    finally:
        pg.stop()


@pytest.fixture(scope="module")
def server(source_pg, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("split_write_parameters")
    path = work / "config.yaml"
    config = {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": r} for r in _ROLES],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "er", "description": "split writes keep their parameters"}],
        "roles": [
            {
                "id": _CLERK,
                "description": "Test role.",
                "capabilities": ["query_development", "write"],
                "domain_access": ["*"],
            }
        ],
        "rls_rules": [
            {
                "table_id": "bridge",
                "role_id": _CLERK,
                "filter": "id IN (SELECT s.id FROM er.staged AS s)",
                "description": "The clerk's rows are those staged in the other source.",
            }
        ],
        "sources": [_source("target-pg", source_pg.port), _source("other-pg", source_pg.port)],
        "tables": [_table("target-pg", "bridge"), _table("other-pg", "staged")],
    }
    path.write_text(yaml.safe_dump(config))
    srv = IsolatedServer(
        "split_write_parameters",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        enable_pgwire=True,
        materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


@pytest.fixture
def bridge(source_pg):
    """er.bridge seeded; its rows after the test, read on PostgreSQL itself."""
    with psycopg.connect(source_pg.dsn(), autocommit=True) as conn:
        conn.execute("DELETE FROM er.bridge")
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO er.bridge VALUES (%s, %s)", _SEED)

    def rows() -> list[tuple]:
        with psycopg.connect(source_pg.dsn(), autocommit=True) as conn:
            return conn.execute("SELECT id, org FROM er.bridge ORDER BY id").fetchall()

    return rows


def _written(srv, sql: str, params: tuple, role: str = _ADMIN) -> tuple[int, list[tuple]]:
    """The command tag's count and the rows returned of ``sql``, its values bound by the
    extended protocol."""
    try:
        with psycopg.connect(
            host="127.0.0.1",
            port=srv.pgwire_port,
            user=role,
            password="provisa",
            dbname="provisa",
            autocommit=True,
            connect_timeout=30,
        ) as conn:
            cur = conn.execute(sql, params)
            return cur.rowcount, cur.fetchall() if cur.description else []
    except psycopg.Error as exc:
        pytest.fail(f"{exc}\n{srv.dump_stderr_debug()[-8000:]}")


def test_an_update_writes_every_row_its_bound_value_admits(server, bridge):
    count, _ = _written(
        server,
        "UPDATE er.bridge SET org = %s WHERE id > %s AND id IN (SELECT s.id FROM er.staged s)",
        ("new", 1),
    )
    assert bridge() == [(1, "one"), (2, "new"), (3, "new"), (9, "new")]
    assert count == 3


def test_an_update_returns_a_bound_value_beside_the_rows_written(server, bridge):
    count, returned = _written(
        server,
        "UPDATE er.bridge SET org = %s WHERE id > %s AND id IN (SELECT s.id FROM er.staged s) "
        "RETURNING id, org || %s AS tagged",
        ("new", 2, "!"),
    )
    assert bridge() == [(1, "one"), (2, "two"), (3, "new"), (9, "new")]
    assert (count, sorted(returned)) == (2, [(3, "new!"), (9, "new!")])


def test_a_delete_removes_every_row_its_bound_value_admits(server, bridge):
    count, _ = _written(
        server,
        "DELETE FROM er.bridge WHERE id > %s AND id IN (SELECT s.id FROM er.staged s)",
        (1,),
    )
    assert bridge() == [(1, "one")]
    assert count == 3


def test_an_update_under_a_rule_of_another_source_misses_no_row(server, bridge):
    # The write by key keeps the statement's own WHERE, and so its ``$n``.
    count, _ = _written(
        server, "UPDATE er.bridge SET org = %s WHERE id > %s", ("new", 1), role=_CLERK
    )
    assert bridge() == [(1, "one"), (2, "new"), (3, "new"), (9, "new")]
    assert count == 3


def test_an_update_under_a_rule_of_another_source_returns_its_bound_value(server, bridge):
    count, returned = _written(
        server,
        "UPDATE er.bridge SET org = %s WHERE id > %s RETURNING id, org || %s AS tagged",
        ("new", 2, "!"),
        role=_CLERK,
    )
    assert bridge() == [(1, "one"), (2, "two"), (3, "new"), (9, "new")]
    assert (count, sorted(returned)) == (2, [(3, "new!"), (9, "new!")])


def test_a_delete_under_a_rule_of_another_source_misses_no_row(server, bridge):
    count, _ = _written(server, "DELETE FROM er.bridge WHERE id > %s", (1,), role=_CLERK)
    assert bridge() == [(1, "one")]
    assert count == 3


def test_a_merge_matches_and_sets_by_its_bound_values(server, bridge):
    count, _ = _written(
        server,
        "MERGE INTO er.bridge AS t USING (SELECT s.id, s.org FROM er.staged AS s) AS s "
        "ON t.id = s.id WHEN MATCHED AND t.id > %s THEN UPDATE SET org = %s",
        (2, "new"),
    )
    assert bridge() == [(1, "one"), (2, "two"), (3, "new"), (9, "new")]
    assert count == 2


def test_a_merge_binds_values_in_its_using_and_its_clauses(server, bridge):
    count, _ = _written(
        server,
        "MERGE INTO er.bridge AS t USING (SELECT s.id, s.org FROM er.staged AS s "
        "WHERE s.id < %s) AS s ON t.id = s.id WHEN MATCHED AND t.id > %s THEN UPDATE SET org = %s",
        (9, 1, "new"),
    )
    assert bridge() == [(1, "one"), (2, "new"), (3, "new"), (9, "nine")]
    assert count == 2


def test_an_insert_select_sets_its_bound_value_on_conflict(server, bridge):
    count, _ = _written(
        server,
        "INSERT INTO er.bridge (id, org) SELECT s.id, s.org FROM er.staged AS s WHERE s.id < %s "
        "ON CONFLICT (id) DO UPDATE SET org = %s",
        (3, "new"),
    )
    assert bridge() == [(1, "new"), (2, "new"), (3, "three"), (9, "nine")]
    assert count == 2


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    "write",
    [
        "UPDATE er.bridge SET org = 'new' WHERE id IN (SELECT s.id FROM er.staged s)",
        "DELETE FROM er.bridge WHERE id IN (SELECT s.id FROM er.staged s)",
    ],
    ids=["update", "delete"],
)
def test_a_returning_that_fails_leaves_nothing_written(server, bridge, write, role):
    """REQ-039: the writes by key and the RETURNING read over their rows are one transaction."""
    with psycopg.connect(
        host="127.0.0.1",
        port=server.pgwire_port,
        user=role,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        with pytest.raises(psycopg.Error, match="a value could not be converted"):
            conn.execute(f"{write} RETURNING id, CAST(org AS integer) AS n")
    assert bridge() == _SEED
