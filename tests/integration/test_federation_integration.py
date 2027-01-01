# Copyright (c) 2026 Kenneth Stott
# Canary: b07c8d9e-0f1a-2345-6789-012345678901
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: Provisa composed into a real Apollo Router supergraph as a subgraph (REQ-259).

The router forwards its caller's own token (``Authorization`` propagation), and Provisa answers
each subgraph request, ``_entities`` included, as that user. The declared role
(``federation.sdl_role``) only publishes the schema: it is held by the user who composes the
supergraph, sees every row and column unmasked, and must never be who a request runs as.

The supergraph is Provisa plus a second subgraph, ``reviews``, whose reviews each point at an
order by key and resolve none of its fields. Asking the router for a review's order makes it fetch
the order from Provisa's ``_entities``. Its ``subjects`` are orders and badges in one list, so the
router fetches both in one batch; ``partner`` reads a badge's key masked. Two users ask, in different roles: ``partner`` reads no
``eu`` order, reads ``customer`` as ``***`` and sees neither ``internal_note`` nor the ``payouts``
table; ``auditor`` reads no order under 200, reads ``customer`` as ``[held]`` and sees both.
Others act as two or three roles at once, each reading the keys of ``permits`` its own way: one in
clear, one masked, one not at all, on the rows of its own region.

