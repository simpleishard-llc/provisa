# Copyright (c) 2026 Kenneth Stott
# Canary: 8e168009-818b-425c-bcdf-11ae5c8a7859
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The span recorder's spans to an OTLP collector, encoded and sent by the recorder itself
(provisa._encoders.trace.Exporter): no OpenTelemetry SDK span is made of them, and sending them
holds no interpreter lock.

A collector's settings are those of the SDK's exporter for it, which sends the SDK's own spans to
the same place: its endpoint, headers, timeout and compression as it resolved them
(OTEL_EXPORTER_OTLP_*), and the certificates it would use. Where it is set up in a way the recorder's
exporter does not carry -- a proxy, a credential provider, an endpoint that is no http URL --
:func:`recorded_export` makes none, and that collector's recorded spans go through the SDK's
exporter as SDK spans."""

# Requirements: REQ-2442

from __future__ import annotations

import logging
import os
from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)


class _NotCarried(Exception):
    """A setting of the SDK's exporter that the recorder's does not follow."""


#: What gRPC takes a proxy from (its core reads these names, in lower case).
_GRPC_PROXIES = ("grpc_proxy", "https_proxy", "http_proxy")
_GRPC_COMPRESSION = {"NoCompression": "none", "Deflate": "deflate", "Gzip": "gzip"}
#: The SDK's exporters' credential providers, by entry point: each returns an object of Python's.
_CREDENTIAL_PROVIDERS = {
    "grpc": ("OTEL_PYTHON_EXPORTER_OTLP_GRPC_CREDENTIAL_PROVIDER",),
    "http/protobuf": (
        "OTEL_PYTHON_EXPORTER_OTLP_HTTP_CREDENTIAL_PROVIDER",
        "OTEL_PYTHON_EXPORTER_OTLP_HTTP_TRACES_CREDENTIAL_PROVIDER",
    ),
}


def _file(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise _NotCarried(f"{path}: {e.strerror}") from e


def _grpc_settings(exporter: Any, secure: bool) -> dict[str, Any]:
    """The settings of the SDK's gRPC exporter."""
    if any(os.environ.get(name) for name in _GRPC_PROXIES):
        raise _NotCarried("a proxy")
    authorities = client = None
    if secure:
        # The exporter reads its certificates into gRPC's credentials, which give none back: they
        # are read here as it reads them.
        from opentelemetry.sdk.environment_variables import (
            OTEL_EXPORTER_OTLP_CERTIFICATE,
            OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE,
            OTEL_EXPORTER_OTLP_CLIENT_KEY,
        )

        certificate = os.environ.get(OTEL_EXPORTER_OTLP_CERTIFICATE)
        if certificate:
            authorities = _file(certificate)
            chain = os.environ.get(OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE)
            key = os.environ.get(OTEL_EXPORTER_OTLP_CLIENT_KEY)
            if chain and key:
                client = (_file(chain), _file(key))
        else:
            authorities = _file(
                os.environ.get("GRPC_DEFAULT_SSL_ROOTS_FILE_PATH")
                or str(files("grpc") / "_cython/_credentials/roots.pem")
            )
    return {
        "headers": [
            *exporter._headers,
            ("user-agent", dict(exporter._channel_options)["grpc.primary_user_agent"]),
        ],
        "timeout_s": exporter._timeout,
        "compression": _GRPC_COMPRESSION[exporter._compression.name],
        "authorities": authorities,
        "client": client,
        "retried": [code.value[0] for code in exporter._retryable_error_codes],
    }


def _http_settings(exporter: Any, endpoint: str, secure: bool) -> dict[str, Any]:
    """The settings of the SDK's HTTP exporter, whose requests session reads more of the
    environment on each request (proxies, a certificate bundle, a netrc)."""
    from requests.adapters import DEFAULT_CA_BUNDLE_PATH
    from requests.utils import get_netrc_auth, select_proxy

    client, session = exporter._client, exporter._client._transport._session
    merged = session.merge_environment_settings(endpoint, {}, None, None, None)
    if select_proxy(endpoint, merged["proxies"]):
        raise _NotCarried("a proxy")
    if get_netrc_auth(endpoint) is not None:
        raise _NotCarried("a netrc login")
    authorities = certificate = None
    if secure:
        verify, cert = merged["verify"], merged["cert"]
        authorities = _file(DEFAULT_CA_BUNDLE_PATH if verify is True else verify)
        if cert is not None:
            chain, key = (cert, cert) if isinstance(cert, str) else cert
            certificate = (_file(chain), _file(key))
    return {
        "headers": list(client._headers.items()),
        "timeout_s": client._timeout,
        "compression": client._compression.value,
        "authorities": authorities,
        "client": certificate,
        "retried": [],
    }


