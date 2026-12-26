# Copyright (c) 2026 Kenneth Stott
# Canary: 5eb8e2df-4572-4043-b1d4-9d63ca158137
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A traces source's settings (REQ-2494): its OTLP endpoint, its token, and its push options.

The push options are the ones any trace collector has, each applied by the collector before a
span is written (``collector``): filters, head and tail sampling, attribute processing, resource
detection and grouping by service, and batching. They are saved in the source's mapping; a change
applies to the spans that arrive after the collector takes the new configuration.
"""

# Requirements: REQ-2494
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

#: A token the collector compares as written: letters, digits, ``-`` and ``_`` only, so it is never
#: read as a reference (``${...}``) or quoted wrongly in the collector's configuration.
_TOKEN = re.compile(r"[A-Za-z0-9_-]{24,256}")


class InvalidTracesSource(ValueError):
    """The settings cannot be a traces source; the reason is the setup's own words."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpanFilter(_Model):
    """Keep or drop spans by one condition. ``field`` names what is compared: the span's
    service, name, kind or status, one of its attributes (``key``), or ``condition``, an
    OpenTelemetry collector filter processor condition written in OTTL."""

    action: Literal["keep", "drop"]
    field: Literal["service", "span_name", "kind", "status", "attribute", "condition"]
    #: The attribute compared, for ``field`` attribute.
    key: str | None = None
    #: ``equals`` compares the text; ``matches`` is a regular expression (OTTL IsMatch).
    op: Literal["equals", "not_equals", "matches"] = "equals"
    value: str

    @model_validator(mode="after")
    def _shape(self) -> SpanFilter:
        if (self.field == "attribute") != (self.key is not None):
            raise ValueError("an attribute filter names its attribute (key); no other filter does")
        if self.field == "kind" and self.value.upper() not in _KINDS:
            raise ValueError(f"a span kind is one of {', '.join(sorted(_KINDS))}")
        if self.field == "status" and self.value.upper() not in _STATUSES:
            raise ValueError(f"a span status is one of {', '.join(sorted(_STATUSES))}")
        if self.field in ("kind", "status", "condition") and self.op != "equals":
            raise ValueError(f"a {self.field} filter compares by equals only")
        return self


_KINDS = frozenset({"UNSPECIFIED", "INTERNAL", "SERVER", "CLIENT", "PRODUCER", "CONSUMER"})
_STATUSES = frozenset({"UNSET", "OK", "ERROR"})


class TailPolicy(_Model):
    """One tail sampling policy: keep a whole trace when it has an error, is slower than
    ``threshold_ms``, or carries attribute ``key`` with one of ``values``."""

    kind: Literal["error", "latency", "attribute"]
    threshold_ms: int | None = Field(default=None, gt=0)
    key: str | None = None
    values: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> TailPolicy:
        if (self.kind == "latency") != (self.threshold_ms is not None):
            raise ValueError("a latency policy names its threshold_ms; no other policy does")
        if (self.kind == "attribute") != (self.key is not None and bool(self.values)):
            raise ValueError("an attribute policy names its key and values; no other policy does")
        return self


class Sampling(_Model):
    """Head sampling keeps ``head_percentage`` of traces, chosen by trace id; tail sampling keeps
    each trace any policy keeps, decided ``decision_wait_s`` after its first span."""

    head_percentage: float | None = Field(default=None, gt=0, le=100)
    tail: tuple[TailPolicy, ...] = ()
    decision_wait_s: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _shape(self) -> Sampling:
        if self.decision_wait_s is not None and not self.tail:
            raise ValueError("decision_wait_s is a setting of tail sampling, which has no policy")
        return self


class AttributeAction(_Model):
    """One change to a span attribute before it is written: ``add`` (when absent), ``update``
    (when present), ``delete``, ``hash`` (SHA-1 of its value) or ``redact`` (its value replaced,
    so a secret in it is never stored)."""

    action: Literal["add", "update", "delete", "hash", "redact"]
    key: str = Field(min_length=1)
    value: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> AttributeAction:
        if (self.action in ("add", "update")) != (self.value is not None):
            raise ValueError("add and update give the value; delete, hash and redact give none")
        return self


class ResourceDetection(_Model):
    """Resource attributes the collector detects and adds to each span's resource; ``override``
    replaces a value the span's service already set."""

    detectors: tuple[Literal["env", "system", "docker", "ec2", "gcp", "azure"], ...] = Field(
        min_length=1
    )
    override: bool = False


class Batch(_Model):
    """How many spans, or how long, the collector holds before sending them to be written."""

    max_rows: int | None = Field(default=None, gt=0)
    max_age_ms: int | None = Field(default=None, gt=0)


class PushOptions(_Model):
    """What the collector does to a traces source's spans before they are written."""

    filters: tuple[SpanFilter, ...] = ()
    sampling: Sampling = Sampling()
    attributes: tuple[AttributeAction, ...] = ()
    resource_detection: ResourceDetection | None = None
    #: Group the spans of one batch by service, so each written resource holds one service.
    group_by_service: bool = False
    batch: Batch = Batch()


class TracesSettings(_Model):
    """One traces source as the collector serves it."""

    org_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    #: The token a service presents (``Authorization: Bearer <token>``); it admits span writes into
    #: this source and nothing else.
    token: str
    grpc_port: int = Field(gt=0, lt=65536)
    http_port: int = Field(gt=0, lt=65536)
    options: PushOptions = PushOptions()

    @model_validator(mode="after")
    def _shape(self) -> TracesSettings:
        if not _TOKEN.fullmatch(self.token):
            raise ValueError("a traces source's token is 24 to 256 letters, digits, '-' or '_'")
        if self.grpc_port == self.http_port:
            raise ValueError("a traces source's gRPC and HTTP endpoints take two ports")
        return self


#: The keys of a traces source's mapping.
_KEYS = frozenset({"token", "grpc_port", "http_port", "options"})


def settings_of(org_id: str, source_id: str, mapping: dict[str, Any]) -> TracesSettings:
    """A traces source's settings from its saved mapping, its token already resolved. A mapping
    that is not one is refused, by the setup's own words."""
    unknown = sorted(set(mapping) - _KEYS)
    if unknown:
        raise InvalidTracesSource(f"a traces source has no setting {', '.join(unknown)}")
    try:
        return TracesSettings.model_validate({"org_id": org_id, "source_id": source_id, **mapping})
    except ValidationError as exc:
        raise InvalidTracesSource(
            "; ".join(
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
            )
        ) from exc
