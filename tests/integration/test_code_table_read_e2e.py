# Copyright (c) 2026 Kenneth Stott
# Canary: a0c3e17b-6d52-4f88-b9a4-2c1d70f6e835
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2226's scenario on a real server: a real, sandboxed Python worker reads the table it was given
over the Arrow Flight listener minted for the call, as the calling role, through the one governed
pipeline. A column the role cannot see is not available to the code; a role that can see it reads
it. The worker's sandbox opens that listener's block and neither the main Flight server nor the
minted-token pgwire listener, and the listener closes when the call ends."""

# Requirements: REQ-2226

from __future__ import annotations

import json
import socket
import struct
import time

import httpx
import pytest
import yaml

from tests.helpers import registered_id, served_build
from tests.integration.test_code_sources_e2e import _ROLE, _admin, _archive, _config
from provisa.core.port_lease import lease_ports, lease_run

pytestmark = [pytest.mark.integration]

# "analyst" itself is a standard role, which a config file cannot define (REQ-2155): this role is
# defined here, and is not an ancestor of org_admin.
_ANALYST = "ledger_analyst"

_CODE = {
    "ledger/ledger.py": r'''
import dataclasses
import json
import socket
from dataclasses import dataclass

from provisa_services import TableRef


@dataclass
class Order:
    id: int
    region: str
    secret: str
    tag: str


@dataclass
class Lean:
    id: int
    region: str


@dataclass
class Secret:
    secret: str


@dataclass
class Tag:
    tag: str


@dataclass
class Clip:
    id: int
    region: str


@dataclass
class Outcome:
    status: str
    body: str


@dataclass
class Match:
    order_id: int
    clip_id: int
    score: float


def orders() -> list[Order]:
    """@table"""
    return [Order(1, "emea", "s1", "t1"), Order(2, "amer", "s2", "t2")]


def vault() -> list[Order]:
    """@table"""
    return [Order(7, "apac", "v7", "tv")]


def clips() -> list[Clip]:
    """@table"""
    return [Clip(1, "emea"), Clip(2, "amer")]


def _rows(table: TableRef) -> Outcome:
    """The rows of the one statement the reference names, read over the Flight listener minted
    for the call (REQ-2226), each value as text."""
    try:
        read = table.read().to_pylist()
    except Exception as exc:  # the server's refusal, as the code is told it
        return Outcome("refused", str(exc))
    return Outcome("ok", json.dumps([{k: str(v) for k, v in row.items()} for row in read]))


def _read(table: TableRef) -> Outcome:
    return _rows(table)


def _read_sql(table: TableRef, sql: str) -> Outcome:
    """Like _read but runs a caller-supplied SQL statement as the same call."""
    return _rows(dataclasses.replace(table, sql=sql))


def _reach(port: int) -> Outcome:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
    except OSError as exc:
        return Outcome("refused", f"{type(exc).__name__}: {exc}")
    return Outcome("reached", str(port))


def reach(orders: TableRef[Lean], port: int) -> list[Outcome]:
    """Whether this worker can open ``port`` on loopback while its call's listener is open.

    @query
    """
    return [_reach(port)]


def own_listener(orders: TableRef[Lean]) -> list[Outcome]:
    """The call's own listener: its address, and whether this worker reached it.

    @query
    """
    port = int(orders.flight.uri.rsplit(":", 1)[1])
    reached = _reach(port)
    return [Outcome(reached.status, orders.flight.uri)]


def read_lean(orders: TableRef[Lean]) -> list[Outcome]:
    """@query"""
    return [_read(orders)]


def read_secret(orders: TableRef[Secret]) -> list[Outcome]:
    """@query"""
    return [_read(orders)]


def read_whole(orders: TableRef[Order]) -> list[Outcome]:
    """@query"""
    return [_read(orders)]


def read_tag(orders: TableRef[Tag]) -> list[Outcome]:
    """@query"""
    return [_read(orders)]


def read_clips(clips: TableRef[Clip]) -> list[Outcome]:
    """@query"""
    return [_read(clips)]


def match_region(orders: TableRef[Lean], clips: TableRef[Clip]) -> list[Match]:
    """A code resolver: which clip each order relates to. It compares regions here; a real one
    would match by distance, vector or a fuzzy rule. It reads both tables as its caller.

    @query
    """
    read_orders, read_clips = _read(orders), _read(clips)
    if read_orders.status != "ok" or read_clips.status != "ok":
        raise RuntimeError(f"{read_orders.body} {read_clips.body}")
    return [
        Match(int(o["id"]), int(c["id"]), 1.0)
        for o in json.loads(read_orders.body)
        for c in json.loads(read_clips.body)
        if o["region"] == c["region"]
    ]


def read_star(orders: TableRef[Lean]) -> list[Outcome]:
    """Sends SELECT * so the governed pipeline determines the visible columns.

    @query
    """
    return [_read_sql(orders, "SELECT * FROM fx.orders")]


def read_qualified_secret(orders: TableRef[Secret]) -> list[Outcome]:
    """Uses a table alias so the qualified-column visibility check fires.

    @query
    """
    return [_read_sql(orders, "SELECT o.secret FROM fx.orders AS o")]
''',
}


def _column(name: str, data_type: str, *roles: str) -> str:
    visible = ", ".join(f'"{r}"' for r in roles)
    return f'{{name: "{name}", visibleTo: [{visible}], dataType: "{data_type}"}}'


def _column_masked(
    name: str, data_type: str, mask_value: str, unmasked_role: str, *other_roles: str
) -> str:
    """Column visible to all named roles; ``unmasked_role`` sees the real value, the rest see
    ``mask_value`` (a constant mask applied by the governed pipeline, REQ-2226)."""
    all_visible = ", ".join(f'"{r}"' for r in [unmasked_role, *other_roles])
    return (
        f'{{name: "{name}", visibleTo: [{all_visible}], dataType: "{data_type}", '
        f'masks: [{{to: ["{unmasked_role}"]}}, {{mask: {{type: "constant", value: "{mask_value}"}}}}]}}'
    )


@pytest.fixture(scope="module")
def minted_port():
    return lease_ports(1)[0]


@pytest.fixture(scope="module")
def flight_block():
    """The block the calls' Flight listeners open on (REQ-2226)."""
    return lease_run(4)


