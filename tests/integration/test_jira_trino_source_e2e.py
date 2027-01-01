# Copyright (c) 2026 Kenneth Stott
# Canary: 0c3f9a52-6d1e-4b7a-9e25-8a4f17c2d6b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Jira on Trino, LIVE, through Trino's built-in PostgreSQL connector (REQ-2486, REQ-2069).

A ``postgresql`` catalog built by ``TrinoJiraConnector`` is pointed at the source's bundled
``pgwire-jira`` server -- the endpoint DuckDB, Postgres and ClickHouse attach -- and the test
settles that:

- the PostgreSQL JDBC driver's metadata queries list the registered form as a table of the
  source's schema, with every column the server serves for it, in order and typed;
- a filtered read through Trino returns exactly the rows the replica path reads through the same
  server with the same filter (``pgwire_replica.load_through_server``), and those are the
  issues the filter names.

Each step names the statement it failed on and attaches the end of the adapter's own log.

The Jira site
-------------
No Jira site is reachable from CI, so the site is played by a local HTTPS server answering the
REST v3 calls the adapter makes for a read, in the shapes of the adapter's own ``FakeJira``
(calcite ``jira/src/test``). It answers a search from the form's project and issue type alone
and refuses any call it does not play by name; the adapter keeps every filter itself
(``Jql``: what is sent only narrows what Jira returns). A Jira site address must be https
(``jira.jira_site_url``), so the server has a certificate of its own and the adapter's JVM
trusts it through ``JAVA_TOOL_OPTIONS`` (which ``pgwire_replica.org_jvm_environment`` keeps).

Reachability
------------
Trino runs in a container and the adapter on the test host. For the life of its endpoint this
module sets ``PROVISA_PGWIRE_BIND_HOST`` and ``PROVISA_PGWIRE_ENGINE_HOST`` as
``test_govdata_trino_source_e2e`` does: on Linux (CI) both are the default bridge's gateway; on
Docker Desktop the adapter stays on loopback and Trino reaches it as ``host.docker.internal``.
The site stays on loopback: only the adapter dials it.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import ipaddress
import json
import os
import re
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.conftest import as_deployment_org, deployment_org_on_this_node

pytestmark = [pytest.mark.integration]

_SOURCE_ID = "jira-trino-itest"
_CATALOG = "jira_trino_itest"
_SCHEMA = "jira_trino_itest"  # pgwire_replica.schema_name: the source id, "-" as "_"
_TABLE = "task"
_EMAIL = "bot@example.com"
_TOKEN = "t0ken"
_START_SECONDS = 600

_TRINO_HOST = os.environ.get("TRINO_HOST", "localhost")
_TRINO_PORT = int(os.environ.get("TRINO_PORT", "8080"))

# -- the Jira site -----------------------------------------------------------------------------

_API = "/rest/api/3"
_FORM_IN_JQL = re.compile(r'project = "(\w+)" AND issuetype = (\d+)')


def _field(fid: str, name: str, schema: dict, required: bool = False) -> dict:
    return {"fieldId": fid, "key": fid, "name": name, "required": required, "schema": schema}


_ISSUE_TYPES = {
    "issueTypes": [
        {"id": "10001", "name": "Task", "subtask": False},
        {"id": "10002", "name": "Sub-task", "subtask": True},
    ]
}
_FORM_FIELDS = [
    _field("summary", "Summary", {"type": "string", "system": "summary"}, True),
    _field("issuetype", "Issue Type", {"type": "issuetype"}, True),
    _field("project", "Project", {"type": "project"}, True),
    _field("description", "Description", {"type": "string"}),
    _field("labels", "Labels", {"type": "array", "items": "string"}),
    _field("customfield_10016", "Story Points", {"type": "number", "custom": "x:float"}),
    _field("customfield_10020", "Severity", {"type": "option", "custom": "x:select"}),
    _field("duedate", "Due date", {"type": "date"}),
]
_ALL_FIELDS = [
    {"id": "status", "name": "Status", "schema": {"type": "status"}},
    {"id": "customfield_10016", "name": "Story Points", "schema": {"type": "number"}},
    {"id": "customfield_10020", "name": "Severity", "schema": {"type": "option"}},
]

# (summary, story points, severity, due date, status) of the Task issues of project ABC.
_TASKS = [
    ("Rotate the keys", 5.0, "High", "2026-10-05", "To Do"),
    ("Fix the login page", 2.0, "High", "2026-10-06", "Done"),
    ("Write the runbook", 8.0, "Low", "2026-10-07", "To Do"),
    ("Patch the kernel", 13.0, "High", "2026-10-08", "In Progress"),
    ("Tidy the backlog", 1.0, "Low", "2026-10-09", "To Do"),
]
# The filter both reads apply, and the keys it names (story points over 3 and severity High).
_FILTER = "story_points > 3 AND severity = 'High'"
_FILTERED_KEYS = ["ABC-1", "ABC-4"]


