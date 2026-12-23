# Copyright (c) 2026 Kenneth Stott
# Canary: 2f1a6c3e-7a0d-4f57-9c1b-5be0d7c4a913
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A credential saved as the credentials form saves it, and used by a source, is nowhere but in the
vault (REQ-2457 rules 1 and 6).

The value is a marker searched for in every answer, every log line, every span and every row of
the control plane's tables, the audit's among them: when the sign-in works, and when each family
of database driver is refused for a wrong password by a real server.
"""

# Requirements: REQ-2457

from __future__ import annotations

import base64
import json
import logging
import os
import uuid
from dataclasses import dataclass
from urllib.parse import quote

import asyncpg
import pytest
import pytest_asyncio

from tests.integration.test_source_password_vault import client  # noqa: F401  the booted app

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio(loop_scope="session")]

_HOST = "localhost"


@dataclass(frozen=True)
class Server:
    type: str
    port_variable: str
    database: str
    username: str


#: A login of its own: the control plane's is refused before anything connects (REQ-2387).
_FAMILIES = [
    pytest.param(Server("postgresql", "PG_PORT", "provisa", "req2457_absent"), id="postgresql"),
    pytest.param(
        Server("mariadb", "MARIADB_PORT", "provisa", "root"),
        id="mariadb",
        marks=pytest.mark.requires_mariadb,
    ),
    pytest.param(
        Server("sqlserver", "SQLSERVER_PORT", "master", "sa"),
        id="sqlserver",
        marks=pytest.mark.requires_sqlserver,
    ),
    pytest.param(
        Server("oracle", "ORACLE_PORT", "FREEPDB1", "system"),
        id="oracle",
        marks=pytest.mark.requires_oracle,
    ),
    pytest.param(
        Server("clickhouse", "CLICKHOUSE_26_PORT", "default", "default"),
        id="clickhouse",
        marks=pytest.mark.requires_clickhouse_26,
    ),
]


@pytest.fixture
def marker() -> str:
    """A value no redaction knows, with characters an address has to encode."""
    return f"zq7/{uuid.uuid4().hex}@x"


def _forms(marker: str) -> list[str]:
    """The marker as written, and as an address, a bytes column and base64 would hold it."""
    raw = marker.encode()
    return [marker, quote(marker, safe=""), raw.hex(), base64.b64encode(raw).decode()]


def _control_plane_text() -> str:
    """Every row of every table on the platform's and the organization's control planes."""
    from provisa.api.app import state

    assert state.admin_db is not None
    found = []
    for db in (state.admin_db, state.model_db):
        with db.engine.connect() as conn:
            tables = conn.exec_driver_sql(
                "SELECT quote_ident(schemaname) || '.' || quote_ident(tablename) FROM pg_tables "
                "WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
            ).fetchall()
            for (table,) in tables:
                rows = conn.exec_driver_sql(f"SELECT t::text FROM {table} t").fetchall()  # noqa: S608  # nosec B608
                found += [f"{table} {row}" for (row,) in rows]
    return "\n".join(found)


async def _save(client, name: str, value: str) -> str:  # noqa: F811
    """What the form's Save sends; the reference it is answered with."""
    from provisa.api.app import state

    answer = await client.put(
        f"/admin/orgs/{state.org_id}/secrets/{name}",
        json={"value": value, "description": "form", "hosts": [_HOST], "replace": False},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["reference"] == f"${{secret:{name}}}"
    return answer.text


async def _create(
    client,  # noqa: F811
    source_id: str,
    server: Server,
    name: str,
    mutation: str = "createSource",
) -> tuple[dict, str]:
    answer = await client.post(
        "/admin/graphql",
        json={
            "query": "mutation($input: SourceInput!) "
            f"{{ {mutation}(input: $input) {{ success message code params }} }}",
            "variables": {
                "input": {
                    "id": source_id,
                    "type": server.type,
                    "host": _HOST,
                    "port": int(os.environ[server.port_variable]),
                    "database": server.database,
                    "username": server.username,
                    "password": f"${{secret:{name}}}",
                }
            },
        },
    )
    body = answer.json()
    assert "errors" not in body, body["errors"]
    return body["data"][mutation], answer.text


def _expect_nowhere(marker: str, name: str, answers: list[str], caplog, spans) -> None:
    kept = _control_plane_text()
    traced = [span.to_json() for span in spans.get_finished_spans()]
    # Each place holds something of this run, so a search of it that finds nothing says something.
    assert name in kept and traced and caplog.records
    places = {
        "answers": "\n".join(answers),
        "logs": caplog.text,
        "log records": "\n".join(json.dumps(vars(r), default=repr) for r in caplog.records),
        "spans": "\n".join(traced),
        "control plane": kept,
    }
    assert not [where for where, text in places.items() if any(f in text for f in _forms(marker))]


@pytest.mark.parametrize("server", _FAMILIES)
async def test_a_wrong_password_is_told_and_never_repeated(
    client,  # noqa: F811
    server,
    marker,
    caplog,
    otel_spans,
):
    name = f"MARKER_{server.type.upper()}"
    source_id = f"req2457_{server.type}"
    with caplog.at_level(logging.DEBUG):
        saved = await _save(client, name, marker)
        result, answer = await _create(client, source_id, server, name)
    assert result["success"] is False
    assert result["code"] == "schema.source_sign_in_failed", result
    _expect_nowhere(marker, name, [saved, answer], caplog, otel_spans)


@pytest.mark.parametrize(
    ("server", "read"),
    [
        pytest.param(
            Server("redshift", "PG_PORT", "provisa", "req2457_absent"),
            '{ availableSchemas(sourceId: "%s") }',
            id="sqlalchemy",
        ),
        pytest.param(
            Server("mongodb", "MONGO_PORT", "admin", "req2457_absent"),
            """{ mongoPipelinePreview(sourceId: "%s", arguments: [],
                 nativeQuery: "{\\"inputCollection\\": \\"c\\", \\"pipeline\\": []}") { error } }""",
            id="mongodb",
            marks=pytest.mark.requires_mongodb,
        ),
    ],
)
async def test_a_type_not_signed_in_to_when_it_is_saved_says_so_when_it_is_read(
    client,  # noqa: F811
    server,
    read,
    marker,
    caplog,
    otel_spans,
    monkeypatch,
):
    """SQLAlchemy's drivers, and a type with no driver, connect at the first read."""
    from provisa.executor.drivers import registry

    # The test PostgreSQL has no certificate, and Redshift's dialect sends no password without
    # one: the same driver under PostgreSQL's dialect does.
    made = registry._make_sqlalchemy
    monkeypatch.setattr(registry, "_make_sqlalchemy", lambda _name: made("postgresql+psycopg2"))
    name = f"MARKER_{server.type.upper()}"
    source_id = f"req2457_{server.type}"
    with caplog.at_level(logging.DEBUG):
        saved = await _save(client, name, marker)
        result, answer = await _create(client, source_id, server, name)
        answered = await client.post("/admin/graphql", json={"query": read % source_id})
    try:
        assert result["success"] is True, result
        told = answered.json()
        failed = told.get("errors") or told["data"]["mongoPipelinePreview"]["error"]
        assert "the sign-in failed" in str(failed), answered.text
        _expect_nowhere(marker, name, [saved, answer, answered.text], caplog, otel_spans)
    finally:
        await _delete(client, source_id)


async def _delete(client, source_id: str) -> None:  # noqa: F811
    await client.post(
        "/admin/graphql",
        json={"query": f'mutation {{ deleteSource(id: "{source_id}") {{ success }} }}'},
    )


@pytest_asyncio.fixture(loop_scope="session")
async def a_login(marker):
    """A login of the test PostgreSQL whose password is the marker."""
    admin = await asyncpg.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ["PG_PORT"]),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ["PG_PASSWORD"],
        database="provisa",
    )
    login = f"req2457_{uuid.uuid4().hex[:8]}"
    await admin.execute(f"CREATE ROLE {login} LOGIN PASSWORD '{marker}'")
    try:
        yield login
    finally:
        await admin.execute(f"DROP ROLE {login}")
        await admin.close()


