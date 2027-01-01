# Copyright (c) 2026 Kenneth Stott
# Canary: 9a6b3feb-ff24-4282-ad97-e9bd0253fece
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The benchmark features' stack, oracle and checks, which the files that test them share (REQ-1911,
REQ-2092): test_bench_features_e2e.py (requests, cache, load), test_bench_features_joins_e2e.py
(joins, route, replication, roles) and test_bench_features_governance_e2e.py (governance,
telemetry). Each file brings up its own stack.

The bench's own request generation (demo/named/perf/bench: request_mix's RequestGenerator, its
Renderer and optimistic_load's per-transport clients) is driven against a real stack: its own
compose project with the four sources (PostgreSQL, ClickHouse, MongoDB, Neo4j) on leased ports,
seeded small, and an isolated Provisa server on the perf demo's config -- the bench's local proof's
provisioning (local_proof.py), never the perf VMs, never the maintainer's local-dev instance.

For each knob the generator honours, and the governance, cache and join-replication knobs, a few
requests are sent over every transport that can spell them, and each answer is checked against the
expected rows read from the source itself (never through Provisa). A request carries no ORDER BY,
so its LIMIT names no fixed rows: an answer is correct when every row it returns is one of the
expected rows (a multiset), as many as the limit allows (min(limit, matching)), with the requested
columns; a join's every (parent, child) pair joins. A governance knob is also shown applied: the
rule's predicate in the governed SQL, the role the audit log records, the masked columns null.

Each request's latency is written to results/<test file>_latency.json, as data: nothing is
asserted of it.
"""

# Requirements: REQ-1911, REQ-2092

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))  # the bench's modules import each other by their own names

import contract_model as cm  # noqa: E402
import local_proof as lp  # noqa: E402
import optimistic_load as ol  # noqa: E402
import request_mix  # noqa: E402
import request_render  # noqa: E402
import setup_contract as sc  # noqa: E402

# The gated transports: every one but sparql, which rejoins as a separate run once the ontology
# work exposes the bench tables over SPARQL (until then the deployment exposes none there).
UNGATED = ("sparql",)
TRANSPORTS = tuple(t for t in ol.TRANSPORTS if t not in UNGATED)
JOIN_TRANSPORTS = tuple(t for t in cm.JOIN_TRANSPORTS if t in TRANSPORTS)
SOURCES = tuple(lp.SOURCES)
# The sources whose tables the stack's engine (DuckDB) replicates row by row: it attaches neither
# (the mongo extension has no build for DuckDB 2.0.1), so their row_materialize applies (REQ-1865)
# and a read of one is answered only through a filter on its key, or a join that supplies it.
ROW_LEVEL_SOURCES = ("bench-mongodb", "bench-neo4j")
READER = "bench_feat_reader"  # the second contract role: a child of org_admin
PER_CELL = 3  # requests per (knob, transport[, source]) cell
# The roles the MCP server may act as over loopback (mcp.role, a pin): every role a request names --
# the contract's two, the governance knobs' deepest chain (role_depth 3) and derived roles (2).
MCP_ROLES = ",".join(
    [
        "org_admin",
        READER,
        *(cm.chain_role("org_admin", level) for level in (1, 2, 3)),
        *(f"{cm.derived_attribute(i)}__{cm.DERIVED_VALUE}" for i in (1, 2)),
    ]
)


# --------------------------------------------------------------------------------------------
# What the sources hold: the expected rows
# --------------------------------------------------------------------------------------------


def norm(value: Any) -> Any:
    """A value as answers and sources are compared: numbers as a rounded float (a gRPC int64 is a
    JSON string, a PostgreSQL numeric a Decimal), everything else as text."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), 6)
    text = str(value)
    try:
        return round(float(text), 6)
    except ValueError:
        return text


def mongo_column_paths() -> dict[str, str]:
    """order_docs' registered columns, each to the document path it reads (its name when flat)."""
    config = yaml.safe_load((lp.PERF / "config.yaml").read_text())
    (table,) = [t for t in config["tables"] if t["table"] == "order_docs"]
    return {c["name"]: c.get("path") or c["name"] for c in table["columns"]}


def _at(doc: dict[str, Any], path: str) -> Any:
    value: Any = doc
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


