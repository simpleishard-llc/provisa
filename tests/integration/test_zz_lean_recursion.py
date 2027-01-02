# Copyright (c) 2026 Kenneth Stott
# Canary: fff7dc15-7400-4169-8ec7-73d876343661
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The forms of a walk's SQL, measured side by side on PostgreSQL and DuckDB (REQ-603).

Walks asked for their distinct ends: (a) the recursion Provisa writes with a trail, (b) a lean
recursion over the junctions alone, (c) one relation a hop, (d) the joined chain. (a), (c) and (d)
are the translator's own SQL; (b) is written here. Then: how each grows with the relationships of
the model, every path told by text or by a list, queries written hop by hop, and which limit ends a
query that explodes. Each answer is checked against a walk of the same edges in Python or against
the other forms. Every statement runs under a cap on time, and on temporary disk.

Each figure is a line ``ZZ|{json}`` of the log and of ``lean-recursion.jsonl`` beside the junit file."""

# Requirements: REQ-603

from __future__ import annotations

import json
import os
import platform
import random
import re
import resource
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb
import psycopg
import pytest

from provisa.compiler.row_pairs import compared_directly
from provisa.cypher.parser import parse_cypher
from provisa.gql import path_functions, written_walk
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import (
    ColumnFacts,
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)
from provisa.gql.translator import cypher_to_sql

# measure: runs only when named. local_platform: it starts its own PostgreSQL, no shared stack.
pytestmark = [pytest.mark.integration, pytest.mark.measure, pytest.mark.local_platform]

CAP_S = 20
HOP_CAP_S = 10
RUNS = 3
NODES, EDGES, MANY = 10_000, 30_000, 50
IMAGES = {
    "pg16": "pgvector/pgvector:pg16-trixie",
    "pg18": "pgvector/pgvector:pg18-trixie",
}
WIDE = 1_000_000  # the keys of node type i start at i * WIDE


# ── The graphs ────────────────────────────────────────────────────────────────────────────────


class Graph:
    """Node types n0.. and junctions e0.., each relationship from one type to another, the same
    edges in both engines. ``text``: the types whose key is text."""

    def __init__(
        self, name: str, types: int, rels: list[tuple[int, int]], hubs: bool, text: set[int]
    ):
        self.name, self.types, self.rels, self.text = name, types, rels, text
        rnd = random.Random(f"{name}-7")
        # ``alike``: relationships that are each a whole graph of their own (the hop queries').
        per_type = NODES // types
        self.ids = [[i * WIDE + n for n in range(1, per_type + 1)] for i in range(types)]
        each = EDGES if types == 1 else EDGES // len(rels)
        n_hubs = max(1, per_type // 500)
        self.edges: list[list[tuple[int, int]]] = []
        for a, b in rels:
            found: set[tuple[int, int]] = set()
            if a == b == 0:  # a loop of two that the first start is on, and a node that is its own
                found |= {(1, 2), (2, 1), (3, 3)}
            while len(found) < each:
                ends = []
                for t in (a, b):
                    hub = hubs and rnd.random() < 0.3
                    ends.append(self.ids[t][rnd.randrange(n_hubs if hub else per_type)])
                found.add((ends[0], ends[1]))
            self.edges.append(sorted(found))
        self.out: dict[int, list[int]] = defaultdict(list)
        for some in self.edges:
            for s, d in some:
                self.out[s].append(d)

    def key(self, t: int, n: int) -> Any:
        return f"k{n}" if t in self.text else n

    def ends(self, starts: list[int], hops: int | None, end: int | None) -> tuple[int, int]:
        """The count and checksum of the distinct (start, end) pairs of walks of 1 to ``hops``."""
        count = total = 0
        for s in starts:
            met: set[int] = set()
            front, hop = [s], 0
            while front and (hops is None or hop < hops):
                hop += 1
                new = {d for at in front for d in self.out.get(at, ())} - met
                met |= new
                front = list(new)
            for n in met:
                if end is None or n // WIDE == end:
                    count += 1
                    total += s * 1_000_003 + n
        return count, total


def _rels_of(types: int, count: int) -> list[tuple[int, int]]:
    return [(k % types, (k * 7 + k // types + 1) % types) for k in range(count)]


_RING = [(i, (i + 1) % 6) for i in range(6)] + [(i, (i + 3) % 6) for i in range(6)] + [(0, 0)]
SPECS: dict[str, tuple[int, list[tuple[int, int]], bool, set[int]]] = {
    "even1": (1, [(0, 0)] * 7, False, set()),
    "hub1": (1, [(0, 0)] * 7, True, set()),
    "even6": (6, _RING, False, {5}),
    "hub6": (6, _RING, True, {5}),
    "r50": (10, _rels_of(10, 50), False, set()),
    "r200": (20, _rels_of(20, 200), False, set()),
    "r500": (30, _rels_of(30, 500), False, set()),
}


@pytest.fixture(scope="session")
def graphs() -> dict[str, Graph]:
    made = {name: Graph(name, *spec) for name, spec in SPECS.items()}
    for name in ("even1", "hub1"):  # a walk of these takes e0 alone; e1..e6 are the hop queries'
        made[name].out.clear()
        for s, d in made[name].edges[0]:
            made[name].out[s].append(d)
    return made


def _ddl(g: Graph, t: int) -> str:
    return "text" if t in g.text else "bigint"


# ── The engines ───────────────────────────────────────────────────────────────────────────────


class Capped(Exception):
    """The statement was ended by its cap, whose message this carries."""


class Pg:
    def __init__(self, version: str, options: tuple[str, ...] = (), settings: tuple[str, ...] = ()):
        self.name, self.kind = version, "pg"
        self.box = f"lean-{uuid.uuid4().hex[:8]}"
        args = ["docker", "run", "-d", "--name", self.box, "--shm-size", "1g", *options]
        args += ["-e", "POSTGRES_PASSWORD=p", "-e", "POSTGRES_DB=g", "-p", "127.0.0.1::5432"]
        subprocess.run([*args, IMAGES[version], "postgres", *settings], check=True)
        port = subprocess.run(
            ["docker", "port", self.box, "5432/tcp"], check=True, capture_output=True, text=True
        ).stdout.split(":")[-1]
        self.dsn = f"postgresql://postgres:p@127.0.0.1:{port.strip()}/g"
        self.con = self.connected(180)

    def connected(self, within: float) -> psycopg.Connection:
        by = time.monotonic() + within
        while True:
            try:
                return psycopg.connect(self.dsn, autocommit=True)
            except psycopg.OperationalError:  # not up yet: the deadline decides
                if time.monotonic() > by:
                    raise
                time.sleep(1)

    def load(self, g: Graph) -> None:
        run: Any = self.con.execute
        run(f"CREATE SCHEMA {g.name}")
        for t, ids in enumerate(g.ids):
            run(f"CREATE TABLE {g.name}.n{t} (id {_ddl(g, t)} PRIMARY KEY, name text NOT NULL)")
            self._copy(f"{g.name}.n{t}", ((g.key(t, n), f"name {n}") for n in ids))
        for k, (a, b) in enumerate(g.rels):
            e = f"{g.name}.e{k}"
            run(
                f"CREATE TABLE {e} (id bigint NOT NULL, src {_ddl(g, a)}, dst {_ddl(g, b)},"
                " PRIMARY KEY (src, dst))"
            )
            self._copy(e, ((i, g.key(a, s), g.key(b, d)) for i, (s, d) in enumerate(g.edges[k])))
            run(f"CREATE INDEX ON {e} (dst)")
        run("VACUUM ANALYZE")

    def _copy(self, table: str, rows: Any) -> None:
        with self.con.cursor() as cur, cur.copy(f"COPY {table} FROM STDIN") as copy:  # type: ignore[arg-type]
            for row in rows:
                copy.write_row(row)

    def fetch(self, sql: str, cap: float) -> list[tuple]:
        run: Any = self.con.execute
        run(f"SET statement_timeout = {int(cap * 1000)}")
        try:
            return run(sql).fetchall()
        except (psycopg.errors.QueryCanceled, psycopg.errors.ConfigurationLimitExceeded) as e:
            raise Capped(str(e).splitlines()[0]) from e

    def planned_ms(self, sql: str, cap: float) -> float:
        ((plan,),) = self.fetch(f"EXPLAIN (SUMMARY, FORMAT JSON) {sql}", cap)
        return plan[0]["Planning Time"]

    def plan(self, sql: str, cap: float) -> dict[str, Any]:
        ((plan,),) = self.fetch(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", cap)
        nodes: list[dict] = []
        pending = [plan[0]["Plan"]]
        while pending:
            node = pending.pop()
            nodes.append(node)
            pending += node.get("Plans", [])
        scans: dict[str, int] = defaultdict(int)
        rows = []
        for n in nodes:
            if "Relation Name" in n:
                column = re.sub(r"^\w*?_(pkey|dst_idx)\w*$", r"\1", n.get("Index Name", ""))
                kind = n["Relation Name"][0]  # n: a node table, e: a junction
                scans[f"{n['Node Type']} {kind} {column}".strip()] += 1
            if n["Actual Loops"]:
                rows.append((n["Node Type"], n["Plan Rows"], n["Actual Rows"], n["Actual Loops"]))
        off = max(rows, key=lambda r: max((r[1] + 1) / (r[2] + 1), (r[2] + 1) / (r[1] + 1)))
        return {
            "plan_ms": round(plan[0]["Planning Time"], 1),
            "exec_ms": round(plan[0]["Execution Time"], 1),
            "jit_ms": round(plan[0].get("JIT", {}).get("Timing", {}).get("Total", 0), 1),
            "scans": dict(scans),
            "recursion": [r for r in rows if r[0] == "Recursive Union"],
            "ctes": [r for r in rows if r[0] == "CTE Scan"][:8],
            "furthest_off": off,
            "temp_mb": round(plan[0]["Plan"].get("Temp Written Blocks", 0) / 128, 1),
        }

    def close(self) -> None:
        self.con.close()
        subprocess.run(["docker", "rm", "-f", self.box], capture_output=True, check=True)


class Duck:
    name = kind = "duckdb"

    def __init__(self, temp: str) -> None:
        self.con = duckdb.connect()
        self.con.execute(f"SET temp_directory = '{temp}'")
        self.con.execute("SET memory_limit = '6GB'")
        self.con.execute("SET max_temp_directory_size = '4GB'")
        self.con.execute("ATTACH ':memory:' AS g")

    def load(self, g: Graph) -> None:
        import pyarrow as pa

        run = self.con.execute
        run(f"CREATE SCHEMA g.{g.name}")

        def put(table: str, **columns: list) -> None:
            self.con.register("_rows", pa.table(columns))
            run(f"INSERT INTO {table} SELECT * FROM _rows")
            self.con.unregister("_rows")

        for t, ids in enumerate(g.ids):
            table = f"g.{g.name}.n{t}"
            run(f"CREATE TABLE {table} (id {_ddl(g, t)} PRIMARY KEY, name text NOT NULL)")
            put(table, id=[g.key(t, n) for n in ids], name=[f"name {n}" for n in ids])
        for k, (a, b) in enumerate(g.rels):
            e = f"g.{g.name}.e{k}"
            run(
                f"CREATE TABLE {e} (id bigint NOT NULL, src {_ddl(g, a)}, dst {_ddl(g, b)},"
                " PRIMARY KEY (src, dst))"
            )
            some = g.edges[k]
            put(
                e,
                id=list(range(len(some))),
                src=[g.key(a, s) for s, _ in some],
                dst=[g.key(b, d) for _, d in some],
            )
            run(f"CREATE INDEX {g.name}_s{k} ON {e} (src)")
            run(f"CREATE INDEX {g.name}_d{k} ON {e} (dst)")

    def fetch(self, sql: str, cap: float) -> list[tuple]:
        timer = threading.Timer(cap, self.con.interrupt)
        timer.start()
        try:
            return self.con.execute(sql).fetchall()
        except (duckdb.InterruptException, duckdb.OutOfMemoryException) as e:
            raise Capped(str(e).splitlines()[0][:160]) from e
        finally:
            timer.cancel()

    def planned_ms(self, sql: str, cap: float) -> float:
        at = time.perf_counter()
        self.fetch(f"EXPLAIN {sql}", cap)
        return (time.perf_counter() - at) * 1000

    def plan(self, sql: str, cap: float) -> dict[str, Any]:
        plan_ms = self.planned_ms(sql, cap)
        ((_, text),) = self.fetch(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", cap)
        whole = json.loads(text)
        kinds: dict[str, int] = defaultdict(int)
        rows = []
        pending = list(whole["children"])
        while pending:
            n = pending.pop()
            pending += n.get("children", [])
            info = n.get("extra_info", {})
            kind = n.get("operator_name") or n.get("name")
            kinds[f"{kind} {info.get('Type', '')}".strip()] += 1
            if "Estimated Cardinality" in info:
                rows.append((kind, int(info["Estimated Cardinality"]), n["operator_cardinality"]))
        off = max(rows, key=lambda r: max((r[1] + 1) / (r[2] + 1), (r[2] + 1) / (r[1] + 1)))
        return {"plan_ms": round(plan_ms, 1), "scans": dict(kinds), "furthest_off": off}

    def close(self) -> None:
        self.con.close()


@pytest.fixture(scope="session", params=["pg16", "duckdb"])
def engine(request, graphs):
    made: Any
    with tempfile.TemporaryDirectory() as temp:
        made = Pg("pg16", settings=_PG_CAPS) if request.param == "pg16" else Duck(temp)
        try:
            for g in graphs.values():
                made.load(g)
            yield made
        finally:
            made.close()


#: PostgreSQL as it is installed but for the cap on temporary disk, and locks for 500 tables.
_PG_CAPS = ("-c", "temp_file_limit=4GB", "-c", "max_locks_per_transaction=2048")


# ── What is written down ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def say(request, capsys):
    xml = request.config.option.xmlpath
    out = (Path(xml).parent if xml else Path(tempfile.gettempdir())) / "lean-recursion.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)

    def told(**figures: Any) -> None:
        line = json.dumps(figures)
        with capsys.disabled():
            print(f"ZZ|{line}", flush=True)
        with out.open("a") as f:
            f.write(line + "\n")

    return told


def summed(sql: str) -> str:
    end = """CAST(REPLACE(CAST("b.id" AS VARCHAR), 'k', '') AS BIGINT)"""
    return f'SELECT count(*), sum("a.id" * 1000003 + {end}) FROM ({sql}) AS q'


def timed(engine: Any, sql: str, cap: float, plan: bool = True) -> tuple[dict[str, Any], Any]:
    """The times of ``sql`` (RUNS of them, one where it is capped), its plan, and its answer."""
    figures: dict[str, Any] = {"chars": len(sql)}
    times, answer = [], None
    try:
        for _ in range(RUNS):
            at = time.perf_counter()
            ((*answer,),) = engine.fetch(sql, cap)
            times.append(round((time.perf_counter() - at) * 1000, 1))
    except Capped as e:
        return {
            **figures,
            "capped": str(e),
            "after_ms": round((time.perf_counter() - at) * 1000),
        }, None
    figures["ms"] = times
    if plan:
        try:
            figures["plan"] = engine.plan(sql, cap * 2)
        except Capped as e:
            figures["plan"] = {"capped": str(e)}
    answer = tuple(int(v) if v is not None else 0 for v in answer)
    return {**figures, "answer": answer}, answer


# ── Provisa's own forms ───────────────────────────────────────────────────────────────────────

_INT, _TEXT = ("bigint", "bigint"), ("text", "varchar")


def _node(g: Graph, t: int) -> NodeMapping:
    held = {"id": "id", "name": "name"}
    return NodeMapping(
        label=f"N{t}",
        type_name=f"N{t}",
        domain_label=None,
        table_label=f"N{t}",
        table_id=t + 1,
        source_id="s",
        id_column="id",
        pk_columns=["id"],
        catalog_name="g",
        schema_name=g.name,
        table_name=f"n{t}",
        properties=held,
        physical_properties=held,
        property_types=(("id", _ddl(g, t)), ("name", "text")),
        column_facts=ColumnFacts(not_null=frozenset({"id"}), masked=frozenset()),
    )


def _rel(g: Graph, k: int) -> RelationshipMapping:
    a, b = g.rels[k]
    types = [(_TEXT if t in g.text else _INT,) for t in (a, b)]
    via = JunctionMapping(
        "g", g.name, f"e{k}", f"E{k}", ("src",), ("dst",), *types, attributes={}
    )  # fmt: skip
    return RelationshipMapping(f"R{k}", f"N{a}", f"N{b}", "id", "id", f"r{k}", via=via)


def model(g: Graph, taken: list[int] | None = None) -> CypherLabelMap:
    rels = {f"R{k}": _rel(g, k) for k in (range(len(g.rels)) if taken is None else taken)}
    nodes = {f"N{t}": _node(g, t) for t in range(g.types)}
    return CypherLabelMap(
        nodes=nodes,
        relationships=rels,
        aliases={k: [v] for k, v in rels.items()},
        nodes_by_table={n: [n] for n in nodes},
    )


def provisas(query: str, lm: CypherLabelMap, engine: Any, form: str = "now") -> str:
    """The statement Provisa writes for ``query``. ``form``: ``now``; ``a``, its recursion; ``c``,
    its relation a hop, past the limits that send a walk to the recursion; ``d``, its chain."""
    with pytest.MonkeyPatch.context() as patch:
        if form == "a":
            patch.setattr(path_functions, "walk_by_keys", lambda *a, **k: None)
            patch.setattr(path_functions, "written_walk", lambda *a, **k: None)
        elif form != "now":
            patch.setattr(written_walk, "MOST_WAYS", 10**400)
            patch.setattr(written_walk, "MOST_TAKEN", 10**9)
            patch.setattr(written_walk, "MOST_CHAINED", 4 if form == "d" else 0)
        ast, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
        tree = compared_directly(apply_graph_rewrites(ast, graph_vars, lm))
    return tree.sql(dialect="postgres" if engine.kind == "pg" else "duckdb", pretty=True)


# ── The lean recursion ────────────────────────────────────────────────────────────────────────


def _hop(g: Graph, k: int, rule: bool) -> str:
    """The junction of relationship ``k`` as ``e``, and with ``rule`` the node it reaches, under a
    condition every row meets, as an access rule's that hides none from this reader."""
    table = f"g.{g.name}.e{k} AS e"
    far = f"g.{g.name}.n{g.rels[k][1]}"
    return table + (f" JOIN {far} AS n ON n.id = e.dst AND n.name <> 'none'" if rule else "")


