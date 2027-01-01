# Copyright (c) 2026 Kenneth Stott
# Canary: f377adc0-98f8-4af4-b9da-4b7d661b0850
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The span recorder sends its spans to the collector itself (REQ-2442, amended 2026-12-22).

A recorded request span -- pgwire's, or one the compiled adapter answered -- goes to a configured
collector over OTLP from Rust (rust/ops/trace), with no OpenTelemetry SDK span made of it. What is
pinned: every span arrives, over gRPC and over HTTP, from a forked worker too; the request's bytes
say what the SDK's exporter would have said; and the collector's settings the SDK's exporter
follows (headers, compression, certificates, the waits it is asked for) are followed here, one that
cannot be sending through the SDK's exporter as before."""

# Requirements: REQ-2442, REQ-549

from __future__ import annotations

import datetime
import gzip
import ipaddress
import json
import logging
import os
import ssl
import subprocess
import sys
import threading
import time
import zlib
from concurrent import futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.sdk.resources import Resource

from provisa.api import otel_export, otel_setup
from provisa.observability import redaction_otel

REPO = Path(__file__).resolve().parents[2]
#: More than the SDK's processor keeps waiting (2048), in one burst.
REQUESTS = 1500


class Collector:
    """An OTLP collector: what it was sent, and what it is to answer first."""

    def __init__(self, protocol: str, tls: tuple[bytes, bytes, bytes | None] | None = None) -> None:
        self.requests: list[ExportTraceServiceRequest] = []
        self.headers: list[dict[str, str]] = []
        self.refusals: list = []
        self.protocol = protocol
        scheme = "http" if tls is None else "https"
        port = self._grpc(tls) if protocol == "grpc" else self._http(tls)
        self.endpoint = f"{scheme}://localhost:{port}"

    def _grpc(self, tls) -> int:
        import grpc

        collector = self

        def export(request, context):
            collector.headers.append({k: v for k, v in context.invocation_metadata()})
            if collector.refusals:
                code, trailers = collector.refusals.pop(0)
                context.set_trailing_metadata(trailers)
                context.abort(code, "not now")
            collector.requests.append(request)
            return ExportTraceServiceResponse()

        handler = grpc.unary_unary_rpc_method_handler(
            export,
            request_deserializer=ExportTraceServiceRequest.FromString,
            response_serializer=ExportTraceServiceResponse.SerializeToString,
        )
        self._server = grpc.server(futures.ThreadPoolExecutor(4))
        self._server.add_generic_rpc_handlers(
            [
                grpc.method_handlers_generic_handler(
                    "opentelemetry.proto.collector.trace.v1.TraceService", {"Export": handler}
                )
            ]
        )
        if tls is None:
            port = self._server.add_insecure_port("127.0.0.1:0")
        else:
            cert, key, clients = tls
            port = self._server.add_secure_port(
                "127.0.0.1:0",
                grpc.ssl_server_credentials([(key, cert)], clients, clients is not None),
            )
        self._server.start()
        self.stop = lambda: self._server.stop(0).wait()
        return port

    def _http(self, tls) -> int:
        collector = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802 (http.server's name)
                body = self.rfile.read(int(self.headers["Content-Length"]))
                collector.headers.append({k.lower(): v for k, v in self.headers.items()})
                encoding = self.headers.get("Content-Encoding")
                if encoding is not None:
                    body = {"gzip": gzip.decompress, "deflate": zlib.decompress}[encoding](body)
                status, extra = 200, {}
                if self.path != "/v1/traces":
                    status = 404
                elif collector.refusals:
                    status, extra = collector.refusals.pop(0)
                else:
                    collector.requests.append(ExportTraceServiceRequest.FromString(body))
                self.send_response(status)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format, *args) -> None:  # noqa: A002, ARG002
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.daemon_threads = True
        if tls is not None:
            import tempfile

            cert, key, clients = tls
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            with tempfile.NamedTemporaryFile() as pem:
                pem.write(key + cert)
                pem.flush()
                context.load_cert_chain(pem.name)
            if clients is not None:
                context.load_verify_locations(cadata=clients.decode())
                context.verify_mode = ssl.CERT_REQUIRED
            server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def stop() -> None:
            server.shutdown()
            server.server_close()

        self.stop = stop
        return server.server_port

    def spans(self) -> list:
        return [
            span
            for request in list(self.requests)
            for resource in request.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        ]