class Oracle:
    """Every row of every contract table, read from its source once."""

    def __init__(self, ports: dict[str, int]) -> None:
        self.tables: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._read_postgres(ports["bench-postgresql"])
        self._read_clickhouse(ports["bench-clickhouse"])
        self._read_mongo(ports["bench-mongodb"])
        self._read_neo4j(ports["neo4j-http"])

    def _read_postgres(self, port: int) -> None:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            user="provisa",
            password="provisa",
            dbname="provisa_bench",
            row_factory=dict_row,
        ) as conn:
            for table in ("orders", "order_items"):
                rows = conn.execute(f"SELECT * FROM public.{table}").fetchall()  # noqa: S608
                self.tables[("bench-postgresql", table)] = [dict(r) for r in rows]

    def _read_clickhouse(self, port: int) -> None:
        import clickhouse_connect

        client = clickhouse_connect.get_client(
            host="127.0.0.1", port=port, username="default", password="provisa"
        )
        result = client.query("SELECT * FROM default.order_events")
        self.tables[("bench-clickhouse", "order_events")] = list(result.named_results())
        client.close()

    def _read_mongo(self, port: int) -> None:
        from pymongo import MongoClient

        # A registered column may read a nested field (shipping_carrier: path shipping.carrier):
        # each document is read as the perf demo's registration names its columns.
        paths = mongo_column_paths()
        client: MongoClient = MongoClient(host="127.0.0.1", port=port, directConnection=True)
        docs = client["provisa_bench"]["order_docs"].find({}, {"_id": 0})
        self.tables[("bench-mongodb", "order_docs")] = [
            {name: _at(d, path) for name, path in paths.items()} for d in docs
        ]
        client.close()

    def _read_neo4j(self, port: int) -> None:
        resp = httpx.post(
            f"http://127.0.0.1:{port}/db/neo4j/tx/commit",
            json={"statements": [{"statement": "MATCH (o:Order) RETURN properties(o) AS p"}]},
            timeout=120,
        )
        resp.raise_for_status()
        body = resp.json()
        assert not body["errors"], body["errors"]
        data = body["results"][0]["data"]
        self.tables[("bench-neo4j", "bench_order_node")] = [d["row"][0] for d in data]

    def rows(self, source: str, table: str) -> list[dict[str, Any]]:
        return self.tables[(source, table)]


# --------------------------------------------------------------------------------------------
# Checking an answer
# --------------------------------------------------------------------------------------------


def key_map(table: cm.Table) -> dict[str, str]:
    """Each spelling of each column (its contract name and every language's) to its contract name."""
    out: dict[str, str] = {}
    for col in table.columns:
        out[col.name.lower()] = col.name
        for spelled in col.names.values():
            out[str(spelled).lower()] = col.name
    return out


def projected(
    row: dict[str, Any], keys: dict[str, str], wanted: tuple[str, ...]
) -> tuple[Any, ...]:
    by_name = {keys[k.lower()]: v for k, v in row.items() if k.lower() in keys}
    missing = [c for c in wanted if c not in by_name]
    assert not missing, f"the answer has no {missing} (row {row})"
    return tuple(norm(by_name[c]) for c in wanted)


def expected_rows(
    oracle: Oracle, table: cm.Table, spec: request_mix.RequestSpec, masked: set[str]
) -> Counter:
    """The rows ``spec`` may answer, as a multiset of its columns' values; a masked column is null."""
    out: Counter = Counter()
    for row in oracle.rows(spec.source, spec.table):
        if all(norm(row.get(c)) == norm(v) for c, v in spec.filters):
            out[tuple(None if c in masked else norm(row.get(c)) for c in spec.columns)] += 1
    return out


