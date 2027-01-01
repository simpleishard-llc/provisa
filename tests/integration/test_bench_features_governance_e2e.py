# Copyright (c) 2026 Kenneth Stott
# Canary: c534c5f5-7339-4143-8788-85a2f1bbab0c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Benchmark features, end to end: each governance knob, and telemetry (REQ-1911, REQ-2092). The
stack and the checks are bench_features.py's.
"""

# Requirements: REQ-1911, REQ-2092

from __future__ import annotations

import copy
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.integration.bench_features import (
    BENCH,
    TRANSPORTS,
    Stack,
    audit_baseline,
    audit_since,
    described,
    enforced_of,
    registered_ids,
    run_cell,
    running_stack,
    start_server,
    variant,
)
from tests.launched_server import launch_server

# The bench's own modules: bench_features puts their folder on the path.
import contract_model as cm
import governance
import optimistic_load as ol

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.bench,
    pytest.mark.requires_clickhouse,
    pytest.mark.requires_mongodb,
    pytest.mark.requires_neo4j,
]


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    with running_stack(Path(__file__).stem) as built:
        yield built


# --------------------------------------------------------------------------------------------
# governance
# --------------------------------------------------------------------------------------------


def _governed(stack: Stack, transport: str, g: dict[str, Any], **knobs: Any) -> cm.Setup:
    def gov(c: dict[str, Any]) -> None:
        c["knobs"]["governance"] = {**c["knobs"]["governance"], **g}

    return variant(stack, transport, knobs=knobs or {"fields": 2}, raw_edit=gov)


# Each knob is set up once, its transports run under it (the fixture is module-scoped and
# parametrized, so pytest groups the tests by knob): setting one up rebuilds the model.
GOVERNANCE = ("row_rules", "masks", "redaction", "role_depth", "derived_roles")


@dataclass
class Governed:
    knob: str
    knobs: dict[str, Any]  # the governance knob values
    request_knobs: dict[str, Any]  # the request shape each transport is sent
    report: dict[str, Any]  # what AdminGovernance set up
    client: httpx.Client


def _orders_contract_columns(stack: Stack) -> int:
    """How many columns the contract names for orders: the share masks a count of these
    (governance.masked_columns), not of every column the deployment registers."""
    return next(
        len(t["columns"])
        for t in stack.raw["sources"]["bench-postgresql"]["tables"]
        if t["table"] == "orders"
    )


@pytest.fixture(scope="module", params=GOVERNANCE)
def governed(stack, request) -> Iterator[Governed]:
    knob = request.param
    request_knobs: dict[str, Any] = {"fields": 2}
    if knob == "row_rules":
        g: dict[str, Any] = {"row_rules_per_table": 2}
    elif knob == "masks":
        # one masked column of orders (its only nullable one no filter, join or base request
        # reads), every column requested so it is in each answer
        orders_columns = _orders_contract_columns(stack)
        g = {"masked_column_share": 1 / orders_columns}
        request_knobs = {"fields": orders_columns}
    elif knob == "redaction":
        g = {"central_redaction": True}
    elif knob == "role_depth":
        g = {"role_depth": 3}
    else:
        g = {"derived_roles": 2}
    setup = _governed(stack, "data_sql", g, **request_knobs)
    with httpx.Client(base_url=stack.server.base_url, timeout=120) as client:
        with governance.AdminGovernance(client, stack.ep.role).applied(
            setup, "data_sql", stack.resolved
        ) as report:
            yield Governed(knob, g, request_knobs, report, client)


@pytest.mark.parametrize("transport", TRANSPORTS)
def test_under_each_governance_knob_every_transport_answers_and_it_is_applied(
    stack, governed, transport
):
    """Each answer is the expected rows (a masked column null); and the knob was applied: the
    row rules and masks are what the audit records as enforced, the redaction rules are the org's,
    the deepest role and the derived roles are the ones the request acted as."""
    setup = _governed(stack, transport, governed.knobs, **governed.request_knobs)
    masked: dict[str, list[str]] = governed.report.get("masked_columns", {})
    request_role = setup.request_role(transport, stack.ep.role)
    if governed.knob == "redaction":
        rules = governed.client.get(
            "/admin/redaction", headers={"X-Provisa-Role": stack.ep.role}
        ).json()
        names = {r["name"] for r in rules["org"]}
        assert {r["name"] for r in governance.BENCH_REDACTION_RULES} <= names, names
    baseline = audit_baseline(stack)
    sent_as: set[str] = set()
    read: set[str] = set()
    sent = run_cell(
        stack,
        transport,
        f"governance.{governed.knob}",
        setup,
        masked=masked,
        sent_as=sent_as,
        read=read,
    )
    assert sent > 0
    ids = registered_ids(stack, setup)
    audited = audit_since(
        stack, baseline, sent, transport, roles=sent_as, table_ids=[ids[t] for t in read]
    )
    rows = [r for r in audited if r["status_code"] < 400]
    assert len(rows) >= sent, (sent, described(stack, audited))
    orders = ids["orders"]
    for row in rows:
        enforced = enforced_of(row)
        if governed.knob == "row_rules":
            # the tag rules (``<base column> IS NOT NULL``, two ANDed) are what was enforced
            rule = enforced["row_filters"].get(orders, {}).get("filter", "")
            assert rule.upper().count("IS NOT NULL") >= 2, (transport, described(stack, [row]))
        elif governed.knob == "masks":
            assert masked.get("orders"), governed.report
            assert set(masked["orders"]) <= set(enforced["masks"].get(orders, {})), described(
                stack, [row]
            )
        elif governed.knob == "role_depth":
            assert row["role_id"] == cm.chain_role(stack.ep.role, 3), (
                transport,
                described(stack, [row]),
            )
        elif governed.knob == "derived_roles":
            attrs = [cm.derived_attribute(i) for i in (1, 2)]
            assert all(a in request_role for a in attrs), request_role
            evaluated = f"{row['role_id']} {' '.join(enforced.get('acting_roles', []))}"
            assert all(a in evaluated for a in attrs), (
                transport,
                evaluated,
                request_role,
                described(stack, [row]),
            )


# --------------------------------------------------------------------------------------------
# telemetry: a second server, exporting to the bench's no-op receiver
# --------------------------------------------------------------------------------------------


def test_with_telemetry_on_every_transport_answers_and_spans_arrive(stack):
    from provisa.core.port_lease import lease_ports

    otlp, mcp = lease_ports(2)
    receiver = launch_server(
        [sys.executable, str(BENCH / "noop_otlp_receiver.py"), str(otlp), "--tally"],
    )
    server = None
    try:
        server = start_server(
            {**stack.ports, "mcp": mcp},
            OTEL_SDK_DISABLED="false",
            OTEL_EXPORTER_OTLP_ENDPOINT=f"http://127.0.0.1:{otlp}",
        )
        tel = copy.copy(stack)
        tel.server = server
        tel.latency = []
        tel.ep = ol.Endpoints(
            **{
                **stack.ep.__dict__,
                "http_base_url": server.base_url,
                "pgwire_port": server.pgwire_port,
                "bolt_port": server.bolt_port,
                "flight_port": server.flight_port,
                "grpc_port": server.grpc_port,
                "mcp_url": f"http://127.0.0.1:{mcp}/mcp",
            }
        )
        for transport in TRANSPORTS:
            setup = variant(tel, transport, knobs={"fields": 2})
            assert run_cell(tel, transport, "governance.telemetry", setup) > 0, transport
        stack.latency.extend(tel.latency)
        deadline = time.monotonic() + 60
        while True:
            stages = httpx.get(f"http://127.0.0.1:{otlp}/stages", timeout=10).json()
            if stages:
                break
            assert time.monotonic() < deadline, "no span reached the receiver"
            time.sleep(1)
    finally:
        if server is not None:
            server.stop_process()
        receiver.terminate()
        receiver.wait(10)