def _issues() -> dict[str, dict]:
    issues: dict[str, dict] = {}
    for n, (summary, points, severity, due, status) in enumerate(_TASKS, start=1):
        key = f"ABC-{n}"
        issues[key] = {
            "id": str(10000 + n),
            "key": key,
            "fields": {
                "project": {"key": "ABC"},
                "issuetype": {"id": "10001", "name": "Task"},
                "status": {"name": status},
                "created": "2026-10-01T09:00:00.000+0000",
                "updated": "2026-10-02T10:30:00.000+0000",
                "summary": summary,
                "customfield_10016": points,
                "customfield_10020": {"value": severity},
                "duedate": due,
                "issuelinks": [],
                "subtasks": [],
            },
        }
    # An issue of another issue type, which the form never reads.
    issues["ABC-6"] = {
        "id": "10006",
        "key": "ABC-6",
        "fields": {
            "project": {"key": "ABC"},
            "issuetype": {"id": "10002", "name": "Sub-task"},
            "status": {"name": "To Do"},
            "created": "2026-10-01T09:00:00.000+0000",
            "updated": "2026-10-02T10:30:00.000+0000",
            "summary": "A sub-task",
            "customfield_10016": 20.0,
            "customfield_10020": {"value": "High"},
            "issuelinks": [],
            "subtasks": [],
        },
    }
    return issues