def check_single(
    transport: str,
    table: cm.Table,
    spec: request_mix.RequestSpec,
    columns: list[str],
    rows: list[dict[str, Any]],
    oracle: Oracle,
    masked: set[str] = frozenset(),  # type: ignore[assignment]
) -> None:
    keys = key_map(table)
    returned = {keys[c.lower()] for c in columns if c.lower() in keys}
    # An empty answer names no column on a transport that reads its columns off its rows (GraphQL,
    # Cypher, REST, JSON:API): the count check below still holds it to the expected rows.
    if rows or columns:
        if transport == "grpc":
            # gRPC answers every column of the row, whatever the read mask (optimistic_load.NOTES).
            assert set(spec.columns) <= returned, (columns, spec.columns)
        elif transport == "jsonapi":
            # a JSON:API resource always carries its id, the table's base column
            assert set(spec.columns) <= returned <= {*spec.columns, table.base_column}, (
                transport,
                columns,
                spec.columns,
            )
        else:
            assert returned == set(spec.columns), (transport, columns, spec.columns)
    expected = expected_rows(oracle, table, spec, masked)
    got = Counter(projected(r, keys, spec.columns) for r in rows)
    extra = got - expected
    assert not extra, f"{transport}: rows not in {spec.source}.{spec.table}: {list(extra)[:3]}"
    assert sum(got.values()) == min(spec.rows, sum(expected.values())), (
        transport,
        sum(got.values()),
        spec.rows,
        sum(expected.values()),
    )


def check_join(
    transport: str,
    setup: cm.Setup,
    spec: request_mix.RequestSpec,
    rows: list[dict[str, Any]],
    oracle: Oracle,
) -> None:
    """One join step: every returned parent is a parent row the filters admit, and its child's
    base value is a child row whose join column equals some such parent's."""
    (step,) = spec.joins
    tables = {(sid, t.name): t for sid, s in setup.sources.items() for t in s.tables}
    parent_t = tables[(spec.source, spec.table)]
    child_t = tables[(step.child_source, step.child_table)]
    parents = [
        r
        for r in oracle.rows(spec.source, spec.table)
        if all(norm(r.get(c)) == norm(v) for c, v in spec.filters)
    ]
    children = oracle.rows(step.child_source, step.child_table)
    by_join: dict[Any, set[Any]] = {}
    for c in children:
        by_join.setdefault(norm(c.get(step.child_column)), set()).add(
            norm(c.get(child_t.base_column))
        )
    parent_keys = key_map(parent_t)

    def joins(parent_values: tuple[Any, ...], child_base: Any) -> bool:
        for p in parents:
            if tuple(norm(p.get(c)) for c in spec.columns) == parent_values:
                if child_base in by_join.get(norm(p.get(step.parent_column)), set()):
                    return True
        return False

    pairs: list[tuple[tuple[Any, ...], Any]] = []
    child_alias = f"{child_t.name}_{child_t.base_column}".lower()
    for row in rows:
        own = projected(row, parent_keys, spec.columns)
        nested = next((v for k, v in row.items() if k == step.graphql_field), None)
        if nested is not None or step.graphql_field in row:  # GraphQL: the child is nested
            kids = nested if isinstance(nested, list) else [nested] if nested else []
            child_keys = key_map(child_t)
            for kid in kids:
                (base,) = projected(kid, child_keys, (child_t.base_column,))
                pairs.append((own, base))
        else:
            base = next(norm(v) for k, v in row.items() if k.lower() == child_alias)
            pairs.append((own, base))
    bad = [p for p in pairs if not joins(*p)]
    assert not bad, f"{transport}: pairs that do not join: {bad[:3]}"
    assert len(rows) <= spec.rows, (transport, len(rows), spec.rows)
    assert pairs, f"{transport}: the join answered no pair"


# --------------------------------------------------------------------------------------------
# The stack
# --------------------------------------------------------------------------------------------


@dataclass
class Stack:
    server: Any
    raw: dict[str, Any]
    resolved: Any
    bound: cm.Setup
    ep: ol.Endpoints
    oracle: Oracle
    ports: dict[str, int]
    latency: list[dict[str, Any]] = field(default_factory=list)


_STACK_ENV = ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD", "PROVISA_HTTP_BASE_URL")


