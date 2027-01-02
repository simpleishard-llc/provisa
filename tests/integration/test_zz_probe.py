# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3c043a75-0786-4b62-83af-006697e41c94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

import json
import os
import re
import select
import socket
import threading
import time
import urllib.request
import warnings

import pytest
import sqlalchemy as sa

from tests.integration import worker_boot_harness as h

pytestmark = [pytest.mark.integration]
ROLE = "graph_user"
SIZES = ((60_000, 600_000), (300_000, 3_000_000))


def table(name, *cols):
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"name": c, "data_type": "integer", "visible_to": [ROLE], "is_primary_key": c == "id"}
            for c in cols
        ],
    }


CONFIG = {
    "tables": [table("people", "id", "age"), table("knows", "id", "src_id", "dst_id")],
    "server": {"limits": {"request_timeout": 330, "request_timeouts": {"bolt": 330}}},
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
            "via_source_column": "src_id",
            "via_target_column": "dst_id",
            "via_label_source": "fixed",
        }
    ],
    "roles": [
        {
            "description": "Test role.",
            "id": ROLE,
            "capabilities": ["query_development", "full_results", "catalog_read", "write"],
            "parents": ["developer", "data_writer"],
            "domain_access": ["*"],
        }
    ],
}


def load(n, m):
    return (
        "CREATE TABLE public.people (id integer PRIMARY KEY, age integer)",
        "CREATE TABLE public.knows (id integer PRIMARY KEY, src_id integer, dst_id integer)",
        f"INSERT INTO public.people SELECT i, i % 90 FROM generate_series(1,{n}) i",
        f"INSERT INTO public.knows SELECT i, 1+floor(random()*{n})::int, 1+floor(random()*{n})::int "
        f"FROM generate_series(1,{m}) i",
        "ANALYZE public.people",
        "ANALYZE public.knows",
    )


def bolt(boot, q):
    from neo4j import GraphDatabase

    uri = f"bolt://127.0.0.1:{boot.ports['bolt']}"
    with GraphDatabase.driver(uri, auth=(ROLE, "")) as d, d.session() as s:
        n, last = 0, None
        for r in s.run(q):
            n, last = n + 1, r
        return n, str(last)[:120]


def sql(boot, q):
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sql",
        data=json.dumps({"sql": q}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": ROLE},
    )
    with urllib.request.urlopen(req, timeout=600) as r:
        return len(r.read())


RUNS = {
    "project": lambda b: bolt(
        b, "CALL gds.graph.project('g', '*', 'KNOWS') YIELD nodeCount, relationshipCount"
    ),
    "stream ordered": lambda b: bolt(
        b,
        "CALL gds.pageRank.stream('g', {maxIterations: 20}) YIELD nodeId, score "
        "RETURN nodeId, score ORDER BY score DESC LIMIT 20",
    ),
    "stream bare": lambda b: bolt(
        b, "CALL gds.pageRank.stream('g', {maxIterations: 20}) YIELD nodeId, score"
    ),
    "stream asNode": lambda b: bolt(
        b,
        "CALL gds.pageRank.stream('g', {maxIterations: 20}) YIELD nodeId, score "
        "RETURN gds.util.asNode(nodeId).age AS age, score ORDER BY score DESC LIMIT 20",
    ),
}


def stacks_of(log):
    tops: dict[str, int] = {}
    for st in re.findall(
        r"Timeout \(.*?\n(.*?)(?=\nTimeout|\nGILGAP|\nFULLGC|\nINFO|\nWARN|\Z)", log, re.S
    ):
        for th in st.split("\n\n"):
            ls = [x.strip() for x in th.splitlines() if x.strip().startswith("File")]
            idle = r"in (wait|select|_worker|_tick|pong|accept|poll|recv|_recv)$"
            if ls and not re.search(idle, ls[0]):
                k = " < ".join(x.split("site-packages/")[-1][-90:] for x in ls[:5])
                tops[k] = tops.get(k, 0) + 1
    return [f"   held x{v}: {k}" for k, v in sorted(tops.items(), key=lambda i: -i[1])[:12]]