class _Site(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address):
        super().__init__(address, _Handler)
        self.issues = _issues()
        self.unplayed: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    server: _Site

    def log_message(self, format, *args):  # noqa: A002 - BaseHTTPRequestHandler's signature
        return

    def _reply(self, status: int, body: object | None) -> None:
        out = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _answer(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else {}
        path = self.path.split("?", 1)[0]
        expected = "Basic " + base64.b64encode(f"{_EMAIL}:{_TOKEN}".encode()).decode()
        if self.headers.get("Authorization") != expected:
            self._reply(401, {"errorMessages": ["Client must be authenticated"]})
            return
        p = path[len(_API) :] if path.startswith(_API) else path
        if method == "GET" and p == "/myself":
            self._reply(200, {"accountId": "bot", "emailAddress": _EMAIL})
        elif method == "GET" and p == "/project/search":
            self._reply(200, {"isLast": True, "values": [{"key": "ABC", "name": "Alpha"}]})
        elif method == "GET" and re.fullmatch(r"/issue/createmeta/\w+/issuetypes", p):
            self._reply(200, {"startAt": 0, "maxResults": 50, "total": 2, **_ISSUE_TYPES})
        elif method == "GET" and re.fullmatch(r"/issue/createmeta/\w+/issuetypes/\d+", p):
            self._reply(
                200,
                {
                    "startAt": 0,
                    "maxResults": 50,
                    "total": len(_FORM_FIELDS),
                    "fields": _FORM_FIELDS,
                },
            )
        elif method == "GET" and p == "/field":
            self._reply(200, _ALL_FIELDS)
        elif method == "POST" and p == "/search/jql":
            self._reply(200, self._search(body))
        elif method == "POST" and p == "/issue/bulkfetch":
            keys = [str(k) for k in body.get("issueIdsOrKeys", [])]
            found = [self.server.issues[k] for k in keys if k in self.server.issues]
            errors = [{"id": k, "status": 404} for k in keys if k not in self.server.issues]
            self._reply(200, {"issues": found, "issueErrors": errors})
        else:
            self.server.unplayed.append(f"{method} {self.path}")
            self._reply(404, {"errorMessages": [f"No fake for {method} {p}"]})

    def _search(self, body: dict) -> dict:
        forms = _FORM_IN_JQL.findall(str(body.get("jql", "")))
        matching = [
            issue
            for issue in self.server.issues.values()
            if any(
                issue["fields"]["project"]["key"] == project
                and issue["fields"]["issuetype"]["id"] == type_id
                for project, type_id in forms
            )
        ]
        start = int(body.get("nextPageToken") or 0)
        size = int(body.get("maxResults") or 50)
        answer: dict = {"issues": matching[start : start + size]}
        if start + size < len(matching):
            answer["nextPageToken"] = str(start + size)
        answer["isLast"] = start + size >= len(matching)
        return answer

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's name
        self._answer("GET")

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler's name
        self._answer("POST")


def _certificate(folder: Path) -> tuple[Path, Path, Path, str]:
    """A self-signed certificate for 127.0.0.1, its key, and a Java truststore holding it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = folder / "site.pem"
    key_path = folder / "site.key"
    store_path = folder / "truststore.p12"
    password = "changeit"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    store_path.write_bytes(
        pkcs12.serialize_java_truststore(
            [pkcs12.PKCS12Certificate(cert, b"jira-itest-site")],
            serialization.BestAvailableEncryption(password.encode()),
        )
    )
    return cert_path, key_path, store_path, password


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """The Jira site on loopback, over HTTPS, and the JVM options that trust it."""
    folder = tmp_path_factory.mktemp("jira-site")
    cert_path, key_path, store_path, password = _certificate(folder)
    server = _Site(("127.0.0.1", 0))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    jvm = (
        f"-Djavax.net.ssl.trustStore={store_path} -Djavax.net.ssl.trustStoreType=PKCS12 "
        f"-Djavax.net.ssl.trustStorePassword={password}"
    )
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}", jvm, server
    finally:
        server.shutdown()
        server.server_close()


# -- the source and its server -------------------------------------------------------------------


def _source(base_url: str):
    from provisa.core.models import Source, SourceType

    return Source(
        id=_SOURCE_ID,
        type=SourceType.jira,
        base_url=base_url,
        username=_EMAIL,
        password=_TOKEN,
    )


def _table(landing_filter: str | None = None):
    from provisa.core.models import Column, Table

    def column(name: str, path: str | None = None) -> Column:
        return Column(name=name, data_type="varchar", visible_to=["admin"], path=path)

    return Table(
        source_id=_SOURCE_ID,
        domain_id="support",
        schema=_SCHEMA,
        table=_TABLE,
        arguments={"project": "ABC", "issue_type": "Task"},
        columns=[
            column("key"),
            column("summary"),
            column("status"),
            column("story_points", "customfield_10016"),
            column("severity", "customfield_10020"),
            column("duedate"),
        ],
        landing_filter=landing_filter,
    )


def _container_reach() -> dict[str, str]:
    """Where the adapter listens and the name the Trino container reaches it by."""
    from provisa.federation import pgwire_replica as pr

    if sys.platform == "darwin":
        return {pr.ENGINE_HOST_ENV: "host.docker.internal"}
    gateway = subprocess.run(
        [
            "docker",
            "network",
            "inspect",
            "bridge",
            "--format",
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return {pr.BIND_HOST_ENV: gateway, pr.ENGINE_HOST_ENV: gateway}


@pytest.fixture(scope="module")
def served(site, tmp_path_factory):
    """The source's server, serving the ``task`` form, bound where the Trino container reaches it."""
    from provisa.federation import jira
    from provisa.federation import pgwire_replica as pr
    from provisa.federation import served_tables

    base_url, jvm, fake = site
    data_dir = tmp_path_factory.mktemp("jira-trino-state")
    names = ("PROVISA_DATA_DIR", "JAVA_TOOL_OPTIONS", pr.BIND_HOST_ENV, pr.ENGINE_HOST_ENV)
    previous = {name: os.environ.get(name) for name in names}
    os.environ["PROVISA_DATA_DIR"] = str(data_dir)
    os.environ["JAVA_TOOL_OPTIONS"] = f"{previous['JAVA_TOOL_OPTIONS'] or ''} {jvm}".strip()
    os.environ.update(_container_reach())
    source = _source(base_url)
    served_tables.serve_tables(_SOURCE_ID, [_TABLE], forms=[jira.form_of(_table())])
    try:
        with deployment_org_on_this_node():
            pr.ensure_endpoint(source, timeout=_START_SECONDS)
        yield source, fake
    finally:
        with as_deployment_org():
            pr.stop_endpoint(_SOURCE_ID)
        served_tables.serve_tables(_SOURCE_ID, [])
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _adapter_log(source) -> str:
    from provisa.federation import pgwire_replica as pr

    with as_deployment_org():
        server = pr._endpoint_replica(source)._server
    if server is None:
        return "(no server was started)"
    return server.log_tail()


@contextlib.contextmanager
def _step(what: str, sql: str, source, fake):
    """Name the statement a failure happened on, the site calls not played, and the adapter's log."""
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - re-raised with the statement and the adapter's log
        raise AssertionError(
            f"{what} failed on:\n  {sql}\n{type(exc).__name__}: {exc}\n"
            f"--- site calls not played: {fake.unplayed}\n"
            f"--- adapter log (end) ---\n{_adapter_log(source)}"
        ) from exc


@pytest.fixture(scope="module")
def catalog(served):
    """A Trino ``postgresql`` catalog over the adapter, built from the product's own connector."""
    import trino.dbapi

    from provisa.federation.trino_connectors import TrinoJiraConnector

    source, fake = served
    with as_deployment_org():
        props = TrinoJiraConnector().details(source)
    with_clause = ", ".join(f"\"{k}\" = '{v}'" for k, v in props.items())
    create = f"CREATE CATALOG {_CATALOG} USING postgresql WITH ({with_clause})"
    # A client of the test's own: the resource groups admit user "provisa" only with Provisa's
    # own source.
    conn = trino.dbapi.connect(host=_TRINO_HOST, port=_TRINO_PORT, user="itest")
    cur = conn.cursor()
    cur.execute(f"DROP CATALOG IF EXISTS {_CATALOG}")
    cur.fetchall()
    with _step("creating the catalog", create, source, fake):
        cur.execute(create)
        cur.fetchall()
    try:
        yield cur, source, fake
    finally:
        cur.execute(f"DROP CATALOG IF EXISTS {_CATALOG}")
        cur.fetchall()
        conn.close()


def _run(cur, what: str, sql: str, source, fake) -> list:
    with _step(what, sql, source, fake):
        cur.execute(sql)
        return cur.fetchall()


def _server_columns(source) -> list[tuple[str, str]]:
    """The form's columns as its server serves them: ``(column, data_type)`` in order."""
    import asyncio

    from provisa.federation import pgwire_replica as pr

    with as_deployment_org():
        listed = asyncio.run(pr.adapter_columns(source, _SCHEMA, _TABLE))
    return listed[_TABLE]


# How Trino's PostgreSQL connector types each type the server serves for a Jira form.
_TRINO_TYPE = {
    "character varying": re.compile(r"varchar(\(\d+\))?"),
    "varchar": re.compile(r"varchar(\(\d+\))?"),
    "double precision": re.compile(r"double"),
    "double": re.compile(r"double"),
    "date": re.compile(r"date"),
    "timestamp": re.compile(r"timestamp\(\d\)"),
    "timestamp without time zone": re.compile(r"timestamp\(\d\)"),
}


def test_the_form_is_a_table_of_the_sources_schema_with_its_columns(catalog):
    cur, source, fake = catalog

    schemas = {
        r[0] for r in _run(cur, "listing schemas", f"SHOW SCHEMAS FROM {_CATALOG}", source, fake)
    }
    assert _SCHEMA in schemas, schemas
    tables = {
        r[0]
        for r in _run(cur, "listing tables", f"SHOW TABLES FROM {_CATALOG}.{_SCHEMA}", source, fake)
    }
    assert _TABLE in tables, tables

    described = _run(
        cur, "describing the form", f"DESCRIBE {_CATALOG}.{_SCHEMA}.{_TABLE}", source, fake
    )
    served_columns = _server_columns(source)
    # Every column the server serves, in its order, and the registered ones among them.
    assert [r[0] for r in described] == [name for name, _ in served_columns]
    assert {"key", "id", "summary", "status", "created", "updated"} <= {r[0] for r in described}
    assert {"story_points", "severity", "duedate"} <= {r[0] for r in described}
    for (name, trino_type, *_), (_, served_type) in zip(described, served_columns, strict=True):
        pattern = _TRINO_TYPE.get(served_type.lower())
        assert pattern is not None, f"{name}: the server types it {served_type!r}"
        assert pattern.fullmatch(trino_type), (
            f"{name}: {served_type!r} read by Trino as {trino_type!r}"
        )


# Remove this skip and its calcite_issue mark once an engine with calcite ef8091c569 (govdata-ops #2477 fixed)
# is pinned, to turn Trino's live read of a Jira form back on.
@pytest.mark.calcite_issue("govdata-ops#2477")
@pytest.mark.skip(
    reason="calcite govdata-ops #2477: on engine-v0.131.1 the adapter rejects a table qualified with its own "
    "database name (jira.jira_trino_itest.task: Object 'jira' not found), so Trino's PostgreSQL "
    "connector reads no Jira form (integration run 52157787461)"
)
def test_a_filtered_read_equals_the_replicas(catalog):
    import asyncio

    from provisa.federation import pgwire_replica as pr

    cur, source, fake = catalog
    columns = '"key", "summary", "status", "story_points", "severity", "duedate"'

    every = _run(
        cur,
        "reading the form whole",
        f'SELECT {columns} FROM {_CATALOG}.{_SCHEMA}.{_TABLE} ORDER BY "key"',
        source,
        fake,
    )
    assert [r[0] for r in every] == [f"ABC-{n}" for n in range(1, len(_TASKS) + 1)]

    through_trino = _run(
        cur,
        "a filtered read",
        f'SELECT {columns} FROM {_CATALOG}.{_SCHEMA}.{_TABLE} WHERE {_FILTER} ORDER BY "key"',
        source,
        fake,
    )
    with as_deployment_org():
        replica = asyncio.run(pr.load_through_server(source, _table(landing_filter=_FILTER)))
    names = ["key", "summary", "status", "story_points", "severity", "duedate"]
    replica_rows = sorted((tuple(row[n] for n in names) for row in replica), key=lambda row: row[0])

    assert [r[0] for r in through_trino] == _FILTERED_KEYS
    assert [tuple(r) for r in through_trino] == replica_rows
    assert fake.unplayed == []