@contextmanager
def running_stack(name: str) -> Iterator[Stack]:
    """The compose project and the server on it, up while the context is open. ``name`` (the test
    file's) names the latency file written at its end."""
    from provisa.core.port_lease import lease_ports

    leased = lease_ports(7)
    ports = {
        "bench-postgresql": leased[0],
        "bench-clickhouse": leased[1],
        "bench-mongodb": leased[2],
        "neo4j-http": leased[3],
        "neo4j-bolt": leased[4],
        "mcp": leased[5],
        "bench-clickhouse-native": leased[6],
    }
    project = f"provisa-benchfeat-{os.getpid()}"
    tmp = Path(tempfile.mkdtemp(prefix="benchfeat-"))
    compose = ["docker", "compose", "-p", project, "-f", str(lp.compose_file(ports, tmp))]
    saved = {k: os.environ.get(k) for k in _STACK_ENV}
    server = None
    built: Stack | None = None
    try:
        for service in ("postgresql", "mongodb", "clickhouse", "neo4j"):
            lp.run([*compose, "up", "-d", "--wait", service])
        lp.seed(ports)
        lp.control_plane_on_stack(ports)
        server = start_server(ports)
        raw = lp.proof_contract(server, project)
        raw["deployment"]["roles"] = [{"role": "org_admin", "weight": 1.0}]
        for transport in UNGATED:
            raw["transports"].pop(transport)
        raw["deployment"]["endpoints"]["mcp"]["url"] = f"http://127.0.0.1:{ports['mcp']}/mcp"
        contract = tmp / "contract.yaml"
        contract.write_text(yaml.safe_dump(raw, sort_keys=False))
        os.environ["PROVISA_HTTP_BASE_URL"] = server.base_url
        unbound = sc.load_setup(contract, known_transports=list(TRANSPORTS))
        resolved = ol.resolve_names(
            argparse.Namespace(setup=str(contract), resolved_names=None), unbound, tmp
        )
        bound = sc.load_setup(
            contract,
            known_transports=list(TRANSPORTS),
            deployment=resolved,
            verify_replication=False,
        )
        built = Stack(
            server, raw, resolved, bound, ol.endpoints_from_setup(bound), Oracle(ports), ports
        )
        yield built
    finally:
        if built is not None:
            # A file, not a folder: the lane report reads every folder under results/ as a lane
            # (run 43634925767). One per test file: they may run in one session.
            out = REPO / "results" / f"{name}_latency.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(built.latency, indent=1))
        if server is not None:
            server.stop_process()
        subprocess.run([*compose, "down", "-v", "--remove-orphans"], check=False)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def start_server(ports: dict[str, int], **env: str) -> Any:
    """The isolated server on the perf demo's config over the stack's sources, every transport on,
    MCP on its own leased port (it is opt-in: PROVISA_MCP_PORT)."""
    server = lp._proof_server_class()(  # noqa: SLF001
        f"benchfeat{os.getpid()}{len(env)}",
        engine="duckdb",
        control_plane="own",
        enable_pgwire=True,
        enable_bolt=True,
        await_flight=True,
        await_grpc=True,
        config=str(lp.PERF / "config.yaml"),
        env={
            **lp._server_env(ports),  # noqa: SLF001
            "PROVISA_MCP_PORT": str(ports["mcp"]),
            # loopback: the harness's pinned roles apply to a call with no bearer (mcp_pin); off
            # loopback a bearer is required
            "PROVISA_MCP_HOST": "127.0.0.1",
            "PROVISA_MCP_ROLE": MCP_ROLES,
            **env,
        },
    )
    server.start(timeout=600)
    deadline = time.monotonic() + 120
    while True:  # the MCP server binds beside the app, after the app answers
        try:
            httpx.get(f"http://127.0.0.1:{ports['mcp']}/mcp", timeout=5)
            break
        except httpx.TransportError:
            assert time.monotonic() < deadline, "the MCP server did not come up"
            time.sleep(1)
    return server


def variant(
    stack: Stack,
    transport: str,
    *,
    weights: dict[str, float] | None = None,
    knobs: dict[str, Any] | None = None,
    raw_edit: Any = None,
) -> cm.Setup:
    """The contract with one transport, the source weights given (else all on PostgreSQL), no
    request opted into the response cache, each named distribution knob a constant, and
    ``raw_edit`` applied to the rest."""
    c = copy.deepcopy(stack.raw)
    k = c["knobs"]
    k["source_weights"] = weights or {s: 1.0 if s == "bench-postgresql" else 0.0 for s in SOURCES}
    c["transports"] = {transport: {}}
    # the contract opts every request into the response cache; a test that measures it opts in
    k["cache"] = {"probability": 0.0}
    for name, value in (knobs or {}).items():
        k[name] = {"probability": 1, "distribution": {"kind": "constant", "value": value}}
    if raw_edit is not None:
        raw_edit(c)
    return sc.setup_from_dict(
        c,
        environ=os.environ,
        known_transports=list(TRANSPORTS),
        deployment=stack.resolved,
        verify_replication=False,
    )