@pytest.fixture
def collector():
    started: list[Collector] = []

    def start(protocol: str, tls=None) -> Collector:
        started.append(Collector(protocol, tls))
        return started[-1]

    yield start
    for one in started:
        one.stop()


@pytest.mark.parametrize(
    ("protocol", "compression"), [("grpc", "gzip"), ("grpc", "none"), ("http/protobuf", "none")]
)
def test_a_collector_receives_every_recorded_span_and_no_sdk_span_is_made(
    collector, protocol, compression
):
    received = collector(protocol)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "PROVISA_"))}
    env["OTEL_EXPORTER_OTLP_PROTOCOL"] = protocol
    if compression != "none":
        env["OTEL_EXPORTER_OTLP_COMPRESSION"] = compression
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.unit.otel_rust_export_probe",
            received.endpoint,
            str(REQUESTS),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    probe = json.loads(done.stdout.strip().splitlines()[-1])
    assert (probe["served"]["made"], probe["forked"]["made"]) == (0, 0)
    got = [s.trace_id.hex() for s in received.spans() if s.name != "warm"]
    want = probe["served"]["recorded"] + probe["forked"]["recorded"]
    assert len(want) == 4 * REQUESTS
    assert sorted(got) == sorted(want)
    assert probe["acme"] == ["POST /data/graphql"]
    # No request is larger than the SDK's exporter's were.
    sizes = [
        sum(len(s.spans) for r in q.resource_spans for s in r.scope_spans)
        for q in received.requests
    ]
    assert max(sizes) <= 512


# ── What a request says ─────────────────────────────────────────────────────────────────────────


class _Sink:
    """A channel's recorded export: the requests' bytes, as they would be sent."""

    redact_sql = False

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.sdk: list = []

    def send(self, batch, resource, literals) -> None:
        self.sent += batch.otlp(resource, 512)
        self.sdk += [otel_setup._span_records._sdk_span(s) for s in reversed(batch.spans())]

    def report(self) -> None:
        pass

    def flush(self, timeout_s: float) -> bool:
        return True

    def shutdown(self, timeout_s: float) -> None:
        pass

    def forked(self) -> None:
        pass


@pytest.fixture
def switch():
    """The process's span switch over channels of the test's own; put back after."""
    exports = otel_setup._SpanExports()
    switch = otel_setup._span_switch(exports)
    records = otel_setup._span_records
    previous = records._exports, records._buffer, records._resource
    switch.record_spans(
        Resource.create({"service.name": "exported", "n": 3, "ratio": 0.5, "zones": ["a", "b"]})
    )
    switch.exports = exports
    try:
        yield switch
    finally:
        switch.handed_on(10)
        exports.clear()
        if previous[0] is not None:
            records.start(previous[2], previous[0], previous[1])


def _record(name="pgwire.query", scope="provisa.pgwire.server", trace_id=0xF9007501, **given):
    from provisa._encoders import trace

    trace.record(
        name,
        scope,
        given.pop("kind", 2),
        trace_id,
        given.pop("span_id", 0x9F6F),
        given.pop("parent", None),
        given.pop("start", 1_766_425_116_094_048_123),
        given.pop("end", 1_766_425_116_099_938_467),
        given.pop("attributes", {}),
        **given,
    )


EVERY_VALUE = {
    "text": "é \U0001f600",
    "empty": "",
    "int": -7,
    "zero": 0,
    "big": 2**62,
    "float": 0.25,
    "yes": True,
    "no": False,
    "list": ["a", "b"],
    "numbers": (1, 2),
    "none in it": [],
    "db.statement": "select 1",
}


