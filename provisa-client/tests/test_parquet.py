# Copyright (c) 2026 Kenneth Stott
# Canary: e3fec99a-da2d-475f-b400-0033565fd49c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A result written to a Parquet file as it arrives: complete, in bounded memory, and never a
short file or a lost one under the name asked for. The servers are real Flight servers."""

# Requirements: REQ-2070

from __future__ import annotations

import datetime as dt
import decimal
import json
import subprocess
import sys

import pandas as pd
import pyarrow as pa
import pyarrow.flight as fl
import pyarrow.parquet as pq
import pytest

import provisa_client
from provisa_client import ProvisaClient, reader

_ROWS = 8192


class _Server(fl.FlightServerBase):
    """Answers every ticket with ``batches()`` (batches over ``schema``, or a whole table), and
    keeps the tickets."""

    def __init__(self, schema: pa.Schema, batches) -> None:
        super().__init__("grpc://127.0.0.1:0")
        self.schema, self.batches = schema, batches
        self.tickets: list[dict] = []

    def do_get(self, context, ticket):  # noqa: ARG002 - Flight override signature
        self.tickets.append(json.loads(ticket.ticket))
        answer = self.batches()
        if isinstance(answer, pa.Table):
            return fl.RecordBatchStream(answer)
        return fl.GeneratorStream(self.schema, answer)


def _table_server(table: pa.Table) -> _Server:
    return _Server(table.schema, lambda: table)


def _client(server: _Server, **kwargs) -> ProvisaClient:
    return ProvisaClient("http://127.0.0.1", flight_port=server.port, **kwargs)


_LARGE_BATCHES = 80
_LARGE_BYTES = _LARGE_BATCHES * _ROWS * 1024
_MEMORY_LIMIT = _LARGE_BYTES * 3 // 5

_IN_A_LIMIT = """
import resource, sys
from provisa_client import ProvisaClient

port, limit, how, path = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
client = ProvisaClient("http://127.0.0.1", flight_port=port)
if how == "file":
    print(client.flight_parquet("SELECT 1", path).rows)
else:
    print(client.flight("SELECT 1").num_rows)
if sys.platform == "linux":  # ru_maxrss there starts at what the parent process held
    (line,) = [ln for ln in open("/proc/self/status") if ln.startswith("VmHWM:")]
    peak = int(line.split()[1]) * 1024
else:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print("within" if peak < limit else "over", peak)
"""


def test_an_answer_larger_than_the_clients_memory_limit_is_written_complete(tmp_path):
    pad = pa.array(["x" * 1024] * _ROWS)

    def batches():
        for i in range(_LARGE_BATCHES):
            numbers = pa.array(range(i * _ROWS, (i + 1) * _ROWS), pa.int64())
            yield pa.record_batch([numbers, pad], names=["n", "pad"])

    path = tmp_path / "large.parquet"

    def run(how: str) -> list[str]:
        args = [str(server.port), str(_MEMORY_LIMIT), how, str(path)]
        done = subprocess.run(
            [sys.executable, "-c", _IN_A_LIMIT, *args], capture_output=True, text=True, timeout=300
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.split()

    with _Server(pa.schema([("n", pa.int64()), ("pad", pa.string())]), batches) as server:
        rows, within, peak = run("file")
        assert (int(rows), within) == (_LARGE_BATCHES * _ROWS, "within"), peak
        assert run("memory")[1] == "over"  # the limit is one a whole answer does not fit in
    file = pq.ParquetFile(path)
    assert file.metadata.num_row_groups < _LARGE_BATCHES / 4  # not one for every batch
    read = 0
    for batch in file.iter_batches():
        assert batch["n"].to_pylist() == list(range(read, read + len(batch)))
        assert set(batch["pad"].to_pylist()) == {"x" * 1024}
        read += len(batch)
    assert read == _LARGE_BATCHES * _ROWS


def _half_way():
    yield pa.record_batch([pa.array([1, 2])], names=["n"])
    raise fl.FlightServerError("the source went away")


_N = pa.schema([("n", pa.int64())])


def test_a_read_that_fails_half_way_leaves_nothing(tmp_path):
    with _Server(_N, _half_way) as server:
        with pytest.raises(fl.FlightError, match="the source went away"):
            _client(server).flight_parquet("SELECT n", tmp_path / "n.parquet")
    assert list(tmp_path.iterdir()) == []


def test_a_replacement_that_fails_half_way_leaves_the_file_that_was_there(tmp_path):
    path = tmp_path / "n.parquet"
    path.write_bytes(b"kept")
    with _Server(_N, _half_way) as server:
        with pytest.raises(fl.FlightError, match="the source went away"):
            _client(server).flight_parquet("SELECT n", path, replace=True)
    assert [p.name for p in tmp_path.iterdir()] == ["n.parquet"]
    assert path.read_bytes() == b"kept"


def test_an_existing_file_is_refused_unread_and_replaced_when_the_caller_says_so(tmp_path):
    path = tmp_path / "n.parquet"
    path.write_bytes(b"kept")
    with _table_server(pa.table({"n": [1, 2, 3]})) as server:
        with pytest.raises(FileExistsError, match="n.parquet"):
            _client(server).flight_parquet("SELECT n", path)
        assert path.read_bytes() == b"kept"
        assert server.tickets == []
        _client(server).flight_parquet("SELECT n", path, replace=True)
    assert pq.read_table(path).to_pydict() == {"n": [1, 2, 3]}
    assert [p.name for p in tmp_path.iterdir()] == ["n.parquet"]


def test_a_file_that_appears_while_the_answer_is_read_is_not_replaced(tmp_path):
    path = tmp_path / "n.parquet"

    def batches():
        yield pa.record_batch([pa.array([1])], names=["n"])
        path.write_bytes(b"kept")

    with _Server(_N, batches) as server:
        with pytest.raises(FileExistsError, match="n.parquet"):
            _client(server).flight_parquet("SELECT n", path)
    assert path.read_bytes() == b"kept"
    assert [p.name for p in tmp_path.iterdir()] == ["n.parquet"]


def test_a_folder_that_is_not_there_is_refused_unread(tmp_path):
    with _table_server(pa.table({"n": [1]})) as server:
        with pytest.raises(FileNotFoundError):
            _client(server).flight_parquet("SELECT n", tmp_path / "absent" / "n.parquet")
        assert server.tickets == []


def test_the_answer_says_the_path_the_rows_and_the_size(tmp_path):
    path = tmp_path / "n.parquet"
    with _table_server(pa.table({"n": list(range(1500))})) as server:
        saved = _client(server, role="analyst", token="tok").flight_parquet(
            "MATCH (n) WHERE n.id < $max RETURN n", path, {"max": 5}, as_of="2026-01-01T00:00:00Z"
        )
        assert server.tickets == [
            {
                "query": "MATCH (n) WHERE n.id < $max RETURN n",
                "role": "analyst",
                "variables": {"max": 5},
                "as_of": "2026-01-01T00:00:00Z",
                "token": "tok",
            }
        ]
    assert (saved.path, saved.rows, saved.bytes) == (str(path), 1500, path.stat().st_size)
    assert repr(saved) == f"{path}: 1,500 rows, {path.stat().st_size:,} bytes"


def test_an_answer_with_no_rows_is_a_file_with_its_columns(tmp_path):
    path = tmp_path / "n.parquet"
    with _Server(_N, lambda: iter(())) as server:
        assert _client(server).flight_parquet("SELECT n", path).rows == 0
    assert pq.read_table(path).schema == _N


def test_what_the_server_says_of_the_answer_is_said_with_the_file(tmp_path):
    """A file cut at the role's row limit is not taken for the whole answer."""
    cut = {"code": "statement.rows_cut", "params": {"limit": 1}, "message": "cut at 1 row"}
    rows = pa.record_batch([pa.array([1])], names=["n"])

    def batches():
        yield rows, pa.py_buffer(b"no license")
        yield rows.slice(1), pa.py_buffer(json.dumps({"provisa_warnings": [cut]}).encode())

    with _Server(_N, batches) as server:
        saved = _client(server).flight_parquet("SELECT n", tmp_path / "n.parquet")
    assert saved.rows == 1
    assert saved.warnings == ("no license", "cut at 1 row")
    assert repr(saved).splitlines()[1:] == ["no license", "cut at 1 row"]