def specs(setup: cm.Setup, transport: str, stream: str, n: int = PER_CELL) -> Iterator[Any]:
    """``n`` (spec, rendered query) the bench would send: its own generator and renderer."""
    gen = request_mix.RequestGenerator(
        setup, transport, stream, cacheable=ol.TRANSPORTS[transport][1] is not None
    )
    renderer = request_render.Renderer(setup)
    for _ in range(n):
        spec = gen.next()
        yield spec, renderer.render(spec)


def send(
    stack: Stack, setup: cm.Setup, transport: str, query: Any, role: str, cell: str
) -> tuple[list[str], list[dict[str, Any]], bool | None]:
    ep = ol.Endpoints(**{**stack.ep.__dict__, "setup": setup})
    client = ol.CLIENTS[transport](ep)
    t0 = time.perf_counter()
    try:
        answer = client.rows(query, role)
    except httpx.HTTPStatusError as exc:
        raise AssertionError(
            f"{transport}: {exc.response.status_code} {exc.response.text[:600]}"
        ) from exc
    finally:
        client.close()
    stack.latency.append(
        {"cell": cell, "transport": transport, "ms": round((time.perf_counter() - t0) * 1e3, 2)}
    )
    return answer


def table_of(setup: cm.Setup, spec: request_mix.RequestSpec) -> cm.Table:
    return next(t for t in setup.sources[spec.source].tables if t.name == spec.table)


def spellable(query: Any, transport: str) -> bool:
    return getattr(query, cm.TRANSPORT_LANGUAGE[transport]) is not None


def run_cell(
    stack: Stack,
    transport: str,
    cell: str,
    setup: cm.Setup,
    *,
    role: str | None = None,
    masked: Mapping[str, list[str]] | None = None,
    sent_as: set[str] | None = None,
    read: set[str] | None = None,
) -> int:
    """Send ``cell``'s requests and check each; returns how many answered (0: none spellable).
    ``sent_as`` / ``read``, when given, collect the roles the requests were sent as and the names
    of the tables they read (the audit rows of these requests are theirs: ``audit_since``).

    A join that starts at a row-level table and does not filter it reads that table whole, so it is
    held to REQ-1915's refusal, by name, and is not counted: what is returned is the answers."""
    sent = 0
    for spec, query in specs(setup, transport, f"features/{cell}/{transport}"):
        if not spellable(query, transport):
            continue
        # the spec's role is already what it is sent as (RequestGenerator: request_role)
        as_role = role or spec.role
        if sent_as is not None:
            sent_as.add(as_role)
        if read is not None:
            read.add(spec.table)
            read.update(step.child_table for step in spec.joins)
        if spec.joins and not spec.filters and spec.source in ROW_LEVEL_SOURCES:
            with pytest.raises(Exception, match=f"'{spec.table}'.* is not read whole"):
                send(stack, setup, transport, query, as_role, cell)
            continue
        columns, rows, _hit = send(stack, setup, transport, query, as_role, cell)
        if spec.joins:
            check_join(transport, setup, spec, rows, stack.oracle)
        else:
            table = table_of(setup, spec)
            # the masks are the table's own (AdminGovernance reports them by table name)
            own = set((masked or {}).get(table.name, ()))
            check_single(transport, table, spec, columns, rows, stack.oracle, own)
        sent += 1
    return sent


# --------------------------------------------------------------------------------------------
# the audit log's rows of a test's requests
# --------------------------------------------------------------------------------------------


def _audit_engine(stack: Stack) -> Any:
    from provisa.core.database import create_engine_from_url

    return create_engine_from_url(stack.server.plane.url)


