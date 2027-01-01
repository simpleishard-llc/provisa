# Copyright (c) 2026 Kenneth Stott
# Canary: 771a8a6d-799e-43e8-b7e4-2a7e8216935a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A traces source's lane, end to end on the images docker-compose.observability.yml runs
(REQ-2494): a test service sends spans to the source's own OTLP receivers (gRPC and HTTP) on the
traces sources' collector, configured by provisa.traces.collector; the traces sources' otlp2parquet
writes them under trace-sources/; compaction writes them into the source's own Iceberg tables,
read in place through Trino; Provisa's own trace tables and prefix hold none of them.

It proves:
* the token admits only span writes into its own source: no token, a wrong token, and another
  source's token are refused; metrics and logs with the right token are refused;
* the source key the collector sets overwrites one a client sends, so a span cannot be written
  into another source;
* a service named ``provisa`` lands in the source's tables, never Provisa's own;
* a push option applies before a span is written (a dropped span name, a redacted attribute), and
  a changed option applies to spans that arrive after the collector takes it (SIGHUP);
* child spans, events and links arrive, keyed by trace and span id, and a database client span is a
  statement with its objects and joins.

Everything here is the ``test`` instance: one network and three containers this module starts and
removes, and schemas of its own in the test platform's Trino ``otel`` catalog."""

# Requirements: REQ-2494

from __future__ import annotations

import io
import json
import os
import pathlib
import secrets
import subprocess
import time
import uuid
from types import SimpleNamespace

import httpx
import pytest
import yaml

from provisa.traces import OBJECT_PREFIX, SOURCE_ATTRIBUTE, iceberg_schema, source_key
from provisa.traces.collector import REDACTED, render
from provisa.traces.settings import PushOptions, TracesSettings
from tests.helpers import RendersTrees
from tests.integration.isolated_server import IsolatedServer
from tests.workflow_log import masked

pytestmark = [pytest.mark.integration, pytest.mark.requires_trino]

_REPO = pathlib.Path(__file__).resolve().parents[2]
_KEY, _SECRET, _BUCKET = "provisa-test", "provisa-test-secret", "provisa-otel"
_COLLECTOR_IMAGE = "otel/opentelemetry-collector-contrib:0.99.0"
_TRINO_HOST = os.environ.get("TRINO_HOST", "localhost")
_TRINO_PORT = int(os.environ.get("TRINO_PORT", "8080"))
_ORG = f"tracesit{uuid.uuid4().hex[:6]}"
# The container ports of the two sources' receivers (A: 4401/4402, B: 4403/4404).
_A_GRPC, _A_HTTP, _B_GRPC, _B_HTTP = 4401, 4402, 4403, 4404


def _compose() -> dict:
    return yaml.safe_load((_REPO / "docker-compose.observability.yml").read_text())["services"]


def _docker(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True)


def _settings(source_id: str, token: str, grpc: int, http: int, **options) -> TracesSettings:
    return TracesSettings(
        org_id=_ORG,
        source_id=source_id,
        token=token,
        grpc_port=grpc,
        http_port=http,
        options=PushOptions.model_validate(options),
    )


_A_OPTIONS = {
    "filters": [{"action": "drop", "field": "span_name", "value": "health"}],
    "attributes": [{"action": "redact", "key": "db.password"}],
}


def _write_config(directory: pathlib.Path, sources: list[TracesSettings]) -> None:
    """The collector's configuration file for ``sources`` in ``directory``, readable by the
    collector: its image runs as a user of its own (10001), and pytest makes its temporary
    directories readable by their owner only."""
    path = directory / "collector.yaml"
    path.write_text(render(sources, "http://otlp2parquet-traces:4318"))
    directory.chmod(0o755)
    path.chmod(0o644)


def _wait_http(url: str, name: str, expect=lambda r: r.status_code < 500) -> None:
    deadline = time.monotonic() + 90
    while True:
        try:
            if expect(httpx.get(url, timeout=2)):
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
            raise AssertionError(f"{name} never answered at {url}:\n{logs.stdout}\n{logs.stderr}")
        time.sleep(1)


