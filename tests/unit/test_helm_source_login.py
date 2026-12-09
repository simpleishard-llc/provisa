# Copyright (c) 2026 Kenneth Stott
# Canary: 93e8a81d-5ed9-4564-8e45-3e704724d29a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2387 in the Helm chart: its PostgreSQL sources (sales-pg, analytics-pg) sign in as
provisa_source, never the control plane's own login. The provisa deployment's source-login init
container applies the chart's copy of db/source_login.sql (byte for byte the same file) with the
schemas the chart's init.sql makes for those sources, signing in as the control-plane login; the
login's password is the operator's Secret's source-pg-password. Applied to a database the chart's
init.sql made, the file runs clean and the login reads the sources' tables."""

# Requirements: REQ-2387

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psycopg
import pytest
import yaml

from provisa.core import control_plane_pg as cp
from tests import source_login
from tests.unit.test_helm_auth import _LOCAL, CHART, _documents, _render

_REPO = Path(__file__).resolve().parents[2]
_SECRET = "provisa-credentials"
_SOURCES = ("sales-pg", "analytics-pg")


def _rendered() -> list[dict]:
    done = _render(*_LOCAL)
    assert done.returncode == 0, done.stderr
    return _documents(done.stdout)


def _named(docs: list[dict], kind: str, name: str) -> dict:
    (doc,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return doc


def _pod(docs: list[dict]) -> dict:
    return _named(docs, "Deployment", "rel-provisa")["spec"]["template"]["spec"]


def _init_container(docs: list[dict]) -> dict:
    (container,) = [c for c in _pod(docs)["initContainers"] if c["name"] == "source-login"]
    return container


def _secret_env(container: dict) -> dict[str, tuple[str, str]]:
    return {
        e["name"]: (e["valueFrom"]["secretKeyRef"]["name"], e["valueFrom"]["secretKeyRef"]["key"])
        for e in container["env"]
        if "secretKeyRef" in e.get("valueFrom", {})
    }


def _schemas(command: list[str]) -> list[str]:
    (given,) = [a for a in command if a.startswith("source_schemas=")]
    assert command[command.index(given) - 1] == "-v"
    return given.removeprefix("source_schemas=").split(",")


def _provisa_yaml(docs: list[dict]) -> dict:
    return yaml.safe_load(_named(docs, "ConfigMap", "rel-config")["data"]["provisa.yaml"])


def test_the_charts_copy_is_db_source_login_sql_byte_for_byte():
    chart = (CHART / "files" / "source_login.sql").read_bytes()
    assert chart == (_REPO / "db" / "source_login.sql").read_bytes()


def test_the_chart_ships_the_file_unchanged():
    data = _named(_rendered(), "ConfigMap", "rel-source-login")["data"]
    assert data["source_login.sql"] == (CHART / "files" / "source_login.sql").read_text()


def test_an_init_container_applies_it_once_the_database_answers():
    docs = _rendered()
    pod = _pod(docs)
    names = [c["name"] for c in pod["initContainers"]]
    assert names.index("wait-for-db") < names.index("source-login")
    container = _init_container(docs)
    command = container["command"]
    assert command[0] == "psql"
    assert "ON_ERROR_STOP=1" in command
    assert command[command.index("-h") + 1] == "rel-postgresql"
    assert command[command.index("-U") + 1] == "provisa"
    assert command[command.index("-d") + 1] == "provisa"
    (mount,) = container["volumeMounts"]
    assert command[command.index("-f") + 1] == f"{mount['mountPath']}/source_login.sql"
    (volume,) = [v for v in pod["volumes"] if v["name"] == mount["name"]]
    assert volume["configMap"]["name"] == "rel-source-login"
    # Signs in as the control-plane login; sets the source login's password from its own key.
    assert _secret_env(container) == {
        "PGPASSWORD": (_SECRET, "pg-password"),
        cp.SOURCE_PASSWORD_ENV: (_SECRET, "source-pg-password"),
    }


def test_it_gives_the_login_exactly_the_schemas_the_charts_sources_read():
    docs = _rendered()
    read = {t["schema"] for t in _provisa_yaml(docs)["tables"] if t["source_id"] in _SOURCES}
    assert sorted(_schemas(_init_container(docs)["command"])) == sorted(read)


def test_the_postgresql_sources_sign_in_as_the_source_login():
    docs = _rendered()
    sources = {s["id"]: s for s in _provisa_yaml(docs)["sources"]}
    for sid in _SOURCES:
        assert sources[sid]["username"] == source_login.USER
        assert sources[sid]["password"] == "${env:" + cp.SOURCE_PASSWORD_ENV + "}"
    (app,) = [c for c in _pod(docs)["containers"] if c["name"] == "provisa"]
    assert _secret_env(app)[cp.SOURCE_PASSWORD_ENV] == (_SECRET, "source-pg-password")


# --- the file on a database the chart's init.sql made ---------------------------------------------


@pytest.fixture(scope="module")
def chart_plane(tmp_path_factory):
    """A control plane of this module's own (the chart's init.sql sets the provisa role's
    search_path) with a database ``chart`` made by the chart's rendered init.sql."""
    datadir = str(tmp_path_factory.mktemp("helmsrc") / "cp")
    host, port, password = cp.start(datadir)
    docs = _rendered()
    init_sql = _named(docs, "ConfigMap", "rel-init-sql")["data"]["init.sql"]
    with psycopg.connect(
        host=host, port=port, user="provisa", password=password, dbname="postgres"
    ) as conn:
        conn.autocommit = True
        conn.execute("CREATE DATABASE chart OWNER provisa")
    with psycopg.connect(
        host=host, port=port, user="provisa", password=password, dbname="chart"
    ) as conn:
        conn.execute(init_sql)
    yield host, port, password, _init_container(docs)["command"]
    cp.stop(datadir)


def _apply(chart_plane, command: list[str], source_password: str) -> subprocess.CompletedProcess:
    """The init container's command, its host and file swapped for this plane's and the chart's."""
    from pixeltable_pgserver.postgres_server import POSTGRES_BIN_PATH

    host, port, password, _ = chart_plane
    args = list(command)
    args[0] = str(POSTGRES_BIN_PATH / "psql")
    args[args.index("-h") + 1] = host
    args[args.index("-p") + 1] = str(port)
    args[args.index("-d") + 1] = "chart"
    args[args.index("-f") + 1] = str(CHART / "files" / "source_login.sql")
    env = {**os.environ, "PGPASSWORD": password, cp.SOURCE_PASSWORD_ENV: source_password}
    return subprocess.run(args, env=env, capture_output=True, text=True, check=False)


def test_on_the_charts_database_it_runs_clean_and_the_login_reads_the_sources(chart_plane):
    host, port, _, command = chart_plane
    first = _apply(chart_plane, command, "chart-source-pw")
    assert first.returncode == 0, first.stderr
    # Every start applies it again: a rerun on a database that has the login succeeds too.
    again = _apply(chart_plane, command, "chart-source-pw")
    assert again.returncode == 0, again.stderr
    with psycopg.connect(
        host=host, port=port, user=source_login.USER, password="chart-source-pw", dbname="chart"
    ) as conn:
        for table in ("public.orders", "public.customers", "analytics.customer_segments"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() is not None


def test_on_the_charts_database_a_schema_it_lacks_fails_the_run(chart_plane):
    """No schema is skipped: the demo's pet_store, which the chart does not make, fails it."""
    _, _, _, command = chart_plane
    args = list(command)
    args[args.index(next(a for a in args if a.startswith("source_schemas=")))] = (
        "source_schemas=public,analytics,pet_store"
    )
    done = _apply(chart_plane, args, "chart-source-pw")
    assert done.returncode != 0
    assert 'schema "pet_store" does not exist' in done.stderr
