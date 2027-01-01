# Copyright (c) 2026 Kenneth Stott
# Canary: dd128f52-7200-42a9-a65f-3bb649897199
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The collector configuration that serves every traces source (REQ-2494).

The traces sources' collector runs the image and version Provisa's own collector runs
(docker-compose.observability.yml, ``otel-collector-traces``), with this configuration in place
of observability/otel-collector-config.yaml. Each source gets, under its own suffix:

* ``bearertokenauth/<s>``: the source's token, the only one its receiver admits;
* ``otlp/<s>``: a receiver on the source's own gRPC and HTTP ports, feeding only the source's
  traces pipeline, so metrics and logs sent to it are not accepted (no pipeline takes them);
* its push options, in the order a collector applies them: resource detection, filter, head
  sampling, tail sampling, attribute processing, grouping by service;
* ``resource/<s>``: the source's key overwritten onto :data:`provisa.traces.SOURCE_ATTRIBUTE`,
  after every option, so no client value and no option survives it;
* ``batch/<s>``: the source's batching.

Every pipeline exports to the traces sources' otlp2parquet, which writes under
:data:`provisa.traces.OBJECT_PREFIX`. Nothing here feeds Provisa's own lane.

Text a steward wrote reaches the configuration only as a YAML string: each ``$`` is doubled, so the
collector never expands a ``${env:...}`` reference to one of its own secrets from it, and text set
inside an OTTL condition is an OTTL string literal, its quotes and backslashes escaped.
"""

# Requirements: REQ-2494
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import yaml

from provisa.traces import SOURCE_ATTRIBUTE, component_suffix, source_key
from provisa.traces.settings import (
    AttributeAction,
    PushOptions,
    SpanFilter,
    TailPolicy,
    TracesSettings,
)

#: The exporter every traces source's pipeline writes through.
EXPORTER = "otlphttp/trace_sources"

#: What a ``redact`` attribute action writes in place of the value.
REDACTED = "[redacted]"


def ottl_string(text: str) -> str:
    """``text`` as an OTTL string literal."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _compared(subject: str, f: SpanFilter) -> str:
    value = ottl_string(f.value)
    if f.op == "matches":
        return f"IsMatch({subject}, {value})"
    return f"{subject} {'==' if f.op == 'equals' else '!='} {value}"


def filter_condition(f: SpanFilter) -> str:
    """The OTTL span condition that is true of a span ``f`` names."""
    if f.field == "condition":
        return f.value
    if f.field == "kind":
        return f"kind == SPAN_KIND_{f.value.upper()}"
    if f.field == "status":
        return f"status.code == STATUS_CODE_{f.value.upper()}"
    if f.field == "service":
        return _compared('resource.attributes["service.name"]', f)
    if f.field == "span_name":
        return _compared("name", f)
    assert f.key is not None  # SpanFilter: an attribute filter names its key
    return _compared(f"attributes[{ottl_string(f.key)}]", f)


def drop_conditions(filters: Iterable[SpanFilter]) -> list[str]:
    """The filter processor's span conditions: a span is dropped when any is true. Each drop
    filter is one; the keep filters together are one, true of a span none of them keeps."""
    filters = list(filters)
    out = [f"({filter_condition(f)})" for f in filters if f.action == "drop"]
    keeps = [f"({filter_condition(f)})" for f in filters if f.action == "keep"]
    if keeps:
        out.append(f"not ({' or '.join(keeps)})")
    return out


def _tail_policy(index: int, p: TailPolicy) -> dict[str, Any]:
    name = f"{p.kind}-{index}"
    if p.kind == "error":
        return {"name": name, "type": "status_code", "status_code": {"status_codes": ["ERROR"]}}
    if p.kind == "latency":
        return {"name": name, "type": "latency", "latency": {"threshold_ms": p.threshold_ms}}
    return {
        "name": name,
        "type": "string_attribute",
        "string_attribute": {"key": p.key, "values": list(p.values)},
    }


_ACTIONS = {"add": "insert", "update": "update", "delete": "delete", "hash": "hash"}


def _attribute_action(a: AttributeAction) -> dict[str, Any]:
    if a.action == "redact":
        return {"key": a.key, "action": "update", "value": REDACTED}
    out: dict[str, Any] = {"key": a.key, "action": _ACTIONS[a.action]}
    if a.value is not None:
        out["value"] = a.value
    return out