def test_every_field_of_a_request_is_the_official_encoders(switch):
    sink = _Sink()
    switch.exports.set("internal", None, sink)
    _record(attributes=EVERY_VALUE, trace_id=2**127 + 5, span_id=2**63 + 9)
    _record("child", "another.scope", parent=77, kind=3, start=0, end=0)
    _record(
        "failed",
        status_code=2,
        status_message="ValueError: bad",
        events=[
            (
                "exception",
                {"exception.type": "ValueError", **EVERY_VALUE},
                1_766_425_116_095_000_000,
            ),
            ("bare", {}, 5),
        ],
    )
    _record("ok", kind=1, status_code=1)
    assert switch.handed_on(10)
    [sent] = sink.sent
    request = ExportTraceServiceRequest.FromString(sent)
    assert request == encode_spans(sink.sdk)
    # The comparison is of what is there: each field we send is set in it.
    [resource] = request.resource_spans
    assert {a.key for a in resource.resource.attributes} >= {"service.name", "n", "ratio", "zones"}
    assert [s.scope.name for s in resource.scope_spans] == [
        "provisa.pgwire.server",
        "another.scope",
    ]
    first, failed, ok = resource.scope_spans[0].spans
    [child] = resource.scope_spans[1].spans
    assert first.trace_id == (2**127 + 5).to_bytes(16, "big")
    assert first.span_id == (2**63 + 9).to_bytes(8, "big")
    assert {a.key for a in first.attributes} == set(EVERY_VALUE)
    assert first.end_time_unix_nano > first.start_time_unix_nano > 0
    assert first.flags == 0x100
    assert (child.parent_span_id, child.kind) == ((77).to_bytes(8, "big"), 3)
    assert (failed.status.code, failed.status.message) == (2, "ValueError: bad")
    assert [(e.name, e.time_unix_nano) for e in failed.events] == [
        ("exception", 1_766_425_116_095_000_000),
        ("bare", 5),
    ]
    assert ok.status.code == 1


def test_an_event_attribute_of_no_allowed_type_is_counted_not_fatal(switch):
    sink = _Sink()
    switch.exports.set("internal", None, sink)
    _record(events=[("e", {"kept": 1, "object": object()}, 5)])
    assert switch.handed_on(10)
    [span] = (
        ExportTraceServiceRequest.FromString(sink.sent[0]).resource_spans[0].scope_spans[0].spans
    )
    [event] = span.events
    assert [a.key for a in event.attributes] == ["kept"]
    assert event.dropped_attributes_count == 1


# ── The collector's settings ────────────────────────────────────────────────────────────────────

ENV = [
    "OTEL_EXPORTER_OTLP_" + name
    for name in ("HEADERS", "TIMEOUT", "COMPRESSION", "CERTIFICATE", "CLIENT_KEY")
] + ["OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE"]


def _export(switch, collector, channel="internal", redact_sql=False, dropped=()) -> None:
    """Export ``channel`` to ``collector`` as setup_otel does, whatever the environment says."""
    previous, otel_setup._span_exports = otel_setup._span_exports, switch.exports
    try:
        otel_setup._export_spans(
            channel, collector.endpoint, collector.protocol, redact_sql, list(dropped), 50
        )
    finally:
        otel_setup._span_exports = previous


def _pem(name: str, issuer=None, *, authority: bool):
    """A certificate for localhost and its key; self-signed without an ``issuer``."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    signer_name, signer_key = (subject, key) if issuer is None else (issuer[0].subject, issuer[1])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(signer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(name), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
        .sign(signer_key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return (cert, key), pem, key_pem


@pytest.fixture
def clean_env(monkeypatch):
    for name in [*ENV, "https_proxy", "http_proxy", "grpc_proxy", "HTTPS_PROXY", "HTTP_PROXY"]:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("protocol", ["grpc", "http/protobuf"])
def test_an_https_collector_is_sent_the_headers_and_shown_the_certificates(
    switch, collector, clean_env, tmp_path, protocol
):
    ca, ca_pem, _ = _pem("collector-ca", authority=True)
    _, server_pem, server_key = _pem("localhost", ca, authority=False)
    _, client_pem, client_key = _pem("client", ca, authority=False)
    for name, pem in (("ca", ca_pem), ("cert", client_pem), ("key", client_key)):
        (tmp_path / name).write_bytes(pem)
    received = collector(protocol, (server_pem, server_key, ca_pem))
    clean_env.setenv("OTEL_EXPORTER_OTLP_CERTIFICATE", str(tmp_path / "ca"))
    clean_env.setenv("OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE", str(tmp_path / "cert"))
    clean_env.setenv("OTEL_EXPORTER_OTLP_CLIENT_KEY", str(tmp_path / "key"))
    clean_env.setenv("OTEL_EXPORTER_OTLP_HEADERS", "authorization=Bearer%20t0k,x-scope=acme")
    clean_env.setenv("OTEL_EXPORTER_OTLP_COMPRESSION", "gzip")
    _export(switch, received)
    assert "internal" in switch.exports.recorded()
    _record()
    assert switch.force_flush(20_000)
    [span] = received.spans()
    assert span.name == "pgwire.query"
    assert received.headers[0]["authorization"] == "Bearer t0k"
    assert received.headers[0]["x-scope"] == "acme"
    assert "OTel" in received.headers[0]["user-agent"]


@pytest.mark.parametrize("protocol", ["grpc", "http/protobuf"])
def test_a_self_signed_collectors_own_certificate_is_trusted_and_no_other(
    switch, collector, clean_env, tmp_path, caplog, protocol
):
    """`openssl req -x509` marks the certificate an authority; the SDK's exporters take it as the
    server's when it is the one named."""
    _, pem, key = _pem("localhost", authority=True)
    _, other, _ = _pem("localhost", authority=True)
    clean_env.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    (tmp_path / "own").write_bytes(pem)
    (tmp_path / "other").write_bytes(other)
    received = collector(protocol, (pem, key, None))
    clean_env.setenv("OTEL_EXPORTER_OTLP_CERTIFICATE", str(tmp_path / "other"))
    _export(switch, received)
    _record("refused")
    assert switch.force_flush(20_000)
    clean_env.setenv("OTEL_EXPORTER_OTLP_CERTIFICATE", str(tmp_path / "own"))
    _export(switch, received)
    _record("taken")
    assert switch.force_flush(20_000)
    assert [s.name for s in received.spans()] == ["taken"]
    [said] = [r.getMessage() for r in caplog.records if "not reaching" in r.getMessage()]
    assert "certificate" in said


