# Copyright (c) 2026 Kenneth Stott
# Canary: 4b283018-4010-4b06-96d8-e82b4ae3f93a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The direct-source and engine figures (direct_sources.py): what is declared, loaded and accepted
as an answer, how a recorded call is replayed, and the arithmetic of the verdict. The figures
themselves are the Spot VM's."""

# Requirements: REQ-2404

from __future__ import annotations

import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import direct_sources as ds  # noqa: E402

PORTS = {n: 20_000 + i for i, n in enumerate((*ds.DATABASES, *ds.TRINO_PARTS))}
ROW = (1, 2, 1, Decimal("1.72"), 186, 79, Decimal("17.70"), Decimal("22.70"))


@pytest.fixture(scope="module")
def perf() -> dict:
    import yaml

    return yaml.safe_load((BENCH.parent / "config.yaml").read_text())


def _probe() -> ModuleType:
    """The probe's module under a name of its own, with no directory to serve in."""
    spec = importlib.util.spec_from_file_location("driver_probe", ds.PROBE / "sitecustomize.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_goal_leaves_3_7_ms_a_request() -> None:
    assert ds.budget_ms() == pytest.approx(3.733, abs=0.001)


def test_a_call_fits_until_the_adapter_takes_it_past_the_goal() -> None:
    assert ds.verdict(1.0, adapter_ms=0.2)["fits"]
    assert ds.verdict(3.5, adapter_ms=0.2)["fits"]
    over = ds.verdict(3.6, adapter_ms=0.2)
    assert not over["fits"]
    assert over["cpus_at_goal"] > ds.GOAL_CPUS


def test_the_connections_are_the_calls_held_at_once_over_the_busy_share() -> None:
    assert ds.connections_needed(2.0, rps=3000, headroom=0) == pytest.approx(6.0)
    assert ds.connections_needed(2.0, rps=3000, headroom=0.25) == pytest.approx(8.0)


def test_a_call_is_the_process_cpu_without_what_it_uses_idle() -> None:
    replayed = {
        "calls": 100,
        "process_cpu_s": 0.5,
        "thread_cpu_s": 0.2,
        "busy_s": 1.0,
        "wall_s": 2.0,
    }
    got = ds.per_call(replayed, idle_cpus=0.05)
    assert got["cpu_ms"] == pytest.approx(4.0)
    assert got["thread_cpu_ms"] == pytest.approx(2.0)
    assert got["wall_ms"] == pytest.approx(10.0)
    assert got["calls_per_s"] == pytest.approx(50.0)
    with pytest.raises(ValueError, match="no call"):
        ds.per_call(replayed | {"calls": 0}, 0.0)


def test_the_gil_samples_are_the_counts_of_every_stack() -> None:
    assert ds.gil_samples("run (a.py:1);call (b.py:2) 12\nrun (a.py:1) 3\n") == 15
    assert ds.gil_samples("") == 0
    # py-spy reads a running process: a frame's name may be another string, with lines of its own.
    torn = "run (a.py:1);\n        (?P<name>[\\w\\+]+)://\n        (?: x )? (b.py:2) 4\nrun (a.py:1) 3\n"
    assert ds.gil_samples(torn) == 7


def test_each_database_keeps_the_names_as_they_are_written() -> None:
    made = {name: ds.create_table(db, "trips_x") for name, db in ds.DATABASES.items()}
    assert made["mysql"].startswith("CREATE TABLE `trips_x` (`trip_id` int NOT NULL PRIMARY KEY")
    assert made["sqlserver"].startswith("CREATE TABLE [trips_x] ([trip_id] int")
    assert made["oracle"].startswith('CREATE TABLE "trips_x" ("trip_id" number(10)')
    assert '"fare_amount" number(10,2)' in made["oracle"]
    assert ds.insert_rows(ds.DATABASES["mysql"], "t", ["%s"]).endswith("VALUES (%s)")


def test_only_the_replica_is_replicated_and_it_outlives_the_run(perf: dict) -> None:
    config = ds.provisa_config(perf, "pg", list(ds.TARGETS.values()), PORTS)
    by_name = {t["table"]: t for t in config["tables"]}
    assert {n: t["replicate"] for n, t in by_name.items()} == {
        "trips_postgresql": -1,
        "trips_mysql": -1,
        "trips_oracle": -1,
        "trips_sqlserver": -1,
        "trips_replica": 0,
    }
    assert by_name["trips_replica"]["cache_ttl"] == ds.REPLICA_TTL_S
    assert [s["id"] for s in config["sources"]] == [
        "bench-postgresql",
        "bench-mysql",
        "bench-oracle",
        "bench-sqlserver",
    ]
    assert config["federation_engine"] == "pg"
    # The pool is what a source has when nobody sets it: its default is one of the figures.
    assert not any("pool_max" in s for s in config["sources"])


def test_postgresql_has_one_port_inside_and_out() -> None:
    stack = ds.services(["postgresql", "mysql"], "trino", PORTS, "2,3")["services"]
    port = PORTS["postgresql"]
    assert stack["postgresql"]["ports"] == [f"127.0.0.1:{port}:{port}"]
    assert stack["postgresql"]["environment"]["PGPORT"] == str(port)
    assert set(stack) == {"postgresql", "mysql", *ds.TRINO_PARTS}
    assert {s["cpuset"] for s in stack.values()} == {"2,3"}
    assert "trino" not in ds.services(["postgresql"], "pg", PORTS, None)["services"]


def test_an_answer_counts_only_with_the_loaded_rows_in_order() -> None:
    target = ds.TARGETS["mysql"]
    other = (2, *ROW[1:])

    def answer(*rows: tuple) -> bytes:
        named = [{ds.cv.camel(c): str(v) for c, v in zip(ds.COLUMNS, r)} for r in rows]
        return json.dumps({"data": {"pb__tripsMysql": named}}).encode()

    assert ds.wrong_rows(target, 200, answer(ROW, other), [ROW, other]) is None
    assert "the first other at 0" in str(
        ds.wrong_rows(target, 200, answer(other, ROW), [ROW, other])
    )
    assert "1 rows for 2" in str(ds.wrong_rows(target, 200, answer(ROW), [ROW, other]))
    assert "HTTP 500" in str(ds.wrong_rows(target, 500, b"no", [ROW]))
    assert "GraphQL errors" in str(ds.wrong_rows(target, 200, b'{"errors": [{"m": 1}]}', [ROW]))


def test_the_probe_replays_the_read_of_the_table_asked_for(monkeypatch) -> None:
    import asyncio

    from provisa.executor.pool import SourceHandles, SourcePool
    from provisa.transpiler.bind_style import FORMAT, BoundStatement

    class Cursor:
        def __init__(self) -> None:
            self.batches = [[(1,), (2,)], []]

        async def fetch(self, _size: int) -> list[tuple]:
            return self.batches.pop(0)

        async def close(self) -> None:
            closed.append(self)

    async def open_stream(self, source_id, statement):  # noqa: ANN001, ANN202
        opened.append(statement.text)
        return Cursor()

    opened: list[str] = []
    closed: list[Cursor] = []
    monkeypatch.setattr(SourceHandles, "open_stream", open_stream)
    recorder = _probe()._Recorder()
    pool = SourcePool()
    recorder.watch("trips_mysql")
    for text in ("SELECT 1 FROM trips_mysql", "SELECT 1 FROM other"):
        asyncio.run(pool.now("a test").open_stream("s", BoundStatement(text, (), FORMAT)))
    found = recorder.found()
    assert found == {"open_stream": [{"text": "SELECT 1 FROM trips_mysql", "values": "()"}]}
    assert SourceHandles.open_stream is open_stream  # nothing of the product's is left replaced

    opened.clear()
    got = recorder.replay("open_stream", seconds=0.05, threads=2, warmup=3)
    assert got["calls"] > 0
    assert got["rows"] == 2 * got["calls"]
    assert set(opened) == {"SELECT 1 FROM trips_mysql"}
    assert len(closed) == len(opened) == got["calls"] + 6


def test_a_call_that_fails_fails_its_replay(monkeypatch) -> None:
    import asyncio

    from provisa.executor.pool import SourceHandles, SourcePool
    from provisa.transpiler.bind_style import FORMAT, BoundStatement

    fails = False

    async def execute(self, source_id, statement):  # noqa: ANN001, ANN202
        if fails:
            raise ConnectionError("gone")

    monkeypatch.setattr(SourceHandles, "execute", execute)
    recorder = _probe()._Recorder()
    recorder.watch("t")
    asyncio.run(
        SourcePool().now("a test").execute("s", BoundStatement("SELECT 1 FROM t", (), FORMAT))
    )
    recorder.found()
    fails = True
    with pytest.raises(ConnectionError, match="gone"):
        recorder.replay("execute", seconds=0.05, threads=2)


def test_the_tables_judge_a_driver_call_and_not_the_freshness_check() -> None:
    one = {"cpu_ms": 1.0, "thread_cpu_ms": 0.9, "wall_ms": 2.0, "calls_per_s": 500.0}
    call = {"one": one, "pool": one, "gil": {"ms": 0.8}}
    step = {
        "connections": 16,
        "rps": 1234.5,
        "p50_ms": 1.0,
        "p99_ms": 2.0,
        "cpu_ms_per_request": {"product": 3.0, "database": 0.5},
        "limited_by": ["product"],
    }
    result = {
        "engine": "pg",
        "targets": {"replica": {"1": {"steps": [step], "calls": {"engine": call}}}},
    }
    text = ds.tables([result])
    assert "| replica (pg) | 1 | 16 | 1,234 | 1.00 | 2.00 | 3.000 | 0.500 | product |" in text
    assert "| engine | 1.000 | 0.900 | 0.800 | 2.000 | 500 | 1.178 | 5.0 | yes | 9 |" in text
    result["targets"]["replica"]["1"]["calls"] = {"freshness": call}
    assert "| freshness | 1.000 | 0.900 | 0.800 | 2.000 | 500 |  |  |  |  |" in ds.tables([result])


def test_the_store_is_the_pg_engines_own_database_and_trinos_the_platforms(tmp_path: Path) -> None:
    pg = ds.provisa_env("pg", PORTS, tmp_path)
    assert pg["PROVISA_MATERIALIZE_URL"] == pg["PROVISA_ENGINE_URL"]
    trino = ds.provisa_env("trino", PORTS, tmp_path)
    assert "PROVISA_MATERIALIZE_URL" not in trino
    assert trino["PROVISA_ENGINE_CONTROL_PLANE_PORT"] == str(PORTS["postgresql"])
    for env in (pg, trino):
        assert env["PROVISA_AUDIT_QUERY_LOG"] == "false"
        assert env["OTEL_SDK_DISABLED"] == "true"


def test_the_engines_read_pool_keeps_its_connections(monkeypatch) -> None:
    """REQ-1895: the pg engine's read pool keeps every connection it opens, so the bench needs no
    target that tells it to (``replica-kept`` measured the same as ``replica``)."""
    import psycopg2.pool

    from provisa.federation.pg_runtime import _WaitingThreadedPool

    class Connection:
        closed = 0
        autocommit = False

        class info:  # noqa: N801
            transaction_status = 0  # idle

        def close(self) -> None:
            self.closed = 1

        def rollback(self) -> None:
            pass

        def cursor(self) -> "Cursor":
            return Cursor()

    class Cursor:
        def execute(self, sql: str) -> None:
            pass

        def close(self) -> None:
            pass

    made: list[Connection] = []

    def connect(*args: object, **kwargs: object) -> Connection:
        made.append(Connection())
        return made[-1]

    monkeypatch.setattr(psycopg2, "connect", connect)
    pool = _WaitingThreadedPool(1, 3, "dsn")

    def both() -> None:
        for conn in [pool.getconn(), pool.getconn()]:
            pool.putconn(conn)

    both()
    both()
    assert len(made) == 2
    assert not hasattr(_probe()._Recorder, "keep")
    assert "replica-kept" not in ds.TARGETS
    assert [c.closed for c in made] == [0, 0]
    pool.closeall()