@pytest.fixture(scope="module")
def lane(tmp_path_factory):
    """MinIO, the traces sources' otlp2parquet and collector, as the observability overlay runs
    them, with two traces sources A and B."""
    import boto3
    from botocore.config import Config as BotoConfig

    from provisa.core.port_lease import lease_ports

    services = _compose()
    writer, collector = services["otlp2parquet-traces"], services["otel-collector-traces"]
    assert collector["image"] == _COLLECTOR_IMAGE == services["otel-collector"]["image"]
    assert writer["image"] == services["otlp2parquet"]["image"]
    minio_port, a_grpc, a_http, b_grpc, b_http = lease_ports(5)
    tag = f"provisa-itest-traces-{os.getpid()}"
    network = f"{tag}-net"
    minio, o2p, otelcol = f"{tag}-minio", f"{tag}-writer", f"{tag}-collector"
    config_dir = tmp_path_factory.mktemp("traces-collector")
    token_a = masked(secrets.token_urlsafe(32))
    token_b = masked(secrets.token_urlsafe(32))
    a = _settings("orders", token_a, _A_GRPC, _A_HTTP, **_A_OPTIONS)
    b = _settings("billing", token_b, _B_GRPC, _B_HTTP)
    _write_config(config_dir, [a, b])
    _docker("network", "create", network)
    try:
        _docker(
            "run", "-d", "--rm", "--memory", "512m", "--name", minio, "--network", network,
            "--network-alias", "minio",
            "-e", f"MINIO_ROOT_USER={_KEY}", "-e", f"MINIO_ROOT_PASSWORD={_SECRET}",
            "-p", f"127.0.0.1:{minio_port}:9000", "bitnamilegacy/minio:latest",
            "server", "/bitnami/minio/data",
        )  # fmt: skip
        s3 = boto3.client(
            "s3",
            endpoint_url=f"http://127.0.0.1:{minio_port}",
            aws_access_key_id=_KEY,
            aws_secret_access_key=_SECRET,
            region_name="us-east-1",
            config=BotoConfig(signature_version="s3v4"),
        )
        deadline = time.monotonic() + 60
        while True:
            try:
                s3.create_bucket(Bucket=_BUCKET)
                break
            except Exception:  # MinIO is still starting
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        env = dict(writer["environment"])
        env.update(
            {
                "OTLP2PARQUET_STORAGE_BACKEND": "s3",
                "OTLP2PARQUET_S3_BUCKET": _BUCKET,
                "OTLP2PARQUET_S3_ENDPOINT": "http://minio:9000",
                "OTLP2PARQUET_S3_REGION": "us-east-1",
                "AWS_ACCESS_KEY_ID": _KEY,
                "AWS_SECRET_ACCESS_KEY": _SECRET,
            }
        )
        assert env["OTLP2PARQUET_S3_PREFIX"] + "/" == OBJECT_PREFIX
        _docker(
            "run", "-d", "--rm", "--memory", "256m", "--name", o2p, "--network", network,
            "--network-alias", "otlp2parquet-traces",
            "-v", f"{_REPO / 'observability' / 'otlp2parquet.toml'}:/etc/otlp2parquet.toml:ro",
            *[arg for name, value in env.items() for arg in ("-e", f"{name}={value}")],
            writer["image"], *writer["command"],
        )  # fmt: skip
        _docker(
            "run", "-d", "--rm", "--memory", "512m", "--name", otelcol, "--network", network,
            "-v", f"{config_dir}:/etc/provisa-traces:ro",
            "-p", f"127.0.0.1:{a_grpc}:{_A_GRPC}", "-p", f"127.0.0.1:{a_http}:{_A_HTTP}",
            "-p", f"127.0.0.1:{b_grpc}:{_B_GRPC}", "-p", f"127.0.0.1:{b_http}:{_B_HTTP}",
            collector["image"], *collector["command"],
        )  # fmt: skip
        # An HTTP receiver answers 405 to a GET of /v1/traces once it listens.
        _wait_http(f"http://127.0.0.1:{a_http}/v1/traces", otelcol)
        _wait_http(f"http://127.0.0.1:{b_http}/v1/traces", otelcol)
        yield SimpleNamespace(
            s3=s3,
            a=a,
            b=b,
            a_http=f"http://127.0.0.1:{a_http}",
            b_http=f"http://127.0.0.1:{b_http}",
            a_grpc=f"127.0.0.1:{a_grpc}",
            config_dir=config_dir,
            collector=otelcol,
        )
    finally:
        subprocess.run(["docker", "rm", "-f", otelcol, o2p, minio], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


# ----------------------------------------------------------------------------- the spans sent


def _kv(key: str, value):
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

    return KeyValue(key=key, value=AnyValue(string_value=value))


def _span(trace_id: bytes, span_id: bytes, name: str, *, parent=b"", kind=1, attrs=(), **more):
    from opentelemetry.proto.trace.v1.trace_pb2 import Span

    now = time.time_ns()
    return Span(
        trace_id=trace_id,
        span_id=span_id,
        parent_span_id=parent,
        name=name,
        kind=kind,
        start_time_unix_nano=now - 5_000_000,
        end_time_unix_nano=now,
        attributes=[_kv(k, v) for k, v in attrs],
        **more,
    )


def _request(service: str, spans, *, resource=()):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )
    from opentelemetry.proto.resource.v1.resource_pb2 import Resource
    from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans

    return ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=Resource(
                    attributes=[_kv("service.name", service), *[_kv(k, v) for k, v in resource]]
                ),
                scope_spans=[ScopeSpans(spans=list(spans))],
            )
        ]
    )