def lean(
    g: Graph,
    rels: list[int],
    hops: int | None,
    start: str,
    end: int | None,
    *,
    rule: bool = False,
    columns: bool = False,
) -> str:
    """(b): start key, where the walk stands, and with ``hops`` how many it took; each row once.

    Of several types the place is the type's number and one key column for each type of key there
    is, a column not the type's own holding a constant, so each step is one equality join. With
    ``columns``: a key column for each node type, null but for the one it stands at."""
    h1, h2, below = (", 1 AS h", ", w.h + 1", f" WHERE w.h < {hops}") if hops else ("", "", "")
    begins = start.replace("a.id", "e.src")
    node = f"g.{g.name}.n"
    if g.types == 1 and not columns:
        return (
            f"WITH RECURSIVE w AS (\n  SELECT e.src AS s, e.dst AS k{h1} FROM {_hop(g, 0, rule)}"
            f" WHERE {begins}\n  UNION\n  SELECT w.s, e.dst{h2} FROM w JOIN {_hop(g, 0, rule)}"
            f" ON e.src = w.k{below}\n)\n"
            f'SELECT DISTINCT a.id AS "a.id", b.id AS "b.id" FROM {node}0 AS a'
            f" JOIN w ON w.s = a.id JOIN {node}0 AS b ON b.id = w.k WHERE {start}"
        ).replace(f"JOIN g.{g.name}.n0 AS n ON n.id = e.dst AND n.name <> 'none' ON e.src = w.k",
                  f"ON e.src = w.k JOIN g.{g.name}.n0 AS n ON n.id = e.dst AND n.name <> 'none'")  # fmt: skip
    first = [k for k in rels if g.rels[k][0] == 0]
    if columns:
        names = [f"k{t}" for t in range(g.types)]

        def at(t: int, key: str) -> list[str]:
            return [
                key if i == t else f"CAST(NULL AS {_ddl(g, i).upper()})" for i in range(g.types)
            ]

        def arm(k: int, where: str, more: str = "") -> str:
            put = [f"{v} AS {n}" for v, n in zip(at(g.rels[k][1], "e.dst"), names)]
            return f"SELECT {more}{', '.join(put)} FROM {_hop(g, k, rule)} WHERE {where}"

        base = "\n    UNION ALL ".join(arm(k, begins, "e.src AS s, ") for k in first)
        step = "\n    UNION ALL ".join(arm(k, f"e.src = w.k{g.rels[k][0]}") for k in rels)
        kept = ", ".join(f"x.{n}" for n in names)
        assert end is not None
        return (
            f"WITH RECURSIVE w AS (\n  SELECT s, {', '.join(names)}{h1} FROM ({base}) AS x\n  UNION\n"
            f"  SELECT w.s, {kept}{h2} FROM w CROSS JOIN LATERAL (\n    {step}\n  ) AS x{below}\n)\n"
            f'SELECT DISTINCT a.id AS "a.id", b.id AS "b.id" FROM {node}0 AS a'
            f" JOIN w ON w.s = a.id JOIN {node}{end} AS b ON b.id = w.k{end} WHERE {start}"
        )

    def place(t: int, key: str, i: str, x: str) -> str:
        number = f"{key} AS {i}, CAST('' AS TEXT) AS {x}"
        words = f"CAST(0 AS BIGINT) AS {i}, {key} AS {x}"
        return words if t in g.text else number

    base = "\n    UNION ALL ".join(
        f"SELECT e.src AS s, {g.rels[k][1]} AS t, {place(g.rels[k][1], 'e.dst', 'i', 'x')}"
        f" FROM {_hop(g, k, rule)} WHERE {begins}"
        for k in first
    )
    step = "\n    UNION ALL ".join(
        f"SELECT {g.rels[k][0]} AS ft, {place(g.rels[k][0], 'e.src', 'fi', 'fx')},"
        f" {g.rels[k][1]} AS t, {place(g.rels[k][1], 'e.dst', 'i', 'x')} FROM {_hop(g, k, rule)}"
        for k in rels
    )
    whole = (
        f"WITH RECURSIVE w AS (\n  SELECT s, t, i, x{h1} FROM ({base}) AS b0\n  UNION\n"
        f"  SELECT w.s, p.t, p.i, p.x{h2} FROM w JOIN (\n    {step}\n  ) AS p"
        f" ON p.ft = w.t AND p.fi = w.i AND p.fx = w.x{below}\n)\n"
    )
    if end is not None:
        key = "x" if end in g.text else "i"
        return whole + (
            f'SELECT DISTINCT a.id AS "a.id", b.id AS "b.id" FROM {node}0 AS a JOIN w'
            f" ON w.s = a.id AND w.t = {end} JOIN {node}{end} AS b ON b.id = w.{key} WHERE {start}"
        )
    every = " UNION ALL ".join(
        f"SELECT {t} AS t, {place(t, 'id', 'i', 'x')}, CAST(id AS TEXT) AS id FROM {node}{t}"
        for t in range(g.types)
    )
    return whole + (
        f'SELECT DISTINCT a.id AS "a.id", b.id AS "b.id" FROM {node}0 AS a JOIN w ON w.s = a.id'
        f" JOIN ({every}) AS b ON b.t = w.t AND b.i = w.i AND b.x = w.x WHERE {start}"
    )


