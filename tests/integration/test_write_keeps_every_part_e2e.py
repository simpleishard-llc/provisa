# Copyright (c) 2026 Kenneth Stott
# Canary: 0e93c7a4-6b5d-4f21-8d1c-a27f4b60e985
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An UPDATE or DELETE that reads another table writes the rows that match and no other, or is
refused by name (REQ-2074): a real server over a real PostgreSQL and a real MySQL source, asked over
HTTP and pgwire. Every assertion is on the rows read back from the source itself."""

# Requirements: REQ-2074

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa

from tests.helpers import config_write_grants
from tests.integration.test_write_admission_every_surface import _pgwire_send, _sql_http
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_SEED = {
    "wkp_people": [(1, "east"), (2, "west"), (3, "east")],
    "wkp_leavers": [(2, "gone"), (7, "gone")],
}
#: east_writer reads, and so writes, the rows of region east alone.
_ROLES = ["org_admin", "east_writer"]
#: The sources whose own UPDATE and DELETE take an ORDER BY and a LIMIT, each by its port.
_MYSQL_KIN = {"mysql": "MYSQL_PORT", "mariadb": "MARIADB_PORT"}
_SURFACES = {"sql_http": _sql_http, "pgwire": _pgwire_send}


def _table(source_id: str, domain_id: str, schema: str, name: str) -> dict:
    return {
        "source_id": source_id,
        "domain_id": domain_id,
        "schema": schema,
        "table": name,
        "columns": [
            {
                "name": "id",
                "data_type": "integer",
                "is_primary_key": True,
                "visible_to": _ROLES,
            },
            {"name": "region", "data_type": "varchar", "visible_to": _ROLES},
        ],
        "write_grants": config_write_grants(_ROLES, ["id", "region"]),
        "cache_ttl": 300,
    }


def _mysql_url(kind: str) -> str:
    return f"mysql+pymysql://root:provisa@127.0.0.1:{os.environ[_MYSQL_KIN[kind]]}/provisa"


# Of each test, not the module: a MySQL container is each test's own (tests/conftest.py).
@pytest.fixture(
    params=[
        "postgresql",
        pytest.param("mysql", marks=pytest.mark.requires_mysql),
        pytest.param("mariadb", marks=pytest.mark.requires_mariadb),
    ]
)
def served(request: pytest.FixtureRequest) -> Iterator[tuple[WorkerBoot, sa.Engine, str, str]]:
    """The server, its source's own connection, the domain its tables are served in and the
    source's type."""
    kind: str = request.param
    base = _config(_PG_HOST, _PG_PORT, "unused")
    if kind in _MYSQL_KIN:
        source_id, domain, schema = "shop-mysql", "shop", "provisa"
        extra: dict[str, Any] = {
            "sources": [
                *base["sources"],
                {
                    "id": source_id,
                    "type": kind,
                    "host": "127.0.0.1",
                    "port": int(os.environ[_MYSQL_KIN[kind]]),
                    "database": "provisa",
                    "username": "root",
                    "password": "provisa",
                },
            ],
            "domains": [*base["domains"], {"id": domain, "description": "MySQL source"}],
        }
    else:
        source_id, domain, schema, extra = "sales-pg", "sales", "public", {}
    extra["tables"] = [
        *base["tables"],
        *(_table(source_id, domain, schema, name) for name in _SEED),
    ]
    extra["roles"] = [
        {
            "id": "east_writer",
            "description": "Test role.",
            "capabilities": ["query_development", "full_results", "write"],
            "domain_access": ["*"],
        }
    ]
    extra["rls_rules"] = [
        {
            "description": "Test rule.",
            "table_id": "wkp_people",
            "role_id": "east_writer",
            "filter": "region = 'east'",
        }
    ]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config=extra,
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    source = sa.create_engine(
        _mysql_url(kind) if kind in _MYSQL_KIN else boot.url, isolation_level="AUTOCOMMIT"
    )
    try:
        with source.connect() as conn:
            for name in _SEED:
                conn.execute(sa.text(f"DROP TABLE IF EXISTS {name}"))
                conn.execute(
                    sa.text(f"CREATE TABLE {name} (id INT PRIMARY KEY, region VARCHAR(20))")
                )
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot, source, domain, kind
    finally:
        boot.cleanup()
        if kind in _MYSQL_KIN:  # PostgreSQL's go with the boot's database
            with source.connect() as conn:
                for name in _SEED:
                    conn.execute(sa.text(f"DROP TABLE IF EXISTS {name}"))
        source.dispose()