Everything here is the ``test`` instance: a Postgres this module starts on a leased port (the
source, the engine and the control plane), an isolated Provisa server, the reviews subgraph in
this process, a composition run in a ``node`` container, and the router container -- all removed
at the end."""

# Requirements: REQ-259

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import bcrypt
import httpx
import pytest
import yaml

from tests import source_login

pytestmark = [pytest.mark.integration]

_PUBLISHER, _PARTNER, _AUDITOR = "publisher", "partner", "auditor"
_CLERK, _AGENT, _ARCHIVIST = "clerk", "agent", "archivist"
_ROLES = (_PUBLISHER, _PARTNER, _AUDITOR, _CLERK, _AGENT, _ARCHIVIST)
# A user acting as several roles, in every order they can be given in.
_HELD = {
    "-".join(held): list(held)
    for some in (2, 3)
    for held in itertools.permutations((_CLERK, _AGENT, _ARCHIVIST), some)
    if _CLERK in held and _AGENT in held
}
_USERS = {**{role: [role] for role in _ROLES}, **_HELD}
_PASSWORD = "apollo-subgraph-password"
_AUTH = {
    "provider": "simple",
    "allow_simple_auth": True,
    "jwt_secret": "apollo-subgraph-test-signing-key-0123456789",
    "default_role": _PARTNER,
    # A user's token names their role, and nothing else of the request does.
    "role_mapping": [
        {"type": "contains", "claim": "roles", "value": role, "role": role} for role in _ROLES
    ],
    "simple": {
        # One user per role, each named as the role is, and one per _HELD.
        "users": [
            {
                "username": user,
                "password_hash": bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode(),
                "roles": roles,
            }
            for user, roles in _USERS.items()
        ]
    },
}
_ROUTER_IMAGE = "ghcr.io/apollographql/router:v1.57.1"
_NODE_IMAGE = "node:20.18.0-slim"
_COMPOSITION = ["@apollo/composition@2.9.3", "graphql@16.9.0"]

# id, region, amount, customer, internal_note
_ORDERS = [
    (1, "us", 100, "ada", "n1"),
    (2, "eu", 200, "bob", "n2"),
    (3, "us", 300, "cy", "n3"),
]
# review body -> the order it is about
_REVIEWS = [("fast", 1), ("late", 2), ("fine", 3)]
# code, label
_BADGES = [("B-1", "gold"), ("B-2", "silver")]
# code, region, seq: the clerk's rows are us, the agent's eu, the archivist's asia
_PERMITS = [
    ("U-1", "us", 1),
    ("U-2", "us", 2),
    ("E-1", "eu", 3),
    ("XX", "eu", 4),  # a real key that is the clerk's mask's own text
    ("A-1", "asia", 5),
]
_FLAG_KEY, _UUID_KEY = True, "0b6f1e0e-0000-4000-8000-00000000000a"

# On Linux (CI) the containers share the host's network, so they reach the servers this module
# binds on loopback directly; Docker Desktop reaches the host's loopback as host.docker.internal.
_HOST_NETWORK = sys.platform.startswith("linux")
_HOST_FROM_CONTAINER = "127.0.0.1" if _HOST_NETWORK else "host.docker.internal"


class _Postgres:
    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        (self.port,) = lease_ports(1)
        self._name = f"provisa-itest-apollo-pg-{os.getpid()}"

    def url(self, driver: str = "") -> str:
        return f"postgresql{driver}://provisa:provisa@127.0.0.1:{self.port}/provisa"

    def start(self) -> None:
        import psycopg

        subprocess.run(
            ["docker", "run", "-d", "--rm", "--memory", "512m", "--name", self._name]
            + ["-e", "POSTGRES_USER=provisa", "-e", "POSTGRES_PASSWORD=provisa"]
            + [
                "-e",
                "POSTGRES_DB=provisa",
                "-p",
                f"127.0.0.1:{self.port}:5432",
                "pgvector/pgvector:pg16-trixie",
            ],
            check=True,
            capture_output=True,
        )
        # The image restarts the server once after initdb: ready means it answers repeatedly.
        deadline, answered = time.monotonic() + 120, 0
        while answered < 3:
            try:
                psycopg.connect(self.url(), connect_timeout=2).close()
                answered += 1
            except psycopg.OperationalError:
                answered = 0
                if time.monotonic() > deadline:
                    raise
            time.sleep(1)
        with psycopg.connect(self.url(), autocommit=True) as conn:
            # REQ-2387: the source signs in as the source login, which this container (also the
            # app's control plane) does not run db/source_login.sql to create.
            for statement in source_login.create_statements("provisa", "public"):
                conn.execute(statement)
            conn.execute(
                "CREATE TABLE public.orders (id integer PRIMARY KEY, region varchar,"
                " amount integer, customer varchar, internal_note varchar NOT NULL)"
            )
            conn.execute("CREATE TABLE public.payouts (id integer PRIMARY KEY, total integer)")
            conn.execute("INSERT INTO public.payouts VALUES (7, 70)")
            conn.execute("CREATE TABLE public.badges (code varchar PRIMARY KEY, label varchar)")
            for table, key in (("permits", "code"), ("slots", "code, seq")):
                conn.execute(
                    f"CREATE TABLE public.{table} (code varchar, region varchar, seq integer,"
                    f" PRIMARY KEY ({key}))"
                )
            conn.execute("CREATE TABLE public.flags (up boolean PRIMARY KEY, label varchar)")
            conn.execute("CREATE TABLE public.parcels (ref uuid PRIMARY KEY, label varchar)")
            conn.execute("INSERT INTO public.flags VALUES (%s, 'up')", (_FLAG_KEY,))
            conn.execute("INSERT INTO public.parcels VALUES (%s, 'box')", (_UUID_KEY,))
            with conn.cursor() as cur:
                for table in ("permits", "slots"):
                    cur.executemany(f"INSERT INTO public.{table} VALUES (%s, %s, %s)", _PERMITS)
                cur.executemany("INSERT INTO public.orders VALUES (%s, %s, %s, %s, %s)", _ORDERS)
                cur.executemany("INSERT INTO public.badges VALUES (%s, %s)", _BADGES)

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", self._name], capture_output=True)


@pytest.fixture(scope="module")
def postgres():
    pg = _Postgres()
    try:
        pg.start()
        yield pg
    finally:
        pg.stop()


def _keyed_table(name: str, *columns: dict, **entry) -> dict:
    return {
        **{"source_id": "fed-pg", "domain_id": "sales", "schema": "public", "table": name},
        **entry,
        "columns": list(columns),
    }


def _column(name: str, data_type: str, **more) -> dict:
    return {"name": name, "data_type": data_type, "visible_to": ["org_admin", *_ROLES], **more}


def _view(name: str, reads: str, *columns: dict, **entry) -> dict:
    """A view of the columns of ``reads``, which every role is served, under no rule of its own."""
    listed = ", ".join(f'"{c["name"]}"' for c in columns)
    sql = f'SELECT {listed} FROM "{reads}"'
    derived = {"source_id": "__derived__", "schema": "views", "view_sql": sql}
    return _keyed_table(name, *columns, **derived, **entry)


def _permits(name: str, composite: bool = False, **entry) -> dict:
    """A table the clerk reads the key of masked, the agent in clear, the archivist not at all."""
    code = _column(
        "code",
        "varchar",
        is_primary_key=True,
        masks=[
            {"to": [_CLERK], "mask": {"type": "constant", "value": "XX"}},
            {"mask": None},
        ],
    )
    code["visible_to"] = [r for r in code["visible_to"] if r != _ARCHIVIST]
    seq = _column("seq", "integer", **({"is_primary_key": True} if composite else {}))
    return _keyed_table(name, code, _column("region", "varchar"), seq, **entry)


# Views of permits, given no rule of their own. A plain one's rows are read as permits' are. One
# declared materialized starts with permits' masks and hidden columns as its own, and with none of
# its row rules (REQ-1922).
_PLAIN_VIEWS: dict[str, dict] = {"plain_view": {}, "stored_view": {"materialize": True}}
_KEYED = {"permits": False, "slots": True, "permit_view": False}  # name -> has a composite key


@pytest.fixture(scope="module")
def provisa(postgres, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    every = ["org_admin", *_ROLES]
    unrestricted = ["org_admin", _PUBLISHER, _AUDITOR]
    cfg = {
        "federation_engine": "pg",
        "naming": {"convention": "snake", "domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "sales", "description": "Apollo subgraph e2e"}],
        # org_admin is the reserved administrative role (REQ-1349): not declared.
        "roles": [
            {
                "id": role,
                "description": "Apollo subgraph e2e role.",
                "capabilities": ["query_development"],
                "domain_access": ["*"],
            }
            for role in _ROLES
        ],
        "sources": [
            {
                "id": "fed-pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": postgres.port,
                "database": "provisa",
                "username": source_login.USER,
                "password": "${env:" + source_login.PASSWORD_ENV + "}",
            }
        ],
        "tables": [
            {
                "source_id": "fed-pg",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "is_primary_key": True,
                        "visible_to": every,
                    },
                    {"name": "region", "data_type": "varchar", "visible_to": every},
                    {"name": "amount", "data_type": "integer", "visible_to": every},
                    {
                        "name": "customer",
                        "data_type": "varchar",
                        "visible_to": every,
                        "masks": [
                            {"to": ["org_admin", _PUBLISHER], "mask": None},
                            {"to": [_AUDITOR], "mask": {"type": "constant", "value": "[held]"}},
                            {"mask": {"type": "constant", "value": "***"}},  # every other reader
                        ],
                    },
                    {"name": "internal_note", "data_type": "varchar", "visible_to": unrestricted},
                ],
            },
            {
                "source_id": "fed-pg",
                "domain_id": "sales",
                "schema": "public",
                "table": "payouts",
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "is_primary_key": True,
                        "visible_to": unrestricted,
                    },
                    {"name": "total", "data_type": "integer", "visible_to": unrestricted},
                ],
            },
            {
                "source_id": "fed-pg",
                "domain_id": "sales",
                "schema": "public",
                "table": "badges",
                "columns": [
                    {
                        "name": "code",
                        "data_type": "varchar",
                        "is_primary_key": True,
                        "visible_to": every,
                        "masks": [
                            {"to": unrestricted, "mask": None},
                            {"mask": {"type": "constant", "value": "***"}},
                        ],
                    },
                    {"name": "label", "data_type": "varchar", "visible_to": every},
                ],
            },
            _permits("permits"),
            _permits("slots", composite=True),
            _permits(
                "permit_view",
                source_id="__derived__",
                schema="views",
                view_sql='SELECT "code", "region", "seq" FROM "slots"',
            ),
            *(
                _view(
                    name,
                    "permits",
                    _column("code", "varchar", is_primary_key=True),
                    _column("region", "varchar"),
                    _column("seq", "integer"),
                    **more,
                )
                for name, more in _PLAIN_VIEWS.items()
            ),
            _view(
                "badge_view",
                "badges",
                _column("code", "varchar", is_primary_key=True),
                _column("label", "varchar"),
            ),
            _view(
                "payout_view",
                "payouts",
                _column("id", "integer", is_primary_key=True),
                _column("total", "integer"),
            ),
            _keyed_table(
                "flags",
                _column("up", "boolean", is_primary_key=True),
                _column("label", "varchar"),
            ),
            _keyed_table(
                "parcels",
                _column("ref", "uuid", is_primary_key=True),
                _column("label", "varchar"),
            ),
        ],
        "relationships": [
            {
                "id": name,
                "source_table_id": source,
                "source_column": source_column,
                "target_table_id": target,
                "target_column": target_column,
                "cardinality": "one-to-many",
                "graphql_alias": name,
                "alias": name.upper(),
                "relation_kind": "related",
            }
            for name, source, source_column, target, target_column in (
                ("paid", "orders", "id", "payout_view", "id"),
                ("shipped", "flags", "label", "orders", "region"),
            )
        ],
        "rls_rules": [
            {
                "description": "The partner reads no EU order.",
                "table_id": "orders",
                "role_id": _PARTNER,
                "filter": "region <> 'eu'",
            },
            {
                "description": "The auditor reads no order under 200.",
                "table_id": "orders",
                "role_id": _AUDITOR,
                "filter": "amount >= 200",
            },
            *(
                {
                    "description": f"The {role} reads the {region} rows of {table}.",
                    "table_id": table,
                    "role_id": role,
                    "filter": f"region = '{region}'",
                }
                for table in ("permits", "slots", "permit_view")
                for role, region in ((_CLERK, "us"), (_AGENT, "eu"), (_ARCHIVIST, "asia"))
            ),
        ],
        "federation": {"enabled": True, "sdl_role": _PUBLISHER, "subgraph_name": "orders"},
    }
    path = tmp_path_factory.mktemp("apollo_subgraph") / "config.yaml"
    path.write_text(yaml.safe_dump(cfg))
    control_plane = postgres.url("+psycopg")
    srv = IsolatedServer(
        "apollo_subgraph_e2e",
        engine="pg",
        config=str(path),
        control_plane="postgres",
        auth=_AUTH,
        env={
            "PLATFORM_DATABASE_URL": control_plane,
            "TENANT_DATABASE_URL": control_plane,
            "PROVISA_MATERIALIZE_URL": postgres.url(),
            "PROVISA_REDIS_EMBEDDED": "1",
            "PROVISA_REDIRECT_ENABLED": "false",
        },
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


@pytest.fixture(scope="module")
def tokens(provisa) -> dict[str, dict[str, str]]:
    """Each user's ``Authorization`` header, signed in as any client signs in."""
    held = {}
    for user in _USERS:
        resp = httpx.post(
            f"{provisa.base_url}/auth/login",
            json={"username": user, "password": _PASSWORD},
            timeout=60,
        )
        assert resp.status_code == 200, resp.text
        held[user] = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    return held