def _post(base: str, token: str | None, request, path: str = "/v1/traces") -> httpx.Response:
    headers = {"Content-Type": "application/x-protobuf"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{base}{path}", content=request.SerializeToString(), headers=headers)


def _grpc(target: str, token: str, request) -> None:
    import grpc
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc import TraceServiceStub

    with grpc.insecure_channel(target) as channel:
        TraceServiceStub(channel).Export(
            request, metadata=(("authorization", f"Bearer {token}"),), timeout=10
        )


TRACE = os.urandom(16)
ROOT, CHILD, DB, HEALTH, GRPC_SPAN = (os.urandom(8) for _ in range(5))
LINKED_TRACE, LINKED_SPAN = os.urandom(16), os.urandom(8)
_DB_TEXT = (
    "SELECT o.id, c.name FROM orders o JOIN customers c ON o.customer_id = c.id WHERE o.total > 100"
)


@pytest.fixture(scope="module")
def sent(lane):
    """The spans the test service sent to source A, after the writer has flushed them, read
    back from the writer's objects by trace id."""
    from opentelemetry.proto.trace.v1.trace_pb2 import Span

    root = _span(
        TRACE,
        ROOT,
        "GET /checkout",
        kind=2,
        events=[
            Span.Event(time_unix_nano=time.time_ns(), name="retry", attributes=[_kv("n", "1")])
        ],
        links=[Span.Link(trace_id=LINKED_TRACE, span_id=LINKED_SPAN)],
    )
    child = _span(TRACE, CHILD, "render", parent=ROOT, attrs=[("db.password", "hunter2")])
    db = _span(
        TRACE,
        DB,
        "SELECT shop",
        parent=CHILD,
        kind=3,
        attrs=[
            ("db.system", "postgresql"),
            ("db.namespace", "shop"),
            ("server.address", "db.internal"),
            ("db.query.text", _DB_TEXT),
        ],
    )
    health = _span(TRACE, HEALTH, "health")
    # A service literally named "provisa", claiming source B's key: neither survives as such.
    request = _request(
        "provisa",
        [root, child, db, health],
        resource=[(SOURCE_ATTRIBUTE, source_key(_ORG, "billing"))],
    )
    response = _post(lane.a_http, lane.a.token, request)
    assert response.status_code == 200, response.text
    _grpc(lane.a_grpc, lane.a.token, _request("provisa", [_span(TRACE, GRPC_SPAN, "grpc work")]))
    return _rows_of_trace(lane.s3, TRACE.hex(), want=4)


def _objects(s3, prefix: str) -> list[str]:
    keys: list[str] = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=_BUCKET, Prefix=prefix):
        if "Contents" in page:
            keys.extend(o["Key"] for o in page["Contents"])
    return keys