# ── One form: a CTE of triples for each relationship of the query ─────────────────────────────


class Triples:
    """A relationship of the query as (from key, relationship id, to key), one arm for each type it
    may be; of several, with the types. ``text``: both engines' keys of every type in one text
    column; else a column for each type of key, the other's holding a constant."""

    def __init__(self, g: Graph, rels: list[int], text: bool = False):
        self.g, self.rels, self.text = g, rels, text
        self.several = len(rels) > 1
        self.split = self.several and not text

    def _place(self, t: int, key: str, side: str) -> str:
        if not self.several:
            return f"{key} AS {side}"
        if self.text:
            return f"{t} AS {side}t, CAST({key} AS TEXT) AS {side}"
        number, word = ("CAST(0 AS BIGINT)", key) if t in self.g.text else (key, "CAST('' AS TEXT)")
        return f"{t} AS {side}t, {number} AS {side}, {word} AS {side}x"

    def cte(self, name: str, how: str) -> str:
        arms = []
        for k in self.rels:
            a, b = self.g.rels[k]
            kind = f"{k} AS rt, " if self.several else ""
            arms.append(
                f"SELECT {self._place(a, 'src', 'f')}, {kind}id AS r, {self._place(b, 'dst', 't')}"
                f" FROM g.{self.g.name}.e{k}"
            )
        return f"{name} AS {how}(" + "\n  UNION ALL ".join(arms) + ")"

    def columns(self, side: str) -> list[str]:
        """The columns that say which node is at ``side`` (f: from, t: to)."""
        if not self.several:
            return [side]
        return [f"{side}t", side, f"{side}x"] if self.split else [f"{side}t", side]

    def same(self, left: str, side: str, right: str, other: str) -> str:
        pairs = zip(self.columns(side), self.columns(other))
        return " AND ".join(f"{left}.{a} = {right}.{b}" for a, b in pairs)

    def node(self, t: int, alias: str, triple: str, side: str) -> str:
        """That ``triple``'s ``side`` is the row of node type ``t`` read as ``alias``."""
        if not self.several:
            return f"{triple}.{side} = {alias}.id"
        if self.text:
            return f"{triple}.{side}t = {t} AND {triple}.{side} = CAST({alias}.id AS TEXT)"
        column = f"{side}x" if t in self.g.text else side
        return f"{triple}.{side}t = {t} AND {triple}.{column} = {alias}.id"

    def any_node(self) -> str:
        """Every node of the graph, placed as a triple's ``t`` side is, with its key as text."""
        return " UNION ALL ".join(
            f"SELECT {self._place(t, 'id', 't')}, CAST(id AS TEXT) AS id FROM g.{self.g.name}.n{t}"
            for t in range(self.g.types)
        )

    def apart(self, left: str, right: str) -> str:
        if not self.several:
            return f"{left}.r <> {right}.r"
        return f"NOT ({left}.rt = {right}.rt AND {left}.r = {right}.r)"