def _graphql(provisa, headers: dict, query: str, variables: dict | None = None) -> httpx.Response:
    return httpx.post(
        f"{provisa.base_url}/data/graphql",
        json={"query": query, "variables": variables or {}},
        headers=headers,
        timeout=provisa.request_timeout + 30,
    )


@pytest.fixture(scope="module")
def provisa_sdl(provisa, tokens) -> str:
    resp = _graphql(provisa, tokens[_PUBLISHER], "query { _service { sdl } }")
    assert resp.status_code == 200, resp.text
    assert "data" in resp.json(), resp.text
    return resp.json()["data"]["_service"]["sdl"]


def _entity(sdl: str, root_field: str, key: str) -> tuple[str, str]:
    """An entity's type name and its key field's type, as the subgraph's SDL has them: the type
    ``root_field`` answers (the role reads other keyed tables too, the meta domain's among them)."""
    root = re.search(rf"^  {root_field}(?:\(.*?\))?: \[(\w+)!\]", sdl, re.M | re.S)
    assert root, sdl[-4000:]
    type_name = root.group(1)
    match = re.search(rf'type {type_name} @key\(fields: "{key}"\) \{{\n(.*?)\n\}}', sdl, re.S)
    assert match, f'{type_name} has no @key(fields: "{key}")'
    (key_type,) = re.findall(rf"^\s+{key}: (\S+)$", match.group(1), re.M)
    return type_name, key_type