def audit_baseline(stack: Stack) -> int:
    import sqlalchemy as sa

    engine = _audit_engine(stack)
    try:
        with engine.connect() as conn:
            return int(
                conn.execute(
                    sa.text(
                        f"SELECT COALESCE(MAX(id), 0) FROM org_{stack.server.org_id}.query_audit_log"
                    )
                ).scalar_one()
            )
    finally:
        engine.dispose()


# The surface each transport's statements are recorded under (query_audit_log.source).
SURFACE = {
    **{t: "http" for t in ("data_sql", "graphql", "rest", "jsonapi", "cypher_http", "sparql")},
    "pgwire": "pgwire",
    "flight_sql": "flight",
    "bolt": "bolt",
    "grpc": "grpc",
    "mcp": "mcp",
}


def audit_since(
    stack: Stack,
    baseline: int,
    at_least: int,
    transport: str,
    *,
    roles: Iterable[str],
    table_ids: Iterable[str],
) -> list[dict[str, Any]]:
    """The audit rows of the requests a test sent over ``transport`` after ``baseline``: written
    on its surface, as one of ``roles`` (the X-Provisa-Role values sent: a row of a meta-role
    belongs when one of its members, or a role it acted as, is one of them), over one of
    ``table_ids`` (the tables the requests read). Waits for the writer (it inserts in batches)
    until there are ``at_least``. Every other row is another actor's -- a harness lookup, a
    scheduled view build, an admin change -- and must not stand in for, or be judged as, the
    requests a test sent."""
    import sqlalchemy as sa

    from provisa.security.meta_role import members_of

    sent_roles = {part for r in roles for part in r.split(",")}
    read = {str(t) for t in table_ids}

    def theirs(row: dict[str, Any]) -> bool:
        acting = {row["role_id"], *members_of(row["role_id"])}
        acting.update(enforced_of(row).get("acting_roles", []))
        return bool(acting & sent_roles) and bool({str(t) for t in row["table_ids"]} & read)

    engine = _audit_engine(stack)
    query = sa.text(
        f"SELECT id, user_id, role_id, route, source, status_code, table_ids, enforced "
        f"FROM org_{stack.server.org_id}.query_audit_log WHERE id > :b AND source = :s ORDER BY id"
    )
    deadline = time.monotonic() + 60
    try:
        while True:
            with engine.connect() as conn:
                rows = [
                    dict(r._mapping)
                    for r in conn.execute(query, {"b": baseline, "s": SURFACE[transport]})
                ]
            mine = [r for r in rows if theirs(r)]
            if len(mine) >= at_least or time.monotonic() > deadline:
                return mine
            time.sleep(0.5)
    finally:
        engine.dispose()


def described(stack: Stack, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` as a failure names them: whose each is (user, role, surface), what it read, what
    was enforced, and its statement (read back through the audit log's own read path: the text is
    stored encrypted), trimmed to 300 characters."""
    cred = stack.ep.credential
    headers = {"X-Provisa-Role": stack.ep.role, **(cred.auth_header() if cred else {})}
    out = []
    with httpx.Client(base_url=stack.server.base_url, timeout=60) as client:
        for r in rows:
            resp = client.get(f"/admin/audit/queries/{r['id']}/text", headers=headers)
            statement = (
                resp.json()["query_text"][:300]
                if resp.status_code == 200
                else f"<unreadable: {resp.status_code} {resp.text[:200]}>"
            )
            out.append(
                {
                    "id": r["id"],
                    "user_id": r["user_id"],
                    "role_id": r["role_id"],
                    "surface": r["source"],
                    "status_code": r["status_code"],
                    "route": r["route"],
                    "table_ids": r["table_ids"],
                    "enforced": enforced_of(r),
                    "statement": statement,
                }
            )
    return out


def registered_ids(stack: Stack, setup: cm.Setup) -> dict[str, str]:
    """Each contract table's registered id, as the audit's ``enforced`` keys it (text)."""
    return {
        t.name: str(stack.resolved.tables[sc.table_identity(setup, sid, t).key].table_id)
        for sid, src in setup.sources.items()
        for t in src.tables
    }


def enforced_of(row: dict[str, Any]) -> dict[str, Any]:
    e = row["enforced"]
    return json.loads(e) if isinstance(e, str) else (e or {})