@pytest.mark.parametrize("protocol", ["grpc", "http/protobuf"])
def test_a_collector_that_asks_to_wait_is_sent_the_request_again(
    switch, collector, clean_env, protocol
):
    import grpc

    received = collector(protocol)
    if protocol == "grpc":
        # RetryInfo { retry_delay: { nanos: 200000000 } }
        info = (("google.rpc.retryinfo-bin", bytes([10, 5, 16, 128, 132, 175, 95])),)
        received.refusals = [(grpc.StatusCode.UNAVAILABLE, info)]
    else:
        received.refusals = [(503, {"Retry-After": "0.2"})]
    _export(switch, received)
    _record()
    began = time.monotonic()
    assert switch.force_flush(20_000)
    assert [s.name for s in received.spans()] == ["pgwire.query"]
    assert len(received.headers) == 2
    assert 0.2 <= time.monotonic() - began < 0.8  # the wait asked for, not the first backoff's


class _ThenSilent(list):
    """Refusals of which the last is not answered within the export's timeout."""

    def pop(self, index=-1):
        if len(self) == 1:
            time.sleep(1.5)
        return super().pop(index)


@pytest.mark.parametrize("protocol", ["grpc", "http/protobuf"])
def test_a_refusal_is_said_when_the_time_runs_out_in_a_later_try(
    switch, collector, clean_env, caplog, protocol
):
    """A try begun just before the deadline is cut off by it (run 52329097817: a certificate that
    was refused read as "no answer within 1s"); the refusal before it is the reason."""
    import grpc

    received = collector(protocol)
    if protocol == "grpc":
        # RetryInfo { retry_delay: { nanos: 200000000 } }
        info = (("google.rpc.retryinfo-bin", bytes([10, 5, 16, 128, 132, 175, 95])),)
        refusal, answer = (grpc.StatusCode.UNAVAILABLE, info), "gRPC status 14"
    else:
        refusal, answer = (503, {"Retry-After": "0.2"}), "the collector answered 503"
    received.refusals = _ThenSilent([refusal, refusal])
    clean_env.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    _export(switch, received)
    _record()
    assert switch.force_flush(20_000)
    assert len(received.headers) == 2
    switch.exports.recorded()["internal"].report()
    [said] = [r.getMessage() for r in caplog.records if "not reaching" in r.getMessage()]
    assert answer in said
    assert "no answer within 1s" in said


@pytest.mark.parametrize("protocol", ["grpc", "http/protobuf"])
def test_a_collector_that_refuses_is_said_once_and_its_return_once(
    switch, collector, clean_env, caplog, protocol
):
    import grpc

    received = collector(protocol)
    refusal = (400, {}) if protocol != "grpc" else (grpc.StatusCode.INVALID_ARGUMENT, ())
    received.refusals = [refusal, refusal]
    _export(switch, received)
    with caplog.at_level(logging.WARNING, logger=otel_setup.__name__):
        for name in ("one", "two", "three"):
            _record(name)
            assert switch.force_flush(20_000)
        switch.exports.recorded()["internal"].report()
    said = [r.getMessage() for r in caplog.records if r.name == otel_setup.__name__]
    assert len(said) == 2, said
    assert "not reaching" in said[0]
    assert "again (2 export(s) did not)" in said[1]
    assert [s.name for s in received.spans()] == ["three"]