_D = decimal.Decimal
_AT = dt.datetime(2026, 1, 2, 3, 4, 5)
_NODE = json.dumps({"id": "Pets|1", "label": "Pets", "properties": {"name": "Cat 1"}})
_EDGE = json.dumps({"identity": "r1", "type": "HAS", "startNode": {}, "endNode": {}})
_VALUES: dict[str, pa.Array] = {
    "node": pa.array([_NODE, None]),
    "relationship": pa.array([_EDGE, None]),
    "integer": pa.array([1, None], pa.int32()),
    "bigint": pa.array([2**63 - 1, None]),
    "unsigned": pa.array([2**64 - 1, None], pa.uint64()),
    "real": pa.array([1.5, None], pa.float32()),
    "double": pa.array([float("inf"), None]),
    "boolean": pa.array([True, None]),
    "text": pa.array(["a", None], pa.large_string()),
    "dictionary": pa.array(["a", None]).dictionary_encode(),
    "bytes": pa.array([b"a", None]),
    "decimal": pa.array([_D("1.50"), None], pa.decimal128(38, 9)),
    "hugeint": pa.array([_D(2**127), None], pa.decimal256(39, 0)),
    "date": pa.array([_AT.date(), None]),
    "time": pa.array([_AT.time(), None], pa.time64("us")),
    "timestamp_ms": pa.array([_AT, None], pa.timestamp("ms")),
    "timestamp_us": pa.array([_AT, None], pa.timestamp("us")),
    "timestamp_ns": pa.array([_AT, None], pa.timestamp("ns")),
    "instant": pa.array([_AT, None], pa.timestamp("us", "UTC")),
    "duration": pa.array([dt.timedelta(days=1), None], pa.duration("us")),
    "list": pa.array([[1, None], None]),
    "struct": pa.array([{"a": 1, "b": "x"}, None]),
    "map": pa.array([[("k", 1)], None], pa.map_(pa.string(), pa.int64())),
    "null": pa.nulls(2),
}


@pytest.mark.parametrize("kind", _VALUES)
def test_a_column_reads_back_as_the_data_frame_has_it(kind, tmp_path):
    with _table_server(pa.table({"c": _VALUES[kind]})) as server:
        client = _client(server)
        client.flight_parquet("SELECT c", tmp_path / "c.parquet")
        frame = client.flight_df("SELECT c")
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / "c.parquet"), frame)


def test_a_timestamp_in_seconds_reads_back_the_same_time_in_milliseconds(tmp_path):
    """Parquet has no timestamp in seconds."""
    with _table_server(pa.table({"c": pa.array([_AT, None], pa.timestamp("s"))})) as server:
        client = _client(server)
        client.flight_parquet("SELECT c", tmp_path / "c.parquet")
        frame = client.flight_df("SELECT c")
    back = pd.read_parquet(tmp_path / "c.parquet")
    pd.testing.assert_frame_equal(back, frame.astype("datetime64[ms]"))