def walked(held: Triples, hops: int | None, start: str, end: int | None, how: str) -> str:
    """The lean recursion over one CTE of triples."""
    h1, h2, below = (", 1 AS h", ", w.h + 1", f" WHERE w.h < {hops}") if hops else ("", "", "")
    node = f"g.{held.g.name}.n"
    stands = ", ".join(f"r.{c}" for c in held.columns("t"))
    to = (
        f"{node}{end} AS b ON {held.node(end, 'b', 'w', 't')}"
        if end is not None
        else f"({held.any_node()}) AS b ON {held.same('b', 't', 'w', 't')}"
    )
    return (
        f"WITH RECURSIVE {held.cte('hop', how)},\nw AS (\n  SELECT a.id AS s, {stands}{h1}"
        f" FROM {node}0 AS a JOIN hop AS r ON {held.node(0, 'a', 'r', 'f')} WHERE {start}\n"
        f"  UNION\n  SELECT w.s, {stands}{h2} FROM w JOIN hop AS r"
        f" ON {held.same('r', 'f', 'w', 't')}{below}\n)\n"
        f'SELECT DISTINCT w.s AS "a.id", b.id AS "b.id" FROM w JOIN {to}'
    )


def joined(hops: list[Triples], start: str, end: str, distinct: bool, how: str = "") -> str:
    """A query written hop by hop: a CTE of triples a relationship, joined on the nodes they share.
    A node's table is read for its start's condition and where its end is asked for."""
    g = hops[0].g
    node, last = f"g.{g.name}.n", len(hops)
    sql = "WITH " + ",\n".join(h.cte(f"r{n}", how) for n, h in enumerate(hops, 1))
    sql += (
        '\nSELECT DISTINCT a.id AS "a.id", b.id AS "b.id"' if distinct else "\nSELECT count(*) AS n"
    )
    sql += f" FROM {node}0 AS a JOIN r1 ON {hops[0].node(0, 'a', 'r1', 'f')}"
    for n in range(2, last + 1):
        on = [hops[n - 1].same(f"r{n}", "f", f"r{n - 1}", "t")]
        on += [
            hops[n - 1].apart(f"r{n}", f"r{m}")
            for m in range(1, n)
            if hops[m - 1].rels == hops[n - 1].rels
        ]
        sql += f" JOIN r{n} ON {' AND '.join(on)}"
    if distinct or end:
        sql += (
            f" JOIN ({hops[-1].any_node()}) AS b ON {hops[-1].same('b', 't', f'r{last}', 't')}"
            if hops[-1].several
            else f" JOIN {node}0 AS b ON {hops[-1].node(0, 'b', f'r{last}', 't')}"
        )
    return sql + " WHERE " + " AND ".join(c for c in (start, end, "a.id > 0") if c)