def _reset(source: sa.Engine) -> None:
    with source.connect() as conn:
        for name, seed in _SEED.items():
            conn.execute(sa.text(f"DELETE FROM {name}"))
            for at, region in seed:
                conn.execute(sa.text(f"INSERT INTO {name} VALUES (:i, :r)"), {"i": at, "r": region})


def _rows(source: sa.Engine) -> list[tuple[int, str]]:
    """The rows of the written table, at its source."""
    with source.connect() as conn:
        found = conn.execute(sa.text("SELECT id, region FROM wkp_people ORDER BY id"))
        return [(row[0], row[1]) for row in found]


#: Statements holding a part that is not carried: refused by name, and no row changes.
_REFUSED = [
    "DELETE FROM {p} AS a JOIN {l} AS b ON a.id = b.id",
    "DELETE FROM {p} AS a NATURAL JOIN {l}",
    "DELETE a FROM {p} AS a JOIN {l} AS b ON a.id = b.id",
    "UPDATE {p} AS a JOIN {l} AS b ON a.id = b.id SET region = 'gone'",
    "DELETE FROM {p} WHERE id IN (SELECT id FROM {l}) LIMIT 1",
    "UPDATE {p} AS a SET region = 'gone' FROM {l} AS b WHERE a.id = b.id ORDER BY a.id LIMIT 1",
    "DELETE FROM {p} WHERE id IN (SELECT id FROM ONLY {l})",
    "UPDATE {p} AS a SET region = 'gone' FROM ONLY {l} AS b WHERE a.id = b.id",
]
_WITHOUT_2 = [(1, "east"), (3, "east")]
_SET_2 = [(1, "east"), (2, "gone"), (3, "east")]
#: Statements that read another relation, and the rows each leaves.
_SERVED = {
    "DELETE FROM {p} AS a USING {l} AS b WHERE a.id = b.id": _WITHOUT_2,
    "WITH k AS (SELECT id FROM {l}) DELETE FROM {p} AS a USING k WHERE a.id = k.id": _WITHOUT_2,
    "DELETE FROM {p} WHERE id IN (SELECT id FROM {l})": _WITHOUT_2,
    "DELETE FROM {p} AS a USING (SELECT id FROM {p} ORDER BY id LIMIT 1) AS k WHERE a.id = k.id": [
        (2, "west"),
        (3, "east"),
    ],
    "UPDATE {p} AS a SET region = b.region FROM {l} AS b WHERE a.id = b.id": _SET_2,
    "WITH k AS (SELECT id FROM {l}) UPDATE {p} AS a SET region = 'gone' FROM k "
    "WHERE a.id = k.id": _SET_2,
}


#: An ORDER BY and a LIMIT, sent by a role: the rows each leaves where the source's own SQL takes
#: them, the role's row rule added; refused by name on any other source. The first row by region,
#: descending, is id 2's, which east_writer's rule holds back.
_BOUNDED = {
    ("org_admin", "DELETE FROM {p} ORDER BY region DESC, id LIMIT 1"): _WITHOUT_2,
    ("east_writer", "DELETE FROM {p} ORDER BY region DESC, id LIMIT 1"): [(2, "west"), (3, "east")],
    ("east_writer", "DELETE FROM {p} LIMIT 9"): [(2, "west")],
    ("org_admin", "DELETE FROM {p} WHERE id > 1 ORDER BY id DESC LIMIT 1"): [
        (1, "east"),
        (2, "west"),
    ],
    ("org_admin", "UPDATE {p} SET region = 'gone' ORDER BY region DESC, id LIMIT 1"): _SET_2,
    ("east_writer", "UPDATE {p} SET id = 13 ORDER BY id DESC LIMIT 1"): [
        (1, "east"),
        (2, "west"),
        (13, "east"),
    ],
}


def test_a_write_changes_the_rows_it_names_or_is_refused(served):
    boot, source, domain, kind = served
    asked = [
        *(("org_admin", s, None) for s in _REFUSED),
        *(("org_admin", s, left) for s, left in _SERVED.items()),
        *((r, s, left if kind in _MYSQL_KIN else None) for (r, s), left in _BOUNDED.items()),
    ]
    wrong = []
    for surface, send in _SURFACES.items():
        for role, statement, left in asked:
            _reset(source)
            sql = statement.format(p=f"{domain}.wkp_people", l=f"{domain}.wkp_leavers")
            accepted, said = send(boot, role, sql)
            held = _rows(source)
            if left is None:
                right = held == _SEED["wkp_people"] and not accepted and "does not take" in said
            else:
                right = held == left and accepted
            if not right:
                wrong.append((surface, role, sql, said, held))
    assert wrong == []