def _option_processors(s: str, options: PushOptions) -> dict[str, dict[str, Any]]:
    """The processors of a source's push options, by component id, in the order applied."""
    out: dict[str, dict[str, Any]] = {}
    if options.resource_detection is not None:
        out[f"resourcedetection/{s}"] = {
            "detectors": list(options.resource_detection.detectors),
            "override": options.resource_detection.override,
        }
    conditions = drop_conditions(options.filters)
    if conditions:
        out[f"filter/{s}"] = {"error_mode": "ignore", "traces": {"span": conditions}}
    if options.sampling.head_percentage is not None:
        out[f"probabilistic_sampler/{s}"] = {
            "sampling_percentage": options.sampling.head_percentage
        }
    if options.sampling.tail:
        tail: dict[str, Any] = {
            "policies": [_tail_policy(i, p) for i, p in enumerate(options.sampling.tail)]
        }
        if options.sampling.decision_wait_s is not None:
            tail["decision_wait"] = f"{options.sampling.decision_wait_s}s"
        out[f"tail_sampling/{s}"] = tail
    if options.attributes:
        out[f"attributes/{s}"] = {"actions": [_attribute_action(a) for a in options.attributes]}
    if options.group_by_service:
        out[f"groupbyattrs/{s}"] = {"keys": ["service.name"]}
    return out


def _batch(options: PushOptions) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if options.batch.max_rows is not None:
        out["send_batch_size"] = options.batch.max_rows
        out["send_batch_max_size"] = options.batch.max_rows
    if options.batch.max_age_ms is not None:
        out["timeout"] = f"{options.batch.max_age_ms}ms"
    return out


def _escaped(value: Any) -> Any:
    """``value`` with every ``$`` in its text doubled, which the collector reads as one ``$``."""
    if isinstance(value, str):
        return value.replace("$", "$$")
    if isinstance(value, dict):
        return {_escaped(k): _escaped(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_escaped(v) for v in value]
    return value


def collector_config(sources: Iterable[TracesSettings], writer_endpoint: str) -> dict[str, Any]:
    """The collector configuration serving ``sources``, exporting to the traces sources'
    otlp2parquet at ``writer_endpoint``. Two sources on one port are refused, naming both."""
    sources = list(sources)
    ports: dict[int, str] = {}
    for src in sources:
        key = source_key(src.org_id, src.source_id)
        for port in (src.grpc_port, src.http_port):
            if port in ports:
                raise ValueError(f"traces sources {ports[port]} and {key} both take port {port}")
            ports[port] = key

    extensions: dict[str, Any] = {}
    receivers: dict[str, Any] = {}
    processors: dict[str, Any] = {}
    pipelines: dict[str, Any] = {}
    for src in sources:
        s = component_suffix(src.org_id, src.source_id)
        auth = {"authenticator": f"bearertokenauth/{s}"}
        extensions[f"bearertokenauth/{s}"] = {"token": src.token}
        receivers[f"otlp/{s}"] = {
            "protocols": {
                "grpc": {"endpoint": f"0.0.0.0:{src.grpc_port}", "auth": auth},
                "http": {"endpoint": f"0.0.0.0:{src.http_port}", "auth": auth},
            }
        }
        chain = _option_processors(s, src.options)
        chain[f"resource/{s}"] = {
            "attributes": [
                {
                    "key": SOURCE_ATTRIBUTE,
                    "value": source_key(src.org_id, src.source_id),
                    "action": "upsert",
                }
            ]
        }
        chain[f"batch/{s}"] = _batch(src.options)
        processors.update(chain)
        pipelines[f"traces/{s}"] = {
            "receivers": [f"otlp/{s}"],
            "processors": list(chain),
            "exporters": [EXPORTER],
        }

    if not sources:
        # A collector starts only with a pipeline; with no traces source it runs one that
        # receives nothing and writes nothing, so no port is open and no span is admitted.
        return {
            "receivers": {"nop": {}},
            "exporters": {"nop": {}},
            "service": {"pipelines": {"traces/none": {"receivers": ["nop"], "exporters": ["nop"]}}},
        }
    config: dict[str, Any] = {
        "extensions": extensions,
        "receivers": receivers,
        "processors": processors,
        "exporters": {EXPORTER: {"endpoint": writer_endpoint, "tls": {"insecure": True}}},
        "service": {"extensions": list(extensions), "pipelines": pipelines},
    }
    return _escaped(config)


def render(sources: Iterable[TracesSettings], writer_endpoint: str) -> str:
    """:func:`collector_config` as the YAML file the collector reads."""
    return yaml.safe_dump(collector_config(sources, writer_endpoint), sort_keys=False)