def rows_a_step(engine: Any, sql: str, form: str) -> Any:
    """How many rows each step of the walk ``sql`` adds."""
    defined = sql[: sql.rindex("\n)\n") + 3]
    if form == "c":
        names = re.findall(r"(_traverse__t_(\d+)_\d+) AS (?:MATERIALIZED )?\(", defined)
        read = " UNION ALL ".join(f"SELECT {h} AS h, count(*) AS n FROM {n}" for n, h in names)
        counted = f"{defined}SELECT h, sum(n) FROM ({read}) AS q GROUP BY h ORDER BY h"
    else:
        hops, name = ("hops", "_traverse_a") if form == "a" else ("h", "w")
        counted = f"{defined}SELECT {hops}, count(*) FROM {name} GROUP BY 1 ORDER BY 1"
    try:
        return {int(h): int(n) for h, n in engine.fetch(counted, CAP_S)}
    except Capped as e:
        return str(e)


# ── The walks' distinct ends ──────────────────────────────────────────────────────────────────

STARTS = {"one": "a.id = 1", "many": f"a.id <= {MANY}", "all": "a.id > 0"}


def _walks(starts: str, graph: Graph) -> list[int]:
    return {"one": [1], "many": graph.ids[0][:MANY], "all": graph.ids[0]}[starts]


def compared(engine, say, cell: dict, forms: dict[str, str], oracle: Any, cap: float, **more: Any):
    """Each of ``forms`` timed and told; fails where one that ended answers other than ``oracle``,
    or, with none, than the first that ended."""
    wrong = {}
    for form, sql in forms.items():
        figures, answer = timed(engine, sql, cap)
        say(**cell, engine=engine.name, form=form, **figures, **more)
        if answer is None:
            continue
        if oracle is None:
            oracle = answer
        if answer != oracle:
            wrong[form] = (answer, oracle)
    assert not wrong, wrong


_CELLS = [
    *((h, s) for h in (3, 6, 10) for s in ("one", "many")),
    (4, "one"),
    (3, "all"),
]


@pytest.mark.parametrize("hops,starts", _CELLS)
@pytest.mark.parametrize("name", ["even1", "hub1", "even6", "hub6"])
def test_distinct_ends(engine, graphs, say, name, hops, starts):
    g = graphs[name]
    one = g.types == 1
    lm = model(g, [0] if one else None)
    rels = [0] if one else list(range(len(g.rels)))
    start = STARTS[starts]
    query = f"MATCH (a:N0)-[*1..{hops}]->(b:N0) WHERE {start} RETURN DISTINCT a.id, b.id"
    plain = {form: provisas(query, lm, engine, form) for form in "acd"}
    if plain["d"] == plain["c"]:
        del plain["d"]  # no chain is written for it
    plain["b"] = lean(g, rels, hops, start, 0)
    triples = Triples(g, rels)
    plain["triples"] = walked(triples, hops, start, 0, "")
    plain["triples, NOT MATERIALIZED"] = walked(triples, hops, start, 0, "NOT MATERIALIZED ")
    if not one:
        plain["triples, NOT MATERIALIZED, keys as text"] = walked(
            Triples(g, rels, text=True), hops, start, 0, "NOT MATERIALIZED "
        )
    plain["b with a node table"] = lean(g, rels, hops, start, 0, rule=True)
    if not one:
        plain["b, a column a type"] = lean(g, rels, hops, start, 0, columns=True)
    cell = {"part": "ends", "graph": name, "hops": hops, "starts": starts}
    if starts != "all":
        steps = {f: rows_a_step(engine, plain[f], f) for f in "abc"}
        say(**cell, engine=engine.name, steps=steps)
    forms = {f: summed(s) for f, s in plain.items()}
    compared(engine, say, cell, forms, g.ends(_walks(starts, g), hops, 0), CAP_S)


