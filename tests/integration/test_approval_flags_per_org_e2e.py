# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7d3e51c8-04ab-4f9e-8c26-b1907ad4e35f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The approval hook is asked for the tables and sources each org's environment flags (REQ-204,
REQ-247), on a started multi-tenant server.

The policy, a webhook this test serves, denies whatever it is asked, so a covered read is refused
and every other returns the source's rows. Each read is made over every protocol that serves a
multi-tenant deployment, each naming the org as docs/security.md ("Naming the org") has it, and the
policy is asked as the person who reads ("Who is asked as"). Airport and the standard Flight
SQL commands name no org and are refused on a multi-tenant deployment; Arrow Flight reads by a
ticket that names one (REQ-1266).

Two orgs: the deployment's own flags nothing, and ``acme`` is given a configuration flagging a table
and a source of its own. The orgs of one deployment share its engine, which a native one is for a
single org only (REQ-1266), so this server runs on the test stack's Trino. Acme is created with the
deployment's demo: its sources are the operator's, so they may be on the test's private address
(REQ-2006). Two environments of one org: the deployment's own, on DuckDB, with another table flagged
in its environment ``branch``.

The deployment's configuration, the policy's address with it, is applied by its operator in the
deployment's own org. No one holds the deployment's settings inside another org (REQ-1297, REQ-1327),
so acme's flags are applied by acme's own administrator, as a configuration of its model alone."""

# Requirements: REQ-203, REQ-204, REQ-247

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
import trino
import yaml

from tests import source_login
from tests.conftest import as_deployment_org
from tests.integration import tenancy_e2e_support as tenancy

pytestmark = [pytest.mark.requires_trino, pytest.mark.integration]

_ORG = "acme"
_ENV = "branch"
_ROLE = "org_admin"
#: table -> its source.
_TABLES = {"orders": "sales-pg", "notes": "sales-pg", "visits": "web-pg"}
_ROWS = {1, 2}
_REASON = "not under this policy"
#: The configuration of the sales-pg the other Trino tests read.
_SHARED_CONFIG = Path(__file__).parents[1] / "fixtures" / "two_org_trino_config.yaml"
#: No store of its own, as the harness gives a native engine: Trino reads replicas from the control
#: plane's database.
_NO_STORE = {"PROVISA_MATERIALIZE_URL": ""}
#: What a SPARQL subject's IRI starts with.
_PUBLIC_URL = {"PROVISA_PUBLIC_URL": "http://policy.test"}


class _Policy:
    def __init__(self) -> None:
        self.asked: list[dict] = []
        policy = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                policy.asked.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                answer = json.dumps({"approved": False, "reason": _REASON}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, format, *args) -> None:  # noqa: A002 -- the base method's name
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}/evaluate"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class _Refused(Exception):
    """A read that was not answered with rows: what the client was told."""


class _Deployment:
    """A started server whose own org holds ``_TABLES``, none flagged, and the policy."""

    def __init__(self, boot, policy: _Policy) -> None:
        self.boot = boot
        self.policy = policy
        self.operator = tenancy.operator_token(boot)
        founder = tenancy.register(boot, self.operator, "founder", "founder@hq.test")
        carol = tenancy.register(boot, self.operator, "carol", "carol@acme.test")
        self.founder = tenancy.sign_in(boot, "founder")
        tenancy.claim_platform_admin(boot, self.founder)
        self.carol = tenancy.sign_in(boot, "carol")
        #: session token -> the username it signed in, and the user id the policy is asked as.
        self.people = {self.founder: ("founder", founder), self.carol: ("carol", carol)}
        self.configure(set(), boot.org_id)

    def create_acme(self) -> None:
        """Carol's org, holding the deployment's demo: its sources and tables, none flagged."""
        boot = self.boot
        status, made = tenancy.call(
            boot,
            "POST",
            "/admin/orgs/",
            token=self.carol,
            body={"id": _ORG, "name": "Acme", "include_demo": True},
        )
        assert status == 200, tenancy.said(boot, "create the org", status, made)
        deadline = time.monotonic() + 300
        while True:
            status, record = tenancy.call(
                boot, "GET", f"/admin/orgs/{_ORG}/status", token=self.carol
            )
            assert status == 200, tenancy.said(boot, "org status", status, record)
            if record["provisioning_state"] != "provisioning":
                break
            assert time.monotonic() < deadline, record
            time.sleep(1)
        assert record["provisioning_state"] == "ready", record

    def http(
        self,
        method: str,
        path: str,
        *,
        token: str,
        org: str,
        body: Any = None,
        env=None,
        role=None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        raw = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Org-Provisa": org,
            **(headers or {}),
        }
        if env is not None:
            headers["X-Provisa-Env"] = env
        if role is not None:
            headers["X-Provisa-Role"] = role
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.boot.ports['http']}{path}",
            data=raw,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def configure(self, flagged: set[str], org: str, env: str | None = None) -> None:
        """A configuration applied to ``org``'s environment ``env``: the deployment's file with
        the test's model, ``flagged`` naming its flagged tables and sources."""
        config = yaml.safe_load((Path(self.boot.data_dir) / "provisa.yaml").read_text())
        sales = next(s for s in config["sources"] if s["id"] == "sales-pg")
        config["sources"] = [
            {**sales, "id": source, "approval_hook": source in flagged}
            for source in ("sales-pg", "web-pg")
        ]
        config["tables"] = [
            {
                "source_id": source,
                "domain_id": "sales",
                "schema": "public",
                "table": table,
                "approval_hook": table in flagged,
                "columns": [{"name": "id", "data_type": "integer", "visible_to": [_ROLE]}],
            }
            for table, source in _TABLES.items()
        ]
        if org == _ORG:
            assert env is None
            self._apply_to_acme(config)
        else:
            self._apply_to_the_deployment(config, env)

    def _apply_to_the_deployment(self, config: dict[str, Any], env: str | None) -> None:
        # pgwire admits no one without it; each person here acts as a role they hold.
        config["auth"]["default_role"] = "analyst"
        config["auth"]["approval_hook"] = {
            "type": "webhook",
            "url": self.policy.url,
            "timeout_ms": 5000,
            "fallback": "deny",
        }
        status, text = self.http(
            "PUT",
            "/admin/config",
            token=self.operator,
            org=self.boot.org_id,
            body=yaml.safe_dump(config).encode(),
            env=env,
        )
        said = tenancy.said(self.boot, "apply the configuration", status, text)
        assert status == 200 and json.loads(text)["success"] is True, said

    def _apply_to_acme(self, config: dict[str, Any]) -> None:
        """By carol, its org_admin: the model alone, and its sources' password as itself, since an
        org's member names no variable of the server's environment (REQ-1557)."""
        sections = ("sources", "domains", "naming", "tables", "roles")
        model = {section: config[section] for section in sections}
        for source in model["sources"]:
            source["password"] = source_login.password()
        status, text = self.http(
            "POST",
            "/admin/import/hasura/apply",
            token=self.carol,
            org=_ORG,
            role=_ROLE,
            body={"config_yaml": yaml.safe_dump(model)},
        )
        said = tenancy.said(self.boot, "apply acme's configuration", status, text)
        assert status == 200, said
        summary = json.loads(text)["summary"]
        assert (summary["sources"], summary["tables"]) == (2, len(_TABLES)), said

    def admin(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """What the admin API answers the founder in the environment ``branch``."""
        org = self.boot.org_id
        body = {"query": query, "variables": variables or {}}
        status, text = self.http(
            "POST", "/admin/graphql", token=self.founder, org=org, env=_ENV, role=_ROLE, body=body
        )
        assert status == 200, tenancy.said(self.boot, query, status, text)
        answer = json.loads(text)
        assert "errors" not in answer, tenancy.said(self.boot, query, status, text)
        return answer["data"]

    def flag_table(self, table: str, flag: bool) -> None:
        tables = self.admin(
            "{ tables { tableName version sourceId domainId schemaName approvalHook "
            "columns { columnName visibleTo dataType } } }"
        )["tables"]
        stored = next(t for t in tables if t["tableName"] == table)
        assert stored["approvalHook"] is not flag
        columns = [
            {"name": c["columnName"], "visibleTo": c["visibleTo"], "dataType": c["dataType"]}
            for c in stored["columns"]
        ]
        sent = {k: stored[k] for k in ("version", "sourceId", "domainId", "schemaName")}
        saved = self.admin(
            "mutation Save($input: TableInput!) { updateTable(input: $input) { success message } }",
            {"input": {**sent, "tableName": table, "columns": columns, "approvalHook": flag}},
        )["updateTable"]
        assert saved["success"] is True, saved

    def flag_source(self, source: str, flag: bool) -> None:
        saved = self.admin(
            "mutation Save($id: String!, $flag: Boolean!) { updateSourceAllowedDomains("
            "sourceId: $id, allowedDomains: [], approvalHook: $flag) { success message } }",
            {"id": source, "flag": flag},
        )["updateSourceAllowedDomains"]
        assert saved["success"] is True, saved

    def changes(self) -> int:
        """How many changes the environment ``branch``'s history holds."""
        org = self.boot.org_id
        path = f"/admin/orgs/{org}/environments/-/repo/history?ref={_ENV}&limit=1000"
        status, text = self.http("GET", path, token=self.founder, org=org, role=_ROLE, body={})
        assert status == 200, tenancy.said(self.boot, "history", status, text)
        return len(json.loads(text)["commits"])

    def branch(self) -> None:
        """The environment ``branch`` of the deployment's own org."""
        status, text = self.http(
            "POST",
            f"/admin/orgs/{self.boot.org_id}/environments",
            token=self.founder,
            org=self.boot.org_id,
            role=_ROLE,
            body={"name": _ENV, "data_mode": "inherit"},
        )
        assert status == 200, tenancy.said(self.boot, "create the environment", status, text)

    def refused(self, read, org: str, env: str | None = None) -> set:
        """The tables whose read the policy was asked for and refused; every other one's rows are
        the source's, and the policy was not asked."""
        token = self.carol if org == _ORG else self.founder
        _, person = self.people[token]
        out = set()
        for table in _TABLES:
            self.policy.asked.clear()
            rows, told = None, ""
            try:
                rows = read(self, table, token, org, env)
            except Exception as exc:  # noqa: BLE001 -- each client's own error type
                told = f"{exc!s} {exc!r}"
            # The server's own reads, asked for as a system reader, are not this one.
            asked = [a for a in self.policy.asked if not a["user"].startswith("system:")]
            said = tenancy.said(self.boot, f"read {table} in {org}", 0, (rows, told, asked))
            if asked:
                assert rows is None and _REASON in told, said
                assert {(a["user"], a["operation"]) for a in asked} == {(person, "query")}, said
                out.add(table)
            else:
                assert rows == _ROWS, said
        return out


def _answer(status: int, text: str) -> Any:
    if status != 200:
        raise _Refused(f"{status} {text}")
    answer = json.loads(text)
    if answer.get("errors"):
        raise _Refused(text)
    return answer


def _graphql(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    body = {"query": f"{{ s__{table} {{ id }} }}"}
    out = _answer(
        *at.http("POST", "/data/graphql", token=token, org=org, env=env, role=_ROLE, body=body)
    )
    return {r["id"] for r in out["data"][f"s__{table}"]}


def _sql_http(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    body = {"sql": f"SELECT id FROM sales.{table}"}
    out = _answer(
        *at.http("POST", "/data/sql", token=token, org=org, env=env, role=_ROLE, body=body)
    )
    return {r["id"] for r in out["data"]["sql"]}


def _cypher_http(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    body = {"query": f"MATCH (n:{table.capitalize()}) RETURN n.id AS id"}
    out = _answer(
        *at.http("POST", "/data/cypher", token=token, org=org, env=env, role=_ROLE, body=body)
    )
    return {r["id"] for r in out["rows"]}


def _rest(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    path = f"/data/rest/sales/{table}"
    out = _answer(*at.http("GET", path, token=token, org=org, env=env, role=_ROLE))
    return {r["id"] for r in out["data"]}


def _jsonapi(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    path = f"/data/jsonapi/sales/{table}"
    out = _answer(*at.http("GET", path, token=token, org=org, env=env, role=_ROLE))
    return {int(r["id"]) for r in out["data"]}  # a resource's id is its own member


def _odata(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    path = f"/data/odata/s__{table}"
    out = _answer(*at.http("GET", path, token=token, org=org, env=env, role=_ROLE))
    return {r["id"] for r in out["value"]}


def _sparql(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    vocabulary = _answer(
        *at.http("GET", "/data/sparql/vocabulary", token=token, org=org, env=env, role=_ROLE)
    )
    (predicate,) = (p["iri"] for p in vocabulary["predicates"] if p["iri"].endswith(f"{table}#id"))
    one = predicate.rpartition("#")[0]
    query = f"SELECT ?id WHERE {{ ?o a <{one}> . ?o <{predicate}> ?id }}"
    out = _answer(
        *at.http(
            "POST",
            "/data/sparql",
            token=token,
            org=org,
            env=env,
            role=_ROLE,
            body=urllib.parse.urlencode({"query": query}).encode(),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/sparql-results+json, application/json",
            },
        )
    )
    return {int(b["id"]["value"]) for b in out["results"]["bindings"]}


# The readers below serve production: their protocols name no environment.


def _pgwire(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    """As the same person, by password; the database name is the org's."""
    import psycopg

    del env
    with psycopg.connect(
        host="127.0.0.1",
        port=at.boot.ports["pgwire"],
        user=at.people[token][0],
        password=tenancy.PASSWORD,
        dbname=org,
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        return {r[0] for r in conn.execute(f"SELECT id FROM sales.{table}").fetchall()}


def _bolt(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    """As the same person, by password; the database name is the org's and the role's."""
    from neo4j import GraphDatabase

    del env
    address = f"bolt://127.0.0.1:{at.boot.ports['bolt']}"
    with (
        GraphDatabase.driver(address, auth=(at.people[token][0], tenancy.PASSWORD)) as driver,
        driver.session(database=f"{org}.provisa_{_ROLE}") as session,
    ):
        read = f"MATCH (n:{table.capitalize()}) RETURN n.id AS id"
        return {record["id"] for record in session.run(read)}  # pyright: ignore[reportArgumentType]


def _flight(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    import pyarrow.flight as fl

    del env
    request = {
        "query": f"SELECT id FROM sales.{table}",
        "role": _ROLE,
        "token": token,
        "org": org,
    }
    client = fl.connect(f"grpc://127.0.0.1:{at.boot.ports['flight']}")
    try:
        answer = client.do_get(fl.Ticket(json.dumps(request).encode())).read_all()
        return set(answer.column("id").to_pylist())
    finally:
        client.close()


def _grpc(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    import grpc
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import data_service

    del env
    status, proto = at.http("GET", f"/data/proto/{_ROLE}", token=token, org=org, role=_ROLE)
    assert status == 200, tenancy.said(at.boot, "read the .proto", status, proto)
    _pool, service = data_service(proto)
    (method,) = (
        m
        for m in service.methods
        if m.name.startswith("Query")
        and table in m.name.lower()
        and not m.name.endswith(("Aggregate", "GroupBy", "Batch"))
    )
    request = GetMessageClass(method.input_type)
    with grpc.insecure_channel(f"127.0.0.1:{at.boot.ports['grpc']}") as channel:
        rpc = channel.unary_stream(
            f"/{service.full_name}/{method.name}",
            request_serializer=request.SerializeToString,
            response_deserializer=GetMessageClass(method.output_type).FromString,
        )
        sent = (
            ("authorization", f"Bearer {token}"),
            ("x-provisa-org", org),
            ("x-provisa-role", _ROLE),
        )
        return {m.id for m in rpc(request(), metadata=sent, timeout=120)}


def _mcp(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    del env
    sent = {"Authorization": f"Bearer {token}", "X-Org-Provisa": org}

    async def _call():
        url = f"http://127.0.0.1:{at.boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url, headers=sent) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool(
                    "run_sql", {"sql": f"SELECT id FROM sales.{table}", "role": _ROLE, "limit": 50}
                )

    result = asyncio.run(_call())
    text = "".join(getattr(c, "text", "") for c in result.content)
    if result.isError:
        raise _Refused(text)
    return {int(n) for n in re.findall(r'"id":\s*(\d+)', text)}


#: What serves an environment other than production: HTTP names one, in a header.
_ENV_READS = {
    "graphql": _graphql,
    "sql": _sql_http,
    "cypher": _cypher_http,
    "rest": _rest,
    "jsonapi": _jsonapi,
    "odata": _odata,
    "sparql": _sparql,
}
_READS = {
    **_ENV_READS,
    "pgwire": _pgwire,
    "bolt": _bolt,
    "flight": _flight,
    "grpc": _grpc,
    "mcp": _mcp,
}


def _catalogs(conn) -> set[str]:
    cur = conn.cursor()
    cur.execute("SHOW CATALOGS")
    return {row[0] for row in cur.fetchall()}


@pytest.fixture(scope="module")
def coordinator():
    """The test stack's Trino, whose catalogs are afterwards what they were before: a deployment
    with a control plane of its own points the shared ones (its system catalogs, its ``sales-pg``)
    at that database, which is gone when this module ends."""
    from provisa.core.catalog import create_catalog
    from provisa.core.models import Source
    from provisa.core.trino_system_catalogs import register_catalog, system_catalog_specs

    conn = trino.dbapi.connect(
        host=os.environ.get("TRINO_HOST", "localhost"),
        port=int(os.environ["TRINO_PORT"]),
        user="test",
    )
    before = _catalogs(conn)
    try:
        yield
    finally:
        for added in _catalogs(conn) - before:
            conn.cursor().execute(f'DROP CATALOG "{added}"').fetchall()
        with as_deployment_org():
            shared_specs = system_catalog_specs(sa.make_url(os.environ["TENANT_DATABASE_URL"]))
        for spec in shared_specs:
            if spec.name in before:
                register_catalog(conn, spec)
        if "sales_pg" in before:
            shared = yaml.safe_load(_SHARED_CONFIG.read_text())["sources"]
            source = next(s for s in shared if s["id"] == "sales-pg")
            create_catalog(conn, Source.model_validate(source), source_login.password())
        conn.close()


@contextmanager
def _deployment(engine: str = "duckdb", env: dict[str, str] | None = None) -> Iterator[_Deployment]:
    policy = _Policy()
    boot = tenancy.boot_server(engine=engine, env={**_PUBLIC_URL, **(env or {})})
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for table in ("notes", "visits"):
                conn.execute(sa.text(f"CREATE TABLE public.{table} (id integer PRIMARY KEY)"))
                conn.execute(sa.text(f"INSERT INTO public.{table} VALUES (1), (2)"))
        engine.dispose()
        yield _Deployment(boot, policy)
    finally:
        boot.cleanup()
        policy.close()


@pytest.fixture(scope="module")
def two_orgs(coordinator):
    with _deployment(engine="trino", env=_NO_STORE) as made:
        made.create_acme()
        made.configure({"orders", "web-pg"}, _ORG)
        yield made


@pytest.fixture(scope="module")
def two_environments():
    with _deployment() as made:
        made.configure({"orders", "web-pg"}, made.boot.org_id)
        made.branch()
        made.configure({"notes"}, made.boot.org_id, env=_ENV)
        yield made


@pytest.mark.parametrize("read", list(_READS))
def test_an_orgs_own_flagged_table_and_source_are_asked_for(two_orgs, read):
    assert two_orgs.refused(_READS[read], _ORG) == {"orders", "visits"}


@pytest.mark.parametrize("read", list(_READS))
def test_another_orgs_unflagged_tables_of_the_same_names_are_not(two_orgs, read):
    assert two_orgs.refused(_READS[read], two_orgs.boot.org_id) == set()


def test_a_changed_flag_is_in_force_when_its_configuration_is_applied(two_orgs):
    """On every protocol, from the first read after it."""

    def refused() -> dict[str, set]:
        return {name: two_orgs.refused(read, _ORG) for name, read in _READS.items()}

    two_orgs.configure({"notes"}, _ORG)
    try:
        assert refused() == {name: {"notes"} for name in _READS}
    finally:
        two_orgs.configure({"orders", "web-pg"}, _ORG)
    assert refused() == {name: {"orders", "visits"} for name in _READS}


@pytest.mark.parametrize("read", list(_ENV_READS))
def test_an_environment_is_asked_for_by_its_own_flags(two_environments, read):
    org = two_environments.boot.org_id
    assert two_environments.refused(_READS[read], org, _ENV) == {"notes"}
    assert two_environments.refused(_READS[read], org) == {"orders", "visits"}


@pytest.mark.parametrize("read", _ENV_READS)
def test_a_flag_set_through_the_admin_api_is_in_force_and_in_the_history(two_environments, read):
    """REQ-204 (amended 2026-12-13): as the table and source forms set it."""
    at = two_environments
    org = at.boot.org_id
    assert at.admin("{ approvalHook { configured coversAll } }")["approvalHook"] == {
        "configured": True,
        "coversAll": False,
    }
    before = at.changes()
    at.flag_table("notes", False)
    assert at.refused(_READS[read], org, _ENV) == set()
    at.flag_table("orders", True)
    at.flag_source("web-pg", True)
    assert at.refused(_READS[read], org, _ENV) == {"orders", "visits"}
    assert at.changes() == before + 3
    at.flag_table("orders", False)
    at.flag_source("web-pg", False)
    at.flag_table("notes", True)
    assert at.refused(_READS[read], org, _ENV) == {"notes"}