async def test_a_sign_in_that_works_leaves_the_password_in_the_vault_alone(
    client,  # noqa: F811
    a_login,
    marker,
    caplog,
    otel_spans,
):
    server = Server("postgresql", "PG_PORT", "provisa", a_login)
    with caplog.at_level(logging.DEBUG):
        saved = await _save(client, "MARKER_WORKS", marker)
        result, answer = await _create(client, "req2457_works", server, "MARKER_WORKS")
        listed = await client.post(
            "/admin/graphql",
            json={"query": '{ availableSchemas(sourceId: "req2457_works") }'},
        )
    try:
        assert result["success"] is True, result
        assert "errors" not in listed.json(), listed.text
        _expect_nowhere(marker, "MARKER_WORKS", [saved, answer, listed.text], caplog, otel_spans)
    finally:
        await _delete(client, "req2457_works")


@pytest.mark.parametrize("works", [True, False], ids=["right", "wrong"])
async def test_a_source_changed_to_a_new_credential_does_not_repeat_it(
    client,  # noqa: F811
    a_login,
    marker,
    caplog,
    otel_spans,
    works,
):
    """An update stores the source, reopens its pool, attaches it to the engine and rebuilds."""
    source_id = "req2457_changed"
    server = Server("postgresql", "PG_PORT", "provisa", a_login)
    name = f"MARKER_{'RIGHT' if works else 'WRONG'}"
    sent = marker if works else f"{marker}-wrong"
    await _save(client, f"FIRST_{works}".upper(), marker)
    first, _ = await _create(client, source_id, server, f"FIRST_{works}".upper())
    assert first["success"] is True, first
    caplog.clear()
    otel_spans.clear()
    try:
        with caplog.at_level(logging.DEBUG):
            saved = await _save(client, name, sent)
            result, answer = await _create(client, source_id, server, name, "updateSource")
            listed = await client.post(
                "/admin/graphql",
                json={"query": f'{{ availableSchemas(sourceId: "{source_id}") }}'},
            )
        assert result["success"] is True, result
        if works:
            assert listed.json()["data"]["availableSchemas"], listed.text
        _expect_nowhere(marker, name, [saved, answer, listed.text], caplog, otel_spans)
    finally:
        await _delete(client, source_id)
