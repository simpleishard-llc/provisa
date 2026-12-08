# Copyright (c) 2026 Kenneth Stott
# Canary: 167f538a-1a91-4722-a53c-a62e286f317d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2387 on the compose control plane (docker-compose.core.yml): db/init.sql creates
provisa_source from PROVISA_SOURCE_PG_PASSWORD, and a source signs in with it over TCP, as the
test configs' sources do. It is not the control plane's login, it reads and writes the demo and
test tables, and it reaches nothing of the control plane's own."""

# Requirements: REQ-2387

from __future__ import annotations

import os

import psycopg
import pytest

from tests import source_login

pytestmark = [pytest.mark.integration]


def _connect(pg, user: str, password: str) -> psycopg.Connection:
    return psycopg.connect(
        host=pg["host"], port=pg["port"], user=user, password=password, dbname="provisa"
    )


def test_the_source_login_signs_in_with_its_own_password(docker_postgres):
    with psycopg.connect(
        source_login.dsn(docker_postgres["host"], docker_postgres["port"])
    ) as conn:
        user, superuser = conn.execute(
            "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
    assert user == source_login.USER != "provisa"
    assert superuser is False


def test_the_control_planes_password_does_not_sign_it_in(docker_postgres):
    control = os.environ["PROVISA_PG_PASSWORD"]
    assert control != source_login.password()
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        _connect(docker_postgres, source_login.USER, control)


def test_it_reads_and_writes_the_demo_and_test_tables(docker_postgres):
    with _connect(docker_postgres, **_login()) as conn:
        for table in ("public.orders", "analytics.customer_segments", "pet_store.pets"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > 0
        with conn.transaction(force_rollback=True):
            (new_id,) = conn.execute(
                "INSERT INTO pet_store.pets (name, species, breed_name, price) "
                "VALUES ('Probe', 'cat', 'Siamese', 1.00) RETURNING id"
            ).fetchone()
            conn.execute("DELETE FROM pet_store.pets WHERE id = %s", (new_id,))
            conn.execute("UPDATE public.orders SET status = status WHERE id = 1")


def test_it_reaches_nothing_of_the_control_planes_own(docker_postgres):
    with _connect(docker_postgres, **_login()) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM public.iceberg_tables")


def _login() -> dict[str, str]:
    return {"user": source_login.USER, "password": source_login.password()}
