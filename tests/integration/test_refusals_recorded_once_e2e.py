# Copyright (c) 2026 Kenneth Stott
# Canary: 6f2d8a41-c3b7-4e95-8a10-7d4e2b9f0c63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every refusal is one 403 row of ``query_audit_log`` naming its table (REQ-1386), and no other
row records it.

The approval hook's denials are read on test_approval_hook_every_transport's deployment: a read and
a write over HTTP SQL, GraphQL and pgwire, a COPY and an ingest push. A write refused while it runs
is read on a deployment of its own, whose Reversible environment keeps its mutations: an INSERT
that names no key column is refused as it is kept, past every check before it runs. pgwire cannot
select an environment, so that refusal is read over HTTP SQL."""

# Requirements: REQ-203, REQ-1386, REQ-1942

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.test_approval_hook_every_transport import (
    _REASON,
    _ROLE,
    _SEED,
    deployments,  # noqa: F401 - the module's fixture
    policy,  # noqa: F401 - the module's fixture
    served_policy,  # noqa: F401 - the module's fixture
    server,  # noqa: F401 - the module's fixture
    source,  # noqa: F401 - the module's fixture
)
from tests.integration.test_row_filter_every_transport import _http
from tests.integration.test_write_admission_every_surface import _SURFACES, _copy_in, _pgwire
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]


class _Log:
    """The deployment's audit log, from its last mark, in every org schema that holds one."""

    def __init__(self, engine: sa.Engine, table: str) -> None:
        self._engine = engine
        with engine.connect() as conn:
            self._schemas = list(
                conn.execute(
                    sa.text(
                        "SELECT table_schema FROM information_schema.tables "
                        "WHERE table_name = 'query_audit_log' AND table_schema LIKE 'org%'"
                    )
                ).scalars()
            )
            self._table = {
                schema: conn.execute(
                    sa.text(f'SELECT id FROM "{schema}".registered_tables WHERE table_name = :t'),
                    {"t": table},
                ).scalar_one_or_none()
                for schema in self._schemas
            }
        self._since: dict[str, int] = {}
        self.mark()

    def mark(self) -> None:
        """Read the log from here on."""
        self._since = {
            schema: max((row[1] for row in self._rows() if row[0] == schema), default=since)
            for schema, since in ((s, self._since.get(s, 0)) for s in self._schemas)
        }

    def _rows(self) -> list[tuple]:
        rows: list[tuple] = []
        with self._engine.connect() as conn:
            for schema in self._schemas:
                rows += [
                    (schema, *row)
                    for row in conn.execute(
                        sa.text(
                            "SELECT id, role_id, table_ids, status_code "
                            f'FROM "{schema}".query_audit_log WHERE id > :since ORDER BY id'
                        ),
                        {"since": self._since.get(schema, 0)},
                    )
                ]
        return rows

    def outcomes(self, want: int) -> list[tuple[int, str, bool]]:
        """Each row since the last mark that is not a statement served: its status, its role and
        whether it names the table. The writer has its own thread, so the log is read until it
        holds ``want`` such rows and has been still for two seconds."""
        ends = time.monotonic() + 30
        still_since, last = time.monotonic(), self._rows()
        while time.monotonic() < ends:
            time.sleep(0.1)
            now = self._rows()
            if now != last:
                still_since, last = time.monotonic(), now
            enough = sum(row[4] != 200 for row in now) >= want
            if enough and time.monotonic() - still_since > 2:
                break
        return [
            (status, role, [int(i) for i in ids] == [self._table[schema]])
            for schema, _, role, ids, status in last
            if status != 200
        ]


@pytest.fixture
def log(server):  # noqa: F811
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    yield lambda table="orders": _Log(engine, table)
    engine.dispose()


_ONE_DENIAL = [(403, _ROLE, True)]


def _read_graphql(boot) -> str:
    status, body = _http(boot, _ROLE, "POST", "/data/graphql", {"query": "{ s__orders { id } }"})
    assert status == 403, (status, body)
    return body


def _read_sql_http(boot) -> str:
    status, body = _http(boot, _ROLE, "POST", "/data/sql", {"sql": "SELECT id FROM sales.orders"})
    assert status == 403, (status, body)
    return body


def _read_pgwire(boot) -> str:
    import psycopg

    with _pgwire(boot, _ROLE) as conn, pytest.raises(psycopg.Error) as refused:
        conn.execute("SELECT id FROM sales.orders")
    return str(refused.value)