def _entity_named(sdl: str, root_field: str, key: str) -> tuple[str, str]:
    """:func:`_entity` for a key of one column or several: its type's name and its key."""
    root = re.search(rf"^  {root_field}(?:\(.*?\))?: \[(\w+)!\]", sdl, re.M | re.S)
    assert root, sdl[-4000:]
    assert f'type {root.group(1)} @key(fields: "{key}")' in sdl, sdl[-4000:]
    return root.group(1), key


@pytest.fixture(scope="module")
def order_type(provisa_sdl) -> tuple[str, str]:
    return _entity(provisa_sdl, "orders", "id")


@pytest.fixture(scope="module")
def badge_type(provisa_sdl) -> tuple[str, str]:
    return _entity(provisa_sdl, "badges", "code")


# -- the reviews subgraph: reviews that point at an order by key ------------------------------


def _reviews_types(order: tuple[str, str], badge: tuple[str, str], keyed: bool) -> str:
    def key(field: str) -> str:
        return f'@key(fields: "{field}", resolvable: false) ' if keyed else ""

    return f"""
type Query {{
  partnerReviews: [Review!]!
  subjects: [Subject]!
}}

type Review {{
  body: String!
  order: {order[0]}
}}

union Subject = {order[0]} | {badge[0]}

type {order[0]} {key("id")}{{
  id: {order[1]}
}}

type {badge[0]} {key("code")}{{
  code: {badge[1]}
}}
"""


def _reviews_sdl(order: tuple[str, str], badge: tuple[str, str]) -> str:
    link = 'extend schema @link(url: "https://specs.apollo.dev/federation/v2.3", import: ["@key"])'
    return link + "\n" + _reviews_types(order, badge, keyed=True)


def _reviews_app(order: tuple[str, str], badge: tuple[str, str]):
    from graphql import build_schema, graphql_sync
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    schema = build_schema(_reviews_types(order, badge, keyed=False))
    root = {
        "partnerReviews": [{"body": b, "order": {"id": o}} for b, o in _REVIEWS],
        "subjects": [
            {"__typename": order[0], "id": 3},
            {"__typename": badge[0], "code": "B-1"},
        ],
    }

    async def endpoint(request: Request) -> JSONResponse:
        body = await request.json()
        result = graphql_sync(
            schema, body["query"], root_value=root, variable_values=body.get("variables")
        )
        payload: dict = {"data": result.data}
        if result.errors:
            payload["errors"] = [e.formatted for e in result.errors]
        return JSONResponse(payload)

    return Starlette(routes=[Route("/", endpoint, methods=["POST"])])


