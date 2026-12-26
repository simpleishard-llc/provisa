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
from collections.abc import Callable, Iterator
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
                "visible_to": ["org_admin"],
            },
            {"name": "region", "data_type": "varchar", "visible_to": ["org_admin"]},
        ],
        "write_grants": config_write_grants(["org_admin"], ["id", "region"]),
        "cache_ttl": 300,
    }


def _mysql_url() -> str:
    return f"mysql+pymysql://root:provisa@127.0.0.1:{os.environ['MYSQL_PORT']}/provisa"


@pytest.fixture(
    scope="module",
    params=["postgresql", pytest.param("mysql", marks=pytest.mark.requires_mysql)],
)
def served(request: pytest.FixtureRequest) -> Iterator[tuple[WorkerBoot, sa.Engine, str]]:
    """The server, its source's own connection, and the domain its tables are served in."""
    kind: str = request.param
    base = _config(_PG_HOST, _PG_PORT, "unused")
    if kind == "mysql":
        source_id, domain, schema = "shop-mysql", "shop", "provisa"
        extra: dict[str, Any] = {
            "sources": [
                *base["sources"],
                {
                    "id": source_id,
                    "type": "mysql",
                    "host": "127.0.0.1",
                    "port": int(os.environ["MYSQL_PORT"]),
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
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config=extra,
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    source = sa.create_engine(
        _mysql_url() if kind == "mysql" else boot.url, isolation_level="AUTOCOMMIT"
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
        yield boot, source, domain
    finally:
        boot.cleanup()
        if kind == "mysql":  # PostgreSQL's go with the boot's database
            with source.connect() as conn:
                for name in _SEED:
                    conn.execute(sa.text(f"DROP TABLE IF EXISTS {name}"))
        source.dispose()


@pytest.fixture
def rows(served) -> Callable[[], list[tuple[int, str]]]:
    """The tables reset to their seed, and a reader of the written one's rows at the source."""
    _boot, source, _domain = served
    with source.connect() as conn:
        for name, seed in _SEED.items():
            conn.execute(sa.text(f"DELETE FROM {name}"))
            for at, region in seed:
                conn.execute(sa.text(f"INSERT INTO {name} VALUES (:i, :r)"), {"i": at, "r": region})

    def read() -> list[tuple[int, str]]:
        with source.connect() as conn:
            found = conn.execute(sa.text("SELECT id, region FROM wkp_people ORDER BY id"))
            return [(row[0], row[1]) for row in found]

    return read


_KEPT = _SEED["wkp_people"]
_WITHOUT_2 = [(1, "east"), (3, "east")]
_SET_2 = [(1, "east"), (2, "gone"), (3, "east")]
_FIRST_GONE = [(2, "west"), (3, "east")]


@pytest.mark.parametrize("surface", sorted(_SURFACES))
@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM {p} AS a JOIN {l} AS b ON a.id = b.id",
        "DELETE FROM {p} AS a NATURAL JOIN {l}",
        "DELETE a FROM {p} AS a JOIN {l} AS b ON a.id = b.id",
        "DELETE FROM {p} ORDER BY id LIMIT 1",
        "UPDATE {p} AS a JOIN {l} AS b ON a.id = b.id SET region = 'gone'",
        "UPDATE {p} SET region = 'gone' ORDER BY id LIMIT 1",
    ],
)
def test_a_part_that_is_not_carried_is_refused_and_no_row_changes(served, rows, surface, sql):
    boot, _source, domain = served
    asked = sql.format(p=f"{domain}.wkp_people", l=f"{domain}.wkp_leavers")
    accepted, said = _SURFACES[surface](boot, "org_admin", asked)
    assert rows() == _KEPT, said
    assert not accepted and "does not take" in said, said


@pytest.mark.parametrize("surface", sorted(_SURFACES))
@pytest.mark.parametrize(
    ("sql", "left"),
    [
        ("DELETE FROM {p} AS a USING {l} AS b WHERE a.id = b.id", _WITHOUT_2),
        (
            "WITH k AS (SELECT id FROM {l}) DELETE FROM {p} AS a USING k WHERE a.id = k.id",
            _WITHOUT_2,
        ),
        ("DELETE FROM {p} WHERE id IN (SELECT id FROM {l})", _WITHOUT_2),
        (
            "DELETE FROM {p} AS a USING (SELECT id FROM {p} ORDER BY id LIMIT 1) AS k "
            "WHERE a.id = k.id",
            _FIRST_GONE,
        ),
        ("UPDATE {p} AS a SET region = b.region FROM {l} AS b WHERE a.id = b.id", _SET_2),
        (
            "WITH k AS (SELECT id FROM {l}) UPDATE {p} AS a SET region = 'gone' FROM k "
            "WHERE a.id = k.id",
            _SET_2,
        ),
    ],
)
def test_a_write_that_reads_another_table_writes_the_rows_that_match(
    served, rows, surface, sql, left
):
    boot, _source, domain = served
    asked = sql.format(p=f"{domain}.wkp_people", l=f"{domain}.wkp_leavers")
    accepted, said = _SURFACES[surface](boot, "org_admin", asked)
    assert accepted, said
    assert rows() == left