def test_an_interval_is_kept_whole_as_its_months_days_and_nanoseconds(tmp_path):
    """Parquet has no type for an interval of months, days and nanoseconds, at any depth."""
    interval = pa.month_day_nano_interval()
    table = pa.table(
        {
            "c": pa.array([(14, -3, 5), None], interval),
            "many": pa.array([[(1, 2, 3), None], None], pa.list_(interval)),
            "held": pa.array([{"every": (0, 1, 0)}, None], pa.struct([("every", interval)])),
            "named": pa.array([[("k", (0, 0, 9))], None], pa.map_(pa.string(), interval)),
        }
    )
    with _table_server(table) as server:
        client = _client(server)
        client.flight_parquet("SELECT c", tmp_path / "c.parquet")
        frame = client.flight_df("SELECT c")
    back = pd.read_parquet(tmp_path / "c.parquet")
    assert back["c"][0] == {"months": 14, "days": -3, "nanoseconds": 5}
    assert pd.DateOffset(**back["c"][0]) == frame["c"][0]
    assert back["c"][1] is None
    assert list(back["many"][0]) == [{"months": 1, "days": 2, "nanoseconds": 3}, None]
    assert back["held"][0] == {"every": {"months": 0, "days": 1, "nanoseconds": 0}}
    assert back["named"][0] == [("k", {"months": 0, "days": 0, "nanoseconds": 9})]


@pytest.fixture
def connected(monkeypatch, tmp_path):
    """The environment's connection, to a server answering one table."""
    monkeypatch.setattr(reader, "_session", None)
    monkeypatch.setattr("provisa_client.credentials.PROFILE_PATH", tmp_path / "absent")
    for key in ("PROFILE", "TOKEN", "USERNAME", "PASSWORD", "ORG", "TRANSPORT"):
        monkeypatch.delenv(f"PROVISA_{key}", raising=False)
    with _table_server(pa.table({"n": [1, 2]})) as server:
        monkeypatch.setenv("PROVISA_URL", "http://127.0.0.1")
        monkeypatch.setenv("PROVISA_ROLE", "analyst")
        monkeypatch.setenv("PROVISA_FLIGHT_PORT", str(server.port))
        yield server


def test_query_to_parquet_reads_over_the_connection_as_the_role_named(connected, tmp_path):
    path = tmp_path / "n.parquet"
    saved = provisa_client.query_to_parquet("SELECT n", path, role="auditor")
    assert saved.rows == 2 and pq.read_table(path).to_pydict() == {"n": [1, 2]}
    assert connected.tickets == [{"query": "SELECT n", "role": "auditor"}]
    with pytest.raises(FileExistsError):
        provisa_client.query_to_parquet("SELECT n", path)
    provisa_client.query_to_parquet("SELECT n", path, replace=True)
    assert connected.tickets[1:] == [{"query": "SELECT n", "role": "analyst"}]


def test_a_connection_over_http_is_refused_by_name(connected, monkeypatch, tmp_path):
    monkeypatch.setenv("PROVISA_TRANSPORT", "http")
    with pytest.raises(ValueError, match="Arrow Flight.*transport is http"):
        provisa_client.query_to_parquet("SELECT n", tmp_path / "n.parquet")
    assert connected.tickets == [] and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("magic", ["sql", "graphql", "cypher", "sparql"])
def test_a_cell_writes_the_file_and_answers_what_it_wrote(connected, magic, tmp_path):
    pytest.importorskip("IPython")  # the notebook extra; [dev] installs it
    from IPython.core.error import UsageError
    from IPython.core.interactiveshell import InteractiveShell

    ip = InteractiveShell.instance()
    ip.run_line_magic("load_ext", "provisa_client.magics")
    path = tmp_path / "my friends.parquet"
    saved = ip.run_cell_magic(magic, f'friends --role auditor --parquet "{path}"', "SELECT n\n")
    assert (saved.path, saved.rows) == (str(path), 2)
    assert ip.user_ns["friends"] is saved
    assert connected.tickets == [{"query": "SELECT n\n", "role": "auditor"}]
    with pytest.raises(FileExistsError):
        ip.run_cell_magic(magic, f"--parquet '{path}'", "SELECT n")
    assert ip.run_cell_magic(magic, f"--parquet '{path}' --replace", "SELECT n").rows == 2
    with pytest.raises(UsageError, match="--replace"):
        ip.run_cell_magic(magic, "--replace", "SELECT n")
    assert len(connected.tickets) == 2
