# Copyright (c) 2026 Kenneth Stott
# Canary: 5b7c1f0a-3d64-4f7e-9a53-1e0d6c2b84f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What ends a walk that explodes, engine by limit, over HTTP and Bolt (REQ-603, REQ-1905).

A measurement, on a branch of its own and never landed. Thirty people who all know each other: the
paths of up to twelve hops between them are beyond counting. Each launch has one small limit set;
every launch also has a request timeout and a cap on what it may write, so no walk runs unbounded.
What was seen is written as JSON beside the server logs; the assertions are of the premises alone:
the walk ran where the case says it did, and something ended it.
"""

# Requirements: REQ-603, REQ-1905

from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import psutil
import pytest
import sqlalchemy as sa

from tests import source_login
from tests.embedded_pg import start_local_postgres
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "walk_reader"
_PEOPLE = 30
_MIB = 1024 * 1024
#: The most a launch may write to its own directory before it is killed.
_MOST_WRITTEN = 4096 * _MIB

_EVERY_PATH = "MATCH (a:People)-[:KNOWS*1..12]->(b:People) RETURN count(*) AS n"
_TWO_HOPS = "MATCH (a:People)-[:KNOWS*1..2]->(b:People) RETURN count(*) AS n"
_DISTINCT = "MATCH (a:People {id: 1})-[:KNOWS*1..12]->(b:People) RETURN DISTINCT b.id AS id"
_SMALL = "MATCH (a:People {id: 1}) RETURN a.name AS name"

#: Each case: where the walk runs, the request timeout, and the limit that is small.
_CASES: dict[str, dict[str, Any]] = {
    "duckdb-time": {"runs": "duckdb", "timeout": 5, "memory": 2048 * _MIB},
    "duckdb-memory": {"runs": "duckdb", "timeout": 30, "memory": 128 * _MIB},
    "pg-engine-time": {"runs": "pg", "timeout": 5, "disk": "3GB"},
    "pg-engine-disk": {"runs": "pg", "timeout": 30, "disk": "20MB"},
    "pg-source-time": {"runs": "source", "timeout": 5, "disk": "3GB"},
    "pg-source-disk": {"runs": "source", "timeout": 30, "disk": "20MB"},
}

#: The same model beside this many more tables, each related to the next: what an open pattern costs.
for _n in (5, 50):
    _CASES[f"open-{_n}"] = {"runs": "source", "timeout": 20, "disk": "500MB", "tables": _n}
#: A graph whose nodes have five links each, and one of as many links held mostly by hubs.
for _where in ("source", "pg"):
    _CASES[f"explain-{_where}"] = {
        "runs": _where,
        "timeout": 20,
        "disk": "500MB",
        "graphs": ("even", "hub"),
    }
_EXPLODING = [name for name in _CASES if name.endswith(("-time", "-memory", "-disk"))]

_FOLK, _LINKS = 2000, 10000
#: Half the links of the hub graph's every end are at 20 of its nodes.
_END = "CASE WHEN random() < 0.5 THEN 1 + floor(random() * 20) ELSE 1 + floor(random() * 2000) END"
_GRAPHS = (
    "SELECT setseed(0.42)",
    "CREATE TABLE public.folk (id integer PRIMARY KEY, name text)",
    f"INSERT INTO public.folk SELECT g, 'f' || g FROM generate_series(1, {_FOLK}) g",
    *(
        statement
        for graph, start, end in (
            ("even", f"1 + g % {_FOLK}", f"1 + (g * 7919 + g / {_FOLK}) % {_FOLK}"),
            ("hub", _END, _END),
        )
        for statement in (
            f"CREATE TABLE public.{graph}_links "
            "(id integer PRIMARY KEY, from_id integer, to_id integer)",
            f"INSERT INTO public.{graph}_links SELECT g, {start}, {end} "
            f"FROM generate_series(1, {_LINKS}) g",
            f"CREATE INDEX ON public.{graph}_links (from_id)",
            f"CREATE INDEX ON public.{graph}_links (to_id)",
        )
    ),
    "ANALYZE",
)


def _table(name: str, source: str, *columns: tuple[str, str]) -> dict:
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"name": c, "data_type": t, "visible_to": [_ROLE], "is_primary_key": c == "id"}
            for c, t in columns
        ],
    }


class _Launch:
    def __init__(self, name: str) -> None:
        self.name, self.case = name, _CASES[name]
        self.seen: dict[str, Any] = {"case": name, **self.case}
        self.store: Any = None
        self.killed: str | None = None
        self._watching = threading.Event()
        runs = self.case["runs"]
        env = {"PROVISA_REDIRECT_ENABLED": "false"}
        if name.endswith("-time"):
            # An unbounded walk's own limit; the walks above say how far they go.
            env["PROVISA_GRAPH_DEPTH_LIMIT"] = "2"
        if "memory" in self.case:
            env["PROVISA_ENGINE_DUCKDB_MEMORY_LIMIT"] = str(self.case["memory"])
        if runs == "pg":
            self.store = start_local_postgres(
                fdws=True, settings={"temp_file_limit": self.case["disk"]}
            )
            env |= {
                "PROVISA_ENGINE_URL": self.store.dsn(),
                "PROVISA_MATERIALIZE_URL": self.store.dsn(),
            }
        self.boot = WorkerBoot(
            1,
            pg_host=_PG_HOST,
            pg_port=_PG_PORT,
            engine="pg" if runs == "pg" else "duckdb",
            env=env,
        )
        (source,) = _config(_PG_HOST, _PG_PORT, self.boot.database)["sources"]
        # Over two sources the walk is the engine's; over one it is that source's.
        edges = "sales-pg" if runs == "source" else "edges-pg"
        more = range(self.case.get("tables", 0))
        self.boot._extra_config = {
            "sources": [source, *([{**source, "id": edges}] if edges != "sales-pg" else [])],
            "tables": [
                _table("people", "sales-pg", ("id", "integer"), ("name", "varchar")),
                _table(
                    "knows", edges, ("id", "integer"), ("from_id", "integer"), ("to_id", "integer")
                ),
                *(
                    _table(f"more{i}", "sales-pg", ("id", "integer"), ("next_id", "integer"))
                    for i in more
                ),
                *(
                    [_table("folk", "sales-pg", ("id", "integer"), ("name", "varchar"))]
                    if "graphs" in self.case
                    else []
                ),
                *(
                    _table(
                        f"{graph}_links",
                        edges,
                        ("id", "integer"),
                        ("from_id", "integer"),
                        ("to_id", "integer"),
                    )
                    for graph in self.case.get("graphs", ())
                ),
            ],
            "relationships": [
                {
                    "id": "knows",
                    "source_table_id": "people",
                    "target_table_id": "people",
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "one-to-many",
                    "alias": "KNOWS",
                    "via_table": "knows",
                    "via_source_column": "from_id",
                    "via_target_column": "to_id",
                    "via_label_source": "fixed",
                },
                *(
                    {
                        "id": graph,
                        "source_table_id": "folk",
                        "target_table_id": "folk",
                        "source_column": "id",
                        "target_column": "id",
                        "cardinality": "one-to-many",
                        "alias": graph.upper(),
                        "via_table": f"{graph}_links",
                        "via_source_column": "from_id",
                        "via_target_column": "to_id",
                        "via_label_source": "fixed",
                    }
                    for graph in self.case.get("graphs", ())
                ),
                *(
                    {
                        "id": f"next{i}",
                        "source_table_id": f"more{i}",
                        "target_table_id": f"more{i + 1}",
                        "source_column": "next_id",
                        "target_column": "id",
                        "cardinality": "many-to-one",
                        "alias": f"NEXT{i}",
                    }
                    for i in more[:-1]
                ),
            ],
            "roles": [
                {
                    "description": "Test role.",
                    "id": _ROLE,
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                }
            ],
        }

    def start(self) -> None:
        self.boot.create_database()
        own = sa.create_engine(self.boot.url, isolation_level="AUTOCOMMIT")
        with own.connect() as conn:
            for statement in (
                "CREATE TABLE public.people (id integer PRIMARY KEY, name text)",
                f"INSERT INTO public.people SELECT g, 'p' || g FROM generate_series(1, {_PEOPLE}) g",
                "CREATE TABLE public.knows (id integer PRIMARY KEY, from_id integer, to_id integer)",
                "INSERT INTO public.knows SELECT row_number() OVER (), a.id, b.id "
                "FROM public.people a JOIN public.people b ON a.id <> b.id",
                "ANALYZE",
            ):
                conn.execute(sa.text(statement))
            if "graphs" in self.case:
                for statement in _GRAPHS:
                    conn.execute(sa.text(statement))
            for i in range(self.case.get("tables", 0)):
                conn.execute(
                    sa.text(
                        f"CREATE TABLE public.more{i} (id integer PRIMARY KEY, next_id integer)"
                    )
                )
                conn.execute(
                    sa.text(
                        f"INSERT INTO public.more{i} SELECT g, g FROM generate_series(1, 100) g"
                    )
                )
            if self.case["runs"] == "source":
                conn.execute(
                    sa.text(
                        f'ALTER ROLE {source_login.USER} IN DATABASE "{self.boot.database}" '
                        f"SET temp_file_limit = '{self.case['disk']}'"
                    )
                )
        own.dispose()
        threading.Thread(target=self._watch, daemon=True).start()
        self.boot.start()
        self.boot.wait_all_ready(timeout=300)
        said = self.http().call(
            "PUT",
            "/admin/settings",
            {"limits": {"request_timeout": self.case["timeout"]}},
            role="org_admin",
        )
        assert said[0] == 200, said

    def _written(self) -> int:
        total = 0
        for root, _, files in os.walk(self.boot.data_dir):
            for name in files:
                try:
                    total += os.stat(os.path.join(root, name)).st_blocks * 512
                except FileNotFoundError:
                    continue  # a temporary file that went between the listing and now
        return total

    def _watch(self) -> None:
        """The guard: a launch that writes past the cap is killed."""
        while not self._watching.wait(0.5):
            written = self._written()
            self.seen["most_written_mib"] = max(
                self.seen.get("most_written_mib", 0), written // _MIB
            )
            if written > _MOST_WRITTEN:
                self.killed = f"killed at {written // _MIB} MiB written"
                self.boot.stop()
                return

    def stop(self) -> None:
        self._watching.set()
        try:
            self.seen["log_final_sql"] = [
                line[-6000:]
                for line in self.boot.log_text().splitlines()
                if "Cypher final SQL" in line
            ][:2]
            self.seen["killed"] = self.killed
            text = json.dumps(self.seen, indent=1, default=str)
            print(f"\nSEEN {self.name}\n{text}")
            kept = os.environ.get("PROVISA_TEST_SERVER_LOG_DIR")
            if kept:
                Path(kept).mkdir(parents=True, exist_ok=True)
                (Path(kept) / f"limits-{self.name}.json").write_text(text)
        finally:
            self.boot.cleanup()
            if self.store is not None:
                self.store.stop()

    def http(self) -> _Http:
        return _Http(self.boot.ports["http"])

    def running(self) -> dict[str, list[str]]:
        """The walks each PostgreSQL is running now: the engine's and the source's."""
        asked = sa.text(
            "SELECT left(query, 60) FROM pg_stat_activity WHERE state = 'active' "
            "AND pid <> pg_backend_pid() AND backend_type = 'client backend' "
            "AND query ILIKE '%_traverse_%'"
        )
        urls = {"source": self.boot.url}
        if self.store is not None:
            urls["pg"] = self.store.url()
        found = {}
        for where, url in urls.items():
            engine = sa.create_engine(url, poolclass=sa.NullPool)
            with engine.connect() as conn:
                found[where] = [row[0] for row in conn.execute(asked)]
            engine.dispose()
        return found

    def worker(self) -> psutil.Process:
        (pid,) = self.boot.worker_pids()
        return psutil.Process(pid)


class _Http:
    """One kept-open HTTP connection."""

    def __init__(self, port: int) -> None:
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)

    def call(
        self, method: str, path: str, body: dict | None = None, role: str = _ROLE
    ) -> tuple[int, str]:
        headers = {"Content-Type": "application/json", "x-provisa-role": role}
        self.conn.request(method, path, None if body is None else json.dumps(body), headers)
        answer = self.conn.getresponse()
        return answer.status, answer.read().decode()

    def ask(self, statement: str) -> dict:
        status, body = self.call("POST", "/data/cypher", {"query": statement})
        return {"ok": status == 200, "status": status, "said": body[:3000]}

    def port(self) -> int | None:
        return self.conn.sock.getsockname()[1] if self.conn.sock else None

    def close(self) -> None:
        self.conn.close()


class _Bolt:
    """One Bolt connection, kept by a driver that may hold no other."""

    def __init__(self, port: int) -> None:
        from neo4j import GraphDatabase

        self.driver = GraphDatabase.driver(
            f"bolt://127.0.0.1:{port}", auth=(_ROLE, ""), max_connection_pool_size=1
        )

    def ask(self, statement: str) -> dict:
        from neo4j.exceptions import DriverError, Neo4jError

        with self.driver.session() as session:
            try:
                rows = [dict(record) for record in session.run(statement)]  # pyright: ignore[reportArgumentType]
            except Neo4jError as refused:
                return {"ok": False, "code": refused.code, "said": refused.message}
            except DriverError as lost:
                return {"ok": False, "code": type(lost).__name__, "said": str(lost)}
        return {"ok": True, "said": json.dumps(rows[:40], default=str)}

    def port(self) -> int | None:
        held = [c for conns in self.driver._pool.connections.values() for c in conns]
        return held[0].local_port if held else None

    def close(self) -> None:
        self.driver.close()


def _client(launch: _Launch, transport: str) -> _Http | _Bolt:
    return launch.http() if transport == "http" else _Bolt(launch.boot.ports["bolt"])


@pytest.fixture(scope="module")
def launch(request):
    made = _Launch(request.param)
    try:
        made.start()
        yield made
    finally:
        made.stop()


def _others(launch: _Launch, ended: threading.Event, seconds: list[Any]) -> None:
    """Another client's small read, over and over while the walk runs."""
    other = launch.http()
    while not ended.is_set():
        started = time.monotonic()
        try:
            answer = other.ask(_SMALL)
            seconds.append([round(time.monotonic() - started, 3), answer["ok"]])
            if not answer["ok"]:
                seconds.append(answer["said"][:300])
        except OSError as lost:
            seconds.append([round(time.monotonic() - started, 3), repr(lost)])
            other.close()
        ended.wait(0.3)