@pytest.mark.parametrize("starts", ["one", "many"])
@pytest.mark.parametrize("name", ["even1", "hub1", "even6", "hub6"])
def test_distinct_ends_of_a_walk_with_no_bound(engine, graphs, say, name, starts):
    g = graphs[name]
    rels = [0] if g.types == 1 else list(range(len(g.rels)))
    forms = {
        "b": summed(lean(g, rels, None, STARTS[starts], 0)),
        "b with a node table": summed(lean(g, rels, None, STARTS[starts], 0, rule=True)),
        "triples, NOT MATERIALIZED": summed(
            walked(Triples(g, rels), None, STARTS[starts], 0, "NOT MATERIALIZED ")
        ),
    }
    cell = {"part": "no bound", "graph": name, "starts": starts}
    compared(engine, say, cell, forms, g.ends(_walks(starts, g), None, 0), CAP_S)


@pytest.mark.parametrize("hops,starts", [(3, "one"), (3, "many"), (6, "one"), (6, "many")])
@pytest.mark.parametrize("name", ["even6", "hub6"])
def test_distinct_ends_of_any_type(engine, graphs, say, name, hops, starts):
    g = graphs[name]
    start = STARTS[starts]
    query = f"MATCH (a:N0)-[*1..{hops}]->(b) WHERE {start} RETURN DISTINCT a.id, b.id"
    forms = {
        "a": summed(provisas(query, model(g), engine, "a")),
        "now": summed(provisas(query, model(g), engine)),
        "b": summed(lean(g, list(range(len(g.rels))), hops, start, None)),
        "triples, NOT MATERIALIZED": summed(
            walked(Triples(g, list(range(len(g.rels)))), hops, start, None, "NOT MATERIALIZED ")
        ),
    }
    cell = {"part": "any type", "graph": name, "hops": hops, "starts": starts}
    compared(engine, say, cell, forms, g.ends(_walks(starts, g), hops, None), CAP_S)


@pytest.mark.parametrize("hops,starts", [(3, "one"), (6, "one"), (6, "many"), (10, "one")])
@pytest.mark.parametrize("name", ["r50", "r200", "r500"])
def test_many_relationships(engine, graphs, say, name, hops, starts):
    g = graphs[name]
    lm, rels, start = model(g), list(range(len(g.rels))), STARTS[starts]
    query = f"MATCH (a:N0)-[*1..{hops}]->(b:N1) WHERE {start} RETURN DISTINCT a.id, b.id"
    forms, written = {}, {}
    for form in "ac":
        at = time.perf_counter()
        forms[form] = summed(provisas(query, lm, engine, form))
        written[form] = round((time.perf_counter() - at) * 1000)
    forms["b"] = summed(lean(g, rels, hops, start, 1))
    forms["triples, NOT MATERIALIZED"] = summed(
        walked(Triples(g, rels), hops, start, 1, "NOT MATERIALIZED ")
    )
    forms["b, a column a type"] = summed(lean(g, rels, hops, start, 1, columns=True))
    cell = {"part": "scale", "graph": name, "hops": hops, "starts": starts}
    say(**cell, engine=engine.name, written_ms=written)
    compared(engine, say, cell, forms, g.ends(_walks(starts, g), hops, 1), CAP_S)
    if engine.kind == "pg":
        engine.con.execute("SET jit = off")
        try:
            forms = {f"{form}, jit off": forms[form] for form in "ab"}
            compared(engine, say, cell, forms, g.ends(_walks(starts, g), hops, 1), CAP_S)
        finally:
            engine.con.execute("RESET jit")


# ── Every path: what tells its relationships apart ────────────────────────────────────────────


@pytest.mark.parametrize(
    "name,hops,starts",
    [("even1", 6, "one"), ("even1", 10, "one"), ("even1", 6, "many"), ("hub1", 3, "many")],
)
def test_every_path_by_text_or_by_list(engine, graphs, say, name, hops, starts):
    begins = STARTS[starts].replace("a.id", "e.src")
    edge = "CAST(e.src AS VARCHAR) || '>' || CAST(e.dst AS VARCHAR) || '|'"
    pg = engine.kind == "pg"
    trails = {
        "text": (f"'|' || {edge}", f"w.trail || {edge}", f"POSITION('|' || {edge} IN w.trail) = 0"),
        "list of ids": ("ARRAY[e.id]", "w.trail || e.id", "NOT e.id = ANY(w.trail)")
        if pg
        else ("[e.id]", "list_append(w.trail, e.id)", "NOT list_contains(w.trail, e.id)"),
        "list of key pairs": (
            "ARRAY[ROW(e.src, e.dst)]",
            "w.trail || ROW(e.src, e.dst)",
            "NOT ROW(e.src, e.dst) = ANY(w.trail)",
        )
        if pg
        else (
            "[{'a': e.src, 'b': e.dst}]",
            "list_append(w.trail, {'a': e.src, 'b': e.dst})",
            "NOT list_contains(w.trail, {'a': e.src, 'b': e.dst})",
        ),
    }
    table = f"g.{name}.e0 AS e"
    forms = {
        form: f"WITH RECURSIVE w AS (SELECT e.src AS s, e.dst AS k, 1 AS h, {first} AS trail FROM"
        f" {table} WHERE {begins} UNION ALL SELECT w.s, e.dst, w.h + 1, {then} FROM w JOIN {table}"
        f" ON e.src = w.k WHERE w.h < {hops} AND {untaken})"
        " SELECT count(*), sum(s * 1000003 + k) FROM w"
        for form, (first, then, untaken) in trails.items()
    }
    cell = {"part": "paths", "graph": name, "hops": hops, "starts": starts}
    compared(engine, say, cell, forms, None, CAP_S)


# ── Queries written hop by hop ────────────────────────────────────────────────────────────────


@pytest.fixture(scope="session", params=["pg16", "pg18", "duckdb"])
def hop_engine(request, graphs):
    made: Any
    with tempfile.TemporaryDirectory() as temp:
        made = Duck(temp) if request.param == "duckdb" else Pg(request.param, settings=_PG_CAPS)
        try:
            for name in ("even1", "hub1", "even6", "hub6"):
                made.load(graphs[name])
            yield made
        finally:
            made.close()