#: Each read sent once: a refusal per request.
_ONE_READ = {"graphql": _read_graphql, "sql_http": _read_sql_http, "pgwire": _read_pgwire}


@pytest.mark.parametrize("transport", sorted(_ONE_READ))
def test_a_read_the_hook_denies_is_one_denial(server, policy, log, transport):  # noqa: F811
    audit = log()
    policy.deny()
    assert _REASON in _ONE_READ[transport](server)
    assert audit.outcomes(1) == _ONE_DENIAL


@pytest.mark.parametrize("surface", ["graphql", "sql_http", "pgwire"])
def test_a_write_the_hook_denies_is_one_denial(server, policy, source, log, surface):  # noqa: F811
    audit = log()
    policy.deny()
    accepted, answer = _SURFACES[surface].delete(server, _ROLE, 1)
    assert not accepted and _REASON in answer, answer
    assert audit.outcomes(1) == _ONE_DENIAL
    assert source() == _SEED


def test_a_bulk_load_the_hook_denies_names_its_table(server, policy, source, log):  # noqa: F811
    import psycopg

    audit = log()
    policy.deny()
    with pytest.raises(psycopg.Error, match=_REASON):
        _copy_in(server, _ROLE, ["50\teast"])
    assert audit.outcomes(1) == _ONE_DENIAL
    assert source() == _SEED


def test_a_push_the_hook_denies_names_its_table(server, policy, log):  # noqa: F811
    audit = log("pushed_events")
    policy.deny()
    body = [{"ext_id": "a", "region": "east"}]
    status, answer = _http(server, _ROLE, "POST", "/data/ingest/pushed/pushed_events", body)
    assert status == 403 and _REASON in answer, answer
    assert audit.outcomes(1) == _ONE_DENIAL


# --- a write refused while it runs ---------------------------------------------------------------


@pytest.fixture(scope="module")
def kept():
    """A deployment whose environment ``kept`` keeps its mutations (Reversible) of ``orders``,
    applied by its key ``id``."""
    boot = WorkerBoot(
        1,
        pg_host=os.environ.get("PG_HOST", "localhost"),
        pg_port=int(os.environ.get("PG_PORT", "5432")),
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    from tests.helpers import config_write_grants

    boot._extra_config = {
        "tables": [
            {
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "is_primary_key": True,
                        "visible_to": [_ROLE],
                    },
                    {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
                "write_grants": config_write_grants([_ROLE], ["id", "region"]),
            }
        ],
    }
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        status, body = _env_call(
            boot,
            "POST",
            f"/admin/orgs/{boot.org_id}/environments",
            {"name": "kept", "data_mode": "inherit"},
        )
        assert status == 200, body
        status, body = _env_call(
            boot,
            "PATCH",
            f"/admin/orgs/{boot.org_id}/environments/kept/data",
            {"mutation_handling": "reversible"},
        )
        assert status == 200, body
        yield boot
    finally:
        boot.cleanup()


def _env_call(boot, method: str, path: str, body=None, env: str | None = None) -> tuple[int, str]:
    headers = {"Content-Type": "application/json", "x-provisa-role": _ROLE}
    if env is not None:
        headers["x-provisa-env"] = env
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


#: An INSERT naming no key column: admitted, and refused as it is kept. Over GraphQL the same INSERT
#: is written to the source, past the environment, which REQ-1942 forbids: a defect of its own,
#: reported apart (only pipeline.route_governed keeps a Reversible environment's mutations). Until
#: it is fixed no GraphQL write here is refused while it runs.
_KEPT_WRITES = {
    "sql_http": ("/data/sql", {"sql": "INSERT INTO sales.orders (region) VALUES ('north')"}),
}


@pytest.mark.parametrize("surface", sorted(_KEPT_WRITES))
def test_a_write_refused_while_it_runs_is_one_denial(kept, surface):
    engine = sa.create_engine(kept.url, isolation_level="AUTOCOMMIT")
    try:
        audit = _Log(engine, "orders")
        path, body = _KEPT_WRITES[surface]
        status, answer = _env_call(kept, "POST", path, body, env="kept")
        assert status == 403 and "names every key column" in answer, (status, answer)
        assert audit.outcomes(1) == _ONE_DENIAL
    finally:
        engine.dispose()