def _explode(launch: _Launch, transport: str, statement: str) -> dict[str, Any]:
    client = _client(launch, transport)
    first = client.ask(_SMALL)
    assert first["ok"], first
    port = client.port()
    ended, beside, where = threading.Event(), [], {"source": 0, "pg": 0, "polls": 0}

    def watch() -> None:
        while not ended.is_set():
            for name, found in launch.running().items():
                where[name] += bool(found)
            where["polls"] += 1
            ended.wait(0.25)

    threads = [
        threading.Thread(target=_others, args=(launch, ended, beside)),
        threading.Thread(target=watch),
    ]
    worker = launch.worker()
    memory = worker.memory_info().rss
    for thread in threads:
        thread.start()
    started = time.monotonic()
    try:
        answer = client.ask(statement)
    finally:
        took = time.monotonic() - started
        ended.set()
    for thread in threads:
        thread.join()
    seen: dict[str, Any] = {"answer": answer, "seconds": round(took, 2), "where": where}
    # Whether the work ended with the answer: in PostgreSQL, and in the worker (DuckDB's).
    gone = None
    for _ in range(100):
        if not any(launch.running().values()):
            gone = round(time.monotonic() - started - took, 2)
            break
        time.sleep(0.1)
    seen["gone_from_postgres_after"] = gone
    seen["worker_cpu_percent_after"] = [worker.cpu_percent(interval=1.0) for _ in range(3)]
    seen["worker_rss_mib"] = [memory // _MIB, worker.memory_info().rss // _MIB]
    seen["written_after_mib"] = launch._written() // _MIB
    again = time.monotonic()
    seen["next_on_connection"] = client.ask(_SMALL)
    seen["next_seconds"] = round(time.monotonic() - again, 2)
    seen["same_connection"] = port is not None and client.port() == port
    seen["others"] = {
        "asked": len(beside),
        "slowest": max((b[0] for b in beside if isinstance(b, list)), default=None),
        "refused": [b for b in beside if not isinstance(b, list) or b[1] is not True][:4],
    }
    client.close()
    return seen


@pytest.mark.parametrize("launch", _EXPLODING, indirect=True)
@pytest.mark.parametrize("transport", ["http", "bolt"])
def test_a_walk_that_explodes_is_ended(launch: _Launch, transport: str) -> None:
    seen = launch.seen.setdefault(transport, {})
    client = _client(launch, transport)
    started = time.monotonic()
    seen["two_hops"] = client.ask(_TWO_HOPS)
    seen["two_hops_seconds"] = round(time.monotonic() - started, 2)
    started = time.monotonic()
    seen["distinct_ends"] = client.ask(_DISTINCT)
    seen["distinct_ends_seconds"] = round(time.monotonic() - started, 2)
    client.close()
    seen["every_path"] = _explode(launch, transport, _EVERY_PATH)

    assert seen["two_hops"]["ok"], seen["two_hops"]
    # 870 of one hop; of two, every pair of relationships that meet and are not the same one.
    assert re.search(r"\b26100\b", seen["two_hops"]["said"]), seen["two_hops"]
    ran = seen["every_path"]["where"]
    runs = launch.case["runs"]
    assert not seen["every_path"]["answer"]["ok"], seen["every_path"]["answer"]
    if runs == "duckdb":
        assert ran["source"] == 0 and ran["pg"] == 0, ran
    elif seen["every_path"]["seconds"] > 2:
        assert ran["source" if runs == "source" else "pg"] > 0, ran


_ASKED = {
    "nothing_narrows": "MATCH (a)-[*1..3]->(b) RETURN count(*) AS n",
    "a_property_alone": "MATCH (a {name: 'p1'})-[*1..2]->(b) RETURN count(*) AS n",
    "a_binding": "MATCH (a:People {id: 1}) WITH a MATCH (a)-[*1..2]->(b) RETURN count(*) AS n",
    "a_type_alone": "MATCH (a)-[:KNOWS*1..2]->(b) RETURN count(*) AS n",
}


@pytest.mark.parametrize("launch", _EXPLODING, indirect=True)
def test_what_the_guards_say(launch: _Launch) -> None:
    """What the depth limit and the refusal of a walk that nothing narrows answer."""
    client = launch.http()
    guards = launch.seen.setdefault("guards", {})
    for name, statement in _ASKED.items():
        started = time.monotonic()
        guards[name] = {**client.ask(statement), "q": statement}
        guards[name]["seconds"] = round(time.monotonic() - started, 2)
    if launch.case["timeout"] != 5:
        return
    statement = "MATCH (a:People {id: 1})-[:KNOWS*]->(b:People) RETURN count(*) AS n"
    guards["past_the_depth"] = {**client.ask(statement), "q": statement}


#: Patterns nothing narrows, and what graph tools send of their own.
_OPEN = {
    "any_hop": "MATCH ()-[]-() RETURN count(*) AS n",
    "any_hop_rows": "MATCH (a)-[r]-(b) RETURN a, r, b",
    "count_relationships": "MATCH ()-[r]->() RETURN count(r) AS n",
    "count_nodes": "MATCH (n) RETURN count(n) AS n",
    "nodes_25": "MATCH (n) RETURN n LIMIT 25",
    "hops_25": "MATCH (a)-[r]-(b) RETURN a, r, b LIMIT 25",
    "paths_25": "MATCH p=()-->() RETURN p LIMIT 25",
    "any_walk": "MATCH ()-[*1..3]-() RETURN count(*) AS n",
    "two_hops_25": "MATCH (a)-[]-(b)-[]-(c) RETURN a, b, c LIMIT 25",
    "two_hops_count": "MATCH ()-[]-()-[]-() RETURN count(*) AS n",
    "labels": "CALL db.labels()",
    "relationship_types": "CALL db.relationshipTypes()",
    "schema": "CALL db.schema.visualization()",
}


@pytest.mark.parametrize("launch", ["open-5", "open-50"], indirect=True)
@pytest.mark.parametrize("transport", ["http", "bolt"])
def test_what_an_open_pattern_answers(launch: _Launch, transport: str) -> None:
    client = _client(launch, transport)
    assert client.ask(_SMALL)["ok"]
    seen = launch.seen.setdefault(transport, {})
    for name, statement in _OPEN.items():
        logged = len(launch.boot.log_text())
        started = time.monotonic()
        answer = client.ask(statement)
        seen[name] = {"q": statement, "first": round(time.monotonic() - started, 2)}
        started = time.monotonic()
        client.ask(statement)
        seen[name]["again"] = round(time.monotonic() - started, 2)
        new = launch.boot.log_text()[logged:]
        seen[name]["sql_chars"] = max(
            (len(line) for line in new.splitlines() if "final SQL" in line), default=None
        )
        seen[name] |= {**answer, "said": answer["said"][:500]}
    client.close()


_WALKS = {
    "even_1": "MATCH (a:Folk)-[:EVEN]->(b:Folk) RETURN count(*) AS n",
    "hub_1": "MATCH (a:Folk)-[:HUB]->(b:Folk) RETURN count(*) AS n",
    "even_then_hub": "MATCH (a:Folk)-[:EVEN]->(b:Folk)-[:HUB]->(c:Folk) RETURN count(*) AS n",
    "even_walk": "MATCH (a:Folk)-[:EVEN*1..3]->(b:Folk) RETURN count(*) AS n",
    "hub_walk": "MATCH (a:Folk)-[:HUB*1..3]->(b:Folk) RETURN count(*) AS n",
    "even_walk_6": "MATCH (a:Folk)-[:EVEN*1..6]->(b:Folk) RETURN count(*) AS n",
    "hub_walk_6": "MATCH (a:Folk)-[:HUB*1..6]->(b:Folk) RETURN count(*) AS n",
    "both_walk": "MATCH (a:Folk)-[:EVEN|HUB*1..3]->(b:Folk) RETURN count(*) AS n",
    "every_path": _EVERY_PATH,
}


def _steps(plan: dict, depth: int = 0) -> list[list[Any]]:
    """A PostgreSQL plan's steps, outermost first: what each is, what it reads, its rows."""
    about = {
        k: plan[k]
        for k in ("Subplan Name", "CTE Name", "Alias", "Relation Name", "Hash Cond", "Join Filter")
        if k in plan
    }
    found = [[depth, plan["Node Type"], about, plan["Plan Rows"]]]
    for below in plan.get("Plans", ()):
        found += _steps(below, depth + 1)
    return found


def _walks_by_hop(launch: _Launch, graph: str, hops: int) -> list[int]:
    """How many walks of each length the graph has, a relationship taken again counted too."""
    import numpy as np

    engine = sa.create_engine(launch.boot.url)
    with engine.connect() as conn:
        links = conn.execute(sa.text(f"SELECT from_id, to_id FROM public.{graph}_links")).all()
    engine.dispose()
    ends = np.array([tuple(link) for link in links])
    reached, counts = np.ones(_FOLK + 1), []
    for _ in range(hops):
        onward = np.zeros(_FOLK + 1)
        np.add.at(onward, ends[:, 1], reached[ends[:, 0]])
        reached = onward
        counts.append(int(reached.sum()))
    return counts


def _in_duckdb(launch: _Launch, sql: str, *, run: bool) -> dict[str, Any]:
    """The statement over DuckDB's own tables: its estimate, and what each cap says."""
    import duckdb
    import pyarrow as pa
    import sqlglot
    import sqlglot.expressions as exp

    tree = sqlglot.parse_one(sql, read="postgres")
    for table in tree.find_all(exp.Table):
        if table.args.get("db"):
            table.set("db", None)
            table.set("catalog", None)
    written = tree.sql("duckdb")
    spill = Path(launch.boot.data_dir) / "own-spill"
    seen: dict[str, Any] = {"sql": written[:6000]}
    source = sa.create_engine(launch.boot.url)
    for cap, config in {
        "disk": {"memory_limit": "64MiB", "max_temp_directory_size": "50MiB"},
        "memory": {"memory_limit": "64MiB", "max_temp_directory_size": "0MiB"},
    }.items():
        con = duckdb.connect(config={**config, "temp_directory": str(spill)})
        try:
            for name in ("people", "knows", "folk", "even_links", "hub_links"):
                with source.connect() as conn:
                    rows = conn.execute(sa.text(f"SELECT * FROM public.{name} ORDER BY id"))
                    held = pa.Table.from_pylist([dict(row) for row in rows.mappings()])
                con.register("held", held)
                con.execute(f"CREATE TABLE {name} AS SELECT * FROM held")
                con.unregister("held")
            con.execute("ANALYZE")
            started = time.monotonic()
            plan = con.execute(f"EXPLAIN (FORMAT JSON) {written}").fetchall()
            seen["explain_seconds"] = round(time.monotonic() - started, 4)
            seen["plan"] = plan[0][1][:60000]
            if not run:
                break
            timer = threading.Timer(15, con.interrupt)
            timer.start()
            started = time.monotonic()
            try:
                seen[cap] = {"rows": con.execute(written).fetchall()}
            except duckdb.Error as ended:
                seen[cap] = {"class": type(ended).__name__, "said": str(ended)}
            finally:
                timer.cancel()
            seen[cap]["seconds"] = round(time.monotonic() - started, 2)
        except duckdb.Error as refused:
            seen[cap] = {"class": type(refused).__name__, "said": str(refused), "before": True}
        finally:
            con.close()
    source.dispose()
    return seen


@pytest.mark.parametrize("launch", ["explain-source", "explain-pg"], indirect=True)
def test_what_an_estimate_tells(launch: _Launch) -> None:
    """Each walk's statement as it was sent, its estimate step by step, how long the estimate
    takes, what the walk really holds, and every field of the error a cap ends it with."""
    import psycopg

    client = launch.http()
    seen = launch.seen.setdefault("explain", {})
    seen["walks_by_hop"] = {g: _walks_by_hop(launch, g, 6) for g in ("even", "hub")}
    dsn = launch.store.dsn() if launch.store else launch.boot.url.replace("+psycopg", "")
    for name, statement in _WALKS.items():
        logged = len(launch.boot.log_text())
        started = time.monotonic()
        answer = client.ask(statement)
        entry: dict[str, Any] = {"q": statement, "answer": answer}
        seen[name] = entry
        entry["seconds"] = round(time.monotonic() - started, 2)
        found = re.search(r"Cypher final SQL: (.*)", launch.boot.log_text()[logged:])
        if found is None:
            continue
        sql = found[1]
        entry["sql"] = sql[:8000]
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("SET statement_timeout = '15s'")
            conn.execute("SET temp_file_limit = '50MB'")
            try:
                times = []
                for _ in range(3):
                    started = time.monotonic()
                    row = conn.execute(f"EXPLAIN (FORMAT JSON) {sql}").fetchone()
                    times.append(round(time.monotonic() - started, 4))
                assert row is not None
                entry["explain_seconds"] = times
                entry["steps"] = _steps(row[0][0]["Plan"])
                started = time.monotonic()
                row = conn.execute(f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {sql}").fetchone()
                assert row is not None
                entry["real"] = [
                    [
                        step["Node Type"],
                        step.get("CTE Name"),
                        step["Plan Rows"],
                        step["Actual Rows"],
                    ]
                    for step in _flat(row[0][0]["Plan"])
                ]
            except psycopg.Error as ended:
                entry["ended"] = {
                    field: getattr(ended.diag, field)
                    for field in dir(ended.diag)
                    if not field.startswith("_") and getattr(ended.diag, field)
                }
                entry["ended"]["seconds"] = round(time.monotonic() - started, 2)
        if launch.store is None:
            entry["duckdb"] = _in_duckdb(launch, sql, run=name in ("every_path", "hub_walk_6"))
    client.close()


def _flat(plan: dict) -> list[dict]:
    return [plan, *(step for below in plan.get("Plans", ()) for step in _flat(below))]