def in_ctes(sql: str, how: str = "") -> str:
    """``sql``, each of its relationships' tables read in a CTE of its own."""
    held: list[str] = []

    def read(m: re.Match) -> str:
        held.append(f"r{len(held) + 1} AS {how}(SELECT src, dst FROM {m[1]})")
        return f"JOIN r{len(held)} AS"

    told = re.sub(r'JOIN ("g"\."\w+"\."e\d+") AS', read, sql)
    assert held
    return f"WITH {', '.join(held)}\n{told}"


def stepped(g: Graph, rels: list[int], start: str, end: str, distinct: bool, once: bool) -> str:
    """(c): a materialized step for each hop, from the nodes the one before reached. The keys it
    passed are its relationships', which a step compares with those of the same table. ``once``:
    each step keeps each node once for a start, and tells no relationship apart."""
    node, steps = f"g.{g.name}.n0", []
    for n, k in enumerate(rels, 1):
        prior = [f"p.k{i}" for i in range(n)] if n > 1 else ["a.id AS k0"]
        last = f"p.k{n - 1}" if n > 1 else "a.id"
        apart = [
            f"NOT (p.k{i - 1} = e.src AND p.k{i} = e.dst)"
            for i in range(1, n)
            if rels[i - 1] == k and not once
        ]
        if once and n > 1:
            prior = ["p.k0"]
            last = "p.k"
        where = [start] if n == 1 else apart
        if n == len(rels) and end:
            where = [*where, end]
        reached = "k" if once else f"k{n}"
        steps.append(
            f"s{n} AS MATERIALIZED (SELECT {'DISTINCT ' if once else ''}{', '.join(prior)},"
            f" b.id AS {reached} FROM {f's{n - 1} AS p' if n > 1 else f'{node} AS a'}"
            f" JOIN g.{g.name}.e{k} AS e ON e.src = {last} JOIN {node} AS b ON b.id = e.dst"
            + (f" WHERE {' AND '.join(where)}" if where else "")
            + ")"
        )
    reached = "k" if once else f"k{len(rels)}"
    asked = (
        f'SELECT DISTINCT k0 AS "a.id", {reached} AS "b.id"' if distinct else "SELECT count(*) AS n"
    )
    return f"WITH {', '.join(steps)}\n{asked} FROM s{len(rels)}"


def hop_forms(engine, g, rels, start, end, distinct) -> dict[str, str]:
    via = "".join(
        f"-[:R{k}]->({'b' if n == len(rels) else f'x{n}'}:N0)" for n, k in enumerate(rels, 1)
    )
    conditions = " AND ".join(c for c in (start, end) if c)
    asked = "DISTINCT a.id, b.id" if distinct else "count(*) AS n"
    query = f"MATCH (a:N0){via} WHERE {conditions} RETURN {asked}"
    a = provisas(query, model(g, sorted(set(rels))), engine)
    begins = start or "a.id > 0"
    forms = {"a": a, "b": in_ctes(a), "c": stepped(g, rels, begins, end, distinct, False)}
    each = [Triples(g, [k]) for k in rels]
    forms["triples"] = joined(each, start, end, distinct)
    if engine.kind == "duckdb":
        forms["b, NOT MATERIALIZED"] = in_ctes(a, "NOT MATERIALIZED ")
        forms["triples, NOT MATERIALIZED"] = joined(each, start, end, distinct, "NOT MATERIALIZED ")
    if distinct:
        forms["c, each node once"] = stepped(g, rels, begins, end, distinct, True)
    return {f: summed(s) if distinct else s for f, s in forms.items()}


_HOP_CELLS = [
    *(("even1", h, s) for h in (2, 4, 5, 6) for s in ("one", "many")),
    *(("hub1", h, s) for h in (2, 4) for s in ("one", "many")),
]


@pytest.mark.parametrize("asked", ["routes", "ends"])
@pytest.mark.parametrize("types", ["one type", "a type a hop"])
@pytest.mark.parametrize("name,hops,starts", _HOP_CELLS)
def test_hop_by_hop(hop_engine, graphs, say, name, hops, starts, types, asked):
    g = graphs[name]
    rels = [0] * hops if types == "one type" else list(range(1, hops + 1))
    distinct = asked == "ends"
    forms = hop_forms(hop_engine, g, rels, STARTS[starts], "", distinct)
    cell = {"part": "hop by hop", "graph": name, "hops": hops, "starts": starts}
    cell |= {"types": types, "asked": asked}
    # Of one type, a walk that takes a relationship twice may end where none that does not ends:
    # what keeping each node once answers is told, never taken to be the same.
    once = forms.pop("c, each node once", None) if types == "one type" else None
    if once is not None:
        figures, answer = timed(hop_engine, once, HOP_CAP_S)
        say(**cell, engine=hop_engine.name, form="c, each node once", **figures)
    compared(hop_engine, say, cell, forms, None, HOP_CAP_S)


@pytest.mark.parametrize("asked", ["routes", "ends"])
@pytest.mark.parametrize("starts", ["one", "many"])
@pytest.mark.parametrize("hops", [2, 3, 4])
@pytest.mark.parametrize("name", ["even6", "hub6"])
def test_hop_by_hop_of_any_type(hop_engine, graphs, say, name, hops, starts, asked):
    """Each relationship any of thirteen types, its nodes' keys integers and, of one type, text."""
    g = graphs[name]
    start, distinct = STARTS[starts], asked == "ends"
    via = "".join(f"-->({'b' if n == hops else f'x{n}'})" for n in range(1, hops + 1))
    what = "DISTINCT a.id, b.id" if distinct else "count(*) AS n"
    at = time.perf_counter()
    a = provisas(f"MATCH (a:N0){via} WHERE {start} RETURN {what}", model(g), hop_engine)
    written_ms = round((time.perf_counter() - at) * 1000)
    forms = {"a": a}
    for text in (False, True):
        each = [Triples(g, list(range(len(g.rels))), text)] * hops
        kept = "keys as text" if text else "a column a type of key"
        forms[f"triples, {kept}"] = joined(each, start, "", distinct, "NOT MATERIALIZED ")
    cell = {"part": "hop by hop, any type", "graph": name, "hops": hops, "starts": starts}
    forms = {f: summed(q) if distinct else q for f, q in forms.items()}
    compared(
        hop_engine, say, {**cell, "asked": asked}, forms, None, HOP_CAP_S, written_ms=written_ms
    )