def _rows_of_trace(s3, trace_id: str, want: int) -> list[dict]:
    import pyarrow.parquet as pq

    deadline = time.monotonic() + 90
    while True:
        rows: list[dict] = []
        for key in _objects(s3, OBJECT_PREFIX):
            body = s3.get_object(Bucket=_BUCKET, Key=key)["Body"].read()
            rows += [
                r for r in pq.read_table(io.BytesIO(body)).to_pylist() if r["trace_id"] == trace_id
            ]
        if len(rows) >= want or time.monotonic() > deadline:
            return rows
        time.sleep(2)


# ----------------------------------------------------------------------------- the tests


_EVERY_OPTION = {
    "filters": [
        {"action": "keep", "field": "service", "op": "matches", "value": "^shop-"},
        {"action": "drop", "field": "kind", "value": "INTERNAL"},
        {"action": "drop", "field": "status", "value": "UNSET"},
        {"action": "drop", "field": "attribute", "key": "http.route", "value": "/health"},
        {"action": "drop", "field": "condition", "value": 'attributes["sampled.out"] == true'},
    ],
    "sampling": {
        "head_percentage": 50,
        "tail": [
            {"kind": "error"},
            {"kind": "latency", "threshold_ms": 250},
            {"kind": "attribute", "key": "tenant", "values": ["gold"]},
        ],
        "decision_wait_s": 5,
    },
    "attributes": [
        {"action": "add", "key": "env", "value": "${not-a-reference}"},
        {"action": "update", "key": "region", "value": "eu"},
        {"action": "delete", "key": "http.request.header.cookie"},
        {"action": "hash", "key": "user.email"},
        {"action": "redact", "key": "db.password"},
    ],
    "resource_detection": {"detectors": ["env", "system"], "override": False},
    "group_by_service": True,
    "batch": {"max_rows": 1000, "max_age_ms": 500},
}


