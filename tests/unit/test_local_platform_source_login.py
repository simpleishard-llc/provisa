# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8e1f0a-5d27-4b96-9e4a-71f2c0d8b6e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2387: the local test platform's Postgres has the source login the docker stack's has.

A local_platform session's sources sign in as provisa_source (tests/source_login.py), and the
boot harness grants a launch's database to it (tests/integration/worker_boot_harness.py). The
platform's Postgres is created by tests/local_platform.py, which must create that login as the
stack's postgres does at init (db/source_login.sql), or every such session errors at setup with
``role "provisa_source" does not exist``."""

# Requirements: REQ-2387

from __future__ import annotations

import psycopg
import pytest

from tests import source_login
from tests.embedded_pg import start_local_postgres
from tests.local_platform import create_source_login

pytestmark = pytest.mark.unit


@pytest.fixture
def platform_pg():
    pg = start_local_postgres()
    try:
        create_source_login(pg.dsn())
        yield pg
    finally:
        pg.stop()


def test_source_login_reads_and_writes_what_the_control_plane_login_makes_in_public(platform_pg):
    with psycopg.connect(platform_pg.dsn(), autocommit=True) as admin:
        admin.execute("CREATE TABLE public.orders (id integer PRIMARY KEY, region text)")
        admin.execute("INSERT INTO public.orders VALUES (1, 'east')")
    with psycopg.connect(source_login.dsn("127.0.0.1", platform_pg.port), autocommit=True) as src:
        src.execute("INSERT INTO public.orders VALUES (2, 'west')")
        rows = src.execute("SELECT id, region FROM public.orders ORDER BY id").fetchall()
        superuser = src.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
    assert rows == [(1, "east"), (2, "west")]
    assert superuser == (False,)


def test_a_launch_database_can_be_opened_to_the_source_login(platform_pg):
    # What the boot harness does for each launch (WorkerBoot.create_database).
    with psycopg.connect(platform_pg.dsn(), autocommit=True) as admin:
        admin.execute('CREATE DATABASE "wboot_probe"')
        admin.execute(f'GRANT CONNECT ON DATABASE "wboot_probe" TO {source_login.USER}')
    with psycopg.connect(platform_pg.dsn("wboot_probe"), autocommit=True) as own:
        for statement in source_login.grant_statements("public"):
            own.execute(statement)
        own.execute("CREATE TABLE public.orders (id integer)")
    with psycopg.connect(
        source_login.dsn("127.0.0.1", platform_pg.port, "wboot_probe"), autocommit=True
    ) as src:
        assert src.execute("SELECT count(*) FROM public.orders").fetchone() == (0,)