@pytest.mark.parametrize("hops", [2, 4, 5, 6])
@pytest.mark.parametrize("held", ["both ends", "far end"])
@pytest.mark.parametrize("name", ["even1", "hub1"])
def test_hop_by_hop_held_at_its_end(hop_engine, graphs, say, name, held, hops):
    g = graphs[name]
    at = 1  # a node that walks of the relationships in turn lead to from the first start
    for k in range(1, hops + 1):
        at = next(d for s, d in g.edges[k] if s == at or s > at)
    start = f"a.id = {_led_by(g, hops, at)}" if held == "both ends" else ""
    rels = list(range(1, hops + 1))
    forms = hop_forms(hop_engine, g, rels, start, f"b.id = {at}", False)
    cell = {"part": "hop by hop", "graph": name, "hops": hops, "held": held}
    compared(hop_engine, say, cell, forms, None, HOP_CAP_S)


def _led_by(g: Graph, hops: int, at: int) -> int:
    """A node from which a walk of ``hops`` relationships, e1.. in turn, ends at ``at``."""
    front = {at}
    for k in range(hops, 0, -1):
        front = {s for s, d in g.edges[k] if d in front}
    return min(front)


# ── What ends a query that explodes ───────────────────────────────────────────────────────────

_ROUTES = (
    "WITH RECURSIVE w AS (SELECT src AS s, dst AS k, 1 AS h FROM {0} UNION ALL SELECT w.s, e.dst,"
    " w.h + 1 FROM w JOIN {0} AS e ON e.src = w.k WHERE w.h < 40) SELECT count(*) FROM w"
)
_PAIRS = (
    "WITH RECURSIVE w AS (SELECT src AS s, dst AS k FROM {0} UNION SELECT w.s, e.dst"
    " FROM w JOIN {0} AS e ON e.src = w.k) SELECT count(*) FROM w"
)
#: Every route of up to 40 hops; and the lean recursion from every node, its rows each kept once.
_EXPLODING = {"every route": _ROUTES, "lean, all starts": _PAIRS}


def _answers(con: Any) -> str:
    try:
        return f"answers {con.execute('SELECT 42').fetchone()[0]}"
    except (psycopg.Error, duckdb.Error) as e:
        return f"{type(e).__name__}: {str(e).splitlines()[0]}"


_SMALL = ("-c", "shared_buffers=32MB", "-c", "max_parallel_workers_per_gather=0")
_PG_LIMITS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "time 3 s": ((), ("-c", "statement_timeout=3s", "-c", "temp_file_limit=4GB")),
    "temporary disk 64 MB": ((), ("-c", "statement_timeout=60s", "-c", "temp_file_limit=64MB")),
    "memory 400 MB, the container's": (
        ("--memory", "400m", "--memory-swap", "400m"),
        ("-c", "statement_timeout=90s", "-c", "temp_file_limit=6GB"),
    ),
    "memory 300 MB, each process's": (
        ("--memory", "2g", "--memory-swap", "2g", "--ulimit", "data=300000000"),
        ("-c", "statement_timeout=90s", "-c", "temp_file_limit=6GB"),
    ),
}


@pytest.mark.parametrize("what", _EXPLODING)
@pytest.mark.parametrize("limit", _PG_LIMITS)
def test_what_ends_it_on_postgresql(graphs, say, limit, what):
    options, settings = _PG_LIMITS[limit]
    db = Pg("pg16", options, (*_SMALL, *settings))
    try:
        run: Any = db.con.execute
        run("CREATE TABLE edges (src bigint, dst bigint, PRIMARY KEY (src, dst))")
        db._copy("edges", graphs["even1"].edges[0])
        run("ANALYZE edges")
        other = db.connected(10)
        at = time.perf_counter()
        with pytest.raises(psycopg.Error) as ended:
            run(_EXPLODING[what].format("edges"))
        after = round(time.perf_counter() - at, 1)
        say(
            part="explodes",
            engine="pg16",
            what=what,
            limit=limit,
            after_s=after,
            error=f"{type(ended.value).__name__} {ended.value.sqlstate}: {ended.value}"[:400],
            same_connection=_answers(db.con),
            another_connection=_answers(other),
            a_new_connection=_answers(db.connected(60)),
        )
    finally:
        db.close()


_DUCK_LIMITS = {
    "time 3 s": ("4GB", "4GB", 3),
    "memory 300 MB, no temporary disk": ("300MB", "0KB", 60),
    "temporary disk 200 MB, memory 300 MB": ("300MB", "200MB", 60),
}


def _explode_in_duckdb(edges: str, sql: str, memory: str, disk: str, seconds: int) -> dict:
    """Run in a process of its own, which can take no more than 8 GB whatever DuckDB does."""
    resource.setrlimit(resource.RLIMIT_AS, (8 << 30, 8 << 30))
    with tempfile.TemporaryDirectory() as temp:
        con = duckdb.connect()
        con.execute(f"CREATE TABLE edges AS SELECT * FROM read_csv('{edges}', header = true)")
        con.execute(f"SET temp_directory = '{temp}'")
        con.execute(f"SET memory_limit = '{memory}'")
        con.execute(f"SET max_temp_directory_size = '{disk}'")
        timer = threading.Timer(seconds, con.interrupt)
        timer.start()
        at = time.perf_counter()
        try:
            con.execute(sql).fetchall()
            error = "none: it finished"
        except duckdb.Error as e:
            error = f"{type(e).__name__}: {e}"[:500]
        timer.cancel()
        return {
            "after_s": round(time.perf_counter() - at, 1),
            "error": error,
            "same_connection": _answers(con),
            "peak_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
        }


@pytest.mark.parametrize("what", _EXPLODING)
@pytest.mark.parametrize("limit", _DUCK_LIMITS)
def test_what_ends_it_on_duckdb(graphs, say, tmp_path, limit, what):
    edges = tmp_path / "edges.csv"
    edges.write_text("src,dst\n" + "".join(f"{s},{d}\n" for s, d in graphs["even1"].edges[0]))
    asked = [str(edges), _EXPLODING[what].format("edges"), *_DUCK_LIMITS[limit]]
    ran = subprocess.run(
        [sys.executable, __file__, json.dumps(asked)],
        capture_output=True,
        text=True,
        timeout=180,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
    )
    figures = (
        json.loads(ran.stdout.splitlines()[-1])
        if ran.returncode == 0
        else {"process_ended": ran.returncode, "stderr": ran.stderr[-400:]}
    )
    say(part="explodes", engine="duckdb", what=what, limit=limit, **figures)
    assert figures.get("error") != "none: it finished"


def test_where_it_ran(say):
    say(
        part="where",
        host=f"{platform.system()} {platform.machine()}",
        cpus=os.cpu_count(),
        memory_gb=round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1),
        duckdb=duckdb.__version__,
        images=IMAGES,
    )


if __name__ == "__main__":
    print(json.dumps(_explode_in_duckdb(*json.loads(sys.argv[1]))))
