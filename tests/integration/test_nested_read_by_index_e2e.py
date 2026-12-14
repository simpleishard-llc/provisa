# Copyright (c) 2026 Kenneth Stott
# Canary: 5fa850c2-c771-4061-9193-289bd41dd296
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-13): a running server reads a nested list per row of its parent only
where the list's key is indexed, and the rows are the same either way. Over a PostgreSQL source, by
the source's own indexes, read when it starts. Over a materialized view in the PostgreSQL engine's
store, by the view's record: grouped while its index is not recorded as built, per row after. The source
answers the list as an array of its rows, the engine as JSON (REQ-2404, amended 2026-12-14).

The statements are those each server was sent, read from its own log."""

# Requirements: REQ-2404, REQ-2015

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import httpx
import psycopg
import pytest
import yaml
from psycopg import sql
from sqlalchemy import make_url

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ADMIN = "org_admin"
_VIEW_TABLE = "view_visit_days"
_VIEW = f"view-views.{_VIEW_TABLE}"
_LOGGED = {"log_statement": "all"}
#: How the statement reads a list: per row of its parent, or over its parents' keys.
_PER_ROW, _KEYED = "LATERAL", "_provisa_rows_"


def _table(name: str, columns: dict[str, str]) -> dict:
    return {
        "source_id": "shop_pg",
        "domain_id": "shop",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "is_primary_key": column == "id",
                "visible_to": [_ADMIN],
            }
            for column, kind in columns.items()
        ],
    }


def _list(name: str, target: str) -> dict:
    return {
        "id": f"customers-{name}",
        "source_table_id": "customers",
        "target_table_id": target,
        "source_column": "id",
        "target_column": "customer_id",
        "cardinality": "one-to-many",
        "graphql_alias": name,
    }


def _config(pg) -> dict:
    return {
        "federation_engine": "pg",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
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
                "port": pg.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
                "replicate": -1,
            }
        ],
        "tables": [
            _table("customers", {"id": "integer", "region": "varchar"}),
            _table("orders", {"id": "integer", "customer_id": "integer"}),
            _table("visits", {"id": "integer", "customer_id": "integer", "day": "integer"}),
        ],
        "views": [
            {
                "id": "visit_days",
                "domain_id": "shop",
                "materialize": True,
                "refresh_interval": 3600,
                "sql": "SELECT customer_id, day, COUNT(*) AS n FROM visits GROUP BY customer_id, day",
                "columns": [
                    {"name": "customer_id", "data_type": "integer", "visible_to": [_ADMIN]},
                    {"name": "day", "data_type": "integer", "visible_to": [_ADMIN]},
                    {"name": "n", "data_type": "bigint", "visible_to": [_ADMIN]},
                ],
            }
        ],
        "relationships": [
            _list("orders", "orders"),
            _list("visits", "visits"),
            _list("visitDays", _VIEW_TABLE),
        ],
    }


@pytest.fixture(scope="module")
def stack():
    from tests.integration.isolated_server import IsolatedServer

    source = start_local_postgres(settings=_LOGGED)
    try:
        # The engine's own PostgreSQL reaches the source through postgres_fdw, which the product
        # bundles and a bare install lacks.
        store = start_local_postgres(fdws=True, settings=_LOGGED)
        try:
            with psycopg.connect(source.dsn(), autocommit=True) as conn:
                for statement in (
                    "CREATE TABLE customers (id int PRIMARY KEY, region text)",
                    "CREATE TABLE orders (id int PRIMARY KEY, customer_id int)",
                    "CREATE TABLE visits (id int PRIMARY KEY, customer_id int, day int)",
                    "INSERT INTO customers SELECT g, 'r' || g % 4 FROM generate_series(1, 40) g",
                    "INSERT INTO orders SELECT g, g % 37 FROM generate_series(1, 400) g",
                    "INSERT INTO visits SELECT g, g % 31, g % 7 FROM generate_series(1, 400) g",
                    # The orders' key alone: the visits' has none.
                    "CREATE INDEX ON orders (customer_id)",
                ):
                    conn.execute(statement)
            with tempfile.TemporaryDirectory() as workdir:
                path = Path(workdir) / "config.yaml"
                path.write_text(yaml.safe_dump(_config(source)))
                server = IsolatedServer(
                    "nested_by_index",
                    engine="pg",
                    config=str(path),
                    control_plane="own",
                    env={"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()},
                )
                try:
                    server.start()
                    yield server, source, store
                finally:
                    server.stop_process()
        finally:
            store.stop()
    finally:
        source.stop()


def _post(srv, path: str, query: str) -> dict:
    response = httpx.post(
        f"{srv.base_url}{path}",
        json={"query": query},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=120,
    )
    assert response.status_code == 200, f"{response.text}\n{srv.dump_stderr_debug()[-6000:]}"
    payload = response.json()
    assert "errors" not in payload, f"{payload}\n{srv.dump_stderr_debug()[-6000:]}"
    return payload["data"]


def _read(srv, pg, field: str, columns: str) -> tuple[dict[int, list], str]:
    """The list ``field`` of the customers of one region, and the statement ``pg`` was sent."""
    log = pg.root / "postgres.log"
    said = log.stat().st_size
    data = _post(
        srv,
        "/data/graphql",
        f'{{ customers(where: {{region: {{eq: "r1"}}}}) {{ id {field} {{ {columns} }} }} }}',
    )
    with log.open("rb") as held:
        held.seek(said)
        sent = held.read().decode()
    reads = [part for part in sent.split("LOG:") if '"_value"' in part]
    assert reads, sent[-6000:]
    return (
        {c["id"]: sorted(json.dumps(r) for r in c[field]) for c in data["customers"]},
        reads[-1],
    )


def _until(srv, what: str, done) -> None:
    deadline = time.monotonic() + 120
    while not done():
        assert time.monotonic() < deadline, f"{what}\n{srv.dump_stderr_debug()[-8000:]}"
        time.sleep(1)


def _expected(pg, table: str) -> dict[int, list]:
    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        rows = conn.execute(
            sql.SQL(
                "SELECT c.id, array_remove(array_agg(t.id), NULL) FROM customers c LEFT JOIN {} t"
                " ON t.customer_id = c.id WHERE c.region = 'r1' GROUP BY c.id"
            ).format(sql.Identifier(table))
        ).fetchall()
    return {i: sorted(json.dumps({"id": n}) for n in ids) for i, ids in rows}


def test_a_source_s_list_is_read_by_the_indexes_the_source_has(stack):
    srv, source, _store = stack

    def per_row() -> bool:  # read after the server starts, with no one waiting for it
        return _PER_ROW in _read(srv, source, "orders", "id")[1]

    _until(srv, "the orders are never read per row", per_row)
    orders, sent = _read(srv, source, "orders", "id")
    assert orders == _expected(source, "orders")
    assert "STRING_AGG" in sent and "ARRAY_AGG" not in sent and "JSON" not in sent, sent
    visits, sent = _read(srv, source, "visits", "id")
    assert _PER_ROW not in sent and _KEYED in sent, sent
    assert visits == _expected(source, "visits")
    (held,) = [
        s
        for s in _post(srv, "/admin/graphql", "{ sources { id indexesUnread } }")["sources"]
        if s["id"] == "shop_pg"
    ]
    assert held["indexesUnread"] is None


def _recorded(srv, change) -> dict:
    """The view's index record once ``change`` made of it what it makes, as another process would
    record it: the row, and the stamp every process watches."""
    with psycopg.connect(make_url(srv.plane.url).set(drivername="postgresql").render_as_string(
        hide_password=False
    )) as conn:  # fmt: skip
        schemas = conn.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'mv_build_state'"
        ).fetchall()
        for (schema,) in schemas:
            row = conn.execute(
                sql.SQL("SELECT index_state FROM {}.mv_build_state WHERE mv_id = %s").format(
                    sql.Identifier(schema)
                ),
                [_VIEW],
            ).fetchone()
            if row is None or row[0] is None:
                continue
            state = change(row[0])
            if state is not None:
                conn.execute(
                    sql.SQL(
                        "UPDATE {}.mv_build_state SET index_state = %s WHERE mv_id = %s"
                    ).format(sql.Identifier(schema)),
                    [json.dumps(state), _VIEW],
                )
                conn.execute(
                    sql.SQL("UPDATE {}.config_stamp SET stamp = stamp + 1 WHERE kind = 'indexes'")
                    .format(sql.Identifier(schema))
                )  # fmt: skip
            return row[0]
    return {"wanted": [], "built": []}


def test_a_view_s_list_is_grouped_until_its_index_is_recorded_built(stack):
    srv, _source, store = stack
    built = _post(
        srv, "/admin/graphql", f'mutation {{ refreshMv(mvId: "{_VIEW}") {{ success message }} }}'
    )
    assert built["refreshMv"]["success"], f"{built}\n{srv.dump_stderr_debug()[-8000:]}"

    def names(part: str) -> list[str]:
        held = _recorded(srv, lambda _state: None)[part]
        return [i if isinstance(i, str) else i["name"] for i in held]

    # The relationship's column is indexed after the view lands, by the replica pass.
    _until(srv, "no index of the view was built", lambda: names("built") and names("built") == names("wanted"))  # fmt: skip
    _until(
        srv,
        "the view is never read per row",
        lambda: _PER_ROW in _read(srv, store, "visitDays", "day n")[1],
    )
    per_row, sent = _read(srv, store, "visitDays", "day n")
    assert _VIEW_TABLE in sent and "STRING_AGG" not in sent, sent

    # As it stood before that build: wanted, and not built.
    _recorded(srv, lambda s: {**s, "built": [], "failed": {i["name"]: "held" for i in s["wanted"]}})
    _until(
        srv,
        "the view is read per row with no index recorded",
        lambda: _PER_ROW not in _read(srv, store, "visitDays", "day n")[1],
    )
    grouped, sent = _read(srv, store, "visitDays", "day n")
    assert _VIEW_TABLE in sent and _KEYED in sent, sent
    assert grouped == per_row and len(grouped) == 10 and any(grouped.values())

    # Due again, and found on the store: per row once it is recorded.
    _recorded(srv, lambda s: {**s, "failed": {}})
    _until(
        srv,
        "the view is never read per row again",
        lambda: _PER_ROW in _read(srv, store, "visitDays", "day n")[1],
    )
    assert _read(srv, store, "visitDays", "day n")[0] == per_row