def test_a_collector_that_does_not_answer_holds_up_no_one_else(switch, collector, clean_env):
    """The silent one accepts connections and says nothing."""
    import socket

    silent = socket.create_server(("127.0.0.1", 0))
    received = collector("http/protobuf")

    class _Silent:
        endpoint = f"http://127.0.0.1:{silent.getsockname()[1]}"
        protocol = "grpc"

    try:
        _export(switch, _Silent)
        _export(switch, received, "support")
        for n in range(3):
            began = time.monotonic()
            _record(f"s{n}")
            assert switch.handed_on(5)
            assert switch.exports.recorded()["support"].flush(5)
            assert time.monotonic() - began < 3
        assert [s.name for s in received.spans()] == ["s0", "s1", "s2"]
        began = time.monotonic()
        otel_setup._span_records._exports.set("internal", None)
        assert time.monotonic() - began < 8
    finally:
        silent.close()


def test_each_channel_is_sent_what_its_own_filter_leaves(switch, collector, clean_env, monkeypatch):
    internal, support = collector("http/protobuf"), collector("grpc")
    real = redaction_otel._attribute
    monkeypatch.setattr(
        redaction_otel,
        "_attribute",
        lambda n, v, org: "[REDACTED]" if v == "s3cr3t" else real(n, v, org),
    )
    _export(switch, internal)
    _export(switch, support, "support", redact_sql=True, dropped=["user.email"])
    _record(
        attributes={"db.statement": "select 'x', 42", "user.email": "a@b.c", "source": "s3cr3t"},
        events=[("e", {"said": "s3cr3t"}, 5)],
    )
    assert switch.force_flush(20_000)

    def facts(received) -> dict:
        [span] = received.spans()
        assert span.events[0].attributes[0].value.string_value == "[REDACTED]"
        return {a.key: a.value.string_value for a in span.attributes}

    assert facts(internal) == {
        "db.statement": "select 'x', 42",
        "user.email": "a@b.c",
        "source": "[REDACTED]",
    }
    assert facts(support) == {"db.statement": "select ?, ?", "source": "[REDACTED]"}


@pytest.mark.parametrize(
    ("endpoint", "protocol", "env"),
    [
        ("http://127.0.0.1:1", "grpc", {"http_proxy": "http://proxy:3128", "no_proxy": ""}),
        ("http://collector.test:1", "http/protobuf", {"http_proxy": "http://proxy:3128"}),
        ("unix:/run/otel.sock", "grpc", {}),
        ("http://user:pass@127.0.0.1:1", "http/protobuf", {}),
    ],
)
def test_a_collector_only_the_sdks_exporter_reaches_is_left_to_it(
    switch, clean_env, endpoint, protocol, env
):
    for name, value in env.items():
        clean_env.setenv(name, value)
    exporter = otel_setup._make_span_exporter(endpoint, protocol)
    options = {"delay_ms": 50, "redact_sql": False, "dropped": []}
    assert otel_export.recorded_export(exporter, endpoint, protocol, **options) is None
    exporter.shutdown()

    # And its recorded spans reach it, as SDK spans, through the channel's processor.
    ended = []

    class _Processor:
        def on_end(self, span) -> None:
            ended.append(span.name)

        def shutdown(self) -> None:
            pass

    switch.exports.set("internal", _Processor(), None)
    _record("through the sdk")
    assert switch.handed_on(10)
    assert ended == ["through the sdk"]


@pytest.mark.parametrize("protocol", ["grpc", "http/protobuf"])
def test_an_https_collector_is_trusted_as_the_sdks_exporter_trusts_one_by_default(
    switch, clean_env, protocol
):
    """With no certificate named: gRPC's own authorities, and requests'."""
    endpoint = "https://collector.test:4317"
    exporter = otel_setup._make_span_exporter(endpoint, protocol)
    options = {"delay_ms": 50, "redact_sql": False, "dropped": []}
    export = otel_export.recorded_export(exporter, endpoint, protocol, **options)
    exporter.shutdown()
    assert export is not None
    assert export._settings["authorities"].count(b"BEGIN CERTIFICATE") > 50
