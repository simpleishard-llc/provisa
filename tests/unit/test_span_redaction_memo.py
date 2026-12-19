# Copyright (c) 2026 Kenneth Stott
# Canary: 9b47d1e3-25a6-4f8c-a0d9-3e6c58b1f274
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request span's repeated values are redacted once while the rules stay as they are (REQ-2087,
REQ-2403).

Every request span carries the same method, route, address and agent. Redacting them again on each
one cost about 300 µs a span (the competitor rerun's observed stage, reproduced 2026-12-18). For a
request the compiled adapter answers, the span is written after the answer by the thread that
tends the adapter; during a 64-client step that thread fell behind, and the spans it owed were
written in the next step, at its cost. A value redaction left unchanged is kept for as long as the
same rules and held values are in force; a value that is redacted, and any value once the rules
change, is redacted again."""

# Requirements: REQ-2087, REQ-2403

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.observability import redaction_otel
from provisa.security import redaction

SECRET = "s3cr3t-warehouse-pw"
ATTRIBUTES = {
    "http.method": "POST",
    "http.route": "/data/graphql",
    "http.host": "127.0.0.1:8001",
    "provisa.transport": "http",
    "provisa.tenant": "acme",
    "http.status_code": 200,
    "db.row_count": 10,
    "provisa.stages": ("governance", "encode"),
}


@pytest.fixture(autouse=True)
def _fresh_rules():
    redaction.reset()
    bound = set_current_org("acme")
    yield
    reset_current_org(bound)
    redaction.reset()


def _resolve(reference: str) -> str:
    raise KeyError(reference)


def _span(attributes: dict, name: str = "POST /data/graphql"):
    from opentelemetry.sdk.trace import ReadableSpan

    return ReadableSpan(name=name, attributes=attributes)


@pytest.fixture
def redactions(monkeypatch):
    """Each string redaction makes for a span: its name's and each attribute's."""
    made: list = []
    real_value, real_text = redaction.redact_value, redaction.redact

    def value(v, org_id=None):
        made.append(v)
        return real_value(v, org_id)

    def text(t, org_id=None):
        made.append(t)
        return real_text(t, org_id)

    monkeypatch.setattr(redaction, "redact_value", value)
    monkeypatch.setattr(redaction, "redact", text)
    return made


def test_a_request_spans_repeated_values_are_redacted_once_while_the_rules_stay(redactions):
    redaction.set_org("acme", [], {"pw": SECRET}, _resolve)
    first = redaction_otel.redacted_span(_span(ATTRIBUTES))
    made_first = len(redactions)
    second = redaction_otel.redacted_span(_span(ATTRIBUTES))
    assert made_first > 0
    assert len(redactions) == made_first, redactions[made_first:]
    assert dict(second.attributes) == dict(first.attributes) == ATTRIBUTES
    assert second.name == "POST /data/graphql"


def test_a_value_that_is_redacted_is_redacted_on_every_span(redactions):
    redaction.set_org("acme", [], {"pw": SECRET}, _resolve)
    attributes = {**ATTRIBUTES, "db.statement": f"SELECT '{SECRET}'"}
    for _ in range(2):
        copy = redaction_otel.redacted_span(_span(attributes, name=f"query {SECRET}"))
        assert SECRET not in copy.attributes["db.statement"]
        assert SECRET not in copy.name
    assert sum(1 for made in redactions if SECRET in str(made)) == 4


def test_a_value_kept_as_clean_is_redacted_once_the_rules_hold_it():
    word = "warehouse-token-77"
    attributes = {**ATTRIBUTES, "http.target": f"/data/graphql?t={word}"}
    redaction.set_org("acme", [], {}, _resolve)
    assert redaction_otel.redacted_span(_span(attributes)).attributes["http.target"].endswith(word)
    redaction.set_org("acme", [], {"pw": word}, _resolve)
    after = redaction_otel.redacted_span(_span(attributes))
    assert word not in after.attributes["http.target"]


def test_span_attributes_redact_as_the_whole_mapping_does():
    redaction.set_org("acme", [], {"pw": SECRET}, _resolve)
    attributes = {
        **ATTRIBUTES,
        "db.statement": f"SELECT '{SECRET}'",
        "password": "hunter2-hunter2",
        "peer.names": ("a", SECRET),
    }
    for _ in range(2):
        copy = redaction_otel.redacted_span(_span(attributes))
        assert dict(copy.attributes) == redaction.redact_value(dict(attributes), "acme")