@pytest.fixture(scope="module")
def server(tmp_path_factory, minted_port, flight_block):
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("code_table_read")
    config = _config()
    config["roles"] = [
        {
            "id": _ANALYST,
            "description": "Test role.",
            # A child holds only what it is given of what its parents hold (REQ-2155). /data/sql
            # needs query_development, a command needs command_execution, and of the standard
            # roles data_writer is the one holding those with full_results.
            "parents": ["data_writer"],
            "capabilities": ["usage", "query_development", "command_execution", "full_results"],
            "domain_access": ["*"],
        }
    ]
    path = work / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = IsolatedServer(
        "code_table_read",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
        env={
            "PROVISA_RUNTIME_DEPS_CACHE": str(tmp_path_factory.mktemp("runtime-deps")),
            "PROVISA_MINTED_PGWIRE_PORT": str(minted_port),
            "PROVISA_MINTED_FLIGHT_PORT": str(flight_block),
            "PROVISA_MINTED_FLIGHT_PORTS": "4",
        },
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _command(srv, function: str) -> None:
    response = httpx.post(
        f"{srv.base_url}/admin/actions/functions",
        json={
            "name": function,
            "sourceId": "ledger",
            "functionName": function,
            "domainId": "fx",
            "visibleTo": [_ROLE, _ANALYST],
        },
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text


@pytest.fixture(scope="module")
def ledger(server):
    upload = httpx.post(
        f"{server.base_url}/admin/orgs/{server.org_id}/code-uploads/archive",
        params={"filename": "ledger.zip"},
        content=_archive(_CODE),
        headers={"X-Provisa-Role": _ROLE, "Content-Type": "application/octet-stream"},
        timeout=server.request_timeout + 30,
    )
    assert upload.status_code == 200, upload.text
    mapping = {
        "runtime": "python",
        "code": {"kind": "upload", "upload": upload.json()["content_hash"]},
    }
    _admin(
        server,
        f'createSource(input: {{id: "ledger", type: "python", host: "", port: 0, database: "", '
        f"cacheTtl: 300, mappingJson: {json.dumps(json.dumps(mapping))}}})",
    )
    ids: dict[str, int] = {}
    # A view is built as the organisation's administrator (mv.governed_build), so "vault" grants
    # its secret to a role that is not that administrator's ancestor.
    # For "orders": _ROLE is the unmasked role for "tag" (analyst sees ***).
    # For "vault": _ANALYST is the unmasked role for "tag" (analyst sees the real value; org_admin
    #   sees *** — the MV build runs as org_admin, so vault_digest captures the masked value).
    for table, secret_reader, tag_unmasked in (
        ("orders", _ROLE, _ROLE),
        ("vault", _ANALYST, _ANALYST),
    ):
        # "tag" is visible to both roles but masked for one of them (REQ-2226: masking runs
        # through the same governed pipeline as column visibility).
        tag_masked = _ANALYST if tag_unmasked == _ROLE else _ROLE
        columns = [
            _column("id", "bigint", _ROLE, _ANALYST),
            _column("region", "text", _ROLE, _ANALYST),
            _column("secret", "text", secret_reader),
            _column_masked("tag", "text", "***", tag_unmasked, tag_masked),
        ]
        registered = _admin(
            server,
            'registerTable(input: {sourceId: "ledger", domainId: "fx", schemaName: "default", '
            f'tableName: "{table}", cacheTtl: 300, columns: [{", ".join(columns)}]}})',
        )
        ids[table] = registered_id(registered["message"])
    # "clips" carries a row-level security rule: analyst may only read the row whose id = 1,
    # so the governed pipeline's RLS enforcement is covered on the minted-token listener (REQ-2226).
    clips_cols = [
        _column("id", "bigint", _ROLE, _ANALYST),
        _column("region", "text", _ROLE, _ANALYST),
    ]
    _admin(
        server,
        'registerTable(input: {sourceId: "ledger", domainId: "fx", schemaName: "default", '
        f'tableName: "clips", cacheTtl: 300, columns: [{", ".join(clips_cols)}]}})',
    )
    _admin(
        server,
        f'upsertRlsRule(input: {{tableId: "clips", roleId: "{_ANALYST}", filterExpr: "id = 1", '
        'description: "Analyst reads only clip 1."})',
    )
    for function in (
        "read_lean",
        "read_secret",
        "read_whole",
        "read_tag",
        "read_clips",
        "read_star",
        "read_qualified_secret",
        "match_region",
        "reach",
        "own_listener",
    ):
        _command(server, function)
    return ids


@pytest.fixture(scope="module")
def vault_digest(server, ledger):
    """A materialized view over a @query whose input is the governed table "vault", built."""
    sql = "SELECT r.status, r.body FROM read_whole('fx.vault') AS r"
    columns = [_column("status", "text", _ROLE, _ANALYST), _column("body", "text", _ROLE, _ANALYST)]
    _admin(
        server,
        'registerTable(input: {sourceId: "__derived__", domainId: "fx", schemaName: "views", '
        f'tableName: "vault_digest", alias: "vault_digest", viewSql: {json.dumps(sql)}, '
        f"materialize: true, mvRefreshInterval: 3600, columns: [{', '.join(columns)}]}})",
    )
    refreshed = _admin(
        server, f'refreshMv(mvId: "{served_build(server.base_url, "vault_digest")}")'
    )
    assert refreshed["success"], refreshed


def _call(srv, role: str, sql: str) -> dict:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": role},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    (row,) = response.json()["data"]["sql"]
    return row


def test_a_worker_reads_its_table_as_the_calling_role(server, ledger):
    row = _call(server, _ANALYST, "SELECT * FROM read_lean('fx.orders')")
    assert row["status"] == "ok", row
    rows = json.loads(row["body"])
    assert rows == [{"id": "1", "region": "emea"}, {"id": "2", "region": "amer"}]


def test_a_column_the_role_cannot_see_is_not_available_to_the_code(server, ledger):
    row = _call(server, _ANALYST, "SELECT * FROM read_secret('fx.orders')")
    assert row["status"] == "refused", row
    assert "secret" in row["body"]


def test_a_role_that_can_see_the_column_reads_it(server, ledger):
    row = _call(server, _ROLE, "SELECT * FROM read_secret('fx.orders')")
    assert row["status"] == "ok", row
    assert json.loads(row["body"]) == [{"secret": "s1"}, {"secret": "s2"}]


def test_the_read_composes_inline_with_a_where_clause(server, ledger):
    row = _call(
        server, _ANALYST, "SELECT r.status FROM read_lean('fx.orders') AS r WHERE r.status = 'ok'"
    )
    assert row == {"status": "ok"}


def test_the_input_is_readable_by_a_role_granted_its_every_column(server, ledger):
    row = _call(server, _ANALYST, "SELECT * FROM read_whole('fx.vault')")
    assert row["status"] == "ok", row
    # vault grants every column (id, region, secret, tag) to _ANALYST (REQ-2226).
    assert json.loads(row["body"]) == [{"id": "7", "region": "apac", "secret": "v7", "tag": "tv"}]


def test_a_view_built_as_a_role_that_cannot_see_a_column_reads_as_that_role(server, vault_digest):
    """The reader here holds the column, so a refusal can only be what the build stored: the code
    ran as the administrator, which does not."""
    deadline = time.monotonic() + 300
    while True:
        response = httpx.post(
            f"{server.base_url}/data/sql",
            json={"sql": "SELECT status, body FROM vault_digest"},
            headers={"X-Provisa-Role": _ANALYST},
            timeout=server.request_timeout + 120,
        )
        rows = response.json()["data"]["sql"] if response.status_code == 200 else []
        if rows and rows[0]["status"] == "refused":
            break
        assert time.monotonic() < deadline, f"{response.text}\n{server.dump_stderr_debug()[-6000:]}"
        time.sleep(2)
    assert len(rows) == 1, rows
    assert "secret" in rows[0]["body"]


def test_the_views_lineage_runs_from_the_input_through_the_command(server, vault_digest):
    response = httpx.get(
        f"{server.base_url}/admin/lineage/federation",
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    graph = response.json()
    outputs = {
        n["column"]: n["id"]
        for n in graph["nodes"]
        if (n["relation"] or "").endswith("vault_digest")
    }
    assert set(outputs) == {"status", "body"}, graph["nodes"]
    for output in outputs.values():
        reached, commands, frontier = set(), set(), [output]
        while frontier:
            at = frontier.pop()
            for edge in graph["edges"]:
                if edge["target"] == at and edge["source"] not in reached:
                    reached.add(edge["source"])
                    frontier.append(edge["source"])
                    commands |= {o["name"] for o in edge["ops"] if o["kind"] == "command"}
        assert "fx.vault.id" in reached, reached
        assert "read_whole" in commands, commands


def test_a_select_star_excludes_a_column_the_role_cannot_see(server, ledger):
    """SELECT * through the minted listener expands only to the visible columns (REQ-2226):
    ``secret`` is hidden from ``ledger_analyst``, so it must not appear in the result."""
    row = _call(server, _ANALYST, "SELECT * FROM read_star('fx.orders')")
    assert row["status"] == "ok", row
    rows = json.loads(row["body"])
    assert len(rows) == 2, rows
    assert all("secret" not in r for r in rows), rows
    assert [r["id"] for r in rows] == ["1", "2"]


def test_a_qualified_column_the_role_cannot_see_is_refused(server, ledger):
    """A qualified reference ``o.secret`` is refused just like an unqualified one (REQ-2226):
    the governed pipeline's column-visibility check covers the alias/qualified path."""
    row = _call(server, _ANALYST, "SELECT * FROM read_qualified_secret('fx.orders')")
    assert row["status"] == "refused", row
    assert "secret" in row["body"]


def test_a_masked_column_returns_the_mask_value(server, ledger):
    """A column the calling role can read but that carries a mask delivers the mask value,
    not the raw value, through the minted-token listener (REQ-2226)."""
    # _ANALYST: visible but masked — must receive the constant "***".
    row = _call(server, _ANALYST, "SELECT * FROM read_tag('fx.orders')")
    assert row["status"] == "ok", row
    assert json.loads(row["body"]) == [{"tag": "***"}, {"tag": "***"}]
    # _ROLE: exempt from the mask — must receive the real values.
    row = _call(server, _ROLE, "SELECT * FROM read_tag('fx.orders')")
    assert row["status"] == "ok", row
    assert json.loads(row["body"]) == [{"tag": "t1"}, {"tag": "t2"}]


def test_a_row_rule_narrows_the_rows_the_calling_role_reads(server, ledger):
    """A domain row rule scoped to a role restricts what that role reads through the minted
    listener, while a role without that rule reads all rows (REQ-2226)."""
    # _ANALYST has an RLS rule on "clips": only id = 1 passes.
    row = _call(server, _ANALYST, "SELECT * FROM read_clips('fx.clips')")
    assert row["status"] == "ok", row
    assert json.loads(row["body"]) == [{"id": "1", "region": "emea"}]
    # _ROLE has no RLS rule — reads both rows.
    row = _call(server, _ROLE, "SELECT * FROM read_clips('fx.clips')")
    assert row["status"] == "ok", row
    assert json.loads(row["body"]) == [{"id": "1", "region": "emea"}, {"id": "2", "region": "amer"}]


def test_the_listener_refuses_a_wrong_token(server, ledger, minted_port):
    start = b"user\0call\0\0"
    with socket.create_connection(("127.0.0.1", minted_port), timeout=10) as sock:
        sock.sendall(struct.pack("!ii", 8 + len(start), 196608) + start)
        assert sock.recv(1) == b"R"  # a password is asked for
        (length,) = struct.unpack("!i", sock.recv(4))
        sock.recv(length - 4)
        secret = b"provisa_call_wrong\0"
        sock.sendall(b"p" + struct.pack("!i", 4 + len(secret)) + secret)
        assert sock.recv(1) == b"E"
        assert b"28P01" in sock.recv(4096)


@pytest.mark.parametrize(("reader", "table"), [(_ANALYST, "orders"), (_ROLE, "vault")])
def test_a_direct_read_of_a_column_the_role_is_not_granted_is_refused(
    server, ledger, reader, table
):
    """REQ-2154, REQ-2226: a column registered with a grant list named is granted exactly that
    list, so a role it does not name is refused the column on a direct read too, not only through
    the minted-token listener. ``orders`` grants ``secret`` to org_admin only and ``vault`` to the
    analyst only: neither registration adds the registrant or Viewer to a named list."""
    response = httpx.post(
        f"{server.base_url}/data/sql",
        json={"sql": f"SELECT secret FROM fx.{table}"},
        headers={"X-Provisa-Role": reader},
        timeout=server.request_timeout + 120,
    )
    assert response.status_code != 200, response.text
    assert "Column 'secret' is not visible to this role" in response.text


@pytest.mark.parametrize(("reader", "table"), [(_ROLE, "orders"), (_ANALYST, "vault")])
def test_a_direct_read_of_a_granted_column_is_served(server, ledger, reader, table):
    response = httpx.post(
        f"{server.base_url}/data/sql",
        json={"sql": f"SELECT secret FROM fx.{table}"},
        headers={"X-Provisa-Role": reader},
        timeout=server.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["sql"], response.text


def test_the_served_grant_of_a_named_column_is_the_named_list(server, ledger):
    """The admin's access view of ``secret`` names only the role its registration named (and
    that role's ancestors' grants never widen it to a sibling): no Viewer grant on it.
    Each table is queried as the role that IS served ``secret`` (REQ-2162: the access view is
    capped by the viewer's own read rights)."""
    for table, reader, other in (("orders", _ROLE, _ANALYST), ("vault", _ANALYST, _ROLE)):
        response = httpx.get(
            f"{server.base_url}/admin/tables/{ledger[table]}/access",
            headers={"X-Provisa-Role": reader},
            timeout=server.request_timeout + 120,
        )
        assert response.status_code == 200, response.text
        (secret,) = [c for c in response.json()["columns"] if c["name"] == "secret"]
        readers = {a["role"] for a in secret["access"] if a["read"]}
        assert reader in readers, secret
        assert other not in readers, secret
        assert "viewer" not in readers, secret


# -- REQ-2226: the listener minted for the call, and nothing else of Provisa's -----------------


def test_the_worker_reads_over_its_calls_own_listener_on_the_block(server, ledger, flight_block):
    row = _call(server, _ANALYST, "SELECT * FROM own_listener('fx.orders')")
    assert row["status"] == "reached", row
    port = int(row["body"].rsplit(":", 1)[1])
    assert row["body"].startswith("grpc://127.0.0.1:")
    assert flight_block <= port < flight_block + 4


def test_the_listener_closes_when_the_call_ends(server, ledger):
    row = _call(server, _ANALYST, "SELECT * FROM own_listener('fx.orders')")
    port = int(row["body"].rsplit(":", 1)[1])
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=10).close()


def test_the_worker_cannot_reach_the_main_flight_server(server, ledger):
    row = _call(server, _ANALYST, f"SELECT * FROM reach('fx.orders', {server.flight_port})")
    assert row["status"] == "refused", row


def test_the_worker_cannot_reach_the_minted_pgwire_listener(server, ledger, minted_port):
    row = _call(server, _ANALYST, f"SELECT * FROM reach('fx.orders', {minted_port})")
    assert row["status"] == "refused", row


# REQ-2249: a code resolver set -- one resolver picked, kept as a bridge view over its call and one
# junction relationship through it (the two plain relationships are not saved, as GraphQL serves
# junction relationships, REQ-1586). Landed, the matches are built as the organisation's
# administrator and served from the view; following the junction applies the reader's row rules
# at each hop.

_RESOLVER_SET = (
    'id: "order_clips", resolver: "match_region", sourceTable: "orders", sourceColumn: "id", '
    'sourceMatch: "order_id", targetTable: "clips", targetColumn: "id", targetMatch: "clip_id"'
)


def _try(srv, mutation: str) -> dict:
    """An admin mutation's result, refused or not."""
    response = httpx.post(
        f"{srv.base_url}/admin/graphql",
        json={"query": "mutation { " + mutation + " { success message code } }"},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    assert "errors" not in response.json(), response.text
    (result,) = response.json()["data"].values()
    return result


def _graphql(srv, role: str, query: str) -> dict:
    response = httpx.post(
        f"{srv.base_url}/data/graphql",
        json={"query": query},
        headers={"X-Provisa-Role": role},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert not body.get("errors"), body
    return body["data"]


@pytest.fixture(scope="module")
def order_clips(server, ledger):
    """The set saved landed, and its matches built."""
    _admin(server, f"createCodeResolver(input: {{{_RESOLVER_SET}}})")
    refreshed = _admin(server, f'refreshMv(mvId: "{served_build(server.base_url, "order_clips")}")')
    assert refreshed["success"], refreshed


#: GraphQL follows the junction to the matched target rows; the score is Cypher's edge property.
_FOLLOW = "{ orders(order_by: {id: asc}) { id order_clips { id region } } }"


def test_a_landed_code_resolver_is_followed_to_its_matches_and_the_target(server, order_clips):
    deadline = time.monotonic() + 300
    while True:
        orders = _graphql(server, _ROLE, _FOLLOW)["orders"]
        if all(o["order_clips"] for o in orders):
            break
        assert time.monotonic() < deadline, orders
        time.sleep(2)
    assert orders == [
        {"id": 1, "order_clips": [{"id": 1, "region": "emea"}]},
        {"id": 2, "order_clips": [{"id": 2, "region": "amer"}]},
    ]


def test_the_target_is_read_under_the_readers_row_rules(server, order_clips):
    """The landed matches were built as the administrator, who reads both clips; the analyst's
    row rule on clips (id = 1) holds at each hop (REQ-2249): the stored bridge rows are filtered
    by the analyst's rule on each input through its relationship to the view, so order 2's match
    (clip 2) is not served to the analyst at all (REQ-2131, amended 2026-11-16: a code-command
    view's bridge rows are filtered by the reader's rule on each input, through its relationship).
    GraphQL reads the junction's target rows; the score is not among them."""
    orders = _graphql(server, _ANALYST, _FOLLOW)["orders"]
    assert orders[0]["order_clips"] == [{"id": 1, "region": "emea"}]
    assert orders[1]["order_clips"] == []


def test_a_resolver_whose_rows_lack_a_key_is_refused_with_the_reason(server, ledger):
    refused = _try(
        server,
        'createCodeResolver(input: {id: "order_regions", resolver: "match_region", '
        'sourceTable: "orders", sourceColumn: "id", sourceMatch: "order_id", '
        'targetTable: "clips", targetColumn: "id", targetMatch: "region_id"})',
    )
    assert not refused["success"]
    assert refused["code"] == "schema.code_resolver_refused"
    assert "its rows carry no 'region_id'" in refused["message"], refused


def test_a_part_of_the_set_is_not_retired_apart_from_it(server, order_clips):
    refused = _try(server, 'deleteRelationship(id: "order_clips")')
    assert not refused["success"]
    assert refused["code"] == "schema.code_resolver_part", refused


def test_cypher_serves_the_set_as_one_edge_carrying_the_score(server, order_clips):
    """The junction relationship is Cypher's edge from an order to its clip; the match's other
    column is the edge's property. The bridge itself is no node."""
    response = httpx.post(
        f"{server.base_url}/data/cypher",
        json={
            "query": "MATCH (o)-[m:ORDER_CLIPS]->(c) "
            "RETURN o.id AS order_id, m.score AS score, c.id AS clip_id ORDER BY order_id"
        },
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    answer = response.json()
    rows = [
        tuple(r[c] for c in answer["columns"]) if isinstance(r, dict) else tuple(r)
        for r in answer["rows"]
    ]
    assert rows == [(1, 1.0, 1), (2, 1.0, 2)], answer


def test_retiring_the_set_retires_the_bridge_and_junction_and_keeps_the_name(server, order_clips):
    """Last in the module: it retires the set the tests above follow."""
    retired = _admin(server, 'retireCodeResolver(id: "order_clips")')
    assert retired["success"], retired
    response = httpx.post(
        f"{server.base_url}/admin/graphql",
        json={"query": "{ relationships { id } codeResolvers { id } }"},
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 120,
    )
    listed = response.json()["data"]
    assert "order_clips" not in {r["id"] for r in listed["relationships"]}
    assert listed["codeResolvers"] == []
    again = _try(server, f"createCodeResolver(input: {{{_RESOLVER_SET}}})")
    assert not again["success"], again
