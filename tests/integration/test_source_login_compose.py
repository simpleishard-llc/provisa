# Copyright (c) 2026 Kenneth Stott
# Canary: 167f538a-1a91-4722-a53c-a62e286f317d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2387 on the compose control plane (docker-compose.core.yml): db/source_login.sql creates
provisa_source from PROVISA_SOURCE_PG_PASSWORD, and a source signs in with it over TCP, as the
test configs' sources do. It is not the control plane's login, it reads and writes the demo and
test tables, and it reaches nothing of the control plane's own. A volume initialised before the
login existed gains it at its next start (postgres-source-login), and a rerun changes nothing."""

# Requirements: REQ-2387

from __future__ import annotations

import os
import socket
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from tests import source_login
from tests.compose_pull_retry import pull_images_with_retry

_REPO = Path(__file__).resolve().parents[2]
_CORE = str(_REPO / "docker-compose.core.yml")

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


# --- a volume initialised before the source login existed -----------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _Stack:
    """A compose project of its own on docker-compose.core.yml's postgres, on its own port."""

    def __init__(self, tmp: Path) -> None:
        self.project = f"srclogin-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.port = _free_port()
        self.env = {**os.environ, "PG_PORT": str(self.port)}
        # The init the volume had before the source login existed: init.sql alone, its
        # source_login.sql entry an empty file.
        empty = tmp / "empty.sql"
        empty.write_text("")
        self.before = tmp / "before-source-login.yml"
        self.before.write_text(
            "services:\n"
            "  postgres:\n"
            "    volumes:\n"
            f"      - {empty}:/docker-entrypoint-initdb.d/source_login.sql:ro\n"
        )

    def compose(self, *args: str, before: bool = False) -> subprocess.CompletedProcess:
        files = ["-f", _CORE, *(["-f", str(self.before)] if before else [])]
        return subprocess.run(
            ["docker", "compose", "-p", self.project, *files, *args],
            env=self.env,
            cwd=_REPO,
            capture_output=True,
            text=True,
            check=False,
        )

    def apply_source_login(self) -> None:
        """What a start does: postgres healthy, then postgres-source-login run to completion."""
        up = self.compose("up", "-d", "postgres-source-login")
        assert up.returncode == 0, up.stderr
        # Its exit code, whether it is still running or has exited. `docker compose wait` lists
        # only running containers, so a psql run that has already finished reads as "no
        # containers"; `docker wait` on the container's id reads an exited container's code too.
        ids = self.compose("ps", "--all", "--quiet", "postgres-source-login")
        assert ids.returncode == 0, ids.stderr
        (container,) = ids.stdout.split()
        done = subprocess.run(
            ["docker", "wait", container], capture_output=True, text=True, check=False
        )
        logs = self.compose("logs", "postgres-source-login").stdout
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == "0", logs

    def connect(self, user: str, password: str) -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1", port=self.port, user=user, password=password, dbname="provisa"
        )


@pytest.fixture
def old_volume(tmp_path) -> Iterator[_Stack]:
    stack = _Stack(tmp_path)
    pull_images_with_retry(
        ["docker", "compose", "-p", stack.project, "-f", _CORE],
        env=stack.env,
        services=["postgres", "postgres-source-login"],
    )
    try:
        up = stack.compose("up", "-d", "--wait", "postgres", before=True)
        assert up.returncode == 0, up.stderr
        # Stopped as a running install is before it pulls this change; the volume is kept.
        stopped = stack.compose("stop", "postgres", before=True)
        assert stopped.returncode == 0, stopped.stderr
        yield stack
    finally:
        stack.compose("down", "--volumes", "--remove-orphans")


def _grants(conn: psycopg.Connection) -> list[tuple]:
    """The source login's attributes, the ACLs of the demo schemas' objects and the default
    privileges: what the source login file sets."""
    return conn.execute(
        """
        SELECT 'role', rolname, rolsuper::text || rolcreatedb::text || rolcanlogin::text
          FROM pg_roles WHERE rolname = %(user)s
        UNION ALL
        SELECT 'rel', n.nspname || '.' || c.relname, coalesce(c.relacl::text, '')
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname IN ('public', 'analytics', 'pet_store') AND c.relkind IN ('r', 'v', 'S')
        UNION ALL
        SELECT 'nsp', nspname, coalesce(nspacl::text, '')
          FROM pg_namespace WHERE nspname IN ('public', 'analytics', 'pet_store')
        UNION ALL
        SELECT 'default', d.defaclobjtype::text || coalesce(n.nspname, ''), d.defaclacl::text
          FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
        ORDER BY 1, 2
        """,
        {"user": source_login.USER},
    ).fetchall()


def test_a_volume_made_before_the_source_login_gains_it_at_its_next_start(old_volume):
    stack = old_volume
    control = os.environ["PROVISA_PG_PASSWORD"]
    # The volume as it was: the demo's data, no source login.
    up = stack.compose("up", "-d", "--wait", "postgres")
    assert up.returncode == 0, up.stderr
    with stack.connect("provisa", control) as conn:
        assert conn.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname = %s", (source_login.USER,)
        ).fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM pet_store.pets").fetchone()[0] > 0

    stack.apply_source_login()

    with stack.connect(source_login.USER, source_login.password()) as conn:
        assert conn.execute("SELECT current_user").fetchone() == (source_login.USER,)
        for table in ("public.orders", "analytics.customer_segments", "pet_store.pets"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > 0
        with conn.transaction(force_rollback=True):
            (new_id,) = conn.execute(
                "INSERT INTO pet_store.pets (name, species, breed_name, price) "
                "VALUES ('Probe', 'cat', 'Siamese', 1.00) RETURNING id"
            ).fetchone()
            conn.execute("DELETE FROM pet_store.pets WHERE id = %s", (new_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM public.iceberg_tables")
    # A table the control-plane login makes later is the source login's too (default privileges).
    with stack.connect("provisa", control) as conn:
        conn.execute("CREATE TABLE pet_store.made_later (id int PRIMARY KEY)")
    with stack.connect(source_login.USER, source_login.password()) as conn:
        conn.execute("INSERT INTO pet_store.made_later VALUES (1)")
        assert conn.execute("SELECT id FROM pet_store.made_later").fetchall() == [(1,)]


def test_a_rerun_on_a_volume_that_has_the_login_changes_nothing(old_volume):
    stack = old_volume
    control = os.environ["PROVISA_PG_PASSWORD"]
    stack.apply_source_login()
    with stack.connect("provisa", control) as conn:
        first = _grants(conn)
    assert ("role", source_login.USER, "falsefalsetrue") in first

    # The next start: postgres restarted, the source login applied again.
    restarted = stack.compose("restart", "postgres")
    assert restarted.returncode == 0, restarted.stderr
    stack.apply_source_login()

    with stack.connect("provisa", control) as conn:
        assert _grants(conn) == first
    with stack.connect(source_login.USER, source_login.password()) as conn:
        assert conn.execute("SELECT count(*) FROM pet_store.pets").fetchone()[0] > 0