@pytest.mark.parametrize(
    "sources",
    [
        pytest.param([], id="no source"),
        pytest.param(
            [_settings("every", "e" * 32, 4401, 4402, **_EVERY_OPTION)], id="every push option"
        ),
    ],
)
def test_the_pinned_collector_takes_the_configuration(tmp_path, sources):
    """The collector image the overlay runs validates each configuration render writes."""
    _write_config(tmp_path, sources)
    image = _compose()["otel-collector-traces"]["image"]
    mount = f"{tmp_path}:/etc/provisa-traces:ro"
    args = [
        "run",
        "--rm",
        "-v",
        mount,
        image,
        "validate",
        "--config=/etc/provisa-traces/collector.yaml",
    ]
    done = subprocess.run(["docker", *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_checked_in_configuration_is_the_one_of_no_source():
    checked_in = yaml.safe_load((_REPO / "observability" / "traces" / "collector.yaml").read_text())
    assert checked_in == yaml.safe_load(render([], "http://otlp2parquet-traces:4318"))


class TestTheTokenAdmitsOnlySpanWritesIntoItsSource:
    def test_no_token_is_refused(self, lane):
        assert _post(lane.a_http, None, _request("svc", [])).status_code == 401

    def test_a_wrong_token_is_refused(self, lane):
        assert _post(lane.a_http, "w" * 43, _request("svc", [])).status_code == 401

    def test_another_sources_token_is_refused(self, lane):
        assert _post(lane.b_http, lane.a.token, _request("svc", [])).status_code == 401
        assert _post(lane.a_http, lane.b.token, _request("svc", [])).status_code == 401

    @pytest.mark.parametrize("path", ["/v1/metrics", "/v1/logs"])
    def test_metrics_and_logs_with_the_token_are_refused(self, lane, path):
        response = _post(lane.a_http, lane.a.token, _request("svc", []), path)
        assert response.status_code >= 400, response.text

    def test_a_wrong_token_is_refused_over_grpc(self, lane):
        import grpc

        with pytest.raises(grpc.RpcError) as caught:
            _grpc(lane.a_grpc, lane.b.token, _request("svc", []))
        # The pinned collector's bearer token check answers a plain error, which gRPC carries as
        # UNKNOWN with the check's own words; nothing is accepted.
        assert "token does not match" in caught.value.details()


class TestTheWriterRows:
    def test_every_span_arrived_over_http_and_grpc_and_the_health_span_was_dropped(self, sent):
        assert {r["span_id"] for r in sent} == {s.hex() for s in (ROOT, CHILD, DB, GRPC_SPAN)}

    def test_the_source_key_is_the_collectors_not_the_clients(self, sent):
        for row in sent:
            assert json.loads(row["resource_attributes"])[SOURCE_ATTRIBUTE] == source_key(
                _ORG, "orders"
            )

    def test_a_redacted_attribute_is_never_stored(self, sent):
        child = next(r for r in sent if r["span_id"] == CHILD.hex())
        assert json.loads(child["span_attributes"])["db.password"] == REDACTED
        assert all("hunter2" not in json.dumps(r, default=str) for r in sent)

    def test_events_links_and_parents_are_kept(self, sent):
        by_id = {r["span_id"]: r for r in sent}
        assert by_id[CHILD.hex()]["parent_span_id"] == ROOT.hex()
        assert json.loads(by_id[ROOT.hex()]["events_json"])[0]["name"] == "retry"
        assert json.loads(by_id[ROOT.hex()]["links_json"])[0]["span_id"] == LINKED_SPAN.hex()

    def test_provisas_own_prefix_holds_nothing(self, lane, sent):
        assert sent
        assert _objects(lane.s3, "traces/") == []


class _Engine(RendersTrees):
    """The engine terminal compaction writes through, as a client of the test platform's Trino."""

    dialect = "trino"

    def execute_engine_sync(
        self, statement, params=None, *, authorization=None, session_hints=None
    ):
        import trino

        sql = self.ran(statement)
        cur = trino.dbapi.connect(host=_TRINO_HOST, port=_TRINO_PORT, user="itest").cursor()
        cur.execute(sql, params) if params else cur.execute(sql)
        return SimpleNamespace(rows=cur.fetchall())


def _trino(sql: str) -> list:
    import trino

    cur = trino.dbapi.connect(host=_TRINO_HOST, port=_TRINO_PORT, user="itest").cursor()
    cur.execute(sql)
    return cur.fetchall()


@pytest.fixture(scope="module")
def booted():
    """A Trino-engine server of the test instance: its boot issues the ``otel`` catalog the
    sources' tables are written into."""
    srv = IsolatedServer(_ORG, engine="trino")
    try:
        srv.start(timeout=600)
        yield srv
    finally:
        srv.stop_process()


@pytest.fixture(scope="module")
def compacted(lane, sent, booted, monkeypatch_module):
    """The writer's objects compacted into the sources' own tables; their schemas dropped at the
    end."""
    from provisa.api.app import state
    from provisa.traces.compact import compact_objects

    monkeypatch_module.setattr(state, "otel_compact_batch_size", 500, raising=False)
    keys = {
        source_key(_ORG, "orders"): lane.a.token.encode(),
        source_key(_ORG, "billing"): lane.b.token.encode(),
    }
    written = compact_objects(lane.s3, _BUCKET, _Engine(), keys, 1000, 50)
    schema = iceberg_schema(_ORG, "orders")
    try:
        yield SimpleNamespace(written=written, schema=schema)
    finally:
        for (table,) in _trino(f'SHOW TABLES FROM otel."{schema}"'):
            _trino(f'DROP TABLE IF EXISTS otel."{schema}"."{table}"')
        _trino(f'DROP SCHEMA IF EXISTS otel."{schema}"')


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


class TestTheSourcesOwnTables:
    def test_the_spans_are_read_in_place_from_the_sources_schema(self, compacted):
        rows = _trino(
            f'SELECT span_id, parent_span_id FROM otel."{compacted.schema}".spans '
            f"WHERE trace_id = '{TRACE.hex()}'"
        )
        assert {r[0] for r in rows} == {s.hex() for s in (ROOT, CHILD, DB, GRPC_SPAN)}
        assert compacted.written == {source_key(_ORG, "orders"): 4}

    def test_events_and_links_are_tables_keyed_by_trace_and_span(self, compacted):
        events = _trino(
            f'SELECT trace_id, span_id, name FROM otel."{compacted.schema}".span_events'
        )
        assert events == [[TRACE.hex(), ROOT.hex(), "retry"]]
        links = _trino(
            f'SELECT span_id, linked_trace_id, linked_span_id FROM otel."{compacted.schema}".span_links'
        )
        assert links == [[ROOT.hex(), LINKED_TRACE.hex(), LINKED_SPAN.hex()]]

    def test_the_database_client_span_is_a_statement_with_its_objects_and_joins(self, compacted):
        s = compacted.schema
        statements = _trino(
            f"SELECT statement_id, db_system, database_name, client_application, resolution "
            f'FROM otel."{s}".db_statements'
        )
        assert statements == [[DB.hex(), "postgresql", "shop", "provisa", "resolved"]]
        objects = _trino(f'SELECT object_name, action FROM otel."{s}".db_statement_objects')
        assert sorted(map(tuple, objects)) == [("customers", "read"), ("orders", "read")]
        joins = _trino(
            f'SELECT left_table, left_column, right_table, right_column FROM otel."{s}".db_statement_joins'
        )
        assert joins == [["orders", "customer_id", "customers", "id"]]

    def test_provisas_own_trace_tables_hold_none_of_them(self, compacted):
        tables = (
            {r[0] for r in _trino("SHOW TABLES FROM otel.signals")}
            if any(r[0] == "signals" for r in _trino("SHOW SCHEMAS FROM otel"))
            else set()
        )
        if "traces" in tables:
            assert _trino(
                f"SELECT count(*) FROM otel.signals.traces WHERE trace_id = '{TRACE.hex()}'"
            ) == [[0]]
        billing = iceberg_schema(_ORG, "billing")
        assert billing not in {r[0] for r in _trino("SHOW SCHEMAS FROM otel")}


class TestAChangedOptionAppliesToLaterSpans:
    def test_a_span_name_dropped_after_a_reload_is_not_written(self, lane, compacted):
        options = {
            **_A_OPTIONS,
            "filters": [
                *_A_OPTIONS["filters"],
                {"action": "drop", "field": "span_name", "value": "later"},
            ],
        }
        a = _settings("orders", lane.a.token, _A_GRPC, _A_HTTP, **options)
        _write_config(lane.config_dir, [a, lane.b])
        _docker("kill", "-s", "HUP", lane.collector)
        trace = os.urandom(16)
        later, kept = os.urandom(8), os.urandom(8)
        deadline = time.monotonic() + 60
        while True:
            response = _post(
                lane.a_http,
                lane.a.token,
                _request("svc", [_span(trace, later, "later"), _span(trace, kept, "kept")]),
            )
            if response.status_code == 200:
                break
            assert time.monotonic() < deadline, response.text
            time.sleep(1)
        rows = _rows_of_trace(lane.s3, trace.hex(), want=1)
        assert {r["span_id"] for r in rows} == {kept.hex()}