def _settings(exporter: Any, endpoint: str, protocol: str) -> dict[str, Any]:
    for name in _CREDENTIAL_PROVIDERS[protocol]:
        if os.environ.get(name):
            raise _NotCarried(f"the credential provider {name} names")
    url = urlsplit(endpoint)
    if url.scheme not in ("http", "https") or not url.hostname:
        raise _NotCarried("an endpoint that is no http URL")
    if "@" in url.netloc:
        raise _NotCarried("a login in the endpoint")
    secure = url.scheme == "https"
    try:
        if protocol == "grpc":
            return {"endpoint": endpoint, **_grpc_settings(exporter, secure)}
        traces = exporter._endpoint
        return {"endpoint": traces, **_http_settings(exporter, traces, secure)}
    except AttributeError as e:
        # The exporter keeps its settings to itself, and pyproject.toml bounds its release from
        # below alone: under one that names them otherwise, the collector is still exported to, by
        # that exporter (REQ-549). tests/unit/test_otel_rust_export.py fails on the locked release.
        raise _NotCarried(f"this release of it does not say its settings ({e})") from e


class RecordedExport:
    """One channel's exporter of the recorder's spans, with the channel's own filter."""

    def __init__(
        self, settings: dict[str, Any], report: Any, redact_sql: bool, dropped: list[str]
    ) -> None:
        from provisa._encoders.trace import Exporter

        self._settings = settings
        self._report = report
        self.redact_sql = redact_sql
        self._dropped = dropped
        self._exporter = Exporter(**settings)

    def send(self, batch: Any, resource: Any, literals: list[tuple]) -> None:
        """Hand ``batch`` to the exporter's thread; ``literals``: its statements' literals
        scrubbed, for a channel that scrubs them."""
        self._exporter.send(batch, resource, self._dropped, literals if self.redact_sql else [])

    def report(self) -> None:
        """Say what the exports since the last call say of the collector (REQ-549: once a
        change)."""
        for refused in self._exporter.outcomes():
            if refused is None:
                self._report.sent()
            else:
                self._report.not_sent(refused)

    def flush(self, timeout_s: float) -> bool:
        return self._exporter.flush(timeout_s)

    def shutdown(self, timeout_s: float) -> None:
        in_time = self._exporter.shutdown(timeout_s)
        self.report()
        if not in_time:
            self._report.not_sent(
                f"spans were still being sent {timeout_s:.0f} s into its shutdown"
            )

    def forked(self) -> None:
        """In a process just forked: an exporter of its own, the parent's thread not being in it."""
        from provisa._encoders.trace import Exporter

        self._exporter = Exporter(**self._settings)


def recorded_export(
    reported: Any,
    endpoint: str,
    protocol: str,
    *,
    delay_ms: int,
    redact_sql: bool,
    dropped: list[str],
) -> RecordedExport | None:
    """The recorder's exporter to the collector ``reported`` (``otel_setup._make_span_exporter``)
    sends to; None where it is set up in a way only the SDK's exporter carries."""
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    from provisa.api.admin.secret_redaction import redact_url_password

    try:
        settings = _settings(reported._exporter, endpoint, protocol)
        return RecordedExport(
            {
                **settings,
                "protocol": protocol,
                "most": BatchSpanProcessor._default_max_export_batch_size(),
                "delay_s": delay_ms / 1000,
            },
            reported._report,
            redact_sql,
            dropped,
        )
    except (_NotCarried, ValueError) as e:  # ValueError: the Rust exporter names the setting
        # Not a failure: the collector's recorded spans are exported by the SDK's exporter.
        log.info(
            "OTel traces to %s are sent by the OpenTelemetry SDK's exporter: %s",
            redact_url_password(endpoint),
            e,
        )
        return None