@pytest.fixture(scope="module")
def reviews(order_type, badge_type):
    import uvicorn

    from provisa.core.port_lease import lease_ports

    (port,) = lease_ports(1)
    server = uvicorn.Server(
        uvicorn.Config(
            _reviews_app(order_type, badge_type), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "reviews subgraph did not start"
        time.sleep(0.1)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# -- the supergraph: composed in a node container, served by the router container ---------------

_COMPOSE_JS = """
const fs = require("fs");
const { parse } = require("graphql");
const { composeServices } = require("@apollo/composition");
const subgraphs = JSON.parse(fs.readFileSync("subgraphs.json", "utf8"));
const parsed = subgraphs.map((s) => {
  try {
    return { name: s.name, url: s.url, typeDefs: parse(s.sdl) };
  } catch (e) {
    // Which subgraph's SDL graphql-js refused, where, and the lines around it.
    const lines = s.sdl.split("\\n");
    const at = (e.locations || [{ line: 1 }])[0].line;
    const near = lines.slice(Math.max(0, at - 8), at + 2).map((l, i) => `${Math.max(1, at - 7) + i}: ${l}`);
    console.error(`${s.name}: ${e.message} at ${JSON.stringify(e.locations)}\\n${near.join("\\n")}`);
    process.exit(1);
  }
});
const result = composeServices(parsed);
if (result.errors) {
  console.error(result.errors.map((e) => e.message).join("\\n"));
  process.exit(1);
}
fs.writeFileSync("supergraph.graphql", result.supergraphSdl);
"""


def _compose(workdir: Path, subgraphs: list[dict]) -> None:
    (workdir / "subgraphs.json").write_text(json.dumps(subgraphs))
    (workdir / "compose.js").write_text(_COMPOSE_JS)
    run = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{workdir}:/w", "-w", "/w", "-e", "HOME=/tmp"]
        + ["--user", f"{os.getuid()}:{os.getgid()}", _NODE_IMAGE, "sh", "-c"]
        + [f"npm install --silent --no-save {' '.join(_COMPOSITION)} && node compose.js"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert run.returncode == 0, f"composition failed:\n{run.stdout}\n{run.stderr}"


@pytest.fixture(scope="module")
def router(provisa, provisa_sdl, order_type, badge_type, reviews, tmp_path_factory):
    from provisa.core.port_lease import lease_ports

    workdir = tmp_path_factory.mktemp("supergraph")
    _compose(
        workdir,
        [
            {
                "name": "orders",
                "url": f"http://{_HOST_FROM_CONTAINER}:{provisa.http_port}/data/graphql",
                "sdl": provisa_sdl,
            },
            {
                "name": "reviews",
                "url": f"http://{_HOST_FROM_CONTAINER}:{reviews}/",
                "sdl": _reviews_sdl(order_type, badge_type),
            },
        ],
    )
    port, health = lease_ports(2)
    listen = f"127.0.0.1:{port}" if _HOST_NETWORK else "0.0.0.0:4000"
    health_listen = f"127.0.0.1:{health}" if _HOST_NETWORK else "0.0.0.0:8088"
    (workdir / "router.yaml").write_text(
        yaml.safe_dump(
            {
                "supergraph": {"listen": listen},
                "health_check": {"listen": health_listen},
                "include_subgraph_errors": {"all": True},
                # The router's caller is who Provisa is asked by.
                "headers": {
                    "subgraphs": {
                        "orders": {"request": [{"propagate": {"named": "authorization"}}]}
                    }
                },
            }
        )
    )
    name = f"provisa-itest-apollo-router-{os.getpid()}"
    network = ["--network", "host"] if _HOST_NETWORK else ["-p", f"127.0.0.1:{port}:4000"]
    # As the runner's user: the image's own user cannot read the test's private tmp directory
    # mounted as its config. Not --rm: a router that exits keeps its log until the fixture's end.
    subprocess.run(
        ["docker", "run", "-d", "--name", name, *network]
        + ["--user", f"{os.getuid()}:{os.getgid()}"]
        + ["-e", "APOLLO_TELEMETRY_DISABLED=true", "-v", f"{workdir}:/dist/config:ro"]
        + [_ROUTER_IMAGE, "--config", "/dist/config/router.yaml"]
        + ["--supergraph", "/dist/config/supergraph.graphql"],
        check=True,
        capture_output=True,
    )
    url = f"http://127.0.0.1:{port}/"
    try:
        deadline = time.monotonic() + 120
        while True:
            try:
                if httpx.post(url, json={"query": "{ __typename }"}, timeout=5).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
                pytest.fail(f"router did not start:\n{logs.stdout}\n{logs.stderr}")
            time.sleep(1)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _ask(router: str, headers: dict, query: str) -> dict:
    resp = httpx.post(router, json={"query": query}, headers=headers, timeout=120)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _reviewed_orders(router: str, headers: dict) -> dict:
    body = _ask(
        router,
        headers,
        "{ partnerReviews { body order { id region amount customer internal_note } } }",
    )
    assert body.get("data"), body
    assert "errors" not in body, body
    return {r["body"]: r["order"] for r in body["data"]["partnerReviews"]}


def _unread(order: dict | None) -> bool:
    """Nothing of the order but the key the review itself holds."""
    return order is None or {v for k, v in order.items() if k != "id"} == {None}


# -- the published schema ----------------------------------------------------------------------


def test_sdl_keys_the_entity_by_its_designated_primary_key(provisa_sdl, order_type):
    type_name, _ = order_type
    assert f'type {type_name} @key(fields: "id")' in provisa_sdl
    assert "extend schema @link" in provisa_sdl


def test_sdl_is_the_declared_roles_schema(provisa_sdl):
    assert "internal_note" in provisa_sdl
    assert "payouts" in provisa_sdl


def test_the_sdl_is_given_to_the_declared_role_alone(provisa, tokens):
    # It names what the declared role sees, which another role may not.
    resp = _graphql(provisa, tokens[_PARTNER], "query { _service { sdl } }")
    # A document that does not validate is answered with its errors and no data -- 200 under
    # application/json (REQ-2167).
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "data" not in body, body
    assert any("'_service'" in e["message"] for e in body["errors"]), body
    assert "internal_note" not in resp.text


# -- each subgraph request as its caller -------------------------------------------------------


def test_entities_hold_each_callers_row_rule_mask_and_visibility(provisa, tokens, order_type):
    type_name, _ = order_type
    query = (
        "query ($r: [_Any!]!) { _entities(representations: $r) {"
        f" ... on {type_name} {{ id region customer internal_note }} }} }}"
    )
    reps = [{"__typename": type_name, "id": i} for i in (1, 2, 3)]

    def entities(user: str) -> list:
        resp = _graphql(provisa, tokens[user], query, {"r": reps})
        assert resp.status_code == 200, resp.text
        return resp.json()["data"]["_entities"]

    def order(i: int, region: str, customer: str, note: str | None) -> dict:
        row = {"id": i, "region": region, "customer": customer, "internal_note": note}
        return {"__typename": type_name, **row}

    partner = [order(1, "us", "***", None), None, order(3, "us", "***", None)]
    assert entities(_PARTNER) == partner
    assert entities(_AUDITOR) == [
        None,
        order(2, "eu", "[held]", "n2"),
        order(3, "us", "[held]", "n3"),
    ]
    assert entities(_PARTNER) == partner  # nothing of the auditor's answer is kept for it


def test_an_entity_whose_key_the_caller_reads_masked_is_null_beside_the_rest(
    provisa, tokens, order_type, badge_type
):
    order, badge = order_type[0], badge_type[0]
    query = (
        "query ($r: [_Any!]!) { _entities(representations: $r) {"
        f" ... on {badge} {{ label }} ... on {order} {{ region }} }} }}"
    )
    # The real key, the masked one, one of no row, and none: all alike to who reads it masked.
    badges = [{"code": "B-1"}, {"code": "***"}, {"code": "none"}, {}]
    reps = [{"__typename": order, "id": 3}] + [{"__typename": badge, **b} for b in badges]
    resp = _graphql(provisa, tokens[_PARTNER], query, {"r": reps})
    assert resp.status_code == 200, resp.text
    found = resp.json()["data"]["_entities"]
    assert (found[0]["region"], found[1:]) == ("us", [None] * 4)

    resp = _graphql(provisa, tokens[_AUDITOR], query, {"r": reps[:4]})
    assert resp.status_code == 200, resp.text
    found = resp.json()["data"]["_entities"]
    assert (found[0]["region"], found[1]["label"], found[2:]) == ("us", "gold", [None, None])


def _entities(provisa, headers: dict, type_name: str, selected: str, reps: list[dict]):
    query = (
        "query ($r: [_Any!]!) { _entities(representations: $r) {"
        f" ... on {type_name} {{ {selected} }} }} }}"
    )
    named = [{"__typename": type_name, **rep} for rep in reps]
    resp = _graphql(provisa, headers, query, {"r": named})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["_entities"]


@pytest.mark.parametrize("user", list(_HELD))
@pytest.mark.parametrize("table", list(_KEYED))
def test_a_key_masked_on_some_rows_answers_the_rows_read_in_clear(
    provisa, tokens, provisa_sdl, table, user
):
    key = "code seq" if _KEYED[table] else "code"
    type_name, _ = _entity_named(provisa_sdl, table, key)

    def asked(*codes: str) -> list:
        seqs = {code: seq for code, _, seq in _PERMITS}
        reps = [{"code": c, **({"seq": seqs[c]} if _KEYED[table] else {})} for c in codes]
        found = _entities(provisa, tokens[user], type_name, "code region seq", reps)
        return [row and (row["code"], row["region"], row["seq"]) for row in found]

    plain = f"{{ {table}(order_by: [{{seq: asc}}]) {{ code region seq }} }}"

    def rows() -> list:
        body = _graphql(provisa, tokens[user], plain).json()
        assert "errors" not in body, body
        return [row["code"] for row in body["data"][table]]

    # Its own reading of the table: the clerk's rows masked, the archivist's with no key.
    own = ["XX", "XX", "E-1", "XX"] + ([None] if _ARCHIVIST in _HELD[user] else [])
    assert rows() == own
    clear, text = ("E-1", "eu", 3), ("XX", "eu", 4)
    assert asked("E-1") == [clear]
    # The mask's own text is the key of the one row that holds it, and no masked row's.
    assert asked("XX") == [text]
    assert asked("E-1", "XX") == [clear, text]
    assert asked("XX", "E-1") == [text, clear]
    # A masked row, and one with no key served, are no answer, and take no other's place.
    assert asked("U-1", "U-2", "A-1", "E-1", "XX") == [None, None, None, clear, text]
    assert rows() == own  # and an ordinary read is none of that


def _wait_until_built(provisa, headers: dict, view: str) -> None:
    """Wait for the first build of ``view``, which refuses a read until it has finished."""
    deadline = time.monotonic() + 120
    while True:
        resp = _graphql(provisa, headers, f"{{ {view} {{ code }} }}")
        if resp.status_code == 200 and resp.json()["data"][view]:
            return
        assert resp.status_code == 200 or resp.json()["code"] == "data.view_not_built", resp.text
        assert time.monotonic() < deadline, f"{view} was not built"
        time.sleep(1)


@pytest.mark.parametrize("user", [_PUBLISHER, _CLERK, _AGENT, f"{_CLERK}-{_AGENT}"])
@pytest.mark.parametrize("view", list(_PLAIN_VIEWS))
def test_a_views_entities_are_read_as_what_it_reads(provisa, tokens, provisa_sdl, view, user):
    type_name, _ = _entity_named(provisa_sdl, view, "code")
    _wait_until_built(provisa, tokens[_PUBLISHER], view)
    codes = ["U-1", "E-1", "XX", "none"]
    reps = [{"code": code} for code in codes]
    found = _entities(provisa, tokens[user], type_name, "code seq", reps)
    every = {"U-1": 1, "E-1": 3, "XX": 4}
    eu = {"E-1": 3, "XX": 4}
    # The agent's row rule on permits is not the materialized view's.
    agents = every if "materialize" in _PLAIN_VIEWS[view] else eu
    clear = {
        _PUBLISHER: every,
        _CLERK: {},
        _AGENT: agents,
        f"{_CLERK}-{_AGENT}": agents,
    }[user]
    assert [row and (row["code"], row["seq"]) for row in found] == [
        (code, clear[code]) if code in clear else None for code in codes
    ]


def test_a_view_of_a_masked_key(provisa, tokens, provisa_sdl):
    type_name, _ = _entity_named(provisa_sdl, "badge_view", "code")
    reps = [{"code": "B-1"}, {"code": "***"}]
    assert _entities(provisa, tokens[_PARTNER], type_name, "label", reps) == [None, None]
    found = _entities(provisa, tokens[_AUDITOR], type_name, "label", reps)
    assert (found[0]["label"], found[1]) == ("gold", None)


def test_an_entity_of_a_view_of_what_the_caller_cannot_read_is_null_beside_the_rest(
    provisa, tokens, provisa_sdl, order_type
):
    order = order_type[0]
    payout, _ = _entity_named(provisa_sdl, "payout_view", "id")
    query = (
        "query ($r: [_Any!]!) { _entities(representations: $r) {"
        f" ... on {payout} {{ total }} ... on {order} {{ region }} }} }}"
    )
    reps = [{"__typename": payout, "id": 7}, {"__typename": order, "id": 3}]
    for user, total in ((_PARTNER, None), (_AUDITOR, 70)):
        resp = _graphql(provisa, tokens[user], query, {"r": reps})
        assert resp.status_code == 200, resp.text
        found = resp.json()["data"]["_entities"]
        assert (found[0] and found[0]["total"], found[1]["region"]) == (total, "us")


def test_a_nested_view_of_what_the_caller_cannot_read_is_null_by_itself(
    provisa, tokens, provisa_sdl, order_type
):
    order = order_type[0]
    flag, _ = _entity(provisa_sdl, "flags", "up")
    query = (
        "query ($r: [_Any!]!) { _entities(representations: $r) {"
        f" ... on {order} {{ region paid {{ total }} }}"
        f" ... on {flag} {{ label shipped {{ id paid {{ total }} }} }} }} }}"
    )
    reps = [{"__typename": order, "id": 3}, {"__typename": flag, "up": True}]
    for user, paid in ((_PARTNER, None), (_AUDITOR, [])):
        resp = _graphql(provisa, tokens[user], query, {"r": reps})
        assert resp.status_code == 200, resp.text
        found = resp.json()["data"]["_entities"]
        assert (found[0]["region"], found[0]["paid"]) == ("us", paid)
        assert (found[1]["label"], found[1]["shipped"]) == ("up", [])


def test_no_explain_shows_how_a_row_is_read_in_clear(provisa, tokens, provisa_sdl):
    type_name, _ = _entity_named(provisa_sdl, "permits", "code")
    headers = tokens[f"{_CLERK}-{_AGENT}"]
    (found,) = _entities(provisa, headers, type_name, "code", [{"code": "E-1"}])
    assert found["code"] == "E-1"

    def explained(statement: str, arguments: dict | None = None) -> httpx.Response:
        return httpx.post(
            f"{provisa.base_url}/data/explain",
            json={"language": "graphql", "statement": statement, "arguments": arguments or {}},
            headers=headers,
            timeout=provisa.request_timeout + 30,
        )

    # What an ordinary read of the table becomes, after an entity read of it.
    plain = explained("{ permits { code } }")
    assert plain.status_code == 200, plain.text
    assert "clear_" not in plain.text and "in_clear" not in plain.text
    # An entity read is the router's, and is no statement EXPLAIN takes.
    query = f"query ($r: [_Any!]!) {{ _entities(representations: $r) {{ ... on {type_name} {{ code }} }} }}"
    entity = explained(query, {"r": [{"__typename": type_name, "code": "E-1"}]})
    assert entity.status_code != 200 or "errors" in entity.json(), entity.text
    assert "clear_" not in entity.text and "in_clear" not in entity.text


def test_a_boolean_and_a_uuid_key(provisa, tokens, provisa_sdl):
    flag, _ = _entity(provisa_sdl, "flags", "up")
    found = _entities(provisa, tokens[_PARTNER], flag, "label", [{"up": True}, {"up": False}])
    assert [row and row["label"] for row in found] == ["up", None]
    parcel, _ = _entity(provisa_sdl, "parcels", "ref")
    spelled = [{"ref": _UUID_KEY}, {"ref": _UUID_KEY.upper()}, {"ref": _UUID_KEY.replace("-", "")}]
    found = _entities(provisa, tokens[_PARTNER], parcel, "label", spelled)
    assert [row["label"] for row in found] == ["box"] * 3
    query = "query ($r: [_Any!]!) { _entities(representations: $r) { __typename } }"
    for type_name, bad in ((flag, {"up": "yes"}), (parcel, {"ref": "zz"})):
        reps = {"r": [{"__typename": type_name, **bad}]}
        resp = _graphql(provisa, tokens[_PARTNER], query, reps)
        assert resp.status_code < 500, resp.text
        assert "Representation 0" in resp.text, resp.text


def test_typename_under_an_alias(provisa, tokens, order_type):
    (found,) = _entities(
        provisa, tokens[_PARTNER], order_type[0], "t: __typename region", [{"id": 1}]
    )
    assert (found["t"], found["region"]) == (order_type[0], "us")


def test_a_directives_missing_variable_is_the_clients_error(provisa, tokens):
    query = "query ($a: Boolean!) { orders { id internal_note @include(if: $a) } }"
    resp = _graphql(provisa, tokens[_PARTNER], query)
    assert resp.status_code == 200, resp.text
    assert "$a" in resp.json()["errors"][0]["message"], resp.text


def test_a_condition_on_a_field_the_caller_cannot_see_is_refused(provisa, tokens):
    query = '{ orders(where: {internal_note: {eq: "n1"}}) { id internal_note } }'
    body = _graphql(provisa, tokens[_PARTNER], query).json()
    assert body.get("data") is None, body
    assert body["errors"], body


def test_a_hidden_field_named_in_a_variable_is_refused(provisa, router, tokens, provisa_sdl):
    root = re.search(r"^  orders\((.*?)\): ", provisa_sdl, re.M | re.S)
    assert root, provisa_sdl[-4000:]
    (where_type,) = re.findall(r"\bwhere: (\w+)", root.group(1))
    (order_type,) = re.findall(r"\border_by: (\[?\w+!?\]?)", root.group(1))
    asked = [
        (f"$v: {where_type}", "where: $v", {"internal_note": {"eq": "n1"}}),
        (f"$v: {order_type}", "order_by: $v", [{"internal_note": "desc"}]),
    ]
    for url, selected in (
        (f"{provisa.base_url}/data/graphql", "id"),
        (f"{provisa.base_url}/data/graphql", "id internal_note"),
        (router, "id internal_note"),
    ):
        for declared, argument, value in asked:
            query = f"query ({declared}) {{ orders({argument}) {{ {selected} }} }}"
            resp = httpx.post(
                url,
                json={"query": query, "variables": {"v": value}},
                headers=tokens[_PARTNER],
                timeout=120,
            )
            assert not (resp.json().get("data") or {}).get("orders"), (query, resp.text)
            assert _PUBLISHER not in resp.text


def test_a_refused_write_says_nothing_of_the_declared_role(provisa, tokens):
    query = "mutation { insert_payouts(objects: [{id: 8, total: 1}]) { affected_rows } }"
    text = _graphql(provisa, tokens[_PARTNER], query).text
    assert '"errors"' in text or '"detail"' in text or '"error"' in text, text
    assert _PUBLISHER not in text


# -- through the router ------------------------------------------------------------------------


def test_router_fetches_entities_as_each_caller(router, tokens):
    partner = _reviewed_orders(router, tokens[_PARTNER])
    auditor = _reviewed_orders(router, tokens[_AUDITOR])

    assert partner["fast"] == {
        **{"id": 1, "region": "us", "amount": 100},
        **{"customer": "***", "internal_note": None},
    }
    assert _unread(partner["late"]), partner  # its row rule: no EU order
    assert partner["fine"] == {
        **{"id": 3, "region": "us", "amount": 300},
        **{"customer": "***", "internal_note": None},
    }

    assert _unread(auditor["fast"]), auditor  # its row rule: no order under 200
    assert auditor["late"] == {
        **{"id": 2, "region": "eu", "amount": 200},
        **{"customer": "[held]", "internal_note": "n2"},
    }
    assert auditor["fine"] == {
        **{"id": 3, "region": "us", "amount": 300},
        **{"customer": "[held]", "internal_note": "n3"},
    }


def test_router_reads_a_batch_with_a_key_its_caller_reads_masked(
    router, tokens, order_type, badge_type
):
    query = f"{{ subjects {{ ... on {order_type[0]} {{ region }} ... on {badge_type[0]} {{ label }} }} }}"

    def subjects(user: str) -> list:
        body = _ask(router, tokens[user], query)
        assert "errors" not in body, body
        return body["data"]["subjects"]

    order, badge = subjects(_PARTNER)
    assert order == {"region": "us"}
    assert badge is None or badge == {"label": None}
    assert subjects(_AUDITOR) == [{"region": "us"}, {"label": "gold"}]


def test_router_reads_root_fields_as_each_caller(router, tokens):
    query = "{ orders(order_by: [{id: asc}]) { id customer internal_note } }"

    def rows(user: str) -> list[tuple]:
        body = _ask(router, tokens[user], query)
        assert "errors" not in body, body
        return [(r["id"], r["customer"], r["internal_note"]) for r in body["data"]["orders"]]

    assert rows(_PARTNER) == [(1, "***", None), (3, "***", None)]
    assert rows(_AUDITOR) == [(2, "[held]", "n2"), (3, "[held]", "n3")]


def test_router_answers_a_table_the_caller_cannot_see_as_null(router, tokens):
    query = "{ payouts { id total } }"
    assert _ask(router, tokens[_PARTNER], query)["data"] == {"payouts": None}
    assert _ask(router, tokens[_AUDITOR], query)["data"] == {"payouts": [{"id": 7, "total": 70}]}


def test_router_never_carries_a_value_neither_caller_may_read(router, tokens):
    for user in (_PARTNER, _AUDITOR):
        text = json.dumps(_reviewed_orders(router, tokens[user]))
        for _, _, _, customer, _ in _ORDERS:
            assert f'"{customer}"' not in text


def test_router_caller_with_no_token_reads_nothing(router):
    body = _ask(router, {}, "{ orders { id region } }")
    assert not (body.get("data") or {}).get("orders"), body
    assert body["errors"], body