def one(boot, name, limit, out):
    idle = [socket.create_connection(("127.0.0.1", boot.ports["bolt"])) for _ in range(8)]
    hello = bytes.fromhex("6060b017") + bytes.fromhex("00000405000004040000000400000003")
    for s in idle:
        s.sendall(hello)
        s.recv(4)
    at, began = len(boot.log_text()), time.time()
    slow, bad, done = [0.0], [], threading.Event()

    def beside():
        while not done.is_set():
            t = time.time()
            try:
                url = f"http://127.0.0.1:{boot.ports['http']}/health"
                with urllib.request.urlopen(url, timeout=200) as r:
                    r.read()
            except Exception as x:
                bad.append(f"{time.time() - began:.1f}s {type(x).__name__} {x}"[:120])
            slow[0] = max(slow[0], time.time() - t)
            time.sleep(0.2)

    ts = [threading.Thread(target=beside) for _ in range(4)]
    for t in ts:
        t.start()
    try:
        said = str(RUNS[name](boot))
    except Exception as x:
        said = f"{type(x).__name__}: {x}"[:300]
    took = time.time() - began
    done.set()
    for t in ts:
        t.join()
    lost = 0
    for s in idle:
        if select.select([s], [], [], 0)[0]:
            try:
                lost += s.recv(1) == b""
            except OSError:
                lost += 1
        s.close()
    log = boot.log_text()[at:]
    out.append(
        f"### limit={limit} {name}: {took:.1f}s -> {said}; idle Bolt connections lost {lost}/8; "
        f"/health slowest {slow[0]:.1f}s failures {len(bad)} {bad[:4]}"
    )
    peaks = [float(x) for x in re.findall(r"RSSNOW ([0-9.]+)", log)]
    gaps = [float(x) for x in re.findall(r"GILGAP pid=\d+ ([0-9.]+)s", log)]
    gcs = [float(x) for x in re.findall(r"FULLGC pid=\d+ gen\d ([0-9.]+)s", log)]
    out.append(
        f"    peak {max(peaks, default=0):.2f} GB, longest wait {max(gaps, default=0):.2f} s, "
        f"longest GC {max(gcs, default=0):.2f} s"
    )
    out += stacks_of(log)
    out += [
        x[:220] for x in log.splitlines() if "GILGAP" in x or "FULLGC" in x or "hild process" in x
    ][:40]
    out += [
        x[:1500]
        for x in log.splitlines()
        if "GILGAP" not in x
        and "FULLGC" not in x
        and re.search(r"error|Error|Traceback|terminat|idle|internal", x)
    ][:60]
    for m in list(re.finditer(r"Traceback \(most recent call last\)", log))[:4]:
        out.append("TB " + log[max(0, m.start() - 600) : m.start() + 6000])
    if "died" in log:
        time.sleep(40)


@pytest.mark.parametrize("size", SIZES)
def test_probe(size, monkeypatch):
    limit = 120
    monkeypatch.setattr(h, "WORKER_HEALTHCHECK_S", limit)
    boot = h.WorkerBoot(
        2,
        pg_host=os.environ.get("PG_HOST", "localhost"),
        pg_port=int(os.environ.get("PG_PORT", "5432")),
        per_worker_http=True,
        app="tests.integration.zz_gil_main:app",
        extra_config=CONFIG,
        env={"PROVISA_REDIRECT_ENABLED": "false", "PROVISA_BOLT_RECV_TIMEOUT": "900"},
    )
    boot.create_database()
    out: list[str] = []
    try:
        e = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with e.connect() as c:
            for s in load(*size):
                c.execute(sa.text(s))
        e.dispose()
        boot.start()
        boot.wait_all_ready(timeout=400)
        for name in RUNS:
            one(boot, name, limit, out)
    finally:
        boot.cleanup()
        warnings.warn(f"PROBE {size}\n" + "\n".join(out))
